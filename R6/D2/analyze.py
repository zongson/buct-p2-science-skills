#!/usr/bin/env python3
"""Two-group comparison (paired or independent) with auditable cleaning."""
import sys

sys.dont_write_bytecode = True

import argparse
import random
from pathlib import Path

from d2_common import (VERSION, SkillFailure, clean_grouped, cohens_dz, describe,
                       effect_size, find_input, fmt, is_missing, levene_test, load_case,
                       mann_whitney, mean, mwu_effect, paired_t, parse_contract, read_input,
                       resolve_columns, resolve_unit, shapiro_wilk, student_t, to_float, us,
                       unit_phrase, welch_t, wilcoxon_effect, wilcoxon_signed_rank,
                       write_audit_files, write_failed_result, write_group_svg, write_json,
                       write_text)

SEED_DEFAULT = 20240101
DEFAULT_CONTRACT = {"analysis": "analysis.json", "report": "report.md",
                    "audit": "audit.json", "plots": "group_plot.svg", "script": "analyze.py"}

def permutation_test(a, b, n_perm, seed):
    obs = mean(b) - mean(a)
    pooled = list(a) + list(b)
    na = len(a)
    rng = random.Random(seed)
    n = len(pooled)
    ge = 0
    for _ in range(n_perm):
        idx = list(range(n))
        rng.shuffle(idx)
        d = mean([pooled[i] for i in idx[na:]]) - mean([pooled[i] for i in idx[:na]])
        if abs(d) >= abs(obs) - 1e-15:
            ge += 1
    return {"method": "Permutation test on difference in means (two-sided)",
            "diff_b_minus_a": obs, "n_permutations": n_perm, "perm_seed": seed,
            "p": (ge + 1.0) / (n_perm + 1.0)}

def clean_paired(header, body, id_col, base_col, comp_col):
    ii, bi, ci = header.index(id_col), header.index(base_col), header.index(comp_col)
    seen, audit = {}, []
    for row_no, row in enumerate(body, start=2):
        rid, b, c = row[ii].strip(), row[bi].strip(), row[ci].strip()
        if not rid or is_missing(b) or is_missing(c):
            audit.append({"row": row_no, "action": "incomplete",
                          "reason": "missing %s" % ("id" if not rid else "value")})
            continue
        key = (rid, b, c)
        if key in seen:
            audit.append({"row": row_no, "action": "duplicate",
                          "reason": "exact duplicate of row %d; first kept" % seen[key]})
            continue
        seen[key] = row_no
    by_id = {}
    for (rid, b, c), row_no in seen.items():
        by_id.setdefault(rid, []).append((row_no, b, c))
    pairs = []
    for rid, entries in by_id.items():
        if len(entries) > 1:
            for row_no, _, _ in entries:
                audit.append({"row": row_no, "action": "conflict",
                              "reason": "id %r has %d distinct pairs; all excluded" % (rid, len(entries))})
            continue
        _, b, c = entries[0]
        bv, cv = to_float(b), to_float(c)
        if bv is None or cv is None:
            audit.append({"row": entries[0][0], "action": "incomplete",
                          "reason": "non-numeric value"})
            continue
        pairs.append((rid, bv, cv))
    return pairs, audit

