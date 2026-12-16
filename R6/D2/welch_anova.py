#!/usr/bin/env python3
"""One-way Welch ANOVA for three or more independent groups."""
import sys

sys.dont_write_bytecode = True

import argparse
from pathlib import Path

from d2_common import (VERSION, ARM_CANDIDATES, UNIT_CANDIDATES, VALUE_CANDIDATES,
                       SkillFailure, adjust_pvalues, brown_forsythe, clean_grouped, copy_self,
                       describe, effect_size, find_input, fmt, is_missing, kruskal_wallis,
                       load_case, mean, median, parse_contract, read_input, resolve_columns,
                       resolve_unit, sample_var, shapiro_wilk, student_t, t_ppf,
                       t_sf_two_sided, to_float, us, write_group_svg,
                       unit_phrase, f_sf, welch_t, write_audit_files, write_failed_result,
                       write_json, write_text)

DEFAULT_CONTRACT = {"analysis": "anova.json", "report": "report.md",
                    "audit": "audit.json", "plots": "group_plot.svg", "script": "welch_anova.py"}

def welch_anova_core(groups, group_order):
    k = len(group_order)
    ns = [len(groups[g]) for g in group_order]
    means = [mean(groups[g]) for g in group_order]
    variances = [sample_var(groups[g]) for g in group_order]
    if any(v is None for v in variances):
        return {"F": None, "df1": k - 1, "df2": None, "p": None, "degenerate": True,
                "note": "at least one group has fewer than 2 observations"}
    zero_groups = [g for g, v in zip(group_order, variances) if v == 0.0]
    if zero_groups:
        return {"F": None, "df1": k - 1, "df2": None, "p": None, "degenerate": True,
                "zero_variance_groups": zero_groups,
                "note": "zero variance within group(s) %r; Welch ANOVA divides by the group "
                        "variance and is undefined" % (zero_groups,)}
    weights = [ns[i] / variances[i] for i in range(k)]
    wsum = sum(weights)
    term = sum(((1.0 - weights[i] / wsum) ** 2) / (ns[i] - 1) for i in range(k))
    if term <= 0.0 or not wsum > 0.0:
        return {"F": None, "df1": k - 1, "df2": None, "p": None, "degenerate": True,
                "note": "degenerate Welch weights or Satterthwaite term"}
    wgrand = sum(weights[i] * means[i] for i in range(k)) / wsum
    numerator = sum(weights[i] * (means[i] - wgrand) ** 2 for i in range(k)) / (k - 1)
    denominator = 1.0 + (2.0 * (k - 2.0) / (k * k - 1.0)) * term
    F = numerator / denominator
    df2 = (k * k - 1.0) / (3.0 * term)
    n_total = sum(ns)
    grand_arith = sum(ns[i] * means[i] for i in range(k)) / n_total
    ssb = sum(ns[i] * (means[i] - grand_arith) ** 2 for i in range(k))
    ssw = sum(sum((x - means[i]) ** 2 for x in groups[group_order[i]]) for i in range(k))
    sst = ssb + ssw
    eta2 = (ssb / sst) if sst > 0.0 else None
    msw = (ssw / (n_total - k)) if n_total > k else None
    omega2 = max(0.0, (ssb - (k - 1) * msw) / (sst + msw)) if msw is not None and (sst + msw) > 0 else None
    return {"F": F, "df1": k - 1, "df2": df2, "p": f_sf(F, k - 1, df2), "degenerate": False,
            "weighted_grand_mean": wgrand, "arithmetic_grand_mean": grand_arith,
            "effect_size": {"eta_squared": eta2, "omega_squared": omega2,
                            "note": "descriptive classical SS effect sizes; Welch F weights "
                                    "n_i/s_i^2 do not partition these SS"}}

