# D2 · Statistical analysis and interpretation — submission notes

Deliverable: this `skill/` directory. Entry point `SKILL.md`; five executable modules, all
Python 3.9+ standard library only: `stat_run.py` (unified auto-routing entry), `analyze.py`
(two-group), `welch_anova.py` (>=3 groups), `regression.py` (OLS + diagnostics),
`sqlite_extract.py` (read-only extraction), sharing one core library `d2_common.py`. No
third-party packages, no network, no absolute paths, no runtime writes inside the skill tree
(`sys.dont_write_bytecode = True` in every script), deterministic byte-identical reruns.

## 好任务（Why this task matters）

Real research tables arrive with missing values, duplicate records, per-unit repeats and
conflicts, unclear units and SQLite exports; the questions are concrete (two groups? three
groups? a dose-response slope?) and the answers must carry effect sizes, intervals, assumption
checks and an honest scope. Generic one-off scripts routinely mis-handle Welch-Satterthwaite
df, multiplicity correction, HC3, Cook's distance or read-only database guarantees. This skill
turns that whole chain into one auditable command per design.

## 好作品（How to use it）

Pick from the decision table in `SKILL.md`, or let the router decide:

```
python -B stat_run.py --input data.csv --case case.json --out out
python -B analyze.py --input paired.csv --out out --pair dry:wet --expected-unit MPa
python -B analyze.py --input long.csv --out out --design independent --arm group \
  --value value --unit specimen --test mannwhitney
python -B welch_anova.py --input three_groups.csv --out out --unit specimen --kruskal
python -B regression.py --input data.csv --out out --y outcome --x x1,x2 --order-by run
python -B sqlite_extract.py --input trial.sqlite --out out --table obs --where '{"batch":1}'
python -B sqlite_extract.py --input trial.sqlite --out out --table 测定结果 --columns 编号,组别,活性
```

Every run writes `result.json` (`case_id`, `status`, warnings, limitations, artifact paths,
input SHA-256), the analysis JSON, a Markdown report, row-level audit files and a copy of the
running script. `output_contract` accepts string or object values with common key aliases;
unrecognized keys warn instead of silently dropping. Hard failures (exit 2) still write a
failed `result.json` with all unproduced contract keys null. The `--unit` experimental-unit
column and the physical measurement unit are never conflated (ambiguity yields the neutral
phrase `measurement unit not specified` plus a warning and `unit_source`).

Auto-routing is vocabulary-first with a structural content fallback: when headers are
unfamiliar (`ck_activity`) or fully non-English, value/group/unit columns are sniffed from the
data content and forwarded, so the first single command routes without a failed retry;
`plan.json` records `column_inference: "structural_fallback"`. Grouped designs also write a
deterministic pure-stdlib `group_plot.svg` (scatter + mean marker + 95% CI of the mean).
Within-group repeat conflicts follow one documented policy in both grouped modules
(average to the unit mean with a loud warning, or `--unit-conflict exclude`); UTF-16 BOM
tables and legal non-ASCII SQLite identifiers parse directly. Nonparametric paths are not
p-only: Mann-Whitney adds rank-biserial r_rb, CLES and a Hodges-Lehmann shift with CI,
Wilcoxon adds matched-pairs r_rb and the HL pseudomedian with CI; a paired design whose
differences have degenerate variance reports `partial` with null t/dz instead of a 1e15
artifact; a 0-row SQLite query reports `partial` with an explicit warning.

## 好效果（Verified effect）

All numeric results (Welch ANOVA F/df2/p, pairwise Welch t, Holm/BH/Bonferroni adjustments,
Mann-Whitney exact p for tie-free na, nb <= 25, Wilcoxon, Hodges-Lehmann estimates and CIs,
OLS coefficients/SE/HC3, Breusch-Pagan, VIF, correlation) were recomputed independently with
SciPy/NumPy in an isolated Linux directory and agree to <= 1e-12 (Shapiro-Wilk, a published
Royston AS R95 approximation, agrees with SciPy's C port to ~1.5e-10 on W). Reruns are
byte-identical; the skill tree is read-only-verified by SHA-256
before and after the full regression suite; adversarial inputs (missing files, corrupt
databases, write/DDL/load_extension injection attempts, two-group and zero-variance degenerate
data) all exit cleanly with honest `failed`/`partial` result.json files. These are local offline
verification logs, not platform scores. Boundaries: one-way between-subjects designs and linear
OLS only; Games-Howell, repeated measures, factorial and mixed models are out of scope and
stated as such.
