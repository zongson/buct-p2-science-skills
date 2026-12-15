#!/usr/bin/env python3
"""D4 · SQLite lab alignment and group statistics.

Auto-detects (or accepts via --config) a main measurement table and a lookup
table in SQLite, removes exact duplicate rows in each table, verifies key
uniqueness, performs a one-to-one inner join without many-to-many expansion,
converts units (e.g. A -> mA), computes per-group n / mean / sample SD, draws a
mean +/- sample SD PNG, and writes portable audit/report/result/run evidence.
"""
import argparse
import csv
import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import sys
import time
import traceback
from collections import OrderedDict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
from pathlib import Path

VERSION = "2.2.0"

DEFAULT_CONFIG = {
    "db_name": None,
    "main_table": None,
    "lookup_table": None,
    "key": None,
    "lookup_key": None,
    "value": None,
    "lot": None,
    "source_unit": None,
    "target_unit": None,
    "conversion_factor": None,
    "clean_columns": None,
    "summary_columns": None,
    "value_label": None,
    "lot_order": None,
    "strict": False,
}

UNIT_FACTORS = {
    "A": ("current", Decimal(1)), "mA": ("current", Decimal("0.001")),
    "uA": ("current", Decimal("0.000001")), "µA": ("current", Decimal("0.000001")),
    "μA": ("current", Decimal("0.000001")), "kA": ("current", Decimal(1000)),
    "V": ("voltage", Decimal(1)), "mV": ("voltage", Decimal("0.001")),
    "kV": ("voltage", Decimal(1000)),
    "W": ("power", Decimal(1)), "mW": ("power", Decimal("0.001")),
    "kW": ("power", Decimal(1000)),
    "g": ("mass", Decimal(1)), "mg": ("mass", Decimal("0.001")), "kg": ("mass", Decimal(1000)),
    "m": ("length", Decimal(1)), "cm": ("length", Decimal("0.01")),
    "mm": ("length", Decimal("0.001")), "km": ("length", Decimal(1000)),
}

MATPLOTLIB_INSTALL_HINT = 'matplotlib not installed; figure skipped. Install with: pip install "matplotlib>=3.5"'


def load_matplotlib():
    """Import matplotlib lazily so a missing optional dependency never aborts the analysis.

    Returns (pyplot_module, None) on success or (None, reason) when the figure
    cannot be produced. The caller must degrade honestly: keep every table and
    audit artefact, set `figure` to null and downgrade `status` to "partial".
    """
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
    except ImportError as exc:
        if "matplotlib" in str(exc):
            return None, MATPLOTLIB_INSTALL_HINT
        return None, "matplotlib import failed: %s: %s" % (type(exc).__name__, exc)
    except Exception as exc:
        return None, "matplotlib import failed: %s: %s" % (type(exc).__name__, exc)
    return plt, None


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_null(v):
    return v is None or (isinstance(v, str) and v.strip() == "")


def to_decimal(v):
    """Return (Decimal, error). Never strips unit text or imputes."""
    if is_null(v):
        return None, "missing"
    if isinstance(v, bool):
        return None, "bool_type"
    if isinstance(v, int):
        return Decimal(v), None
    if isinstance(v, float):
        if not math.isfinite(v):
            return None, "non_finite"
        return Decimal(str(v)), None
    s = str(v).strip()
    if "," in s and "." not in s:
        s2 = s.replace(",", ".")
    else:
        s2 = s
    if not re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$", s2):
        return None, "non_numeric"
    try:
        d = Decimal(s2)
    except InvalidOperation:
        return None, "non_numeric"
    if not d.is_finite():
        return None, "non_finite"
    return d, None


def fmt_sig_decimal(d, sig=10):
    """Plain decimal rounded to `sig` significant digits (half-even)."""
    d = Decimal(d)
    if d == 0:
        return "0." + "0" * sig
    exp = d.adjusted()
    q = Decimal(1).scaleb(exp - (sig - 1))
    dq = d.quantize(q, rounding=ROUND_HALF_EVEN)
    return format(dq, "f")


def fmt_float(x, sig=10):
    if x is None:
        return ""
    return "%.*g" % (sig, x)


def quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'


def sql_literal(s):
    return "'" + str(s).replace("'", "''") + "'"


def read_json(path):
    with open(path, "r", encoding="utf-8-sig") as fh:
        return json.load(fh)


