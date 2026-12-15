#!/usr/bin/env python3
"""D1 · Dictionary-driven scientific data cleaning.

Reads a delimited table plus a JSON dictionary of value codes and metric
unit/range rules, applies a deterministic cleaning workorder (missing, censored,
invalid, unit conversion, inclusive range, duplicate/conflict by key), and writes
clean.csv, audit.json, quality.json, rules.json, result.json and a runnable copy
of this script. Standard library only; no input file is modified.
"""
import argparse
import csv
import hashlib
import io
import json
import os
import re
import shutil
import sys
import unicodedata
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

VERSION = "2.2.0"
ACTIONS = ["keep", "duplicate", "conflict", "missing", "censored", "invalid", "range"]
STATUS_VALUES = ("ok", "partial")
WS_CHARS = " \t\r\n\v\f\u00a0\u3000\ufeff\u200b\u200c\u200d"

# Value-code vocabularies (data-dictionary semantics).
#   *_TOKENS  : matched against a dictionary label after NFKC + casefold +
#               whitespace/punctuation normalisation, in classify_dictionary_label
#               priority order (zero, censored, missing, invalid).
#   *_DEFAULT : exact-match fallbacks for a cell token that is absent from the
#               dictionary codes.
# Labels that state a *valid* zero measurement ("true zero", "真值0") must never be
# folded into missing/censored, so they are tested first.
ZERO_TOKENS = ("true zero", "truezero", "valid zero", "真值0", "真值 0", "实质零", "实际零")
CENSORED_TOKENS = ("censored", "left censored", "删失", "blq", "bql", "below detection limit",
                   "below lod", "below loq", "below", "低于检出限", "检出限", "lod", "loq",
                   "dl", "未检出(<", "检出限以下", "<dl", "<lod", "<loq")
MISSING_TOKENS = ("not detected", "undetected", "not measured", "not tested", "no result",
                  "no data", "missing", "缺失", "nd", "n.d.", "na", "n/a", "nan", "null", "none",
                  "未检测", "未检出", "未测", "未测定", "无数据", "未录入", "录入缺失")
INVALID_TOKENS = ("invalid", "非法", "error", "bad", "无效", "不可用")
MISSING_DEFAULT = {"", ".", "na", "n/a", "nan", "null", "none", "missing", "not detected",
                   "undetected", "not measured", "not tested", "no result", "no data",
                   "nd", "n.d.",
                   "未检测", "未检出", "未测", "未测定", "无数据", "未录入", "录入缺失"}
CENSORED_DEFAULT = {"nd", "n.d.", "censored", "blq", "bql", "dl", "lod", "loq", "below",
                    "<dl", "<lod", "<loq", "nd(<", "未检出(<", "低于检出限", "检出限", "删失"}
ZERO_DEFAULT = {"true zero", "truezero", "valid zero", "真值0", "真值 0"}


def die(msg):
    print("ERROR: " + str(msg), file=sys.stderr)
    sys.exit(2)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    with open(path, "rb") as fh:
        return sha256_bytes(fh.read())


def write_json(path, obj):
    p = Path(path)
    if p.parent:
        p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "w", encoding="utf-8", newline="\n") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def read_json(path, decimal_floats=False):
    text = read_text_auto(path)[0]
    try:
        if decimal_floats:
            return json.loads(text, parse_float=Decimal)
        return json.loads(text)
    except Exception as exc:
        die("invalid JSON in %s: %s" % (path, exc))


def read_text_auto(path):
    raw = Path(path).read_bytes()
    if raw.startswith(b"\xff\xfe") or raw.startswith(b"\xfe\xff"):
        try:
            text = raw.decode("utf-16")
        except UnicodeDecodeError:
            die("cannot decode text file (malformed UTF-16 stream): " + str(path))
        # Corruption is judged on the DECODED stream only: a legitimate UTF-16
        # file always contains 0x00 bytes in its raw encoding (ASCII code units),
        # so scanning `raw` here would reject every valid UTF-16 BOM file. NUL or
        # dense control characters in `text` still mean the "BOM" was coincidental
        # binary data rather than a UTF-16 text file.
        nul = sum(1 for ch in text[:65536] if ch == "\x00")
        ctrl = sum(1 for ch in text[:65536]
                   if (ord(ch) < 0x20 and ch not in "\t\n\r") or ord(ch) == 0x7f)
        n = max(1, len(text[:65536]))
        if nul or (ctrl and ctrl / n > 0.05):
            die("cannot decode text file (binary data with UTF-16-like BOM): " + str(path))
        return text, "utf-16"
    reason = binary_corruption_reason(raw)
    if reason:
        die("cannot decode text file (%s): %s" % (reason, path))
    for enc in ("utf-8-sig", "gb18030", "latin-1"):
        try:
            return raw.decode(enc), enc
        except UnicodeDecodeError:
            continue
    die("cannot decode text file: " + str(path))


def binary_corruption_reason(raw):
    """Detect binary/corrupted bytes before the latin-1 fallback can mask them.

    Latin-1 decodes any byte, so a truncated or binary file would otherwise be
    silently accepted. Policy: a NUL byte, or an elevated share of non-text
    control bytes, marks the stream as undecodable and the caller exits 2.
    """
    if not raw:
        return None
    if b"\x00" in raw:
        return "binary data contains NUL byte (0x00)"
    sample = raw[:65536]
    bad = sum(1 for b in sample if (b < 0x20 and b not in (0x09, 0x0a, 0x0d)) or b == 0x7f)
    ratio = bad / len(sample)
    if bad and ratio > 0.05:
        return ("binary data contains %.1f%% non-text control bytes "
                "(NUL/control-byte corruption)" % (100.0 * ratio))
    return None


