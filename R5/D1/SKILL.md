---
name: d1-cleaning-pipeline
description: Dictionary-driven cleaning of dirty scientific tables into a canonical CSV with auditable row evidence - decimal-comma parsing, station whitespace trimming with leading zeros preserved, exact unit conversion, closed-range checks, duplicate/conflict handling by key, row audit, quality counts, rules and runnable code.
---

# D1 · Dictionary-driven scientific data cleaning

Use when a task supplies a dirty delimited table plus a JSON dictionary of value
codes and per-metric unit/scale/range rules, and asks for a cleaned table with
row-level provenance, action counts, rules and reproducible code. **Do not modify
anything inside this skill directory while running**; the script copies itself to
the contract code path.

## Shortest successful path

From the skill directory (or use the full path to `scripts/clean.py`):

```
python scripts/clean.py --input <input_dir> --out <output_dir>
```

`<input_dir>` normally contains `case.json`, the workorder `task.md`, the data
table (e.g. `registry.csv`) and the dictionary (e.g. `units.json`). The script
auto-discovers the single table and dictionary JSON, reads `case.json` for
`case_id` and `output_contract` paths, and writes every deliverable into
`<output_dir>`. `--input` may also be a specific CSV/TSV file and `--dictionary`
a specific JSON file. Optional column overrides: `--station-col`, `--indicator-col`,
`--value-col`, `--unit-col` (auto-map station/site, indicator/metric, value/reading,
unit, with positional fallback for four-column tables). Python 3.9+ standard
library only; no network and no input modification.

Then check `result.json` has `status: "ok"`, the contract paths, and `limitations`;
open `clean.csv`, `audit.json`, `quality.json`, `rules.json` as needed.

## Minimal invocation example

The example below is **示意输出（非正式案例结果）** — illustrative only, not a
platform case result.

Input table `registry.csv` (4 data rows, semicolon delimiter, decimal comma):

```
station;indicator;value;unit
 0049 ;delay;4;ms
0049;delay;0,004;s
0051;length;50;mm
0052;length;not detected;mm
```

Minimal dictionary `units.json`:

```json
{
  "codes": {"not detected": "not detected", "<DL": "below detection limit", "NA": "missing"},
  "metrics": {
    "length": {"canonical": "mm", "scale": {"mm": 1, "cm": 10}, "inclusive": [0, 100]},
    "delay":  {"canonical": "ms", "scale": {"ms": 1, "s": 1000}, "inclusive": [0, 500]}
  }
}
```

Harbor execution path:

```
python -B /skills/weekly-skill/scripts/clean.py --input /input --out /app/output
```

Illustrative `result.json` fragment (**示意输出，非正式案例结果**):

```json
{"case_id": "demo", "status": "ok", "column_mapping": {"station": "station", "indicator": "indicator", "value": "value", "unit": "unit"}, "unmapped_codes": [], "limitations": ["No imputation: only rows with action keep enter clean.csv; ..."]}
```

Illustrative `clean.csv` fragment (**示意输出，非正式案例结果**) — rows 2 and 4 are
dropped (`0,004 s` is numerically equal to the kept `4 ms`, `not detected` is missing):

```
station,indicator,value,unit
0049,delay,4.000000000,ms
0051,length,50.00000000,mm
```

Row 2 is recorded as `duplicate` and row 4 as `missing` in `audit.json`; `quality.json`
`counts` reports `keep=2, duplicate=1, missing=1, conflict=0, censored=0, invalid=0, range=0`.

## Workorder translation (defaults already match)

| Workorder phrase | Script behaviour |
|-|-|
| `registry.csv` semicolon, decimal comma | delimiter auto-detected (`;`, `,`, tab, pipe); comma treated as decimal separator (e.g. `5,0`→5, `0,025`→0.025); exact `Decimal` arithmetic, no float rounding |
| `units.json` codes/metrics | dictionary auto-loaded; `codes` maps tokens to missing/censored/invalid (or explicit valid zero); `metrics` gives `canonical`, `scale`, `inclusive` |
| station trim, keep leading zeros | strip leading/trailing whitespace incl. full-width/nbsp/zero-width; never numeric-cast station, so `0049` stays `0049` |
| key `station` + `indicator` | valid rows grouped by (trimmed station, canonical indicator from dictionary) |
| missing / left-censored / invalid first | precedence: missing identifier → dictionary/default code (missing/censored) → unparseable numeric → unknown metric/unit; all before conversion/range |
| convert to target unit, check closed range | multiply by `scale[unit]` with Decimal; outside `inclusive` [low, high] → `range` |
| equal valid values keep first, rest duplicate; conflicts mark all valid rows conflict | only valid (converted, in-range) rows participate: one distinct canonical value → first `keep`, later equal rows `duplicate`; >1 distinct values → every valid row for that key `conflict`. Non-valid rows keep their own action. Never impute. |
| `clean.csv` columns `station,indicator,value,unit` | UTF-8, comma-separated, decimal point, only `keep` rows, canonical unit and value with at least 10 significant digits (or exact input precision) |
| `audit.json` root `rows` | one entry per data row with 1-based `row` (first data row = 1), `raw` (four original field strings unmodified, keyed by original headers), `action`, plus `reason`, `station_clean`, `indicator_clean`, `clean_value`, `clean_unit` where meaningful |
| `quality.json` root `counts` | counts for all actions `keep, duplicate, conflict, missing, censored, invalid, range` (zeros included) |
| `rules.json` | engine-readable and human-readable rules, input/dictionary sha256, codes, scales, ranges, precedence, action definitions |
| `rules.json` `column_mapping` | explicit trace of which physical header filled each semantic role (`station`/`indicator`/`value`/`unit`) and its 0-based index; also `unmapped_codes` and `code_semantics` |
| `result.json` | `case_id` copied verbatim, `status: "ok"`, `limitations` array, all `output_contract` path fields filled with the relative filenames actually written (defaults `clean.csv`, `audit.json`, `quality.json`, `clean.py`, `rules.json`) |
| runnable Python code | script copied byte-for-byte to the contract `code` path (e.g. `clean.py`) |

