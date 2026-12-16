#!/usr/bin/env python3
"""D1 dictionary-driven scientific data cleaning (multi-input, read-only).

Reads one or more delimited tables (CSV/TSV/PSV/TXT) or read-only SQLite
tables (``--table t1,t2``) plus a JSON dictionary of value codes and metric
unit/range rules, merges all sources into one cleaning pipeline and writes
clean.csv, audit.json, quality.json, rules.json, report.md, result.json and
a byte-identical copy of this script. output_contract values accept plain
strings and {"type": "path", "value": ...} objects with documented key
aliases and a configurable success status; station keys are grouped after
whitespace-strip + NFKC + casefold by default (--exact-station-case keeps
exact spelling); "not detected"/"nd" default to censored while "not
measured"/"NA" stay missing; unit scales accept {"factor": f, "offset": o}
computed as raw * factor + offset with exact Decimal arithmetic. Unknown
headers wider than four columns fall back to a data-shape (id, metric,
value, unit) probe that records per-column scores in rules.json and refuses
ambiguous value bindings (exit 2 with a per-column diagnostic). URL contract
values are treated as data, never as local path leaks. Hard failures write
a structured result.json before exit 2. Standard library only, no input
modification, byte-reproducible outputs.
"""
import sys
sys.dont_write_bytecode = True
import argparse
import csv
import hashlib
import io
import json
import os
import re
import shutil
import sqlite3
import unicodedata
import urllib.parse
from collections import Counter, OrderedDict
from decimal import Decimal, InvalidOperation
from pathlib import Path

VERSION = '3.2.0'
ACTIONS = ['keep', 'duplicate', 'conflict', 'missing', 'censored', 'invalid', 'range']
WS_CHARS = ' \t\r\n\x0b\x0c\xa0\u3000\ufeff\u200b\u200c\u200d'
TEXT_SUFFIXES = ('.csv', '.tsv', '.txt', '.psv')
SQLITE_SUFFIXES = ('.sqlite', '.db')
ZERO_TOKENS = ('true zero', 'truezero', 'valid zero', '真值0', '真值 0')
CENSORED_TOKENS = ('censored', 'left censored', '删失', 'blq', 'bql', 'below detection limit', 'below lod', 'below loq', 'below', '低于检出限', '检出限', 'lod', 'loq', 'dl', '未检出(<', '检出限以下', '<dl', '<lod', '<loq', 'not detected', 'undetected', 'nd', 'n.d.', '未检出')
MISSING_TOKENS = ('not measured', 'not tested', 'no result', 'no data', 'missing', '缺失', 'na', 'n/a', 'nan', 'null', 'none', '未检测', '未测', '未测定', '无数据', '未录入', '录入缺失')
INVALID_TOKENS = ('invalid', '非法', 'error', 'bad', '无效', '不可用')
MISSING_DEFAULT = {'', '.', 'na', 'n/a', 'nan', 'null', 'none', 'missing', 'not measured', 'not tested', 'no result', 'no data', '未检测', '未测', '未测定', '无数据', '未录入', '录入缺失'}
CENSORED_DEFAULT = {'nd', 'n.d.', 'censored', 'blq', 'bql', 'dl', 'lod', 'loq', 'below', '<dl', '<lod', '<loq', 'nd(<', '未检出(<', '低于检出限', '检出限', '删失', 'not detected', 'undetected', '未检出'}
ZERO_DEFAULT = {'true zero', 'truezero', 'valid zero', '真值0', '真值 0'}
URL_RE = re.compile('^[A-Za-z][A-Za-z0-9+.-]*://\\S+$')
SCHEME_RE = re.compile('(?i)\\b[A-Za-z][A-Za-z0-9+.-]*://\\S+')
WIN_DRIVE_RE = re.compile('(?<![A-Za-z0-9_])[A-Za-z]:[\\/](?!/)')
HEUR_VALUE_GAP = Decimal('0.15')
HEUR_VALUE_MIN = Decimal('0.65')
HEUR_UNIT_GAP = Decimal('0.30')
HEUR_METRIC_GAP = Decimal('0.15')
CONTRACT_ROLES = OrderedDict([('clean_data', ('clean_data', 'cleaned', 'cleaned_table', 'clean_csv', 'data', 'output_table')), ('audit', ('audit', 'row_audit', 'row_evidence', 'provenance', 'changes')), ('qc', ('qc', 'quality', 'quality_report', 'summary', 'counts')), ('code', ('code', 'script', 'clean_script', 'pipeline')), ('rules', ('rules', 'rules_json', 'config')), ('report', ('report', 'report_md', 'markdown_report'))])
DEFAULT_PATHS = OrderedDict([('clean_data', 'clean.csv'), ('audit', 'audit.json'), ('qc', 'quality.json'), ('code', 'clean.py'), ('rules', 'rules.json'), ('report', 'report.md')])
_ALIAS_TO_ROLE = {}
for _role, _aliases in CONTRACT_ROLES.items():
    for _a in _aliases:
        _ALIAS_TO_ROLE[_a] = _role
        _ALIAS_TO_ROLE.setdefault(_a.casefold(), _role)
_FAILURE = {}


class HardFailure(Exception):
    """Unrecoverable input/contract problem: exit 2 after a failure result."""


def die(msg):
    raise HardFailure(str(msg))


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    with open(path, 'rb') as fh:
        return sha256_bytes(fh.read())


def dec_json(v):
    if v is None:
        return None
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    return v


def write_json(path, obj):
    p = Path(path)
    if p.parent:
        p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, 'w', encoding='utf-8', newline='\n') as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write('\n')


def read_json(path, decimal_floats=False):
    text = read_text_auto(path)[0]
    try:
        if decimal_floats:
            return json.loads(text, parse_float=Decimal)
        return json.loads(text)
    except Exception as exc:
        die('invalid JSON in %r: %s' % (Path(path).name, exc))


def read_text_auto(path):
    name = Path(path).name
    raw = Path(path).read_bytes()
    if raw.startswith(b'\xff\xfe') or raw.startswith(b'\xfe\xff'):
        try:
            text = raw.decode('utf-16')
        except UnicodeDecodeError:
            die('cannot decode text file (malformed UTF-16 stream): %r' % name)
        head = text[:65536]
        nul = sum((1 for ch in head if ch == '\x00'))
        ctrl = sum((1 for ch in head if ord(ch) < 32 and ch not in '\t\n\r' or ord(ch) == 127))
        if nul or (ctrl and ctrl / max(1, len(head)) > 0.05):
            die('cannot decode text file (binary data with UTF-16-like BOM): %r' % name)
        return (text, 'utf-16')
    reason = binary_corruption_reason(raw)
    if reason:
        die('cannot decode text file (%s): %r' % (reason, name))
    for enc in ('utf-8-sig', 'gb18030', 'latin-1'):
        try:
            return (raw.decode(enc), enc)
        except UnicodeDecodeError:
            continue
    die('cannot decode text file: %r' % name)


def binary_corruption_reason(raw):
    """Reject binary/corrupted bytes before the latin-1 fallback can mask them."""
    if not raw:
        return 'file is empty (0 bytes)'
    if b'\x00' in raw:
        return 'binary data contains NUL byte (0x00)'
    sample = raw[:65536]
    bad = sum((1 for b in sample if b < 32 and b not in (9, 10, 13) or b == 127))
    if bad and bad / len(sample) > 0.05:
        return 'binary data contains %.1f%% non-text control bytes' % (100.0 * bad / len(sample))
    return None


def detect_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:30]
    if not lines:
        return (',', 'comma')
    names = {',': 'comma', ';': 'semicolon', '\t': 'tab', '|': 'pipe'}
    best, best_score = (',', (-1, -1))
    for cand in names:
        counts = [l.count(cand) for l in lines]
        if counts[0] <= 0:
            continue
        score = (sum((1 for c in counts if c == counts[0])), counts[0])
        if score > best_score:
            best, best_score = (cand, score)
    return (best, names[best])


def read_table(path):
    text, enc = read_text_auto(path)
    delim, delim_name = detect_delimiter(text)
    rows = list(csv.reader(io.StringIO(text, newline=''), delimiter=delim))
    if not rows:
        die('input table is empty: %r' % Path(path).name)
    header = [h.strip() for h in rows[0]]
    body = [r for r in rows[1:] if any(((c or '').strip() for c in r))]
    return (header, body, {'encoding': enc, 'delimiter': delim, 'delimiter_name': delim_name})