def detect_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:30]
    if not lines:
        return ",", "comma"
    names = {",": "comma", ";": "semicolon", "\t": "tab", "|": "pipe"}
    best, best_score = ",", (-1, -1)
    for cand in names:
        counts = [l.count(cand) for l in lines]
        c0 = counts[0]
        if c0 <= 0:
            continue
        score = (sum(1 for c in counts if c == c0), c0)
        if score > best_score:
            best, best_score = cand, score
    return best, names[best]


def read_table(path):
    text, enc = read_text_auto(path)
    delim, delim_name = detect_delimiter(text)
    rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
    if not rows:
        die("input table is empty: " + str(path))
    header = [h.strip() for h in rows[0]]
    body = [r for r in rows[1:] if any((c or "").strip() for c in r)]
    return header, body, {"encoding": enc, "delimiter": delim, "delimiter_name": delim_name}


def strip_ws(s):
    if s is None:
        return ""
    return str(s).strip(WS_CHARS)


def parse_decimal_text(text):
    """Parse decimal comma or decimal point exactly; return Decimal or None."""
    if text is None:
        return None
    t = unicodedata.normalize("NFKC", str(text)).strip(WS_CHARS)
    if not t:
        return None
    t = t.replace("\u2212", "-").replace("\u2013", "-")
    if "," in t and "." in t:
        if t.rfind(",") > t.rfind("."):
            t = t.replace(".", "").replace(",", ".")
        else:
            t = t.replace(",", "")
    elif "," in t:
        # Workorder convention: comma is the decimal separator.
        t = t.replace(",", ".")
    if not re.match(r"^[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?$", t):
        return None
    try:
        d = Decimal(t)
    except InvalidOperation:
        return None
    if not d.is_finite():
        return None
    return d


def to_decimal(v):
    if isinstance(v, Decimal):
        return v
    if isinstance(v, bool) or v is None:
        return None
    if isinstance(v, int):
        return Decimal(v)
    if isinstance(v, float):
        return Decimal(str(v))
    return parse_decimal_text(str(v))


def fmt_value(d):
    """Plain decimal with at least 10 significant digits, never losing input precision."""
    if d is None:
        return None
    d = Decimal(d)
    if d == 0:
        return "0.000000000"
    digits = len(d.as_tuple().digits)
    sig = max(10, digits)
    exp = d.adjusted()
    q = Decimal(1).scaleb(exp - (sig - 1))
    try:
        dq = d.quantize(q)
    except InvalidOperation:
        dq = d
    s = format(dq, "f")
    return s


def dec_json(v):
    if v is None:
        return None
    if isinstance(v, Decimal):
        if v == v.to_integral_value():
            return int(v)
        return float(v)
    return v


