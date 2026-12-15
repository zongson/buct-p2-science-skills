---
name: d2-stat-analysis
description: Auditable statistical analysis for scientific tables - paired or independent two-group comparisons, read-only SQLite extraction, one-way Welch ANOVA for three or more independent groups with multiplicity correction, and continuous-predictor OLS regression with residual diagnostics. Covers missing/duplicate/conflict handling, effect sizes, confidence intervals, assumption checks, and plain-language limits.
---

# D2 · Auditable statistical analysis (two-group, Welch ANOVA, regression, SQLite)

Choose the script from the design before analysing:

| Design / need | Entry point | Primary output |
|---|---|---|
| Two groups, paired wide table or independent long table | `analyze.py` | paired or Welch t test, effect size, CI, diagnostics |
| Inspect/extract SQLite read-only (filter, columns, JOIN/aggregate SQL) | `sqlite_extract.py` | `data.csv` + extraction metadata |
| Three or more independent groups, one outcome | `welch_anova.py` | Welch ANOVA + pairwise Welch t + multiplicity correction |
| Continuous outcome with one or more continuous predictors | `regression.py` | OLS coefficients, classical/HC3 inference, residual diagnostics |

All four scripts use Python 3.9+ standard library only, make no network calls, and
must not write inside this skill directory at runtime. Pass options on the command
line; write outputs to `--out`. Inputs are never modified.

## Common CLI and input conventions

- `--input` accepts CSV/TSV/semicolon/pipe files (UTF-8/BOM, GB18030, Latin-1;
  decimal comma values such as `10,5` parse) or a directory containing one data
  file and optional `case.json`. `analyze.py`, `welch_anova.py`, and `regression.py`
  also accept a SQLite file with `--table` and optional `--where '{"batch":1}'`
  (equality, null, or JSON list -> `IN`).
- All scripts accept `--case case.json`, honor safe relative `output_contract`
  paths (no absolute paths, no `..`), copy the running script to the contract
  `script` path, and write a `result.json` wrapper with `case_id`, `status`,
  `warnings`, `limitations`, relative artifact paths and input SHA-256.
- Missing tokens: empty, `NA`, `NaN`, `null`, `none`, `n/a`, `missing`, `.`.
  Missing or non-numeric required values are excluded complete-case, never
  imputed; every data row is audited with 1-based `row`, `action`, and `reason`.
- `status`: `ok` when the primary result is computed (warnings/limitations may
  remain); `partial` when data are degenerate/insufficient but an honest report
  is written; `failed` exits 2 on unusable input.
- Canonical JSON keeps full precision; Markdown reports print at least 10
  significant digits and never contain machine-specific absolute paths.
- **Two different "units", never merged.** `--unit` names the *experimental-unit
  identifier column* (e.g. `specimen`, `subject_id`), used for duplicate,
  conflict and averaging logic. The *physical measurement unit* (e.g. `MPa`) is
  taken from `--expected-unit`, or from a `case.json` key
  `measurement_unit`/`value_unit`/`outcome_unit` (legacy key `unit` is honoured
  only when its value is not the `--unit` column name), or from `task.md`
  (e.g. `单位 mg/L`). If `case.json` carries `{"unit": "specimen"}` while
  `--unit specimen` is passed, the value is treated as a column name, an
  ambiguity warning is recorded, and reports use the neutral phrase
  `measurement unit not specified` — the column name is never printed as a
  physical unit. `unit_source` in the JSON records which route won.
- If no measurement unit is supplied/derived, limitations state that the unit is
  unknown and report text omits a unit symbol.

## Minimal call example (illustrative output only)

Three-group CSV, `sample.csv` (6 data rows, three groups; `specimen` is the
experimental-unit column, not a physical unit):

```csv
specimen,group,value
S1,A,10.1
S2,A,10.4
S3,B,12.2
S4,B,12.5
S5,C,14.3
S6,C,14.7
```

`/input/case.json`:

