#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Token-provenance guard for rewritten speaker notes / page text.

Every number (with attached unit) and every capitalised multi-word term in the
new text must appear verbatim in the source material text (or one of the
original slide strings supplied with --known). Catches invented numbers,
changed precision (e.g. "0.8 lux" vs "0.80 lux") and new labels.

Usage:
  note_claims.py --text "Median was 0.80 lux" --source report.txt [--known "Probe B"] [--json]
Exit 0 if all tokens are supported, 1 otherwise. Conservative token check, not
semantic entailment.
"""
import argparse, json, re, sys, unicodedata

# Units are ordered longest-first so compound units win over their suffixes.
_ASCII_UNITS = [
    r'mJ/cm²', r'J/cm²', r'mW/cm²', r'W/cm²', r'mJ/cm2', r'J/cm2',
    r'mg/mL', r'µg/mL', r'μg/mL', r'mg/L', r'g/L', r'mmol/L', r'µmol/L',
    r'μmol/L', r'mol/L', r'km/h', r'm/s²', r'm/s2', r'm/s',
    r'GHz', r'MHz', r'kHz', r'kPa', r'MPa', r'mPa', r'mV', r'kV', r'mA',
    r'mW', r'kW', r'kJ', r'mJ', r'µL', r'μL', r'µg', r'μg', r'µm', r'μm',
    r'µs', r'μs', r'µM', r'μM', r'nM', r'mL', r'mg', r'kg', r'mol',
    r'mM', r'km', r'cm', r'mm', r'µm', r'μm', r'nm', r'ms', r'ns',
    r'min', r'kHz', r'MHz', r'GHz', r'Hz', r'kPa', r'MPa', r'Pa', r'mV',
    r'mA', r'kV', r'V', r'mW', r'kW', r'W', r'kJ', r'J', r'dB', r'ppm',
    r'ppb', r'%', r'‰', r'°C', r'°F', r'K', r'h', r's', r'm',
]
_CJK_UNITS = [
    '摄氏度', '毫米', '厘米', '微米', '纳米', '千米', '毫升', '微升',
    '毫克', '微克', '千克', '千帕', '兆帕', '毫伏', '千伏', '毫安',
    '毫瓦', '千瓦', '千焦', '分贝', '摩尔', '毫摩尔', '微摩尔', '分钟',
    '小时', '毫秒', '微秒', '纳秒', '个月',
    '帕', '伏', '安', '瓦', '焦', '克', '米', '秒', '次', '组', '例',
    '名', '人', '篇', '项', '倍', '天', '周', '月', '年',
]
# Deduplicate while preserving the longest-first order.
_ascii = list(dict.fromkeys(_ASCII_UNITS))
_cjk = list(dict.fromkeys(_CJK_UNITS))
_UNIT_PATTERN = (r'(?:(?:' + '|'.join(map(re.escape, _ascii)) + r')(?![A-Za-z])|(?:'
                 + '|'.join(map(re.escape, _cjk)) + r'))')
NUM = re.compile(
    r'[+−\-±]?\d+(?:[.,]\d+)*(?:\s?' + _UNIT_PATTERN + r')?')
TERM = re.compile(r'\b[A-Z][A-Za-z0-9\-]*(?:\s+[A-Z][A-Za-z0-9\-]*)*\b')


def norm(x):
    return ' '.join((x or '').split())


def num_key(tok):
    """Compare numeric facts exactly while ignoring typographic space/unicode variants."""
    s = unicodedata.normalize('NFKC', norm(tok))
    return s.replace(' ', '').replace('−', '-')


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--text', required=True)
    ap.add_argument('--source', action='append', required=True)
    ap.add_argument('--known', action='append', default=[])
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()
    src = norm('\n'.join(open(s, encoding='utf-8', errors='replace').read() for s in a.source) + '\n' + '\n'.join(a.known))
    src_nums = {num_key(v.group()) for v in NUM.finditer(src)}
    bad_num, bad_term = [], []
    for m in NUM.finditer(a.text):
        tok = norm(m.group(0))
        if num_key(tok) not in src_nums and tok not in bad_num:
            bad_num.append(tok)
    for m in TERM.finditer(a.text):
        tok = norm(m.group(0))
        # ignore sentence-initial single words
        if tok not in src and ' ' in tok:
            bad_term.append(tok)
    ok = not bad_num and not bad_term
    res = {'status': 'pass' if ok else 'fail', 'unsupported_numbers': bad_num,
           'unsupported_terms': bad_term}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
