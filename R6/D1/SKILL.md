---
name: d1-cleaning-pipeline
description: Dictionary-driven cleaning of dirty scientific tables (one or more delimited files or read-only SQLite tables) into a canonical CSV with auditable row evidence - decimal-comma parsing, leading zeros preserved, exact Decimal unit conversion with optional offsets (K to degC), closed-range checks, case/width-insensitive station key deduplication across files and tables, censored-vs-missing code semantics, row audit with source tracking, quality counts, rules and runnable code; honours output_contract path aliases (string or object form, URL values kept as data) and custom success status values.
---

# D1 · Dictionary-driven scientific data cleaning

Use when a task supplies dirty delimited table(s) (or read-only SQLite table(s)) plus a JSON
dictionary of value codes and per-metric unit/scale/range rules and asks for a cleaned
table with row-level provenance, action counts, rules and reproducible code. **Never
modify this skill directory**; the script copies itself to the code path.

## Shortest successful path

```
python scripts/clean.py --input <input_dir> --out <output_dir>
```

`<input_dir>` normally holds `case.json`, the workorder `task.md`, the table and a
dictionary JSON; all are auto-discovered. `--input` may also be a CSV/TSV/TXT/PSV file
or a SQLite `.sqlite`/`.db` file (`--table` optional, `t1,t2` merges several tables).
Repeat `--input` (or comma-separate paths) to merge multiple files into one cleaning;
cross-file duplicate/conflict detection then shares one key space. Other options:
`--dictionary`, `--case`, the four `-*-col` overrides, `--keep-extra-cols`,
`--success-status`, `--exact-station-case` (column fallbacks: positional for 4 columns,
data-shape heuristic for wider unknown headers). Python 3.9+ standard library only, no
network, no input modification, byte-reproducible outputs. Then check `result.json`
(`status`, contract path fields, `warnings`, `limitations`) and open the other files.

## Minimal invocation example

Everything below is **示意输出（非正式案例结果）** — illustrative only.

Input `registry.csv` (semicolon delimiter, decimal comma, whitespace station):

```
station;indicator;value;unit
 0049 ;delay;4;ms
0049;delay;0,004;s
0052;length;not detected;mm
```

Dictionary `units.json`:

```json
{"codes": {"<DL": "below detection limit", "NA": "missing"},
 "metrics": {"length": {"canonical": "mm", "scale": {"mm": 1, "cm": 10}, "inclusive": [0, 100]},
             "delay":  {"canonical": "ms", "scale": {"ms": 1, "s": 1000}, "inclusive": [0, 500]},
             "temp":   {"canonical": "C", "scale": {"K": {"factor": 1, "offset": -273.15}, "C": 1}}}}
```

Run: `python -B /skills/weekly-skill/scripts/clean.py --input /input --out /app/output`; illustrative `result.json` fragment:

```json
{"case_id": "demo", "status": "ok", "warnings": [], "clean_data": "clean.csv", "audit": "audit.json", "qc": "quality.json", "code": "clean.py", "rules": "rules.json", "report": "report.md",
 "limitations": ["No imputation: only keep rows enter clean.csv."]}
```

Illustrative `clean.csv` (row 2 dropped: `0,004 s` equals kept `4 ms`; row 4 `not detected` is left-censored, not a measurement):

```
station,indicator,value,unit
0049,delay,4.000000000,ms
```

Row 2 is `duplicate`, row 4 is `censored` in `audit.json`; `quality.json` `counts` reports `keep=1, duplicate=1, censored=1` and zeros.

## Workorder translation (defaults already match)

| Workorder phrase | Script behaviour |
|-|-|
| semicolon / decimal comma | delimiter auto-detected (`,` `;` tab pipe); comma = decimal separator; exact `Decimal` arithmetic |
| dictionary keys | `codes` also accepts `value_codes`/`missing_codes`; `metrics` also `indicators`/`metrics_rules`/`fields` |
| station trim, leading zeros | strip whitespace incl. full-width/zero-width; never numeric-cast, so `0049` stays `0049` |
| case/width near-duplicates | grouping key = station stripped of whitespace, NFKC-normalised, casefolded, so `AB-1`/`ab-1`/`ａｂ－１` share one key; clean.csv keeps the first kept row's original spelling and leading zeros; `--exact-station-case` groups by exact spelling |
| key + precedence | valid rows grouped by (station key, canonical indicator); missing identifier → dictionary/default code → unparseable numeric → unknown metric/unit → conversion → closed range |
| duplicates / conflicts | equal canonical values: first `keep`, later `duplicate`; >1 distinct: all valid rows `conflict`; never impute |
| convert, closed range | `raw * factor + offset`: `scale[unit]` is a plain factor number or `{"factor": f, "offset": o}` (metric-level `offset` added to every unit; e.g. K → °C); outside `inclusive` [low, high] → `range` (boundary values kept) |
| `clean.csv` | UTF-8, comma, decimal point, keep rows only, ≥10 significant digits, columns `station,indicator,value,unit` (+ verbatim extras with `--keep-extra-cols`) |
| `audit.json` | root `rows`: 1-based global `row` (input order across merged sources), verbatim four-field `raw`, `action`, `reason`, cleaned fields, `source_file` and `source_table`; `duplicates`/`conflicts` carry `station_key` and original `station_variants`; `near_duplicate_keys` lists merged spellings |
| `quality.json` | root `counts` for all seven actions (zeros included); same `status` as `result.json` |
| `rules.json` | codes, scales with factor/offset formulas, ranges, precedence, `key_normalization`, `column_mapping` with binding mode, `column_shape_scores` for heuristic probes, per-source sha256, `input_format` |
| `report.md` / code copy | summary, keep table, non-keep action/reason detail, near-duplicate spellings (first 50 rows); script copied byte-for-byte to the contract `code` path |