def read_sqlite_tables(path, table_args):
    """Read one or more tables read-only; the file must not change.

    Returns a list of per-table units (header, body) and file-level metadata;
    ``table_args`` is a list of requested table names (merged in that order).
    """
    name = Path(path).name
    sha_before = sha256_file(path)
    uri = 'file:' + urllib.parse.quote(str(Path(path).resolve())) + '?mode=ro'
    try:
        con = sqlite3.connect(uri, uri=True)
    except sqlite3.Error as exc:
        die('cannot open sqlite input %r read-only: %s' % (name, exc))
    try:
        con.execute('PRAGMA query_only = ON')
        tables = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'")]
        wanted = list(table_args or [])
        if not wanted:
            if len(tables) == 1:
                wanted = tables
            else:
                die('sqlite input %r has %d tables %r; pass --table <name> for one table or --table t1,t2 to merge several' % (name, len(tables), tables))
        for t in wanted:
            if t not in tables:
                die('table %r not found in %r (tables: %r)' % (t, name, tables))
        wanted = list(dict.fromkeys(wanted))
        units = []
        for t in wanted:
            quoted = '"%s"' % t.replace('"', '""')
            cols = [r[1] for r in con.execute('PRAGMA table_info(%s)' % quoted)]
            if not cols:
                die('sqlite table %r has no columns' % t)
            try:
                cur = con.execute('SELECT * FROM %s ORDER BY rowid' % quoted)
            except sqlite3.Error:
                cur = con.execute('SELECT * FROM %s' % quoted)
            body = [['' if v is None else str(v) for v in row] for row in cur.fetchall()]
            units.append({'table': t, 'header': cols, 'body': body})
    finally:
        con.close()
    sha_after = sha256_file(path)
    if sha_after != sha_before:
        die('sqlite file %r changed during read-only access (sha256 mismatch)' % name)
    meta = {'encoding': 'n/a (sqlite)', 'delimiter': 'n/a (sqlite)', 'delimiter_name': 'none', 'input_format': 'sqlite', 'sqlite_file': name, 'sha256_before': sha_before, 'sha256_after': sha_after, 'tables': [u['table'] for u in units]}
    return (units, meta)


def strip_ws(s):
    if s is None:
        return ''
    return str(s).strip(WS_CHARS)


def station_group_key(station, exact_case):
    """Grouping key for (station, indicator) duplicate/conflict logic."""
    t = strip_ws(station)
    if exact_case:
        return t
    return unicodedata.normalize('NFKC', t).casefold()


def parse_decimal_text(text):
    """Parse decimal comma or decimal point exactly; return Decimal or None."""
    if text is None:
        return None
    t = unicodedata.normalize('NFKC', str(text)).strip(WS_CHARS)
    if not t:
        return None
    t = t.replace('−', '-').replace('–', '-')
    if ',' in t and '.' in t:
        if t.rfind(',') > t.rfind('.'):
            t = t.replace('.', '').replace(',', '.')
        else:
            t = t.replace(',', '')
    elif ',' in t:
        t = t.replace(',', '.')
    if not re.match('^[+-]?(?:\\d+(?:\\.\\d*)?|\\.\\d+)(?:[eE][+-]?\\d+)?$', t):
        return None
    try:
        d = Decimal(t)
    except InvalidOperation:
        return None
    return d if d.is_finite() else None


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
    """Plain decimal with at least 10 significant digits, never losing precision."""
    if d is None:
        return None
    d = Decimal(d)
    if d == 0:
        return '0.000000000'
    sig = max(10, len(d.as_tuple().digits))
    q = Decimal(1).scaleb(d.adjusted() - (sig - 1))
    try:
        dq = d.quantize(q)
    except InvalidOperation:
        dq = d
    return format(dq, 'f')


def normalize_label(s):
    """NFKC, casefold, collapse whitespace, strip decoration punctuation."""
    text = unicodedata.normalize('NFKC', str(s)).casefold()
    text = re.sub("[‐‑‒–—―−_'‘’“”]", ' ', text)
    text = re.sub('[()\\[\\]{}]+', ' ', text)
    text = re.sub('\\s+', ' ', text)
    return text.strip(WS_CHARS + ' ')


def label_tokens(label):
    """Normalised label plus a punctuation-free variant keeping < > for <dl."""
    base = normalize_label(label)
    compact = re.sub('[^0-9a-z\\u4e00-\\u9fff<>+\\-.]', '', base)
    return (base, compact)


def classify_dictionary_label(label):
    """Map a dictionary/default code label to an action; None if unmapped."""
    base, compact = label_tokens(label)
    if not base:
        return 'missing'
    hit = lambda toks: any((t in base or t.replace(' ', '') in compact for t in toks))
    if hit(ZERO_TOKENS):
        return 'zero'
    if hit(CENSORED_TOKENS):
        return 'censored'
    if hit(MISSING_TOKENS):
        return 'missing'
    if hit(INVALID_TOKENS):
        return 'invalid'
    return None


def load_dictionary(path):
    obj = read_json(path, decimal_floats=True)
    if not isinstance(obj, dict):
        die('dictionary JSON must be an object: %r' % Path(path).name)
    codes = obj.get('codes') or obj.get('value_codes') or obj.get('missing_codes') or {}
    metrics = obj.get('metrics') or obj.get('metrics_rules') or obj.get('indicators') or obj.get('fields') or {}
    if not isinstance(codes, dict) or not isinstance(metrics, dict):
        die("dictionary needs object fields 'codes' and 'metrics'")
    code_map = OrderedDict()
    unmapped_codes = []
    for k, v in codes.items():
        action = classify_dictionary_label(v)
        if action is None:
            unmapped_codes.append({'code': str(k), 'label': str(v)})
            action = 'invalid'
        code_map[str(k)] = {'label': str(v), 'action': action}
    metric_map = OrderedDict()
    for name, cfg in metrics.items():
        if not isinstance(cfg, dict):
            die('metric %r config must be an object' % name)
        canonical = cfg.get('canonical') or cfg.get('target_unit') or cfg.get('unit')
        scales = cfg.get('scale') or cfg.get('scales') or {}
        inclusive = cfg.get('inclusive', cfg.get('range'))
        if canonical is None or not isinstance(scales, dict) or (not scales):
            die('metric %r needs canonical unit and scale mapping' % name)
        metric_offset = cfg.get('offset')
        if metric_offset is not None:
            metric_offset = to_decimal(metric_offset)
            if metric_offset is None:
                die('metric %r has invalid offset %r' % (name, cfg.get('offset')))
        else:
            metric_offset = Decimal(0)
        scale_map = OrderedDict()
        for u, f in scales.items():
            factor, off = Decimal(1), Decimal(0)
            if isinstance(f, dict):
                if f.get('factor') is not None:
                    factor = to_decimal(f['factor'])
                if f.get('offset') is not None:
                    off = to_decimal(f['offset'])
                if factor is None or off is None:
                    die('metric %r unit %r has invalid factor/offset %r' % (name, u, f))
            else:
                factor = to_decimal(f)
                if factor is None:
                    die('metric %r unit %r has invalid scale %r' % (name, u, f))
            scale_map[str(u)] = {'factor': factor, 'offset': off + metric_offset}
        bounds = None
        if isinstance(inclusive, (list, tuple)) and len(inclusive) == 2:
            lo, hi = (to_decimal(inclusive[0]), to_decimal(inclusive[1]))
            if lo is None or hi is None or lo > hi:
                die('metric %r has invalid inclusive range %r' % (name, inclusive))
            bounds = [lo, hi]
        elif inclusive is not None:
            die('metric %r inclusive range must be [low, high]' % name)
        metric_map[str(name)] = {'canonical': str(canonical), 'scale': scale_map, 'inclusive': bounds}
    return (code_map, metric_map, obj, unmapped_codes)


def lookup_code(token, code_map):
    """Return (action, reason) if the token matches dictionary codes or defaults."""
    t = unicodedata.normalize('NFKC', str(token)).strip(WS_CHARS)
    low = {normalize_label(k): v for k, v in code_map.items()}
    hit = code_map.get(token) or code_map.get(t) or low.get(normalize_label(t))
    if hit:
        return (hit['action'], 'dictionary code %r -> %s' % (t, hit['label']))
    if t == '' or normalize_label(t) in MISSING_DEFAULT:
        return ('missing', 'empty/missing token')
    if normalize_label(t) in CENSORED_DEFAULT:
        return ('censored', 'left-censored token')
    if normalize_label(t) in ZERO_DEFAULT:
        return ('zero', 'explicit valid-zero token')
    return (None, None)


def scan_task_md(input_dir):
    """Optional success-status declaration in a workorder task.md."""
    p = input_dir / 'task.md'
    if not p.is_file():
        return None
    try:
        text = read_text_auto(p)[0]
    except HardFailure:
        return None
    m = re.search(r"(?:success_status|completion_status)\s*[:=]\s*['\"]?([A-Za-z0-9_\-]+)", text)
    return m.group(1) if m else None


