---
name: d4-sqlite-lab-alignment
description: Align a SQLite measurement table with a lookup table (key mapping, exact-duplicate removal, key uniqueness, one-to-one inner join without many-to-many expansion), convert units (e.g. A to mA), compute per-group n/mean/sample SD, draw mean +/- sample SD PNG, and write clean/summary CSV, audit/SQL/report/run evidence.
---

# D4 · SQLite lab alignment and group statistics

Use when a SQLite database has a measurement table and a lookup table mapping
specimen/token keys to groups (e.g. oven/lot/batch), and the task asks for
deduplicated one-to-one joining, unit conversion, per-group n/mean/sample SD, a
PNG and auditable evidence. **Do not modify any file inside this skill directory
while running**; the pipeline copies itself to the contract code path.

## Shortest successful path

```
python pipeline.py --case <input_dir>/case.json --out <output_dir>
```

## Dependencies and pre-flight environment check

1. Read `environment/resources.yaml` first to confirm which libraries the runtime
   already ships before assuming anything is importable.
2. Core analysis (reading SQLite, exact-duplicate removal, key uniqueness, the
   1:1 inner join, `Decimal` unit conversion, per-group n / mean / sample SD,
   `clean.csv`, `summary.csv`, `audit.json`, `report.md`, `run.json`,
   `sqlite_queries.sql` and the copied script) uses only the Python 3.9+ standard
   library — no third-party database, statistics or numeric packages.
3. `matplotlib>=3.5` (`pip install "matplotlib>=3.5"`) is required only to draw
   `figure.png`. It is imported lazily, so a machine without it still runs the
   whole analysis and writes every table and audit artefact. In that case the
   pipeline degrades honestly: `figure` is `null`, the reason and install command
   are appended to `limitations`, and `result.json` reports `status: "partial"`
   instead of `ok`. Installing the library and re-running restores `status: "ok"`
   and the PNG with no other change to the numbers.

If `--case` is omitted, `--input <input_dir>` or `--db <file.sqlite>` also works
(auto-discovers `case.json`, the single `.sqlite/.db` file and `task.md`).
The pipeline auto-detects the two tables (overlapping key values plus table-name,
numeric-column and group-column cues disambiguate orientation even when a numeric
lookup column precedes the measurement table alphabetically), the overlapping key
columns (e.g. `readings.token` ↔ `routing.tag`), the numeric value column (e.g.
`ampere` or `current_A`), the group column (e.g. `oven`), the source unit from the
value column name (`ampere` → A), and the target unit from the task text
(`换算为 mA` → mA). Group order is natural numeric order when labels are numeric
(e.g. `1,2,10`). When names are unusual, pass `--config cfg.json` with any of:
`main_table, lookup_table, key, lookup_key, value, lot, source_unit, target_unit,
conversion_factor, clean_columns, summary_columns, value_label, lot_order`.
Python 3.9+ (standard library only for the analysis; `matplotlib>=3.5` optional
for the PNG); no network, no input modification.

Verify `result.json` has a `status`, a `limitations` array and contract paths;
then use `clean.csv`, `summary.csv`, `figure.png`, `audit.json`, `run.json`.
`status: "ok"` means the figure was drawn and every check passed;
`status: "partial"` means tables and audit are complete but something (usually a
missing `matplotlib`) prevented the figure or a recomputation.

## Workorder translation (defaults already match)

| Workorder phrase | Pipeline behaviour |
|-|-|
| `readings` ↔ `routing`, `token` ↔ `tag`, group `oven` | schema auto-detected by overlapping key values and numeric/group columns; audit records `schema` |
| remove exact duplicate rows in both tables, verify keys unique | each table deduplicated with actual SQL `SELECT DISTINCT *`; raw vs unique counts recorded; duplicate groups listed with rowids; after distinct, key conflicts are detected and ambiguous keys excluded (never many-to-many) |
| no many-to-many expansion | inner join on deduplicated tables is 1:1; join SQL uses CTEs `main_unique`/`lookup_unique` with `SELECT DISTINCT *`; `joined` is inner-join rows before missing exclusion |
| missing current not imputed, clean only valid matched values | `missing` counts joined rows with null/empty value; non-numeric values go to `type_errors`; both excluded from `clean.csv` and summary, no imputation |
| convert to mA | `ampere` inferred as A, target `mA` parsed from task, factor 1000 via exact Decimal; `audit.unit_conversion` records source/target/factor |
| `clean.csv` columns `token,oven,mA` | header parsed from task (or config); only valid matched values, converted, sorted by oven/key; UTF-8, comma, decimal point, 10 significant digits |
| `summary.csv` columns `oven,n,mean,sd`, sample SD | header parsed from task (or config); groups sorted naturally (`1,2,10`); `sd` uses n-1, empty when n<2; values 10 significant digits |
| audit root fields | `readings_raw`, `routing_raw`, `readings_unique`, `routing_unique`, `joined`, `missing`, plus `sql` (actual join SQL text), `duplicates`, `key_checks`, `unit_conversion`, `checks`, `limitations`; table-derived field names follow actual table names |
| PNG mean + sample SD | bars = group mean, error bars = sample SD, orange dots = individual valid values, n labels, y-axis includes target unit and "error bar = sample SD (n-1)"; data mirrored in `audit.figure_data` |
| report lists ovens, unit, anomalies, source | `report.md` has data source (basename + sha256), unit section, results table, duplicates/missing/unmatched/conflicts, limitations, reproduce command |
| `run.json` execution log | start/finish UTC, elapsed seconds, Python/matplotlib versions, events, errors, output sizes |
| result contract | `case_id` copied verbatim, `status: "ok"` on success, `limitations` array, all contract relative paths (`report`, `chart`, `cleaned`, `summary`, `audit`, `code`, `log`); extra path aliases resolved when files exist |
| runnable Python code | script copied to contract `code` path (e.g. `pipeline.py`); `pipeline_config.json` and `sqlite_queries.sql` also written |

