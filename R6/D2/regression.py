#!/usr/bin/env python3
"""OLS regression with heteroscedasticity-robust inference and diagnostics."""
import sys

sys.dont_write_bytecode = True

import argparse
import csv
import html
import math
from pathlib import Path

from d2_common import (VERSION, VALUE_CANDIDATES, LinearAlgebraError, SkillFailure,
                       chi2_sf, correlation_summary, copy_self, describe, find_input, fmt,
                       f_sf, load_case, mean, norm_ppf, ols_fit, parse_contract, read_input,
                       resolve_unit, sd, shapiro_wilk, structural_sniff, t_ppf,
                       t_sf_two_sided, to_float, us, unit_phrase, write_audit_files,
                       write_failed_result, write_json, write_text, ensure_parent)

DEFAULT_CONTRACT = {"analysis": "regression.json", "report": "report.md",
                    "audit": "audit.json", "residuals": "residuals.csv",
                    "plots": "residual_plots.svg", "script": "regression.py"}

def numeric_column_share(header, body, col):
    i = header.index(col)
    vals = [to_float(r[i]) for r in body]
    non_missing = [v for v in vals if v is not None]
    return len(non_missing) / len(vals) if vals else 0.0

def clean_rows(header, body, y_col, x_cols, unit_col, order_col):
    yi = header.index(y_col)
    xi = [header.index(c) for c in x_cols]
    ui = header.index(unit_col) if unit_col else None
    oi = header.index(order_col) if order_col else None
    audit, kept, seen = [], [], {}
    for row_no, row in enumerate(body, start=2):
        y = to_float(row[yi])
        xs = [to_float(row[i]) for i in xi]
        if y is None or any(v is None for v in xs):
            why = []
            if y is None:
                why.append("y")
            why += [x_cols[j] for j, v in enumerate(xs) if v is None]
            audit.append({"row": row_no, "action": "incomplete",
                          "reason": "missing/non-numeric in %s" % ", ".join(why)})
            continue
        unit = row[ui].strip() if ui is not None else None
        key = (unit, y, tuple(xs))
        if unit is not None and key in seen:
            audit.append({"row": row_no, "action": "duplicate",
                          "reason": "exact duplicate of row %d; first kept" % seen[key]})
            continue
        if unit is not None:
            seen[key] = row_no
        kept.append({"row": row_no, "unit": unit, "y": y, "xs": xs,
                     "order": (row[oi].strip() if oi is not None else None)})
    return kept, audit

def _padded(vals, pad_frac=0.08, include_zero=False):
    lo, hi = min(vals), max(vals)
    if include_zero:
        lo, hi = min(lo, 0.0), max(hi, 0.0)
    if hi == lo:
        d = 1.0 if hi == 0 else abs(hi) * 0.1
        lo, hi = lo - d, hi + d
    span = hi - lo
    return lo - pad_frac * span, hi + pad_frac * span