def find_data_files(input_arg, dir_warnings=None):
    """Resolve one --input spec to file(s); same-header directory files merge."""
    p = Path(input_arg)
    if not p.exists():
        die('input path not found: %r' % p.name)
    if p.is_file():
        return [p]
    if not p.is_dir():
        die('input is neither a file nor a directory: %r' % p.name)
    candidates = [f for f in sorted(p.iterdir()) if f.is_file() and f.suffix.lower() in TEXT_SUFFIXES + SQLITE_SUFFIXES and (f.name.lower() != 'task.md')]
    if not candidates:
        die('no tabular data file found in %r' % p.name)
    if len(candidates) == 1:
        return [candidates[0]]
    headers = []
    unreadable = {}
    same = True
    for f in candidates:
        if f.suffix.lower() not in TEXT_SUFFIXES:
            same = False
            continue
        try:
            h, _, _ = read_table(f)
        except HardFailure as exc:
            same = False
            unreadable[f.name] = str(exc)
            continue
        headers.append(h)
    if same and headers and len(headers) == len(candidates) and all((h == headers[0] for h in headers)):
        return list(candidates)

    def _note_skipped(selected):
        if dir_warnings is None:
            return
        sel_names = {f.name for f in selected}
        skipped = [f.name for f in candidates if f.name not in sel_names]
        if skipped:
            bad = ['%s (%s)' % (n, unreadable[n]) for n in skipped if n in unreadable]
            msg = 'directory mode selected %r and skipped other candidate file(s) %r' % ([f.name for f in selected], skipped)
            if bad:
                msg += '; unreadable/corrupt skipped file(s): %s' % '; '.join(bad)
            dir_warnings.append(msg)

    preferred = [f for f in candidates if f.name.lower() in ('registry.csv', 'raw.csv', 'data.csv', 'input.csv')]
    if len(preferred) == 1:
        _note_skipped(preferred)
        return [preferred[0]]
    chosen = []
    for f in candidates:
        if f.suffix.lower() not in TEXT_SUFFIXES:
            continue
        try:
            header, _, _ = read_table(f)
        except HardFailure:
            continue
        low = {h.casefold() for h in header}
        if any((x in low for x in ('value', 'reading', 'unit', 'indicator', 'metric'))):
            chosen.append(f)
    if len(chosen) == 1:
        _note_skipped(chosen)
        return [chosen[0]]
    die('multiple data files in %r: %r; pass --input <file> (repeat the flag or use comma-separated paths to merge files that share one header)' % (p.name, [f.name for f in candidates]))


def find_dictionary(input_dir, dict_arg):
    dirname = input_dir.name or '.'
    if dict_arg:
        dp = Path(dict_arg)
        if not dp.is_file():
            die('dictionary file not found: %r' % dp.name)
        return dp
    cands = [input_dir / n for n in ('units.json', 'dictionary.json', 'data_dictionary.json', 'rules.json') if (input_dir / n).is_file()]
    parse_errors = []
    if not cands:
        dict_keys = ('metrics', 'metrics_rules', 'indicators', 'fields', 'codes', 'value_codes', 'missing_codes')
        for f in sorted(input_dir.glob('*.json')):
            if f.name.lower() == 'case.json':
                continue
            try:
                obj = read_json(f)
            except HardFailure as exc:
                parse_errors.append(str(exc))
                continue
            if isinstance(obj, dict) and any((k in obj for k in dict_keys)):
                cands.append(f)
                break
    if len(cands) != 1:
        if not cands and parse_errors:
            die('cannot determine dictionary JSON in %r; pass --dictionary. Unreadable JSON candidate(s) kept their original diagnosis: %s' % (dirname, '; '.join(parse_errors)))
        die('cannot determine dictionary JSON in %r; pass --dictionary' % dirname)
    return cands[0]


def contract_path_value(spec):
    """Accept plain strings and {'type':'path','value':...}/{'path':...}."""
    if isinstance(spec, str) and spec.strip():
        return spec.strip()
    if isinstance(spec, dict):
        if spec.get('type', 'path') != 'path':
            return None
        v = spec.get('value', spec.get('path'))
        if isinstance(v, str) and v.strip():
            return v.strip()
    return None


def safe_rel_path(v):
    return bool(v) and (not os.path.isabs(v)) and ('..' not in v.replace('\\', '/').split('/'))


def looks_like_url(v):
    return isinstance(v, str) and bool(URL_RE.match(v.strip()))


def success_status_from_case(case, cli_status, taskmd_status):
    contract = case.get('output_contract') if isinstance(case.get('output_contract'), dict) else {}
    status = cli_status or case.get('success_status') or case.get('completion_status')
    cs = contract.get('status')
    if not status:
        if isinstance(cs, dict):
            allowed = cs.get('allowed')
            if isinstance(allowed, list) and allowed and isinstance(allowed[0], str):
                status = allowed[0]
            elif isinstance(cs.get('value'), str):
                status = cs['value']
        elif isinstance(cs, str):
            status = cs
    if not status:
        status = taskmd_status or 'ok'
    if not isinstance(status, str) or not status.strip() or status.strip() in ('partial', 'failed'):
        status = 'ok'
    return status.strip()


def resolve_contract(case, success_status):
    """Resolve output paths, result.json keys, warnings and unmaterialised keys."""
    contract = case.get('output_contract')
    warnings = []
    if contract is not None and (not isinstance(contract, dict)):
        warnings.append('output_contract is not a JSON object and was not applied: %s' % json.dumps(contract, ensure_ascii=False))
        contract = {}
    paths = OrderedDict(((role, DEFAULT_PATHS[role]) for role in DEFAULT_PATHS))
    result_fields = OrderedDict()
    seen = {}
    unmaterialized = []
    for key, spec in (contract or {}).items():
        if key == 'status':
            continue
        v = contract_path_value(spec)
        role = _ALIAS_TO_ROLE.get(key) or _ALIAS_TO_ROLE.get(str(key).casefold())
        if key == 'result' and v == 'result.json':
            continue
        if role is not None and v is not None and safe_rel_path(v):
            if role not in seen:
                seen[role] = key
                paths[role] = v
            elif seen.get(role) != key:
                warnings.append('output_contract keys %r and %r both map to role %r; one file is written at %r' % (seen[role], key, role, paths[role]))
            result_fields[key] = paths[role]
            continue
        unmaterialized.append(key)
        result_fields[key] = None
        if role is None:
            if v is None:
                warnings.append('output_contract key %r has an unsupported value %s (only plain relative path strings or {"type": "path", ...} objects are materializable); the field stays null' % (key, json.dumps(spec, ensure_ascii=False)))
            elif looks_like_url(v):
                warnings.append('output_contract key %r requests the URL %r; a URL is not a local output path, so the field stays null (recorded as data, not treated as a path leak)' % (key, v))
            elif not safe_rel_path(v):
                warnings.append('output_contract key %r requests the non-relative local path %r; only relative paths under --out are supported, so it was not materialized' % (key, v))
            else:
                warnings.append('output_contract key %r is not a recognised output role; no file was written at %r' % (key, v))
        else:
            warnings.append('output_contract key %r for role %r has an unusable path value; the role keeps default path %r' % (key, role, paths[role]))
    for role in DEFAULT_PATHS:
        if role not in result_fields:
            result_fields[role] = paths[role]
    values = list(paths.values()) + ['result.json']
    if len(set(values)) != len(values):
        die('output_contract paths collide: %r' % dict(paths))
    return (paths, result_fields, warnings, unmaterialized)


def _column_shape(body, header, code_map, metric_labels, unit_labels):
    """Per-column shape fractions from the first data rows (heuristic probe).

    metric_frac: dictionary metric names; value_frac: numeric, dictionary code
    or empty cells; unit_frac: known units; id_frac: identifier-like cells
    (non-empty, not metric/unit/numeric); nonempty_frac: non-empty cells.
    """
    sample = body[:200]
    stats = OrderedDict()
    if not sample:
        return stats
    n = Decimal(len(sample))
    for idx, name in enumerate(header):
        metric = unit = nonempty = numeric = 0
        for row in sample:
            cell = row[idx] if idx < len(row) else ''
            t = strip_ws(cell)
            if t:
                nonempty += 1
            if t and normalize_label(t) in metric_labels:
                metric += 1
            if t and t.casefold() in unit_labels:
                unit += 1
            if t and (parse_decimal_text(t) is not None or lookup_code(t, code_map)[0] is not None):
                numeric += 1
        value = numeric + (len(sample) - nonempty)
        idish = max(0, nonempty - metric - unit - numeric)
        stats[name] = OrderedDict([('metric_frac', Decimal(metric) / n), ('value_frac', Decimal(value) / n), ('unit_frac', Decimal(unit) / n), ('id_frac', Decimal(idish) / n), ('nonempty_frac', Decimal(nonempty) / n)])
    return stats


def _top_two(scores):
    uniq = sorted(set(scores), reverse=True)
    top = uniq[0] if uniq else Decimal(0)
    second = uniq[1] if len(uniq) > 1 else Decimal(0)
    return (top, second)


def _probe_desc(stats):
    return '; '.join(('%s: metric=%s value=%s unit=%s id=%s nonempty=%s' % (h, s['metric_frac'], s['value_frac'], s['unit_frac'], s['id_frac'], s['nonempty_frac']) for h, s in stats.items()))


