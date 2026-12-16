---
name: d2-stat-analysis
description: Auditable statistical analysis for scientific tables - two-group comparisons (t, Mann-Whitney, Wilcoxon), read-only SQLite extraction, one-way Welch ANOVA with multiplicity correction, and OLS regression with HC3 and residual diagnostics; one unified stat_run.py entry routes automatically. Pure Python 3.9+ standard library, no network, deterministic byte-identical reruns, honest failed/partial statuses.
---

# D2 · Auditable statistical analysis

## Decision table (shortest path first)

| Data / design | Entry point | Primary output |
|---|---|---|
| Any of the below, unsure which | `stat_run.py --design auto` | routes and runs the right module |
| Two groups, paired wide table | `stat_run.py --design auto` (2 numeric columns, no group) | paired t / Wilcoxon, effect, CI |
| Two independent groups | `analyze.py --design independent --arm group --value value --unit specimen` (`--group` is an exact alias of `--arm`) | Welch t (default) / Student / Mann-Whitney / permutation |
| Three or more independent groups | `welch_anova.py` | Welch ANOVA + pairwise Welch t + Holm/BH/Bonferroni |
| Continuous outcome, continuous predictors | `regression.py` | OLS (QR), HC3, VIF, BP, DW, Cook's D, SVG |
| SQLite inspection/extraction (read-only) | `sqlite_extract.py` | `data.csv` + read-only audit |

Shortest path for a new table (auto routing):

```
python -B stat_run.py --input data.csv --case case.json --out out
```

Shortest paths for a known design (`--group` and `--arm` are the same option;
abbreviations are disabled so `--group` never collides with `--group-a/--group-b`):

```
python -B analyze.py --input data.csv --case case.json --design independent \
  --arm group --value value --unit specimen --out out
```

SQLite is a two-step pipeline: extract read-only, then analyze the CSV:

```
python -B sqlite_extract.py --input results.db --table 测定结果 --out extract
python -B analyze.py --input extract/data.csv --case case.json \
  --design independent --arm 组别 --value 活性 --out out
```

## Common conventions (all five modules)

- Python 3.9+ standard library only; no network; `sys.dont_write_bytecode = True` in every
  script, so a read-only skill directory is never polluted with `__pycache__`.
- `--input` accepts CSV/TSV/semicolon/pipe text (UTF-8/BOM, UTF-16 BOM, GB18030, Latin-1;
  decimal comma `10,5` parses; binary NUL input is rejected — UTF-16 BOM files decode first,
  then the decoded text is screened) or a SQLite file with `--table` and `--where`.
- `--case case.json` supplies `case_id` and optional `output_contract`. Values may be plain
  strings (`{"analysis": "t.json"}`) or objects (`{"analysis": {"value": "t.json"}}`);
  aliases are honoured (`anova`→`analysis`, `markdown`→`report`, `figure`→`plots`);
  unrecognized keys warn, never silently drop; paths stay inside `--out`.
- Every module writes `result.json` with `case_id`, `status` (`ok`/`partial`/`failed`),
  `warnings`, `limitations`, artifact paths, input SHA-256, and its own script source so
  numbers are re-derivable. **Hard failures (exit 2) still write `result.json` first** with
  the error and unproduced contract path keys set to `null`.
- Cleaning: missing tokens (`NA`, `NaN`, `null`, `n/a`, `.`, empty) and non-numeric values are
  excluded complete-case, never imputed; every data row is audited with 1-based `row`, `action`
  (`duplicate` / `incomplete` / `conflict` / `aggregated`) and `reason` in `audit.json` and
  `sorted_audit.csv`.
- Unit cleaning (identical in both grouped modules): cross-group unit conflicts are excluded;
  exact unit/group/value duplicates keep the first row; within-group repeats with distinct
  values are averaged to the unit mean (loud warning on large spread) or excluded with
  `--unit-conflict exclude`.
- `--unit` names the *experimental-unit identifier column* (e.g. `specimen`) used for
  duplicate/conflict/aggregation logic — never printed as a physical unit. The physical unit
  comes from `--expected-unit` > `case.json` `measurement_unit`/`value_unit`/`outcome_unit`
  > legacy `case.json["unit"]` (if not the `--unit` column name) > `task.md` (`单位 mg/L`).
  On collision/conflict the report says `measurement unit not specified` and `unit_source`
  records the route.
- Outputs contain no wall-clock timestamps; reruns are byte-identical. Reports are in English
  throughout; JSON keeps full precision, Markdown prints >= 10 significant digits.

## Minimal example (illustrative output only, not a formal case result)

`sample.csv`:

```csv
specimen,group,value
S1,A,10.1
S2,A,10.4
S3,B,12.2
S4,B,12.5
S5,C,14.3
S6,C,14.7
```

`case.json` (valid JSON, `json.loads` parses it):

```json
{"case_id": "demo", "measurement_unit": "MPa",
 "output_contract": {"analysis": "anova.json", "report": "report.md"}}
```

```
python -B welch_anova.py --input sample.csv --case case.json \
  --group group --value value --unit specimen --out out
```

