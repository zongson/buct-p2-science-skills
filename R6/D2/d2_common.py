#!/usr/bin/env python3
"""D2 skill shared core: parsing, read-only SQLite, contract/unit resolution, failed-result writing, distributions (beta/t/F/chi2/normal), Shapiro-Wilk, Levene, Welch/paired/Mann-Whitney/Wilcoxon/Kruskal-Wallis, multiplicity correction, Householder-QR OLS."""
import sys

sys.dont_write_bytecode = True

import base64
import csv
import html
import io
import json
import math
import os
import sqlite3
from pathlib import Path

VERSION = "2.1.0"

MISSING_TOKENS = {"", "na", "nan", "null", "none", "n/a", "missing", "."}
UNIT_CANDIDATES = ("coupon", "specimen", "sample_id", "subject_id", "pair_id", "participant_id",
                   "measurement_id", "run_id", "subject", "patient", "probe", "token", "batch",
                   "unit", "record_id", "object", "participant", "mouse", "animal", "sample",
                   "replicate_id", "id")
ARM_CANDIDATES = ("species", "arm", "group", "treatment", "condition", "trt", "cohort",
                  "class", "category", "type", "variety", "cultivar")
VALUE_CANDIDATES = ("value", "outcome", "response", "measure", "result", "score",
                    "response_value", "strength", "mpa", "y")
UNIT_LABEL_KEYS = ("measurement_unit", "value_unit", "outcome_unit")
CONTRACT_ALIASES = {
    "analysis": ("analysis", "anova", "results", "model", "output"),
    "report": ("report", "markdown"),
    "audit": ("audit",),
    "residuals": ("residuals",),
    "plots": ("plots", "figure", "figures"),
    "data": ("data", "csv", "table"),
    "script": ("script", "code"),
}
CONTRACT_KEYS = tuple(CONTRACT_ALIASES)
ALLOWED_SQLITE_ACTIONS = (sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                          sqlite3.SQLITE_RECURSIVE)
BLOCKED_SQLITE_FUNCTIONS = ("load_extension", "readfile", "writefile", "zeroblob")
SQLITE_SUFFIXES = (".db", ".sqlite", ".sqlite3")

class SkillFailure(Exception):
    """Hard failure that must still produce a legal failed result.json."""

# ------------------------------------------------------------------- I/O utils
def die(msg, code=2):
    sys.stderr.write("ERROR: %s\n" % msg)
    sys.exit(code)

def read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)

def load_case(case_path):
    """Return (case_dict, path); a missing case file is not an error."""
    if not case_path:
        return {}, None
    p = Path(case_path)
    if not p.is_file():
        return {}, None
    try:
        obj = read_json(p)
    except (OSError, ValueError) as exc:
        raise SkillFailure("cannot read case file %s: %s" % (case_path, exc))
    if not isinstance(obj, dict):
        raise SkillFailure("case file %s must contain a JSON object" % case_path)
    return obj, p

def write_json(path, obj):
    ensure_parent(path)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

def write_text(path, text):
    ensure_parent(path)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)

def ensure_parent(path):
    parent = os.path.dirname(str(path))
    if parent:
        os.makedirs(parent, exist_ok=True)

def sha256_file(path):
    import hashlib
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(131072), b""):
            h.update(chunk)
    return h.hexdigest()

def is_missing(s):
    return s is None or str(s).strip().lower() in MISSING_TOKENS

def to_float(s):
    """Parse one numeric cell; handles decimal comma '10,5' / '1.234,5'."""
    if s is None:
        return None
    if isinstance(s, bool):
        return None
    if isinstance(s, (int, float)):
        v = float(s)
        return v if math.isfinite(v) else None
    t = str(s).strip().replace("\u2212", "-").replace("\u00a0", "").replace(" ", "")
    if t.lower() in MISSING_TOKENS:
        return None
    try:
        v = float(t)
    except (TypeError, ValueError):
        if not t.count(","):
            return None
        t = (t.replace(".", "").replace(",", ".") if t.rfind(",") > t.rfind(".")
             else t.replace(",", ""))
        try:
            v = float(t)
        except ValueError:
            return None
    return v if math.isfinite(v) else None

def decode_text(raw, source):
    """Decode UTF-16 BOM/UTF-8(BOM)/GB18030/Latin-1; reject binary junk.

    UTF-16 text legitimately contains NUL bytes, so the BOM branch runs before
    the NUL rejection; the decoded text is then screened for control chars so
    a coincidental BOM on a binary file is still rejected."""
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        try:
            text = raw.decode("utf-16")
        except UnicodeDecodeError as exc:
            raise SkillFailure("input has a UTF-16 BOM but is not decodable: %s (%s)"
                               % (source, exc))
        if any(ord(ch) < 32 and ch not in "\t\n\r" for ch in text):
            raise SkillFailure("binary input (control bytes behind a UTF-16-like BOM) is "
                               "not a text table: %s" % source)
        return text, "utf-16"
    if b"\x00" in raw:
        raise SkillFailure("binary input (NUL bytes) is not a text table: %s" % source)
    for enc in ("utf-8-sig", "gb18030", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise SkillFailure("cannot decode input text: %s" % source)

def detect_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:30]
    if not lines:
        return ","
    best, best_count = ",", -1
    for d in (",", ";", "\t", "|"):
        counts = [l.count(d) for l in lines[:5]]
        if not all(c > 0 for c in counts):
            continue
        if max(counts) - min(counts) > max(2, min(counts)):
            continue
        total = sum(counts)
        if total > best_count:
            best, best_count = d, total
    return best

def read_table_file(path):
    """Read a delimited text table -> (header, body, meta)."""
    p = Path(path)
    if not p.is_file():
        raise SkillFailure("input file not found: %s" % path)
    raw = p.read_bytes()
    text, enc = decode_text(raw, str(path))
    delim = detect_delimiter(text)
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        raise SkillFailure("input table is empty: %s" % path)
    header = [h.strip() for h in rows[0]]
    body = rows[1:]
    meta = {"file": p.name, "format": "csv", "encoding": enc, "delimiter": repr(delim),
            "sha256": sha256_file(p)}
    _validate_header(header)
    return header, body, meta

def _validate_header(header):
    if len(header) < 2 or "" in header or len(header) != len(set(header)):
        raise SkillFailure("input needs >=2 distinct non-empty header names, got: %r" % (header,))

def quote_ident(name):
    return '"' + str(name).replace('"', '""') + '"'

def open_sqlite_ro(path):
    p = Path(path)
    conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = ON")
    row = conn.execute("PRAGMA query_only").fetchone()
    if not row or int(row[0]) != 1:
        conn.close()
        raise SkillFailure("could not enable SQLite PRAGMA query_only")
    return conn

def where_clauses(where, cols):
    """Build (clauses, params) for a --where JSON object against known columns."""
    if not isinstance(where, dict):
        raise SkillFailure("--where must be a JSON object")
    clauses, params = [], []
    for key, val in where.items():
        if key not in cols:
            raise SkillFailure("unknown --where column: %r" % key)
        if isinstance(val, list):
            if not val:
                raise SkillFailure("--where list for %r must not be empty" % key)
            clauses.append(quote_ident(key) + " IN (" + ", ".join("?" for _ in val) + ")")
            params.extend(val)
        elif isinstance(val, dict):
            raise SkillFailure("--where supports equality, null, or list values")
        else:
            clauses.append(quote_ident(key) + " IS ?")
            params.append(val)
    return clauses, params

def install_sqlite_authorizer(conn):
    def authorizer(action, arg1, arg2, dbname, source):
        if action not in ALLOWED_SQLITE_ACTIONS:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION and arg2 and str(arg2).lower() in BLOCKED_SQLITE_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK
    conn.set_authorizer(authorizer)