def resolve_columns(header, args, body, metric_labels, unit_labels, code_map):
    """Bind station/indicator/value/unit; refuse ambiguous heuristic guesses."""
    aliases = {'station': ('station', 'site', 'sample', 'sample_id', 'specimen', 'id', 'record_id'), 'indicator': ('indicator', 'metric', 'measure', 'analyte', 'variable', 'field'), 'value': ('value', 'reading', 'result', 'measurement', 'raw_value'), 'unit': ('unit', 'units', 'unit_name')}
    overrides = {'station': args.station_col, 'indicator': args.indicator_col, 'value': args.value_col, 'unit': args.unit_col}
    low = {h.casefold(): h for h in header}
    mapping = OrderedDict()
    binding = OrderedDict()
    missing = []
    for role, names in aliases.items():
        ov = overrides[role]
        if ov:
            if ov not in header:
                die('--%s-col %r not in header %r' % (role, ov, header))
            mapping[role] = ov
            binding[role] = 'override'
            continue
        found = next((low[n] for n in names if n in low), None)
        if found is None:
            safe_mods = {'id', 'name', 'code', 'raw', 'str', 'col', 'column', 'num', 'no', 'val', 'clean', 'orig', 'original'}
            name_set = set(names)
            for h in header:
                if h in mapping.values():
                    continue
                toks = [t for t in re.split(r'[\s_\-/()\[\].]+', h.casefold()) if t]
                if toks and any(t in name_set for t in toks) and all((t in name_set or t in safe_mods) for t in toks):
                    found = h
                    break
        else:
            binding[role] = 'alias'
        if found is None:
            missing.append(role)
        else:
            binding.setdefault(role, 'alias')
        mapping[role] = found
    if missing and len(header) == 4:
        others = [h for h in header if h not in [v for v in mapping.values() if v]]
        pos_roles = [r for r in ('station', 'indicator', 'value', 'unit') if r in missing]
        if len(others) == len(pos_roles):
            mapping.update(zip(pos_roles, others))
            for r in pos_roles:
                binding[r] = 'positional'
            missing = []
    shape_scores = OrderedDict()
    if missing and len(header) > 4:
        stats = _column_shape(body, header, code_map, metric_labels, unit_labels)
        if stats:
            _FAILURE['column_shape_scores'] = stats
        if not stats:
            die('cannot map column(s) %r in header %r: the table has no data rows to probe; pass --station-col/--indicator-col/--value-col/--unit-col' % (missing, header))
        shape_scores = OrderedDict(stats)
        unmapped = [h for h in header if h not in [v for v in mapping.values() if v]]
        available = OrderedDict(((h, stats[h]) for h in unmapped))
        picked = {}
        notes = []
        for role, key, gap in (('indicator', 'metric_frac', HEUR_METRIC_GAP), ('unit', 'unit_frac', HEUR_UNIT_GAP)):
            if role not in missing:
                continue
            cand = OrderedDict(((h, s[key]) for h, s in available.items() if h not in picked.values()))
            top, second = _top_two(list(cand.values()) or [Decimal(0)])
            best = [h for h, f in cand.items() if f == top]
            if top > 0 and len(best) == 1 and (top - second) >= gap:
                picked[role] = best[0]
                notes.append('%s bound to %r: %s=%s leads the runner-up by %s (>= %s)' % (role, best[0], key, top, top - second, gap))
            else:
                notes.append('%s not bound: no clear %s winner (top %s, runner-up %s)' % (role, key, top, second))
        if 'value' in missing:
            cand = OrderedDict(((h, s['value_frac']) for h, s in available.items() if h not in picked.values()))
            ordered = sorted(cand.items(), key=lambda kv: (-kv[1], kv[0]))
            top, second = _top_two(list(cand.values()) or [Decimal(0)])
            gap = top - second
            ambiguous_cols = [h for h, f in ordered if f >= HEUR_VALUE_MIN]
            if top < HEUR_VALUE_MIN:
                notes.append('value not bound: best value_frac %s is below the %s minimum' % (top, HEUR_VALUE_MIN))
            elif len(ambiguous_cols) >= 2:
                notes.append('value not bound: ambiguous value columns %r all have value_frac >= %s (top %s on %r, runner-up %s on %r); pass --value-col explicitly' % (ambiguous_cols, HEUR_VALUE_MIN, top, ordered[0][0], second, ordered[1][0]))
            elif gap < HEUR_VALUE_GAP:
                notes.append('value not bound: ambiguous value columns - value_frac %s on %r and %s on %r differ by only %s (< %s); pass --value-col explicitly' % (top, ordered[0][0] if ordered else '?', second, ordered[1][0] if len(ordered) > 1 else '?', gap, HEUR_VALUE_GAP))
            else:
                picked['value'] = ordered[0][0]
                notes.append('value bound to %r: value_frac %s leads the runner-up by %s (>= %s)' % (ordered[0][0], top, gap, HEUR_VALUE_GAP))
        if 'station' in missing and 'station' not in picked:
            rem = [h for h in unmapped if h not in picked.values()]
            idish = [h for h in rem if available[h]['id_frac'] >= Decimal('0.5')]
            if idish:
                picked['station'] = idish[0]
                notes.append('station bound to %r: first identifier-like column in header order (id_frac %s; candidates %r)' % (idish[0], available[idish[0]]['id_frac'], idish))
            elif len(rem) == 1:
                picked['station'] = rem[0]
                notes.append('station bound to %r: only remaining unmapped column' % rem[0])
            else:
                notes.append('station not bound: no identifier-like column (id_frac >= 0.5) among %r' % rem)
        if len(picked) == len(missing):
            mapping.update(picked)
            for r in picked:
                binding[r] = 'heuristic'
            missing = []
        else:
            unresolved = [r for r in missing if r not in picked]
            die('cannot map column(s) %r in header %r: the data-shape probe refused to guess. Per-column shape scores: %s. Binding notes: %s. Re-run with --value-col (and --station-col/--indicator-col/--unit-col where needed) to bind the columns explicitly.' % (unresolved, header, _probe_desc(stats), '; '.join(notes)))
    if missing:
        die('cannot map column(s) %r in header %r; pass --station-col/--indicator-col/--value-col/--unit-col.' % (missing, header))
    if len(set(mapping.values())) < 4:
        die('station/indicator/value/unit must map to distinct columns: %r' % dict(mapping))
    return (mapping, binding, shape_scores)


def build_counts(audit_rows):
    c = Counter((r['action'] for r in audit_rows))
    return OrderedDict(((a, c.get(a, 0)) for a in ACTIONS))


def rows_consistent(audit_rows, clean_records):
    """True when every keep row and every clean.csv row agree one-to-one."""
    keep = [r for r in audit_rows if r.get('action') == 'keep']
    if len(keep) != len(clean_records):
        return False
    for k, c in zip(keep, clean_records):
        if 'row' in c and k.get('row') != c.get('row'):
            return False
        if k.get('station_clean') != c.get('station'):
            return False
        if k.get('indicator_clean') != c.get('indicator'):
            return False
        if k.get('clean_value') != c.get('value'):
            return False
        if k.get('clean_unit') != c.get('unit'):
            return False
    return True


def _absolute_path_leak_reason(text):
    """Detect local absolute paths in a JSON dump, ignoring URL schemes."""
    stripped = SCHEME_RE.sub(' ', text)
    m = WIN_DRIVE_RE.search(stripped)
    if m:
        return 'windows drive path %r' % m.group(0)
    if '/Users/' in stripped:
        return 'posix user path /Users/'
    if '/home/' in stripped:
        return 'posix home path /home/'
    return None