def read_text(path):
    raw = Path(path).read_bytes()
    for enc in ("utf-8-sig", "gb18030", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def parse_csv_columns(task_text, csv_name):
    if not task_text:
        return None
    pat = re.escape(csv_name) + r"\s*列\s*(?:为|是|[:：])?\s*([A-Za-z0-9_ ,]+)"
    m = re.search(pat, task_text)
    if not m:
        return None
    parts = [p.strip() for p in m.group(1).split(",") if p.strip()]
    return parts if len(parts) >= 2 else None


def infer_source_unit(value_col, cfg):
    if cfg.get("source_unit"):
        return str(cfg["source_unit"])
    raw = str(value_col)
    n = raw.casefold()
    suffix_map = {
        "ma": "mA", "ua": "uA", "µa": "µA", "μa": "μA", "ka": "kA", "a": "A",
        "mv": "mV", "kv": "kV", "v": "V", "mw": "mW", "kw": "kW", "w": "W",
        "mg": "mg", "kg": "kg", "g": "g", "mm": "mm", "cm": "cm", "km": "km", "m": "m",
    }
    tokens = [t for t in re.split(r"[_\-\s]+", raw) if t]
    if n in suffix_map:
        return suffix_map[n]
    if len(tokens) > 1:
        last = tokens[-1].casefold()
        if last in suffix_map:
            # require a quantity-like prefix to avoid treating an arbitrary token as a unit
            prefix = "_".join(tokens[:-1]).casefold()
            if any(w in prefix for w in ("volt", "amp", "curr", "power", "mass", "weight",
                                         "length", "dist", "temp", "freq", "res", "press")):
                return suffix_map[last]
    if "ampere" in n or "current" in n or n in ("a", "amp", "amps"):
        return "A"
    if "milliampere" in n or n in ("ma", "milliamp"):
        return "mA"
    if "volt" in n or n == "v":
        return "V"
    if "power" in n or n.endswith("_w") or n == "w":
        return "W"
    return ""


def infer_target_unit(task_text, cfg):
    if cfg.get("target_unit"):
        return str(cfg["target_unit"])
    if not task_text:
        return ""
    patterns = [
        r"(?:换算|转换|统一|convert(?:ed)?)\s*(?:为|成|到|至|to|into)?\s*[（(]?\s*([A-Za-zµμ]+)",
        r"单位\s*(?:为|是|[:：])?\s*[（(]?\s*([A-Za-zµμ]+)",
        r"([A-Za-zµμ]+)\s*(?:为单位|作单位)",
    ]
    for pat in patterns:
        m = re.search(pat, task_text)
        if m:
            u = m.group(1)
            if u.casefold() not in ("csv", "json", "png", "sqlite", "ma" if False else ""):
                return u
    return ""


def compute_conversion(source_unit, target_unit, cfg):
    if cfg.get("conversion_factor") is not None:
        f = Decimal(str(cfg["conversion_factor"]))
        return f, "configured conversion_factor"
    if not source_unit or not target_unit:
        return Decimal(1), "no conversion inferred; values left in source column units"
    if source_unit == target_unit:
        return Decimal(1), "source and target units identical"
    if source_unit in UNIT_FACTORS and target_unit in UNIT_FACTORS:
        dim_s, base_s = UNIT_FACTORS[source_unit]
        dim_t, base_t = UNIT_FACTORS[target_unit]
        if dim_s == dim_t:
            return base_s / base_t, "SI-prefix conversion (%s -> %s)" % (source_unit, target_unit)
        return Decimal(1), "incompatible unit dimensions (%s vs %s); no conversion applied" % (
            source_unit, target_unit)
    return Decimal(1), "unknown unit pair (%s -> %s); no conversion applied" % (
        source_unit, target_unit)


def table_columns(con, table):
    return [r[1] for r in con.execute("PRAGMA table_info(%s)" % quote_ident(table))]


def table_rows_raw(con, table):
    cur = con.execute("SELECT rowid, * FROM %s ORDER BY rowid" % quote_ident(table))
    cols = [d[0] for d in cur.description][1:]
    return cols, cur.fetchall()


def numeric_like(vals):
    non = [v for v in vals if not is_null(v)]
    if not non:
        return False
    ok = 0
    for v in non:
        if isinstance(v, (int, float)) and not isinstance(v, bool):
            ok += 1
        else:
            d, err = to_decimal(v)
            if err is None:
                ok += 1
    return ok >= 0.8 * len(non)


def parse_identifiers(text):
    if not text:
        return []
    return [p.strip() for p in str(text).split(",") if p.strip()]


def natural_group_key(value):
    parts = re.split(r"(\d+)", str(value))
    return tuple((0, int(p)) if p.isdigit() else (1, p.casefold()) for p in parts if p != "")


def _orientation_cue(a, b, key_col, info):
    an, bn = str(a).casefold(), str(b).casefold()
    main_words = ("reading", "measure", "sample", "data", "sensor", "observation",
                  "record", "trial", "assay", "test")
    lookup_words = ("routing", "assign", "lookup", "mapping", "meta", "batch", "group",
                    "location", "chamber", "oven", "device")
    value_words = ("current", "ampere", "voltage", "power", "value", "reading",
                   "measure", "result", "observ", "signal", "duration", "temp",
                   "press", "flow", "resist")
    group_words = ("oven", "lot", "batch", "group", "line", "chamber", "station",
                   "site", "category", "location", "device", "bench", "route")
    cue = 0.0
    if any(w in an for w in main_words):
        cue += 2.0
    if any(w in bn for w in lookup_words):
        cue += 2.0
    if any(w in an for w in lookup_words) and not any(w in an for w in main_words):
        cue -= 1.5
    if any(w in bn for w in main_words) and not any(w in bn for w in lookup_words):
        cue -= 1.5
    num_a = [c for c in info[a]["columns"] if c != key_col and
             numeric_like([r[info[a]["columns"].index(c)] for r in info[a]["sample"]])]
    value_hits = [c for c in num_a if any(w in str(c).casefold() for w in value_words)]
    group_hits = [c for c in num_a if any(w == str(c).casefold() or w in str(c).casefold()
                                           for w in group_words)]
    if value_hits:
        cue += 2.0
    if group_hits and not value_hits:
        cue -= 2.0
    other_b = [c for c in info[b]["columns"] if c != key_col]
    if any(any(w == str(c).casefold() or w in str(c).casefold() for w in group_words)
           for c in other_b):
        cue += 1.0
    return cue


def detect_schema(con, cfg):
    tables = [r[0] for r in con.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    if not tables:
        raise ValueError("SQLite database has no tables")
    info = OrderedDict()
    for t in tables:
        cols = table_columns(con, t)
        rows = con.execute("SELECT * FROM %s LIMIT 300" % quote_ident(t)).fetchall()
        info[t] = {"columns": cols, "sample": rows}
    main_t = cfg.get("main_table")
    look_t = cfg.get("lookup_table")
    if not (main_t and look_t):
        if len(tables) != 2:
            # prefer names matching main/lookup vocabulary
            main_names = [t for t in tables if any(w in t.casefold() for w in
                          ("reading", "measure", "sample", "data", "sensor", "observation"))]
            look_names = [t for t in tables if any(w in t.casefold() for w in
                          ("routing", "batch", "lookup", "mapping", "assignment", "meta", "group"))]
            if len(main_names) == 1 and len(look_names) == 1 and main_names[0] != look_names[0]:
                main_t, look_t = main_names[0], look_names[0]
            else:
                raise ValueError("cannot determine main/lookup tables from %r; pass --config with main_table/lookup_table" % tables)
        else:
            t0, t1 = tables[0], tables[1]
            cfg_key_c, cfg_look_c = cfg.get("key"), cfg.get("lookup_key")
            pinned = bool(cfg_key_c and cfg_look_c)
            if pinned:
                # Explicit config wins: never run the value-overlap search, which can
                # raise for sparse/empty tables even though the caller pinned the keys.
                def _has(t, c):
                    return c in info[t]["columns"]
                if _has(t0, cfg_key_c) and _has(t1, cfg_look_c):
                    main_t, look_t = t0, t1
                elif _has(t1, cfg_key_c) and _has(t0, cfg_look_c):
                    main_t, look_t = t1, t0
                else:
                    raise ValueError("configured key/lookup_key %r/%r not found in tables %r"
                                     % (cfg_key_c, cfg_look_c, tables))
            # choose key column pair with best value overlap between tables
            best = None
            for a, b, ta, tb in (() if pinned else ((t0, t1, t0, t1), (t1, t0, t1, t0))):
                for ca in info[a]["columns"]:
                    va = {str(r[info[a]["columns"].index(ca)]) for r in info[a]["sample"]
                          if not is_null(r[info[a]["columns"].index(ca)])}
                    if not va or len(va) > 500:
                        continue
                    for cb in info[b]["columns"]:
                        vb = {str(r[info[b]["columns"].index(cb)]) for r in info[b]["sample"]
                              if not is_null(r[info[b]["columns"].index(cb)])}
                        if not vb:
                            continue
                        inter = len(va & vb)
                        if inter == 0:
                            continue
                        # orientation requires a numeric column in a (main) and a non-key col in b (lookup)
                        num_a = [c for c in info[a]["columns"] if c != ca and
                                 numeric_like([r[info[a]["columns"].index(c)] for r in info[a]["sample"]])]
                        other_b = [c for c in info[b]["columns"] if c != cb]
                        if not num_a or not other_b:
                            continue
                        cue = _orientation_cue(a, b, ca, info)
                        score = (inter / len(va | vb), inter / len(va), cue, inter)
                        cand = (score, a, b, ca, cb)
                        if best is None or cand[0] > best[0]:
                            best = cand
            if best is None and not (cfg_key_c and cfg_look_c):
                raise ValueError("cannot find overlapping key columns between tables %r; pass --config" % tables)
            if best is not None:
                _, main_t, look_t, cfg_key_auto, cfg_look_auto = best
                cfg.setdefault("_detected_key", cfg_key_auto)
                cfg.setdefault("_detected_lookup_key", cfg_look_auto)
    for t in (main_t, look_t):
        if t not in info:
            raise ValueError("table not found: %s" % t)
    key = cfg.get("key") or cfg.get("_detected_key")
    look_key = cfg.get("lookup_key") or cfg.get("_detected_lookup_key")
    if key is None or look_key is None:
        # fall back: find overlapping columns between chosen tables
        best = None
        for ca in info[main_t]["columns"]:
            va = {str(r[info[main_t]["columns"].index(ca)]) for r in info[main_t]["sample"]
                  if not is_null(r[info[main_t]["columns"].index(ca)])}
            for cb in info[look_t]["columns"]:
                vb = {str(r[info[look_t]["columns"].index(cb)]) for r in info[look_t]["sample"]
                      if not is_null(r[info[look_t]["columns"].index(cb)])}
                inter = len(va & vb)
                if inter and (best is None or inter > best[0]):
                    best = (inter, ca, cb)
        if best is None:
            raise ValueError("cannot determine key columns; pass --config key/lookup_key")
        key = cfg.get("key") or best[1]
        look_key = cfg.get("lookup_key") or best[2]
    value = cfg.get("value")
    if value is None:
        num_cols = [c for c in info[main_t]["columns"] if c != key and
                    numeric_like([r[info[main_t]["columns"].index(c)] for r in info[main_t]["sample"]])]
        pref = ["ampere", "current", "power", "value", "reading", "measurement", "result", "voltage"]
        chosen = None
        for p in pref:
            hits = [c for c in num_cols if p in c.casefold()]
            if hits:
                chosen = hits[0]
                break
        value = chosen or (num_cols[0] if num_cols else None)
        if value is None:
            raise ValueError("cannot determine numeric value column in %s; pass --config value" % main_t)
    lot = cfg.get("lot")
    if lot is None:
        other = [c for c in info[look_t]["columns"] if c != look_key]
        pref = ["oven", "lot", "batch", "group", "line", "chamber", "station", "site", "category"]
        chosen = None
        for p in pref:
            hits = [c for c in other if p == c.casefold() or p in c.casefold()]
            if hits:
                chosen = hits[0]
                break
        lot = chosen or (other[0] if other else None)
        if lot is None:
            raise ValueError("cannot determine lookup group column in %s; pass --config lot" % look_t)
    for t, col in ((main_t, key), (main_t, value), (look_t, look_key), (look_t, lot)):
        if col not in info[t]["columns"]:
            raise ValueError("column %r not found in table %s" % (col, t))
    return {"main_table": main_t, "lookup_table": look_t, "key": key,
            "lookup_key": look_key, "value": value, "lot": lot, "tables": tables, "info": info}


def resolve_clean_schema(task_text, cfg, main_key, group_col, target_unit, value_col):
    labels = None
    if cfg.get("clean_columns"):
        labels = cfg["clean_columns"]
        if isinstance(labels, str):
            labels = parse_identifiers(labels)
    if not labels:
        labels = parse_csv_columns(task_text, "clean.csv")
    if not labels or len(labels) != 3:
        labels = [main_key, group_col, target_unit or value_col]
    if len(set(labels)) < 3:
        labels = [main_key, group_col, target_unit or value_col]
    low = {str(x).casefold(): i for i, x in enumerate(labels)}
    group_aliases = {str(group_col).casefold(), "oven", "lot", "batch", "group", "line",
                     "chamber", "station", "site", "category"}
    key_aliases = {str(main_key).casefold(), "token", "tag", "key", "id", "specimen",
                   "sample", "probe", "sensor", "record"}
    g_idx = next((i for lab, i in low.items() if lab in group_aliases), None)
    k_idx = next((i for lab, i in low.items() if lab in key_aliases and i != g_idx), None)
    if g_idx is None and len(labels) == 3:
        g_idx = 1
    if k_idx is None and len(labels) == 3:
        k_idx = 0 if g_idx != 0 else 1
    v_idx = next((i for i in range(3) if i not in (g_idx, k_idx)), None)
    if None in (g_idx, k_idx, v_idx):
        g_idx, k_idx, v_idx = 1, 0, 2
    return {"labels": list(labels), "key_idx": k_idx, "group_idx": g_idx, "value_idx": v_idx}


def resolve_summary_schema(task_text, cfg, group_col, target_unit):
    labels = None
    if cfg.get("summary_columns"):
        labels = cfg["summary_columns"]
        if isinstance(labels, str):
            labels = parse_identifiers(labels)
    if not labels:
        labels = parse_csv_columns(task_text, "summary.csv")
    if not labels or len(labels) != 4:
        labels = [group_col, "n", "mean", "sd"]
    if len(set(labels)) < 4:
        labels = [group_col, "n", "mean", "sd"]
    idx = {"n": None, "mean": None, "sd": None, "group": None}
    group_aliases = {str(group_col).casefold(), "oven", "lot", "batch", "group", "line",
                     "chamber", "station", "site", "category"}
    for i, lab in enumerate(labels):
        l = str(lab).casefold()
        if l in group_aliases and idx["group"] is None:
            idx["group"] = i
        elif l in ("n", "count", "n_valid", "n_used") and idx["n"] is None:
            idx["n"] = i
        elif ("mean" in l or "均值" in l or l == "avg") and idx["mean"] is None:
            idx["mean"] = i
        elif ("sd" in l or "std" in l or "标准差" in l) and idx["sd"] is None:
            idx["sd"] = i
    if None in idx.values():
        labels = [group_col, "n", "mean", "sd"]
        idx = {"group": 0, "n": 1, "mean": 2, "sd": 3}
    return {"labels": list(labels), "idx": idx}


def duplicate_structure(con, table, key_col):
    """Return exact duplicate groups and key conflicts from raw rows."""
    cols, rows = table_rows_raw(con, table)
    k_i = cols.index(key_col)
    sigs = OrderedDict()
    for r in rows:
        rowid = r[0]
        vals = r[1:]
        sig = tuple(vals)
        sigs.setdefault(sig, []).append(rowid)
    dups = []
    for sig, rids in sigs.items():
        if len(rids) > 1:
            dups.append({"table": table, "key": sig[k_i], "rows": rids,
                         "kept_rowid": rids[0], "dropped_rowids": rids[1:],
                         "kind": "identical_duplicate", "count": len(rids)})
    # key conflicts among unique rows (same key, different other columns)
    by_key = OrderedDict()
    for sig in sigs:
        key = sig[k_i]
        if key is None:
            continue
        by_key.setdefault(str(key), []).append(sig)
    conflicts = []
    for key, sig_list in by_key.items():
        if len(sig_list) > 1:
            conflicts.append({"table": table, "key": key, "distinct_rows": len(sig_list),
                              "kind": "duplicate_key_conflict"})
    null_keys = sum(1 for r in rows if r[1 + k_i] is None or
                    (isinstance(r[1 + k_i], str) and r[1 + k_i].strip() == ""))
    return {"duplicates": dups, "key_conflicts": conflicts, "null_keys": null_keys,
            "raw_count": len(rows), "columns": cols, "rows": rows}


def run_pipeline(db_path, case, out_dir, cfg, task_text="", started=None):
    t0 = time.time()
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    cid = case.get("case_id") or Path(db_path).stem
    contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else {}
    warnings = []
    limitations = []
    errors = []
    events = []
    con = None
    clean_rows = []
    summary_rows = []
    joined_rows = []
    figure_ok = False
    figure_error = None
    status = "partial"

    def ev(msg, **kw):
        rec = {"t": round(time.time() - t0, 3), "msg": msg}
        rec.update(kw)
        events.append(rec)
        print("[%5.2fs] %s" % (time.time() - t0, msg), file=sys.stderr)

    defaults = {"report": "report.md", "chart": "figure.png", "cleaned": "clean.csv",
                "summary": "summary.csv", "audit": "audit.json", "code": "pipeline.py",
                "log": "run.json"}
    paths = OrderedDict(defaults)
    for k in list(paths):
        spec = contract.get(k)
        if isinstance(spec, dict) and isinstance(spec.get("value"), str):
            v = spec["value"]
            if v and not os.path.isabs(v) and ".." not in v.replace("\\", "/").split("/"):
                paths[k] = v
    if len(set(paths.values())) != len(paths):
        raise ValueError("output_contract paths collide: %r" % dict(paths))

    audit = OrderedDict()
    audit["case_id"] = cid
    audit["config"] = {k: v for k, v in cfg.items() if not str(k).startswith("_")}
    audit["events"] = events
    audit["errors"] = errors
    audit["limitations"] = limitations
    audit["checks"] = []
    log = OrderedDict()
    log["case_id"] = cid
    log["started"] = started or datetime.now(timezone.utc).isoformat(timespec="seconds")
    log["events"] = events
    log["errors"] = errors

    try:
        if not os.path.isfile(db_path):
            raise FileNotFoundError("SQLite database not found: %s" % db_path)
        if os.path.abspath(db_path) != os.path.abspath(str(out_dir / "input_snapshot.sqlite")):
            shutil.copyfile(db_path, out_dir / "input_snapshot.sqlite")
        db_hash = sha256_file(db_path)
        audit["db"] = {"file": Path(db_path).name, "sha256": db_hash,
                       "size": os.path.getsize(db_path)}
        con = sqlite3.connect("file:%s?mode=ro" % Path(db_path).resolve().as_posix(), uri=True)
        schema = detect_schema(con, cfg)
        main_t, look_t = schema["main_table"], schema["lookup_table"]
        key_col, look_key_col = schema["key"], schema["lookup_key"]
        value_col, lot_col = schema["value"], schema["lot"]
        audit["tables"] = OrderedDict(
            (t, {"columns": schema["info"][t]["columns"],
                 "rows": con.execute("SELECT COUNT(*) FROM %s" % quote_ident(t)).fetchone()[0]})
            for t in schema["tables"])
        audit["schema"] = {"main_table": main_t, "lookup_table": look_t, "key": key_col,
                           "lookup_key": look_key_col, "value": value_col, "group": lot_col}
        ev("schema resolved", **audit["schema"])

        # ---- exact duplicates and uniqueness in each table ----
        main_dup = duplicate_structure(con, main_t, key_col)
        look_dup = duplicate_structure(con, look_t, look_key_col)
        main_raw_sql = "SELECT COUNT(*) FROM %s" % quote_ident(main_t)
        look_raw_sql = "SELECT COUNT(*) FROM %s" % quote_ident(look_t)
        main_unique_sql = "SELECT COUNT(*) FROM (SELECT DISTINCT * FROM %s)" % quote_ident(main_t)
        look_unique_sql = "SELECT COUNT(*) FROM (SELECT DISTINCT * FROM %s)" % quote_ident(look_t)
        readings_raw = con.execute(main_raw_sql).fetchone()[0]
        routing_raw = con.execute(look_raw_sql).fetchone()[0]
        readings_unique = con.execute(main_unique_sql).fetchone()[0]
        routing_unique = con.execute(look_unique_sql).fetchone()[0]
        audit[f"{main_t}_raw"] = readings_raw
        audit[f"{look_t}_raw"] = routing_raw
        audit[f"{main_t}_unique"] = readings_unique
        audit[f"{look_t}_unique"] = routing_unique
        audit["duplicates"] = {"main": main_dup["duplicates"], "lookup": look_dup["duplicates"]}
        audit["key_checks"] = {
            "main": {"key": key_col, "unique_keys": readings_unique,
                     "null_keys": main_dup["null_keys"],
                     "conflicts": main_dup["key_conflicts"]},
            "lookup": {"key": look_key_col, "unique_keys": routing_unique,
                       "null_keys": look_dup["null_keys"],
                       "conflicts": look_dup["key_conflicts"]},
        }
        main_conf_keys = [c["key"] for c in main_dup["key_conflicts"]]
        look_conf_keys = [c["key"] for c in look_dup["key_conflicts"]]
        if main_conf_keys:
            limitations.append("Main-table keys with conflicting non-identical rows excluded from join: %r"
                               % main_conf_keys)
        if look_conf_keys:
            limitations.append("Lookup keys mapping to multiple groups excluded from join: %r"
                               % look_conf_keys)
        if main_dup["duplicates"]:
            warnings.append("%d exact duplicate row group(s) removed from %s (first kept)."
                            % (len(main_dup["duplicates"]), main_t))
        if look_dup["duplicates"]:
            warnings.append("%d exact duplicate row group(s) removed from %s (first kept)."
                            % (len(look_dup["duplicates"]), look_t))
        ev("dedup and key uniqueness checked", main_unique=readings_unique, lookup_unique=routing_unique)

        # ---- actual SQL join: DISTINCT each table, inner join, exclude ambiguous keys ----
        cond_m = ["m.%s IS NOT NULL" % quote_ident(key_col)]
        cond_r = ["r.%s IS NOT NULL" % quote_ident(look_key_col)]
        for k in main_conf_keys:
            cond_m.append("m.%s <> %s" % (quote_ident(key_col), sql_literal(k)))
        for k in look_conf_keys:
            cond_r.append("r.%s <> %s" % (quote_ident(look_key_col), sql_literal(k)))
        join_sql = (
            "WITH main_unique AS (SELECT DISTINCT * FROM %s), "
            "lookup_unique AS (SELECT DISTINCT * FROM %s) "
            "SELECT m.%s AS key_value, r.%s AS group_value, m.%s AS raw_value "
            "FROM main_unique AS m INNER JOIN lookup_unique AS r "
            "ON m.%s = r.%s WHERE %s AND %s ORDER BY r.%s, m.%s"
            % (quote_ident(main_t), quote_ident(look_t),
               quote_ident(key_col), quote_ident(lot_col), quote_ident(value_col),
               quote_ident(key_col), quote_ident(look_key_col),
               " AND ".join(cond_m), " AND ".join(cond_r),
               quote_ident(lot_col), quote_ident(key_col)))
        joined_db_rows = con.execute(join_sql).fetchall()
        joined_rows = [{"key": None if r[0] is None else str(r[0]),
                        "group": None if r[1] is None else str(r[1]),
                        "raw_value": r[2]} for r in joined_db_rows]
        audit["sql"] = join_sql
        audit["sql_statements"] = OrderedDict([
            ("main_raw_count", main_raw_sql), ("lookup_raw_count", look_raw_sql),
            ("main_unique_count", main_unique_sql), ("lookup_unique_count", look_unique_sql),
            ("join", join_sql),
        ])
        with open(out_dir / "sqlite_queries.sql", "w", encoding="utf-8", newline="\n") as fh:
            fh.write("-- D4 actual SQL executed by pipeline.py\n")
            for name, sql in audit["sql_statements"].items():
                fh.write("-- %s\n%s;\n\n" % (name, sql))
        audit["joined"] = len(joined_rows)
        ev("inner join executed", joined=len(joined_rows), naive_unique=(readings_unique * routing_unique))

        # unmatched (for anomaly report)
        main_keys = set()
        look_keys = set()
        for row in con.execute("SELECT DISTINCT %s FROM %s WHERE %s IS NOT NULL"
                               % (quote_ident(key_col), quote_ident(main_t), quote_ident(key_col))):
            main_keys.add(str(row[0]))
        for row in con.execute("SELECT DISTINCT %s FROM %s WHERE %s IS NOT NULL"
                               % (quote_ident(look_key_col), quote_ident(look_t), quote_ident(look_key_col))):
            look_keys.add(str(row[0]))
        unmatched_main = sorted(main_keys - look_keys)
        unmatched_lookup = sorted(look_keys - main_keys)
        audit["unmatched"] = {"main_keys_without_group": unmatched_main,
                              "lookup_keys_without_measurement": unmatched_lookup}

        # ---- unit conversion ----
        source_unit = infer_source_unit(value_col, cfg)
        target_unit = infer_target_unit(task_text, cfg)
        factor, factor_note = compute_conversion(source_unit, target_unit, cfg)
        factor_text = format(factor, "f")
        audit["unit_conversion"] = {
            "source_unit": source_unit, "target_unit": target_unit,
            "factor": float(factor), "factor_exact": factor_text, "note": factor_note,
            "formula": "converted = raw * %s" % factor_text,
        }
        if factor == 1 and (source_unit != target_unit) and not cfg.get("conversion_factor"):
            limitations.append(f"Unit conversion not applied: {factor_note}")
        elif source_unit and target_unit and source_unit != target_unit:
            limitations.append(f"Values converted from {source_unit} to {target_unit} (factor {factor_text}); "
                               "no magnitude-based reinterpretation.")
        if not target_unit:
            target_unit = source_unit or value_col
            limitations.append("Target unit not found in task/config; value header falls back to %r." % target_unit)

        # ---- missing / type errors / clean valid matched rows ----
        missing_records = []
        type_errors = []
        clean_records = []
        for j in joined_rows:
            d, err = to_decimal(j["raw_value"])
            if err == "missing":
                missing_records.append({"key": j["key"], "group": j["group"],
                                        "raw": None if j["raw_value"] is None else str(j["raw_value"])})
                continue
            if err is not None:
                type_errors.append({"key": j["key"], "group": j["group"], "raw": repr(j["raw_value"]),
                                    "error": err})
                continue
            converted = d * factor
            val_str = fmt_sig_decimal(converted, 10)
            clean_records.append({"key": j["key"], "group": j["group"],
                                  "raw_value": j["raw_value"], "raw_decimal": d,
                                  "converted": Decimal(val_str), "value_str": val_str})
        audit["missing"] = len(missing_records)
        audit["missing_records"] = missing_records
        audit["type_errors"] = type_errors
        if missing_records:
            warnings.append("%d joined row(s) with missing value excluded from clean.csv and summary; no imputation."
                            % len(missing_records))
            limitations.append("%d joined row(s) had missing values and were excluded from clean.csv and "
                               "summary (no imputation)." % len(missing_records))
        if type_errors:
            warnings.append("%d joined row(s) with non-numeric value excluded (see type_errors)."
                            % len(type_errors))
            limitations.append("%d joined row(s) had non-numeric values and were excluded from clean.csv "
                               "and summary." % len(type_errors))
        clean_schema = resolve_clean_schema(task_text, cfg, key_col, lot_col, target_unit, value_col)
        clean_header = clean_schema["labels"]
        clean_records.sort(key=lambda r: (str(r["group"]), str(r["key"])))
        clean_rows = [{"key": r["key"], "group": r["group"], "value": r["value_str"],
                       "raw": r["raw_value"], "converted_decimal": r["converted"]} for r in clean_records]
        clean_path = out_dir / paths["cleaned"]
        clean_path.parent.mkdir(parents=True, exist_ok=True)
        with open(clean_path, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, delimiter=",", lineterminator="\n")
            w.writerow(clean_header)
            for r in clean_rows:
                vals = [None, None, None]
                vals[clean_schema["key_idx"]] = r["key"]
                vals[clean_schema["group_idx"]] = r["group"]
                vals[clean_schema["value_idx"]] = r["value"]
                w.writerow(vals)
        audit["clean_schema"] = clean_schema
        audit["clean_columns"] = clean_header
        audit["clean_rows"] = len(clean_rows)
        audit["clean_value_check"] = {
            "unit": target_unit,
            "formula": "converted = raw * %s" % factor,
            "decimal_places_example": clean_rows[0]["value"] if clean_rows else None,
        }

        # ---- group statistics ----
        groups = OrderedDict()
        for r in clean_rows:
            groups.setdefault(r["group"], []).append(r["converted_decimal"])
        all_groups = sorted({j["group"] for j in joined_rows if j["group"] is not None} | set(groups),
                            key=natural_group_key)
        order = list(cfg.get("lot_order") or all_groups)
        for g in all_groups:
            if g not in order:
                order.append(g)
        summary_schema = resolve_summary_schema(task_text, cfg, lot_col, target_unit)
        summary_rows = []
        for g in order:
            xs = groups.get(g, [])
            n = len(xs)
            if n:
                mean_dec = (sum(xs, Decimal(0)) / n)
                mean_str = fmt_sig_decimal(mean_dec, 10)
                mean_val = float(Decimal(mean_str))
                if n >= 2:
                    sd = math.sqrt(sum((float(x) - mean_val) ** 2 for x in xs) / (n - 1))
                    sd_str = fmt_sig_decimal(Decimal(str(sd)), 10) if math.isfinite(sd) else ""
                    sd_val = float(Decimal(sd_str)) if sd_str else None
                else:
                    sd_str, sd_val = "", None
            else:
                mean_str, sd_str, mean_val, sd_val = "", "", None, None
            summary_rows.append({"group": g, "n": n, "mean": mean_val, "mean_str": mean_str,
                                 "sd": sd_val, "sd_str": sd_str})
        summary_path = out_dir / paths["summary"]
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        s_idx = summary_schema["idx"]
        with open(summary_path, "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, delimiter=",", lineterminator="\n")
            w.writerow(summary_schema["labels"])
            for s in summary_rows:
                vals = [None, None, None, None]
                vals[s_idx["group"]] = s["group"]
                vals[s_idx["n"]] = s["n"]
                vals[s_idx["mean"]] = s["mean_str"]
                vals[s_idx["sd"]] = s["sd_str"]
                w.writerow(vals)
        audit["summary_schema"] = summary_schema
        audit["summary_columns"] = summary_schema["labels"]
        audit["summary_groups"] = [{"group": s["group"], "n": s["n"],
                                    "mean": s["mean"], "sd": s["sd"]} for s in summary_rows]
        if not summary_rows:
            limitations.append("No matched non-missing values; summary has no data groups.")
            status = "partial"
        ev("statistics computed", groups=len(summary_rows), clean_rows=len(clean_rows))

        # ---- figure (optional matplotlib; never aborts the analysis) ----
        vlab = cfg.get("value_label") or value_col
        fig_path = out_dir / paths["chart"]
        means = [s["mean"] if s["mean"] is not None else 0.0 for s in summary_rows]
        sds = [s["sd"] if s["sd"] is not None else 0.0 for s in summary_rows]
        plt, figure_error = load_matplotlib()
        if plt is not None:
            fig_path.parent.mkdir(parents=True, exist_ok=True)
            with plt.rc_context():
                fig, ax = plt.subplots(figsize=(max(4.0, 1.4 * len(order) + 2.0), 4.4), dpi=120)
                x = list(range(len(order)))
                ax.bar(x, means, yerr=sds, capsize=6, color="#4C78A8", ecolor="#222222")
                for i, s in enumerate(summary_rows):
                    top = (s["mean"] or 0.0) + (s["sd"] or 0.0)
                    ax.text(i, top, "n=%d" % s["n"], ha="center", va="bottom", fontsize=9)
                    for v in groups.get(s["group"], []):
                        ax.plot([i], [float(v)], marker="o", color="#F58518", markersize=4)
                ax.set_xticks(x, [str(s["group"]) for s in summary_rows])
                ax.set_xlabel(str(lot_col))
                ax.set_ylabel("mean %s (%s)\nerror bar = sample SD (n-1)" % (vlab, target_unit))
                ax.set_title("Group mean +/- sample SD of %s by %s (dots = records)" % (vlab, lot_col),
                             fontsize=10)
                if len(order) == 1:
                    ax.margins(x=0.3)
                fig.tight_layout()
                fig.savefig(fig_path)
                plt.close(fig)
            figure_ok = fig_path.is_file() and fig_path.stat().st_size > 0
            if not figure_ok:
                figure_error = "matplotlib was importable but no PNG was written to %s" % paths["chart"]
        if figure_ok:
            audit["figure_data"] = {
                "labels": [s["group"] for s in summary_rows],
                "means": [s["mean"] for s in summary_rows],
                "sds": [s["sd"] for s in summary_rows],
                "n": [s["n"] for s in summary_rows],
                "unit": target_unit, "ylabel": "mean %s (%s); error bar = sample SD (n-1)" % (vlab, target_unit),
                "source": paths["summary"],
            }
        else:
            audit["figure_data"] = None
            audit["figure_error"] = figure_error or "figure not produced"
            warnings.append("Figure skipped: %s" % (figure_error or "figure not produced"))
            limitations.append("No figure was produced: %s. All tables and audit evidence are still "
                               "complete; the figure can be regenerated after installing the dependency."
                               % (figure_error or "figure not produced"))
        audit["figure"] = os.path.basename(paths["chart"]) if figure_ok else None
        audit["checks"].append({"name": "figure_nonempty", "pass": bool(figure_ok)})
        for s in summary_rows:
            idx = [r["group"] for r in summary_rows].index(s["group"])
            if s["mean"] is not None:
                audit["checks"].append({"name": "figure_matches_summary_%s" % s["group"],
                                        "pass": bool(figure_ok) and
                                                abs(means[idx] - s["mean"]) < 1e-12 and
                                                abs(sds[idx] - (s["sd"] or 0.0)) < 1e-12})
        # recompute summary from written clean.csv
        with open(clean_path, encoding="utf-8", newline="") as fh:
            written_clean = list(csv.DictReader(fh))
        recomputed = OrderedDict()
        for r in written_clean:
            g = r[clean_header[clean_schema["group_idx"]]]
            val = Decimal(r[clean_header[clean_schema["value_idx"]]])
            recomputed.setdefault(g, []).append(val)
        recompute_ok = True
        for s in summary_rows:
            xs = recomputed.get(s["group"], [])
            if len(xs) != s["n"]:
                recompute_ok = False
                break
            if s["n"]:
                m = sum(xs, Decimal(0)) / s["n"]
                if abs(float(m) - s["mean"]) > 1e-7 * max(1.0, abs(s["mean"])):
                    recompute_ok = False
                if s["n"] >= 2:
                    sd_chk = math.sqrt(sum((float(x) - float(m)) ** 2 for x in xs) / (s["n"] - 1))
                    if abs(sd_chk - s["sd"]) > 1e-7 * max(1.0, abs(s["sd"])):
                        recompute_ok = False
        audit["checks"].append({"name": "summary_recomputed_from_clean_csv", "pass": recompute_ok})

        status = "ok" if (figure_ok and summary_rows and clean_rows and recompute_ok) else "partial"
        if not recompute_ok:
            limitations.append("Summary recomputation from clean.csv exceeded tolerance; inspect checks.")
        if summary_rows and not clean_rows and status != "ok":
            limitations.append("All joined rows were missing or non-numeric, so clean.csv and summary "
                               "carry no usable values and status is not ok.")

        # ---- report ----
        lines = []
        lines.append("# D4 lab alignment report (case %s)" % cid)
        lines.append("")
        lines.append("Status: **%s**" % status)
        if not figure_ok:
            lines.append("")
            lines.append("Figure: **skipped** - %s. The cleaned table, group statistics, audit "
                         "records and this report are unaffected." % (figure_error or "figure not produced"))
        lines.append("")
        lines.append("## Data source")
        lines.append("- SQLite database: `%s` (sha256 `%s`, %d bytes)."
                     % (Path(db_path).name, db_hash, os.path.getsize(db_path)))
        lines.append("- Tables: `%s` (%d raw rows, %d after exact distinct) and `%s` (%d raw rows, %d after exact distinct)."
                     % (main_t, readings_raw, readings_unique, look_t, routing_raw, routing_unique))
        lines.append("- Key mapping: `%s.%s` = `%s.%s`; group column `%s.%s`."
                     % (main_t, key_col, look_t, look_key_col, look_t, lot_col))
        lines.append("- Inner join before missing exclusion: %d row(s); missing value after join: %d; "
                     "clean.csv valid matched rows: %d." % (len(joined_rows), len(missing_records), len(clean_rows)))
        lines.append("")
        lines.append("## Unit")
        lines.append("- Source column `%s` interpreted as `%s`; converted to target unit `%s` by factor %s (%s)."
                     % (value_col, source_unit or "unknown", target_unit, factor_text, factor_note))
        lines.append("- Reported unit: **%s**. No magnitude-based unit guessing or conversion."
                     % target_unit)
        lines.append("")
        lines.append("## Method")
        lines.append("- Each table is deduplicated with `SELECT DISTINCT *` (exact duplicate rows), keeping first occurrence in audit; keys are checked unique after dedup.")
        lines.append("- Inner join is strictly one-to-one on the deduplicated keys; conflicting keys are excluded, never expanded many-to-many.")
        lines.append("- Missing values are not imputed; clean.csv keeps only valid matched values converted to %s. Sample SD uses n-1." % target_unit)
        lines.append("")
        lines.append("## Results by %s (unit %s)" % (lot_col, target_unit))
        lines.append("")
        lines.append("| %s | n | mean (%s) | sample SD (%s) |" % (lot_col, target_unit, target_unit))
        lines.append("|-|-|-|-|")
        for s in summary_rows:
            if s["n"] >= 2:
                sd_cell = s["sd_str"] or "NA"
            elif s["n"] == 1:
                sd_cell = "n/a"
            else:
                sd_cell = "NA"
            lines.append("| %s | %d | %s | %s |" % (s["group"], s["n"],
                                                    s["mean_str"] or "NA", sd_cell))
        lines.append("")
        thin_groups = [s for s in summary_rows if s["n"] == 1]
        empty_groups = [s for s in summary_rows if s["n"] == 0]
        if thin_groups:
            lines.append("- Sample SD is left blank (`n/a`) for groups with n = 1: %r. A sample SD "
                         "needs n >= 2 and this cell is not zero and not a data value."
                         % [s["group"] for s in thin_groups])
            lines.append("")
        if empty_groups:
            lines.append("- Groups present in the join but without any valid matched value (n = 0): %r. "
                         "Their mean and SD are empty rather than zero."
                         % [s["group"] for s in empty_groups])
            lines.append("")
        lines.append("")
        lines.append("## Excluded keys")
        lines.append("")
        lines.append("The following keys are excluded from the join on purpose; none of them are "
                     "silently reassigned to a group or imputed.")
        lines.append("")
        lines.append("| key | table | reason |")
        lines.append("|-|-|-|")
        excluded_any = False
        for k in main_conf_keys:
            excluded_any = True
            lines.append("| %s | `%s.%s` | duplicate key with conflicting non-identical rows "
                         "(main table) |" % (k, main_t, key_col))
        for k in look_conf_keys:
            excluded_any = True
            lines.append("| %s | `%s.%s` | lookup key mapping to multiple groups |"
                         % (k, look_t, look_key_col))
        for k in unmatched_main:
            excluded_any = True
            lines.append("| %s | `%s.%s` | no matching lookup group (inner join) |"
                         % (k, main_t, key_col))
        for k in unmatched_lookup:
            excluded_any = True
            lines.append("| %s | `%s.%s` | no matching main measurement (not joined) |"
                         % (k, look_t, look_key_col))
        for m in missing_records:
            excluded_any = True
            lines.append("| %s | `%s.%s` | missing value after join (not imputed) |"
                         % (m["key"], main_t, key_col))
        for e in type_errors:
            excluded_any = True
            lines.append("| %s | `%s.%s` | non-numeric value after join (%s) |"
                         % (e["key"], main_t, key_col, e["error"]))
        if not excluded_any:
            lines.append("| - | - | no key was excluded |")
        lines.append("")
        lines.append("## Anomalies and exclusions")
        if not (audit["duplicates"]["main"] or audit["duplicates"]["lookup"] or missing_records or
                type_errors or unmatched_main or unmatched_lookup or main_conf_keys or look_conf_keys):
            lines.append("- none")
        for d in audit["duplicates"]["main"]:
            lines.append("- exact duplicate in `%s`: key %r, rowids %r (kept rowid %r)"
                         % (main_t, d["key"], d["rows"], d["kept_rowid"]))
        for d in audit["duplicates"]["lookup"]:
            lines.append("- exact duplicate in `%s`: key %r, rowids %r (kept rowid %r)"
                         % (look_t, d["key"], d["rows"], d["kept_rowid"]))
        for m in missing_records:
            lines.append("- missing value after join: key %r, group %r (excluded, not imputed)"
                         % (m["key"], m["group"]))
        for e in type_errors:
            lines.append("- non-numeric value after join: key %r, group %r, raw %s (%s)"
                         % (e["key"], e["group"], e["raw"], e["error"]))
        for k in main_conf_keys:
            lines.append("- conflicting duplicate key in `%s`: %r (excluded)" % (main_t, k))
        for k in look_conf_keys:
            lines.append("- lookup key mapping to multiple groups: %r (excluded)" % k)
        if unmatched_main:
            lines.append("- main keys without lookup group (excluded by inner join): %r" % unmatched_main)
        if unmatched_lookup:
            lines.append("- lookup keys without main measurement (not joined): %r" % unmatched_lookup)
        lines.append("")
        lines.append("## Limitations")
        lines += ["- " + x for x in limitations] or ["- none beyond the stated assumptions"]
        lines.append("")
        lines.append("## Reproducibility")
        lines.append("- Script: `%s` (version %s); run log `%s`; audit `%s`."
                     % (paths["code"], VERSION, paths["log"], paths["audit"]))
        lines.append("- Command: `python pipeline.py --case <case.json> --out <out>`")
        lines.append("- JSON uses UTF-8; CSV uses UTF-8, comma delimiter and decimal point; values use at least 10 significant digits.")
        report_path = out_dir / paths["report"]
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")

        # ---- copy code / config ----
        code_path = out_dir / paths["code"]
        code_path.parent.mkdir(parents=True, exist_ok=True)
        src_script = os.path.abspath(__file__)
        if os.path.abspath(str(code_path)) != src_script:
            shutil.copyfile(src_script, code_path)
        eff_cfg = {k: v for k, v in cfg.items() if not str(k).startswith("_")}
        eff_cfg["_resolved_schema"] = audit["schema"]
        eff_cfg["_source_unit"] = source_unit
        eff_cfg["_target_unit"] = target_unit
        eff_cfg["_conversion_factor"] = str(factor)
        with open(out_dir / "pipeline_config.json", "w", encoding="utf-8", newline="\n") as fh:
            json.dump(eff_cfg, fh, ensure_ascii=False, indent=2)
            fh.write("\n")

    except Exception as exc:  # keep honest partial evidence
        errors.append("%s: %s" % (type(exc).__name__, exc))
        limitations.append("Pipeline error: %s: %s" % (type(exc).__name__, exc))
        traceback.print_exc()
        ev("error", error=str(exc))
        status = "partial" if summary_rows else "failed"
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass

    # ensure honest non-empty limitations for successful runs
    if status == "ok":
        limitations.append("Descriptive statistics only (n, mean, sample SD n-1); no inferential model.")
        limitations.append("Values are converted by the recorded unit factor and missing values are not imputed.")
    if not limitations:
        limitations.append("No further limitations recorded.")

    audit["status"] = status
    audit["limitations"] = limitations
    audit["errors"] = errors
    audit["sql"] = audit.get("sql", "")
    for k in ("report", "chart", "cleaned", "summary", "audit", "code", "log"):
        audit.setdefault(k, paths[k])
    audit_path = out_dir / paths["audit"]
    audit_path.parent.mkdir(parents=True, exist_ok=True)
    with open(audit_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(audit, fh, ensure_ascii=False, indent=2, default=str)
        fh.write("\n")

    result = OrderedDict()
    result["case_id"] = cid
    result["status"] = status
    result["limitations"] = limitations
    result["report"] = paths["report"]
    result["chart"] = paths["chart"] if figure_ok else None
    result["figure"] = paths["chart"] if figure_ok else None
    result["cleaned"] = paths["cleaned"]
    result["summary"] = paths["summary"]
    result["audit"] = paths["audit"]
    result["code"] = paths["code"]
    result["log"] = paths["log"]
    for k, spec in contract.items():
        if k in result:
            continue
        if isinstance(spec, dict) and spec.get("type") == "path":
            v = spec.get("value")
            if isinstance(v, str) and (out_dir / v).is_file():
                result[k] = v
    result["script_version"] = VERSION
    result["inputs"] = {"db_file": Path(db_path).name,
                        "db_sha256": audit.get("db", {}).get("sha256")}
    result_path = out_dir / "result.json"
    with open(result_path, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(result, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    log["status"] = status
    log["finished"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    log["elapsed_sec"] = round(time.time() - t0, 3)
    log["python"] = sys.version.split()[0]
    _log_plt, _ = load_matplotlib()
    if _log_plt is not None:
        import matplotlib as _mpl_mod
        log["matplotlib"] = _mpl_mod.__version__
    else:
        log["matplotlib"] = None
    log["figure"] = paths["chart"] if figure_ok else None
    log["outputs"] = {k: (os.path.getsize(out_dir / v) if (out_dir / v).exists() else None)
                      for k, v in paths.items()}
    log["result_file"] = "result.json"
    with open(out_dir / paths["log"], "w", encoding="utf-8", newline="\n") as fh:
        json.dump(log, fh, ensure_ascii=False, indent=2, default=str)
        fh.write("\n")
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--db", default=None, help="SQLite database path")
    ap.add_argument("--case", default=None, help="case.json path")
    ap.add_argument("--input", default=None, help="input directory, SQLite file, or case.json")
    ap.add_argument("--task", default=None, help="task.md path (unit hint)")
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--config", default=None, help="JSON file overriding schema/config")
    args = ap.parse_args(argv)

    cfg = dict(DEFAULT_CONFIG)
    if args.config:
        cfg.update(read_json(args.config))

    case_path = args.case
    db_path = args.db
    input_dir = None
    if args.input:
        p = Path(args.input)
        if p.is_dir():
            input_dir = p
            if case_path is None and (p / "case.json").is_file():
                case_path = str(p / "case.json")
        elif p.is_file():
            if p.suffix.lower() == ".json":
                if case_path is None:
                    case_path = str(p)
                input_dir = p.parent
            else:
                if db_path is None:
                    db_path = str(p)
                input_dir = p.parent
        else:
            raise SystemExit("ERROR: --input path not found: %s" % p)
    if case_path:
        if not os.path.isfile(case_path):
            raise SystemExit("ERROR: case.json not found: %s" % case_path)
        case = read_json(case_path)
        base_dir = Path(case_path).parent
    elif db_path:
        base_dir = Path(db_path).parent
        cp = base_dir / "case.json"
        case = read_json(cp) if cp.is_file() else {}
    elif input_dir:
        base_dir = input_dir
        case = {}
    else:
        base_dir = Path.cwd()
        case = {}
    if db_path is None:
        dbs = [f for f in sorted(base_dir.iterdir())
               if f.is_file() and f.suffix.lower() in (".sqlite", ".db", ".sqlite3")]
        if len(dbs) == 1:
            db_path = str(dbs[0])
        elif dbs:
            named = [f for f in dbs if cfg.get("db_name") and f.name == cfg["db_name"]]
            if len(named) == 1:
                db_path = str(named[0])
            else:
                raise SystemExit("ERROR: multiple SQLite files in %s: %r; pass --db"
                                 % (base_dir, [f.name for f in dbs]))
        else:
            raise SystemExit("ERROR: no SQLite database found in %s; pass --db" % base_dir)
    if args.task:
        task_text = read_text(args.task)
    else:
        tp = base_dir / "task.md"
        task_text = read_text(tp) if tp.is_file() else ""
    res = run_pipeline(db_path, case, args.out, cfg, task_text)
    print(json.dumps({"case_id": res["case_id"], "status": res["status"],
                      "limitations": res["limitations"]}, ensure_ascii=False))
    return 0 if res["status"] in ("ok", "partial") else 1


if __name__ == "__main__":
    sys.exit(main())