def read_sqlite_table(path, table=None, where=None):
    """Read-only SELECT of a SQLite table/view -> (header, body, meta)."""
    p = Path(path)
    if not p.is_file():
        raise SkillFailure("input file not found: %s" % path)
    if p.suffix.lower() not in SQLITE_SUFFIXES:
        raise SkillFailure("not a SQLite file: %s" % path)
    sha_before, size_before = sha256_file(p), p.stat().st_size
    try:
        conn = open_sqlite_ro(p)
    except sqlite3.Error as exc:
        raise SkillFailure("cannot open SQLite database read-only: %s" % exc)
    try:
        tabs = [r[0] for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
            "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        if not tabs:
            raise SkillFailure("SQLite database has no tables or views: %s" % path)
        if table is None:
            if len(tabs) != 1:
                raise SkillFailure("SQLite has tables/views %r; pass --table" % (tabs,))
            table = tabs[0]
        elif table not in tabs:
            raise SkillFailure("table %r not found; available: %r" % (table, tabs))
        cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % quote_ident(table))]
        if not cols:
            raise SkillFailure("could not read columns for SQLite table %r" % table)
        clauses, params = where_clauses(where, cols) if where is not None else ([], [])
        sql = "SELECT * FROM %s" % quote_ident(table)
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        install_sqlite_authorizer(conn)
        cur = conn.execute(sql, params)
        header = [d[0].strip() for d in cur.description]
        body = []
        for row in cur.fetchall():
            body.append(["" if v is None else
                         base64.b64encode(bytes(v)).decode("ascii") if isinstance(v, (bytes, bytearray, memoryview))
                         else str(v) for v in row])
    except sqlite3.DatabaseError as exc:
        raise SkillFailure("SQLite read-only query failed: %s" % exc)
    finally:
        try:
            conn.close()
        except Exception:
            pass
    if sha256_file(p) != sha_before or p.stat().st_size != size_before:
        raise SkillFailure("SQLite database changed during read-only read")
    _validate_header(header)
    meta = {"file": p.name, "format": "sqlite", "table": table, "where": where or None,
            "sha256": sha_before, "read_only_verified": True}
    return header, body, meta

def find_input(input_arg, case_arg):
    """Resolve --input: a file, or a directory holding one data file + case.json."""
    if not input_arg:
        raise SkillFailure("--input is required")
    p = Path(input_arg)
    if p.is_file():
        return p
    if p.is_dir():
        files = sorted(f for f in p.iterdir() if f.is_file()
                       and f.name.lower() != "case.json" and not f.name.startswith("."))
        if len(files) == 1:
            return files[0]
        if not files:
            raise SkillFailure("input directory %s contains no data file" % input_arg)
        raise SkillFailure("input directory %s contains several data files %r; pass --input explicitly"
                           % (input_arg, [f.name for f in files]))
    if case_arg and Path(case_arg).is_file():
        sibling = Path(case_arg).parent / str(input_arg)
        if sibling.is_file():
            return sibling
    raise SkillFailure("input file not found: %s" % input_arg)

def read_input(path, table=None, where=None):
    p = Path(path)
    if not p.is_file():
        raise SkillFailure("input file not found: %s" % path)
    if p.suffix.lower() in SQLITE_SUFFIXES:
        return read_sqlite_table(p, table, where)
    return read_table_file(p)

def _column_profile(header, body, col):
    """Content profile of one column: numeric share, cardinality, id-likeness."""
    i = header.index(col)
    cells = [str(row[i]).strip() for row in body
             if i < len(row) and not is_missing(str(row[i]).strip())]
    n = len(cells)
    prof = {"n": n, "n_unique": len(set(cells)) if n else 0, "numeric_share": 0.0,
            "unique_share": 0.0, "decimal_like": 0}
    if n:
        vals = [to_float(c) for c in cells]
        prof["numeric_share"] = sum(v is not None for v in vals) / n
        prof["unique_share"] = prof["n_unique"] / n
        prof["decimal_like"] = sum(v is not None and "." in c for c, v in zip(cells, vals))
    return prof

def structural_sniff(header, body):
    """Content-based column-role fallback when English vocabulary lists miss.

    value: continuous numeric column (>=70% floats, >2 uniques); group:
    low-cardinality column (2..12 uniques, >=2 rows each); unit: high-
    cardinality identifier without continuous decimals."""
    prof = {h: _column_profile(header, body, h) for h in header}

    def best(pred, key):
        cands = [h for h in header if pred(h)]
        return min(cands, key=key) if cands else None

    value_col = best(lambda h: prof[h]["numeric_share"] >= 0.7 and prof[h]["n_unique"] > 2,
                     lambda h: (-prof[h]["numeric_share"], -prof[h]["n_unique"], h))
    group_col = best(lambda h: h != value_col and 2 <= prof[h]["n_unique"] <= 12
                     and prof[h]["n"] >= 2 * prof[h]["n_unique"],
                     lambda h: (prof[h]["numeric_share"], prof[h]["n_unique"], h))
    unit_col = best(lambda h: h not in (value_col, group_col)
                    and prof[h]["unique_share"] >= 0.8 and prof[h]["n_unique"] > 2
                    and prof[h]["decimal_like"] == 0,
                    lambda h: (-prof[h]["unique_share"], h))
    return {"value": value_col, "group": group_col, "unit": unit_col}

def numeric_like_columns(header, body, exclude=()):
    """Columns that look like continuous numeric measurements (>=70% floats, >2 uniques)."""
    return [h for h in header if h not in exclude
            and (lambda p: p["numeric_share"] >= 0.7 and p["n_unique"] > 2)(
                _column_profile(header, body, h))]

def clean_grouped(header, body, group_col, value_col, unit_col, unit_conflict="average"):
    """Shared unit cleaning for grouped designs -> (groups, audit, no_unit_warning, policy_warnings).

    Cross-group unit conflicts are excluded entirely; exact unit/group/value duplicates
    keep the first row; within-group repeats with distinct values are averaged to the
    unit mean (default, loud warning on large spread) or excluded via the policy."""
    gi, vi = header.index(group_col), header.index(value_col)
    ui = header.index(unit_col) if unit_col else None
    audit, raw, seen = [], [], {}
    for row_no, row in enumerate(body, start=2):
        arm, val = row[gi].strip(), row[vi].strip()
        v = to_float(val)
        unit = row[ui].strip() if ui is not None else None
        reason = (("missing %s" % ("group" if not arm else "value")) if not arm or is_missing(val)
                  else "non-numeric value" if v is None
                  else "missing unit id" if ui is not None and not unit else None)
        if reason:
            audit.append({"row": row_no, "action": "incomplete", "reason": reason})
            continue
        if unit is not None:
            key = (unit, arm, v)
            if key in seen:
                audit.append({"row": row_no, "action": "duplicate", "reason":
                          "exact duplicate of row %d; first kept" % seen[key]})
                continue
            seen[key] = row_no
        raw.append((row_no, unit, arm, v))
    no_unit_warning, policy_warnings = None, []
    if unit_col is None:
        dup = len(raw) - len({(r[2], r[3]) for r in raw})
        if dup:
            no_unit_warning = ("no --unit column given: %d identical group/value rows were "
                               "retained (they may be genuine replicates)" % dup)
        groups = {}
        for _, _, arm, v in raw:
            groups.setdefault(arm, []).append(v)
        return groups, audit, no_unit_warning, policy_warnings
    arms_by_unit, raw_by_group = {}, {}
    for _, unit, arm, v in raw:
        arms_by_unit.setdefault(unit, set()).add(arm)
        raw_by_group.setdefault(arm, []).append(v)
    conflicts = {u for u, arms in arms_by_unit.items() if len(arms) > 1}
    kept = {}
    for row_no, unit, arm, v in raw:
        if unit in conflicts:
            audit.append({"row": row_no, "action": "conflict", "reason":
                          "unit %r appears in multiple groups; all its rows excluded" % unit})
            continue
        kept.setdefault((unit, arm), []).append((row_no, v))
    groups = {}
    for (unit, arm), entries in sorted(kept.items(), key=lambda kv: kv[0][1]):
        vals = [v for _, v in entries]
        if len(entries) > 1 and len(set(vals)) > 1:
            if unit_conflict == "exclude":
                for row_no, _ in entries:
                    audit.append({"row": row_no, "action": "conflict", "reason":
                                  "unit %r has %d distinct values in group %r; all excluded "
                                  "(--unit-conflict exclude)" % (unit, len(entries), arm)})
                continue
            avg = mean(vals)
            audit.append({"row": entries[0][0], "action": "aggregated", "reason":
                          "unit %r has %d distinct values in group %r; averaged to %.10g"
                          % (unit, len(entries), arm, avg)})
            spread, gsd = max(vals) - min(vals), sd(raw_by_group[arm])
            if gsd and spread >= gsd:
                policy_warnings.append(
                    "within-group repeat conflict: unit %r in group %r has values %r (spread "
                    "%.10g >= group SD %.10g); aggregated to unit mean %.10g; verify or use "
                    "--unit-conflict exclude" % (unit, arm, vals, spread, gsd, avg))
            groups.setdefault(arm, []).append(avg)
        else:
            groups.setdefault(arm, []).append(vals[0])
    return groups, audit, no_unit_warning, policy_warnings