def verify_outputs(out_dir, paths, result_fields, case_id, status, success_status, extra_cols):
    """Post-write self-check: files exist, statuses agree, rows and counts match."""
    out_dir = Path(out_dir)
    for key, rel in paths.items():
        if not (out_dir / rel).is_file():
            die('verify failed: missing output %s (%s)' % (key, rel))
    if not (out_dir / 'result.json').is_file():
        die('verify failed: missing result.json')
    with open(out_dir / paths['clean_data'], encoding='utf-8', newline='') as fh:
        clean_rows = list(csv.DictReader(fh))
    audit_obj = read_json(out_dir / paths['audit'])
    quality = read_json(out_dir / paths['qc'])
    result = read_json(out_dir / 'result.json')
    rows = audit_obj.get('rows') or []
    counts = quality.get('counts') or {}
    if result.get('case_id') != case_id:
        die('verify failed: case_id mismatch')
    if result.get('status') != status or quality.get('status') not in (None, status):
        die('verify failed: result.json/quality.json status %r/%r != expected %r' % (result.get('status'), quality.get('status'), status))
    if status not in (success_status, 'partial'):
        die('verify failed: unknown status %r' % (status,))
    if len(rows) != sum((counts.get(a, 0) for a in ACTIONS)):
        die('verify failed: audit row total != quality counts total')
    if any((r.get('action') not in ACTIONS or 'row' not in r or 'raw' not in r) for r in rows):
        die('verify failed: bad audit row')
    expected_header = {'station', 'indicator', 'value', 'unit'} | set(extra_cols)
    if any((set(c.keys()) != expected_header) for c in clean_rows):
        die('verify failed: clean.csv header mismatch')
    csv_records = [{'station': c.get('station'), 'indicator': c.get('indicator'), 'value': c.get('value'), 'unit': c.get('unit')} for c in clean_rows]
    if not rows_consistent(rows, csv_records):
        die('verify failed: clean.csv rows do not match audit.json keep rows')
    for key in ('audit', 'qc', 'rules', 'result'):
        rel = 'result.json' if key == 'result' else paths[key]
        text = (out_dir / rel).read_text(encoding='utf-8')
        reason = _absolute_path_leak_reason(text)
        if reason:
            die('verify failed: absolute local path leaked in %s (%s); URL values such as https://... are not treated as path leaks' % (rel, reason))
    for key, planned in result_fields.items():
        if isinstance(planned, str) and os.path.isabs(planned):
            die('verify failed: result.json field %r declares an absolute path %r' % (key, planned))
        if isinstance(planned, str) and (not (out_dir / planned).is_file()):
            die('verify failed: result.json field %r points to missing file %r' % (key, planned))
    if 'Status: **%s**' % status not in (out_dir / paths['report']).read_text(encoding='utf-8'):
        die('verify failed: report.md status does not match result.json status')


def write_failure_result(message):
    """Write the structured failure result.json before exit 2.

    Only fields for files that really exist on disk are non-null. If a
    completed (possibly partial) run already wrote an honest result.json, it
    is never overwritten by a later verify failure: the error is appended as
    verify_error and reported on stderr instead.
    """
    ctx = _FAILURE
    args = ctx.get('args')
    out_dir = Path(ctx.get('out_dir') or (args.out if args else '.'))
    result_fields = ctx.get('result_fields')
    if result_fields is None:
        result_fields = OrderedDict(((role, DEFAULT_PATHS[role]) for role in DEFAULT_PATHS))
    result_path = out_dir / 'result.json'
    if result_path.is_file():
        try:
            previous = read_json(result_path)
        except HardFailure:
            previous = None
        if isinstance(previous, dict) and previous.get('status') != 'failed':
            existing = previous.get('verify_error')
            previous['verify_error'] = (list(existing) if isinstance(existing, list) else []) + [str(message)]
            try:
                write_json(result_path, previous)
                print('ERROR: %s (result.json of the completed run was kept: status %r)' % (message, previous.get('status')), file=sys.stderr)
            except OSError as exc:
                print('ERROR: %s (could not update result.json: %s)' % (message, exc), file=sys.stderr)
            return
    result = OrderedDict()
    result['case_id'] = ctx.get('case_id')
    result['status'] = 'failed'
    result['error'] = str(message)
    result['warnings'] = list(ctx.get('warnings') or [])
    result['limitations'] = ['Hard failure: the cleaning pipeline could not complete; no cleaned outputs were produced for this case.', 'No input file was modified.']
    for key, planned in result_fields.items():
        result[key] = planned if isinstance(planned, str) and (out_dir / planned).is_file() else None
    if ctx.get('column_shape_scores'):
        result['column_shape_scores'] = OrderedDict(((h, OrderedDict(((k, dec_json(v)) for k, v in s.items()))) for h, s in ctx['column_shape_scores'].items()))
    result['inputs'] = ctx.get('inputs') or OrderedDict([('data_file', None), ('data_sha256', None), ('dictionary_file', None), ('dictionary_sha256', None)])
    result['script_version'] = VERSION
    try:
        write_json(result_path, result)
    except OSError as exc:
        print('ERROR: could not write failure result.json (%s)' % exc, file=sys.stderr)