## Checks and status

- Recomputed from written `clean.csv`: group counts, mean/sample SD must match
  `summary.csv`; figure data must match summary; every check is listed in
  `audit.checks`.
- `status`: `ok` when clean/summary/figure/checks succeed (even with recorded
  anomalies); `partial` when the figure could not be drawn (for example
  `matplotlib` is absent), when no usable matched values remain, or when a
  recomputation fails; `failed` on unreadable DB/missing tables/columns (exit 1),
  still writing `result.json` with errors and limitations when possible.
- `report.md` additionally lists every excluded key and its reason (conflicting
  duplicate, unmatched, missing, non-numeric) in an "Excluded keys" table, and
  annotates groups with `n = 1` so their blank `sd` is not read as zero.
- Canonical outputs contain no absolute machine paths; extra evidence files are
  `sqlite_queries.sql`, `input_snapshot.sqlite`, `pipeline_config.json`.

## Minimal call example

The values below are **illustrative output (not a formal case result)**; they only
show the interface and the shape of the artefacts.

1. Two-table SQLite input (`lab.sqlite`):

   ```sql
   CREATE TABLE readings (token TEXT, ampere REAL);
   CREATE TABLE routing  (tag TEXT, oven TEXT);
   INSERT INTO readings VALUES ('t1', 0.010), ('t2', 0.020), ('t2', 0.020), ('t9', NULL);
   INSERT INTO routing  VALUES ('t1', 'R2'), ('t2', 'R2'), ('t9', 'R2');
   ```

2. `case.json` fragment (`output_contract` may rename any path):

   ```json
   {
     "case_id": "example-minimal",
     "output_contract": {
       "cleaned": {"type": "path", "value": "clean.csv"},
       "summary": {"type": "path", "value": "summary.csv"},
       "report":  {"type": "path", "value": "report.md"},
       "chart":   {"type": "path", "value": "figure.png"},
       "audit":   {"type": "path", "value": "audit.json"},
       "code":    {"type": "path", "value": "pipeline.py"},
       "log":     {"type": "path", "value": "run.json"}
     }
   }
   ```

3. Command (Harbor layout; the skill is installed at `/skills/weekly-skill`):

   ```
   python -B /skills/weekly-skill/pipeline.py --case /input/case.json --out /app/output
   ```

4. Illustrative outputs (marked as example only):

   `clean.csv`

   ```csv
   token,oven,mA
   t1,R2,10.00000000
   t2,R2,20.00000000
   ```

   `summary.csv`

   ```csv
   oven,n,mean,sd
   R2,2,15.00000000,7.071067812
   ```

   `result.json` (abridged)

   ```json
   {
     "case_id": "example-minimal",
     "status": "ok",
     "chart": "figure.png",
     "cleaned": "clean.csv",
     "summary": "summary.csv",
     "audit": "audit.json",
     "limitations": ["Values converted from A to mA (factor 1000); no magnitude-based reinterpretation."]
   }
   ```

   With `matplotlib` missing, the same run returns `"status": "partial"`,
   `"chart": null` and an install hint in `limitations`, while `clean.csv` and
   `summary.csv` stay identical.

## Boundaries

- Single SQLite database, one measurement table + one lookup table, key-to-group
  alignment, descriptive group statistics (n, mean, sample SD n-1). Not for
  multi-table model joins, hierarchical/mixed models, weighting, imputation,
  inference tests or confidence intervals; state that rather than forcing it.
- Key conflicts after dedup are excluded and reported, not silently resolved;
  missing values are never replaced by zero or a group mean.