Action vocabulary is exactly `keep, duplicate, conflict, missing, censored,
invalid, range`; `quality.json` `counts` always lists all seven in that order.
Extra evidence (`report.md`, `audit.json` `conflicts`/`duplicates`) is written
without absolute machine paths.

### Dictionary code semantics

Dictionary `codes` labels (and bare cell tokens not present in `codes`) are
NFKC-normalised, casefolded, stripped of decoration punctuation and matched
against these vocabularies:

| class | accepted labels |
|-|-|
| `missing` | `missing`, `na`, `n/a`, `nan`, `null`, `none`, `.`, `not detected`, `undetected`, `not measured`, `not tested`, `no result`, `no data`, `nd`, `n.d.`, `缺失`, `未检测`, `未检出`, `未测`, `未测定`, `无数据`, `未录入`, `录入缺失` |
| `censored` (left-censored) | `censored`, `left censored`, `below`, `below detection limit`, `below lod`, `below loq`, `<dl`, `<lod`, `<loq`, `dl`, `lod`, `loq`, `blq`, `bql`, `nd(<`, `未检出(<`, `低于检出限`, `检出限`, `检出限以下`, `删失` |
| valid `zero` | `true zero`, `truezero`, `valid zero`, `真值0`, `真值 0` |
| `invalid` | `invalid`, `error`, `bad`, `非法`, `无效`, `不可用` |

A label asserting a **valid zero** is a measurement, not a missing value, so it
continues through the normal conversion/range/duplicate pipeline as `Decimal(0)`.
Any label that matches no vocabulary is listed under `unmapped_codes` in
`rules.json` and `quality.json`, recorded in `limitations`, and treated as
`invalid` with an explicit per-row reason — never silently downgraded.

### Encoding probe order

Text is decoded in a fixed order and a binary/corrupted stream is rejected
rather than lossily decoded:

```
UTF-16 (BOM) -> UTF-8 (with BOM) -> GB18030 -> Latin-1
```

A file that is not a UTF-16 BOM stream but contains a NUL byte, or more than 5%
non-text control bytes, is reported as undecodable and the run exits with code
`2`; the Latin-1 fallback is never applied to binary/corrupted data. The same
policy applies to a UTF-16 stream whose decoded content is NUL-dense (a
coincidental BOM on binary data).

### Status semantics

`result.json` `status`, `report.md` `Status:` and `quality.json` `status` share
one value: `ok` for a normal run, `partial` when every data row was classified
`invalid` (the signature of a mis-bound column mapping or a dictionary that does
not match the table) or when dictionary labels could not be mapped. `partial`
runs remain valid deliverables: they exit `0`, keep every row in `audit.json`,
and name the suspected cause in `limitations`.

## Boundaries and failure handling

- One table + one dictionary per run; no imputation, no population inference, no
  modelling. Missing/censored/range/invalid rows are excluded from `clean.csv`
  but always retained in `audit.json`.
- Text input is decoded as UTF-16 (BOM), UTF-8/BOM, GB18030, or Latin-1; a NUL byte
  or dense non-text control bytes make the file undecodable and exit `2`.
  Delimiters `, ; tab |` and decimal commas are detected automatically. Station
  IDs keep leading zeros; `Decimal` is used for exact unit conversion and range
  checks.
- Decimal comma is interpreted as decimal separator (workorder convention); mixed
  group separators are handled only when the rightmost separator is unambiguous.
- Unknown metrics/units, unmapped dictionary labels or unparseable numeric values
  become `invalid` with a specific reason; conflicting valid values exclude the
  whole key's valid rows from `clean.csv` and are listed in `limitations` and
  `audit.json`.
- Header-only input succeeds with zero counts and header-only `clean.csv`; a
  missing/undecodable file, missing dictionary or unmappable columns exits 2 with
  an explicit `ERROR:` message rather than writing silent wrong output.