```json
{"case_id": "demo", "measurement_unit": "MPa",
 "output_contract": {"analysis": "anova.json", "report": "report.md"}}
```

Call:

```
python -B /skills/weekly-skill/welch_anova.py --input /input/sample.csv \
  --case /input/case.json --group group --value value --unit specimen \
  --out /app/output
```

**Illustrative output (not a formal case result).** `result.json` (abridged):

```json
{"case_id": "demo", "status": "ok", "analysis": "anova.json",
 "report": "report.md", "script_version": "1.0.0",
 "warnings": [], "inputs": {"sha256": "<input sha256>"}}
```

`anova.json` (abridged, numbers only illustrative):

```json
{"case_id": "demo", "status": "ok", "design": "one-way independent groups (Welch ANOVA)",
 "unit": "MPa", "unit_source": "case.json:measurement_unit",
 "unit_column": "specimen", "group_column": "group", "value_column": "value",
 "n_total": 6, "F": 52.71, "df1": 2, "df2": 2.9, "p": 0.00531}
```

The unit symbol `MPa` appears because `case.json` supplies
`measurement_unit`; the `--unit specimen` column name is used only for
duplicate/conflict logic.

## 1. Two-group comparisons — `analyze.py` (preserved interface)

Paired wide table (baseline column first, comparison second, direction
`comparison - baseline`):

```
python analyze.py --input <data.csv> --case <case.json> --out <out> --pair dry:wet --expected-unit MPa
```

Independent long table (direction B - A):

```
python analyze.py --input <data.csv> --case <case.json> --out <out> --design independent --expected-unit MPa
```

- Overrides: `--unit/--arm/--value`, `--baseline-col/--comparison-col`,
  `--group-a/--group-b`, `--test welch|student|permutation`, `--alpha`,
  `--ci-level`, `--n-perm`, `--seed`, `--task`.
- Paired cleaning: exact `(id, baseline, comparison)` duplicates removed keeping
  the first; missing either value -> `incomplete`; one id with distinct pairs ->
  all rows for that id `conflict` and excluded (never averaged); missing id ->
  `excluded`.
- Paired statistics: paired t test on `comparison - baseline`, n pairs, mean
  difference, sample SD of differences, SE, df=n-1, t, two-sided p, t CI, Cohen
  dz, Shapiro-Wilk/skew/kurtosis/Tukey outlier diagnostics.
- Independent cleaning: exact unit/arm/value duplicates removed; missing ->
  `incomplete`; same unit in multiple arms excluded; repeated distinct values
  for one unit/arm averaged and flagged.
- Independent statistics: per-group descriptives, Shapiro-Wilk and
  median-centered Levene diagnostics; Welch t default (`student` optional;
  `permutation` sensitivity check), mean difference, CI, Cohen d and Hedges g.
  Zero-variance degenerate cases return null t/p with a reason, never divide by
  zero.
- Outputs: `result.json`, `analysis.json`, `report.md`, `audit.json`,
  `plan.json`, `sorted_audit.csv`, and copied script.

## 2. SQLite read-only extraction — `sqlite_extract.py`

```
python sqlite_extract.py --input trial.sqlite --table obs --columns id,group,score \
  --where '{"batch":"B1"}' --order-by id:asc --limit 500 --out out
python sqlite_extract.py --input trial.sqlite \
  --sql "SELECT group, AVG(score) AS mean_score FROM obs WHERE batch = :b GROUP BY group" \
  --sql-params '{"b":"B1"}' --out out
```

- `--table` accepts a table or view; `--columns` selects/reorders columns;
  `--where` supports equality, null, or JSON list (`IN`); `--order-by` accepts
  `col[:asc|desc]`; `--limit` is a positive integer; `--max-rows` guards memory.
- `--sql` accepts one `SELECT`/`WITH ... SELECT` statement with optional named
  `--sql-params` JSON scalar values. Writes/DDL are rejected before execution and
  by SQLite itself.
