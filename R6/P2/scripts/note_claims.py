#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Number/unit provenance guard for notes, slide text and table cells.

Tokenization rules:
* A comma chain is a single thousands-separated number only when it matches
  ``\\d{1,3}(,\\d{3})+`` (optional final decimal fraction) and is not followed
  by another comma; any other comma-separated digit sequence (a CSV/list row
  such as ``200,1,0.25,8.1``) is split into independent values.
* A bare value matches any source token with the same value; a value carrying
  a unit must match a source token with the same value AND the same unit, so a
  conflicting unit (``8.4 dB`` vs sourced ``8.4 mJ/cm²``) is still rejected.
* A table header may declare a column unit (``Fluence (mJ/cm²)``); bare numeric
  cells in that column inherit the header unit for conflict checking.

Usage:
  note_claims.py --text "Median was 0.80 lux" --source report.txt [--known "Probe B"]
Exit 0 if all tokens are supported, 1 otherwise. Conservative token check, not
semantic entailment.
"""
import argparse, json, re, sys, unicodedata

sys.dont_write_bytecode = True

_ASCII_UNITS = sorted((
    'mJ/cm² J/cm² mW/cm² W/cm² mJ/cm2 J/cm2 mg/mL µg/mL μg/mL mg/L g/L mmol/L ''µmol/L μmol/L mol/L km/h m/s² m/s2 m/s GHz MHz kHz Hz kPa MPa mPa Pa mV kV V '
    'µmol/L μmol/L mol/L km/h m/s² m/s2 m/s GHz MHz kHz Hz kPa MPa mPa Pa mV kV V ''mA A mW kW W kJ mJ J µL μL L µg μg g µm μm nm µs μs s µM μM nM mM M mL mg kg '
    'mA A mW kW W kJ mJ J µL μL L µg μg g µm μm nm µs μs s µM μM nM mM M mL mg kg ''km cm mm m ms ns min h dB ppm ppb % ‰ °C °F K').split(), key=len, reverse=True)
_CJK_UNITS = sorted(( '摄氏度 毫米 厘米 微米 纳米 千米 毫升 微升 毫克 微克 千克 千帕 兆帕 毫伏 千伏 毫安 ''毫瓦 千瓦 千焦 分贝 摩尔 毫摩尔 微摩尔 分钟 小时 毫秒 微秒 纳秒 个月 '
    '毫瓦 千瓦 千焦 分贝 摩尔 毫摩尔 微摩尔 分钟 小时 毫秒 微秒 纳秒 个月 ''帕 伏 安 瓦 焦 克 米 秒 次 组 例 名 人 篇 项 倍 天 周 月 年').split(), key=len, reverse=True)
_ASCII, _CJK = list(dict.fromkeys(_ASCII_UNITS)), list(dict.fromkeys(_CJK_UNITS))
_UNIT_SRC = (r'(?:(?:' + '|'.join(map(re.escape, _ASCII)) + r')(?![A-Za-z])|(?:' + '|'.join(map(re.escape, _CJK)) + r'))')
NUM = re.compile(r'([+−\-±]?\d+(?:[.,]\d+)*)(\s?' + _UNIT_SRC + r')?')
VALUE = re.compile(r'[+−\-±]?\d+(?:[.,]\d+)*')
TERM = re.compile(r'\b[A-Z][A-Za-z0-9\-]*(?:\s+[A-Z][A-Za-z0-9\-]*)*\b')
_THOUSANDS = re.compile(r'\d{1,3}(?:,\d{3})+(?:\.\d+)?')
def norm(x):
    return ' '.join((x or '').split())
def _nfkc(x):
    return unicodedata.normalize('NFKC', norm(x))
def norm_unit(u):
    """Canonical unit key: NFKC, no spaces, mu variants unified."""
    return _nfkc(u or '').replace(' ', '').replace('μ', 'µ')
def _value_key(v):
    s = _nfkc(v).replace(' ', '').replace('−', '-')
    if _THOUSANDS.fullmatch(s):
        s = s.replace(',', '')
    return s
def split_value(raw):
    """Split one matched digit chain into independent numeric values."""
    s = _nfkc(raw).replace(' ', '').replace('−', '-')
    if ',' not in s:
        return [s]
    if _THOUSANDS.fullmatch(s):
        return [s.replace(',', '')]
    return [p for p in s.split(',') if p] or [s]
def number_tokens(text):
    """[{value, unit, raw}] for every number; CSV chains are split."""
    out = []
    for m in NUM.finditer(text or ''):
        raw = norm(m.group(0))
        unit = norm_unit(m.group(2)) if m.group(2) else None
        for v in split_value(m.group(1)):
            out.append({'value': _value_key(v), 'unit': unit, 'raw': raw})
    return out
def build_number_index(text):
    """value key -> set of sourced units (None = bare value present)."""
    idx = {}
    for tok in number_tokens(text):
        idx.setdefault(tok['value'], set()).add(tok['unit'])
    return idx
def unsupported_numbers(text, index):
    """Raw tokens whose value is unsourced or whose unit conflicts."""
    bad, seen = [], set()
    for tok in number_tokens(text):
        units = index.get(tok['value'])
        ok = units is not None and (tok['unit'] is None or tok['unit'] in units)
        if not ok and tok['raw'] not in seen:
            seen.add(tok['raw'])
            bad.append(tok['raw'])
    return bad

_KNOWN_UNITS = {norm_unit(u) for u in _ASCII + _CJK}
def header_unit(header):
    """Unit declared by a table header such as ``Fluence (mJ/cm²)``."""
    m = re.search(r'[（(]([^()（）]{1,24})[)）]\s*$', norm(header or ''))
    if not m:
        return None
    u = norm_unit(m.group(1))
    return u if u in _KNOWN_UNITS else None
def table_number_tokens(rows):
    """Number tokens for table cells; bare cells inherit the header unit."""
    out = []
    header = rows[0] if rows else []
    for row in rows[1:]:
        for ci, cell in enumerate(row):
            text = norm(cell)
            toks = number_tokens(text) if text else []
            if not toks:
                continue
            hu = header_unit(header[ci]) if ci < len(header) else None
            if (hu and len(toks) == 1 and toks[0]['unit'] is None and VALUE.fullmatch(_nfkc(text))):
                toks[0] = dict(toks[0], unit=hu)
            out.extend(toks)
    return out
def num_key(tok):
    """Backward-compatible whole-token key (NFKC, spaces dropped)."""
    return _nfkc(tok).replace(' ', '').replace('−', '-')
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--text', required=True)
    ap.add_argument('--source', action='append', required=True)
    ap.add_argument('--known', action='append', default=[])
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()
    src = norm('\n'.join(open(s, encoding='utf-8', errors='replace').read() for s in a.source) + '\n' + '\n'.join(a.known))
    idx = build_number_index(src)
    bad_num = unsupported_numbers(a.text, idx)
    src_terms = {norm(m.group(0)) for m in TERM.finditer(src)}
    bad_term = [t for t in (norm(m.group(0)) for m in TERM.finditer(a.text)) if ' ' in t and t not in src_terms]
    ok = not bad_num and not bad_term
    res = {'status': 'pass' if ok else 'fail', 'unsupported_numbers': bad_num, 'unsupported_terms': bad_term}
    print(json.dumps(res, ensure_ascii=False, indent=1) if a.json else res)
    sys.exit(0 if ok else 1)

if __name__ == '__main__':
    main()