Abridged `out/result.json` (illustrative): `{"case_id": "demo", "status": "ok",
"script_version": "2.1.0", "analysis": "anova.json", "report": "report.md",
"warnings": [], "inputs": {"sha256": "<input sha256>"}}`

Abridged `out/anova.json` (numbers illustrative only): `{"case_id": "demo", "n_total": 6,
"F": 52.71, "df1": 2, "df2": 2.9, "p": 0.00531, "unit": "MPa", "pairwise":
[{"comparison": "B vs A", "p": 0.01, "adjusted_p": 0.03, "cohens_d": 4.2}]}`

## Module notes

- `analyze.py` — paired (`--pair base:comp`, difference = comparison - baseline) or independent
  (`--design independent`, difference = group_b - group_a); `--test welch|student|permutation|
  mannwhitney|wilcoxon`; the paired `test` field reports the used method (`paired_t`/`wilcoxon`).
  Effect sizes: Cohen d/Hedges g (independent t-tests), Cohen dz (paired; null with a
  `partial` status when the difference SD is degenerate), rank-biserial r_rb + CLES +
  Hodges-Lehmann shift and CI (Mann-Whitney), matched-pairs r_rb + HL pseudomedian and CI
  (Wilcoxon). Cleaning follows the shared unit policy (paired mode excludes ids with
  conflicting pairs); outputs descriptives, Shapiro-Wilk, Levene, `group_plot.svg`.
- `welch_anova.py` — Welch (1951) F with w_i = n_i/s_i^2, Welch-Satterthwaite df2; pairwise
  two-sided Welch t with raw and adjusted p (`--correction holm|bh|bonferroni|none`), pointwise
  CIs, Cohen d/Hedges g in the report table; `--kruskal` adds a tie-corrected Kruskal-Wallis
  check; Brown-Forsythe and per-group Shapiro-Wilk; eta^2/omega^2; `group_plot.svg`. <3 groups
  or a zero-variance group yields `partial` with null F/p; Games-Howell is not implemented.
- `regression.py` — Householder-QR OLS with intercept; classical SE/t/p/CI plus HC3 sandwich
  sensitivity; R^2, adjusted R^2, overall F, RMSE; standardized beta; Pearson/Spearman summary;
  VIF, Breusch-Pagan LM, Durbin-Watson (with `--order-by`, no p), leverage, studentized
  residuals, Cook's D flagged but never auto-deleted; two-panel SVG; per-row `residuals.csv`.
  `--y` (or a vocabulary outcome name) is required: with several numeric columns the outcome is
  a semantic choice, so the script asks instead of guessing.
- `sqlite_extract.py` — read-only via URI `mode=ro` + `PRAGMA query_only=ON` + authorizer
  (only SELECT/READ/FUNCTION/RECURSIVE; writes, DDL, `load_extension` denied) + SHA-256 before
  and after. `--table/--columns/--where/--order-by/--limit` accept legal non-ASCII (e.g. Chinese)
  identifiers (schema-validated, quote-escaped; only empty/NUL/control names rejected), or one
  `SELECT`/`WITH` via `--sql` + named `--sql-params`. NULL -> empty cell, BLOB -> base64.
  Missing/corrupt input exits 2 with a failed `result.json`, never a traceback; a query
  returning 0 rows yields `status: partial` with an explicit empty-result warning.
- `stat_run.py` — `--design auto` sniffs the input (SQLite -> extract; group column with 2
  groups -> independent; >=3 groups -> anova; 2 numeric columns and no group -> paired;
  otherwise -> regression). The group count scans **every** data row, so an export sorted
  by group routes correctly. A header-only/empty table fails with "no usable data rows in
  input table"; a single detected group fails with "only a single group detected; at least
  2 groups are required for group comparison" (both exit 2 with a failed `result.json`).
  Column roles are matched by English vocabulary first; when it
  misses (`ck_activity`, fully Chinese headers) a **structural content fallback** picks
  value/group/unit from the data and forwards them, recording
  `column_inference: "structural_fallback"` in `plan.json` and `limitations`.

## Interpretation and boundaries

- State direction, magnitude (in the physical unit if known), CI, statistic, df, p, alpha,
  effect size and correction. A CI is for a mean/difference/coefficient, not individuals; a CI
  crossing 0 is not proof of equivalence; non-significance is not proof of no effect.
- Diagnostics are screening aids; scripts never silently switch methods. Partial/failed
  outputs say why a statistic is null; degenerate inputs never fabricate numbers.
- Scope: one-way between-subjects designs and linear OLS only — no repeated measures, factorial,
  mixed/weighted models, automatic transformations, or causal claims. Shapiro-Wilk supports
  3 <= n <= 5000. Mann-Whitney uses the exact null distribution for tie-free na, nb <= 25
  (integer lattice-path DP) and otherwise a tie-corrected, continuity-corrected normal
  approximation; Wilcoxon is exact for tie-free n <= 25. The `mode` field in JSON always
  records which branch ran.
- Figures: group designs write `group_plot.svg` (scatter + mean marker + 95% CI of the mean,
  n/unit labelled); regression writes its two-panel SVG; never draw an uncomputed contrast.