- Read-only guarantees: URI `mode=ro`, `PRAGMA query_only=ON`, and an authorizer
  permitting only `SELECT`/`READ`/`FUNCTION`/`RECURSIVE` actions (and denying
  dangerous functions such as `load_extension`). The database SHA-256 is
  recorded before/after and must match; sidecar changes are reported.
- Outputs: `result.json`, `extraction.json` (schema, selection, executed SQL,
  row/column metadata, NULL/BLOB/non-finite counts, read-only audit),
  `data.csv` (UTF-8; NULL -> empty cell; BLOB -> base64), `report.md`, copied
  script. `analysis` path defaults to `extraction.json`, and `data` to `data.csv`.
- CSV text is ready for `analyze.py`, `welch_anova.py`, or `regression.py`.
  Without `--order-by`, table row order is not guaranteed. Use `--sql` for joins
  or aggregations; NULL/BLOB transport limits are stated in the report.

## 3. Three or more groups — `welch_anova.py`

```
python welch_anova.py --input three_groups.csv --group group --value outcome \
  --unit specimen --correction holm --out out
python welch_anova.py --input trial.sqlite --table observations \
  --where '{"batch":1}' --group arm --value score --correction bh --out out
```

- One-way independent-groups Welch (1951) ANOVA with
  `w_i = n_i / s_i^2`, Welch-Satterthwaite `df2`, and p from the F survival
  function via regularized incomplete beta. Requires >=3 groups with n>=2; if
  fewer remain, outputs `partial` with null F/p and points to `analyze.py`.
- Cleaning: missing/non-numeric rows excluded and audited. With `--unit`:
  exact unit/group/value duplicates removed; a unit in multiple groups has all
  unique rows `conflict` excluded; repeated distinct values within a unit/group
  are averaged to one unit observation and flagged. Without `--unit`, identical
  rows are retained (could be genuine) and counted in a warning.
- Descriptives per group: n, mean, SD, SE, mean CI, median, min/max, quartiles,
  skewness/excess kurtosis, Tukey 1.5*IQR outlier count (outliers retained).
- Diagnostics: Shapiro-Wilk per group (Royston 1995), Brown-Forsythe
  median-centered Levene test across groups, small-n/zero-variance warnings.
  Diagnostics are descriptive aids and do not silently switch the method.
- Omnibus effect sizes: descriptive classical-SS `eta_squared` and
  `omega_squared` (clearly labelled; Welch F itself does not partition these SS).
- Post-hoc: all pairwise two-sided Welch t tests, direction `group_b - group_a`
  in listed order, with raw p, selected adjusted p, pointwise CI, Bonferroni
  simultaneous CI, Cohen d and Hedges g.
- `--correction holm` (default, FWER step-down), `bh` (Benjamini-Hochberg FDR),
  `bonferroni`, or `none`. `--groups A,B,C` sets order and can restrict the
  analysable subset (excluded groups are documented). `--alpha`, `--ci-level`
  configurable.
- Boundary: Games-Howell studentized-range p-values are not implemented; use
  pairwise Welch t with a stated correction (default Holm). One-way
  between-subjects only; repeated measures, factorial designs, weighted
  observations are outside scope.
- Outputs: `result.json`, `anova.json` (also root-level `F`, `df1`, `df2`, `p`,
  `n_total`), `audit.json`, `plan.json`, `report.md`, `sorted_audit.csv`, copied
  script.

## 4. Continuous regression and residual diagnostics — `regression.py`

```
python regression.py --input data.csv --y outcome --x x1,x2 --unit id \
  --order-by run --out out
python regression.py --input trial.sqlite --table obs --where '{"batch":1}' \
  --y y --x x1,x2 --out out
```

- OLS with intercept on continuous numeric predictors using Householder QR
  (not normal-equation inversion). `--x` accepts comma-separated or repeated
  values; if omitted, numeric non-unit columns are auto-selected with a
  limitation. `--y` detects common names if omitted. Requires
  n > parameters (intercept + predictors) and full-rank design; constant,
  duplicate, or collinear predictors exit 2 with a clear message.
