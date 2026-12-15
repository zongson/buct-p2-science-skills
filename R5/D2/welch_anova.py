#!/usr/bin/env python3
"""One-way Welch ANOVA for three or more independent groups with multiplicity control.

Reads a long table (CSV/TSV/semicolon, decimal comma supported, or SQLite table
via read-only URI), audits missing/duplicate/unit-conflict rows, reports group
descriptives and assumption diagnostics, computes Welch (1951) one-way ANOVA,
and runs all pairwise Welch t tests with Holm, Benjamini-Hochberg, Bonferroni,
or no multiplicity adjustment. Standard library only; no network.

Usage:
    python welch_anova.py --input data.csv --group group --value y --out out
    python welch_anova.py --input trial.sqlite --table obs --where '{"batch":1}' \
        --group arm --value score --correction holm --out out
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import io
import json
import math
import os
import re
import sqlite3
import sys
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from pathlib import Path

VERSION = "1.0.0"
MISSING_TOKENS = {"", "na", "nan", "null", "none", "n/a", "missing", "."}
GROUP_CANDIDATES = ("group", "arm", "treatment", "condition", "trt", "cohort",
                    "class", "category", "variety", "cultivar", "species", "type")
VALUE_CANDIDATES = ("value", "outcome", "response", "measure", "result", "score",
                    "response_value", "strength", "mpa", "y")
UNIT_CANDIDATES = ("sample_id", "subject_id", "specimen_id", "unit_id", "pair_id",
                   "probe_id", "coupon", "specimen", "probe", "participant_id")
ALLOWED_SQLITE_ACTIONS = {
    sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE,
}
BLOCKED_SQLITE_FUNCTIONS = {"load_extension", "writefile", "readfile", "edit", "fts3_tokenizer"}


# --------------------------------------------------------------- basic helpers
def die(msg, code=2):
    sys.stderr.write("ERROR: " + msg + "\n")
    sys.exit(code)


def read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, obj):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, indent=2)
        fh.write("\n")


def sha256_file(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def is_missing(s):
    return s is None or str(s).strip().lower() in MISSING_TOKENS


def to_float(s):
    if s is None:
        return None
    if isinstance(s, (int, float)):
        v = float(s)
        return v if math.isfinite(v) else None
    t = str(s).strip().replace("\u2212", "-").replace("\u00a0", "").replace(" ", "")
    if t.lower() in MISSING_TOKENS:
        return None
    try:
        v = float(t)
    except (TypeError, ValueError):
        if t.count(",") and not t.count("."):
            try:
                v = float(t.replace(",", "."))
            except ValueError:
                return None
        elif t.count(",") and t.count("."):
            if t.rfind(",") > t.rfind("."):
                t = t.replace(".", "").replace(",", ".")
            else:
                t = t.replace(",", "")
            try:
                v = float(t)
            except (TypeError, ValueError):
                return None
        else:
            return None
    return v if math.isfinite(v) else None


def fmt(x, nd=10):
    if x is None:
        return "NA"
    if isinstance(x, float):
        if x == 0.0:
            x = 0.0
        return ("%." + str(nd) + "g") % x
    return str(x)


def us(unit):
    return (" " + unit) if unit else ""


UNIT_LABEL_KEYS = ("measurement_unit", "value_unit", "outcome_unit")


def _unit_token(value):
    return re.sub(r"\s+", "", str(value)).casefold()


def resolve_unit_label(args, case, unit_col, header, task_path):
    """Resolve the physical measurement-unit label.

    ``--unit`` names the experimental-unit identifier column (e.g. ``specimen``)
    while ``case.json`` may carry the physical measurement unit (e.g. ``MPa``).
    A legacy ``case.json`` key ``unit`` is honoured only when its value is not the
    experimental-unit column name; otherwise the collision is reported and no
    column name is rendered as a physical unit.

    Returns ``(unit_label, source, ambiguity_warning_or_None)``.
    """
    if args.expected_unit:
        return str(args.expected_unit).strip(), "--expected-unit", None
    for key in UNIT_LABEL_KEYS:
        value = case.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip(), "case.json:" + key, None
    legacy = case.get("unit")
    if isinstance(legacy, str) and legacy.strip():
        unit_norm = _unit_token(legacy)
        collision = None
        for cand in (args.unit, unit_col):
            if cand and _unit_token(cand) == unit_norm:
                collision = cand
                break
        if collision is None and header:
            header_map = {_unit_token(h): h for h in header}
            reserved = {_unit_token(c) for c in UNIT_CANDIDATES}
            if unit_norm in header_map and unit_norm in reserved:
                collision = header_map[unit_norm]
        if collision is None:
            return legacy.strip(), "case.json:unit", None
        return "", "case.json:unit(ambiguous)", (
            "case.json key \"unit\" holds %r, which is the experimental-unit identifier "
            "column (%r), not a physical measurement unit; it was not consumed as a "
            "measurement unit. Use case.json \"measurement_unit\" or --expected-unit for "
            "the physical measurement unit." % (legacy.strip(), collision))
    guessed = guess_unit_from_task(task_path)
    if guessed:
        return guessed, "task.md", None
    return "", "unspecified", None


# ------------------------------------------------------------ distributions
def _betacf(a, b, x):
    maxit, eps, fpmin = 400, 3e-16, 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c = 1.0
    d = 1.0 - qab * x / qap
    if abs(d) < fpmin:
        d = fpmin
    d = 1.0 / d
    h = d
    for m in range(1, maxit + 1):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        if abs(d) < fpmin:
            d = fpmin
        c = 1.0 + aa / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        de = d * c
        h *= de
        if abs(de - 1.0) < eps:
            break
    return h


def _betai(a, b, x):
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    bt = math.exp(math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                  + a * math.log(x) + b * math.log(1.0 - x))
    if x < (a + 1.0) / (a + b + 2.0):
        return bt * _betacf(a, b, x) / a
    return 1.0 - bt * _betacf(b, a, 1.0 - x) / b


def t_two_sided_p(t, df):
    if t is None or df is None or df <= 0:
        return None
    if t == 0.0:
        return 1.0
    if math.isinf(t):
        return 0.0
    return max(0.0, min(1.0, _betai(df / 2.0, 0.5, df / (df + t * t))))


def t_cdf(x, df):
    if df <= 0:
        raise ValueError("df must be positive")
    if x == 0.0:
        return 0.5
    ib = _betai(df / 2.0, 0.5, df / (df + x * x))
    return 1.0 - 0.5 * ib if x > 0 else 0.5 * ib


def t_ppf(p, df):
    if not (0.0 < p < 1.0):
        raise ValueError("p must be in (0,1)")
    if p == 0.5:
        return 0.0
    if p < 0.5:
        return -t_ppf(1.0 - p, df)
    lo, hi = 0.0, 1.0
    while t_cdf(hi, df) < p:
        hi *= 2.0
        if hi > 1e12:
            break
    for _ in range(200):
        mid = 0.5 * (lo + hi)
        if t_cdf(mid, df) < p:
            lo = mid
        else:
            hi = mid
        if hi - lo < 1e-13 * max(1.0, hi):
            break
    return 0.5 * (lo + hi)


def f_sf_p(f_value, df1, df2):
    if f_value is None or df1 is None or df2 is None or df1 <= 0 or df2 <= 0:
        return None
    if f_value <= 0.0:
        return 1.0
    if math.isinf(f_value):
        return 0.0
    z = df2 / (df2 + df1 * f_value)
    return max(0.0, min(1.0, _betai(df2 / 2.0, df1 / 2.0, z)))


def _norm_ppf(p):
    if p <= 0.0 or p >= 1.0:
        raise ValueError("p out of (0,1)")
    a = [-3.969683028665376e+01, 2.209460984245205e+02, -2.759285104469687e+02,
         1.383577518672690e+02, -3.066479806614716e+01, 2.506628277459239e+00]
    b = [-5.447609879822406e+01, 1.615858368580409e+02, -1.556989798598866e+02,
         6.680131188771972e+01, -1.328068155288572e+01]
    c = [-7.784894002430293e-03, -3.223964580411365e-01, -2.400758277161838e+00,
         -2.549732539343734e+00, 4.374664141464968e+00, 2.938163982698783e+00]
    d = [7.784695709041462e-03, 3.224671290700398e-01, 2.445134137142996e+00,
         3.754408661907416e+00]
    plow, phigh = 0.02425, 1.0 - 0.02425
    if p < plow:
        q = math.sqrt(-2.0 * math.log(p))
        return (((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    if p > phigh:
        q = math.sqrt(-2.0 * math.log(1.0 - p))
        return -(((((c[0] * q + c[1]) * q + c[2]) * q + c[3]) * q + c[4]) * q + c[5]) / \
               ((((d[0] * q + d[1]) * q + d[2]) * q + d[3]) * q + 1.0)
    q = p - 0.5
    r = q * q
    return (((((a[0] * r + a[1]) * r + a[2]) * r + a[3]) * r + a[4]) * r + a[5]) * q / \
           (((((b[0] * r + b[1]) * r + b[2]) * r + b[3]) * r + b[4]) * r + 1.0)


def shapiro_wilk(xs):
    """Shapiro-Wilk W and p (Royston 1995 approximation; compatible with previous D2 code)."""
    n = len(xs)
    if n < 3:
        return {"n": n, "W": None, "p": None, "note": "n<3"}
    if n > 5000:
        return {"n": n, "W": None, "p": None, "note": "n>5000 not supported"}
    s = sorted(xs)
    if s[0] == s[-1]:
        return {"n": n, "W": None, "p": None, "note": "all values identical"}
    m = [_norm_ppf((i - 0.375) / (n + 0.25)) for i in range(1, n + 1)]
    mtm = sum(x * x for x in m)
    c = [x / math.sqrt(mtm) for x in m]
    if n == 3:
        a = [-math.sqrt(2.0) / 2.0, 0.0, math.sqrt(2.0) / 2.0]
        num = sum(a[i] * s[i] for i in range(n))
        mm = mean(s)
        den = sum((x - mm) ** 2 for x in s)
        if den == 0:
            return {"n": n, "W": None, "p": None, "note": "zero variance"}
        W = max(0.75, min(1.0, num * num / den))
        pv = max(0.0, min(1.0, 1.0 - 6.0 / math.pi * math.acos(math.sqrt(W))))
        return {"n": n, "W": W, "p": pv}
    u = n ** -0.5
    an = c[n - 1] + 0.221157 * u - 0.147981 * u ** 2 - 2.071190 * u ** 3 \
        + 4.434685 * u ** 4 - 2.706056 * u ** 5
    anm1 = c[n - 2] + 0.042981 * u - 0.293762 * u ** 2 - 1.752461 * u ** 3 \
        + 5.682633 * u ** 4 - 3.582633 * u ** 5
    if n <= 5:
        phi = (mtm - 2 * m[n - 1] ** 2) / (1.0 - 2.0 * an ** 2)
    else:
        phi = (mtm - 2 * m[n - 1] ** 2 - 2 * m[n - 2] ** 2) / \
              (1.0 - 2.0 * an ** 2 - 2.0 * anm1 ** 2)
    a = [x / math.sqrt(phi) for x in m]
    if n > 5:
        a[n - 2] = anm1
        a[1] = -anm1
    a[n - 1] = an
    a[0] = -an
    num = sum(a[i] * s[i] for i in range(n))
    mm = mean(s)
    den = sum((x - mm) ** 2 for x in s)
    if den == 0:
        return {"n": n, "W": None, "p": None, "note": "zero variance"}
    W = min(num * num / den, 1.0)
    if n <= 11:
        uu = float(n)
        gamma = -2.273 + 0.459 * uu
        mu = 0.5440 - 0.39978 * uu + 0.025054 * uu ** 2 - 0.0006714 * uu ** 3
        sigma = math.exp(1.3822 - 0.77857 * uu + 0.062767 * uu ** 2 - 0.0020322 * uu ** 3)
        inner = gamma - math.log(1.0 - W) if W < 1.0 else gamma - (-700.0)
        if inner <= 0.0:
            return {"n": n, "W": W, "p": None, "note": "p not computable"}
        gW = -math.log(inner)
    else:
        ul = math.log(n)
        mu = -1.5861 - 0.31082 * ul - 0.083751 * ul ** 2 + 0.0038915 * ul ** 3
        sigma = math.exp(-0.4803 - 0.082676 * ul + 0.0030302 * ul ** 2)
        gW = math.log(max(1.0 - W, 1e-300))
    z = (gW - mu) / sigma
    pv = 0.5 * math.erfc(z / math.sqrt(2.0))
    return {"n": n, "W": W, "p": pv}


# ------------------------------------------------------------- summary stats
def mean(xs):
    return sum(xs) / len(xs) if xs else None


def median(xs):
    n = len(xs)
    if n == 0:
        return None
    s = sorted(xs)
    if n % 2:
        return s[n // 2]
    return 0.5 * (s[n // 2 - 1] + s[n // 2])


def sample_var(xs):
    n = len(xs)
    if n < 2:
        return None
    m = mean(xs)
    return sum((x - m) ** 2 for x in xs) / (n - 1)


def sd(xs):
    v = sample_var(xs)
    return None if v is None else math.sqrt(v)


def quantile_linear(xs, q):
    s = sorted(xs)
    n = len(s)
    if n == 0:
        return None
    if n == 1:
        return s[0]
    h = (n - 1) * q
    lo = int(math.floor(h))
    hi = min(lo + 1, n - 1)
    return s[lo] + (h - lo) * (s[hi] - s[lo])


def skew_kurt(xs):
    n = len(xs)
    if n < 3:
        return {"skewness": None, "excess_kurtosis": None}
    m = mean(xs)
    m2 = sum((x - m) ** 2 for x in xs) / n
    if m2 == 0:
        return {"skewness": None, "excess_kurtosis": None}
    m3 = sum((x - m) ** 3 for x in xs) / n
    m4 = sum((x - m) ** 4 for x in xs) / n
    return {"skewness": m3 / m2 ** 1.5, "excess_kurtosis": m4 / m2 ** 2 - 3.0}


def describe_group(xs, unit_label="", ci_level=0.95):
    n = len(xs)
    out = OrderedDict()
    out["n"] = n
    if n == 0:
        for key in ("mean", "sd", "se", "median", "min", "max", "q1", "q3",
                    "skewness", "excess_kurtosis", "ci_low", "ci_high",
                    "n_outliers_tukey", "zero_variance"):
            out[key] = None
        return out
    m = mean(xs)
    v = sample_var(xs)
    s = None if v is None else math.sqrt(v)
    out["mean"] = m
    out["sd"] = s
    out["se"] = (s / math.sqrt(n)) if s is not None else None
    out["median"] = median(xs)
    out["min"] = min(xs)
    out["max"] = max(xs)
    out["q1"] = quantile_linear(xs, 0.25)
    out["q3"] = quantile_linear(xs, 0.75)
    sk = skew_kurt(xs)
    out["skewness"] = sk["skewness"]
    out["excess_kurtosis"] = sk["excess_kurtosis"]
    if n >= 2 and s is not None:
        crit = t_ppf(1.0 - (1.0 - ci_level) / 2.0, n - 1)
        out["ci_low"] = m - crit * out["se"]
        out["ci_high"] = m + crit * out["se"]
    else:
        out["ci_low"] = None
        out["ci_high"] = None
    iqr = out["q3"] - out["q1"] if out["q1"] is not None else None
    if iqr is not None:
        lo, hi = out["q1"] - 1.5 * iqr, out["q3"] + 1.5 * iqr
        out["outlier_fences"] = {"low": lo, "high": hi}
        out["n_outliers_tukey"] = sum(1 for x in xs if x < lo or x > hi)
    else:
        out["outlier_fences"] = None
        out["n_outliers_tukey"] = 0
    out["zero_variance"] = bool(s is not None and s == 0.0)
    out["unit"] = unit_label or None
    out["ci_level"] = ci_level
    return out


def brown_forsythe(groups, group_order):
    devs = []
    for g in group_order:
        med = median(groups[g])
        devs.append([abs(x - med) for x in groups[g]])
    k = len(group_order)
    ns = [len(d) for d in devs]
    n_total = sum(ns)
    if k < 2 or n_total <= k:
        return {"method": "Brown-Forsythe (median-centered Levene)",
                "F": None, "df1": k - 1, "df2": n_total - k, "p": None,
                "center": "median", "note": "insufficient groups or residual df"}
    means = [mean(d) for d in devs]
    grand = mean([x for d in devs for x in d])
    ssb = sum(ns[i] * (means[i] - grand) ** 2 for i in range(k))
    ssw = sum(sum((x - means[i]) ** 2 for x in devs[i]) for i in range(k))
    df1, df2 = k - 1, n_total - k
    if ssw <= 0.0:
        return {"method": "Brown-Forsythe (median-centered Levene)",
                "F": None, "df1": df1, "df2": df2, "p": None,
                "center": "median", "note": "zero within-group deviation variance"}
    F = (ssb / df1) / (ssw / df2)
    return {"method": "Brown-Forsythe (median-centered Levene)",
            "F": F, "df1": df1, "df2": df2, "p": f_sf_p(F, df1, df2), "center": "median"}


def welch_anova_core(groups, group_order):
    k = len(group_order)
    ns = [len(groups[g]) for g in group_order]
    means = [mean(groups[g]) for g in group_order]
    variances = [sample_var(groups[g]) for g in group_order]
    zero_groups = [g for g, v in zip(group_order, variances) if v == 0.0]
    if any(v is None for v in variances):
        return {"F": None, "df1": k - 1, "df2": None, "p": None, "degenerate": True,
                "note": "at least one group has fewer than 2 observations"}
    if zero_groups:
        return {"F": None, "df1": k - 1, "df2": None, "p": None, "degenerate": True,
                "zero_variance_groups": zero_groups,
                "note": "zero variance within group(s) %r; Welch ANOVA divides by group variance and is undefined" % zero_groups}
    weights = [ns[i] / variances[i] for i in range(k)]
    wsum = sum(weights)
    if wsum <= 0.0 or not math.isfinite(wsum):
        return {"F": None, "df1": k - 1, "df2": None, "p": None, "degenerate": True,
                "note": "non-finite or zero sum of Welch weights"}
    wgrand = sum(weights[i] * means[i] for i in range(k)) / wsum
    term = sum(((1.0 - weights[i] / wsum) ** 2) / (ns[i] - 1) for i in range(k))
    if term <= 0.0 or not math.isfinite(term):
        return {"F": None, "df1": k - 1, "df2": None, "p": None, "degenerate": True,
                "note": "Welch-Satterthwaite variance term is zero or non-finite"}
    numerator = sum(weights[i] * (means[i] - wgrand) ** 2 for i in range(k)) / (k - 1)
    denominator = 1.0 + (2.0 * (k - 2.0) / (k * k - 1.0)) * term
    F = numerator / denominator
    df1 = k - 1
    df2 = (k * k - 1.0) / (3.0 * term)
    p = f_sf_p(F, df1, df2)
    # Descriptive classical sum-of-squares effect sizes (not used in Welch F).
    n_total = sum(ns)
    grand_arith = sum(ns[i] * means[i] for i in range(k)) / n_total
    ssb = sum(ns[i] * (means[i] - grand_arith) ** 2 for i in range(k))
    ssw = sum(sum((x - means[i]) ** 2 for x in groups[group_order[i]]) for i in range(k))
    sst = ssb + ssw
    eta2 = (ssb / sst) if sst > 0.0 else None
    msw = (ssw / (n_total - k)) if n_total > k else None
    if msw is not None and (sst + msw) > 0.0:
        omega2 = max(0.0, (ssb - (k - 1) * msw) / (sst + msw))
    else:
        omega2 = None
    return {
        "F": F, "df1": df1, "df2": df2, "p": p, "degenerate": False,
        "weighted_grand_mean": wgrand, "arithmetic_grand_mean": grand_arith,
        "effect_size": {
            "eta_squared": eta2,
            "omega_squared": omega2,
            "note": "descriptive classical SS-based effect sizes; Welch F uses weights n_i/s_i^2 and does not partition these SS",
        },
    }


def pairwise_welch(a, b, label_a, label_b, ci_level=0.95, alpha=0.05, m_tests=1):
    na, nb = len(a), len(b)
    ma, mb = mean(a), mean(b)
    va, vb = sample_var(a), sample_var(b)
    diff = mb - ma
    se2 = va / na + vb / nb
    out = {
        "group_a": label_a, "group_b": label_b, "direction": "group_b - group_a",
        "n_a": na, "n_b": nb, "mean_a": ma, "mean_b": mb,
        "mean_diff_b_minus_a": diff,
    }
    if se2 <= 0.0:
        out.update({
            "se": 0.0, "df": None, "t": None, "p_raw": None,
            "ci_low": diff, "ci_high": diff,
            "ci_bonferroni_low": diff, "ci_bonferroni_high": diff,
            "cohens_d": None, "hedges_g": None, "degenerate": True,
            "note": "zero standard error for this pair; Welch t test undefined",
        })
        return out
    se = math.sqrt(se2)
    term_a = (va / na) ** 2 / (na - 1) if va > 0 else 0.0
    term_b = (vb / nb) ** 2 / (nb - 1) if vb > 0 else 0.0
    denom = term_a + term_b
    if denom <= 0.0:
        out.update({
            "se": se, "df": None, "t": None, "p_raw": None,
            "ci_low": diff, "ci_high": diff,
            "ci_bonferroni_low": diff, "ci_bonferroni_high": diff,
            "cohens_d": None, "hedges_g": None, "degenerate": True,
            "note": "Welch-Satterthwaite denominator is zero; t test undefined",
        })
        return out
    df = se2 * se2 / denom
    tstat = diff / se
    p_raw = t_two_sided_p(tstat, df)
    crit = t_ppf(1.0 - (1.0 - ci_level) / 2.0, df)
    crit_b = t_ppf(1.0 - (1.0 - ci_level) / (2.0 * max(1, m_tests)), df)
    sp2 = ((na - 1) * va + (nb - 1) * vb) / (na + nb - 2)
    if sp2 > 0.0:
        sp = math.sqrt(sp2)
        d = diff / sp
        j = 1.0 - 3.0 / (4.0 * (na + nb - 2) - 1.0)
        g = d * j
    else:
        d = None
        g = None
    out.update({
        "se": se, "df": df, "t": tstat, "p_raw": p_raw,
        "ci_low": diff - crit * se, "ci_high": diff + crit * se,
        "ci_bonferroni_low": diff - crit_b * se,
        "ci_bonferroni_high": diff + crit_b * se,
        "cohens_d": d, "hedges_g": g, "degenerate": False,
    })
    return out


def adjust_pvalues(pvals, method):
    """Return adjusted p-values in input order. pvals may contain values in [0,1]."""
    m = len(pvals)
    if m == 0:
        return []
    method = method.lower()
    if method == "none":
        return list(pvals)
    if method == "bonferroni":
        return [min(1.0, max(0.0, p) * m) for p in pvals]
    order = sorted(range(m), key=lambda i: (pvals[i], i))
    adjusted = [0.0] * m
    if method == "holm":
        running = 0.0
        for rank, idx in enumerate(order, start=1):
            candidate = min(1.0, max(0.0, pvals[idx]) * (m - rank + 1))
            running = max(running, candidate)
            adjusted[idx] = min(1.0, running)
        return adjusted
    if method in ("bh", "fdr_bh", "benjamini-hochberg"):
        running = 1.0
        for rank in range(m, 0, -1):
            idx = order[rank - 1]
            candidate = min(1.0, max(0.0, pvals[idx]) * m / rank)
            running = min(running, candidate)
            adjusted[idx] = min(1.0, running)
        return adjusted
    raise ValueError("unknown correction method: %s" % method)


# --------------------------------------------------------- input and cleaning
def _detect_delimiter(text):
    lines = [l for l in text.splitlines() if l.strip()][:30]
    if not lines:
        return ","
    best, best_score = ",", (-1, -1)
    for cand in (",", ";", "\t", "|"):
        counts = [l.count(cand) for l in lines]
        c0 = counts[0]
        if c0 <= 0:
            continue
        score = (sum(1 for c in counts if c == c0), c0)
        if score > best_score:
            best, best_score = cand, score
    return best


def quote_ident(name):
    return '"' + name.replace('"', '""') + '"'


def open_sqlite_ro(path):
    p = Path(path)
    conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
    conn.execute("PRAGMA query_only = ON")
    row = conn.execute("PRAGMA query_only").fetchone()
    if not row or int(row[0]) != 1:
        conn.close()
        die("could not enable SQLite PRAGMA query_only")
    return conn


def install_sqlite_authorizer(conn):
    def authorizer(action, arg1, arg2, dbname, source):
        if action not in ALLOWED_SQLITE_ACTIONS:
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_FUNCTION and arg2 and str(arg2).lower() in BLOCKED_SQLITE_FUNCTIONS:
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    conn.set_authorizer(authorizer)


def read_input(path, table=None, where=None):
    p = Path(path)
    if not p.is_file():
        die("input file not found: " + str(path))
    if p.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
        sha_before = sha256_file(p)
        size_before = p.stat().st_size
        try:
            conn = open_sqlite_ro(p)
        except sqlite3.Error as exc:
            die("cannot open SQLite database read-only: %s" % exc)
        try:
            tabs = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            if table is None:
                if len(tabs) != 1:
                    die("SQLite has tables/views %r; pass --table" % tabs)
                table = tabs[0]
            elif table not in tabs:
                die("table %r not found; available: %r" % (table, tabs))
            cols = [r[1] for r in conn.execute("PRAGMA table_info(%s)" % quote_ident(table))]
            if not cols:
                die("could not read columns for SQLite table %r" % table)
            if where and not isinstance(where, dict):
                die("--where must be a JSON object")
            clauses, params = [], []
            for key, val in where.items():
                if key not in cols:
                    die("unknown --where column(s): %r" % key)
                if isinstance(val, list):
                    if not val:
                        die("--where list for %r must not be empty" % key)
                    clauses.append(quote_ident(key) + " IN (" + ", ".join("?" for _ in val) + ")")
                    params.extend(val)
                elif isinstance(val, dict):
                    die("--where supports equality, null, or list values")
                else:
                    clauses.append(quote_ident(key) + " IS ?")
                    params.append(val)
            sql = "SELECT * FROM %s" % quote_ident(table)
            if clauses:
                sql += " WHERE " + " AND ".join(clauses)
            install_sqlite_authorizer(conn)
            cur = conn.execute(sql, params)
            header = [d[0].strip() for d in cur.description]
            body = []
            for row in cur.fetchall():
                out = []
                for v in row:
                    if v is None:
                        out.append("")
                    elif isinstance(v, (bytes, bytearray, memoryview)):
                        out.append(base64.b64encode(bytes(v)).decode("ascii"))
                    else:
                        out.append(str(v))
                body.append(out)
        except sqlite3.DatabaseError as exc:
            conn.close()
            die("SQLite read-only query failed: %s" % exc)
        finally:
            try:
                conn.close()
            except Exception:
                pass
        if sha256_file(p) != sha_before or p.stat().st_size != size_before:
            die("SQLite database changed during read-only read")
        meta = {"file": p.name, "format": "sqlite", "table": table, "where": where or None,
                "sha256": sha_before, "read_only_verified": True}
    else:
        raw = p.read_bytes()
        for enc in ("utf-8-sig", "gb18030", "latin-1"):
            try:
                text = raw.decode(enc)
                break
            except UnicodeDecodeError:
                continue
        else:
            die("cannot decode input text: " + str(path))
        delim = _detect_delimiter(text)
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
        if not rows:
            die("input table is empty: " + str(path))
        header = [h.strip() for h in rows[0]]
        body = [r for r in rows[1:] if any(c.strip() for c in r)]
        meta = {"file": p.name, "format": "csv", "encoding": enc, "delimiter": delim,
                "sha256": sha256_file(p)}
    if len(header) < 2 or "" in header or len(header) != len(set(header)):
        die("input needs >=2 distinct non-empty header names, got: %r" % (header,))
    return header, body, meta


def detect_column(header, candidates, override, what):
    if override:
        if override not in header:
            die("--%s column %r not in header %r" % (what, override, header))
        return override
    low = {h.casefold(): h for h in header}
    for cand in candidates:
        if cand.casefold() in low:
            return low[cand.casefold()]
    for cand in sorted(candidates, key=len, reverse=True):
        if len(cand) < 3:
            continue
        for h in header:
            if cand.casefold() in h.casefold():
                return h
    return None


def guess_unit_from_task(path):
    if not path or not os.path.isfile(path):
        return None
    try:
        text = open(path, encoding="utf-8", errors="replace").read()
    except OSError:
        return None
    unit_pat = r"([A-Za-zµμ%°]+(?:/[A-Za-zµμ0-9]+)?)"
    m = re.search(r"单位\s*(?:为|是|[:：])?\s*" + unit_pat, text)
    if m:
        return m.group(1)
    m = re.search(unit_pat + r"\s*单位", text)
    return m.group(1) if m else None


def find_input(input_arg, case_arg):
    p = Path(input_arg)
    case_path = case_arg
    if p.is_dir():
        if case_path is None and (p / "case.json").is_file():
            case_path = str(p / "case.json")
        cands = [f for f in sorted(p.iterdir()) if f.is_file()
                 and f.suffix.lower() in (".csv", ".tsv", ".txt", ".sqlite", ".sqlite3", ".db")
                 and f.name.lower() not in ("task.md",)]
        if len(cands) == 1:
            return cands[0], case_path
        if not cands:
            die("no data file found in directory: " + str(p))
        die("multiple data files in %s: %r; pass --input <file>" % (p, [c.name for c in cands]))
    return p, case_path


def parse_contract(case, defaults):
    contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else {}
    paths = dict(defaults)
    for key in list(paths):
        spec = contract.get(key)
        val = None
        if isinstance(spec, dict) and isinstance(spec.get("value"), str):
            val = spec["value"]
        elif isinstance(spec, str):
            val = spec
        if val:
            norm = val.replace("\\", "/")
            if os.path.isabs(val) or norm.startswith("/") or ".." in norm.split("/"):
                die("unsafe output_contract path for %s: %r" % (key, val))
            paths[key] = norm
    if len(set(paths.values())) < len(paths):
        die("output_contract paths collide: %r" % (paths,))
    return paths, contract


def add_contract_aliases(contract, result, out_dir):
    if not isinstance(contract, dict):
        return
    files = {f for f in os.listdir(out_dir) if os.path.isfile(os.path.join(out_dir, f))}
    for key, spec in contract.items():
        if key in result:
            continue
        if isinstance(spec, dict) and spec.get("type") == "path":
            val = spec.get("value")
            if isinstance(val, str) and val in files:
                result[key] = val


def copy_self(target):
    src = Path(__file__).resolve()
    data = src.read_bytes()
    if target.exists():
        try:
            if target.read_bytes() == data:
                return
        except OSError:
            pass
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def clean_observations(header, body, group_col, value_col, unit_col, groups_spec):
    gi, vi = header.index(group_col), header.index(value_col)
    ui = header.index(unit_col) if unit_col else None
    audit_rows = []
    valid_records = []

    def cell(row, idx):
        return row[idx].strip() if idx < len(row) else ""

    for i, row in enumerate(body):
        rownum = i + 1
        graw = cell(row, gi)
        vraw = cell(row, vi)
        uraw = cell(row, ui) if ui is not None else None
        entry = OrderedDict()
        entry["row"] = rownum
        entry["action"] = ""
        entry["reason"] = ""
        if uraw is not None:
            entry["unit"] = uraw or None
        entry["group"] = graw or None
        entry["value_raw"] = vraw
        val = to_float(vraw)
        entry["value"] = val
        if is_missing(graw) or is_missing(vraw):
            missing = []
            if is_missing(graw):
                missing.append(group_col)
            if is_missing(vraw):
                missing.append(value_col)
            entry["action"] = "incomplete"
            entry["reason"] = "missing " + "/".join(missing) + "; complete-case exclusion, no imputation"
        elif val is None:
            entry["action"] = "excluded"
            entry["reason"] = "non-numeric value %r" % vraw
        elif ui is not None and is_missing(uraw):
            entry["action"] = "excluded"
            entry["reason"] = "missing unit identifier"
        else:
            entry["action"] = "keep"
            entry["reason"] = "valid observation"
            rec = {"row": rownum, "unit": uraw if ui is not None else None,
                   "group": graw, "value": val, "entry": entry}
            valid_records.append(rec)
        audit_rows.append(entry)

    duplicate_keys = {}
    if ui is not None:
        seen = {}
        for rec in valid_records:
            key = (rec["unit"], rec["group"], round(rec["value"], 12))
            if key in seen:
                rec["entry"]["action"] = "duplicate"
                rec["entry"]["reason"] = "exact duplicate of row %d (same unit, group, and value)" % seen[key]
                rec["duplicate"] = True
            else:
                seen[key] = rec["row"]
                rec["duplicate"] = False
        unique_records = [r for r in valid_records if not r.get("duplicate")]
        by_unit = OrderedDict()
        for rec in unique_records:
            by_unit.setdefault(rec["unit"], []).append(rec)
        conflicts = []
        aggregated = []
        final_records = []
        for unit, recs in by_unit.items():
            groups_seen = sorted({r["group"] for r in recs})
            if len(groups_seen) > 1:
                conflicts.append({
                    "unit": unit, "kind": "cross_group", "groups": groups_seen,
                    "rows": [r["row"] for r in recs],
                })
                for rec in recs:
                    rec["entry"]["action"] = "conflict"
                    rec["entry"]["reason"] = "same unit appears in multiple groups %r; all rows excluded" % groups_seen
                continue
            group = groups_seen[0]
            vals = [r["value"] for r in recs]
            distinct_vals = sorted({round(v, 12) for v in vals})
            if len(distinct_vals) > 1:
                unit_mean = mean(vals)
                aggregated.append({
                    "unit": unit, "group": group, "n_values": len(vals),
                    "mean": unit_mean, "rows": [r["row"] for r in recs],
                })
                for rec in recs:
                    rec["entry"]["reason"] = "valid repeated unit value; averaged to one unit observation"
                final_records.append({
                    "row": recs[0]["row"], "rows": [r["row"] for r in recs],
                    "unit": unit, "group": group, "value": unit_mean,
                    "aggregated": True, "n_values": len(vals),
                })
            else:
                final_records.append({
                    "row": recs[0]["row"], "rows": [r["row"] for r in recs],
                    "unit": unit, "group": group, "value": recs[0]["value"],
                    "aggregated": False, "n_values": len(vals),
                })
        rows_kept = sum(1 for e in audit_rows if e["action"] == "keep")
        counts = {
            "rows_total": len(body),
            "rows_kept": rows_kept,
            "duplicates_removed": sum(1 for e in audit_rows if e["action"] == "duplicate"),
            "incomplete": sum(1 for e in audit_rows if e["action"] == "incomplete"),
            "excluded_invalid": sum(1 for e in audit_rows if e["action"] == "excluded"),
            "conflict_rows": sum(1 for e in audit_rows if e["action"] == "conflict"),
            "aggregated_units": len(aggregated),
            "n_units": len({r["unit"] for r in final_records}),
            "observations_used": len(final_records),
            "rows_not_analysed": len(body) - rows_kept,
        }
        return final_records, audit_rows, conflicts, aggregated, counts

    # Without a unit identifier: retain identical rows because repeated values can be genuine.
    repeated = Counter((r["group"], round(r["value"], 12)) for r in valid_records)
    n_identical = sum(c - 1 for c in repeated.values() if c > 1)
    final_records = [{
        "row": r["row"], "rows": [r["row"]], "unit": None, "group": r["group"],
        "value": r["value"], "aggregated": False, "n_values": 1,
    } for r in valid_records]
    counts = {
        "rows_total": len(body),
        "rows_kept": len(valid_records),
        "duplicates_removed": 0,
        "incomplete": sum(1 for e in audit_rows if e["action"] == "incomplete"),
        "excluded_invalid": sum(1 for e in audit_rows if e["action"] == "excluded"),
        "conflict_rows": 0,
        "aggregated_units": 0,
        "n_units": None,
        "observations_used": len(final_records),
        "rows_not_analysed": len(body) - len(valid_records),
        "identical_group_value_rows_retained": n_identical,
    }
    return final_records, audit_rows, [], [], counts


def _write_text(path, text):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, help="long-format CSV/TSV/SQLite file or directory")
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--case", default=None, help="optional case.json")
    ap.add_argument("--group", default=None, help="group column override")
    ap.add_argument("--value", default=None, help="numeric outcome column override")
    ap.add_argument("--unit", default=None, help="optional experimental-unit identifier column")
    ap.add_argument("--groups", default=None, help="comma-separated group order/subset")
    ap.add_argument("--correction", default="holm",
                    choices=["holm", "bh", "bonferroni", "none"], help="pairwise multiplicity correction")
    ap.add_argument("--alpha", type=float, default=0.05, help="significance level")
    ap.add_argument("--ci-level", type=float, default=0.95, help="confidence level for intervals")
    ap.add_argument("--table", default=None, help="SQLite table/view name")
    ap.add_argument("--where", default=None, help="SQLite equality/list filter as JSON object")
    ap.add_argument("--task", default=None, help="task.md path (optional unit hint)")
    ap.add_argument("--expected-unit", default=None, help="measurement unit label")
    args = ap.parse_args(argv)

    if not (0.0 < args.alpha < 1.0):
        die("--alpha must be in (0,1)")
    if not (0.0 < args.ci_level < 1.0):
        die("--ci-level must be in (0,1)")
    input_path, case_path = find_input(args.input, args.case)
    case = {}
    if case_path:
        try:
            case = read_json(case_path)
        except Exception as exc:
            die("cannot read case json: %s" % exc)
    if not isinstance(case, dict):
        die("case json must contain an object")
    cid = case.get("case_id") or input_path.stem
    out_dir = args.out
    os.makedirs(out_dir, exist_ok=True)
    paths, contract = parse_contract(case, {
        "analysis": "anova.json", "report": "report.md", "audit": "audit.json",
        "plan": "plan.json", "script": "welch_anova.py", "audit_csv": "sorted_audit.csv",
    })
    where = json.loads(args.where) if args.where else None
    header, body, meta = read_input(input_path, table=args.table, where=where)
    group_col = detect_column(header, GROUP_CANDIDATES, args.group, "group")
    value_col = detect_column(header, VALUE_CANDIDATES, args.value, "value")
    if group_col is None:
        die("could not detect group column in %r; pass --group" % header)
    if value_col is None:
        die("could not detect numeric outcome column in %r; pass --value" % header)
    if group_col == value_col:
        die("group and value columns must be distinct")
    unit_col = detect_column(header, UNIT_CANDIDATES, args.unit, "unit")
    if args.unit and unit_col is None:
        die("--unit column %r not in header %r" % (args.unit, header))
    if unit_col in (group_col, value_col):
        die("unit column must be distinct from group and value columns")
    unit_label, unit_source, unit_ambiguity = resolve_unit_label(
        args, case, unit_col, header, args.task or str(Path(input_path).parent / "task.md"))

    warnings, limitations = [], []
    if unit_ambiguity:
        warnings.append(unit_ambiguity)
        limitations.append("measurement unit not specified; values are reported in outcome "
                           "units without a unit symbol (case.json \"unit\" was an "
                           "experimental-unit column name, not a physical unit)")
    final_records, audit_rows, conflicts, aggregated, counts = clean_observations(
        header, body, group_col, value_col, unit_col, args.groups)
    if counts.get("identical_group_value_rows_retained", 0):
        warnings.append("%d rows repeat an existing (group, value) pair and were retained because no --unit identifier was supplied"
                        % counts["identical_group_value_rows_retained"])
    if conflicts:
        warnings.append("%d unit(s) appear in multiple groups and were excluded" % len(conflicts))
    if aggregated:
        warnings.append("%d unit(s) had repeated distinct values within one group and were averaged to unit-level observations"
                        % len(aggregated))
    if unit_col:
        limitations.append("Repeated unit identifiers are assumed to be technical/measurement repeats; unit values within a group are averaged and cross-group units are excluded")
    if not unit_label and not unit_ambiguity:
        limitations.append("measurement unit not specified; values are reported in outcome units without a unit symbol")

    if not final_records:
        die("no valid observations remain after cleaning; nothing to analyse")

    observed_order = []
    for rec in final_records:
        if rec["group"] not in observed_order:
            observed_order.append(rec["group"])
    if args.groups:
        requested = [g.strip() for g in args.groups.split(",") if g.strip()]
        if not requested or len(requested) != len(set(requested)):
            die("--groups must be a non-empty comma-separated list of distinct group labels")
        missing = [g for g in requested if g not in observed_order]
        if missing:
            die("requested group(s) not found after cleaning: %r; observed: %r" % (missing, observed_order))
        dropped = [g for g in observed_order if g not in set(requested)]
        if dropped:
            dropped_set = set(dropped)
            n_dropped_rows = sum(1 for e in audit_rows
                                 if e.get("action") == "keep" and e.get("group") in dropped_set)
            final_records = [r for r in final_records if r["group"] not in dropped_set]
            counts["rows_excluded_by_groups_filter"] = n_dropped_rows
            counts["observations_used"] = len(final_records)
            limitations.append("--groups excluded group(s) %r (%d kept rows) from analysis"
                               % (dropped, n_dropped_rows))
            warnings.append("group(s) %r excluded by the explicit --groups subset" % dropped)
        group_order = requested
    else:
        group_order = observed_order

    raw_groups = OrderedDict((g, []) for g in group_order)
    for rec in final_records:
        raw_groups[rec["group"]].append(rec["value"])

    descriptive = OrderedDict()
    diagnostics_shapiro = OrderedDict()
    outliers_total = 0
    for g in group_order:
        xs = raw_groups[g]
        desc = describe_group(xs, unit_label, args.ci_level)
        descriptive[g] = desc
        diagnostics_shapiro[g] = shapiro_wilk(xs)
        outliers_total += desc.get("n_outliers_tukey") or 0

    insufficient = [g for g in group_order if len(raw_groups[g]) < 2]
    test_groups = [g for g in group_order if len(raw_groups[g]) >= 2]
    if insufficient:
        limitations.append("group(s) %r have n<2 and are described but excluded from inferential testing" % insufficient)
    if len(test_groups) < 3:
        limitations.append("Welch ANOVA requires at least 3 groups with n>=2; found %d. Use analyze.py for two-group comparisons." % len(test_groups))
        status = "partial"
        welch = {
            "method": "Welch one-way ANOVA (Welch 1951)",
            "F": None, "df1": len(test_groups) - 1 if test_groups else 0,
            "df2": None, "p": None, "alpha": args.alpha, "reject_null": None,
            "degenerate": True,
            "note": "fewer than three analysable groups with n>=2",
        }
        posthoc = {
            "method": "pairwise Welch t tests (two-sided)",
            "correction": args.correction, "alpha": args.alpha,
            "m_comparisons": 0, "m_valid_p_values": 0, "comparisons": [],
            "note": "not computed because fewer than three analysable groups remain",
        }
        bf = brown_forsythe(raw_groups, group_order)
    else:
        test_groups_map = OrderedDict((g, raw_groups[g]) for g in test_groups)
        welch_core = welch_anova_core(test_groups_map, test_groups)
        welch = OrderedDict()
        welch["method"] = "Welch one-way ANOVA (Welch 1951)"
        for key in ("F", "df1", "df2", "p", "degenerate", "note",
                    "weighted_grand_mean", "arithmetic_grand_mean", "effect_size",
                    "zero_variance_groups"):
            if key in welch_core:
                welch[key] = welch_core[key]
        welch["alpha"] = args.alpha
        if welch.get("p") is not None:
            welch["reject_null"] = bool(welch["p"] < args.alpha)
        else:
            welch["reject_null"] = None
            warnings.append("Welch ANOVA was not computed: %s" % welch.get("note", "degenerate data"))
        bf = brown_forsythe(raw_groups, group_order)

        # Pairwise Welch t tests + multiplicity adjustment.
        pairs = []
        for i in range(len(test_groups)):
            for j in range(i + 1, len(test_groups)):
                ga, gb = test_groups[i], test_groups[j]
                m_planned = len(test_groups) * (len(test_groups) - 1) // 2
                comp = pairwise_welch(raw_groups[ga], raw_groups[gb], ga, gb,
                                      ci_level=args.ci_level, alpha=args.alpha,
                                      m_tests=m_planned)
                pairs.append(comp)
        valid_idx = [i for i, c in enumerate(pairs) if c.get("p_raw") is not None]
        if valid_idx:
            adjusted = adjust_pvalues([pairs[i]["p_raw"] for i in valid_idx], args.correction)
            for i, adj in zip(valid_idx, adjusted):
                pairs[i]["p_adjusted"] = adj
                pairs[i]["reject_at_alpha"] = bool(adj < args.alpha)
            if len(valid_idx) < len(pairs):
                limitations.append("%d pairwise comparison(s) were untestable (degenerate SE/df); multiplicity correction used the %d valid p-values"
                                   % (len(pairs) - len(valid_idx), len(valid_idx)))
        for i, c in enumerate(pairs):
            if c.get("p_raw") is None:
                c["p_adjusted"] = None
                c["reject_at_alpha"] = None
        posthoc = {
            "method": "pairwise Welch t tests (two-sided); unadjusted and Bonferroni simultaneous CIs",
            "direction": "group_b - group_a in listed order",
            "correction": args.correction,
            "alpha": args.alpha,
            "ci_level": args.ci_level,
            "m_comparisons": len(pairs),
            "m_valid_p_values": len(valid_idx),
            "comparisons": pairs,
            "note": "Games-Howell studentized-range p-values are not implemented; use holm (default), bh, bonferroni, or none knowingly",
        }
        status = "partial" if (welch.get("p") is None or insufficient) else "ok"

    if welch.get("degenerate") and welch.get("zero_variance_groups"):
        limitations.append("zero within-group variance in %r; Welch ANOVA is undefined; inspect data and do not report a p-value"
                           % welch["zero_variance_groups"])
    if any((diagnostics_shapiro[g].get("p") is not None and diagnostics_shapiro[g]["p"] < args.alpha)
           for g in group_order):
        warnings.append("at least one group rejects Shapiro-Wilk normality at alpha=%s; Welch ANOVA relies on CLT/large samples, inspect group distributions" % args.alpha)
    if bf.get("p") is not None and bf["p"] < args.alpha:
        warnings.append("Brown-Forsythe test indicates unequal group spreads (p=%s); Welch ANOVA and unadjusted mean CIs are preferred over pooled-variance ANOVA"
                        % fmt(bf["p"]))
    if any(v < 4 for v in [len(raw_groups[g]) for g in test_groups]):
        limitations.append("at least one group has n<4; distribution diagnostics have low power and asymptotic justification is weak")
    if outliers_total:
        limitations.append("%d Tukey-flagged outlier observation(s) retained; inspect subject-matter plausibility rather than deleting automatically" % outliers_total)

    # Interpretation string.
    if welch.get("p") is None:
        interpretation = ("Welch ANOVA was not computed (%s). Descriptive statistics and assumption diagnostics are reported; "
                          "no omnibus or post-hoc significance claim is made." % welch.get("note", "insufficient data"))
    else:
        sig = welch["reject_null"]
        effect = welch.get("effect_size", {})
        eta = effect.get("eta_squared")
        eta_txt = ("%s" % fmt(eta)) if eta is not None else "not estimable"
        comparisons = posthoc.get("comparisons", [])
        n_sig_pairs = sum(1 for c in comparisons if c.get("reject_at_alpha"))
        if sig:
            post_txt = ("%d of %d pairwise comparison(s) remain significant after %s correction at alpha=%s"
                        % (n_sig_pairs, len(comparisons), args.correction, fmt(args.alpha)))
            if n_sig_pairs == 0:
                post_txt += "; the omnibus test is significant but no pairwise contrast survives correction, so pairwise differences are inconclusive"
            interpretation = (
                "Welch ANOVA indicates a difference among group means at alpha=%s: F(%s, %s)=%s, p=%s, descriptive eta^2=%s. "
                "%s. Statistical significance is separate from practical importance, and the intervals describe mean differences%s, not individual ranges."
                % (fmt(args.alpha), fmt(welch["df1"]), fmt(welch["df2"]), fmt(welch["F"]), fmt(welch["p"]),
                   eta_txt, post_txt, us(unit_label)))
        else:
            interpretation = (
                "No statistically significant difference among group means was detected at alpha=%s: F(%s, %s)=%s, p=%s, descriptive eta^2=%s. "
                "This does not prove equality; inspect group intervals and the study's ability to detect meaningful differences%s."
                % (fmt(args.alpha), fmt(welch["df1"]), fmt(welch["df2"]), fmt(welch["F"]), fmt(welch["p"]),
                   eta_txt, us(unit_label)))

    analysis = OrderedDict()
    analysis["case_id"] = cid
    analysis["status"] = status
    analysis["design"] = "one-way independent groups (Welch ANOVA)"
    analysis["unit"] = unit_label or None
    analysis["unit_source"] = unit_source
    analysis["group_column"] = group_col
    analysis["value_column"] = value_col
    analysis["unit_column"] = unit_col
    analysis["group_order"] = group_order
    analysis["n_total"] = counts["observations_used"]
    analysis["cleaning"] = counts
    analysis["descriptive"] = descriptive
    analysis["diagnostics"] = {
        "shapiro_wilk_by_group": diagnostics_shapiro,
        "brown_forsythe": bf,
        "outliers": {
            "rule": "Tukey 1.5*IQR fences computed within each group; flagged values retained",
            "total_flagged": outliers_total,
            "by_group": {g: descriptive[g].get("n_outliers_tukey") for g in group_order},
        },
        "assumption_notes": [
            "Welch ANOVA does not require equal variances; it remains an approximate test with Welch-Satterthwaite df.",
            "Shapiro-Wilk and Brown-Forsythe diagnostics are descriptive aids, not automatic method switches.",
        ],
    }
    analysis["welch_anova"] = welch
    analysis["posthoc"] = posthoc
    analysis["effect_size"] = welch.get("effect_size")
    analysis["interpretation"] = interpretation
    # Convenient root-level primary fields.
    analysis["F"] = welch.get("F")
    analysis["df1"] = welch.get("df1")
    analysis["df2"] = welch.get("df2")
    analysis["p"] = welch.get("p")
    analysis["alpha"] = args.alpha
    analysis["correction"] = args.correction
    analysis["warnings"] = warnings
    analysis["limitations"] = limitations

    audit_obj = OrderedDict()
    audit_obj["case_id"] = cid
    audit_obj["model_columns"] = {"group": group_col, "value": value_col, "unit": unit_col}
    audit_obj["rows"] = audit_rows
    audit_obj["row_audit"] = audit_rows
    audit_obj["counts"] = counts
    audit_obj["conflicts"] = conflicts
    audit_obj["aggregated_units"] = aggregated
    audit_obj["groups_requested_order"] = group_order
    audit_obj["groups_excluded_insufficient_n"] = insufficient
    audit_obj["groups_tested"] = test_groups

    plan = OrderedDict()
    plan["case_id"] = cid
    plan["script"] = "welch_anova.py"
    plan["script_version"] = VERSION
    plan["design"] = "one-way independent groups"
    plan["input"] = {k: v for k, v in meta.items() if k != "sha256"}
    plan["columns"] = {"group": group_col, "value": value_col, "unit": unit_col}
    plan["group_order"] = group_order
    plan["methods"] = {
        "cleaning": "complete-case exclusion (never impute); exact unit/group/value duplicates removed only when --unit is supplied; cross-group unit conflicts excluded; repeated distinct values within a unit/group averaged",
        "omnibus": "Welch (1951) one-way ANOVA; F with df1=k-1 and Welch-Satterthwaite df2; p via regularized incomplete beta",
        "posthoc": "two-sided pairwise Welch t tests; direction group_b - group_a",
        "multiplicity": "Holm step-down (default), Benjamini-Hochberg, Bonferroni, or none; applied across all pairwise comparisons",
        "diagnostics": "Shapiro-Wilk per group (Royston 1995); Brown-Forsythe median-centered Levene F test; Tukey 1.5*IQR outliers retained",
        "effect_size": "descriptive eta^2 and omega^2 from classical SS; Hedges g and Cohen d for pairwise differences",
    }
    plan["alpha"] = args.alpha
    plan["ci_level"] = args.ci_level
    plan["correction"] = args.correction

    report = []
    report += [
        "# Welch ANOVA 报告",
        "",
        "- case_id: `%s`" % cid,
        "- 状态: `%s`" % status,
        "- 设计: 三组及以上独立样本单因素 Welch ANOVA",
        "- 输入文件: `%s`" % meta["file"],
        "- 分组列: `%s`；结果列: `%s`；单位列: `%s`" % (group_col, value_col, unit_col or "未使用"),
        "- 测量单位: `%s`" % (unit_label or "未指定"),
        "- 单位口径: `--unit` 是实验单位标识列（如 `specimen`）；物理测量单位取自 "
        "`--expected-unit` 或 `case.json` 的 `measurement_unit`/`value_unit`/`outcome_unit`"
        "（旧键 `unit` 仅在非单位列名时兼容）。生效来源: `%s`。" % unit_source,
        "- 清洗: 总行 %d，保留唯一行 %d，最终观测 %d，重复移除 %d，缺失 %d，非法 %d，冲突 %d，聚合单位 %d" % (
            counts["rows_total"], counts["rows_kept"], counts["observations_used"],
            counts["duplicates_removed"], counts["incomplete"], counts["excluded_invalid"],
            counts["conflict_rows"], counts["aggregated_units"]),
        "- 分组顺序: " + ", ".join("`%s`" % g for g in group_order),
        "",
        "## 描述统计",
        "",
        "| 组 | n | 均值 | SD | 均值 %s%% CI | 中位数 | Shapiro W (p) | Tukey 异常值 |" % fmt(args.ci_level * 100),
        "|---|---:|---:|---:|---|---:|---|---:|",
    ]
    for g in group_order:
        d = descriptive[g]
        sw = diagnostics_shapiro[g]
        ci = ("[%s, %s]" % (fmt(d["ci_low"]), fmt(d["ci_high"]))) if d["ci_low"] is not None else "NA"
        sw_txt = "%s (%s)" % (fmt(sw.get("W")), fmt(sw.get("p")))
        report.append("| %s | %d | %s | %s | %s | %s | %s | %s |" % (
            g, d["n"], fmt(d["mean"]), fmt(d["sd"]), ci, fmt(d["median"]), sw_txt, fmt(d["n_outliers_tukey"])))
    report += [
        "",
        "## 假设诊断",
        "",
        "- Brown-Forsythe（中位数中心化 Levene）: F(%s, %s)=%s, p=%s%s" % (
            fmt(bf.get("df1")), fmt(bf.get("df2")), fmt(bf.get("F")), fmt(bf.get("p")),
            ("；" + bf["note"]) if bf.get("note") else ""),
        "- Shapiro-Wilk 与 Brown-Forsythe 仅作诊断，不自动切换检验。",
        "- 异常值规则: Tukey 1.5×IQR，按组标记并保留（共 %d 个标记）。" % outliers_total,
        "",
        "## Welch ANOVA",
        "",
        "- F(%s, %s) = %s" % (fmt(welch.get("df1")), fmt(welch.get("df2")), fmt(welch.get("F"))),
        "- p = %s；alpha = %s；拒绝原假设: %s" % (fmt(welch.get("p")), fmt(args.alpha), welch.get("reject_null")),
        "- 加权总均值 = %s%s" % (fmt(welch.get("weighted_grand_mean")), us(unit_label)),
        "- 描述性效应量: eta^2 = %s；omega^2 = %s" % (
            fmt((welch.get("effect_size") or {}).get("eta_squared")),
            fmt((welch.get("effect_size") or {}).get("omega_squared"))),
    ]
    if welch.get("note"):
        report.append("- 说明: " + welch["note"])
    report += [
        "",
        "## 成对比较（组 b − 组 a）与多重校正",
        "",
        "- 方法: 双侧 Welch t；校正: `%s`；比较数 m=%s（有效 p 值 %s）" % (
            {"holm": "Holm", "bh": "Benjamini-Hochberg (BH)", "bonferroni": "Bonferroni",
             "none": "none"}.get(args.correction, args.correction),
            posthoc.get("m_comparisons"), posthoc.get("m_valid_p_values")),
        "- 区间为 `%s%%` 点态 CI；`Bonferroni CI` 为同时覆盖区间。" % fmt(args.ci_level * 100),
        "",
        "| 组 a | 组 b | 均值差 (b−a) | %s%% CI | t | df | p 原始 | p 校正 | Bonferroni CI | 显著 |" % fmt(args.ci_level * 100),
        "|---|---|---:|---|---:|---:|---:|---:|---|---|",
    ]
    for c in posthoc.get("comparisons", []):
        report.append("| %s | %s | %s | [%s, %s] | %s | %s | %s | %s | [%s, %s] | %s |" % (
            c["group_a"], c["group_b"], fmt(c["mean_diff_b_minus_a"]),
            fmt(c["ci_low"]), fmt(c["ci_high"]), fmt(c["t"]), fmt(c["df"]),
            fmt(c["p_raw"]), fmt(c["p_adjusted"]),
            fmt(c["ci_bonferroni_low"]), fmt(c["ci_bonferroni_high"]),
            fmt(c["reject_at_alpha"])))
    if not posthoc.get("comparisons"):
        report.append("| — | — | — | — | — | — | — | — | — | — |")
    report += [
        "",
        "## 结论与边界",
        "",
        interpretation,
        "",
        "区间解释: 均值差/均值的 CI 不是个体取值范围；CI 包含 0 表示在对应置信水平下不能排除无差异，不等同于等效。",
        "",
        "## 限制与警告",
        "",
    ]
    if limitations:
        report += ["- " + x for x in limitations]
    else:
        report.append("- 无")
    if warnings:
        report += ["- " + x for x in warnings]
    report += [
        "",
        "## 口径边界",
        "",
        "- Shapiro-Wilk 适用于 `3 <= n <= 5000`；超出范围时返回 null 并给出原因，不作替换检验。",
        "- 成对比较为双侧 Welch t（方向 `group_b - group_a`）配 Holm/BH/Bonferroni 校正，"
        "**不含 Games-Howell studentized-range p 值**；`Bonferroni CI` 为同时覆盖区间，其余为点态区间。",
        "- 诊断（Shapiro-Wilk、Brown-Forsythe）只作描述性筛查，不自动切换检验方法。",
        "",
        "本报告不包含本机绝对路径；所有数字来自脚本输出 JSON。",
        "",
    ]

    analysis_path = os.path.join(out_dir, paths["analysis"])
    _write_text(analysis_path, json.dumps(analysis, ensure_ascii=False, indent=2) + "\n")
    _write_text(os.path.join(out_dir, paths["audit"]), json.dumps(audit_obj, ensure_ascii=False, indent=2) + "\n")
    _write_text(os.path.join(out_dir, paths["plan"]), json.dumps(plan, ensure_ascii=False, indent=2) + "\n")
    _write_text(os.path.join(out_dir, paths["report"]), "\n".join(report))
    audit_csv_path = os.path.join(out_dir, paths["audit_csv"])
    with open(audit_csv_path, "w", encoding="utf-8", newline="") as fh:
        fields = ["row", "action", "reason", "unit", "group", "value_raw", "value"]
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for r in audit_rows:
            writer.writerow(r)
    copy_self(Path(os.path.join(out_dir, paths["script"])))

    result = OrderedDict()
    result["case_id"] = cid
    result["status"] = status
    result["limitations"] = limitations
    result["warnings"] = warnings
    result["analysis"] = paths["analysis"]
    result["report"] = paths["report"]
    result["audit"] = paths["audit"]
    result["plan"] = paths["plan"]
    result["script"] = paths["script"]
    result["audit_csv"] = paths["audit_csv"]
    result["inputs"] = {"input_file": meta["file"], "sha256": meta["sha256"],
                        "format": meta["format"]}
    if meta.get("format") == "sqlite":
        result["inputs"].update({"table": meta["table"], "where": meta["where"],
                                 "read_only_verified": meta["read_only_verified"]})
    result["script_version"] = VERSION
    add_contract_aliases(contract, result, out_dir)
    write_json(os.path.join(out_dir, "result.json"), result)
    print("OK case=%s groups=%d n=%d status=%s -> %s" % (
        cid, len(group_order), counts["observations_used"], status, out_dir))


if __name__ == "__main__":
    main()