def build_report(case_id, status, unit, unit_source, analysis, warnings, limitations,
                 descriptives, diagnostics, effect, label_a, label_b, alpha, test_name,
                 n_kept, n_excluded, unit_column, value_column, group_column):
    lines = ["# Two-group analysis report", "",
             "- case_id: %s" % case_id, "- status: %s" % status,
             "- test: %s" % test_name,
             "- measurement unit: %s (source: %s)" % (unit_phrase(unit), unit_source),
             "- value column: %s" % value_column]
    if group_column:
        lines.append("- group column: %s" % group_column)
    if unit_column:
        lines.append("- experimental-unit column: %s (used for duplicate/conflict logic only)" % unit_column)
    lines += ["- rows analysed: %d (excluded/deduplicated: %d)" % (n_kept, n_excluded), "",
              "## Descriptive statistics", "",
              "| group | n | mean | SD | median | Q1 | Q3 | min | max |",
              "|---|---|---|---|---|---|---|---|---|"]
    for label, d in descriptives:
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            label, d.get("n"), fmt(d.get("mean")) + us(unit), fmt(d.get("sd")),
            fmt(d.get("median")), fmt(d.get("q1")), fmt(d.get("q3")),
            fmt(d.get("min")), fmt(d.get("max"))))
    lines += ["", "## Assumption diagnostics", ""]
    for name, diag in diagnostics:
        if diag.get("W") is not None:
            lines.append("- %s: Shapiro-Wilk W=%s, p=%s (n=%s)" % (
                name, fmt(diag["W"]), fmt(diag.get("p")), diag.get("n")))
        if diag.get("F") is not None:
            lines.append("- %s: F=%s, df1=%s, df2=%s, p=%s" % (
                name, fmt(diag["F"]), fmt(diag.get("df1")), fmt(diag.get("df2")), fmt(diag.get("p"))))
    lines += ["- Diagnostics are descriptive aids; the method was not switched automatically.", "",
              "## Primary result", ""]
    diff_key = "diff_b_minus_a" if "diff_b_minus_a" in analysis else "mean_diff"
    if analysis.get("t") is not None:
        lines.append("- %s: t = %s, df = %s, p = %s" % (
            analysis.get("method"), fmt(analysis.get("t")), fmt(analysis.get("df")), fmt(analysis.get("p"))))
    if analysis.get("t") is None and analysis.get("degenerate"):
        lines.append("- t statistic is undefined: %s" % analysis.get("note"))
    if analysis.get("U") is not None:
        lines.append("- Mann-Whitney U = %s, p = %s (%s)" % (
            fmt(analysis.get("U")), fmt(analysis.get("p")), analysis.get("mode")))
    if analysis.get("W") is not None and analysis.get("method", "").startswith("Wilcoxon"):
        lines.append("- Wilcoxon signed-rank W = %s, p = %s (%s)" % (
            fmt(analysis.get("W")), fmt(analysis.get("p")), analysis.get("mode")))
    if analysis.get(diff_key) is not None:
        lines.append("- mean difference (%s - %s) = %s%s, 95%% CI [%s, %s]%s" % (
            label_b, label_a, fmt(analysis[diff_key]), us(unit),
            fmt(analysis.get("ci_lower")), fmt(analysis.get("ci_upper")), us(unit)))
    if effect:
        if effect.get("cohens_d") is not None:
            lines.append("- Cohen's d = %s, Hedges' g = %s (d 95%% CI [%s, %s])" % (
                fmt(effect["cohens_d"]), fmt(effect["hedges_g"]),
                fmt(effect["d_ci_lower"]), fmt(effect["d_ci_upper"])))
        if effect.get("cohens_dz") is not None:
            lines.append("- Cohen's dz = %s (95%% CI [%s, %s])" % (
                fmt(effect["cohens_dz"]), fmt(effect["dz_ci_lower"]), fmt(effect["dz_ci_upper"])))
        if effect.get("r_rb") is not None:
            if effect.get("cles") is not None:
                lines.append("- rank-biserial correlation r_rb = %s (B - A direction); "
                             "CLES = P(B > A) + 0.5*P(B = A) = %s" % (
                                 fmt(effect["r_rb"]), fmt(effect["cles"])))
            else:
                lines.append("- matched-pairs rank-biserial correlation r_rb = %s (direction: %s)" % (
                    fmt(effect["r_rb"]), effect.get("direction", "positive differences")))
        if effect.get("hl_shift") is not None:
            lines.append("- Hodges-Lehmann location shift (B - A) = %s%s, 95%% CI [%s, %s]%s" % (
                fmt(effect["hl_shift"]), us(unit),
                fmt(effect.get("hl_shift_ci_lower")), fmt(effect.get("hl_shift_ci_upper")), us(unit)))
        if effect.get("hl_pseudomedian") is not None:
            lines.append("- Hodges-Lehmann pseudomedian of differences = %s%s, 95%% CI [%s, %s]%s" % (
                fmt(effect["hl_pseudomedian"]), us(unit),
                fmt(effect.get("hl_pseudomedian_ci_lower")),
                fmt(effect.get("hl_pseudomedian_ci_upper")), us(unit)))
        for note_key in ("hl_note", "note"):
            if effect.get(note_key):
                lines.append("- %s" % effect[note_key])
                break
    if analysis.get("p") is not None:
        verdict = "p < alpha = %s: the difference is statistically significant at this level; " % alpha \
            if analysis["p"] < alpha else "p >= alpha = %s: the difference is not statistically significant; " % alpha
        lines.append("- Interpretation: %sstatistical significance does not by itself establish practical importance." % verdict)
    if warnings:
        lines += ["", "## Warnings", ""] + ["- %s" % w for w in warnings]
    if limitations:
        lines += ["", "## Limitations", ""] + ["- %s" % l for l in limitations]
    lines.append("")
    return "\n".join(lines)