def clean_case(input_arg, out_arg, dict_arg=None, case_arg=None, args=None):
    """Clean one case; input_arg may be one path or a list of comma-groups."""
    args = args or argparse.Namespace(station_col=None, indicator_col=None, value_col=None, unit_col=None, table=None, keep_extra_cols=False, success_status=None, exact_station_case=False)
    out_dir = Path(out_arg)
    out_dir.mkdir(parents=True, exist_ok=True)
    specs = []
    for group in (input_arg if isinstance(input_arg, (list, tuple)) else [input_arg]):
        specs.extend([s.strip() for s in str(group).split(',') if s.strip()])
    if not specs:
        die('no input path given')
    first_p = Path(specs[0])
    _FAILURE.update(out_dir=str(out_dir), args=args, case_id=first_p.stem or 'unknown', warnings=[], result_fields=None, column_shape_scores=None, inputs=OrderedDict([('data_file', None), ('data_sha256', None), ('data_files', []), ('data_sha256_all', []), ('dictionary_file', None), ('dictionary_sha256', None)]))
    input_dir = first_p if first_p.is_dir() else first_p.parent
    if case_arg:
        case_path = Path(case_arg)
        if not case_path.is_file():
            die('case file not found: %r' % case_path.name)
    else:
        case_path = None
        if input_dir.is_dir() and (input_dir / 'case.json').is_file():
            case_path = input_dir / 'case.json'
    case = read_json(case_path) if case_path else {}
    if not isinstance(case, dict):
        die('case.json must contain a JSON object')
    taskmd_status = scan_task_md(input_dir)
    success_status = success_status_from_case(case, getattr(args, 'success_status', None), taskmd_status)
    paths, result_fields, contract_warnings, unmaterialized = resolve_contract(case, success_status)
    _FAILURE.update(paths=dict(paths), result_fields=dict(result_fields), warnings=list(contract_warnings))
    data_paths = []
    dir_warnings = []
    for spec in specs:
        for f in find_data_files(spec, dir_warnings):
            if f not in data_paths:
                data_paths.append(f)
    if dir_warnings:
        contract_warnings = list(contract_warnings) + dir_warnings
        _FAILURE['warnings'] = list(contract_warnings)
    if not data_paths:
        die('no data file found')
    data_path = data_paths[0]
    file_hashes = OrderedDict(((f, sha256_file(f)) for f in data_paths))
    data_hash = file_hashes[data_path]
    _FAILURE['inputs'].update(data_file=data_path.name, data_sha256=data_hash, data_files=[f.name for f in data_paths], data_sha256_all=list(file_hashes.values()))
    case_id = str(case.get('case_id') or data_path.stem)
    _FAILURE['case_id'] = case_id
    dict_path = find_dictionary(input_dir, dict_arg)
    dict_hash = sha256_file(dict_path)
    _FAILURE['inputs']['dictionary_file'] = dict_path.name
    _FAILURE['inputs']['dictionary_sha256'] = dict_hash
    table_args = [t.strip() for t in str(getattr(args, 'table', '') or '').split(',') if t.strip()]
    units = []
    source_meta = OrderedDict()
    for fp in data_paths:
        fhash = file_hashes[fp]
        if fp.suffix.lower() in SQLITE_SUFFIXES:
            table_units, meta = read_sqlite_tables(fp, table_args)
            for u in table_units:
                units.append({'header': u['header'], 'rows': u['body'], 'origin': {'kind': 'sqlite', 'file': fp.name, 'table': u['table']}})
                source_meta['%s#%s' % (fp.name, u['table'])] = OrderedDict([('file', fp.name), ('table', u['table']), ('format', 'sqlite'), ('sha256', fhash), ('sha256_before', meta['sha256_before']), ('sha256_after', meta['sha256_after']), ('read_only_verified', meta['sha256_before'] == meta['sha256_after']), ('rows', len(u['body']))])
        else:
            header, body, meta = read_table(fp)
            units.append({'header': header, 'rows': body, 'origin': {'kind': 'text', 'file': fp.name}})
            source_meta[fp.name] = OrderedDict([('file', fp.name), ('format', 'delimited_text'), ('encoding', meta['encoding']), ('delimiter', meta['delimiter_name']), ('sha256', fhash), ('rows', len(body))])
    merged_header = list(units[0]['header'])
    merged_rows = []
    for u in units:
        if list(u['header']) == merged_header:
            rows = u['rows']
        elif len(u['header']) == len(merged_header) and len(set(u['header'])) == len(u['header']) and set(u['header']) == set(merged_header):
            idx = [u['header'].index(h) for h in merged_header]
            rows = [[(r[i] if i < len(r) else '') for i in idx] for r in u['rows']]
        else:
            where = 'table %r of %r' % (u['origin'].get('table'), u['origin']['file']) if u['origin']['kind'] == 'sqlite' else 'file %r' % u['origin']['file']
            die('cannot merge inputs: columns of %s (%r) do not align with the first input columns %r; use identical column names or run one cleaning per file/table' % (where, u['header'], merged_header))
        for r in rows:
            merged_rows.append((u['origin'], r))
    if len(units) == 1 and units[0]['origin']['kind'] == 'text':
        sm = source_meta[units[0]['origin']['file']]
        csv_meta = {'encoding': sm['encoding'], 'delimiter': 'n/a', 'delimiter_name': sm['delimiter'], 'input_format': 'delimited_text'}
    elif len(units) == 1 and units[0]['origin']['kind'] == 'sqlite':
        csv_meta = {'encoding': 'n/a (sqlite)', 'delimiter': 'n/a (sqlite)', 'delimiter_name': 'none', 'input_format': 'sqlite'}
    else:
        csv_meta = {'encoding': 'mixed', 'delimiter': 'n/a', 'delimiter_name': 'mixed', 'input_format': 'multi_input'}
    code_map, metric_map, _dict_raw, unmapped_codes = load_dictionary(dict_path)
    metric_lookup = {normalize_label(k): k for k in metric_map}
    metric_labels = set(metric_lookup)
    unit_labels = {str(u).casefold() for cfg in metric_map.values() for u in cfg['scale']}
    mapping, binding, shape_scores = resolve_columns(merged_header, args, [r for (_o, r) in merged_rows], metric_labels, unit_labels, code_map)
    exact_case = bool(getattr(args, 'exact_station_case', False))
    raw_keys = [mapping[r] for r in ('station', 'indicator', 'value', 'unit')]
    raw_idx = [merged_header.index(k) for k in raw_keys]
    keep_extra = bool(getattr(args, 'keep_extra_cols', False))
    extra_cols = [h for h in merged_header if h not in mapping.values()] if keep_extra else []
    extra_idx = [merged_header.index(h) for h in extra_cols]

    def cell(row, i):
        return row[i] if i < len(row) else ''
    audit_rows = []
    candidates = []
    for row_no, (origin, row) in enumerate(merged_rows, start=1):
        rownum = row_no
        raw_vals = OrderedDict(((k, cell(row, j)) for k, j in zip(raw_keys, raw_idx)))
        value_raw = raw_vals[mapping['value']]
        unit_raw = raw_vals[mapping['unit']]
        station = strip_ws(raw_vals[mapping['station']])
        ind_clean = strip_ws(raw_vals[mapping['indicator']])
        canon_ind = metric_lookup.get(normalize_label(ind_clean), ind_clean)
        rec = OrderedDict(row=rownum, raw=raw_vals, action='', reason='', station_clean=station, indicator_clean=canon_ind, source_file=origin['file'])
        if origin['kind'] == 'sqlite':
            rec['source_table'] = origin['table']
        if keep_extra:
            rec['extras'] = [cell(row, j) for j in extra_idx]
        if not station:
            rec['action'], rec['reason'] = 'missing', 'missing station identifier'
        elif not ind_clean:
            rec['action'], rec['reason'] = 'missing', 'missing indicator'
        else:
            action, reason = lookup_code(value_raw, code_map)
            zero_label_reason = None
            if action is not None and action != 'zero':
                rec['action'] = action
                rec['reason'] = reason
            else:
                dec_raw = Decimal(0) if action == 'zero' else parse_decimal_text(value_raw)
                zero_label_reason = reason if action == 'zero' else None
                if dec_raw is None:
                    rec['action'], rec['reason'] = 'invalid', 'unparseable numeric value: %r' % value_raw
                elif normalize_label(ind_clean) not in metric_lookup:
                    rec['action'], rec['reason'] = 'invalid', 'indicator %r not defined in units.json metrics' % ind_clean
                else:
                    cfg = metric_map[canon_ind]
                    unit_tok = strip_ws(unit_raw)
                    unit_key = unit_tok if unit_tok in cfg['scale'] else next((u for u in cfg['scale'] if u.casefold() == unit_tok.casefold()), None)
                    if not unit_tok:
                        rec['action'], rec['reason'] = 'invalid', 'missing unit'
                    elif unit_key is None:
                        rec['action'], rec['reason'] = 'invalid', 'unit %r not in scale table for %s (%r)' % (unit_tok, canon_ind, list(cfg['scale']))
                    else:
                        sc = cfg['scale'][unit_key]
                        converted = dec_raw * sc['factor'] + sc['offset']
                        canonical = cfg['canonical']
                        bounds = cfg['inclusive']
                        in_range = bounds is None or bounds[0] <= converted <= bounds[1]
                        rec['clean_unit'] = canonical
                        rec['clean_value'] = fmt_value(converted)
                        if not in_range:
                            rec['action'], rec['reason'] = 'range', 'converted value %s %s outside inclusive range [%s, %s]' % (fmt_value(converted), canonical, fmt_value(bounds[0]), fmt_value(bounds[1]))
                        else:
                            rec['action'], rec['reason'] = 'candidate', ('valid candidate (%s)' % zero_label_reason if zero_label_reason else 'valid candidate')
                            candidates.append({'row': rownum, 'rec': rec, 'key': (station_group_key(station, exact_case), canon_ind), 'value': converted.normalize(), 'unit': canonical})
        audit_rows.append(rec)
    by_key = OrderedDict()
    for c in candidates:
        by_key.setdefault(c['key'], []).append(c)
    clean_records = []
    conflicts = []
    duplicate_keys = []
    for key, items in by_key.items():
        distinct = list(dict.fromkeys((it['value'] for it in items)))
        variants = list(dict.fromkeys((it['rec']['station_clean'] for it in items)))
        if len(distinct) == 1:
            first = items[0]
            first['rec']['action'], first['rec']['reason'] = 'keep', 'first valid value for key (station, indicator)'
            clean_records.append({'row': first['row'], 'station': first['rec']['station_clean'], 'indicator': key[1], 'value': first['rec']['clean_value'], 'unit': first['unit'], 'extras': list(first['rec'].get('extras', []))})
            if len(items) > 1:
                duplicate_keys.append({'station': first['rec']['station_clean'], 'station_key': key[0], 'station_variants': variants, 'near_duplicate': len(variants) > 1, 'indicator': key[1], 'rows': [it['row'] for it in items], 'value': first['rec']['clean_value'], 'unit': first['unit']})
            for it in items[1:]:
                it['rec']['action'], it['rec']['reason'] = 'duplicate', 'numerically equal valid value for same key; first kept at row %d' % first['row']
        else:
            conflicts.append({'station': items[0]['rec']['station_clean'], 'station_key': key[0], 'station_variants': variants, 'indicator': key[1], 'rows': [it['row'] for it in items], 'values': [it['rec']['clean_value'] for it in items], 'units': [it['unit'] for it in items]})
            for it in items:
                it['rec']['action'], it['rec']['reason'] = 'conflict', 'same key has %d distinct valid canonical values; all valid rows marked conflict' % len(distinct)
    near_dup_keys = []
    if not exact_case:
        for key, items in by_key.items():
            variants = list(dict.fromkeys((it['rec']['station_clean'] for it in items)))
            if len(variants) > 1:
                near_dup_keys.append({'station_key': key[0], 'indicator': key[1], 'station_variants': variants, 'rows': [it['row'] for it in items]})
    for rec in audit_rows:
        if rec['action'] == 'candidate':
            die('internal error: unresolved candidate row %s' % rec['row'])
    clean_records.sort(key=lambda r: r['row'])
    counts = build_counts(audit_rows)
    if sum(counts.values()) != len(audit_rows):
        die('internal error: action counts do not sum to rows')
    limitations = ['No imputation: only rows with action keep enter clean.csv; missing, censored, invalid, range, duplicate and conflict rows are documented in audit.json and excluded from clean.csv.', 'Canonical values are exact Decimal conversions (raw * factor + offset) using the dictionary scales; source strings are preserved verbatim in audit.json raw.']
    if len(units) > 1:
        limitations.append('%d input source(s) were merged into one cleaning pipeline (%s): rows are numbered globally in input order, audit.json records source_file and source_table per row, and cross-file/cross-table duplicate and conflict detection uses the same (station key, canonical indicator) rules as single-table runs.' % (len(units), ', '.join(('%s%s' % (k, '') for k in source_meta.keys()))))
    if not audit_rows:
        limitations.append('Input table has a header but zero data rows.')
    if conflicts:
        limitations.append('%d key(s) had conflicting valid canonical values and were wholly excluded from clean.csv (see conflicts in audit.json).' % len(conflicts))
    if any((b == 'heuristic' for b in binding.values())):
        limitations.append('Column binding for role(s) %s fell back to the (id, metric, value, unit) data-shape heuristic over the first %d data row(s) because the header names matched no alias; per-column shape scores are recorded in rules.json column_shape_scores and the value column was only bound because its value_frac leads the runner-up by at least %s (ambiguous high-numeric columns fail with exit 2 instead of guessing); re-run with --station-col/--indicator-col/--value-col/--unit-col if the binding is wrong.' % (', '.join((r for r in binding if binding[r] == 'heuristic')), min(len(merged_rows), 200), HEUR_VALUE_GAP))
    if near_dup_keys:
        limitations.append('%d key group(s) merged station spellings that differ only by whitespace, width or letter case under the default station key normalisation (see near_duplicate_keys and duplicates in audit.json): %s.' % (len(near_dup_keys), '; '.join(('%s [%s]' % (n['station_key'], ', '.join(n['station_variants'])) for n in near_dup_keys))))
    if unmapped_codes:
        limitations.append('%d dictionary code label(s) could not be mapped to a missing/censored/invalid/zero semantics and were treated as invalid; see unmapped_codes in rules.json and quality.json and the per-row reasons in audit.json: %s' % (len(unmapped_codes), ', '.join(('%s=%r' % (u['code'], u['label']) for u in unmapped_codes))))
    limitations.extend(contract_warnings)
    if unmaterialized:
        limitations.append('%d output_contract key(s) could not be materialized (%s); those result.json fields are null and the run is downgraded to partial.' % (len(unmaterialized), ', '.join(map(repr, unmaterialized))))
    all_invalid = bool(audit_rows) and all((r['action'] == 'invalid' for r in audit_rows))
    status = 'partial' if all_invalid or unmapped_codes or unmaterialized else success_status
    if all_invalid:
        limitations.append('All %d data row(s) were classified invalid and clean.csv is empty: the column mapping (%s) or the dictionary metrics/units most likely do not match this table. Review rules.json column_mapping and the per-row reasons in audit.json, then re-run with --station-col/--indicator-col/--value-col/--unit-col if the binding is wrong.' % (len(audit_rows), json.dumps({k: v for k, v in mapping.items()}, ensure_ascii=False)))
    codes_rule = OrderedDict((k, {'label': v['label'], 'action': v['action']}) for k, v in code_map.items())

    def scale_entry(sc):
        if sc['offset'] == 0:
            return dec_json(sc['factor'])
        return OrderedDict([('factor', dec_json(sc['factor'])), ('offset', dec_json(sc['offset'])), ('formula', 'raw * factor + offset (exact Decimal)')])
    metrics_rule = OrderedDict((k, {'canonical_unit': cfg['canonical'], 'scale': OrderedDict(((u, scale_entry(sc)) for u, sc in cfg['scale'].items())), 'inclusive': cfg['inclusive'] and [dec_json(cfg['inclusive'][0]), dec_json(cfg['inclusive'][1])]}) for k, cfg in metric_map.items())
    rules_obj = OrderedDict()
    rules_obj['skill'] = 'D1 dictionary-driven scientific data cleaning'
    rules_obj['version'] = VERSION
    rules_obj['inputs'] = OrderedDict([('data_file', data_path.name), ('data_sha256', data_hash), ('data_files', [f.name for f in data_paths]), ('data_sha256_all', list(file_hashes.values())), ('input_format', csv_meta.get('input_format', 'delimited_text')), ('dictionary_file', dict_path.name), ('dictionary_sha256', dict_hash), ('data_rows', len(merged_rows)), ('columns', merged_header), ('sources', source_meta)])
    if csv_meta.get('input_format') == 'sqlite':
        sqlite_entries = [v for v in source_meta.values() if v.get('format') == 'sqlite']
        rules_obj['inputs']['sqlite_tables'] = [v['table'] for v in sqlite_entries]
        rules_obj['inputs']['sqlite_sha256_before'] = sqlite_entries[0]['sha256_before']
        rules_obj['inputs']['sqlite_sha256_after'] = sqlite_entries[0]['sha256_after']
        rules_obj['inputs']['sqlite_read_only_verified'] = all((v['read_only_verified'] for v in sqlite_entries))
    rules_obj['column_mapping'] = OrderedDict(((role, {'header': mapping[role], 'index': merged_header.index(mapping[role]), 'binding': binding.get(role, 'alias')}) for role in ('station', 'indicator', 'value', 'unit')))
    if shape_scores:
        rules_obj['column_shape_scores'] = OrderedDict(((h, OrderedDict(((k, dec_json(v)) for k, v in s.items()))) for h, s in shape_scores.items()))
    rules_obj['key_normalization'] = OrderedDict([('station_key', 'strip leading/trailing whitespace (incl. full-width/zero-width) + NFKC + casefold (default; --exact-station-case keeps the exact stripped spelling instead)' if not exact_case else 'strip leading/trailing whitespace (incl. full-width/zero-width) only (exact-station-case mode); spelling, width and letter case differences create distinct keys'), ('clean_csv_station', "the first kept row's original trimmed station spelling is written to clean.csv; leading zeros are never numeric-cast"), ('near_duplicates', 'keys whose original spellings differ after normalisation are reported in audit.json duplicates (station_key/station_variants/near_duplicate) and near_duplicate_keys')])
    rules_obj['unit_conversion'] = 'value = raw * factor + offset per unit with exact Decimal arithmetic; a scale entry may be a plain factor number or {"factor": f, "offset": o}, and a metric-level "offset" is added to every unit (e.g. K -> degC: {"factor": 1, "offset": -273.15})'
    rules_obj['input_parsing'] = OrderedDict([('encoding', csv_meta['encoding']), ('delimiter', csv_meta['delimiter_name']), ('encoding_probe_order', ['utf-16 (BOM)', 'utf-8-sig', 'gb18030', 'latin-1']), ('binary_corruption_policy', 'NUL byte or >5% non-text control bytes -> undecodable, exit code 2 (latin-1 fallback is never applied to binary/corrupted data)'), ('sqlite_policy', 'sqlite inputs are opened read-only (mode=ro, PRAGMA query_only=ON); the file sha256 must be identical before and after reading'), ('multi_input_policy', 'several files (repeated or comma-separated --input) or sqlite tables (--table t1,t2) are concatenated in input order, numbered globally and deduplicated in one (station key, canonical indicator) key space; headers (or identical column sets, reordered to the first input) must align'), ('station', 'strip leading/trailing whitespace (incl. full-width space/zero-width); preserve inner characters and leading zeros'), ('numeric', 'decimal comma or point accepted; exact Decimal arithmetic; no float rounding'), ('missing_tokens_default', sorted(MISSING_DEFAULT)), ('censored_tokens_default', sorted(CENSORED_DEFAULT)), ('zero_tokens_default', sorted(ZERO_DEFAULT)), ('dictionary_codes', codes_rule), ('unmapped_codes', unmapped_codes)])
    rules_obj['metrics'] = metrics_rule
    rules_obj['precedence'] = ['1. strip station and indicator; missing station/indicator -> missing', "2. dictionary/default value code -> missing, censored or invalid (or, for an explicit valid-zero label such as 'true zero', continue as measurement 0)", '3. unparseable numeric -> invalid', '4. unknown indicator/unit -> invalid', '5. convert to canonical unit as raw * factor + offset (exact Decimal; offset defaults to 0)', '6. converted value outside closed inclusive range -> range', '7. valid rows grouped by (normalised station key, canonical indicator) across all merged inputs: equal canonical values keep first and mark later duplicate; distinct canonical values mark all valid rows conflict']
    rules_obj['code_semantics'] = OrderedDict([('missing', sorted(MISSING_TOKENS)), ('censored', sorted(CENSORED_TOKENS)), ('zero_valid', sorted(ZERO_TOKENS)), ('invalid', sorted(INVALID_TOKENS)), ('note', 'labels are NFKC-normalised, casefolded and stripped of decoration punctuation before matching; an unmatched label is reported in unmapped_codes and treated as invalid rather than silently downgraded')])
    rules_obj['duplicate_conflict'] = 'Only valid (parsed, known unit/metric, in-range) rows participate. Rows are grouped by (station key, canonical indicator); the station key strips whitespace (incl. full-width/zero-width), NFKC-normalises and casefolds by default, so case/width/whitespace near-duplicate stations share one key (--exact-station-case disables this). Numerically equal canonical values for the same key keep the first row; later rows are duplicate. Multiple distinct canonical values for the same key mark every valid row of that key conflict. Non-valid rows keep their own action. With multiple input files/tables every row shares one global key space, so cross-file duplicates and conflicts are detected exactly as within one table.'
    rules_obj['range_policy'] = 'Closed inclusive interval after conversion; out-of-range values are action range and excluded from clean.csv.'
    rules_obj['imputation'] = 'none'
    rules_obj['status_policy'] = "the success value (default 'ok', configurable via case.json success_status / completion_status / output_contract.status or --success-status) when the run completed normally; 'partial' when every data row was invalid, when dictionary code labels could not be mapped, or when output_contract keys could not be materialized (including URL values, which are data rather than local paths). result.json status, report.md status and quality.json status share one value. Hard failures write result.json with status 'failed' and exit 2; a verify failure after a completed run appends verify_error and never overwrites the honest status."
    rules_obj['action_definition'] = OrderedDict([('keep', 'first valid canonical value for a key with no conflicting valid value'), ('duplicate', 'additional valid row whose canonical value equals the first kept value'), ('conflict', 'valid row whose key has more than one distinct valid canonical value'), ('missing', 'empty/dictionary-mapped missing value or missing required identifier'), ('censored', 'left-censored code such as <DL; excluded, not imputed'), ('invalid', 'unparseable numeric, unknown indicator/unit, or invalid code mapping'), ('range', "converted value outside the metric's closed inclusive interval")])
    rules_obj['outputs'] = OrderedDict((('clean_csv', {'file': paths['clean_data'], 'encoding': 'utf-8', 'delimiter': 'comma', 'decimal': 'point', 'columns': ['station', 'indicator', 'value', 'unit'] + extra_cols, 'rows': counts['keep'], 'significant_digits': 'at least 10 or exact input precision'}), ('audit_json', {'file': paths['audit'], 'root_rows': 'rows', 'row_fields': ['row', 'raw', 'action', 'reason']}), ('quality_json', {'file': paths['qc'], 'root_counts': 'counts', 'actions': ACTIONS}), ('rules_json', {'file': paths['rules']}), ('code', {'file': paths['code']}), ('report_md', {'file': paths['report']})))
    audit_obj = OrderedDict()
    audit_obj['case_id'] = case_id
    audit_obj['source_snapshot'] = rules_obj['inputs']
    audit_obj['rules'] = ['row = global 1-based data row across all merged inputs (first data row is 1)', 'raw preserves the four source field strings exactly as read', 'action is one of: ' + ', '.join(ACTIONS), 'valid rows deduplicated/conflict-checked by (station key, canonical indicator) after unit conversion (raw * factor + offset) and inclusive range check', 'station key = stripped whitespace + NFKC + casefold by default (--exact-station-case keeps exact spelling); station_clean keeps the original spelling of the row', 'source_file (and source_table for sqlite rows) records which merged input the row came from']
    audit_obj.update(rows=audit_rows, counts=counts, conflicts=conflicts, duplicates=duplicate_keys, near_duplicate_keys=near_dup_keys)
    quality = OrderedDict()
    quality.update(case_id=case_id, total_rows=len(audit_rows), clean_rows=counts['keep'], counts=counts, action_order=ACTIONS, conflict_count=len(conflicts), duplicate_group_count=len(duplicate_keys), near_duplicate_key_count=len(near_dup_keys), source_snapshot=audit_obj['source_snapshot'])
    quality['checks'] = OrderedDict([('counts_sum_to_total_rows', sum(counts.values()) == len(audit_rows)), ('clean_rows_equal_keep_count', len(clean_records) == counts['keep']), ('no_imputation', True), ('clean_csv_matches_audit_keep_rows', rows_consistent(audit_rows, clean_records))])
    quality.update(status=status, unmapped_codes=unmapped_codes, column_mapping=rules_obj['column_mapping'])
    clean_path = out_dir / paths['clean_data']
    clean_path.parent.mkdir(parents=True, exist_ok=True)
    with open(clean_path, 'w', encoding='utf-8', newline='') as fh:
        w = csv.writer(fh, delimiter=',', lineterminator='\n')
        w.writerow(['station', 'indicator', 'value', 'unit'] + extra_cols)
        for r in clean_records:
            w.writerow([r['station'], r['indicator'], r['value'], r['unit']] + r['extras'])
    write_json(out_dir / paths['audit'], audit_obj)
    write_json(out_dir / paths['qc'], quality)
    write_json(out_dir / paths['rules'], rules_obj)
    report_lines = ['# D1 cleaning report (case %s)' % case_id, '', 'Status: **%s**' % status, '', '## Input', '- Data: `%s` (sha256 `%s`, %d data rows, encoding %s, delimiter %s)' % (data_path.name, data_hash, len(merged_rows), csv_meta['encoding'], csv_meta['delimiter_name']), '- Dictionary: `%s` (sha256 `%s`)' % (dict_path.name, dict_hash), '- Inputs merged: %s' % (', '.join(list(source_meta.keys())) if len(source_meta) > 1 else data_path.name), '', '## Action counts', '| action | count |', '|-|-|']
    for a in ACTIONS:
        report_lines.append('| %s | %d |' % (a, counts[a]))
    report_lines += ['', 'Total rows: %d; clean.csv rows (keep): %d.' % (len(audit_rows), counts['keep']), '', '## Cleaned rows', '| station | indicator | value | unit |', '|-|-|-|-|']
    for r in clean_records:
        report_lines.append('| %s | %s | %s | %s |' % (r['station'], r['indicator'], r['value'], r['unit']))
    nonkeep = [r for r in audit_rows if r['action'] != 'keep']
    if nonkeep:
        report_lines += ['', '## Non-keep rows (action and reason)', '| row | action | reason |', '|-|-|-|']
        for r in nonkeep[:50]:
            reason = (r.get('reason') or '').replace('|', '\\|').replace('\n', ' ')
            report_lines.append('| %d | %s | %s |' % (r['row'], r['action'], reason))
        if len(nonkeep) > 50:
            report_lines.append('(| %d further non-keep rows omitted here; see audit.json for the full row-level evidence. |)' % (len(nonkeep) - 50))
    if conflicts:
        report_lines += ['', '## Conflicts (all valid rows excluded)', '| station | indicator | rows | values | units |', '|-|-|-|-|-|']
        for c in conflicts:
            report_lines.append('| %s | %s | %s | %s | %s |' % (c['station'], c['indicator'], ', '.join((str(x) for x in c['rows'])), ', '.join(c['values']), ', '.join(c['units'])))
    if near_dup_keys:
        report_lines += ['', '## Near-duplicate station spellings (merged by key normalisation)', '| station_key | indicator | variants | rows |', '|-|-|-|-|']
        for n in near_dup_keys:
            report_lines.append('| %s | %s | %s | %s |' % (n['station_key'], n['indicator'], ', '.join(n['station_variants']), ', '.join((str(x) for x in n['rows']))))
    report_lines += ['', '## Limitations']
    report_lines += ['- ' + x for x in limitations]
    report_lines += ['', 'Full row-level evidence: `%s`; counts: `%s`; rules: `%s`.' % (paths['audit'], paths['qc'], paths['rules']), '']
    report_path = out_dir / paths['report']
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text('\n'.join(report_lines), encoding='utf-8')
    code_target = out_dir / paths['code']
    code_target.parent.mkdir(parents=True, exist_ok=True)
    src_script = os.path.abspath(__file__)
    if os.path.abspath(code_target) != src_script:
        shutil.copyfile(src_script, code_target)
    result = OrderedDict()
    result.update(case_id=case_id, status=status, warnings=contract_warnings, limitations=limitations, column_mapping=rules_obj['column_mapping'], unmapped_codes=unmapped_codes)
    result.update(result_fields)
    result.update(inputs=OrderedDict([('data_file', data_path.name), ('data_sha256', data_hash), ('data_files', [f.name for f in data_paths]), ('input_format', csv_meta.get('input_format', 'delimited_text')), ('dictionary_file', dict_path.name), ('dictionary_sha256', dict_hash)]), script_version=VERSION)
    write_json(out_dir / 'result.json', result)
    verify_outputs(out_dir, paths, result_fields, case_id, status, success_status, extra_cols)
    return (result, paths, counts, out_dir)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--input', required=True, action='append', help='input directory, table file or sqlite file; repeat the flag or comma-separate several paths to merge them into one cleaning')
    ap.add_argument('--out', required=True, help='output directory')
    ap.add_argument('--dictionary', default=None, help='dictionary JSON (default: auto-discover in the input dir)')
    ap.add_argument('--case', default=None, help='case.json (default: <input_dir>/case.json)')
    ap.add_argument('--table', default=None, help='sqlite table name(s); comma-separate several tables to merge them (default: single-table auto-discovery)')
    ap.add_argument('--station-col', default=None)
    ap.add_argument('--indicator-col', default=None)
    ap.add_argument('--value-col', default=None)
    ap.add_argument('--unit-col', default=None)
    ap.add_argument('--keep-extra-cols', action='store_true', help='pass non-core columns through verbatim as extra clean.csv columns')
    ap.add_argument('--success-status', default=None, help="success status value (default: case.json declaration or 'ok')")
    ap.add_argument('--exact-station-case', action='store_true', help='group duplicate/conflict keys by the exact stripped station spelling (no NFKC/casefold near-duplicate merging)')
    args = ap.parse_args(argv)
    try:
        result, paths, counts, out_dir = clean_case(args.input, args.out, args.dictionary, args.case, args)
    except HardFailure as exc:
        write_failure_result(exc)
        print('ERROR: %s' % exc, file=sys.stderr)
        sys.exit(2)
    print('OK case=%s status=%s rows=%d keep=%d -> %s' % (result['case_id'], result['status'], sum(counts.values()), counts['keep'], out_dir))


if __name__ == '__main__':
    main()
