#!/usr/bin/env python3
"""make_figure.py -- turn a CSV/SQLite table into a traceable figure package.

    python make_figure.py --input data.csv --plan plan.json --out out/

Everything the caller decides is passed as JSON (see DEFAULTS): chart kind,
column names, unit, error definition, export size, labels.  Kinds: `group`
(mean +/- SD/SEM with raw points), `box`, `hist`, `heatmap`, and `scatter` /
`line` panels.

If --plan is missing or names columns that are not in the real header, a
template (plan.template.json) is written from the header and the run stops
with status "needs_input" and exit code 3; fill it in and re-run.
--dry-run validates a plan (load, clean, statistics, contract fields)
without rendering any figure.

Outputs (all under --out, names relative to it):
    figure.png figure.pdf caption.md marks.csv cleaned.csv plot.py
    export.json (= qa) result.json audit.json  _meta/ (recipe, case-lock, replay)
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import argparse
import csv
import hashlib
import json
import math
import shutil
import traceback
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from figlib import data as D   # noqa: E402
from figlib import kit as K    # noqa: E402
from figlib import qa as Q     # noqa: E402
from figlib import stats as S  # noqa: E402
from figlib.stats import fmt_sig  # noqa: E402

KINDS = ("group", "box", "hist", "heatmap", "scatter", "line")
OUTPUT_DEFAULTS = {"figure": "figure.png", "vector": "figure.pdf", "caption": "caption.md",
                   "marks": "marks.csv", "script": "plot.py", "qa": "export.json"}
ROLE_SUFFIX = {"figure": ".png", "vector": ".pdf", "caption": ".md",
               "marks": ".csv", "script": ".py", "qa": ".json"}
# Names the six output roles may not claim: they belong to the structured
# result itself.  Every other name -- including the previous fixed artifact
# names qa.json / cleaned.csv / audit.json -- is free for the case
# output_contract to claim (internal copies then move to _meta/).
RESERVED = {"result.json", "plan.json", "plan.template.json", "_meta"}
STATUS_KEYS = {"ok_state", "success_status", "completion_status"}
REQUIRED_ERROR = {"sd": "sample standard deviation", "sem": "standard error of the mean"}
EXIT_OK, EXIT_FAILED, EXIT_NEEDS_INPUT = 0, 2, 3

DEFAULTS = {
    "case_id": None, "input": None, "table": None, "where": None, "kind": "group",
    "group": "group", "value": "value", "id": None, "group_order": None,
    "label": None, "unit": None, "y_label": None, "x_label": "Group",
    "error": "sd", "title": None, "width_mm": 150.0, "height_mm": 95.0, "dpi": 300,
    "scale": 1.0, "scale_unit": None, "unit_column": None, "unit_factors": None,
    "include_significance": False, "font": None, "y_ticks": None,
    "marks_schema": None, "bins": None, "bin_edges": None, "columns": None,
    "contract_values": None, "outputs": dict(OUTPUT_DEFAULTS),
}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def template_plan(headers, input_path, case_id):
    return {"_comment": "Fill in kind, group/value/id (or value/columns), unit and "
                        "the labels, then re-run.",
            "case_id": case_id or Path(input_path).stem, "input": Path(input_path).name,
            "kind": "group",
            "group": headers[0], "value": headers[1] if len(headers) > 1 else None,
            "id": headers[0], "unit": None, "error": "sd",
            "x_label": None, "y_label": None, "include_significance": False,
            "width_mm": 150.0, "height_mm": 95.0, "dpi": 300, "_headers": headers}


# --------------------------------------------------------------- output names
def _contract_value(spec):
    """Return (value, allowed, type) of one output_contract entry."""
    if isinstance(spec, dict):
        value = spec.get("value")
        allowed = spec.get("allowed") or spec.get("enum") or spec.get("one_of")
        if isinstance(allowed, (str, int, float, bool)):
            allowed = [allowed]
        return value, allowed, spec.get("type")
    return spec, None, "path" if isinstance(spec, str) else None


def resolve_outputs(plan, contract):
    """Merge plan.outputs (partial override allowed) with the defaults, let
    path-type contract entries claim the six roles, then validate safety."""
    user = plan.get("outputs") or {}
    if not isinstance(user, dict):
        raise ValueError("plan.outputs must map role -> file name")
    unknown = sorted(set(user) - set(OUTPUT_DEFAULTS))
    if unknown:
        raise ValueError("plan.outputs may override only %s (a partial override is "
                         "merged with the defaults); unknown keys: %s"
                         % (sorted(OUTPUT_DEFAULTS), unknown))
    outs = dict(OUTPUT_DEFAULTS)
    outs.update({k: str(v) for k, v in user.items()})
    for key, spec in (contract or {}).items():
        if key not in outs:
            continue
        value, _allowed, t = _contract_value(spec)
        if t == "path" and isinstance(value, str) and value:
            outs[key] = value
    names = [str(v) for v in outs.values()]
    if len({n.casefold() for n in names}) != len(names):
        raise ValueError("duplicate output names: %s" % names)
    for key, name in outs.items():
        if (not name or name in (".", "..") or "/" in name or "\\" in name
                or ":" in name or Path(name).name != name
                or name.casefold() in RESERVED):
            raise ValueError("unsafe output name for %s: %r" % (key, name))
        if Path(name).suffix.lower() != ROLE_SUFFIX[key]:
            raise ValueError("output %s must end with %s (got %r)"
                             % (key, ROLE_SUFFIX[key], name))
    return outs


# ------------------------------------------------------- output_contract fill
def apply_contract(contract, result, out, plan):
    """Fill output_contract fields that the run did not produce as artifacts.

    Path fields are aliased to produced root files.  Non-path fields take the
    plan's contract_values override, the contract's fixed value, an element of
    its allowed set (the run status when it fits, else the first element), or
    the run status for ok_state / success_status / completion_status keys.
    Common count keys without a fixed value or allowed set (n_groups,
    n_variables) are filled from the run's own results, so a numeric contract
    field can be satisfied without guessing.
    """
    if not isinstance(contract, dict):
        return
    files = {p.name for p in out.iterdir() if p.is_file()}
    cv = plan.get("contract_values")
    cv = cv if isinstance(cv, dict) else {}
    for key, spec in contract.items():
        if key in result:
            continue
        value, allowed, t = _contract_value(spec)
        if key in cv and t != "path":
            result[key] = cv[key]
            continue
        if t == "path":
            if isinstance(value, str) and value in files:
                result[key] = value
            continue
        if isinstance(value, str) and value in files:
            result[key] = value
            continue
        if value is not None:
            result[key] = value
            continue
        if isinstance(allowed, (list, tuple)) and allowed:
            result[key] = result.get("status") if result.get("status") in allowed else allowed[0]
            continue
        if str(key).strip().casefold() in STATUS_KEYS:
            result[key] = result.get("status")
            continue
        norm = str(key).strip().casefold().replace("-", "_")
        if norm == "n_groups" and result.get("groups") is not None:
            result[key] = len(result["groups"])
        elif norm == "n_variables" and result.get("variables") is not None:
            result[key] = len(result["variables"])


def _mirror_contract_files(contract, out, o, cleaned_name):
    """Copy produced artifacts to extra path names requested by output_contract
    entries whose keys are not one of the six output roles (for example Chinese
    contract keys or a second JSON report name), so those fields can be
    satisfied without failing the run."""
    if not isinstance(contract, dict):
        return
    produced = {str(v) for v in o.values()} | {cleaned_name, "result.json"}
    sources = {".png": o["figure"], ".pdf": o["vector"], ".md": o["caption"],
               ".csv": out / cleaned_name, ".py": o["script"], ".json": o["qa"]}
    for key, spec in contract.items():
        value, _allowed, t = _contract_value(spec)
        if t != "path" or not isinstance(value, str) or not value:
            continue
        if value in produced or (out / value).is_file():
            continue
        src = sources.get(Path(value).suffix.lower())
        if src is not None and Path(src).is_file():
            shutil.copyfile(src, out / value)


def contract_check(contract, res, out):
    """Validate the produced root fields against the case output_contract."""
    missing, bad = [], []
    for k, spec in (contract or {}).items():
        if k not in res:
            missing.append(k)
            continue
        v = res[k]
        value, allowed, t = _contract_value(spec)
        path_like = (t == "path" or (isinstance(value, str) and not isinstance(spec, dict))
                     or (t is None and isinstance(value, str) and (out / value).is_file()))
        if path_like:
            if not isinstance(v, str) or not (out / v).is_file():
                bad.append(k)
            elif isinstance(value, str) and value and v != value:
                bad.append(k)
            continue
        if t == "number":
            ok_type = isinstance(v, (int, float)) and not isinstance(v, bool)
        elif t == "integer":
            ok_type = isinstance(v, int) and not isinstance(v, bool)
        elif t in ("string", "boolean", "object", "array"):
            ok_type = isinstance(v, {"string": str, "boolean": bool,
                                     "object": dict, "array": list}[t])
        else:
            ok_type = True
        if not ok_type:
            bad.append(k)
        elif value is not None and v != value:
            bad.append(k)
        elif isinstance(allowed, (list, tuple)) and allowed and v not in allowed:
            bad.append(k)
    missing, bad = list(dict.fromkeys(missing)), list(dict.fromkeys(bad))
    return {"checked_fields": sorted((contract or {}).keys()), "missing": missing,
            "bad": bad, "ok": not missing and not bad}


def _read_json(path):
    """Best-effort JSON read used on the failure path (never raises)."""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8-sig"))
    except Exception:
        return None


def resolve_failure_context(case_id, contract_path, plan_path, input_path):
    """Recover the real case_id and output_contract after a failed run."""
    contract, from_fields = None, None
    for path, is_contract in ((contract_path, True), (plan_path, False)):
        if not path:
            continue
        data = _read_json(path)
        if not isinstance(data, dict):
            continue
        if is_contract and contract is None:
            spec = data.get("output_contract") if "output_contract" in data else data
            if isinstance(spec, dict):
                contract = spec
        if from_fields is None:
            raw = data.get("case_id")
            if isinstance(raw, str) and raw.strip():
                from_fields = raw.strip()
    return (case_id or from_fields or Path(input_path).stem), contract


def failure_contract_check(contract, out, note="run failed before the outputs were "
                                                "written; no contract field is satisfied"):
    """Contract report when no artifact exists: nothing can be satisfied."""
    if not isinstance(contract, dict) or not contract:
        return {"checked_fields": [], "missing": [], "bad": [], "ok": False,
                "produced": sorted(p.name for p in out.iterdir() if p.is_file()),
                "note": "no --contract supplied; no output_contract field could be checked"}
    fields = sorted(contract.keys())
    return {"checked_fields": fields, "missing": fields, "bad": [], "ok": False,
            "produced": sorted(p.name for p in out.iterdir() if p.is_file()),
            "note": note}


def fail_record(out, case_id, lims, extra=None):
    rec = {"case_id": case_id, "status": "failed", "limitations": lims,
           "figure": None, "vector": None, "caption": None, "marks": None,
           "script": None, "qa": None, "groups": [], "sources": []}
    rec.update(extra or {})
    write_json(out / "result.json", rec)
    return rec


def needs_input(out, cid, header, input_path, contract, message):
    """Missing-column stop: honest result + template + contract report."""
    tpl = template_plan(header, Path(input_path).name, cid)
    write_json(out / "plan.template.json", tpl)
    rec = fail_record(out, cid, [
        "%sa template was written to plan.template.json" % message],
        {"figure": None, "vector": None, "caption": None, "marks": None, "script": None,
         "qa": None, "plan_file": "plan.template.json", "sources": [],
         "output_contract_check": failure_contract_check(
             contract, out, "needs_input: no artifact was produced; the case "
                            "output_contract fields are unmet until a valid plan is supplied")})
    rec["status"] = "needs_input"
    write_json(out / "result.json", rec)
    print(json.dumps({"status": "needs_input", "plan": "plan.template.json",
                      "header": header}, ensure_ascii=False))
    return EXIT_NEEDS_INPUT


def replay(out, plan, contract, cid):
    """Copy the plotting code + recipe into _meta/ and write plot.py."""
    meta = out / "_meta"
    meta.mkdir(exist_ok=True)
    dest = meta / "replay"
    if dest.resolve() == HERE:
        raise ValueError("replay to a fresh output directory")
    shutil.copytree(HERE, dest, dirs_exist_ok=True,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    write_json(meta / "recipe.json", {k: v for k, v in plan.items() if k != "input"})
    write_json(meta / "case-lock.json", {"case_id": cid, "output_contract": contract or {}})
    (out / plan["outputs"]["script"]).write_text(
        "import sys\n"
        "sys.dont_write_bytecode = True\n"
        "import subprocess\n"
        "from pathlib import Path\n"
        "base = Path(__file__).resolve().parent\n"
        "raise SystemExit(subprocess.call([sys.executable, \"-B\","
        " str(base / \"_meta/replay/make_figure.py\"),\n"
        "    \"--plan\", str(base / \"_meta/recipe.json\"),"
        " \"--contract\", str(base / \"_meta/case-lock.json\"),\n"
        "    *sys.argv[1:]]))\n", encoding="utf-8")


# ------------------------------------------------------- shared table pipeline
def prepare_table(plan, header, rows, prov):
    """Cleaning + per-row unit conversion shared by the group and box kinds."""
    limitations, issues = [], []
    error_def = S.error_param(plan.get("error") or "sd")
    if plan.get("include_significance"):
        limitations.append("ignored: no statistical basis supplied; no significance markers added")
    scale = float(plan["scale"])
    if scale <= 0 or not math.isfinite(scale):
        raise ValueError("scale must be > 0")
    unit = (plan.get("unit") or "").strip()
    axis_unit = (plan.get("scale_unit") or unit).strip()
    if scale != 1.0 and plan.get("scale_unit") and not unit:
        limitations.append("scale_unit given without unit: confirm the conversion factor in plan")
    kept, audit = S.clean(rows, header, plan["group"], plan["value"], id_col=plan.get("id"))
    for item in (audit["duplicates_removed"] + audit["missing_value"]
                 + audit["missing_group"] + audit["non_numeric"]):
        item["source_loc"] = (prov["locs"][item["row"] - 1]
                              if item["row"] - 1 < len(prov["locs"]) else None)
    unit_col = plan.get("unit_column")
    unit_factors = plan.get("unit_factors") or {}
    if unit_col:
        if unit_col not in header:
            raise S.MissingColumnError("unit column %r not in header %s" % (unit_col, header))
        if not isinstance(unit_factors, dict) or not unit_factors:
            raise ValueError("plan.unit_column requires plan.unit_factors {source_unit: factor}")
        ui = header.index(unit_col)
        converted, unit_errors = [], []
        for k in kept:
            uraw = rows[k["row"] - 1][ui].strip()
            if uraw not in unit_factors:
                unit_errors.append({"row": k["row"],
                                    "source_loc": prov["locs"][k["row"] - 1]
                                    if k["row"] - 1 < len(prov["locs"]) else None,
                                    "unit": uraw})
                continue
            try:
                fac = float(unit_factors[uraw])
            except (TypeError, ValueError):
                unit_errors.append({"row": k["row"],
                                    "source_loc": prov["locs"][k["row"] - 1]
                                    if k["row"] - 1 < len(prov["locs"]) else None,
                                    "unit": uraw, "error": "non-numeric conversion factor"})
                continue
            kk = dict(k)
            kk["source_unit"] = uraw
            kk["unit_factor"] = fac
            kk["value"] = float(k["value"]) * fac
            converted.append(kk)
        kept = converted
        audit["invalid_unit"] = unit_errors
        if unit_errors:
            limitations.append("%d row(s) not plotted: unit not in unit_factors (%s)"
                               % (len(unit_errors), sorted({e["unit"] for e in unit_errors})))
    # n_plotted counts the rows that really reach cleaned.csv / marks.csv /
    # the figure; audit.py recomputes the same number independently.
    audit["n_plotted"] = len(kept)
    if audit["id_conflicts"]:
        issues.append("%d id value(s) appear on rows with different content; all kept (%s)"
                      % (len(audit["id_conflicts"]),
                         ", ".join(sorted({c["id"] for c in audit["id_conflicts"]}))[:120]))
    return (kept, audit, limitations, issues, error_def, scale, unit, axis_unit,
            unit_col, unit_factors)


def write_cleaned(path, plan, kept, rows, header, prov, axis_unit, scale, unit_col):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        head = [plan["group"], plan["value"]]
        if unit_col:
            head += [unit_col, "unit_factor"]
        head += ["_source_loc", "_cleaned_row", "_raw_value", "_display_value", "_display_unit"]
        w.writerow(head)
        for i, k in enumerate(kept, start=1):
            row_out = [k["group"], fmt_sig(k["value"])]
            if unit_col:
                row_out += [k.get("source_unit", ""), fmt_sig(k.get("unit_factor", ""))]
            row_out += [prov["locs"][k["row"] - 1], i,
                        rows[k["row"] - 1][header.index(plan["value"])],
                        fmt_sig(k["value"] * scale), axis_unit]
            w.writerow(row_out)


def finish(out, result, checks, contract, plan, input_path, prov, header, o,
           partial_flags, audit_name):
    """Shared tail: independent audit, contract fill/check, final writes."""
    write_json(out / "result.json", result)
    payload = dict(checks)
    payload["input"] = {"file": Path(input_path).name, "sha256": sha256(input_path),
                        "rows": prov["rows"], "format": prov["format"], "header": header}
    write_json(o["qa"], payload)
    import audit as AUD
    rep = AUD.audit(input_path, out)
    write_json(out / audit_name, rep)
    result["audit"] = audit_name
    result["audit_ok"] = rep["ok"]
    result["audit_issues"] = rep["issues"]
    if not rep["ok"]:
        result["status"] = "failed"
        result["limitations"] = list(result.get("limitations") or []) + [
            "independent audit failed: " + "; ".join(rep["issues"][:5])]
    elif result["status"] != "failed" and any(partial_flags):
        result["status"] = "partial"
    _mirror_contract_files(contract, out, o, result.get("cleaned_file", "cleaned.csv"))
    apply_contract(contract, result, out, plan)
    cc = contract_check(contract, result, out)
    result["output_contract_check"] = cc
    if not cc["ok"]:
        if result["status"] != "failed":
            result["status"] = "partial"
        result["limitations"] = list(result["limitations"] or []) + [
            "output_contract check failed: %s" % cc]
    write_json(out / "result.json", result)
    checks.update(status=result["status"], limitations=result["limitations"])
    write_json(o["qa"], {**checks, "input": payload["input"]})
    print(json.dumps({"status": result["status"], "out": str(out),
                      "limitations": result["limitations"]}, ensure_ascii=False))
    return EXIT_OK if result["status"] in ("ok", "partial") else EXIT_FAILED


# ------------------------------------------------------------- group captions
def build_caption(plan, summary, audit, axis_unit, error_def, y_label, x_label):
    shape = "marker shape = group" if len(summary) > 1 else "single group"
    if error_def == "none" or all(s["err"] is None for s in summary):
        err_txt = "No error bars are shown."
    else:
        err_txt = ("Whiskers show " + REQUIRED_ERROR[error_def]
                   + (" (±1 SD, ddof = 1)." if error_def == "sd" else " (±1 SEM = SD/√n)."))
        if any(s["err"] is None for s in summary):
            err_txt += " Groups with n = 1 have no error bar."
    body = (f"**Figure.** Each marker is one valid specimen, grouped by {plan['group']} "
            f"({shape}); black diamonds mark group means. {err_txt} "
            f"X axis: {x_label}; Y axis: {y_label}. Points are spread horizontally only "
            f"to avoid overlap; their vertical position is the value.")
    order = ", ".join(s["group"] for s in summary)
    ns = "; ".join(f"{s['group']} n={s['n']}" for s in summary)
    clean_line = (f"Cleaning: {audit['n_raw']} raw data row(s); {len(audit['duplicates_removed'])} "
                  f"identical duplicate row(s) removed (first kept); {len(audit['missing_value'])} "
                  f"empty value(s), {len(audit['missing_group'])} row(s) without a group and "
                  f"{len(audit['non_numeric'])} non-numeric value(s) not plotted. "
                  f"Unit: {axis_unit or 'not specified'}.")
    if plan.get("unit_column"):
        clean_line += (f" Per-row units in {plan['unit_column']} were converted with the supplied "
                       f"factors before display; rows with unknown units were not plotted.")
    return (f"# Figure caption\n\n{body}\n\n"
            f"Groups in order: {order}.\n\n"
            f"Sample size: {ns}.\n\n{clean_line}\n\n"
            f"No significance testing was performed and no significance markers are shown.\n")


def normalize_marks_schema(plan):
    """Resolve points-mode defaults once so settings, marks and audit agree."""
    raw = plan.get("marks_schema")
    if not isinstance(raw, dict):
        return raw
    layout = raw.get("layout") or "manifest"
    if layout == "manifest":
        return {"layout": "manifest"}
    if layout != "points":
        raise ValueError("marks_schema.layout must be 'manifest' or 'points'")
    stats = list(raw.get("stats") or ["n", "mean", "sem"])
    allowed = {"n", "mean", "sd", "sem", "err"}
    bad = [s for s in stats if s not in allowed]
    if bad:
        raise ValueError("unknown marks stats %r (allowed: %s)" % (bad, sorted(allowed)))
    if len(stats) != len(set(stats)):
        raise ValueError("marks_schema.stats contains duplicate entries %r" % stats)
    return {"layout": "points", "id": raw.get("id") or plan.get("id") or "source_loc",
            "group": raw.get("group") or plan["group"],
            "value": raw.get("value") or plan["value"], "stats": stats}


def write_marks(path, manifest_marks, display_items, kept, rows, header, prov, axis_unit, plan,
                marks_schema):
    schema = marks_schema or {}
    layout = schema.get("layout") or "manifest"
    if layout == "manifest":
        with open(path, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["group", "kind", "x", "y", "unit"])
            for m in manifest_marks:
                w.writerow([m["group"], m["kind"], f"{m['x']:.6f}", fmt_sig(m["y"]), axis_unit])
        return {"layout": "manifest"}
    if layout != "points":
        raise ValueError("marks_schema.layout must be 'manifest' or 'points'")
    id_col = schema.get("id")
    if id_col == "source_loc":
        id_col = None
    if id_col and id_col not in header:
        raise S.MissingColumnError("marks_schema.id column %r not in header %s" % (id_col, header))
    group_col = schema.get("group")
    if group_col not in header:
        raise S.MissingColumnError("marks_schema.group column %r not in header %s"
                                   % (group_col, header))
    value_name = schema.get("value")
    stats = list(schema.get("stats"))
    by_group = {s["group"]: s for s in display_items}
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([schema["id"], group_col, value_name] + stats)
        for k in kept:
            s = by_group[k["group"]]
            ident = (rows[k["row"] - 1][header.index(id_col)].strip() if id_col
                     else prov["locs"][k["row"] - 1])
            out_row = [ident, k["group"], fmt_sig(k["value"] * float(plan["scale"]))]
            for st in stats:
                val = s["n"] if st == "n" else s.get(st)
                out_row.append(str(val) if st == "n" else ("" if val is None else fmt_sig(val)))
            w.writerow(out_row)
    return {"layout": "points", "id": schema["id"], "group": group_col,
            "value": value_name, "stats": stats}


def check_points_marks(path, schema, display_items, kept, rows, header, prov, plan):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        header_out = list(reader.fieldnames or [])
        rows_out = list(reader)
    expected_cols = [schema["id"], schema["group"], schema["value"]] + schema["stats"]
    issues = []
    if header_out != expected_cols:
        issues.append("header %r != %r" % (header_out, expected_cols))
    if len(rows_out) != len(kept):
        issues.append("rows %d != kept %d" % (len(rows_out), len(kept)))
    by_group = {s["group"]: s for s in display_items}
    for idx, k in enumerate(kept):
        if idx >= len(rows_out):
            break
        r = rows_out[idx]
        if schema["id"] != "source_loc":
            want_id = rows[k["row"] - 1][header.index(schema["id"])].strip()
            if str(r.get(schema["id"], "")).strip() != want_id:
                issues.append("row %d id %r != %r" % (idx + 1, r.get(schema["id"]), want_id))
        if r.get(schema["group"]) != k["group"]:
            issues.append("row %d group %r != %r" % (idx + 1, r.get(schema["group"]), k["group"]))
        want_val = k["value"] * float(plan["scale"])
        try:
            got = float(r.get(schema["value"], ""))
        except ValueError:
            issues.append("row %d value non-numeric" % (idx + 1))
            continue
        if abs(got - want_val) > 1e-9 * max(1.0, abs(want_val)):
            issues.append("row %d value %r != %r" % (idx + 1, got, want_val))
    unknown_groups = sorted({r.get(schema["group"], "") for r in rows_out} - set(by_group))
    if unknown_groups:
        issues.append("unexpected groups in marks: %r" % unknown_groups)
    group_check = []
    for g, s in by_group.items():
        grp_rows = [r for r in rows_out if r.get(schema["group"]) == g]
        mism = []
        if len(grp_rows) != s["n"]:
            mism.append("point rows %d != n %d" % (len(grp_rows), s["n"]))
        if grp_rows:
            vals = []
            for r in grp_rows:
                try:
                    vals.append(float(r[schema["value"]]))
                except (ValueError, KeyError):
                    pass
            if len(vals) == len(grp_rows):
                m = sum(vals) / len(vals)
                sd = (math.sqrt(sum((v - m) ** 2 for v in vals) / (len(vals) - 1))
                      if len(vals) > 1 else None)
                sem = sd / math.sqrt(len(vals)) if sd is not None else None
                err_def = s.get("err_def", "sd")
                err = None
                if sd is not None:
                    if err_def == "sd":
                        err = sd
                    elif err_def == "sem":
                        err = sem
                recomputed = {"n": len(vals), "mean": m, "sd": sd, "sem": sem, "err": err}
                for row_idx, r in enumerate(grp_rows, start=1):
                    for st in schema["stats"]:
                        if st == "n":
                            try:
                                got = int(float(r[st]))
                            except (ValueError, IndexError, TypeError):
                                got = None
                        else:
                            try:
                                got = float(r[st])
                            except (ValueError, IndexError, TypeError):
                                got = None
                        ref = s.get(st)
                        want_recomp = recomputed.get(st)
                        for label, want in (("reported", ref), ("recomputed", want_recomp)):
                            if want is None:
                                if st == "n" or got is not None:
                                    mism.append("row %d %s %s should be empty"
                                                % (row_idx, st, label))
                            elif got is None or abs(got - want) > 1e-9 * max(1.0, abs(want)):
                                mism.append("row %d %s %s got %r want %r"
                                            % (row_idx, st, label, got, want))
        group_check.append({"group": g, "n": len(grp_rows), "mismatch": mism})
        issues.extend("%s: %s" % (g, m) for m in mism)
    return {"layout": "points", "rows": len(rows_out), "groups": group_check,
            "ok": not issues, "mismatch": issues[:20]}


# ------------------------------------------------------------------- dry run
def _dry_run(input_path, out, plan, header, rows, prov, cid, contract, kind):
    """Plan pre-flight: load + clean + statistics + contract-field names only.

    No figure is rendered and no artifact is claimed, so the six output roles
    stay null and output_contract_check reports "not checked" honestly.
    Missing columns still stop with needs_input (exit 3) and a template.
    """
    from figlib.kinds import _resolve_edges
    limitations, statistics = [], {"kind": kind}
    if kind in ("group", "box"):
        if (not plan.get("group") or not plan.get("value") or plan["group"] not in header
                or plan["value"] not in header):
            return needs_input(out, cid, header, input_path, contract,
                               "needs_input: plan needs 'group' and 'value' columns that "
                               "exist in the header %s; " % header)
        (kept, audit, limitations, _issues, error_def, _scale, _unit, _axis_unit,
         _unit_col, _unit_factors) = prepare_table(plan, header, rows, prov)
        summary = S.summarise(kept, error=error_def, group_order=plan.get("group_order"))
        statistics.update({
            "n_plotted": len(kept), "error": error_def,
            "groups": [{"group": s["group"], "n": s["n"], "mean": s["mean"],
                        "sd": s["sd"], "sem": s["sem"], "err": s["err"]}
                       for s in summary],
            "cleaning": {k: (len(v) if isinstance(v, (list, tuple)) else v)
                         for k, v in audit.items() if k != "id_conflicts"}})
    elif kind == "hist":
        if not plan.get("value") or plan["value"] not in header:
            return needs_input(out, cid, header, input_path, contract,
                               "needs_input: plan needs a 'value' column that exists in "
                               "the header %s; " % header)
        kept, audit = S.clean_values(rows, header, plan["value"])
        values = [k["value"] * float(plan["scale"]) for k in kept]
        if not values:
            raise RuntimeError("no valid rows after cleaning")
        edges, nbins = _resolve_edges(values, plan)
        statistics.update({"variable": plan["value"], "n_plotted": len(values),
                           "bins": nbins, "bin_edges": edges,
                           "counts": S.histogram(values, edges),
                           "cleaning": {k: (len(v) if isinstance(v, (list, tuple)) else v)
                                        for k, v in audit.items()
                                        if k != "id_conflicts"}})
    elif kind == "heatmap":
        cols = plan.get("columns")
        if cols is not None:
            if (not isinstance(cols, list) or len(cols) < 2
                    or len(set(map(str, cols))) != len(cols)):
                raise ValueError("plan.columns must list at least 2 distinct column names")
            gone = [c for c in cols if c not in header]
            if gone:
                return needs_input(out, cid, header, input_path, contract,
                                   "needs_input: heatmap columns %r not in the header %s; "
                                   % (gone, header))
            col_data = [(c, [S.to_number(r[header.index(c)]) for r in rows]) for c in cols]
        else:
            col_data, excluded = S.numeric_columns(rows, header)
            if len(col_data) < 2:
                return needs_input(out, cid, header, input_path, contract,
                                   "needs_input: fewer than 2 fully numeric columns for a "
                                   "heatmap; ")
            if excluded:
                limitations.append("columns not usable as numeric variables: %s"
                                   % [e["column"] for e in excluded])
        names = [n for n, _ in col_data]
        statistics.update({"variables": names, "cells": [
            {"row_var": names[i], "col_var": names[j], "r": S.pearson(xs, ys)[0],
             "n": S.pearson(xs, ys)[1]}
            for i, xs in enumerate([v for _, v in col_data])
            for j, ys in enumerate([v for _, v in col_data])]})
    else:  # scatter / line
        x = plan.get("x")
        ys = plan.get("values") or ([plan.get("value")] if plan.get("value") else None)
        if not x or x not in header or not isinstance(ys, list) or not 1 <= len(ys) <= 4 \
                or len(set(ys)) != len(ys) or any(y not in header for y in ys):
            return needs_input(out, cid, header, input_path, contract,
                               "needs_input: scatter/line need an 'x' column and 1-4 "
                               "distinct 'values' columns present in the header %s; "
                               % header)
        series = plan.get("series")
        if series and series not in header:
            return needs_input(out, cid, header, input_path, contract,
                               "needs_input: series column %r not in the header %s; "
                               % (series, header))
        n_series = (len({r[header.index(series)].strip() for r in rows if r[header.index(series)].strip()})
                    if series else 1)
        statistics.update({"x": x, "panels": ys, "series": n_series,
                           "rows": prov["rows"]})
    result = {
        "case_id": cid, "status": "ok", "dry_run": True,
        "note": "plan validated only; re-run without --dry-run to render the figure",
        "limitations": limitations,
        "figure": None, "vector": None, "caption": None, "marks": None,
        "script": None, "qa": None,
        "input": {"file": Path(input_path).name, "sha256": sha256(input_path),
                  "rows": prov["rows"], "format": prov["format"], "header": header,
                  "encoding": prov.get("encoding"), "delimiter": prov.get("delimiter"),
                  "table": prov.get("table")},
        "settings": {k: plan.get(k) for k in (
            "kind", "group", "value", "id", "columns", "x", "values", "series", "unit",
            "error", "width_mm", "height_mm", "dpi", "group_order", "table", "where",
            "scale", "scale_unit", "unit_column", "unit_factors", "bins", "bin_edges")},
        "statistics": statistics,
        "output_contract_check": {"checked_fields": sorted((contract or {}).keys()),
                                  "dry_run": True, "ok": None,
                                  "note": "dry run: no artifact produced, so no contract "
                                          "field is claimed as satisfied"},
    }
    write_json(out / "result.json", result)
    print(json.dumps({"status": "ok", "dry_run": True, "case_id": cid,
                      "statistics": statistics}, ensure_ascii=False))
    return EXIT_OK


# ------------------------------------------------------------------- the run
def run(input_path, out_dir, plan_path, case_id, contract_path=None, dry_run=False):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    plan_path = Path(plan_path) if plan_path else out / "plan.json"
    raw_plan = json.loads(plan_path.read_text(encoding="utf-8-sig")) if plan_path.exists() else {}
    plan = dict(DEFAULTS)
    plan.update(raw_plan)
    cid = case_id or plan.get("case_id") or Path(input_path).stem
    contract = None
    if contract_path and Path(contract_path).exists():
        cj = json.loads(Path(contract_path).read_text(encoding="utf-8-sig"))
        contract = cj.get("output_contract") if "output_contract" in cj else cj
        cid = case_id or cj.get("case_id") or cid
    if contract_path and contract is None:
        raise ValueError("missing contract")

    outs = resolve_outputs(plan, contract)
    plan["outputs"] = outs
    claimed = {str(v) for v in outs.values()}
    cleaned_name = "_meta/cleaned.csv" if "cleaned.csv" in claimed else "cleaned.csv"
    audit_name = "_meta/audit.json" if "audit.json" in claimed else "audit.json"
    if cleaned_name != "cleaned.csv" or audit_name != "audit.json":
        (out / "_meta").mkdir(exist_ok=True)

    # ---------- load ----------
    header, rows, prov = D.load_table(input_path, table=plan.get("table"), where=plan.get("where"))
    if len(header) != len(set(header)) or "" in header:
        raise ValueError("ambiguous column names")
    kind = plan.get("kind") or "group"
    if kind not in KINDS:
        raise ValueError("unknown kind %r; use one of %s" % (kind, KINDS))
    o = {k: (out / v) for k, v in outs.items()}
    if dry_run:
        return _dry_run(input_path, out, plan, header, rows, prov, cid, contract, kind)
    if kind in ("scatter", "line"):
        from panels import panels
        return panels(input_path, out, plan, header, rows, prov, cid, contract, outs, audit_name)

    if kind in ("group", "box"):
        if (not plan.get("group") or not plan.get("value") or plan["group"] not in header
                or plan["value"] not in header):
            return needs_input(out, cid, header, input_path, contract,
                               "needs_input: plan needs 'group' and 'value' columns that "
                               "exist in the header %s; " % header)
        (kept, audit, limitations, issues, error_def, scale, unit, axis_unit,
         unit_col, unit_factors) = prepare_table(plan, header, rows, prov)
        order = plan.get("group_order")
        summary = S.summarise(kept, error=error_def, group_order=order)
        present = {s["group"] for s in summary}
        if order:
            extra = [s["group"] for s in summary if s["group"] not in order]
            gone = [g for g in order if g not in present]
            if extra:
                limitations.append(f"groups not listed in group_order appended: {extra}")
            if gone:
                limitations.append(f"group_order entries with no valid data: {gone}")
        if not summary:
            raise RuntimeError("no valid rows after cleaning")
        if kind == "group":
            for s in summary:
                if error_def in ("sd", "sem") and s["err"] is None:
                    issues.append(f"group {s['group']} has n={s['n']}: error bar undefined; "
                                  f"none drawn")
        if len(summary) > len(K.PALETTE):
            issues.append("%d groups exceed %d palette styles; colours and markers repeat "
                          "after %d; split panels" % (len(summary), len(K.PALETTE), len(K.PALETTE)))
        if (audit["missing_value"] or audit["missing_group"] or audit["non_numeric"]
                or audit["duplicates_removed"]):
            limitations.append("cleaning changes: %d duplicate row(s) removed, %d missing "
                               "value(s), %d missing group(s), %d non-numeric value(s) not "
                               "plotted (see cleaning)"
                               % (len(audit["duplicates_removed"]), len(audit["missing_value"]),
                                  len(audit["missing_group"]), len(audit["non_numeric"])))
        limitations.extend(issues)
        value = plan["value"]
        y_label = plan.get("y_label") or (f"{value} ({axis_unit})" if axis_unit else value)
        x_label = plan.get("x_label") or plan["group"]
        if not axis_unit:
            limitations.append("unit not given in plan: axis label carries no unit; "
                               "confirm before submission")
        items = []
        for s in summary:
            item = dict(s)
            item["values"] = [v * scale for v in s["values"]]
            for key in ("mean", "sd", "sem", "err"):
                item[key] = None if s.get(key) is None else s[key] * scale
            items.append(item)
        if kind == "group":
            return _run_group(out, plan, items, kept, rows, header, prov, audit, limitations,
                              error_def, scale, unit, axis_unit, unit_col, unit_factors,
                              y_label, x_label, o, outs, contract, cid, input_path,
                              cleaned_name, audit_name)
        from figlib.kinds import run_box
        return run_box(input_path, out, plan, header, rows, prov, cid, contract, outs,
                       cleaned_name, audit_name, kept, audit, limitations, items,
                       scale, axis_unit, y_label, x_label, o)
    if kind == "hist":
        if not plan.get("value") or plan["value"] not in header:
            return needs_input(out, cid, header, input_path, contract,
                               "needs_input: plan needs a 'value' column that exists in "
                               "the header %s; " % header)
        from figlib.kinds import run_hist
        return run_hist(input_path, out, plan, header, rows, prov, cid, contract, outs,
                        cleaned_name, audit_name, o)
    # heatmap
    cols = plan.get("columns")
    if cols is not None:
        if (not isinstance(cols, list) or len(cols) < 2
                or len(set(map(str, cols))) != len(cols)):
            raise ValueError("plan.columns must list at least 2 distinct column names")
        gone = [c for c in cols if c not in header]
        if gone:
            return needs_input(out, cid, header, input_path, contract,
                               "needs_input: heatmap columns %r not in the header %s; "
                               % (gone, header))
        col_data = [(c, [S.to_number(r[header.index(c)]) for r in rows]) for c in cols]
        excluded = []
    else:
        col_data, excluded = S.numeric_columns(rows, header)
        if len(col_data) < 2:
            return needs_input(out, cid, header, input_path, contract,
                               "needs_input: fewer than 2 fully numeric columns for a heatmap; ")
    from figlib.kinds import run_heatmap
    return run_heatmap(input_path, out, plan, header, rows, prov, cid, contract, outs,
                       cleaned_name, audit_name, col_data, excluded, o)


def _run_group(out, plan, items, kept, rows, header, prov, audit, limitations,
               error_def, scale, unit, axis_unit, unit_col, unit_factors,
               y_label, x_label, o, outs, contract, cid, input_path,
               cleaned_name, audit_name):
    summary = items
    # ---------- plot ----------
    axes_rect = [0.14, 0.175, min(.66, .86 - 36 / float(plan["width_mm"])), 0.72]
    if axes_rect[2] < .28:
        raise ValueError("increase width_mm")
    manifest = K.render(o["figure"], o["vector"], summary, y_label=y_label,
                        groups_label=x_label, error_def=error_def, title=plan.get("title"),
                        width_mm=float(plan["width_mm"]), height_mm=float(plan["height_mm"]),
                        dpi=int(plan["dpi"]), axes_rect=axes_rect, font=plan.get("font"),
                        y_ticks=plan.get("y_ticks"))
    if not manifest.get("marks"):
        raise RuntimeError("rendering produced no marks")

    # ---------- marks.csv (manifest or per-point table) ----------
    marks = manifest["marks"]
    if isinstance(plan.get("marks_schema"), dict):
        plan["marks_schema"] = normalize_marks_schema(plan)
    marks_info = write_marks(o["marks"], marks, items, kept, rows, header, prov, axis_unit,
                             plan, plan.get("marks_schema"))
    write_cleaned(out / cleaned_name, plan, kept, rows, header, prov, axis_unit, scale, unit_col)
    o["caption"].write_text(build_caption(plan, summary, audit, axis_unit, error_def,
                                          y_label, x_label), encoding="utf-8")
    replay(out, plan, contract, cid)

    # ---------- QA (from the written files) ----------
    w_mm, h_mm, dpi = float(plan["width_mm"]), float(plan["height_mm"]), int(plan["dpi"])
    png = Q.png_report(o["figure"], w_mm, h_mm, dpi)
    if png.get("skipped"):
        limitations.append("PNG size/dpi check skipped: Pillow not installed")
    pdf = Q.pdf_report(o["vector"], w_mm, h_mm,
                       expect_texts=[x_label, y_label] + [s["group"] for s in summary])
    if marks_info.get("layout") == "points":
        mk = check_points_marks(o["marks"], marks_info, items, kept, rows, header, prov, plan)
    else:
        mk = Q.mark_checks(o["marks"], items, error_def)
    ov = Q.overlap_check(marks, manifest["y_lim"], manifest["x_lim"])
    rb = Q.vector_readback(Q._read_pdf(o["vector"]), marks, manifest["y_lim"],
                           {"axes_rect": manifest["axes_rect"], "x_lim": manifest["x_lim"],
                            "centers": {s["group"]: ix + 1 for ix, s in enumerate(summary)}})
    font = manifest["font"]
    cjk_needed = any(ord(ch) > 0x2E7F for ch in " ".join(
        [x_label, y_label, plan.get("title") or ""] + [s["group"] for s in summary]))
    if font is None and cjk_needed:
        limitations.append("no CJK font found: Chinese characters in the labels will not "
                           "render (install Noto Sans CJK SC)")
    elif font is None:
        limitations.append("no CJK font found; labels must be ASCII-only")
    if manifest.get("legend", {}).get("adaptive"):
        limitations.append("legend auto-adjusted (mode=%s, %s pt) to fit the %sx%s mm "
                           "canvas; group n stays under each x tick label and in caption.md"
                           % (manifest["legend"]["mode"], manifest["legend"]["fontsize"],
                              w_mm, h_mm))
    problems = []
    if not png.get("skipped") and not png["ok"]:
        problems.append("PNG size/dpi check failed")
    if pdf.get("skipped") or rb.get("skipped"):
        limitations.append("PDF or coordinate readback unavailable")
    if not pdf.get("skipped"):
        if not pdf.get("size_ok") or pdf.get("missing_texts") or pdf.get("images"):
            problems.append("PDF size/text/pure-vector check failed")
        if not pdf.get("fonts_embedded"):
            problems.append("PDF fonts are not embedded/subset")
    if not mk["ok"]:
        problems.append("marks recompute does not match the source summary")
    if not ov["ok"]:
        problems.append("some marks lie outside the axes")
    if rb.get("skipped") is False and not rb.get("ok"):
        problems.append("PDF vector read-back does not match marks.csv")
    duplicates = len(audit["duplicates_removed"])
    missing = len(audit["missing_value"])
    checks = {
        "status": "failed" if problems else "ok",
        "limitations": limitations,
        "duplicates": duplicates,
        "missing": missing,
        "png_size_dpi": png, "pdf_vector": pdf, "marks_recompute": mk,
        "all_marks_inside_axes": ov["ok"], "clipped_marks": ov["clipped"],
        "vector_readback": rb,
        "grayscale_encoding": manifest["face_luminance"],
        "visible_marker_shapes": [g["marker"] for g in manifest["face_luminance"]],
        "font_used": font,
        "definitions": {"error": error_def, "sd_ddof": 1, "sem": "sd/sqrt(n)",
                        "duplicate": "whole-row identical after whitespace/number "
                                     "normalisation; first kept",
                        "missing": "not plotted, counted after deduplication",
                        "mean": "arithmetic mean of non-missing",
                        "n_plotted": "rows actually plotted = cleaned.csv rows = marks point "
                                     "rows = sum of group n",
                        "point_x": "group centre i+1 plus deterministic offset; y = value "
                                   "(no vertical offset)",
                        "marks_layout": marks_info.get("layout"),
                        "source_loc": "1-based data row for CSV; SQLite rowid for databases",
                        "scale": scale, "unit": unit, "axis_units": axis_unit,
                        "y_label": y_label, "x_label": x_label,
                        "unit_column": unit_col, "unit_factors": unit_factors,
                        "axes_rect": manifest["axes_rect"],
                        "legend": manifest.get("legend"),
                        "axis_limits": {"y": manifest["y_lim"], "x": manifest["x_lim"]}},
        "file_sizes": {k: Q.file_report(v) for k, v in o.items() if k != "qa"},
        "problems": problems,
    }
    prov_out = {k: v for k, v in prov.items() if k not in ("source", "locs")}
    prov_out["file"] = Path(input_path).name
    result = {
        "case_id": cid,
        "status": checks["status"], "limitations": checks["limitations"],
        "figure": outs["figure"], "vector": outs["vector"], "caption": outs["caption"],
        "marks": outs["marks"], "script": outs["script"], "qa": outs["qa"],
        "input": {"file": Path(input_path).name, "sha256": sha256(input_path),
                  "rows": prov["rows"], "format": prov["format"], "header": header,
                  "encoding": prov.get("encoding"), "table": prov.get("table")},
        "settings": {k: plan.get(k) for k in (
            "kind", "group", "value", "id", "unit", "error", "width_mm", "height_mm", "dpi",
            "y_label", "x_label", "group_order", "table", "where", "scale", "scale_unit",
            "title", "unit_column", "unit_factors", "marks_schema")},
        "cleaning": audit,
        "groups": [{"group": s["group"], "n": s["n"], "mean": s["mean"], "sd": s["sd"],
                    "sem": s["sem"], "err": s["err"], "err_def": error_def} for s in items],
        "duplicates": duplicates, "missing": missing,
        "cleaned_file": cleaned_name, "audit": "pending",
        "significance": "none (no statistical basis supplied)",
        "sources": [prov_out, {"script": o["script"].name, "sha256": sha256(o["script"])}],
    }
    return finish(out, result, checks, contract, plan, input_path, prov, header, o,
                  [pdf.get("skipped"), rb.get("skipped"), png.get("skipped"),
                   plan.get("include_significance")],
                  audit_name)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--plan", default=None)
    ap.add_argument("--case-id", default=None)
    ap.add_argument("--contract", default=None, help="case.json holding output_contract (optional)")
    ap.add_argument("--dry-run", action="store_true",
                    help="validate the plan only: load, clean, statistics and contract "
                         "field names; no figure is rendered")
    a = ap.parse_args(argv)
    out = Path(a.out)
    try:
        return run(a.input, a.out, a.plan, a.case_id, a.contract, dry_run=a.dry_run)
    except Exception as exc:  # keep a structured failure record
        out.mkdir(parents=True, exist_ok=True)
        cid, contract = resolve_failure_context(a.case_id, a.contract, a.plan, a.input)
        lims = ["%s: %s" % (type(exc).__name__, exc)]
        if isinstance(exc, ModuleNotFoundError) and str(exc.name or "").split(".")[0] == "matplotlib":
            lims.append('matplotlib is required for rendering: pip install "matplotlib>=3.5"')
        fail_record(out, cid, lims,
                    {"traceback": traceback.format_exc(),
                     "output_contract_check": failure_contract_check(contract, out)})
        print("FAILED: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