def normalize_label(s):
    """NFKC, casefold, collapse whitespace and strip decoration punctuation.

    Gives a stable comparison key so that `Not Detected`, `not  detected`,
    `未检出` and `未检出（<DL）` all reduce to a predictable form.
    """
    text = unicodedata.normalize("NFKC", str(s)).casefold()
    # dashes/quotes/brackets/underscores carry no semantics for code labels
    text = re.sub(r"[‐‑‒–—―−_'\u2018\u2019\u201c\u201d]", " ", text)
    text = re.sub(r"[()\[\]{}]+", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip(WS_CHARS + " ")


def label_tokens(label):
    """Return the normalised label plus a punctuation-free variant.

    The punctuation-free variant keeps `<`/`>` so that censored forms such as
    `<dl` and `未检出(<dl)` stay detectable after decoration stripping.
    """
    base = normalize_label(label)
    compact = re.sub(r"[^0-9a-z\u4e00-\u9fff<>+\-.]", "", base)
    return base, compact


def classify_dictionary_label(label):
    """Map a dictionary / default code label to an action, or None if unmapped.

    Priority: valid zero -> censored -> missing -> invalid. Returning None is
    deliberate: unknown labels are reported as `unmapped_codes` instead of being
    silently downgraded, so a dictionary/schema mismatch stays visible.
    """
    base, compact = label_tokens(label)
    if not base:
        return "missing"
    hit = lambda toks: any(t in base or t.replace(" ", "") in compact for t in toks)
    if hit(ZERO_TOKENS):
        return "zero"
    if hit(CENSORED_TOKENS):
        return "censored"
    if hit(MISSING_TOKENS):
        return "missing"
    if hit(INVALID_TOKENS):
        return "invalid"
    return None


def load_dictionary(path):
    obj = read_json(path, decimal_floats=True)
    if not isinstance(obj, dict):
        die("dictionary JSON must be an object: " + str(path))
    codes = obj.get("codes") or {}
    metrics = obj.get("metrics") or obj.get("metrics_rules") or obj.get("indicators") or {}
    if not isinstance(codes, dict) or not isinstance(metrics, dict):
        die("dictionary needs object fields 'codes' and 'metrics'")
    code_map = OrderedDict()
    unmapped_codes = []
    for k, v in codes.items():
        action = classify_dictionary_label(v)
        if action is None:
            # Never silently swallow an unknown code: record it, keep the label
            # string, and treat the row as invalid with an explicit reason.
            unmapped_codes.append({"code": str(k), "label": str(v)})
            action = "invalid"
        code_map[str(k)] = {"label": str(v), "action": action}
    metric_map = OrderedDict()
    for name, cfg in metrics.items():
        if not isinstance(cfg, dict):
            die("metric %r config must be an object" % name)
        canonical = cfg.get("canonical") or cfg.get("target_unit") or cfg.get("unit")
        scales = cfg.get("scale") or cfg.get("scales") or {}
        inclusive = cfg.get("inclusive", cfg.get("range"))
        if canonical is None or not isinstance(scales, dict) or not scales:
            die("metric %r needs canonical unit and scale mapping" % name)
        scale_map = OrderedDict()
        for u, f in scales.items():
            fd = to_decimal(f)
            if fd is None:
                die("metric %r unit %r has invalid scale %r" % (name, u, f))
            scale_map[str(u)] = fd
        bounds = None
        if isinstance(inclusive, (list, tuple)) and len(inclusive) == 2:
            lo, hi = to_decimal(inclusive[0]), to_decimal(inclusive[1])
            if lo is None or hi is None or lo > hi:
                die("metric %r has invalid inclusive range %r" % (name, inclusive))
            bounds = [lo, hi]
        elif inclusive is not None:
            die("metric %r inclusive range must be [low, high]" % name)
        metric_map[str(name)] = {"canonical": str(canonical), "scale": scale_map,
                                 "inclusive": bounds}
    return code_map, metric_map, obj, unmapped_codes


def lookup_code(token, code_map):
    """Return (action, reason) if token matches dictionary codes or defaults.

    `action` may be missing/censored/invalid/*zero*; a `zero` result means the
    label asserts a valid zero measurement and the caller must continue through
    the normal unit-conversion and range pipeline with Decimal(0).
    """
    t = unicodedata.normalize("NFKC", str(token)).strip(WS_CHARS)
    if token in code_map:
        c = code_map[token]
        return c["action"], "dictionary code %r -> %s" % (token, c["label"])
    if t in code_map:
        c = code_map[t]
        return c["action"], "dictionary code %r -> %s" % (t, c["label"])
    low = {normalize_label(k): v for k, v in code_map.items()}
    if normalize_label(t) in low:
        c = low[normalize_label(t)]
        return c["action"], "dictionary code %r -> %s" % (t, c["label"])
    if t == "" or normalize_label(t) in MISSING_DEFAULT:
        return "missing", "empty/missing token"
    if normalize_label(t) in CENSORED_DEFAULT:
        return "censored", "left-censored token"
    if normalize_label(t) in ZERO_DEFAULT:
        return "zero", "explicit valid-zero token"
    return None, None


def find_inputs(input_arg, dict_arg, case_arg):
    p = Path(input_arg)
    input_dir = p if p.is_dir() else p.parent
    if not input_dir.is_dir():
        die("input directory not found: " + str(input_dir))
    case_path = Path(case_arg) if case_arg else None
    if case_path is None:
        cand = input_dir / "case.json"
        if cand.is_file():
            case_path = cand
    if p.is_dir():
        candidates = [f for f in sorted(p.iterdir()) if f.is_file()
                      and f.suffix.lower() in (".csv", ".tsv", ".txt", ".psv")
                      and f.name.lower() not in ("task.md",)]
        if not candidates:
            die("no tabular data file found in " + str(p))
        if len(candidates) > 1:
            preferred = [f for f in candidates if f.name.lower() in
                         ("registry.csv", "raw.csv", "data.csv", "input.csv")]
            if len(preferred) == 1:
                data_path = preferred[0]
            else:
                # prefer a table whose header contains value/unit-ish names
                chosen = []
                for f in candidates:
                    try:
                        header, _, _ = read_table(f)
                    except SystemExit:
                        continue
                    low = {h.casefold() for h in header}
                    if any(x in low for x in ("value", "reading", "unit", "indicator", "metric")):
                        chosen.append(f)
                if len(chosen) == 1:
                    data_path = chosen[0]
                else:
                    die("multiple data files in %s: %r; pass --input <file>"
                        % (p, [f.name for f in candidates]))
        else:
            data_path = candidates[0]
    else:
        if not p.is_file():
            die("input file not found: " + str(p))
        data_path = p
    if dict_arg:
        dict_path = Path(dict_arg)
        if not dict_path.is_file():
            die("dictionary file not found: " + str(dict_path))
    else:
        cands = []
        for name in ("units.json", "dictionary.json", "data_dictionary.json", "rules.json"):
            f = input_dir / name
            if f.is_file():
                cands.append(f)
        if not cands:
            for f in sorted(input_dir.glob("*.json")):
                if f.name.lower() in ("case.json",):
                    continue
                try:
                    obj = read_json(f)
                except SystemExit:
                    continue
                if isinstance(obj, dict) and ("metrics" in obj or "codes" in obj):
                    cands.append(f)
                    break
        if len(cands) != 1:
            die("cannot determine dictionary JSON in %s; pass --dictionary" % input_dir)
        dict_path = cands[0]
    return data_path, dict_path, case_path


def resolve_columns(header, args):
    aliases = {
        "station": ("station", "site", "sample", "sample_id", "specimen", "id", "record_id"),
        "indicator": ("indicator", "metric", "measure", "analyte", "variable", "field"),
        "value": ("value", "reading", "result", "measurement", "raw_value"),
        "unit": ("unit", "units", "unit_name"),
    }
    overrides = {"station": args.station_col, "indicator": args.indicator_col,
                 "value": args.value_col, "unit": args.unit_col}
    low = {h.casefold(): h for h in header}
    mapping = OrderedDict()
    missing = []
    for role, names in aliases.items():
        ov = overrides[role]
        if ov:
            if ov not in header:
                die("--%s-col %r not in header %r" % (role, ov, header))
            mapping[role] = ov
            continue
        found = None
        for n in names:
            if n in low:
                found = low[n]
                break
        if found is None:
            for n in names:
                for h in header:
                    if n in h.casefold():
                        found = h
                        break
                if found:
                    break
        if found is None:
            missing.append(role)
        mapping[role] = found
    if missing and len(header) == 4:
        # positional fallback for a four-column workorder table
        others = [h for h in header if h not in mapping.values()]
        pos_roles = [r for r in ("station", "indicator", "value", "unit") if r in missing]
        if len(others) == len(pos_roles):
            for r, h in zip(pos_roles, others):
                mapping[r] = h
            missing = []
    if missing:
        die("cannot map column(s) %r in header %r; pass --station-col/--indicator-col/"
            "--value-col/--unit-col" % (missing, header))
    if len(set(mapping.values())) < 4:
        die("station/indicator/value/unit must map to distinct columns: %r" % dict(mapping))
    return mapping


def build_counts(audit_rows):
    c = Counter(r["action"] for r in audit_rows)
    return OrderedDict((a, c.get(a, 0)) for a in ACTIONS)


def rows_consistent(audit_rows, clean_records):
    """True when every keep row and every clean.csv row agree one-to-one.

    Checks row number, station/indicator and the value/unit pair, so a stale or
    mis-ordered clean.csv cannot pass as a faithful projection of audit.json.
    """
    keep = [r for r in audit_rows if r.get("action") == "keep"]
    if len(keep) != len(clean_records):
        return False
    for k, c in zip(keep, clean_records):
        if k.get("row") != c.get("row"):
            return False
        if k.get("station_clean") != c.get("station"):
            return False
        if k.get("indicator_clean") != c.get("indicator"):
            return False
        if k.get("clean_value") != c.get("value"):
            return False
        if k.get("clean_unit") != c.get("unit"):
            return False
    return True


def verify_outputs(out_dir, paths, case_id, status="ok"):
    out_dir = Path(out_dir)
    for key, rel in paths.items():
        if key == "result":
            continue
        if not (out_dir / rel).is_file():
            die("verify failed: missing output %s (%s)" % (key, rel))
    clean_rows = list(csv.DictReader(open(out_dir / paths["clean_data"], encoding="utf-8", newline="")))
    audit_obj = read_json(out_dir / paths["audit"])
    quality = read_json(out_dir / paths["qc"])
    result = read_json(out_dir / paths["result"])
    rows = audit_obj.get("rows") or []
    counts = quality.get("counts") or {}
    if result.get("case_id") != case_id:
        die("verify failed: case_id mismatch")
    if result.get("status") != status:
        die("verify failed: result.json status %r != expected %r" % (result.get("status"), status))
    if quality.get("status") not in (None, status):
        die("verify failed: quality.json status %r != result.json status %r"
            % (quality.get("status"), status))
    if status not in STATUS_VALUES:
        die("verify failed: unknown status %r" % (status,))
    if len(rows) != sum(counts.get(a, 0) for a in ACTIONS):
        die("verify failed: audit row total != quality counts total")
    if sum(1 for r in rows if r.get("action") == "keep") != len(clean_rows):
        die("verify failed: clean.csv row count != keep count")
    for r in rows:
        if r.get("action") not in ACTIONS or "row" not in r or "raw" not in r:
            die("verify failed: bad audit row")
    for c in clean_rows:
        if set(c.keys()) != {"station", "indicator", "value", "unit"}:
            die("verify failed: clean.csv header mismatch")
    # row-level cross-check: every clean.csv line must reproduce the value/unit of the
    # corresponding keep row in audit.json, in the same order.
    keep_rows = [r for r in rows if r.get("action") == "keep"]
    if len(keep_rows) != len(clean_rows):
        die("verify failed: keep rows (%d) != clean.csv rows (%d)" % (len(keep_rows), len(clean_rows)))
    for k, c in zip(keep_rows, clean_rows):
        pairs = (("value", "clean_value"), ("unit", "clean_unit"),
                 ("station", "station_clean"), ("indicator", "indicator_clean"))
        for csv_field, audit_field in pairs:
            if k.get(audit_field) != c.get(csv_field):
                die("verify failed: clean.csv row (audit row %s) %s=%r != audit.json %s=%r"
                    % (k.get("row"), csv_field, c.get(csv_field), audit_field, k.get(audit_field)))
    # portable outputs: reject absolute machine paths in canonical JSON
    abs_re = re.compile(r"(?:[A-Za-z]:[\\/]|/Users/|/home/|\\\\Users\\)")
    for key in ("audit", "qc", "rules", "result"):
        text = (out_dir / paths[key]).read_text(encoding="utf-8")
        if abs_re.search(text):
            die("verify failed: absolute path leaked in %s" % paths[key])
    # report.md status must be the same single source of truth
    report = (out_dir / "report.md")
    if report.is_file() and ("Status: **%s**" % status) not in report.read_text(encoding="utf-8"):
        die("verify failed: report.md status does not match result.json status")


def clean_case(input_arg, out_arg, dict_arg=None, case_arg=None, args=None):
    data_path, dict_path, case_path = find_inputs(input_arg, dict_arg, case_arg)
    case = read_json(case_path) if case_path else {}
    case_id = case.get("case_id") or Path(data_path).stem
    contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else {}
    out_dir = Path(out_arg)
    out_dir.mkdir(parents=True, exist_ok=True)

    defaults = {"clean_data": "clean.csv", "audit": "audit.json", "qc": "quality.json",
                "code": "clean.py", "rules": "rules.json"}
    paths = OrderedDict(defaults)
    for k in list(paths):
        spec = contract.get(k)
        if isinstance(spec, dict) and isinstance(spec.get("value"), str):
            v = spec["value"]
            if v and not os.path.isabs(v) and ".." not in v.replace("\\", "/").split("/"):
                paths[k] = v
    paths["result"] = "result.json"
    if len(set(paths.values())) != len(paths):
        die("output_contract paths collide: %r" % dict(paths))

    header, body, csv_meta = read_table(data_path)
    mapping = resolve_columns(header, args)
    code_map, metric_map, dict_raw, unmapped_codes = load_dictionary(dict_path)
    data_bytes = Path(data_path).read_bytes()
    dict_bytes = Path(dict_path).read_bytes()
    data_hash = sha256_bytes(data_bytes)
    dict_hash = sha256_bytes(dict_bytes)

    metric_lookup = {normalize_label(k): k for k in metric_map}
    idx = {role: header.index(col) for role, col in mapping.items()}

    def cell(row, i):
        return row[i] if i < len(row) else ""

    raw_keys = [mapping[r] for r in ("station", "indicator", "value", "unit")]
    audit_rows = []
    candidates = []
    for i, row in enumerate(body):
        rownum = i + 1
        raw_vals = OrderedDict()
        for k in raw_keys:
            raw_vals[k] = cell(row, header.index(k))
        station_raw = raw_vals[mapping["station"]]
        indicator_raw = raw_vals[mapping["indicator"]]
        value_raw = raw_vals[mapping["value"]]
        unit_raw = raw_vals[mapping["unit"]]
        station = strip_ws(station_raw)
        ind_clean = strip_ws(indicator_raw)
        canon_ind = metric_lookup.get(normalize_label(ind_clean), ind_clean)
        rec = OrderedDict()
        rec["row"] = rownum
        rec["raw"] = raw_vals
        rec["action"] = ""
        rec["reason"] = ""
        rec["station_clean"] = station
        rec["indicator_clean"] = canon_ind

        if not station:
            rec["action"] = "missing"
            rec["reason"] = "missing station identifier"
        elif not ind_clean:
            rec["action"] = "missing"
            rec["reason"] = "missing indicator"
        else:
            action, reason = lookup_code(value_raw, code_map)
            zero_label_reason = None
            if action is not None and action != "zero":
                # dictionary/default code resolves the row outright
                rec["action"] = action
                rec["reason"] = reason
            else:
                if action == "zero":
                    # an explicit valid-zero label is a measurement, not a missing
                    # value: keep it in the normal conversion/range pipeline
                    dec_raw = Decimal(0)
                    zero_label_reason = reason
                else:
                    dec_raw = parse_decimal_text(value_raw)
                if dec_raw is None:
                    rec["action"] = "invalid"
                    rec["reason"] = "unparseable numeric value: %r" % value_raw
                elif normalize_label(ind_clean) not in metric_lookup:
                    rec["action"] = "invalid"
                    rec["reason"] = "indicator %r not defined in units.json metrics" % ind_clean
                else:
                    cfg = metric_map[canon_ind]
                    unit_tok = strip_ws(unit_raw)
                    unit_key = None
                    if unit_tok in cfg["scale"]:
                        unit_key = unit_tok
                    else:
                        for u in cfg["scale"]:
                            if u.casefold() == unit_tok.casefold():
                                unit_key = u
                                break
                    if not unit_tok:
                        rec["action"] = "invalid"
                        rec["reason"] = "missing unit"
                    elif unit_key is None:
                        rec["action"] = "invalid"
                        rec["reason"] = "unit %r not in scale table for %s (%r)" % (
                            unit_tok, canon_ind, list(cfg["scale"]))
                    else:
                        converted = dec_raw * cfg["scale"][unit_key]
                        canonical = cfg["canonical"]
                        bounds = cfg["inclusive"]
                        in_range = (bounds is None or
                                    (bounds[0] <= converted <= bounds[1]))
                        rec["clean_unit"] = canonical
                        rec["clean_value"] = fmt_value(converted)
                        rec["raw_decimal"] = fmt_value(dec_raw)
                        if not in_range:
                            rec["action"] = "range"
                            rec["reason"] = ("converted value %s %s outside inclusive range [%s, %s]"
                                             % (fmt_value(converted), canonical,
                                                fmt_value(bounds[0]), fmt_value(bounds[1])))
                        else:
                            rec["action"] = "candidate"
                            rec["reason"] = ("valid candidate (%s)" % zero_label_reason
                                             if zero_label_reason else "valid candidate")
                            candidates.append({"row": rownum, "rec": rec,
                                               "key": (station, canon_ind),
                                               "value": converted.normalize(),
                                               "unit": canonical})
        audit_rows.append(rec)

    # Resolve valid-row duplicates/conflicts by (station, indicator).
    by_key = OrderedDict()
    for c in candidates:
        by_key.setdefault(c["key"], []).append(c)
    clean_records = []
    conflicts = []
    duplicate_keys = []
    for key, items in by_key.items():
        distinct = []
        for it in items:
            if it["value"] not in distinct:
                distinct.append(it["value"])
        if len(distinct) == 1:
            first = items[0]
            first["rec"]["action"] = "keep"
            first["rec"]["reason"] = "first valid value for key (station, indicator)"
            clean_records.append({"row": first["row"], "station": key[0], "indicator": key[1],
                                  "value": first["rec"]["clean_value"], "unit": first["unit"]})
            if len(items) > 1:
                duplicate_keys.append({"station": key[0], "indicator": key[1],
                                       "rows": [it["row"] for it in items],
                                       "value": first["rec"]["clean_value"], "unit": first["unit"]})
            for it in items[1:]:
                it["rec"]["action"] = "duplicate"
                it["rec"]["reason"] = ("numerically equal valid value for same key; first kept at row %d"
                                       % first["row"])
        else:
            conflicts.append({"station": key[0], "indicator": key[1],
                              "rows": [it["row"] for it in items],
                              "values": [it["rec"]["clean_value"] for it in items],
                              "units": [it["unit"] for it in items]})
            for it in items:
                it["rec"]["action"] = "conflict"
                it["rec"]["reason"] = ("same key has %d distinct valid canonical values; "
                                       "all valid rows marked conflict" % len(distinct))
    # strip internal temp fields and ensure action vocabulary
    for rec in audit_rows:
        rec.pop("raw_decimal", None)
        if rec["action"] == "candidate":
            die("internal error: unresolved candidate row %s" % rec["row"])
    clean_records.sort(key=lambda r: r["row"])
    counts = build_counts(audit_rows)
    if sum(counts.values()) != len(audit_rows):
        die("internal error: action counts do not sum to rows")

    # limitations
    limitations = [
        "No imputation: only rows with action keep enter clean.csv; missing, censored, invalid, "
        "range, duplicate and conflict rows are documented in audit.json and excluded from clean.csv.",
        "Canonical values are exact Decimal conversions using units.json scales; source strings are "
        "preserved verbatim in audit.json raw."
    ]
    if not audit_rows:
        limitations.append("Input table has a header but zero data rows.")
    if conflicts:
        limitations.append("%d key(s) had conflicting valid canonical values and were wholly excluded "
                           "from clean.csv (see conflicts in audit.json)." % len(conflicts))
    if unmapped_codes:
        limitations.append(
            "%d dictionary code label(s) could not be mapped to a missing/censored/invalid/zero "
            "semantics and were treated as invalid; see unmapped_codes in rules.json and quality.json "
            "and the per-row reasons in audit.json: %s"
            % (len(unmapped_codes),
               ", ".join("%s=%r" % (u["code"], u["label"]) for u in unmapped_codes)))

    # ---------- honest status ----------
    # "all data rows invalid with a non-empty table" is the signature of a
    # mis-bound column mapping (e.g. shuffled aliases), so it must not be
    # reported as a clean success.
    all_invalid = bool(audit_rows) and all(r["action"] == "invalid" for r in audit_rows)
    status = "partial" if (all_invalid or unmapped_codes) else "ok"
    if all_invalid:
        limitations.append(
            "All %d data row(s) were classified invalid and clean.csv is empty: the column mapping "
            "(%s) or the dictionary metrics/units most likely do not match this table. Review "
            "rules.json column_mapping and the per-row reasons in audit.json, then re-run with "
            "--station-col/--indicator-col/--value-col/--unit-col if the binding is wrong."
            % (len(audit_rows), json.dumps({k: v for k, v in mapping.items()}, ensure_ascii=False)))

    # ---------- rules.json ----------
    codes_rule = OrderedDict()
    for k, v in code_map.items():
        codes_rule[k] = {"label": v["label"], "action": v["action"]}
    metrics_rule = OrderedDict()
    for k, cfg in metric_map.items():
        metrics_rule[k] = {
            "canonical_unit": cfg["canonical"],
            "scale": OrderedDict((u, dec_json(s)) for u, s in cfg["scale"].items()),
            "inclusive": cfg["inclusive"] and [dec_json(cfg["inclusive"][0]), dec_json(cfg["inclusive"][1])],
        }
    rules_obj = OrderedDict()
    rules_obj["skill"] = "D1 dictionary-driven scientific data cleaning"
    rules_obj["version"] = VERSION
    rules_obj["inputs"] = OrderedDict([
        ("data_file", Path(data_path).name), ("data_sha256", data_hash),
        ("dictionary_file", Path(dict_path).name), ("dictionary_sha256", dict_hash),
        ("data_rows", len(body)), ("columns", header),
    ])
    # explicit column-binding trace: which physical header each semantic role used
    rules_obj["column_mapping"] = OrderedDict(
        (role, {"header": mapping[role], "index": header.index(mapping[role])})
        for role in ("station", "indicator", "value", "unit"))
    rules_obj["input_parsing"] = OrderedDict([
        ("encoding", csv_meta["encoding"]),
        ("delimiter", csv_meta["delimiter_name"]),
        ("encoding_probe_order", ["utf-16 (BOM)", "utf-8-sig", "gb18030", "latin-1"]),
        ("binary_corruption_policy",
         "NUL byte or >5% non-text control bytes -> undecodable, exit code 2 (latin-1 fallback "
         "is never applied to binary/corrupted data)"),
        ("station", "strip leading/trailing whitespace (incl. full-width space/zero-width); "
                    "preserve inner characters and leading zeros"),
        ("numeric", "decimal comma or point accepted; exact Decimal arithmetic; no float rounding"),
        ("missing_tokens_default", sorted(MISSING_DEFAULT)),
        ("censored_tokens_default", sorted(CENSORED_DEFAULT)),
        ("zero_tokens_default", sorted(ZERO_DEFAULT)),
        ("dictionary_codes", codes_rule),
        ("unmapped_codes", unmapped_codes),
    ])
    rules_obj["metrics"] = metrics_rule
    rules_obj["precedence"] = [
        "1. strip station and indicator; missing station/indicator -> missing",
        "2. dictionary/default value code -> missing, censored or invalid (or, for an explicit "
        "valid-zero label such as 'true zero', continue as measurement 0)",
        "3. unparseable numeric -> invalid",
        "4. unknown indicator/unit -> invalid",
        "5. multiply by unit scale to canonical unit",
        "6. converted value outside closed inclusive range -> range",
        "7. valid rows grouped by (station, canonical indicator): equal canonical values keep first and mark later duplicate; distinct canonical values mark all valid rows conflict",
    ]
    rules_obj["code_semantics"] = OrderedDict([
        ("missing", sorted(MISSING_TOKENS)),
        ("censored", sorted(CENSORED_TOKENS)),
        ("zero_valid", sorted(ZERO_TOKENS)),
        ("invalid", sorted(INVALID_TOKENS)),
        ("note", "labels are NFKC-normalised, casefolded and stripped of decoration "
                 "punctuation before matching; an unmatched label is reported in "
                 "unmapped_codes and treated as invalid rather than silently downgraded"),
    ])
    rules_obj["duplicate_conflict"] = (
        "Only valid (parsed, known unit/metric, in-range) rows participate. Numerically equal canonical "
        "values for the same key keep the first row; later rows are duplicate. Multiple distinct canonical "
        "values for the same key mark every valid row of that key conflict. Non-valid rows keep their own "
        "action (missing/censored/invalid/range).")
    rules_obj["range_policy"] = "Closed inclusive interval after conversion; out-of-range values are action range and excluded from clean.csv."
    rules_obj["imputation"] = "none"
    rules_obj["status_policy"] = (
        "'ok' when the run completed normally; 'partial' when every data row was invalid "
        "(likely column-mapping/dictionary mismatch) or when dictionary code labels could not "
        "be mapped. result.json status, report.md status and quality.json status share one value.")
    rules_obj["action_definition"] = OrderedDict([
        ("keep", "first valid canonical value for a key with no conflicting valid value"),
        ("duplicate", "additional valid row whose canonical value equals the first kept value for the key"),
        ("conflict", "valid row whose key has more than one distinct valid canonical value"),
        ("missing", "empty/dictionary-mapped missing value or missing required identifier"),
        ("censored", "left-censored code such as <DL; excluded, not imputed"),
        ("invalid", "unparseable numeric, unknown indicator/unit, or invalid code mapping"),
        ("range", "converted value outside the metric's closed inclusive interval"),
    ])
    rules_obj["outputs"] = OrderedDict([
        ("clean_csv", {"file": paths["clean_data"], "encoding": "utf-8", "delimiter": "comma",
                       "decimal": "point", "columns": ["station", "indicator", "value", "unit"],
                       "rows": counts["keep"], "significant_digits": "at least 10 or exact input precision"}),
        ("audit_json", {"file": paths["audit"], "root_rows": "rows", "row_fields": ["row", "raw", "action", "reason"]}),
        ("quality_json", {"file": paths["qc"], "root_counts": "counts", "actions": ACTIONS}),
        ("rules_json", {"file": paths["rules"]}),
        ("code", {"file": paths["code"]}),
    ])
    rules_obj["generated_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")

    # ---------- audit.json ----------
    audit_obj = OrderedDict()
    audit_obj["case_id"] = case_id
    audit_obj["source_snapshot"] = OrderedDict([
        ("data_file", Path(data_path).name), ("data_sha256", data_hash),
        ("dictionary_file", Path(dict_path).name), ("dictionary_sha256", dict_hash),
        ("rows", len(body)), ("columns", header),
    ])
    audit_obj["rules"] = [
        "row = 1-based data row (first data row is 1)",
        "raw preserves the four source field strings exactly as read",
        "action is one of: " + ", ".join(ACTIONS),
        "valid rows deduplicated/conflict-checked by (station, indicator) after unit conversion and inclusive range check",
    ]
    audit_obj["rows"] = audit_rows
    audit_obj["counts"] = counts
    audit_obj["conflicts"] = conflicts
    audit_obj["duplicates"] = duplicate_keys

    # ---------- quality.json ----------
    quality = OrderedDict()
    quality["case_id"] = case_id
    quality["total_rows"] = len(audit_rows)
    quality["clean_rows"] = counts["keep"]
    quality["counts"] = counts
    quality["action_order"] = ACTIONS
    quality["conflict_count"] = len(conflicts)
    quality["duplicate_group_count"] = len(duplicate_keys)
    quality["source_snapshot"] = audit_obj["source_snapshot"]
    quality["checks"] = OrderedDict([
        ("counts_sum_to_total_rows", sum(counts.values()) == len(audit_rows)),
        ("clean_rows_equal_keep_count", len(clean_records) == counts["keep"]),
        ("no_imputation", True),
        ("clean_csv_matches_audit_keep_rows", rows_consistent(audit_rows, clean_records)),
    ])
    quality["status"] = status
    quality["unmapped_codes"] = unmapped_codes
    quality["column_mapping"] = rules_obj["column_mapping"]

    # ---------- write outputs ----------
    clean_path = out_dir / paths["clean_data"]
    clean_path.parent.mkdir(parents=True, exist_ok=True)
    with open(clean_path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, delimiter=",", lineterminator="\n")
        w.writerow(["station", "indicator", "value", "unit"])
        for r in clean_records:
            w.writerow([r["station"], r["indicator"], r["value"], r["unit"]])
    write_json(out_dir / paths["audit"], audit_obj)
    write_json(out_dir / paths["qc"], quality)
    write_json(out_dir / paths["rules"], rules_obj)

    # extra human-readable evidence (relative, portable)
    report_lines = [
        "# D1 cleaning report (case %s)" % case_id,
        "",
        "Status: **%s**" % status,
        "",
        "## Input",
        "- Data: `%s` (sha256 `%s`, %d data rows, encoding %s, delimiter %s)"
        % (Path(data_path).name, data_hash, len(body), csv_meta["encoding"], csv_meta["delimiter_name"]),
        "- Dictionary: `%s` (sha256 `%s`)" % (Path(dict_path).name, dict_hash),
        "",
        "## Action counts",
        "| action | count |",
        "|-|-|",
    ]
    for a in ACTIONS:
        report_lines.append("| %s | %d |" % (a, counts[a]))
    report_lines += ["", "Total rows: %d; clean.csv rows (keep): %d." % (len(audit_rows), counts["keep"]), "",
                     "## Cleaned rows", "| station | indicator | value | unit |", "|-|-|-|-|"]
    for r in clean_records:
        report_lines.append("| %s | %s | %s | %s |" % (r["station"], r["indicator"], r["value"], r["unit"]))
    if conflicts:
        report_lines += ["", "## Conflicts (all valid rows excluded)", "| station | indicator | rows | values | units |",
                         "|-|-|-|-|-|"]
        for c in conflicts:
            report_lines.append("| %s | %s | %s | %s | %s |" % (
                c["station"], c["indicator"], ", ".join(str(x) for x in c["rows"]),
                ", ".join(c["values"]), ", ".join(c["units"])))
    report_lines += ["", "## Limitations"]
    report_lines += ["- " + x for x in limitations]
    report_lines += ["", "Full row-level evidence: `%s`; counts: `%s`; rules: `%s`."
                     % (paths["audit"], paths["qc"], paths["rules"]), ""]
    report_parent = (out_dir / "report.md").parent
    report_parent.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.md").write_text("\n".join(report_lines), encoding="utf-8", newline="\n")

    # runnable code copy
    code_target = out_dir / paths["code"]
    code_parent = code_target.parent
    if code_parent:
        code_parent.mkdir(parents=True, exist_ok=True)
    src_script = os.path.abspath(__file__)
    if os.path.abspath(code_target) != src_script:
        shutil.copyfile(src_script, code_target)

    # ---------- result.json ----------
    result = OrderedDict()
    result["case_id"] = case_id
    result["status"] = status
    result["limitations"] = limitations
    result["column_mapping"] = rules_obj["column_mapping"]
    result["unmapped_codes"] = unmapped_codes
    for k in ("clean_data", "audit", "qc", "code", "rules"):
        result[k] = paths[k]
    # fill every path-valued output_contract field that maps to a produced file
    for k, spec in contract.items():
        if k in result:
            continue
        if isinstance(spec, dict) and spec.get("type") == "path":
            v = spec.get("value")
            if isinstance(v, str) and (out_dir / v).is_file():
                result[k] = v
    result["inputs"] = OrderedDict([
        ("data_file", Path(data_path).name), ("data_sha256", data_hash),
        ("dictionary_file", Path(dict_path).name), ("dictionary_sha256", dict_hash),
    ])
    result["script_version"] = VERSION
    result["generated_at_utc"] = datetime.now(timezone.utc).isoformat(timespec="seconds")
    write_json(out_dir / paths["result"], result)

    verify_outputs(out_dir, paths, case_id, status)
    return result, paths, counts, out_dir


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, help="input directory or table file")
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--dictionary", default=None, help="units/dictionary JSON (default: auto in input dir)")
    ap.add_argument("--case", default=None, help="case.json (default: <input_dir>/case.json)")
    ap.add_argument("--station-col", default=None)
    ap.add_argument("--indicator-col", default=None)
    ap.add_argument("--value-col", default=None)
    ap.add_argument("--unit-col", default=None)
    args = ap.parse_args(argv)
    result, paths, counts, out_dir = clean_case(args.input, args.out, args.dictionary, args.case, args)
    print("OK case=%s status=%s rows=%d keep=%d -> %s" % (
        result["case_id"], result["status"], sum(counts.values()), counts["keep"], out_dir))


if __name__ == "__main__":
    main()