def main(argv=None):
    ap = argparse.ArgumentParser(description="Two-group comparison with auditable cleaning",
                                 allow_abbrev=False)
    ap.add_argument("--input", required=True)
    ap.add_argument("--case")
    ap.add_argument("--out", required=True)
    ap.add_argument("--pair", help="paired columns baseline:comparison")
    ap.add_argument("--design", default="auto", choices=("auto", "paired", "independent"))
    ap.add_argument("--unit", help="experimental-unit identifier column")
    ap.add_argument("--arm", "--group", dest="arm",
                    help="group column (independent design); --group is an explicit alias "
                         "of --arm and never matches --group-a/--group-b")
    ap.add_argument("--value", help="value column")
    ap.add_argument("--baseline-col")
    ap.add_argument("--comparison-col")
    ap.add_argument("--group-a")
    ap.add_argument("--group-b")
    ap.add_argument("--test", default="welch",
                    choices=("welch", "student", "permutation", "mannwhitney", "wilcoxon"))
    ap.add_argument("--unit-conflict", default="average", choices=("average", "exclude"),
                    help="within-group repeated values of one unit: average to the unit "
                         "mean (default) or exclude the unit")
    ap.add_argument("--alpha", type=float, default=0.05)
    ap.add_argument("--ci-level", type=float, default=0.95)
    ap.add_argument("--n-perm", type=int, default=5000)
    ap.add_argument("--seed", type=int, default=SEED_DEFAULT)
    ap.add_argument("--task")
    ap.add_argument("--expected-unit")
    ap.add_argument("--table")
    ap.add_argument("--where", help="JSON object filter for SQLite input")
    args = ap.parse_args(argv)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    case_id, paths, warnings, limitations = None, dict(DEFAULT_CONTRACT), [], []
    try:
        case, case_path = load_case(args.case)
        case_id = case.get("case_id")
        paths, contract_warnings, _ = parse_contract(case, DEFAULT_CONTRACT)
        warnings.extend(contract_warnings)
        data_path = find_input(args.input, args.case)
        where = None
        if args.where:
            import json as _json
            try:
                where = _json.loads(args.where)
            except ValueError as exc:
                raise SkillFailure("--where must be valid JSON: %s" % exc)
        header, body, meta = read_input(data_path, args.table, where)
        paired_mode = args.pair is not None or args.design == "paired"
        if args.design == "auto":
            paired_mode = args.pair is not None
        if args.pair and paired_mode:
            parts = args.pair.split(":")
            if len(parts) != 2:
                raise SkillFailure("--pair must be baseline:comparison")
            base_col = args.baseline_col or parts[0]
            comp_col = args.comparison_col or parts[1]
            for col in (base_col, comp_col):
                if col not in header:
                    raise SkillFailure("paired column %r not in header %r" % (col, header))
        elif paired_mode:
            raise SkillFailure("paired design requires --pair baseline:comparison")
        else:
            val_col, arm_col, sniffed_unit, inference = resolve_columns(
                header, body, args.value, args.arm, args.unit)
            if val_col is None or arm_col is None:
                raise SkillFailure("could not detect value/group columns in header %r; "
                                   "pass --value and --arm" % (header,))
            args.unit = args.unit or sniffed_unit
            if inference == "structural_fallback":
                limitations.append("column inference used structural content fallback: "
                                   "value=%r group=%r unit=%r" % (val_col, arm_col, args.unit))
        unit_label, unit_source, unit_warnings = resolve_unit(
            args.expected_unit, case, args.unit, header, args.task)
        warnings.extend(unit_warnings)
        analysis, effect, descriptives, diagnostics, test_name = {}, {}, [], [], ""
        inference = "vocabulary"
        label_a, label_b = "A", "B"
        if paired_mode:
            if args.unit:
                if args.unit not in header:
                    raise SkillFailure("--unit column %r not in header %r" % (args.unit, header))
                id_col = args.unit
            else:
                _, _, id_col, inference = resolve_columns(header, body, None, None, None)
                if id_col is None:
                    raise SkillFailure("could not detect unit column in header %r; pass --unit"
                                       % (header,))
                if inference == "structural_fallback":
                    limitations.append("unit column inference used structural content "
                                       "fallback: unit=%r" % id_col)
            pairs, audit_rows = clean_paired(header, body, id_col, base_col, comp_col)
            diffs = [c - b for _, b, c in pairs]
            label_a, label_b = base_col, comp_col
            descriptives = [(base_col, describe([b for _, b, _ in pairs], args.ci_level)),
                            (comp_col, describe([c for _, _, c in pairs], args.ci_level)),
                            ("difference (%s - %s)" % (comp_col, base_col), describe(diffs, args.ci_level))]
            diagnostics = [("differences", shapiro_wilk(diffs))]
            test_name = "wilcoxon" if args.test == "wilcoxon" else "paired_t"
            if args.test == "wilcoxon":
                analysis = wilcoxon_signed_rank(diffs)
            elif args.test == "mannwhitney":
                raise SkillFailure("mannwhitney requires an independent design; use wilcoxon for paired data")
            else:
                analysis = paired_t(diffs, args.ci_level)
            effect = cohens_dz(diffs, args.ci_level)
            if args.test == "wilcoxon":
                np_effect = wilcoxon_effect(diffs, args.ci_level)
                for key, value in np_effect.items():
                    if key in effect and key == "note":
                        effect["note"] = "%s; %s" % (effect["note"], value)
                    else:
                        effect[key] = value
            n_kept = len(pairs)
        else:
            groups, audit_rows, no_unit_warning, policy_warnings = clean_grouped(
                header, body, arm_col, val_col, args.unit, args.unit_conflict)
            if no_unit_warning:
                warnings.append(no_unit_warning)
            warnings.extend(policy_warnings)
            limitations.extend(policy_warnings)
            arms = sorted(groups.keys())
            if args.group_a or args.group_b:
                ga = args.group_a or (arms[0] if arms else None)
                gb = args.group_b or (arms[-1] if arms else None)
            else:
                if len(arms) != 2:
                    raise SkillFailure("independent design needs exactly 2 groups after cleaning, got %d (%r)"
                                       % (len(arms), arms))
                ga, gb = arms[0], arms[1]
            label_a, label_b = str(ga), str(gb)
            a = [float(x) for x in groups.get(ga, [])]
            b = [float(x) for x in groups.get(gb, [])]
            if not a or not b:
                raise SkillFailure("one of the groups %r/%r is empty after cleaning" % (ga, gb))
            descriptives = [(label_a, describe(a, args.ci_level)), (label_b, describe(b, args.ci_level))]
            diagnostics = [(label_a, shapiro_wilk(a)), (label_b, shapiro_wilk(b)),
                           ("equal variance", levene_test(a, b))]
            test_name = args.test
            if args.test == "mannwhitney":
                analysis = mann_whitney(a, b)
            elif args.test == "student":
                analysis = student_t(a, b, args.ci_level)
            elif args.test == "permutation":
                analysis = permutation_test(a, b, args.n_perm, args.seed)
            else:
                analysis = welch_t(a, b, args.ci_level)
            if args.test in ("welch", "student"):
                effect = effect_size(a, b, args.ci_level)
            elif args.test == "mannwhitney":
                effect = mwu_effect(a, b, args.ci_level)
            n_kept = len(a) + len(b)
        status = "ok"
        if analysis.get("degenerate"):
            status = "partial"
            note = analysis.get("note")
            if note and note not in limitations:
                limitations.append(note)
        if paired_mode and effect.get("degenerate"):
            # sd_diff at floating-point-noise level: dz must be null, never 1e15
            if status == "ok":
                status = "partial"
            note = effect.get("note")
            if note and note not in warnings:
                warnings.append(note)
            if note and note not in limitations:
                limitations.append(note)
        value_column = args.value or (comp_col if paired_mode else val_col)
        report = build_report(case_id, status, unit_label, unit_source, analysis, warnings,
                              limitations, descriptives, diagnostics, effect, label_a, label_b,
                              args.alpha, test_name, n_kept, len(audit_rows),
                              args.unit, value_column, arm_col if not paired_mode else None)
        analysis_obj = {
            "case_id": case_id, "status": status,
            "design": "paired (comparison - baseline)" if paired_mode else "independent two-group",
            "test": test_name, "unit": unit_label or None, "unit_source": unit_source,
            "unit_column": args.unit or None, "value_column": value_column,
            "group_column": (arm_col if not paired_mode else None),
            "group_a": label_a if not paired_mode else None,
            "group_b": label_b if not paired_mode else None,
            "baseline_column": base_col if paired_mode else None,
            "comparison_column": comp_col if paired_mode else None,
            "primary": analysis, "effect_size": effect,
            "descriptives": [{"group": lab, **d} for lab, d in descriptives],
            "diagnostics": [{"name": n, **d} for n, d in diagnostics],
            "input": meta, "warnings": warnings, "limitations": limitations,
        }
        if test_name == "permutation":
            sensitivity = welch_t(a, b, args.ci_level)
            analysis_obj["sensitivity"] = {"welch_t": sensitivity}
        write_json(out_dir / paths["analysis"], analysis_obj)
        if paired_mode:
            write_group_svg(out_dir / paths["plots"], [base_col, comp_col],
                            [[b for _, b, _ in pairs], [c for _, _, c in pairs]], unit_label,
                            args.ci_level, "Paired comparison")
        else:
            write_group_svg(out_dir / paths["plots"], [label_a, label_b], [a, b],
                            unit_label, args.ci_level, "Two-group comparison")
        write_text(out_dir / paths["report"], report)
        write_audit_files(out_dir, paths["audit"], audit_rows)
        write_json(out_dir / "plan.json", {
            "case_id": case_id, "design": analysis_obj["design"], "test": test_name,
            "column_inference": inference,
            "within_unit_policy": args.unit_conflict,
            "cleaning": "cross-group unit conflicts excluded; within-group distinct repeats "
                        "aggregated to unit mean (or excluded with --unit-conflict exclude)",
            "ci_level": args.ci_level, "alpha": args.alpha})
        from d2_common import copy_self
        copy_self(out_dir / paths["script"], __file__)
        result = {
            "case_id": case_id, "status": status, "script_version": VERSION,
            "analysis": paths["analysis"], "report": paths["report"],
            "audit": paths["audit"], "plots": paths["plots"], "script": paths["script"],
            "warnings": warnings, "limitations": limitations,
            "inputs": {"file": meta.get("file"), "sha256": meta.get("sha256")},
        }
        write_json(out_dir / "result.json", result)
        return 0
    except SkillFailure as exc:
        write_failed_result(out_dir, case_id, str(exc), paths, limitations, warnings)
    except Exception as exc:  # defensive: never leak an uncaught traceback
        write_failed_result(out_dir, case_id, "unexpected failure: %s: %s"
                            % (type(exc).__name__, exc), paths, limitations, warnings)
    return 2

if __name__ == "__main__":
    sys.exit(main())