Action vocabulary is exactly `keep, duplicate, conflict, missing, censored, invalid, range`.

## Output contract and status

- Values: plain strings or `{"type": "path", "value": ...}` / `{"path": ...}` objects.
- Role aliases: cleaned table `clean_data/cleaned/cleaned_table/clean_csv/data/output_table`; row audit `audit/row_audit/row_evidence/provenance/changes`; quality `qc/quality/quality_report/summary/counts`; code `code/script/clean_script/pipeline`; rules `rules/rules_json/config`; report `report/report_md/markdown_report`.
- `result.json` fills every contract key with the path actually written (contract key names first).
- Unrecognised keys, URL values (`{"type": "url", ...}`) and unsupported structures go to `warnings`/`limitations`, stay `null` and downgrade to `partial` — never silently ignored, and never treated as path leaks.
- Success status: `case.json` `success_status`/`completion_status`, `output_contract.status` (string or `{"allowed": [...]}`), a `task.md` `success_status:` line, or `--success-status`; default `ok`. `result.json`, `quality.json` and `report.md` always share one status value.

## Column binding

Headers are matched against alias tables first; unknown four-column tables fall back to
positional `(id, metric, value, unit)` binding. For wider unknown headers the script
probes each column's data shape (metric-name, numeric/code, unit, identifier, non-empty
fractions over the first 200 rows) and records the per-column scores in `rules.json`
`column_shape_scores`. The `value` column is only bound when its `value_frac` is at least
0.65 **and** leads the runner-up by at least 0.15; a genuine ambiguity (two high-numeric
columns) fails with exit 2, a legal `result.json` carrying the per-column scores and the
suggested `--value-col` re-run instead of guessing. The binding mode
(`alias`, `override`, `positional`, `heuristic`) is recorded per role in `rules.json`
`column_mapping`, and a heuristic binding adds a `limitations` entry.

## Dictionary code semantics

Labels (and bare cell tokens) are NFKC-normalised, casefolded and stripped of decoration punctuation, then matched (priority: valid zero → censored → missing → invalid). An explicit dictionary `codes` entry always wins over these defaults.

| class | accepted labels |
|-|-|
| `missing` | `missing`, `na`, `n/a`, `nan`, `null`, `none`, `.`, `not measured`, `not tested`, `no result`, `no data`, `缺失`, `未检测`, `未测`, `未测定`, `无数据`, `未录入`, `录入缺失` |
| `censored` | `censored`, `left censored`, `below`, `below detection limit`, `below lod/loq`, `<dl`, `<lod`, `<loq`, `dl`, `lod`, `loq`, `blq`, `bql`, `nd(<`, `未检出(<`, `not detected`, `undetected`, `nd`, `n.d.`, `未检出`, `低于检出限`, `检出限`, `删失` |
| valid `zero` | `true zero`, `truezero`, `valid zero`, `真值0`, `真值 0` |
| `invalid` | `invalid`, `error`, `bad`, `非法`, `无效`, `不可用` |

Domain default: `not detected`/`undetected`/`nd`/`n.d.`/`未检出` mean a value below the detection limit → `censored` (left-censored, never imputed); `not measured`/`not tested`/`NA`/`无数据` mean the measurement or entry is absent → `missing`. Both classes are excluded from clean.csv but counted and reasoned separately.

A valid-zero label continues through conversion/range as `Decimal(0)`. Any unmatched label lands in `unmapped_codes`, is treated as `invalid` with a per-row reason, and downgrades the status to `partial`.

## Multi-file and multi-table merging

`--input a.csv --input b.csv` (or `--input a.csv,b.csv`) concatenates all rows into one
cleaning: row numbers are global in input order, `audit.json` records `source_file` per
row (and `source_table` for SQLite rows), and duplicates/conflicts are detected across
files through the same `(station key, canonical indicator)` rules — an equal-value row in
a second file becomes `duplicate`, a different value becomes `conflict`. SQLite inputs
accept `--table t1,t2` for the same cross-table merge. Headers must match exactly (or be
the same column set in a different order, which is realigned). Single-file behaviour is
unchanged. Each source file's sha256 is recorded in `rules.json` `inputs.sources`.

## Encoding, status and failure boundaries

- Text decode order: UTF-16 (BOM) → UTF-8/BOM → GB18030 → Latin-1; a NUL byte or >5% non-text control bytes makes the file undecodable (exit 2, no silent Latin-1 downgrade). SQLite input opens `mode=ro` + `PRAGMA query_only=ON`; the file's sha256 must be identical before and after reading.
- Status values: success (default `ok`), `partial` (all rows invalid, unmapped dictionary labels, or unmaterialised contract keys — still exit 0 with full audit evidence), `failed` (hard failures: missing/undecodable table, missing dictionary, empty file or directory, unmappable or ambiguous columns, colliding contract paths). A dictionary JSON candidate that fails to parse keeps its original `invalid JSON` diagnostic in the failure `result.json` and stderr.
- On hard failure the script first writes a structured `result.json` (`case_id`, `status: "failed"`, specific `error`, limitations, computed input fingerprints, contract keys `null` unless the file really exists on disk), then prints `ERROR: ...` to stderr and exits 2. No path that was not written is ever declared.
- A verify failure after a completed (possibly `partial`) run never overwrites the honest `result.json`: the error is appended as `verify_error`, the status is kept and the exit code is 2.
- No imputation, no population inference, no modelling. Outputs contain no timestamps and no absolute machine paths, so identical reruns are byte-identical for every deliverable file.
