---
name: d4-multistep-data-analysis
description: Dual-mode scientific data analysis - two-table SQLite key alignment or a single CSV/TSV/SQLite table; auditable cleaning, exact unit conversion, group statistics, Welch tests, chart and report.
---

# D4 dual-mode multi-step data analysis

Use when a case asks for a real analysis chain - import, profile, clean,
statistics, optional figure and report - over either (A) a SQLite database with
a measurement table plus a key-to-group lookup table, or (B) a single CSV/TSV
table or a single SQLite table. **Never modify files inside this skill
directory while running**; the pipeline copies itself to the code output path.

## Shortest call

```
python pipeline.py --case <input_dir>/case.json --out <output_dir>
```

`--input <dir-or-file>` also works (auto-discovers `case.json`, `task.md`, the
SQLite/CSV file). Useful extras: `--table`, `--group`, `--value`, `--target`
(OLS regression), `--repeat-policy exclude|average` (mode A, default
`exclude`), `--config cfg.json`, `--task task.md`.

`python selftest.py` (shipped beside `pipeline.py`) runs the full stdlib-only
regression suite in a temp directory: standard, variant and adversarial
scenarios, independent golden recomputation, byte-identical re-runs and a
read-only skill-directory check. It never writes inside the skill directory.

## Dependencies

| Component | Requirement | Without it |
|-|-|-|
| core analysis | Python 3.9+ standard library only | - |
| `figure.png` | `matplotlib>=3.5` | honest degradation: `chart: null`, per-group checks `skipped`, `status: "partial"`; all tables/report/audit still written; any render error is caught, never crashes |

## Mode A - two-table SQLite alignment

Schema priority: `--config` > **task text** > structure scoring. The task text
may name tables and units (`cell_readouts（probe, volt，单位 V）`) and, with
highest priority, explicit columns: `按/以/根据 X 分组`, `group by X`, `by X`,
the first column of a mentioned `summary.csv` list, and value columns
(`统计 X`, `分析 X`, `目标列 X`, `outcome X`) - a hit only counts when the named
column really exists. If orientation stays ambiguous, the pipeline **refuses to
guess**: `needs_config`, exit 2, a filled `config_template.json`, unwritten
contract paths stay `null`. The same refusal applies at column level: when the
top two candidate group or value columns score within 0.25 of each other and
nothing names a column, it stops with `needs_config` and a template listing the
tied columns with sample values - never a silent first-wins pick.

Behavior: exact-duplicate removal (rowids recorded), strict 1:1 inner join.
Repeated measurements: `--repeat-policy exclude` (default) drops keys measured
several times and records `excluded_ratio` (limitation + hint above 30%);
`average` gives each key its exact mean with repeat counts and within-key SD in
`audit.json` (`measurement_repeats` vs `lookup_key_conflicts` reported
separately). Lookup keys mapping to several groups are always excluded. Unit
conversion only via known SI prefixes with exact `Decimal` (missing source unit
or dimension mismatch is a hard `needs_config`); `clean.csv` is re-read to prove
no null/non-numeric cell; `summary.csv` holds per-group `n, mean, sd` (sample
SD; n=1 leaves sd blank; natural group order 1, 2, 10).

## Mode B - single-table analysis

Reads CSV/TSV (UTF-8/UTF-16/GB18030 auto-detect, delimiters `, ; tab |`,
decimal comma) or a SQLite table (`mode=ro`, `PRAGMA query_only=ON`; input
sha256 unchanged). Steps: (1) profile; (2) auditable cleaning - exact
duplicates removed with row indices, missing/non-numeric flagged and **never
imputed**, optional exact unit conversion; (3) statistics - grouped `n, mean,
sd, median, min, max, IQR` (empty numeric groups yield empty cells, never a
crash), Welch t / Welch ANOVA (exact `stats::oneway.test` formula), Pearson
correlation, `--target` Householder-QR OLS; (4) optional chart; (5) independent
re-computation from the written `clean.csv` - any mismatch forces `failed`.
Group and value columns follow the same task-text priority as mode A. A column
whose unique values nearly equal its row count is an ID-like column and is
never auto-picked as the group column (the exclusion is stated in
`limitations`); if the task text asks for grouping but no usable group column
remains, the run stops with `needs_config` instead of producing meaningless
per-row `n=1` groups.

## Outputs and contract

Default files: `clean.csv`, `summary.csv`, `audit.json`, `report.md`,
`figure.png`, `pipeline.py` (copied), `run.json`, plus `result.json` and
(`sqlite input`) `sqlite_queries.sql` + `input_snapshot.sqlite`.
`output_contract` may rename any path (string or `{"type": "path", "value":
"evidence/x.csv"}`; subdirectories work) using the canonical keys
`cleaned/summary/report/chart/audit/code/log` or common aliases (`clean`,
`clean_table`, `summary_table`, `stats`, `report_md`, `report_doc`, `figure`,
`plot`, `figure_png`, `audit_json`, `evidence`, `row_audit`, `script`,
`replay_script`, `run_log`, `execution_log`, ...). Raw contract key names are
mirrored at the top level of `result.json`; keys mapping to no role are
**never silently ignored** (`null` plus `warnings`/`limitations`). A custom
success word: `{"status": {"value": "complete"}}` or `success_status`.
`result.json` lists a contract path **only when that file was really written**
(otherwise `null`) and always carries `case_id`, `status`, `limitations` and
`inputs` (file + sha256). Core outputs are byte-identical across re-runs;
timestamps live only in `run.json`. `report.md` carries a one-line
environment summary (Python version, matplotlib availability) and `audit.json`
records the `clean.csv` format: the analysis column is normalized to
dot-decimal, all other columns keep their original cell text verbatim.

## Status, exit codes and failure boundaries

- `ok` (or custom word, exit 0): tables, audit, report, chart and all checks pass.
- `partial` (exit 0): everything except the chart, or no usable rows; reason in `limitations`.
- `needs_config` (exit 2): ambiguous schema, missing source unit with a
  requested target unit, dimension mismatch, too many tables/files, or
  near-tied candidate group/value columns; a `config_template.json` with real
  table/column/sample values is written.
- `failed` (exit 1): unreadable/missing/corrupt input, **empty tables** (CSV
  with no data rows or 0-row SQLite table), bad configured names, or a failed
  re-computation/no-null check. An invalid or unreadable `case.json` (or
  `--config`) degrades to an empty case with the parse error recorded and
  still lands here with a valid `result.json`. Any unexpected internal error
  is caught and also lands here. A valid `result.json` with
  `errors`/`limitations` is always kept; unwritten contract paths stay `null`;
  nothing is faked. Missing configured columns report
  `configured group/value column not found: X (available: ...)`.

## Minimal example (illustrative output, not a formal case result)

`python pipeline.py --case case.json --out out` then yields, for a two-table
input with `uA -> mA`:

```csv
clean.csv: specimen_id,reactor,mA          summary.csv: reactor,n,mean,sd
S-01,R1,10.00000000                        R1,3,25.00000000,5.000000000
```

```json
{"case_id": "example", "status": "partial", "chart": null, "cleaned": "clean.csv",
 "summary": "summary.csv", "limitations": ["No chart: matplotlib not installed..."]}
```

## Boundaries

One SQLite database (two tables for mode A) or one table file per run; 1:1 key
alignment (repeated measurements are excluded or averaged, never many-to-many);
descriptive statistics plus Welch/correlation/OLS reports. Not for imputation,
weighting, mixed/hierarchical models or causal inference - state that instead
of forcing it. Missing values are never replaced.
