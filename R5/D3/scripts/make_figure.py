#!/usr/bin/env python3
"""make_figure.py -- turn a CSV/SQLite table into a traceable figure package.

    python make_figure.py --input data.csv --out out/ --plan plan.json

Everything the caller decides is passed as JSON (see DEFAULTS): column names,
unit, error definition, export size, labels.  If --plan is missing or names
columns that are not in the real header, a template plan is written from the
header and the run stops with status "needs_input"; fill it in and re-run.

Outputs (all under --out, paths in result.json are file names relative to it):
    figure.png  figure.pdf  caption.md  marks.csv  cleaned.csv  plot.py
    export.json (= qa)  result.json  plan.json  audit.json (independent re-run)
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
import traceback, math, shutil
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from figlib import data as D  # noqa: E402
from figlib import stats as S  # noqa: E402
from figlib import qa as Q  # noqa: E402
from figlib import kit as K  # noqa: E402

DEFAULTS = {
    "case_id": None, "input": None, "table": None, "where": None,
    "group": "group", "value": "value", "id": None, "group_order": None,
    "label": None, "unit": None, "y_label": None, "x_label": "Group",
    "error": "sd", "title": None, "width_mm": 150.0, "height_mm": 95.0, "dpi": 300,
    "scale": 1.0, "scale_unit": None, "unit_column": None, "unit_factors": None,
    "include_significance": False, "font": None, "y_ticks": None,
    "marks_schema": None,
    "outputs": {"figure": "figure.png", "vector": "figure.pdf", "caption": "caption.md",
                "marks": "marks.csv", "script": "plot.py", "qa": "export.json"},
}
CONTRACT_KEYS = ("case_id", "status", "limitations", "figure", "vector", "caption", "marks", "script", "qa")


def fmt_sig(value, sig=12):
    """Plain decimal rounded to at least `sig` significant digits (half-even)."""
    if value is None:
        return ""
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return ""
    if not d.is_finite():
        return ""
    if d == 0:
        return "0." + "0" * sig
    exp = d.adjusted()
    q = Decimal(1).scaleb(exp - (sig - 1))
    dq = d.quantize(q, rounding=ROUND_HALF_EVEN)
    return format(dq, "f")
REQUIRED_ERROR = {"sd": "sample standard deviation", "sem": "standard error of the mean"}


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return "sha256:" + h.hexdigest()


def write_json(path, obj):
    Path(path).write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def template_plan(headers, input_path, case_id):
    return {"_comment": "Fill in group/value/id/unit and the labels, then re-run.",
            "case_id": case_id or Path(input_path).stem, "input": Path(input_path).name,
            "group": headers[0], "value": headers[1] if len(headers) > 1 else None,
            "id": headers[0], "unit": None, "error": "sd",
            "x_label": None, "y_label": None, "include_significance": False,
            "width_mm": 150.0, "height_mm": 95.0, "dpi": 300, "_headers": headers}


def build_caption(plan, summary, audit, axis_unit, error_def, y_label, x_label):
    value = plan["value"]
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


def contract_check(contract, res, out):
    """Validate the produced root fields against the case output_contract."""
    missing, bad = [], []
    for k, spec in (contract or {}).items():
        if k not in res:
            missing.append(k)
            continue
        if not isinstance(spec,dict):bad.append(k);continue
        v, t = res[k], spec.get("type")
        if t in ("boolean","object","integer") and type(v) is not {"boolean":bool,"object":dict,"integer":int}[t]:bad.append(k)
        if t == "string" and not isinstance(v, str):
            bad.append(k)
        elif t == "array" and not isinstance(v, list):
            bad.append(k)
        elif t == "path":
            want = spec.get("value")
            if isinstance(v, str) and want and v != want:
                bad.append(k)
            if not isinstance(v, str) or not (out / v).is_file():
                bad.append(k)
        elif t == "number" and not isinstance(v, (int, float)):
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
    """Recover the real case_id and output_contract after a failed run.

    Priority for case_id: --case-id > case.json["case_id"] > plan.json["case_id"]
    > input file name.  The contract is taken from --contract (its
    "output_contract" member when present) and is only used for reporting here.
    """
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


def failure_contract_check(contract, out):
    """Contract report for a failed run: no artifact exists yet, so the fields
    of the case output_contract cannot be satisfied."""
    if not isinstance(contract, dict) or not contract:
        return {"checked_fields": [], "missing": [], "bad": [], "ok": False,
                "produced": sorted(p.name for p in out.iterdir() if p.is_file()),
                "note": "no --contract supplied; no output_contract field could be checked"}
    fields = sorted(contract.keys())
    return {"checked_fields": fields, "missing": fields, "bad": [], "ok": False,
            "produced": sorted(p.name for p in out.iterdir() if p.is_file()),
            "note": "run failed before the outputs were written; no contract field is satisfied"}


def fail_record(out, case_id, lims, extra=None):
    rec = {"case_id": case_id, "status": "failed", "limitations": lims,
           "figure": None, "vector": None, "caption": None, "marks": None,
           "script": None, "qa": None, "groups": [], "sources": []}
    rec.update(extra or {})
    write_json(out / "result.json", rec)
    return rec


def replay(out,plan,contract,cid):
    dest=out/"replay"
    if dest.resolve()==HERE:raise ValueError("replay to a fresh output directory")
    shutil.copytree(HERE,dest,dirs_exist_ok=True,ignore=shutil.ignore_patterns("__pycache__","*.pyc"))
    write_json(out/"recipe.json",{k:v for k,v in plan.items() if k!="input"})
    write_json(out/"case-lock.json",{"case_id":cid,"output_contract":contract or {}})
    (out/plan["outputs"]["script"]).write_text("""import sys, subprocess