- Cleaning: complete-case rows only; missing -> `incomplete`, non-numeric ->
  `excluded`. With `--unit`, exact unit + all model values duplicates removed.
  Repeated units with distinct rows are retained but explicitly warned as a
  violation risk for independent-observation OLS. `--order-by` sorts residuals
  for Durbin-Watson; otherwise retained input order is used and flagged as a
  limitation.
- Outputs coefficients (estimate, classical SE, t, two-sided p, t CI,
  standardized beta) and HC3 sandwich SE/t/p/CI as a heteroscedasticity-robust
  sensitivity check. Overall fit: R², adjusted R², overall F(p, df_resid), p,
  SST/SSR/SSE, RMSE and residual standard error.
- Residual diagnostics: residual summary (mean/SD/median/min/max/skew/kurtosis),
  Shapiro-Wilk, Breusch-Pagan LM test (`n*R_aux^2`, chi-square df=p),
  Durbin-Watson (no p-value; interpret only if order is meaningful), VIF per
  predictor (`1/(1-R_j^2)`), leverage, internally studentized residuals,
  Cook's distance with screening thresholds (`2p/n`, `4/n`, `|r|>2`). Flagged
  observations are retained, never auto-deleted.
- Degenerate fits: constant outcome -> `partial` with null R²/F/p; numerically
  zero residual SSE (perfect fit) -> `partial` with R²=1, zero SE and null
  test statistics; no division by zero.
- Boundary: linear OLS in continuous predictors with intercept; no automatic
  interactions/transformations, no weighted/GLS/mixed model, no causal claims.
  Diagnostics are screening tools; HC3 is a sensitivity check, not a replacement
  point estimate.
- Outputs: `result.json`, `regression.json` (also root-level `n`, `r_squared`,
  `adj_r_squared`, `f`, `df1`, `df2`, `p`, `rmse`, `residual_sd`), `audit.json`,
  `plan.json`, `residuals.csv` (row, source_row, unit if any, y, fitted,
  residual, standardized residual, leverage, Cook's D, flags),
  `residual_plots.svg` (valid XML/SVG: residual-vs-fitted and normal Q-Q),
  `report.md`, copied script.

## Chart selection and presentation

Match the figure to the design; do not draw a test the script did not run.

- **Two groups (paired or independent, `analyze.py`)** — a scatter of the paired
  values or a dot/box plot per group, plus the **mean difference with its CI**
  as the primary visual. Error bars are CIs of means/differences, not individual
  ranges; label them.
- **Three or more independent groups (`welch_anova.py`)** — grouped scatter or
  box plot of the raw observations with a group-mean ± SD (or CI) overlay, so
  spread and n are visible next to the ANOVA and pairwise results.
- **Continuous regression (`regression.py`)** — the script already emits a
  two-panel diagnostic SVG, `residual_plots.svg` (residual-vs-fitted and normal
  Q-Q), as valid XML; report the effect size and intervals alongside it.
- **Out of scope** — the non-regression paths never draw significance-star
  brackets, "significance" heat maps, or any figure implying a contrast that was
  not computed. When a plot is not produced by the script, present the numbers
  and the CI in a table rather than inventing a figure.
- Every figure caption should state the statistic shown, the interval type and
  level, the group counts, and the physical measurement unit when it is known.

## Interpretation rules

- State direction, magnitude in the measured unit (if known), interval, test
  statistic, df, p, alpha, effect size, and multiplicity correction where
  applicable. Explicitly distinguish statistical significance from practical
  importance.
- A CI is for a mean/mean difference/coefficient, not individual values; a CI
  including 0 does not prove equality or equivalence. Non-significance is not
  proof of no effect.
- Report warnings and limitations from diagnostics; do not claim a test proves
  assumptions. For partial/degenerate outputs, state why the primary statistic
  is null.
- Preserve raw values, cleaning actions, scripts, input hashes, and output
  paths so another analyst can reproduce every number with the same command.