def resolve_columns(header, body, value_arg, group_arg, unit_arg):
    """Vocabulary first, then structural fallback -> (value, group, unit, inference)."""
    def vocab(cands, override):
        if override:
            if override not in header:
                raise SkillFailure("column %r not in header %r" % (override, header))
            return override
        low = {h.lower(): h for h in header}
        return next((low[c] for c in cands if c in low), None)
    trio = [vocab(VALUE_CANDIDATES, value_arg), vocab(ARM_CANDIDATES, group_arg),
            vocab(UNIT_CANDIDATES, unit_arg)]
    sniff = structural_sniff(header, body) if None in trio else {}
    before = list(trio)
    trio = [t or sniff.get(k) for t, k in zip(trio, ("value", "group", "unit"))]
    used = any(b is None and t is not None for b, t in zip(before, trio))
    return trio + ["structural_fallback" if used else "vocabulary"]

def guess_unit_from_task(task_path):
    if not task_path or not Path(task_path).is_file():
        return None
    try:
        text = Path(task_path).read_text(encoding="utf-8", errors="ignore")[:20000]
    except OSError:
        return None
    import re
    for pat in (r"单位\s*[:：]?\s*([^\s，,。；;\n]+)", r"\bunit\s*[:=]\s*([^\s,;\n]+)"):
        m = re.search(pat, text, re.IGNORECASE)
        if m:
            tok = m.group(1).strip()
            if tok and tok.lower() not in MISSING_TOKENS and not tok.isdigit():
                return tok
    return None

def _unit_token(value):
    return "".join(ch for ch in str(value).strip().lower() if ch.isalnum() or ch == "_")

def resolve_unit(expected_unit, case, unit_col, header, task_path):
    """Physical measurement unit label, never the experimental-unit column name."""
    warnings = []
    if expected_unit:
        return str(expected_unit).strip(), "--expected-unit", warnings
    found = [(case.get(key).strip(), "case.json:%s" % key) for key in UNIT_LABEL_KEYS
             if isinstance(case.get(key), str) and case.get(key).strip()]
    if found:
        distinct = {v for v, _ in found}
        if len(distinct) > 1:
            warnings.append("case.json carries conflicting unit keys %r; no physical unit assumed"
                            % [k for k in UNIT_LABEL_KEYS if case.get(k)])
            return "", "conflict", warnings
        return found[0][0], found[0][1], warnings
    legacy = case.get("unit")
    if isinstance(legacy, str) and legacy.strip():
        unit_norm = _unit_token(legacy)
        collision = unit_col if unit_col and _unit_token(unit_col) == unit_norm else None
        if collision is None and header:
            header_map = {_unit_token(h): h for h in header}
            reserved = {_unit_token(c) for c in UNIT_CANDIDATES}
            if unit_norm in header_map and unit_norm in reserved:
                collision = header_map[unit_norm]
        if collision is None:
            return legacy.strip(), "case.json:unit", warnings
        warnings.append(
            "case.json key \"unit\" holds %r, the experimental-unit identifier column (%r), "
            "not a physical measurement unit; use \"measurement_unit\" or --expected-unit. "
            % (legacy.strip(), collision))
        return "", "case.json:unit(ambiguous)", warnings
    guessed = guess_unit_from_task(task_path)
    if guessed:
        return guessed, "task.md", warnings
    return "", "unspecified", warnings

# --------------------------------------------------------------- output contract
def _contract_value(spec):
    if isinstance(spec, str) and spec.strip():
        return spec.strip()
    if isinstance(spec, dict):
        for key in ("value", "path"):
            v = spec.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
    return None

def parse_contract(case, defaults):
    """Parse output_contract -> (paths, warnings, raw_contract)."""
    warnings = []
    raw = case.get("output_contract") if isinstance(case, dict) else None
    paths = dict(defaults)
    if raw is None:
        return paths, warnings, {}
    if not isinstance(raw, dict):
        raise SkillFailure("output_contract must be a JSON object mapping keys to paths")
    alias_to_key = {a: key for key, aliases in CONTRACT_ALIASES.items() for a in aliases}
    for key, spec in raw.items():
        canonical = alias_to_key.get(key)
        if canonical is None:
            warnings.append("output_contract key %r is not recognized (supported: %s); ignored"
                            % (key, ", ".join(CONTRACT_KEYS)))
            continue
        if canonical not in paths:
            continue
        val = _contract_value(spec)
        if val is None:
            if spec is not None:
                warnings.append("output_contract key %r has no usable path value; default kept"
                                % key)
            continue
        norm = val.replace("\\", "/")
        if os.path.isabs(val) or norm.startswith("/") or ".." in norm.split("/"):
            raise SkillFailure("unsafe output_contract path for %s: %r" % (key, val))
        paths[canonical] = norm
    if len(set(paths.values())) < len(paths):
        raise SkillFailure("output_contract paths collide: %r" % (paths,))
    return paths, warnings, raw

def copy_self(target, source):
    src = Path(source).resolve()
    ensure_parent(target)
    data = src.read_bytes()
    dst = Path(target)
    if dst.exists() and dst.read_bytes() == data:
        return
    dst.write_bytes(data)

def write_failed_result(out_dir, case_id, message, contract_paths, limitations=None,
                        warnings=None, input_sha=None):
    """Write a legal failed result.json (contract path keys null) and exit 2."""
    result = {
        "case_id": case_id,
        "status": "failed",
        "error": message,
        "script_version": VERSION,
        "warnings": list(warnings or []),
        "limitations": list(limitations or []),
    }
    for key, rel in (contract_paths or {}).items():
        result[key] = None
    if input_sha:
        result["inputs"] = {"sha256": input_sha}
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    write_json(out / "result.json", result)
    die(message)

def write_audit_files(out_dir, rel_path, audit_rows):
    """Write audit.json and sorted_audit.csv (1-based rows, deterministic)."""
    write_json(Path(out_dir) / rel_path, {"rows": audit_rows, "n_rows": len(audit_rows)})
    csv_path = Path(out_dir) / "sorted_audit.csv"
    ensure_parent(csv_path)
    with open(csv_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["row", "action", "reason"])
        for r in sorted(audit_rows, key=lambda r: (r.get("row", 0), r.get("action", ""))):
            w.writerow([r.get("row", ""), r.get("action", ""), r.get("reason", "")])

# -------------------------------------------------------------- distributions
def _betacf(a, b, x):
    maxit, eps, fpmin = 400, 3e-16, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, maxit + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < eps:
            break
    return h

def betai(a, b, x):
    """Regularized incomplete beta I_x(a, b)."""
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                  + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b

def norm_cdf(x):
    return 0.5 * math.erfc(-x / math.sqrt(2.0))

def norm_sf_two_sided(z):
    return math.erfc(abs(z) / math.sqrt(2.0))