def pairwise_welch(groups, ga, gb, ci_level):
    a, b = groups[ga], groups[gb]
    res = welch_t(a, b, ci_level)
    eff = effect_size(a, b, ci_level)
    out = {"comparison": "%s vs %s" % (gb, ga), "group_a": ga, "group_b": gb,
           "n_a": res["n_a"], "n_b": res["n_b"], "mean_a": res["mean_a"], "mean_b": res["mean_b"],
           "diff_b_minus_a": res["diff_b_minus_a"], "t": res.get("t"), "df": res.get("df"),
           "p": res.get("p"), "ci_lower": res.get("ci_lower"), "ci_upper": res.get("ci_upper"),
           "cohens_d": eff.get("cohens_d"), "hedges_g": eff.get("hedges_g"),
           "d_ci_lower": eff.get("d_ci_lower"), "d_ci_upper": eff.get("d_ci_upper")}
    if res.get("degenerate"):
        out["note"] = res.get("note")
    return out

def build_report(case_id, status, unit, unit_source, anova, descriptives, pairwise, correction,
                 warnings, limitations, group_order, n_total, n_audit_rows, bf, kw, group_col,
                 value_col, unit_col, meta_file):
    lines = ["# Welch ANOVA report", "",
             "- case_id: %s" % case_id, "- status: %s" % status,
             "- measurement unit: %s (source: %s)" % (unit_phrase(unit), unit_source),
             "- group column: %s; value column: %s" % (group_col, value_col)]
    if unit_col:
        lines.append("- experimental-unit column: %s (duplicate/conflict logic only)" % unit_col)
    lines += ["- groups (%d): %s" % (len(group_order), ", ".join(str(g) for g in group_order)),
              "- observations analysed: %d (audit rows: %d)" % (n_total, n_audit_rows), "",
              "## Descriptive statistics by group", "",
              "| group | n | mean | SD | SE | median | Q1 | Q3 | min | max |",
              "|---|---|---|---|---|---|---|---|---|---|"]
    for g in group_order:
        d = descriptives[str(g)] if str(g) in descriptives else descriptives[g]
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            g, d.get("n"), fmt(d.get("mean")) + us(unit), fmt(d.get("sd")), fmt(d.get("se")),
            fmt(d.get("median")), fmt(d.get("q1")), fmt(d.get("q3")),
            fmt(d.get("min")), fmt(d.get("max"))))
    lines += ["", "## Omnibus Welch ANOVA", ""]
    if anova.get("F") is None:
        lines.append("- F is null: %s" % anova.get("note"))
    else:
        lines.append("- Welch F(%s, %s) = %s, p = %s" % (
            fmt(anova["df1"]), fmt(anova["df2"]), fmt(anova["F"]), fmt(anova["p"])))
        eff = anova.get("effect_size", {})
        lines.append("- descriptive eta-squared = %s, omega-squared = %s (classical SS; not a partition of Welch F)"
                     % (fmt(eff.get("eta_squared")), fmt(eff.get("omega_squared"))))
    if bf.get("F") is not None:
        lines.append("- Brown-Forsythe (median-centered Levene) F(%s, %s) = %s, p = %s" % (
            fmt(bf.get("df1")), fmt(bf.get("df2")), fmt(bf.get("F")), fmt(bf.get("p"))))
    if kw and kw.get("H") is not None:
        lines.append("- Kruskal-Wallis sensitivity: H = %s, df = %s, p = %s" % (
            fmt(kw["H"]), fmt(kw["df"]), fmt(kw["p"])))
    lines += ["- Shapiro-Wilk per group: " + "; ".join(
        "%s W=%s p=%s" % (g, fmt(descriptives[str(g)].get("shapiro_W")),
                          fmt(descriptives[str(g)].get("shapiro_p")))
        for g in group_order), "",
        "## Pairwise Welch t tests (%s correction)" % correction, "",
        "| comparison | mean difference%s | t | df | p raw | p adjusted | 95%% CI | Cohen's d | Hedges' g |" % us(unit),
        "|---|---|---|---|---|---|---|---|---|"]
    for pw in pairwise:
        lines.append("| %s | %s | %s | %s | %s | %s | [%s, %s] | %s | %s |" % (
            pw["comparison"], fmt(pw["diff_b_minus_a"]), fmt(pw["t"]), fmt(pw["df"]),
            fmt(pw["p"]), fmt(pw["adjusted_p"]), fmt(pw["ci_lower"]), fmt(pw["ci_upper"]),
            fmt(pw["cohens_d"]), fmt(pw["hedges_g"])))
    lines += ["", "- CI and Cohen's d/Hedges' g are pointwise (not simultaneous). Games-Howell "
              "p-values are not implemented; pairwise Welch t with the stated correction is "
              "reported instead.", ""]
    if warnings:
        lines += ["## Warnings", ""] + ["- %s" % w for w in warnings] + [""]
    if limitations:
        lines += ["## Limitations", ""] + ["- %s" % l for l in limitations] + [""]
    lines.append("")
    return "\n".join(lines)