from pathlib import Path
base=Path(__file__).resolve().parent
raise SystemExit(subprocess.call([sys.executable,"-B",str(base/"replay/make_figure.py"),"--plan",str(base/"recipe.json"),"--contract",str(base/"case-lock.json"),*sys.argv[1:]]))
""",encoding="utf8")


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
    id_col = raw.get("id") or plan.get("id")
    group_col = raw.get("group") or plan["group"]
    value_name = raw.get("value") or plan["value"]
    return {"layout": "points", "id": id_col or "source_loc", "group": group_col,
            "value": value_name, "stats": stats}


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
    id_col = schema.get("id") or plan.get("id")
    if id_col == "source_loc":
        id_col = None
    if id_col and id_col not in header:
        raise S.MissingColumnError("marks_schema.id column %r not in header %s" % (id_col, header))
    group_col = schema.get("group") or plan["group"]
    if group_col not in header:
        raise S.MissingColumnError("marks_schema.group column %r not in header %s" % (group_col, header))
    value_name = schema.get("value") or plan["value"]
    stats = list(schema.get("stats") or ["n", "mean", "sem"])
    allowed = {"n", "mean", "sd", "sem", "err"}
    bad = [s for s in stats if s not in allowed]
    if bad:
        raise ValueError("unknown marks stats %r (allowed: %s)" % (bad, sorted(allowed)))
    id_name = schema.get("id") or id_col or "source_loc"
    by_group = {s["group"]: s for s in display_items}
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([id_name, group_col, value_name] + stats)
        for k in kept:
            s = by_group[k["group"]]
            ident = (rows[k["row"] - 1][header.index(id_col)].strip() if id_col
                     else prov["locs"][k["row"] - 1])
            out_row = [ident, k["group"], fmt_sig(k['value'] * float(plan['scale']))]
            for st in stats:
                if st == "n":
                    out_row.append(str(s["n"]))
                else:
                    val = s.get(st)
                    out_row.append("" if val is None else fmt_sig(val))
            w.writerow(out_row)
    return {"layout": "points", "id": id_name, "group": group_col,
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
        try:
            vals = [float(r[schema["value"]]) for r in grp_rows]
        except ValueError:
            vals = []
        if vals:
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
                    ref = s.get("err") if st == "err" else s.get(st)
                    want_recomp = recomputed.get(st)
                    for label, want in (("reported", ref), ("recomputed", want_recomp)):
                        if want is None:
                            if st == "n" or got is not None:
                                mism.append("row %d %s %s should be empty" % (row_idx, st, label))
                        elif got is None or abs(got - want) > 1e-9 * max(1.0, abs(want)):
                            mism.append("row %d %s %s got %r want %r"
                                        % (row_idx, st, label, got, want))
        group_check.append({"group": g, "n": len(grp_rows), "mismatch": mism})
        issues.extend("%s: %s" % (g, m) for m in mism)
    return {"layout": "points", "rows": len(rows_out), "groups": group_check,
            "ok": not issues, "mismatch": issues[:20]}


def apply_contract_aliases(contract, result, out):
    if not isinstance(contract, dict):
        return
    files = {p.name for p in out.iterdir() if p.is_file()}
    for key, spec in contract.items():
        if key in result:
            continue
        if isinstance(spec, dict) and spec.get("type") == "path":
            value = spec.get("value")
            if isinstance(value, str) and value in files:
                result[key] = value

def run(input_path, out_dir, plan_path, case_id, contract_path=None):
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

    if contract_path and contract is None:raise ValueError("missing contract")
    outs = dict(DEFAULTS["outputs"])
    outs.update(plan.get("outputs") or {})
    for key,spec in (contract or {}).items():
        if key in outs and isinstance(spec,dict) and spec.get("type")=="path" and spec.get("value"):
            outs[key]=spec["value"]
    reserved={"cleaned.csv","result.json","audit.json","recipe.json","case-lock.json","replay","qa.json"}
    if set(outs)!=set(DEFAULTS["outputs"]) or len({v.casefold() for v in outs.values()})!=len(outs):raise ValueError("invalid or duplicate output names")
    for key,name in outs.items():
        if Path(name).name!=name or "/" in name or chr(92) in name or ":" in name or name.casefold() in reserved or not name or name in (".",".."):raise ValueError("unsafe output name")
        if key in ("script","vector","figure","marks","qa") and Path(name).suffix.lower()!=Path(DEFAULTS["outputs"][key]).suffix:raise ValueError("wrong output extension")
    plan["outputs"]=outs
    # ---------- load ----------
    header, rows, prov = D.load_table(input_path, table=plan.get("table"), where=plan.get("where"))
    if len(header)!=len(set(header)) or "" in header:raise ValueError("ambiguous column names")
    if plan.get("kind","group")!="group":
        from panels import panels
        return panels(input_path,out,plan,header,rows,prov,cid,contract)
    if (not plan.get("group") or not plan.get("value") or plan["group"] not in header
            or plan["value"] not in header):
        if plan_path.exists():
            plan_path = out / "plan.template.json"
        tpl = template_plan(header, Path(input_path).name, cid)
        tpl["case_id"] = cid
        write_json(plan_path, tpl)
        rec = fail_record(out, cid, [
            f"needs_input: plan needs 'group' and 'value' columns that exist in the header {header}; "
            f"a template was written to {plan_path.name}"],
            {"figure": None, "vector": None, "caption": None, "marks": None, "script": None,
             "qa": None, "plan_file": plan_path.name, "sources": [prov]})
        rec["status"] = "needs_input"
        write_json(out / "result.json", rec)
        print(json.dumps({"status": "needs_input", "plan": str(plan_path), "header": header}, ensure_ascii=False))
        return 0
    if plan.get("id") and plan["id"] not in header:
        raise S.MissingColumnError("id column %r not in header %s" % (plan["id"], header))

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

    # ---------- clean + summarise ----------
    kept, audit = S.clean(rows, header, plan["group"], plan["value"], id_col=plan.get("id"))
    for item in audit["duplicates_removed"] + audit["missing_value"] + audit["missing_group"] + audit["non_numeric"]:
        item["source_loc"] = prov["locs"][item["row"] - 1] if item["row"] - 1 < len(prov["locs"]) else None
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
    # n_plotted counts the rows that really reach cleaned.csv / marks.csv / the
    # figure, i.e. after whole-row de-duplication, missing/non-numeric removal
    # and per-row unit filtering.  audit.py recomputes the same number.
    audit["n_plotted"] = len(kept)
    if audit["id_conflicts"]:
        issues.append("%d id value(s) appear on rows with different content; all kept (%s)"
                      % (len(audit["id_conflicts"]), ", ".join(sorted({c["id"] for c in audit["id_conflicts"]}))[:120]))
    order = plan.get("group_order")
    summary = S.summarise(kept, error=error_def, group_order=order)
    present = {s["group"] for s in summary}
    if order:
        extra = [s["group"] for s in summary if s["group"] not in order]
        missing = [g for g in order if g not in present]
        if extra:
            limitations.append(f"groups not listed in group_order appended: {extra}")
        if missing:
            limitations.append(f"group_order entries with no valid data: {missing}")
    if not summary:
        raise RuntimeError("no valid rows after cleaning")
    for s in summary:
        if error_def in ("sd", "sem") and s["err"] is None:
            issues.append(f"group {s['group']} has n={s['n']}: error bar undefined; none drawn")
    if len(summary) > len(K.PALETTE):
        issues.append("%d groups exceed %d palette styles; colours and markers repeat after %d; split panels"
                      % (len(summary), len(K.PALETTE), len(K.PALETTE)))
    if audit["missing_value"] or audit["missing_group"] or audit["non_numeric"] or audit["duplicates_removed"]:
        limitations.append("cleaning changes: %d duplicate row(s) removed, %d missing value(s), "
                           "%d missing group(s), %d non-numeric value(s) not plotted (see cleaning)"
                           % (len(audit["duplicates_removed"]), len(audit["missing_value"]),
                              len(audit["missing_group"]), len(audit["non_numeric"])))
    limitations.extend(issues)

    value = plan["value"]
    y_label = plan.get("y_label") or (f"{value} ({axis_unit})" if axis_unit else value)
    x_label = plan.get("x_label") or plan["group"]
    if not axis_unit:
        limitations.append("unit not given in plan: axis label carries no unit; confirm before submission")

    # ---------- plot ----------
    o = {k: (out / v) for k, v in outs.items()}
    axes_rect = [0.14, 0.175, min(.66, .86 - 36 / float(plan["width_mm"])), 0.72]
    if axes_rect[2] < .28:
        raise ValueError("increase width_mm")
    items = []
    for s in summary:
        item = dict(s)
        item["values"] = [v * scale for v in s["values"]]
        for key in ("mean", "sd", "sem", "err"):
            item[key] = None if s.get(key) is None else s[key] * scale
        items.append(item)
    manifest = K.render(o["figure"], o["vector"], items, y_label=y_label,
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
    marks_info = write_marks(o["marks"], marks, items, kept, rows, header, prov, axis_unit, plan,
                             plan.get("marks_schema"))
    # ---------- cleaned.csv ----------
    with open(out / "cleaned.csv", "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        head = [plan["group"], plan["value"]]
        if unit_col:
            head += [unit_col, "unit_factor"]
        head += ["_source_loc", "_cleaned_row", "_raw_value", "_display_value", "_display_unit"]
        w.writerow(head)
        for i, k in enumerate(kept, start=1):
            row_out = [k["group"], fmt_sig(k["value"])]
            if unit_col:
                row_out += [k.get("source_unit", ""), fmt_sig(k.get('unit_factor', ''))]
            row_out += [prov["locs"][k["row"] - 1], i, rows[k["row"]-1][header.index(plan["value"])],
                        fmt_sig(k['value']*scale), axis_unit]
            w.writerow(row_out)
    # ---------- caption + self-contained plotting code ----------
    o["caption"].write_text(build_caption(plan, summary, audit, axis_unit, error_def, y_label, x_label),
                            encoding="utf-8")
    replay(out,plan,contract,cid)

    # ---------- QA (from the written files) ----------
    w_mm, h_mm, dpi = float(plan["width_mm"]), float(plan["height_mm"]), int(plan["dpi"])
    png = Q.png_report(o["figure"], w_mm, h_mm, dpi)
    pdf = Q.pdf_report(o["vector"], w_mm, h_mm, expect_texts=[x_label, y_label] + [s["group"] for s in summary])
    if marks_info.get("layout") == "points":
        mk = check_points_marks(o["marks"], marks_info, items, kept, rows, header, prov, plan)
    else:
        mk = Q.mark_checks(o["marks"], items, error_def)
    ov = Q.overlap_check(marks, manifest["y_lim"], manifest["x_lim"])
    rb = Q.vector_readback(Q._read_pdf(o["vector"]), marks, manifest["y_lim"],
                           {"axes_rect": manifest["axes_rect"], "x_lim": manifest["x_lim"],
                            "centers": {s["group"]: ix + 1 for ix, s in enumerate(summary)}})
    font = manifest["font"]
    cjk_needed = any(ord(ch) > 0x2E7F for ch in " ".join([x_label, y_label, plan.get("title") or ""] + [s["group"] for s in summary]))
    if font is None and cjk_needed:
        limitations.append("no CJK font found: Chinese characters in the labels will not render (install Noto Sans CJK SC)")
    elif font is None:
        limitations.append("no CJK font found; labels must be ASCII-only")
    problems = []
    if not png["ok"]:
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
                        "duplicate": "whole-row identical after whitespace/number normalisation; first kept",
                        "missing": "not plotted, counted after deduplication", "mean": "arithmetic mean of non-missing",
                        "n_plotted": "rows actually plotted = cleaned.csv rows = marks point rows = sum of group n",
                        "point_x": "group centre i+1 plus deterministic offset; y = value (no vertical offset)",
                        "point_jitter": "x = i+1 + (-1 if j is even else +1) * (0.145 + 0.17*(j//2)/max(1,(n-1)//2)), j=0..n-1",
                        "marks_layout": marks_info.get("layout"),
                        "source_loc": "1-based data row for CSV; SQLite rowid for databases",
                        "scale": scale, "unit": unit, "axis_units": axis_unit, "y_label": y_label, "x_label": x_label,
                        "unit_column": unit_col, "unit_factors": unit_factors,
                        "axes_rect": manifest["axes_rect"],
                        "axis_limits": {"y": manifest["y_lim"], "x": manifest["x_lim"]}},
        "file_sizes": {k: Q.file_report(v) for k, v in o.items() if k!="qa"},
        "problems": problems,
    }
    prov_out = {k: v for k, v in prov.items() if k not in ("source", "locs")}
    prov_out["file"] = Path(input_path).name
    export_payload = {**checks, "input": {"file": Path(input_path).name, "sha256": sha256(input_path),
                                          "rows": prov["rows"], "format": prov["format"],
                                          "header": header}}
    write_json(out / "qa.json", checks)
    write_json(o["qa"], export_payload)
    status = checks["status"]

    # ---------- result.json (every output_contract root field) ----------
    result = {
        "case_id": cid,
        "status": status, "limitations": checks["limitations"],
        "figure": outs["figure"], "vector": outs["vector"], "caption": outs["caption"],
        "marks": outs["marks"], "script": outs["script"], "qa": outs["qa"],
        "input": {"file": Path(input_path).name, "sha256": sha256(input_path), "rows": prov["rows"],
                  "format": prov["format"], "header": header, "encoding": prov.get("encoding"),
                  "table": prov.get("table")},
        "settings": {k: plan.get(k) for k in ("group", "value", "id", "unit", "error", "width_mm",
                                              "height_mm", "dpi", "y_label", "x_label", "group_order",
                                              "table", "where", "scale", "scale_unit", "title",
                                              "unit_column", "unit_factors", "marks_schema")},
        "cleaning": audit,
        "groups": [{"group": s["group"], "n": s["n"], "mean": s["mean"], "sd": s["sd"],
                    "sem": s["sem"], "err": s["err"], "err_def": error_def} for s in items],
        "duplicates": duplicates, "missing": missing,
        "cleaned_file": "cleaned.csv", "audit": "audit.json",
        "significance": "none (no statistical basis supplied)",
        "sources": [prov_out, {"script": o["script"].name, "sha256": sha256(o["script"])}],
    }
    # audit.json is produced by an independent recomputation after result.json exists
    result["audit"] = "pending"
    write_json(out / "result.json", result)
    import audit as AUD
    rep = AUD.audit(input_path, out)
    write_json(out / "audit.json", rep)
    result["audit"] = "audit.json"
    result["audit_ok"] = rep["ok"]
    result["audit_issues"] = rep["issues"]
    if not rep["ok"]:
        problems.append("independent audit failed: " + "; ".join(rep["issues"][:5]))
        result["status"] = checks["status"] = "failed"
        result["limitations"] = result["limitations"] + problems
    if result["status"] != "failed" and (pdf.get("skipped") or rb.get("skipped") or plan.get("include_significance")):
        result["status"] = "partial"
    if contract is not None:
        apply_contract_aliases(contract, result, out)
        cc = contract_check(contract, result, out)
        result["output_contract_check"] = cc
        if not cc["ok"]:
            if result["status"] != "failed":
                result["status"] = "partial"
            result["limitations"] = result["limitations"] + ["output_contract check failed: %s" % cc]
    write_json(out / "result.json", result)
    checks.update(status=result["status"], limitations=result["limitations"])
    export_payload = {**checks, "input": {"file": Path(input_path).name, "sha256": sha256(input_path),
                                          "rows": prov["rows"], "format": prov["format"],
                                          "header": header}}
    write_json(out/"qa.json", checks)
    write_json(o["qa"], export_payload)
    print(json.dumps({"status": result["status"], "out": str(out), "groups": result["groups"],
                      "limitations": result["limitations"]}, ensure_ascii=False))
    return 0 if result["status"] in ("ok", "partial") else 1


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--plan", default=None)
    ap.add_argument("--case-id", default=None)
    ap.add_argument("--contract", default=None, help="case.json holding output_contract (optional)")
    a = ap.parse_args(argv)
    out = Path(a.out)
    try:
        return run(a.input, a.out, a.plan, a.case_id, a.contract)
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