def make_svg_plots(fitted, residuals, path):
    n = len(residuals)
    W, H = 920, 380
    left1, right1, left2, right2, top, bottom = 70, 430, 540, 890, 55, 315
    def scale(v, vmin, vmax, lo, hi):
        if vmax == vmin:
            return (lo + hi) / 2.0
        return lo + (v - vmin) * (hi - lo) / (vmax - vmin)
    def sx_factory(xlo, xhi, lpx, rpx):
        return lambda v: scale(v, xlo, xhi, lpx, rpx)
    def sy_factory(ylo, yhi):
        return lambda v: scale(v, ylo, yhi, bottom, top)
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">'
             % (W, H, W, H),
             '<rect x="0" y="0" width="%d" height="%d" fill="#ffffff"/>' % (W, H),
             '<text x="24" y="26" font-family="Arial, sans-serif" font-size="16" '
             'font-weight="bold" fill="#111">Residual diagnostics (n=%d)</text>' % n]
    def panel(lpx, rpx, xlabel, ylabel, title):
        out = ['<rect x="%d" y="%d" width="%d" height="%d" fill="#fbfbfb" stroke="#999"/>'
               % (lpx, top, rpx - lpx, bottom - top),
               '<text x="%d" y="46" font-family="Arial, sans-serif" font-size="13" fill="#222">%s</text>'
               % (lpx, html.escape(title)),
               '<text x="%d" y="350" text-anchor="middle" font-family="Arial, sans-serif" '
               'font-size="11" fill="#333">%s</text>' % ((lpx + rpx) // 2, html.escape(xlabel)),
               '<text x="18" y="%d" transform="rotate(-90 18 %d)" text-anchor="middle" '
               'font-family="Arial, sans-serif" font-size="11" fill="#333">%s</text>'
               % ((top + bottom) // 2, (top + bottom) // 2, html.escape(ylabel))]
        return out
    fx0, fx1 = _padded(fitted)
    ry0, ry1 = _padded(residuals, include_zero=True)
    parts += panel(left1, right1, "Fitted value", "Residual", "Residual vs fitted")
    sx1, sy1 = sx_factory(fx0, fx1, left1, right1), sy_factory(ry0, ry1)
    y0 = sy1(0.0)
    parts.append('<line x1="%d" y1="%.2f" x2="%d" y2="%.2f" stroke="#888" stroke-dasharray="4 3"/>'
                 % (left1, y0, right1, y0))
    for f, r in zip(fitted, residuals):
        parts.append('<circle cx="%.2f" cy="%.2f" r="2.6" fill="#1f5aa6" fill-opacity="0.75"/>'
                     % (sx1(f), sy1(r)))
    rmean, rsd = mean(residuals), sd(residuals)
    zvals = sorted((v - rmean) / rsd if rsd else 0.0 for v in residuals)
    m = len(zvals)
    probs = [(i - 0.375) / (m + 0.25) for i in range(1, m + 1)] if m >= 2 else [0.5]
    qs = [norm_ppf(min(max(p, 1e-12), 1 - 1e-12)) for p in probs]
    qlo, qhi = _padded(qs, 0.08, include_zero=True)
    zlo, zhi = _padded(zvals, 0.08, include_zero=True)
    parts += panel(left2, right2, "Theoretical normal quantile", "Standardized residual",
                   "Normal Q-Q plot")
    sx2, sy2 = sx_factory(qlo, qhi, left2, right2), sy_factory(zlo, zhi)
    line_lo, line_hi = max(qlo, zlo), min(qhi, zhi)
    if line_hi > line_lo:
        parts.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="#b03030" '
                     'stroke-dasharray="5 3"/>' % (sx2(line_lo), sy2(line_lo), sx2(line_hi), sy2(line_hi)))
    for q, z in zip(qs, zvals):
        parts.append('<circle cx="%.2f" cy="%.2f" r="2.6" fill="#1f5aa6" fill-opacity="0.75"/>'
                     % (sx2(q), sy2(z)))
    parts.append("</svg>")
    ensure_parent(path)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(parts) + "\n")

def build_report(case_id, status, unit, unit_source, coef, fitstats, resid_diag, corr,
                 warnings, limitations, y_col, x_cols, n, unit_col, order_by, hc3_present):
    lines = ["# OLS regression report", "",
             "- case_id: %s" % case_id, "- status: %s" % status,
             "- model: y = %s ~ %s + intercept (OLS, Householder QR)" % (y_col, " + ".join(x_cols)),
             "- measurement unit of y: %s (source: %s)" % (unit_phrase(unit), unit_source),
             "- observations used: %d" % n]
    if unit_col:
        lines.append("- experimental-unit column: %s (duplicate logic only)" % unit_col)
    if order_by:
        lines.append("- residuals ordered by %s for Durbin-Watson" % order_by)
    else:
        lines.append("- residuals in retained input order (Durbin-Watson needs a meaningful order)")
    lines += ["", "## Coefficients (classical OLS)", "",
              "| term | estimate | SE | t | p (two-sided) | 95% CI | standardized beta |",
              "|---|---|---|---|---|---|---|"]
    for c in coef:
        lines.append("| %s | %s | %s | %s | %s | [%s, %s] | %s |" % (
            c["term"], fmt(c["estimate"]), fmt(c["se"]), fmt(c["t"]), fmt(c["p"]),
            fmt(c["ci_lower"]), fmt(c["ci_upper"]), fmt(c.get("standardized_beta"))))
    if hc3_present:
        lines += ["", "## HC3 robust sensitivity (heteroscedasticity-robust)", "",
                  "| term | estimate | HC3 SE | HC3 t | HC3 p | 95% CI |",
                  "|---|---|---|---|---|---|"]
        for c in coef:
            lines.append("| %s | %s | %s | %s | %s | [%s, %s] |" % (
                c["term"], fmt(c["estimate"]), fmt(c.get("hc3_se")), fmt(c.get("hc3_t")),
                fmt(c.get("hc3_p")), fmt(c.get("hc3_ci_lower")), fmt(c.get("hc3_ci_upper"))))
        lines.append("- HC3 is a sensitivity check, not a replacement point estimate.")
    lines += ["", "## Overall fit", "",
              "- R^2 = %s, adjusted R^2 = %s" % (fmt(fitstats.get("r_squared")), fmt(fitstats.get("adj_r_squared"))),
              "- F(%s, %s) = %s, p = %s" % (fmt(fitstats.get("df1")), fmt(fitstats.get("df2")),
                                            fmt(fitstats.get("f")), fmt(fitstats.get("p"))),
              "- RMSE = %s%s, residual SD = %s%s" % (fmt(fitstats.get("rmse")), us(unit),
                                                      fmt(fitstats.get("residual_sd")), us(unit))]
    if corr:
        lines += ["", "## Correlation summary (Pearson / Spearman)", ""]
        for key, entry in sorted(corr.get("pearson", {}).items()):
            sp = corr.get("spearman", {}).get(key, {})
            lines.append("- %s: Pearson r = %s (p = %s); Spearman rho = %s (p = %s)" % (
                key, fmt(entry.get("r")), fmt(entry.get("p")), fmt(sp.get("r")), fmt(sp.get("p"))))
    lines += ["", "## Residual diagnostics", ""]
    bp = resid_diag.get("breusch_pagan", {})
    if bp.get("lm") is not None:
        lines.append("- Breusch-Pagan LM = %s, df = %s, p = %s" % (
            fmt(bp["lm"]), fmt(bp.get("df")), fmt(bp.get("p"))))
    dw = resid_diag.get("durbin_watson")
    if dw is not None:
        lines.append("- Durbin-Watson = %s (no p-value; interpret only with a meaningful order)" % fmt(dw))
    for name, vif in (resid_diag.get("vif", {}) or {}).items():
        lines.append("- VIF(%s) = %s" % (name, fmt(vif)))
    sw = resid_diag.get("shapiro_wilk", {})
    if sw.get("W") is not None:
        lines.append("- residual Shapiro-Wilk W = %s, p = %s" % (fmt(sw["W"]), fmt(sw.get("p"))))
    flagged = resid_diag.get("flagged_observations", [])
    lines.append("- observations flagged by leverage > 2p/n, |studentized residual| > 2, or "
                 "Cook's D > 4/n: %s (retained, never auto-deleted)" % (
                     ", ".join(str(f["row"]) for f in flagged) if flagged else "none"))
    if warnings:
        lines += ["", "## Warnings", ""] + ["- %s" % w for w in warnings] + [""]
    if limitations:
        lines += ["## Limitations", ""] + ["- %s" % l for l in limitations] + [""]
    lines.append("")
    return "\n".join(lines)

def main(argv=None):
    ap = argparse.ArgumentParser(description="OLS regression with HC3 and residual diagnostics")
    ap.add_argument("--input", required=True)
    ap.add_argument("--case")
    ap.add_argument("--out", required=True)
    ap.add_argument("--y")
    ap.add_argument("--x", action="append", help="predictor column; comma-separated or repeated")
    ap.add_argument("--unit")
    ap.add_argument("--order-by", help="column defining residual order for Durbin-Watson")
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
        if args.y:
            if args.y not in header:
                raise SkillFailure("--y column %r not in header %r" % (args.y, header))
            y_col = args.y
        else:
            low = {h.lower(): h for h in header}
            y_col = next((low[c] for c in VALUE_CANDIDATES if c in low), None)
            if y_col is None:
                # with several numeric columns the outcome is a semantic choice, not
                # structure: ask instead of guessing (honest failure, exit 2)
                raise SkillFailure("could not detect y column in header %r; pass --y "
                                   "(the outcome column is a semantic choice when several "
                                   "numeric columns exist)" % (header,))
        x_cols = []
        if args.x:
            for chunk in args.x:
                x_cols.extend(c.strip() for c in chunk.split(",") if c.strip())
        if not x_cols:
            excluded = {y_col}
            if args.unit:
                excluded.add(args.unit)
            if args.order_by:
                excluded.add(args.order_by)
            for h in header:
                if h not in excluded and numeric_column_share(header, body, h) >= 0.5 \
                        and numeric_column_share(header, body, h) > 0:
                    x_cols.append(h)
            if not x_cols:
                raise SkillFailure("no numeric predictor columns detected; pass --x")
            limitations.append("predictors auto-selected from numeric non-unit columns: %r" % x_cols)
        for col in x_cols:
            if col not in header:
                raise SkillFailure("predictor column %r not in header %r" % (col, header))
        if y_col in x_cols:
            raise SkillFailure("y column %r also used as predictor" % y_col)
        if args.unit and args.unit not in header:
            raise SkillFailure("--unit column %r not in header %r" % (args.unit, header))
        if args.order_by and args.order_by not in header:
            raise SkillFailure("--order-by column %r not in header %r" % (args.order_by, header))
        unit_label, unit_source, unit_warnings = resolve_unit(
            args.expected_unit, case, args.unit, header, args.task)
        warnings.extend(unit_warnings)
        kept, audit_rows = clean_rows(header, body, y_col, x_cols, args.unit, args.order_by)
        if args.order_by:
            kept.sort(key=lambda r: (to_float(r["order"]) if to_float(r["order"]) is not None
                                     else str(r["order"]),))
        else:
            limitations.append("residuals use retained input order; pass --order-by if rows have a "
                               "meaningful sequence for Durbin-Watson")
        unit_counts = {}
        if args.unit:
            for r in kept:
                unit_counts[r["unit"]] = unit_counts.get(r["unit"], 0) + 1
            repeats = sorted(u for u, c in unit_counts.items() if c > 1)
            if repeats:
                warnings.append("experimental units %r appear in multiple rows with distinct "
                                "values; independent-observation OLS may be violated" % (repeats[:10],))
        n = len(kept)
        p = len(x_cols) + 1
        if n <= p:
            raise SkillFailure("need more complete rows than parameters (%d) for OLS; got %d" % (p, n))
        y = [r["y"] for r in kept]
        X = [[1.0] + r["xs"] for r in kept]
        ybar = mean(y)
        sst = sum((v - ybar) ** 2 for v in y)
        if sst <= 0.0:
            limitation = "outcome is constant; R^2/F/p are undefined and null"
            limitations.append(limitation)
            write_json(out_dir / paths["analysis"], {
                "case_id": case_id, "status": "partial", "error_reason": limitation, "n": n,
                "y_column": y_col, "x_columns": x_cols, "unit": unit_label or None,
                "unit_source": unit_source, "r_squared": None, "f": None, "p": None,
                "limitations": limitations, "warnings": warnings})
            write_text(out_dir / paths["report"], build_report(
                case_id, "partial", unit_label, unit_source, [], {}, {}, None, warnings,
                limitations, y_col, x_cols, n, args.unit, args.order_by, False))
            write_json(out_dir / "result.json", {
                "case_id": case_id, "status": "partial", "script_version": VERSION,
                "analysis": paths["analysis"], "report": paths["report"],
                "audit": paths["audit"], "residuals": paths["residuals"], "plots": None,
                "script": paths["script"], "warnings": warnings, "limitations": limitations,
                "inputs": {"file": meta.get("file"), "sha256": meta.get("sha256")}})
            write_audit_files(out_dir, paths["audit"], audit_rows)
            copy_self(out_dir / paths["script"], __file__)
            return 0
        try:
            fit = ols_fit(X, y)
        except LinearAlgebraError as exc:
            raise SkillFailure("OLS failed: %s" % exc)
        beta, resid, bread, leverage = fit["beta"], fit["resid"], fit["bread"], fit["leverage"]
        sse = sum(e * e for e in resid)
        r2 = max(0.0, min(1.0, 1.0 - sse / sst))
        df_resid = n - p
        mse = sse / df_resid
        rmse = math.sqrt(sse / n)
        residual_sd = math.sqrt(mse)
        fstat = ((sst - sse) / (p - 1)) / mse if mse > 0 else None
        overall_p = f_sf(fstat, p - 1, df_resid) if fstat is not None else None
        perfect = sse <= 1e-12 * max(sst, 1.0)
        status = "ok" if not perfect else "partial"
        if perfect:
            limitations.append("perfect fit: residual SSE ~ 0; SE and test statistics null")
        ysd = sd(y)
        x_sds = [sd([r["xs"][j] for r in kept]) for j in range(len(x_cols))]
        crit = t_ppf(1.0 - (1.0 - args.ci_level) / 2.0, df_resid)
        coef = []
        names = ["intercept"] + list(x_cols)
        for j, name in enumerate(names):
            est = beta[j]
            if perfect:
                se = c = t = pv = lo = hi = None
            else:
                se = math.sqrt(mse * bread[j][j])
                t = est / se if se > 0 else None
                pv = t_sf_two_sided(t, df_resid) if t is not None else None
                lo, hi = est - crit * se, est + crit * se
            coef.append({"term": name, "estimate": est, "se": se, "t": t, "p": pv,
                         "ci_lower": lo, "ci_upper": hi, "df": df_resid})
        for j, name in enumerate(x_cols, start=1):
            if ysd and x_sds[j - 1]:
                coef[j]["standardized_beta"] = beta[j] * x_sds[j - 1] / ysd
        hc3_present = False
        if not perfect:
            w = [e * e / ((1.0 - h) ** 2) if h < 1.0 else 0.0 for e, h in zip(resid, leverage)]
            for j in range(p):
                # full HC3 sandwich: bread * (X' diag(w) X) * bread, element (j, j)
                var_jj = 0.0
                for k in range(p):
                    for l in range(p):
                        mkl = sum(X[i][k] * w[i] * X[i][l] for i in range(n))
                        var_jj += bread[j][k] * mkl * bread[l][j]
                se_h = math.sqrt(var_jj)
                t_h = beta[j] / se_h if se_h > 0 else None
                coef[j]["hc3_se"] = se_h
                coef[j]["hc3_t"] = t_h
                coef[j]["hc3_p"] = t_sf_two_sided(t_h, df_resid) if t_h is not None else None
                coef[j]["hc3_ci_lower"] = beta[j] - crit * se_h
                coef[j]["hc3_ci_upper"] = beta[j] + crit * se_h
            hc3_present = True
        # diagnostics
        fitted = fit["fitted"]
        rmean, rsd = mean(resid), sd(resid)
        resid_summary = describe(resid, args.ci_level)
        sw = shapiro_wilk(resid)
        resid2 = [e * e for e in resid]
        try:
            aux = ols_fit(X, resid2)
            ssr_aux = 1.0 - sum(e * e for e in aux["resid"]) / sum(
                (v - mean(resid2)) ** 2 for v in resid2)
            lm = n * ssr_aux
            bp = {"lm": lm, "df": p - 1, "p": chi2_sf(lm, p - 1)}
        except LinearAlgebraError:
            bp = {"lm": None, "df": p - 1, "p": None, "note": "auxiliary regression failed"}
        dw = (sum((resid[i] - resid[i - 1]) ** 2 for i in range(1, n)) / sse) if sse > 0 else None
        vif = {}
        if len(x_cols) > 1:
            for j, name in enumerate(x_cols):
                Xj = [[1.0] + [r["xs"][k] for k in range(len(x_cols)) if k != j] for r in kept]
                yj = [r["xs"][j] for r in kept]
                try:
                    fj = ols_fit(Xj, yj)
                    ybar_j = mean(yj)
                    sstj = sum((v - ybar_j) ** 2 for v in yj)
                    ssej = sum(e * e for e in fj["resid"])
                    rj2 = 1.0 - ssej / sstj if sstj > 0 else 0.0
                    vif[name] = 1.0 / (1.0 - rj2) if rj2 < 1.0 else None
                except LinearAlgebraError:
                    vif[name] = None
        cooks = []
        flagged = []
        for i in range(n):
            h = leverage[i]
            r_int = (resid[i] / math.sqrt(mse * (1.0 - h))
                     if (not perfect and h < 1.0 and mse > 0) else None)
            d_cook = (r_int * r_int / p) * (h / (1.0 - h)) if h < 1.0 and not perfect else None
            flags = []
            if h > 2.0 * p / n:
                flags.append("high_leverage")
            if r_int is not None and abs(r_int) > 2.0:
                flags.append("large_studentized_residual")
            if d_cook is not None and d_cook > 4.0 / n:
                flags.append("high_cooks_d")
            rec = {"row": kept[i]["row"], "y": y[i], "fitted": fitted[i], "residual": resid[i],
                   "studentized_residual": r_int,
                   "leverage": h, "cooks_d": d_cook, "flags": flags}
            if flags:
                flagged.append({"row": kept[i]["row"], "flags": flags})
            cooks.append(rec)
        corr = None
        try:
            columns = [[r["y"] for r in kept]] + [[r["xs"][j] for r in kept] for j in range(len(x_cols))]
            corr = correlation_summary([y_col] + list(x_cols), columns)
        except Exception:
            corr = None
        make_svg_plots(fitted, resid, out_dir / paths["plots"])
        fitstats = {"r_squared": r2, "adj_r_squared": 1.0 - (1.0 - r2) * (n - 1) / df_resid,
                    "f": fstat, "df1": p - 1, "df2": df_resid, "p": overall_p,
                    "sst": sst, "ssr": sst - sse, "sse": sse, "rmse": rmse,
                    "residual_sd": residual_sd}
        resid_diag = {"summary": resid_summary, "shapiro_wilk": sw, "breusch_pagan": bp,
                      "durbin_watson": dw, "vif": vif,
                      "flagged_observations": flagged}
        report = build_report(case_id, status, unit_label, unit_source, coef, fitstats,
                              resid_diag, corr, warnings, limitations, y_col, x_cols, n,
                              args.unit, args.order_by, hc3_present)
        analysis_obj = {
            "case_id": case_id, "status": status,
            "design": "OLS with intercept (Householder QR)",
            "y_column": y_col, "x_columns": list(x_cols), "n": n, "parameters": p,
            "unit": unit_label or None, "unit_source": unit_source,
            "unit_column": args.unit or None,
            "r_squared": r2, "adj_r_squared": fitstats["adj_r_squared"],
            "f": fstat, "df1": p - 1, "df2": df_resid, "p": overall_p,
            "rmse": rmse, "residual_sd": residual_sd,
            "coefficients": coef, "overall_fit": fitstats,
            "residual_diagnostics": resid_diag, "correlation": corr,
            "input": meta, "warnings": warnings, "limitations": limitations,
        }
        write_json(out_dir / paths["analysis"], analysis_obj)
        write_text(out_dir / paths["report"], report)
        write_audit_files(out_dir, paths["audit"], audit_rows)
        copy_self(out_dir / paths["script"], __file__)
        with open(out_dir / paths["residuals"], "w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["row", "unit", "y", "fitted", "residual", "studentized_residual",
                        "leverage", "cooks_d", "flags"])
            for rec, src in zip(cooks, kept):
                w.writerow([rec["row"], src["unit"] or "", fmt(rec["y"]), fmt(rec["fitted"]),
                            fmt(rec["residual"]), fmt(rec["studentized_residual"]),
                            fmt(rec["leverage"]), fmt(rec["cooks_d"]),
                            "|".join(rec["flags"])])
        write_json(out_dir / "result.json", {
            "case_id": case_id, "status": status, "script_version": VERSION,
            "analysis": paths["analysis"], "report": paths["report"],
            "audit": paths["audit"], "residuals": paths["residuals"],
            "plots": paths["plots"], "script": paths["script"],
            "warnings": warnings, "limitations": limitations,
            "inputs": {"file": meta.get("file"), "sha256": meta.get("sha256")}})
        return 0
    except SkillFailure as exc:
        write_failed_result(out_dir, case_id, str(exc), paths, limitations, warnings)
    except Exception as exc:  # defensive: never leak an uncaught traceback
        write_failed_result(out_dir, case_id, "unexpected failure: %s: %s"
                            % (type(exc).__name__, exc), paths, limitations, warnings)
    return 2

if __name__ == "__main__":
    sys.exit(main())