def main(argv=None):
    ap = argparse.ArgumentParser(description="One-way Welch ANOVA with pairwise Welch t")
    ap.add_argument("--input", required=True)
    ap.add_argument("--case")
    ap.add_argument("--out", required=True)
    ap.add_argument("--group")
    ap.add_argument("--value")
    ap.add_argument("--unit")
    ap.add_argument("--unit-conflict", default="average", choices=("average", "exclude"),
                    help="within-group repeated values of one unit: average to the unit "
                         "mean (default) or exclude the unit")
    ap.add_argument("--groups", help="comma-separated group order / subset")
    ap.add_argument("--correction", default="holm", choices=("holm", "bh", "bonferroni", "none"))
    ap.add_argument("--kruskal", action="store_true",
                    help="add a Kruskal-Wallis sensitivity check")
    ap.add_argument("--alpha", type=float, default=0.05)
    ap.add_argument("--ci-level", type=float, default=0.95)
    ap.add_argument("--task")
    ap.add_argument("--expected-unit")
    ap.add_argument("--table")
    ap.add_argument("--where")
    args = ap.parse_args(argv)
    out_dir = Path(args.out)
    out_dir.mkdir(parents=True, exist_ok=True)
    case_id, paths, warnings, limitations = None, dict(DEFAULT_CONTRACT), [], []
    try:
        case, _ = load_case(args.case)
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
        value_col, group_col, sniffed_unit, inference = resolve_columns(
            header, body, args.value, args.group, args.unit)
        if value_col is None or group_col is None:
            raise SkillFailure("could not detect value/group columns in header %r; pass "
                               "--value and --group" % (header,))
        args.unit = args.unit or sniffed_unit
        if args.unit and args.unit not in header:
            raise SkillFailure("--unit column %r not in header %r" % (args.unit, header))
        if inference == "structural_fallback":
            limitations.append("column inference used structural content fallback: "
                               "value=%r group=%r unit=%r" % (value_col, group_col, args.unit))
        unit_label, unit_source, unit_warnings = resolve_unit(
            args.expected_unit, case, args.unit, header, args.task)
        warnings.extend(unit_warnings)
        groups, audit_rows, no_unit_warning, policy_warnings = clean_grouped(
            header, body, group_col, value_col, args.unit, args.unit_conflict)
        if no_unit_warning:
            warnings.append(no_unit_warning)
        warnings.extend(policy_warnings)
        limitations.extend(policy_warnings)
        group_order = sorted(groups.keys())
        if args.groups:
            requested = [g.strip() for g in args.groups.split(",") if g.strip()]
            missing = [g for g in requested if g not in groups]
            if missing:
                limitations.append("requested groups not present after cleaning: %r" % missing)
            group_order = [g for g in requested if g in groups]
        if len(group_order) < 3:
            status = "partial"
            anova = {"F": None, "df1": max(len(group_order) - 1, 0), "df2": None, "p": None,
                     "degenerate": True,
                     "note": "fewer than 3 groups after cleaning (%d); use analyze.py for a "
                             "two-group comparison" % len(group_order)}
            limitations.append("Welch ANOVA needs >=3 groups (got %d); use analyze.py "
                               "for a two-group comparison" % len(group_order))
            pairwise = []
            bf = brown_forsythe(groups, group_order)
            kw = kruskal_wallis(groups, group_order) if args.kruskal else None
            descriptives = {str(g): describe(groups[g], args.ci_level) for g in group_order}
        else:
            anova = welch_anova_core(groups, group_order)
            status = "ok" if not anova.get("degenerate") else "partial"
            if anova.get("degenerate"):
                limitations.append("omnibus F is null: %s" % anova.get("note"))
            pairwise = []
            for i, ga in enumerate(group_order):
                for gb in group_order[i + 1:]:
                    pairwise.append(pairwise_welch(groups, ga, gb, args.ci_level))
            raw_ps = [pw["p"] for pw in pairwise]
            if any(p is None for p in raw_ps):
                adjusted = [None] * len(raw_ps)
                limitations.append("pairwise adjusted p-values are null because at least one raw p is undefined")
            else:
                adjusted = adjust_pvalues(raw_ps, args.correction)
            for pw, adj in zip(pairwise, adjusted):
                pw["adjusted_p"] = adj
                pw["correction"] = args.correction
            bf = brown_forsythe(groups, group_order)
            kw = kruskal_wallis(groups, group_order) if args.kruskal else None
            descriptives = {}
            for g in group_order:
                d = describe(groups[g], args.ci_level)
                sw = shapiro_wilk(groups[g])
                d["shapiro_W"], d["shapiro_p"] = sw.get("W"), sw.get("p")
                if sw.get("note"):
                    d["shapiro_note"] = sw["note"]
                descriptives[str(g)] = d
        n_total = sum(len(groups[g]) for g in group_order)
        report = build_report(case_id, status, unit_label, unit_source, anova, descriptives,
                              pairwise, args.correction, warnings, limitations, group_order,
                              n_total, len(audit_rows), bf, kw, group_col, value_col,
                              args.unit, meta.get("file"))
        analysis_obj = {
            "case_id": case_id, "status": status,
            "design": "one-way independent groups (Welch ANOVA)",
            "unit": unit_label or None, "unit_source": unit_source,
            "unit_column": args.unit or None, "group_column": group_col,
            "value_column": value_col, "group_order": [str(g) for g in group_order],
            "n_total": n_total, "note": anova.get("note"),
            "F": anova.get("F"), "df1": anova.get("df1"), "df2": anova.get("df2"),
            "p": anova.get("p"), "effect_size": anova.get("effect_size"),
            "descriptives": descriptives, "brown_forsythe": bf,
            "kruskal_wallis": kw, "pairwise": pairwise, "correction": args.correction,
            "alpha": args.alpha, "input": meta, "warnings": warnings,
            "limitations": limitations,
        }
        write_json(out_dir / paths["analysis"], analysis_obj)
        write_group_svg(out_dir / paths["plots"], [str(g) for g in group_order],
                        [[float(x) for x in groups[g]] for g in group_order],
                        unit_label, args.ci_level, "One-way group comparison (Welch ANOVA)")
        write_text(out_dir / paths["report"], report)
        write_audit_files(out_dir, paths["audit"], audit_rows)
        write_json(out_dir / "plan.json", {
            "case_id": case_id, "design": "one-way Welch ANOVA", "correction": args.correction,
            "kruskal_sensitivity": bool(args.kruskal), "alpha": args.alpha,
            "column_inference": inference,
            "within_unit_policy": args.unit_conflict,
            "cleaning": "cross-group unit conflicts excluded; within-group distinct repeats "
                        "aggregated to unit mean (or excluded with --unit-conflict exclude)"})
        copy_self(out_dir / paths["script"], __file__)
        write_json(out_dir / "result.json", {
            "case_id": case_id, "status": status, "script_version": VERSION,
            "analysis": paths["analysis"], "report": paths["report"],
            "audit": paths["audit"], "plots": paths["plots"], "script": paths["script"],
            "warnings": warnings, "limitations": limitations,
            "inputs": {"file": meta.get("file"), "sha256": meta.get("sha256")},
        })
        return 0
    except SkillFailure as exc:
        write_failed_result(out_dir, case_id, str(exc), paths, limitations, warnings)
    except Exception as exc:  # defensive: never leak an uncaught traceback
        write_failed_result(out_dir, case_id, "unexpected failure: %s: %s"
                            % (type(exc).__name__, exc), paths, limitations, warnings)
    return 2

if __name__ == "__main__":
    sys.exit(main())