def norm_ppf(p):
    """Inverse standard normal CDF (Acklam + one Halley refinement)."""
    if p <= 0.0 or p >= 1.0:
        raise ValueError("p out of (0,1)")
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00]
    plow, phigh = 0.02425, 1.0 - 0.02425
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        x = (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    elif p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        x = -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
            ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    else:
        q = p - 0.5
        r = q * q
        x = (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
            (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)
    # one Halley step against the erfc-based CDF drives the error to ~1e-16;
    # for p > 0.5 use the survival function to avoid 1 - p cancellation
    if p > 0.5:
        err = (1.0 - p) - 0.5 * math.erfc(x / math.sqrt(2.0))
    else:
        err = 0.5 * math.erfc(-x / math.sqrt(2.0)) - p
    u = err * math.sqrt(2.0 * math.pi) * math.exp(x * x / 2.0)
    return x - u / (1.0 + x * u / 2.0)

def t_cdf(x, df):
    if df <= 0:
        raise ValueError("df must be positive")
    x = float(x)
    if x == 0:
        return 0.5
    z = df / (df + x * x)
    ib = betai(df / 2.0, 0.5, z)
    return 1.0 - 0.5 * ib if x > 0 else 0.5 * ib

def t_sf_two_sided(t, df):
    return betai(df / 2.0, 0.5, df / (df + t * t))

def t_ppf(p, df):
    """Inverse Student t CDF by bracketed bisection (~1e-12 accuracy)."""
    if not (0.0 < p < 1.0):
        raise ValueError("p must be in (0,1)")
    if p == 0.5:
        return 0.0
    if p < 0.5:
        return -t_ppf(1.0 - p, df)
    lo, hi = 0.0, 1.0
    while t_cdf(hi, df) < p:
        hi *= 2.0
        if hi > 1e12:
            break
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-13 * max(1.0, hi):
            break
    return 0.5 * (lo + hi)

def f_sf(f_value, df1, df2):
    """Survival function P(F_{df1,df2} > f)."""
    if f_value is None or df1 is None or df2 is None or df1 <= 0 or df2 <= 0:
        return None
    if f_value <= 0.0:
        return 1.0
    if math.isinf(f_value):
        return 0.0
    z = df2 / (df2 + df1 * f_value)
    return max(0.0, min(1.0, betai(df2 / 2.0, df1 / 2.0, z)))

def _gamma_series(a, x):
    maxit, eps = 500, 3e-15
    ap, summ, delt = a, 1.0 / a, 1.0 / a
    for _ in range(1, maxit + 1):
        ap += 1.0
        delt *= x / ap
        summ += delt
        if abs(delt) < abs(summ) * eps:
            break
    return summ * math.exp(-x + a * math.log(x) - math.lgamma(a))

def _gamma_cf(a, x):
    maxit, eps, fpmin = 500, 3e-15, 1e-300
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b if abs(b) > fpmin else 1.0 / fpmin
    h = d
    for i in range(1, maxit + 1):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < fpmin:
            d = fpmin
        c = b + an / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delt = d * c
        h *= delt
        if abs(delt - 1.0) < eps:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h

def chi2_sf(x, df):
    if x is None or df is None or df <= 0:
        return None
    if x <= 0.0:
        return 1.0
    a, xx = df / 2.0, x / 2.0
    if xx < a + 1.0:
        return max(0.0, min(1.0, 1.0 - _gamma_series(a, xx)))
    return max(0.0, min(1.0, _gamma_cf(a, xx)))

# ------------------------------------------------------------ moments and tests
def mean(xs):
    return sum(xs) / len(xs) if xs else None

def median(xs):
    n = len(xs)
    if n == 0:
        return None
    s = sorted(xs)
    if n % 2:
        return s[n // 2]
    return 0.5 * (s[n // 2 - 1] + s[n // 2])

def sample_var(xs):
    n = len(xs)
    if n < 2:
        return None
    m = mean(xs)
    return sum((x - m) ** 2 for x in xs) / (n - 1)

def sd(xs):
    v = sample_var(xs)
    return None if v is None else math.sqrt(v)

def quantile_linear(xs, q):
    s = sorted(xs)
    n = len(s)
    if n == 0:
        return None
    if n == 1:
        return s[0]
    h = (n - 1) * q
    lo = int(math.floor(h))
    hi = min(lo + 1, n - 1)
    return s[lo] + (h - lo) * (s[hi] - s[lo])

def skew_kurt(xs):
    n = len(xs)
    if n < 3:
        return {"skewness": None, "excess_kurtosis": None}
    m = mean(xs)
    s = sd(xs)
    if not s:
        return {"skewness": None, "excess_kurtosis": None}
    skew = sum((x - m) ** 3 for x in xs) / (n * s ** 3)
    kurt = sum((x - m) ** 4 for x in xs) / (n * s ** 4) - 3.0
    return {"skewness": skew, "excess_kurtosis": kurt}

def outlier_bounds(xs):
    q1, q3 = quantile_linear(xs, 0.25), quantile_linear(xs, 0.75)
    iqr = q3 - q1
    return q1 - 1.5 * iqr, q3 + 1.5 * iqr

def describe(xs, ci_level=0.95):
    """Deterministic descriptive statistics for one sample."""
    n = len(xs)
    out = {"n": n}
    if n == 0:
        return out
    m = mean(xs)
    out["mean"] = m
    if n >= 2:
        s = sd(xs)
        se = s / math.sqrt(n)
        out.update({"sd": s, "se": se, "variance": sample_var(xs),
                    "mean_ci_lower": m - t_ppf(1.0 - (1.0 - ci_level) / 2.0, n - 1) * se,
                    "mean_ci_upper": m + t_ppf(1.0 - (1.0 - ci_level) / 2.0, n - 1) * se})
    out.update({"median": median(xs), "min": min(xs), "max": max(xs),
                "q1": quantile_linear(xs, 0.25), "q3": quantile_linear(xs, 0.75)})
    if n >= 3:
        out.update(skew_kurt(xs))
        lo, hi = outlier_bounds(xs)
        out["tukey_outliers"] = sum(1 for x in xs if x < lo or x > hi)
    out["n_unique"] = len(set(xs))
    return out

def shapiro_wilk(xs):
    """Shapiro-Wilk W and p (Royston 1995 approximation)."""
    n = len(xs)
    if n < 3:
        return {"n": n, "W": None, "p": None, "note": "n<3"}
    if n > 5000:
        return {"n": n, "W": None, "p": None, "note": "n>5000 not supported"}
    s = sorted(xs)
    if s[0] == s[-1]:
        return {"n": n, "W": None, "p": None, "note": "all values identical"}
    m = [norm_ppf((i - 0.375) / (n + 0.25)) for i in range(1, n + 1)]
    mtm = sum(x * x for x in m)
    c = [x / math.sqrt(mtm) for x in m]
    mm = mean(s)
    den = sum((x - mm) ** 2 for x in s)
    if den == 0:
        return {"n": n, "W": None, "p": None, "note": "zero variance"}
    if n == 3:
        a = [-math.sqrt(2.0) / 2.0, 0.0, math.sqrt(2.0) / 2.0]
        W = max(0.75, min(1.0, (sum(a[i] * s[i] for i in range(n))) ** 2 / den))
        pv = max(0.0, min(1.0, 1.0 - 6.0 / math.pi * math.acos(math.sqrt(W))))
        return {"n": n, "W": W, "p": pv}
    u = n ** -0.5
    an = c[n - 1] + 0.221157 * u - 0.147981 * u ** 2 - 2.071190 * u ** 3 \
        + 4.434685 * u ** 4 - 2.706056 * u ** 5
    anm1 = c[n - 2] + 0.042981 * u - 0.293762 * u ** 2 - 1.752461 * u ** 3 \
        + 5.682633 * u ** 4 - 3.582633 * u ** 5
    if n <= 5:
        phi = (mtm - 2 * m[n - 1] ** 2) / (1.0 - 2 * an ** 2)
    else:
        phi = (mtm - 2 * m[n - 1] ** 2 - 2 * m[n - 2] ** 2) / (1.0 - 2 * an ** 2 - 2 * anm1 ** 2)
    a = [x / math.sqrt(phi) for x in m]
    if n > 5:
        a[n - 2] = anm1
        a[1] = -anm1
    a[n - 1] = an
    a[0] = -an
    W = min(1.0, (sum(a[i] * s[i] for i in range(n))) ** 2 / den)
    if n <= 11:
        uu = float(n)
        gamma = -2.273 + 0.459 * uu
        mu = 0.5440 - 0.39978 * uu + 0.025054 * uu ** 2 - 0.0006714 * uu ** 3
        sigma = math.exp(1.3822 - 0.77857 * uu + 0.062767 * uu ** 2 - 0.0020322 * uu ** 3)
        arg = gamma - math.log(1.0 - W)
        if arg <= 0.0:
            return {"n": n, "W": W, "p": None, "note": "p not computable"}
        gW = -math.log(arg)
    else:
        ul = math.log(n)
        mu = -1.5861 - 0.31082 * ul - 0.083751 * ul ** 2 + 0.0038915 * ul ** 3
        sigma = math.exp(-0.4803 - 0.082676 * ul + 0.0030302 * ul ** 2)
        gW = math.log(1.0 - W) if W < 1.0 else -1e9
    z = (gW - mu) / sigma
    return {"n": n, "W": W, "p": 0.5 * math.erfc(z / math.sqrt(2.0))}

def levene_test(a, b, center="median"):
    """Two-sample Levene / Brown-Forsythe (median-centered) test."""
    da = [abs(x - (median(a) if center == "median" else mean(a))) for x in a]
    db = [abs(x - (median(b) if center == "median" else mean(b))) for x in b]
    na, nb = len(da), len(db)
    if na < 2 or nb < 2:
        return {"n_a": na, "n_b": nb, "F": None, "p": None, "note": "need n>=2 per group"}
    ga, gb, grand = mean(da), mean(db), mean(da + db)
    ssb = na * (ga - grand) ** 2 + nb * (gb - grand) ** 2
    ssw = sum((x - ga) ** 2 for x in da) + sum((x - gb) ** 2 for x in db)
    df2 = na + nb - 2
    if ssw == 0.0:
        return {"n_a": na, "n_b": nb, "F": None, "p": None,
                "note": "zero within-group deviation variance"}
    F = ssb / (ssw / df2)
    return {"n_a": na, "n_b": nb, "center": center, "F": F, "df1": 1, "df2": df2,
            "p": t_sf_two_sided(math.sqrt(F), df2)}

def brown_forsythe(groups, group_order):
    devs = [[abs(x - median(groups[g])) for x in groups[g]] for g in group_order]
    k = len(group_order)
    ns = [len(d) for d in devs]
    n_total = sum(ns)
    if k < 2 or n_total <= k:
        return {"method": "Brown-Forsythe (median-centered Levene)", "F": None, "df1": k - 1,
                "df2": n_total - k, "p": None, "note": "insufficient groups or residual df"}
    means = [mean(d) for d in devs]
    grand = mean([x for d in devs for x in d])
    ssb = sum(ns[i] * (means[i] - grand) ** 2 for i in range(k))
    ssw = sum(sum((x - means[i]) ** 2 for x in devs[i]) for i in range(k))
    df1, df2 = k - 1, n_total - k
    if ssw <= 0.0:
        return {"method": "Brown-Forsythe (median-centered Levene)", "F": None, "df1": df1,
                "df2": df2, "p": None, "note": "zero within-group deviation variance"}
    F = (ssb / df1) / (ssw / df2)
    return {"method": "Brown-Forsythe (median-centered Levene)", "F": F, "df1": df1,
            "df2": df2, "p": f_sf(F, df1, df2), "center": "median"}

def welch_t(a, b, ci_level=0.95):
    """Welch t on b - a (independent groups, Welch-Satterthwaite df)."""
    na, nb = len(a), len(b)
    ma, mb = mean(a), mean(b)
    va, vb = sample_var(a), sample_var(b)
    diff = mb - ma
    if va is None or vb is None:
        return {"method": "Welch t-test (two-sided)", "n_a": na, "n_b": nb, "mean_a": ma,
                "mean_b": mb, "diff_b_minus_a": diff, "degenerate": True,
                "note": "at least one group has fewer than 2 observations"}
    se = math.sqrt(va / na + vb / nb)
    base = {"method": "Welch t-test (two-sided)", "n_a": na, "n_b": nb, "mean_a": ma,
            "mean_b": mb, "diff_b_minus_a": diff, "se": se, "ci_level": ci_level}
    if se == 0.0:
        base.update({"df": None, "t": None, "p": None, "ci_lower": diff, "ci_upper": diff,
                     "degenerate": True, "note": "zero standard error; t undefined"})
        return base
    df = (va / na + vb / nb) ** 2 / ((va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1))
    tstat = diff / se
    crit = t_ppf(1.0 - (1.0 - ci_level) / 2.0, df)
    base.update({"df": df, "t": tstat, "p": t_sf_two_sided(tstat, df), "degenerate": False,
                 "ci_lower": diff - crit * se, "ci_upper": diff + crit * se})
    return base

def paired_t(diffs, ci_level=0.95):
    n = len(diffs)
    base = {"method": "paired t-test (two-sided, comparison - baseline)", "n_pairs": n}
    if n < 2:
        base.update({"degenerate": True, "note": "fewer than 2 complete pairs"})
        return base
    m = mean(diffs)
    s = sd(diffs)
    base["mean_diff"] = m
    if s is None or s <= 1e-12 * max(1.0, abs(m)):
        # Degenerate guard: sd at floating-point-noise level (e.g. constant
        # differences) must never divide into a t / dz of 1e15.
        base.update({"sd_diff": s, "degenerate": True, "t": None, "p": None, "df": n - 1,
                     "ci_lower": m, "ci_upper": m,
                     "note": "degenerate zero variance of paired differences; t statistic "
                             "and standardized effect size (Cohen's dz) are undefined"})
        return base
    se = s / math.sqrt(n)
    tstat = m / se
    crit = t_ppf(1.0 - (1.0 - ci_level) / 2.0, n - 1)
    base.update({"sd_diff": s, "se": se, "df": n - 1, "t": tstat, "p": t_sf_two_sided(tstat, n - 1),
                 "ci_level": ci_level, "ci_lower": m - crit * se, "ci_upper": m + crit * se,
                 "degenerate": False})
    return base

def student_t(a, b, ci_level=0.95):
    """Student pooled-variance t on b - a."""
    na, nb = len(a), len(b)
    ma, mb = mean(a), mean(b)
    va, vb = sample_var(a), sample_var(b)
    if va is None or vb is None:
        return {"method": "Student t-test (pooled, two-sided)", "n_a": na, "n_b": nb,
                "mean_a": ma, "mean_b": mb, "diff_b_minus_a": mb - ma, "degenerate": True,
                "note": "at least one group has fewer than 2 observations"}
    df = na + nb - 2
    sp2 = ((na - 1) * va + (nb - 1) * vb) / df
    se = math.sqrt(sp2 * (1.0 / na + 1.0 / nb))
    diff = mb - ma
    base = {"method": "Student t-test (pooled, two-sided)", "n_a": na, "n_b": nb,
            "mean_a": ma, "mean_b": mb, "diff_b_minus_a": diff, "se": se,
            "df": df, "pooled_variance": sp2, "ci_level": ci_level}
    if se == 0.0:
        base.update({"t": None, "p": None, "ci_lower": diff, "ci_upper": diff,
                     "degenerate": True, "note": "zero pooled standard error; t undefined"})
        return base
    tstat = diff / se
    crit = t_ppf(1.0 - (1.0 - ci_level) / 2.0, df)
    base.update({"t": tstat, "p": t_sf_two_sided(tstat, df), "degenerate": False,
                 "ci_lower": diff - crit * se, "ci_upper": diff + crit * se})
    return base

def effect_size(a, b, ci_level=0.95):
    """Cohen's d and Hedges' g (b - a, pooled SD) with approximate CIs."""
    na, nb = len(a), len(b)
    va, vb = sample_var(a), sample_var(b)
    out = {"cohens_d": None, "hedges_g": None, "d_ci_lower": None, "d_ci_upper": None,
           "d_df": na + nb - 2, "d_ci_level": ci_level}
    if va is None or vb is None:
        return out
    sp2 = ((na - 1) * va + (nb - 1) * vb) / (na + nb - 2)
    sp = math.sqrt(sp2)
    if sp == 0.0:
        out["note"] = "pooled SD is zero; standardized effect undefined"
        return out
    d = (mean(b) - mean(a)) / sp
    j = 1.0 - 3.0 / (4.0 * (na + nb - 2) - 1.0)
    g = d * j
    se_d = math.sqrt((na + nb) / (na * nb) + d * d / (2.0 * (na + nb - 2)))
    crit = t_ppf(1.0 - (1.0 - ci_level) / 2.0, na + nb - 2)
    out.update({"cohens_d": d, "hedges_g": g, "d_ci_lower": d - crit * se_d,
                "d_ci_upper": d + crit * se_d, "pooled_sd": sp, "se_d": se_d, "hedges_j": j})
    return out

def cohens_dz(diffs, ci_level=0.95):
    n = len(diffs)
    out = {"cohens_dz": None, "dz_ci_lower": None, "dz_ci_upper": None, "ci_level": ci_level}
    if n < 2:
        return out
    s = sd(diffs)
    m = mean(diffs)
    if s is None or s <= 1e-12 * max(1.0, abs(m)):
        out["degenerate"] = True
        out["note"] = ("degenerate zero variance of paired differences; t statistic and "
                        "standardized effect size (Cohen's dz) are undefined")
        return out
    dz = m / s
    se = math.sqrt(1.0 / n + dz * dz / (2.0 * n))
    crit = t_ppf(1.0 - (1.0 - ci_level) / 2.0, n - 1)
    out.update({"cohens_dz": dz, "dz_ci_lower": dz - crit * se, "dz_ci_upper": dz + crit * se})
    return out

def _tie_correction(values):
    from collections import Counter
    counts = Counter(values)
    return sum(c ** 3 - c for c in counts.values())

MWU_EXACT_MAX_N = 25

def _mwu_exact_counts_upto(n1, n2, lo):
    """counts[u] = # merge paths with Mann-Whitney U == u, for u <= lo (no ties).

    Integer lattice-path DP: f(i, j, u) = f(i-1, j, u-j) + f(i, j-1, u), where
    the last merged element is from sample 1 (adds j pairs) or sample 2 (adds
    none). The u axis is truncated at lo, which is all the p-value and CI
    critical values ever need thanks to the u <-> n1*n2 - u symmetry.
    """
    lo = max(0, min(int(lo), n1 * n2))
    prev = [[0] * (lo + 1) for _ in range(n2 + 1)]
    for j in range(n2 + 1):
        prev[j][0] = 1
    for _ in range(1, n1 + 1):
        cur = [[0] * (lo + 1) for _ in range(n2 + 1)]
        cur[0][0] = 1
        for j in range(1, n2 + 1):
            row, shifted, base = cur[j], prev[j], cur[j - 1]
            for u in range(lo + 1):
                v = base[u]
                if u >= j:
                    add = shifted[u - j]
                    if add:
                        v += add
                row[u] = v
        prev = cur
    return prev[n2]

def _mwu_exact_two_sided_p(u, n1, n2):
    """Exact two-sided p for tie-free U of sample 1 (scipy method='exact')."""
    max_u = n1 * n2
    u = int(round(u))
    if u <= 0 or u >= max_u:
        return 2.0 / math.comb(n1 + n2, n1)
    lo = min(u, max_u - u)
    counts = _mwu_exact_counts_upto(n1, n2, lo)
    total = math.comb(n1 + n2, n1)
    # by symmetry 2*min(P(U <= u), P(U >= u)) == 2*P(U <= min(u, max_u - u))
    return min(1.0, 2.0 * sum(counts) / total)

def _mwu_exact_crit(n1, n2, alpha):
    """Largest c with P(U <= c) <= alpha under the tie-free null (or None)."""
    max_u = n1 * n2
    total = math.comb(n1 + n2, n1)
    counts = _mwu_exact_counts_upto(n1, n2, max_u)
    cum, c = 0, -1
    for u in range(max_u + 1):
        cum += counts[u]
        if cum > alpha * total:
            break
        c = u
    return c

def mann_whitney(a, b):
    """Mann-Whitney U (U for sample a) two-sided p, scipy-compatible."""
    na, nb = len(a), len(b)
    allv = sorted(a + b)
    # average ranks for ties
    pos = {}
    for idx, v in enumerate(allv):
        pos.setdefault(v, []).append(idx + 1)
    avg = {v: sum(ps) / len(ps) for v, ps in pos.items()}
    u = sum(avg[v] for v in a) - na * (na + 1) / 2.0
    base = {"method": "Mann-Whitney U test (two-sided)", "n_a": na, "n_b": nb,
            "U": u, "U_for": "sample a"}
    ties = _tie_correction(allv) > 0
    if not ties and na <= MWU_EXACT_MAX_N and nb <= MWU_EXACT_MAX_N:
        base.update({"p": _mwu_exact_two_sided_p(u, na, nb), "mode": "exact"})
        return base
    n = na + nb
    mu = na * nb / 2.0
    sigma = math.sqrt(na * nb / 12.0 * ((n + 1) - _tie_correction(allv) / (n * (n - 1.0))))
    if sigma == 0:
        base.update({"p": None, "mode": "asymptotic", "note": "zero variance of U"})
        return base
    # scipy-compatible: evaluate the upper-tail statistic with the 0.5 continuity
    # correction always subtracted (SF convention)
    u_eff = max(u, na * nb - u)
    z = (u_eff - mu - 0.5) / sigma
    p_value = min(1.0, 2.0 * 0.5 * math.erfc(z / math.sqrt(2.0)))
    base.update({"p": p_value,
                 "mode": "asymptotic (tie-corrected, continuity-corrected; exact only for "
                         "tie-free na, nb <= %d)" % MWU_EXACT_MAX_N})
    return base

def _signed_rank_counts(n):
    """counts[t] = number of sign assignments with T+ == t, t = 0..n(n+1)/2."""
    max_t = n * (n + 1) // 2
    dist = [1.0] + [0.0] * max_t
    for r in range(1, n + 1):
        for k in range(max_t, r - 1, -1):
            dist[k] += dist[k - r]
    return dist

def _wilcoxon_exact_p(t, n):
    """Two-sided exact p for the signed-rank sum T+ (no ties, no zeros)."""
    max_t = n * (n + 1) // 2
    if t < 0 or t > max_t:
        return 0.0 if t > max_t else 1.0
    dist = _signed_rank_counts(n)
    total = 2.0 ** n
    cdf = sum(dist[:t + 1]) / total
    sf = sum(dist[t:]) / total
    return min(1.0, 2.0 * min(cdf, sf))

def wilcoxon_signed_rank(diffs):
    """Wilcoxon signed-rank test on differences, scipy-compatible (zeros dropped, exact when n<=25 and no ties, otherwise tie-corrected normal approximati..."""
    d = [x for x in diffs if x != 0.0]
    nz = len(diffs) - len(d)
    base = {"method": "Wilcoxon signed-rank test (two-sided)", "n_pairs": len(diffs),
            "n_zero_differences_dropped": nz}
    n = len(d)
    if n < 1:
        base.update({"W": None, "p": None, "note": "no non-zero differences"})
        return base
    ranks_abs = sorted((abs(x), i) for i, x in enumerate(d))
    pos = {}
    for r, (v, _) in enumerate(ranks_abs, start=1):
        pos.setdefault(v, []).append(r)
    avg = {v: sum(ps) / len(ps) for v, ps in pos.items()}
    w_plus = sum(avg[abs(x)] for x in d if x > 0)
    base["W"] = w_plus
    ties = _tie_correction([v for v, _ in ranks_abs]) > 0
    if not ties and n <= 25:
        base.update({"p": _wilcoxon_exact_p(int(round(w_plus)), n), "mode": "exact"})
        return base
    mu = n * (n + 1) / 4.0
    sigma = math.sqrt(n * (n + 1) * (2 * n + 1) / 24.0
                      - _tie_correction([v for v, _ in ranks_abs]) / 48.0)
    if sigma == 0:
        base.update({"p": None, "mode": "asymptotic", "note": "zero variance of W"})
        return base
    z = (w_plus - mu) / sigma
    base.update({"p": norm_sf_two_sided(z), "mode": "asymptotic (tie-corrected)"})
    return base

def _wilcoxon_crit(n, alpha, tie_corr=0.0):
    """Largest c with P(T+ <= c) <= alpha (exact tie-free n<=25, else normal)."""
    max_t = n * (n + 1) // 2
    if n <= 25 and tie_corr <= 0.0:
        dist = _signed_rank_counts(n)
        total = 2.0 ** n
        cum, c = 0.0, -1
        for t in range(max_t + 1):
            cum += dist[t]
            if cum > alpha * total:
                break
            c = t
        return c
    mu = n * (n + 1) / 4.0
    sigma = math.sqrt(n * (n + 1) * (2 * n + 1) / 24.0 - tie_corr / 48.0)
    if sigma <= 0:
        return None
    return int(math.floor(mu - norm_ppf(1.0 - alpha / 2.0) * sigma))

def wilcoxon_effect(diffs, ci_level=0.95):
    """Matched-pairs rank-biserial r_rb, Hodges-Lehmann pseudomedian and CI.

    r_rb = (W+ - W-) / (W+ + W-) with average ranks and zeros dropped; the
    pseudomedian is the median of the Walsh averages (d_i + d_j) / 2, i <= j;
    the CI is [W_(c+1), W_(N-c)] over the sorted Walsh averages (N = n(n+1)/2),
    with c the alpha/2 critical value of the null T+ distribution.
    """
    d = [x for x in diffs if x != 0.0]
    out = {"r_rb": None, "hl_pseudomedian": None, "hl_pseudomedian_ci_lower": None,
           "hl_pseudomedian_ci_upper": None, "hl_pseudomedian_ci_level": ci_level}
    n = len(d)
    if n < 1:
        out["note"] = "no non-zero differences; rank-biserial correlation and pseudomedian undefined"
        return out
    ranks_abs = sorted((abs(x), i) for i, x in enumerate(d))
    pos = {}
    for r, (v, _) in enumerate(ranks_abs, start=1):
        pos.setdefault(v, []).append(r)
    avg = {v: sum(ps) / len(ps) for v, ps in pos.items()}
    w_plus = sum(avg[abs(x)] for x in d if x > 0)
    total_rank = n * (n + 1) / 2.0
    out["r_rb"] = 2.0 * w_plus / total_rank - 1.0
    out["direction"] = "positive differences"
    if n > 1000:
        out["hl_note"] = "n > 1000: Walsh averages not computed; pseudomedian and CI undefined"
        return out
    walsh = sorted((d[i] + d[j]) / 2.0 for i in range(n) for j in range(i, n))
    out["hl_pseudomedian"] = median(walsh)
    n_w = len(walsh)
    tie_corr = _tie_correction([v for v, _ in ranks_abs])
    c = _wilcoxon_crit(n, (1.0 - ci_level) / 2.0, tie_corr)
    if c is None or c < 0 or n_w - c - 1 < c:
        out["hl_note"] = ("too few non-zero differences for a Hodges-Lehmann CI at this "
                          "confidence level")
        return out
    out["hl_pseudomedian_ci_lower"] = walsh[c]
    out["hl_pseudomedian_ci_upper"] = walsh[n_w - c - 1]
    out["hl_ci_mode"] = "exact (tie-free n <= 25)" if (n <= 25 and tie_corr <= 0) \
        else "normal approximation (tie-corrected)"
    return out

def mwu_effect(a, b, ci_level=0.95):
    """Rank-biserial r_rb, CLES and Hodges-Lehmann location shift with CI (b - a).

    r_rb = 2*P(B > A) + P(B == A) - 1; CLES = P(B > A) + 0.5*P(B == A)
    (both from U of sample b with average ranks); the HL shift is the median of
    the pairwise differences b_j - a_i; the CI is [D_(c+1), D_(m-c)] over the
    sorted differences, with c the alpha/2 critical value of the null U law.
    """
    na, nb = len(a), len(b)
    out = {"r_rb": None, "cles": None, "hl_shift": None, "hl_shift_ci_lower": None,
           "hl_shift_ci_upper": None, "hl_shift_ci_level": ci_level, "direction": "B - A"}
    if na < 1 or nb < 1:
        out["note"] = "an empty group leaves rank-biserial, CLES and the HL shift undefined"
        return out
    allv = sorted(a + b)
    pos = {}
    for idx, v in enumerate(allv):
        pos.setdefault(v, []).append(idx + 1)
    avg = {v: sum(ps) / len(ps) for v, ps in pos.items()}
    u_a = sum(avg[v] for v in a) - na * (na + 1) / 2.0
    u_b = na * nb - u_a
    out["cles"] = u_b / (na * nb)
    out["cles_note"] = "CLES = P(B > A) + 0.5 * P(B = A)"
    out["r_rb"] = 2.0 * u_b / (na * nb) - 1.0
    m = na * nb
    if m > 400000:
        out["hl_note"] = "more than 400000 cross pairs; Hodges-Lehmann shift and CI not computed"
        return out
    pairs = sorted(bj - ai for bj in b for ai in a)
    out["hl_shift"] = median(pairs)
    alpha = 1.0 - ci_level
    ties = _tie_correction(allv) > 0
    if not ties and na <= MWU_EXACT_MAX_N and nb <= MWU_EXACT_MAX_N:
        c = _mwu_exact_crit(na, nb, alpha / 2.0)
        mode = "exact (tie-free na, nb <= %d)" % MWU_EXACT_MAX_N
    else:
        n = na + nb
        sigma = math.sqrt(na * nb / 12.0 * ((n + 1) - _tie_correction(allv) / (n * (n - 1.0))))
        c = None if sigma <= 0 else int(math.floor(na * nb / 2.0
                                                    - norm_ppf(1.0 - alpha / 2.0) * sigma))
        mode = "normal approximation (tie-corrected)"
    if c is None or c < 0 or m - c - 1 < c:
        out["hl_note"] = ("groups too small for a Hodges-Lehmann CI at this confidence "
                          "level (%s)" % mode)
        return out
    out["hl_shift_ci_lower"] = pairs[c]
    out["hl_shift_ci_upper"] = pairs[m - c - 1]
    out["hl_ci_mode"] = mode
    return out

def kruskal_wallis(groups, group_order):
    """Kruskal-Wallis H with tie correction; chi-square approximation."""
    data = [(v, g) for g in group_order for v in groups[g]]
    data.sort(key=lambda t: t[0])
    pos = {}
    for idx, (v, _) in enumerate(data, start=1):
        pos.setdefault(v, []).append(idx)
    avg = {v: sum(ps) / len(ps) for v, ps in pos.items()}
    n = len(data)
    rank_sums = {}
    for v, g in data:
        rank_sums[g] = rank_sums.get(g, 0.0) + avg[v]
    ns = {g: len(groups[g]) for g in group_order}
    h = 12.0 / (n * (n + 1)) * sum(rank_sums[g] ** 2 / ns[g] for g in group_order) - 3.0 * (n + 1)
    tie = _tie_correction([v for v, _ in data])
    if tie > 0 and n > 2:
        h = h / (1.0 - tie / (n ** 3 - n))
    k = len(group_order)
    return {"method": "Kruskal-Wallis test (tie-corrected, chi-square approximation)",
            "H": h, "df": k - 1, "p": chi2_sf(h, k - 1), "n_total": n}

def adjust_pvalues(pvals, method):
    """Adjusted p-values in input order (holm / bh / bonferroni / none)."""
    m = len(pvals)
    if m == 0:
        return []
    method = method.lower()
    if method == "none":
        return list(pvals)
    if method == "bonferroni":
        return [min(1.0, max(0.0, p) * m) for p in pvals]
    order = sorted(range(m), key=lambda i: (pvals[i], i))
    adjusted = [0.0] * m
    if method == "holm":
        running = 0.0
        for rank, idx in enumerate(order, start=1):
            running = max(running, min(1.0, max(0.0, pvals[idx]) * (m - rank + 1)))
            adjusted[idx] = min(1.0, running)
        return adjusted
    if method in ("bh", "fdr_bh", "benjamini-hochberg"):
        running = 1.0
        for rank in range(m, 0, -1):
            idx = order[rank - 1]
            running = min(running, min(1.0, max(0.0, pvals[idx]) * m / rank))
            adjusted[idx] = min(1.0, running)
        return adjusted
    raise ValueError("unknown correction method: %s" % method)

def _rankdata(xs):
    order = sorted(range(len(xs)), key=lambda i: xs[i])
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        avg = (i + j) / 2.0 + 1.0
        for k in range(i, j + 1):
            ranks[order[k]] = avg
        i = j + 1
    return ranks

def pearson_r(xs, ys):
    n = len(xs)
    if n < 2:
        return None
    mx, my = mean(xs), mean(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = math.sqrt(sum((x - mx) ** 2 for x in xs) * sum((y - my) ** 2 for y in ys))
    if den == 0:
        return None
    return max(-1.0, min(1.0, num / den))

def corr_p_value(r, n):
    if r is None or n < 3 or abs(r) >= 1.0:
        return None
    t = abs(r) * math.sqrt((n - 2) / (1.0 - r * r))
    return t_sf_two_sided(t, n - 2)

def correlation_summary(names, columns):
    """Pearson/Spearman correlation matrix summary among numeric columns."""
    out = {"variables": list(names), "pearson": {}, "spearman": {}}
    for i, ni in enumerate(names):
        for j, nj in enumerate(names):
            if j <= i:
                continue
            xs, ys = columns[i], columns[j]
            n = len(xs)
            pr = pearson_r(xs, ys)
            sr = pearson_r(_rankdata(xs), _rankdata(ys))
            out["pearson"]["%s~%s" % (ni, nj)] = {
                "r": pr, "p": corr_p_value(pr, n), "n": n,
                "method": "Pearson (t approximation)"}
            out["spearman"]["%s~%s" % (ni, nj)] = {
                "r": sr, "p": corr_p_value(sr, n), "n": n,
                "method": "Spearman (t approximation on ranks)"}
    return out

class LinearAlgebraError(Exception):
    pass

def ols_fit(X, y):
    """Householder QR least squares for full-rank X (intercept included)."""
    n = len(X)
    m = len(X[0]) if n else 0
    if m == 0 or n < m:
        raise LinearAlgebraError("design matrix has too few rows")
    R = [row[:] for row in X]
    reflectors = []
    for k in range(m):
        normx = math.sqrt(sum(R[i][k] * R[i][k] for i in range(k, n)))
        if normx == 0.0 or not math.isfinite(normx):
            raise LinearAlgebraError("rank-deficient column at position %d" % (k + 1))
        x0 = R[k][k]
        alpha = -math.copysign(normx, x0) if x0 != 0.0 else -normx
        v = [0.0] * k + [R[i][k] for i in range(k, n)]
        v[k] -= alpha
        vnorm = math.sqrt(sum(v[i] * v[i] for i in range(k, n)))
        if vnorm == 0.0:
            raise LinearAlgebraError("degenerate Householder vector at column %d" % (k + 1))
        for i in range(k, n):
            v[i] /= vnorm
        for j in range(k, m):
            dot = sum(v[i] * R[i][j] for i in range(k, n))
            for i in range(k, n):
                R[i][j] -= 2.0 * v[i] * dot
        R[k][k] = alpha
        for i in range(k + 1, n):
            R[i][k] = 0.0
        reflectors.append((k, v))
    diag = [R[i][i] for i in range(m)]
    max_diag = max(abs(d) for d in diag)
    if max_diag == 0.0 or not math.isfinite(max_diag):
        raise LinearAlgebraError("zero or non-finite design rank")
    if min(abs(d) for d in diag) <= max(1e-12 * max_diag, 1e-300):
        raise LinearAlgebraError("design matrix is rank deficient (collinear/constant predictors)")
    Q = [[1.0 if i == j else 0.0 for j in range(m)] for i in range(n)]
    for k, v in reversed(reflectors):
        for j in range(m):
            dot = sum(v[i] * Q[i][j] for i in range(k, n))
            for i in range(k, n):
                Q[i][j] -= 2.0 * v[i] * dot
    Qty = [sum(Q[i][j] * y[i] for i in range(n)) for j in range(m)]
    beta = [0.0] * m
    for i in range(m - 1, -1, -1):
        s = Qty[i] - sum(R[i][j] * beta[j] for j in range(i + 1, m))
        beta[i] = s / R[i][i]
    fitted = [sum(X[i][j] * beta[j] for j in range(m)) for i in range(n)]
    resid = [y[i] - fitted[i] for i in range(n)]
    Rinv = [[0.0] * m for _ in range(m)]
    for col in range(m):
        for i in range(m - 1, -1, -1):
            s = 1.0 if i == col else 0.0
            s -= sum(R[i][j] * Rinv[j][col] for j in range(i + 1, m))
            Rinv[i][col] = s / R[i][i]
    bread = [[sum(Rinv[i][k] * Rinv[j][k] for k in range(m)) for j in range(m)]
             for i in range(m)]
    leverage = [sum(Q[i][j] * Q[i][j] for j in range(m)) for i in range(n)]
    return {"beta": beta, "fitted": fitted, "resid": resid, "bread": bread,
            "leverage": leverage}

# ---------------------------------------------------------------- presentation
def fmt(x, nd=10):
    if x is None:
        return "NA"
    if isinstance(x, float):
        return ("%" + str(max(nd, 7)) + "g") % x
    return str(x)

def us(unit):
    return (" " + unit) if unit else ""

def unit_phrase(unit):
    return unit if unit else "measurement unit not specified"

def write_group_svg(path, labels, samples, unit, ci_level=0.95, title="Group comparison"):
    """Pure-stdlib SVG: per-group scatter + mean marker + 95% CI error bars.

    The CI is for the group MEAN (the caption says so), never a range of
    individual observations. Deterministic, valid XML."""
    W, H, left, right, top, bottom = 860, 420, 80, 820, 70, 310
    A = 'font-family="Arial, sans-serif"'
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">'
             % (W, H, W, H),
             '<rect x="0" y="0" width="%d" height="%d" fill="#ffffff"/>' % (W, H),
             '<text x="24" y="30" %s font-size="16" font-weight="bold" fill="#111">%s</text>'
             % (A, html.escape(title))]
    allv = [v for s in samples for v in s]
    if allv:
        lo, hi = min(allv), max(allv)
        if hi == lo:
            lo, hi = lo - (abs(hi) * 0.1 or 1.0), hi + (abs(hi) * 0.1 or 1.0)
        lo, hi = lo - 0.08 * (hi - lo), hi + 0.08 * (hi - lo)

        def sy(v):
            return bottom - (v - lo) / (hi - lo) * (bottom - top)

        slot = (right - left) / max(len(labels), 1)
        parts.append('<rect x="%d" y="%d" width="%d" height="%d" fill="#fbfbfb" stroke="#999"/>'
                     % (left, top, right - left, bottom - top))
        for t in range(5):
            v, y = lo + (hi - lo) * t / 4.0, sy(lo + (hi - lo) * t / 4.0)
            parts += ['<line x1="%d" y1="%.2f" x2="%d" y2="%.2f" stroke="#e2e2e2"/>' % (left, y, right, y),
                      '<text x="%d" y="%.2f" text-anchor="end" %s font-size="10" fill="#333">%g</text>'
                      % (left - 6, y + 3, A, v)]
        parts.append('<text x="18" y="%d" transform="rotate(-90 18 %d)" text-anchor="middle" %s '
                     'font-size="11" fill="#333">%s</text>'
                     % ((top + bottom) // 2, (top + bottom) // 2, A,
                        html.escape("value (" + unit + ")" if unit else "value")))
        for gi, (lab, vals) in enumerate(zip(labels, samples)):
            n, m, s, cx = len(vals), mean(vals), sd(vals), left + slot * (gi + 0.5)
            width = min(slot * 0.7, 14.0 * max(n, 1))
            for i, v in enumerate(vals):
                parts.append('<circle cx="%.2f" cy="%.2f" r="2.6" fill="#1f5aa6" '
                             'fill-opacity="0.75"/>'
                             % (cx + (i - (n - 1) / 2.0) * (width / max(n, 1)), sy(v)))
            parts.append('<circle cx="%.2f" cy="%.2f" r="5" fill="#b03030" stroke="#ffffff" '
                         'stroke-width="1.2"/>' % (cx, sy(m)))
            if n >= 2 and s:
                half = t_ppf(1.0 - (1.0 - ci_level) / 2.0, n - 1) * s / math.sqrt(n)
                ylo, yhi = sy(m - half), sy(m + half)
                parts.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="#b03030" '
                             'stroke-width="1.6"/>' % (cx, yhi, cx, ylo))
                parts += ['<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="#b03030" '
                          'stroke-width="1.6"/>' % (cx - 5, yy, cx + 5, yy) for yy in (yhi, ylo)]
            parts.append('<text x="%.2f" y="%d" text-anchor="middle" %s font-size="10" '
                         'fill="#444">%s (n=%d, mean=%g)</text>'
                         % (cx, bottom + 18, A, html.escape(str(lab)), n, round(m, 6)))
    parts += ['<text x="24" y="%d" %s font-size="11" fill="#444">Circles: individual '
              'observations; red marker: group mean; error bars: %d%% CI of the group MEAN '
              '(not a range of individual values).</text>' % (H - 38, A, int(round(ci_level * 100))),
              '<text x="24" y="%d" %s font-size="11" fill="#444">Measurement unit: %s. No '
              'contrast is drawn that was not computed.</text>'
              % (H - 22, A, html.escape(unit or "not specified")), '</svg>']
    write_text(path, "\n".join(parts) + "\n")
