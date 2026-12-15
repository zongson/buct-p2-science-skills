#!/usr/bin/env python3
"""Statistical analysis of a two-group comparison of independent experimental units.

Implements the D2 skill: explicit unit-level cleaning (exact-duplicate records,
missing values, per-unit aggregation, anomalies), descriptive statistics with
units, assumption diagnostics, a two-sample comparison (Welch t by default /
Student t / permutation), effect size with confidence interval, p value,
degrees of freedom and a plain-language interpretation.

Dependencies: Python >= 3.9 standard library only (math, statistics, json, csv).
No third-party packages, no network, no machine-specific paths.

Usage:
    python analyze.py --input observations.csv --case case.json --out out_dir
Rows are read as CSV with a header. Column names are detected from the header by
keywords and can be overridden. Input files are never modified.
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import os
import random
import re
import sqlite3
import sys
from collections import Counter, OrderedDict
from datetime import datetime, timezone
from pathlib import Path

VERSION = "1.3.0"
SEED_DEFAULT = 20240101

UNIT_CANDIDATES = ("coupon", "specimen", "sample_id", "subject_id", "pair_id", "participant_id",
                   "measurement_id", "run_id", "subject", "patient", "probe", "token", "batch",
                   "unit", "record_id", "object", "participant", "mouse", "animal", "sample",
                   "replicate_id", "id")
ARM_CANDIDATES = ("species", "arm", "group", "treatment", "condition", "trt",
                  "cohort", "class", "category", "type", "variety", "cultivar")
VALUE_CANDIDATES = ("value", "outcome", "response", "measure", "result", "score",
                    "response_value", "strength", "mpa", "y")
MISSING_TOKENS = {"", "na", "nan", "null", "none", "n/a", "missing", "."}


# ---------------------------------------------------------------- basic helpers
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


def is_missing(s):
    return s is None or s.strip().lower() in MISSING_TOKENS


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
            except ValueError:
                return None
        else:
            return None
    return v if math.isfinite(v) else None


def t_cdf(x, df):
    """CDF of Student t via regularized incomplete beta (Numerical Recipes betai)."""
    if df <= 0:
        raise ValueError("df must be positive")
    x = float(x)
    if x == 0:
        return 0.5
    t2 = x * x
    z = df / (df + t2)
    ib = _betai(df / 2.0, 0.5, z)
    if x > 0:
        return 1.0 - 0.5 * ib
    return 0.5 * ib


def t_sf_two_sided(t, df):
    """Two-sided p = P(|T_df| >= |t|)."""
    return _betai(df / 2.0, 0.5, df / (df + t * t))


def _betacf(a, b, x):
    maxit = 400
    eps = 3e-16
    fpmin = 1e-300
    qab = a + b
    qap = a + 1.0
    qam = a - 1.0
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


def t_ppf(p, df):
    """Inverse Student t CDF by bisection on the CDF (accurate to ~1e-12)."""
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


def quantile_linear(xs, q):
    """Linear-interpolated quantile (R type 7)."""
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


def sd(xs):
    v = sample_var(xs)
    return None if v is None else math.sqrt(v)

# --------------------------------------------------------------- test statistics
def welch_tests(a, b, group_a, group_b, ci_level=0.95):
    """Welch t on b - a (independent groups). Returns dict with n, mean diff, se,
    df (Welch-Satterthwaite), t, p (two-sided), CI, effect size."""
    na, nb = len(a), len(b)
    ma, mb = mean(a), mean(b)
    va, vb = sample_var(a), sample_var(b)
    diff = mb - ma
    se = math.sqrt(va / na + vb / nb)
    alpha = 1.0 - ci_level
    if se == 0.0:
        # Both groups have zero variance; t is 0/0. Report degenerate case honestly.
        return {
            "method": "Welch t-test (two-sided)",
            "n_a": na, "n_b": nb,
            "mean_a": ma, "mean_b": mb, "diff_b_minus_a": diff,
            "se": 0.0, "df": None, "t": None, "p": None,
            "ci_lower": diff, "ci_upper": diff, "ci_level": ci_level,
            "cohens_d": None, "hedges_g": None, "d_ci_lower": None, "d_ci_upper": None,
            "degenerate": True,
            "note": "zero standard error in both groups; t-test undefined (no variance)",
        }
    df = (va / na + vb / nb) ** 2 / ((va / na) ** 2 / (na - 1) + (vb / nb) ** 2 / (nb - 1))
    tstat = diff / se
    p = t_sf_two_sided(tstat, df)
    crit = t_ppf(1.0 - alpha / 2.0, df)
    return {
        "method": "Welch t-test (two-sided)",
        "n_a": na, "n_b": nb,
        "mean_a": ma, "mean_b": mb, "diff_b_minus_a": diff,
        "se": se, "df": df, "t": tstat, "p": p,
        "ci_lower": diff - crit * se, "ci_upper": diff + crit * se,
        "ci_level": ci_level, "degenerate": False,
    }


def student_tests(a, b, group_a, group_b, ci_level=0.95):
    """Student pooled-variance t on b - a."""
    na, nb = len(a), len(b)
    ma, mb = mean(a), mean(b)
    va, vb = sample_var(a), sample_var(b)
    df = na + nb - 2
    sp2 = ((na - 1) * va + (nb - 1) * vb) / df
    se = math.sqrt(sp2 * (1.0 / na + 1.0 / nb))
    diff = mb - ma
    if se == 0.0:
        return {"method": "Student t-test (pooled, two-sided)", "n_a": na, "n_b": nb,
                "mean_a": ma, "mean_b": mb, "diff_b_minus_a": diff, "se": 0.0,
                "df": df, "t": None, "p": None, "ci_lower": diff, "ci_upper": diff,
                "ci_level": ci_level, "degenerate": True,
                "note": "zero pooled standard error; t-test undefined"}
    tstat = diff / se
    p = t_sf_two_sided(tstat, df)
    crit = t_ppf(1.0 - (1.0 - ci_level) / 2.0, df)
    return {"method": "Student t-test (pooled, two-sided)", "n_a": na, "n_b": nb,
            "mean_a": ma, "mean_b": mb, "diff_b_minus_a": diff, "se": se, "df": df,
            "t": tstat, "p": p, "ci_lower": diff - crit * se,
            "ci_upper": diff + crit * se, "ci_level": ci_level, "degenerate": False}


def effect_size(a, b, ci_level=0.95):
    """Cohen's d (b - a, pooled SD) and Hedges' g; CI from Welch-style SE of d
    (Hedges & Olkin approximation) using Welch df."""
    na, nb = len(a), len(b)
    va, vb = sample_var(a), sample_var(b)
    if va is None or vb is None:
        return {"cohens_d": None, "hedges_g": None, "d_ci_lower": None,
                "d_ci_upper": None, "d_df": None, "d_ci_level": ci_level}
    sp2 = ((na - 1) * va + (nb - 1) * vb) / (na + nb - 2)
    sp = math.sqrt(sp2)
    if sp == 0.0:
        return {"cohens_d": None, "hedges_g": None, "d_ci_lower": None,
                "d_ci_upper": None, "d_df": None, "d_ci_level": ci_level,
                "note": "pooled SD is zero; standardized effect undefined"}
    d = (mean(b) - mean(a)) / sp
    j = 1.0 - 3.0 / (4.0 * (na + nb - 2) - 1.0)
    g = d * j
    # SE of d: sqrt((na+nb)/(na*nb) + d^2/(2(na+nb-2)))
    se_d = math.sqrt((na + nb) / (na * nb) + d * d / (2.0 * (na + nb - 2)))
    df_d = na + nb - 2
    crit = t_ppf(1.0 - (1.0 - ci_level) / 2.0, df_d)
    return {"cohens_d": d, "hedges_g": g, "d_ci_lower": d - crit * se_d,
            "d_ci_upper": d + crit * se_d, "d_df": df_d, "d_ci_level": ci_level,
            "pooled_sd": sp, "se_d": se_d, "hedges_j": j}


def permutation_test(a, b, group_a, group_b, n_perm=2000, seed=SEED_DEFAULT):
    """Two-sided permutation test on difference in means (labels permuted).
    p = (1 + count(|diff_perm| >= |diff_obs|)) / (n_perm + 1)."""
    obs = mean(b) - mean(a)
    pooled = list(a) + list(b)
    na = len(a)
    rng = random.Random(seed)
    n = len(pooled)
    ge = 0
    for _ in range(n_perm):
        idx = list(range(n))
        rng.shuffle(idx)
        perm_a = [pooled[i] for i in idx[:na]]
        perm_b = [pooled[i] for i in idx[na:]]
        d = mean(perm_b) - mean(perm_a)
        if abs(d) >= abs(obs) - 1e-15:
            ge += 1
    p = (ge + 1.0) / (n_perm + 1.0)
    return {"method": "Permutation test on difference in means (two-sided)",
            "diff_b_minus_a": obs, "n_permutations": n_perm, "perm_seed": seed,
            "p": p, "p_resolution": 1.0 / (n_perm + 1.0),
            "note": "exact only when all label allocations are enumerated; here Monte Carlo"}

# ------------------------------------------------------------ input / cleaning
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


def read_input(path, table=None, where=None):
    """Read CSV/TSV or SQLite into (header, body, meta). Input is never modified."""
    p = Path(path)
    if not p.is_file():
        die("input file not found: " + str(path))
    if p.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
        conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            tabs = [r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type IN ('table','view') "
                "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
            if table is None:
                if len(tabs) != 1:
                    die("SQLite has tables %r; pass --table" % tabs)
                table = tabs[0]
            elif table not in tabs:
                die("table %r not found; available: %r" % (table, tabs))
            if where and not isinstance(where, dict):
                die("--where must be a JSON object of equality filters")
            cols = [r[1] for r in conn.execute('PRAGMA table_info("%s")' %
                                               table.replace('"', '""'))]
            sql = 'SELECT * FROM "%s"' % table.replace('"', '""')
            params = []
            if where:
                if set(where) - set(cols):
                    die("unknown --where column(s): %r" % sorted(set(where) - set(cols)))
                sql += " WHERE " + " AND ".join('"%s" IS ?' % k.replace('"', '""') for k in where)
                params = list(where.values())
            cur = conn.execute(sql, params)
            header = [d[0].strip() for d in cur.description]
            body = [["" if v is None else str(v) for v in row] for row in cur.fetchall()]
        finally:
            conn.close()
        meta = {"file": p.name, "format": "sqlite", "table": table, "where": where or None}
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
            die("input CSV is empty: " + str(path))
        header = [h.strip() for h in rows[0]]
        body = [r for r in rows[1:] if any(c.strip() for c in r)]
        meta = {"file": p.name, "format": "csv", "encoding": enc, "delimiter": delim}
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
            hl = h.casefold()
            if cand.casefold() in hl:
                return h
    return None


def parse_arm(raw, groups):
    if raw is None:
        return None
    s = raw.strip()
    if s in groups:
        return s
    for g in groups:
        if s.lower() == g.lower():
            return g
    return None


def detect_group_order(case, rows_arm_values, groups):
    """Order: case['group_order'] > case['groups'] > sorted observed."""
    if isinstance(case.get("group_order"), list) and len(case["group_order"]) >= 2:
        return [str(x) for x in case["group_order"]]
    if isinstance(case.get("groups"), list) and len(case["groups"]) >= 2:
        return [str(x) for x in case["groups"]]
    return sorted(set(rows_arm_values)) if rows_arm_values else []


def clean_data(header, body, unit_col, arm_col, val_col, groups):
    """Long-format independent-group row audit.
    Exact duplicates (unit, arm, value) keep first; missing/invalid rows are excluded.
    Actions: keep, duplicate, incomplete, excluded."""
    idx_unit = header.index(unit_col)
    idx_arm = header.index(arm_col)
    idx_val = header.index(val_col)
    seen = {}
    audit_rows = []
    records = []
    for i, row in enumerate(body):
        rownum = i + 1  # first data row is 1
        unit = row[idx_unit].strip() if idx_unit < len(row) else ""
        arm_raw = row[idx_arm].strip() if idx_arm < len(row) else ""
        arm = parse_arm(arm_raw, groups)
        val_raw = row[idx_val].strip() if idx_val < len(row) else ""
        val = to_float(val_raw)
        row_rec = OrderedDict()
        row_rec["row"] = rownum
        row_rec["unit"] = unit
        row_rec["arm_raw"] = arm_raw
        row_rec["arm"] = arm
        row_rec["value_raw"] = val_raw
        row_rec["action"] = ""
        row_rec["reason"] = ""
        key = (unit, arm, val)
        if not unit:
            row_rec["action"] = "excluded"
            row_rec["reason"] = "missing unit identifier"
        elif is_missing(val_raw):
            row_rec["action"] = "incomplete"
            row_rec["reason"] = "missing value (complete-case analysis)"
        elif arm is None:
            row_rec["action"] = "excluded"
            row_rec["reason"] = "arm not in expected %r" % (groups,)
        elif val is None:
            row_rec["action"] = "excluded"
            row_rec["reason"] = "non-numeric value: %r" % (val_raw,)
        elif key in seen:
            row_rec["action"] = "duplicate"
            row_rec["reason"] = "exact duplicate of row %d (same unit, arm, value)" % (seen[key],)
        else:
            seen[key] = rownum
            row_rec["action"] = "keep"
            row_rec["reason"] = "valid record"
            row_rec["value"] = val
            records.append({"row": rownum, "unit": unit, "arm": arm,
                            "value": val, "value_raw": val_raw})
        audit_rows.append(row_rec)
    return records, audit_rows


def clean_paired(header, body, id_col, base_col, comp_col):
    """Wide paired-format cleaning and audit.
    Exact duplicate (id, baseline, comparison) rows are removed (first kept).
    A pair missing either measurement is incomplete; conflicting values for one
    id after exact-dedup are excluded (never averaged). Actions: keep, duplicate,
    incomplete, conflict, excluded."""
    idx_id = header.index(id_col)
    idx_b = header.index(base_col)
    idx_c = header.index(comp_col)
    seen = {}
    audit_rows = []
    candidates = []
    for i, row in enumerate(body):
        rownum = i + 1
        ident = row[idx_id].strip() if idx_id < len(row) else ""
        b_raw = row[idx_b].strip() if idx_b < len(row) else ""
        c_raw = row[idx_c].strip() if idx_c < len(row) else ""
        b_val, c_val = to_float(b_raw), to_float(c_raw)
        rec = OrderedDict()
        rec["row"] = rownum
        rec["id"] = ident
        rec[id_col] = b_raw
        rec[comp_col] = c_raw
        rec["action"] = ""
        rec["reason"] = ""
        if not ident:
            rec["action"] = "excluded"
            rec["reason"] = "missing pair identifier"
        elif is_missing(b_raw) or is_missing(c_raw):
            rec["action"] = "incomplete"
            rec["reason"] = "missing value in " + "/".join(
                [c for c, v, raw in ((base_col, b_val, b_raw), (comp_col, c_val, c_raw))
                 if is_missing(raw)])
        elif b_val is None or c_val is None:
            rec["action"] = "excluded"
            rec["reason"] = "non-numeric value"
        else:
            key = (ident, round(b_val, 12), round(c_val, 12))
            if key in seen:
                rec["action"] = "duplicate"
                rec["reason"] = "exact duplicate of row %d (same id and both values)" % seen[key]
            else:
                seen[key] = rownum
                rec["action"] = "keep"
                rec["reason"] = "valid pair"
                rec[base_col + "_value"] = b_val
                rec[comp_col + "_value"] = c_val
                rec["diff"] = c_val - b_val
                candidates.append({"row": rownum, "id": ident, "base": b_val, "comp": c_val,
                                   "diff": c_val - b_val, "rec": rec})
        audit_rows.append(rec)
    # conflicting rows for the same id after exact-dedup: exclude all, never average
    by_id = OrderedDict()
    for cand in candidates:
        by_id.setdefault(cand["id"], []).append(cand)
    records = []
    conflicts = []
    for ident, cands in by_id.items():
        distinct = {(round(c["base"], 12), round(c["comp"], 12)) for c in cands}
        if len(distinct) > 1:
            conflicts.append({"id": ident, "kind": "conflicting_pairs",
                              "rows": [c["row"] for c in cands]})
            for c in cands:
                c["rec"]["action"] = "conflict"
                c["rec"]["reason"] = "same id has multiple distinct value pairs; excluded"
        else:
            records.append(cands[0])
    return records, audit_rows, conflicts


def paired_stats(diffs, ci_level=0.95):
    n = len(diffs)
    if n == 0:
        return {"n": 0, "mean_diff": None, "sd_diff": None, "df": None, "t": None,
                "p": None, "ci_low": None, "ci_high": None, "se": None,
                "ci_level": ci_level, "degenerate": True,
                "note": "no complete pairs"}
    m = mean(diffs)
    s = sd(diffs)
    out = {"method": "Paired t-test (two-sided)", "n": n, "mean_diff": m,
           "sd_diff": s, "df": n - 1 if n > 1 else None, "se": None, "t": None,
           "p": None, "ci_low": None, "ci_high": None, "ci_level": ci_level,
           "degenerate": False}
    if n < 2 or s is None:
        out["degenerate"] = True
        out["note"] = "need at least 2 complete pairs"
        return out
    se = s / math.sqrt(n)
    out["se"] = se
    if se == 0.0:
        out["degenerate"] = True
        out["note"] = "zero SD of paired differences; t-test undefined"
        out["ci_low"] = out["ci_high"] = m
        return out
    tstat = m / se
    p = t_sf_two_sided(tstat, n - 1)
    crit = t_ppf(1.0 - (1.0 - ci_level) / 2.0, n - 1)
    out.update({"t": tstat, "p": p, "ci_low": m - crit * se, "ci_high": m + crit * se})
    return out


def skew_kurt(xs):
    """Sample skewness and excess kurtosis (population-moment conventions)."""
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


def aggregate_by_unit(records, groups):
    """Collapse multiple distinct retained values for the same unit.
    - same arm, multiple distinct values -> mean, conflict flagged.
    - same unit across arms -> unit excluded from analysis, flagged.
    Returns (unit_records, conflicts, unit_audit)."""
    by_unit = OrderedDict()
    for r in records:
        by_unit.setdefault(r["unit"], []).append(r)
    unit_records = []
    conflicts = []
    unit_audit = []
    for unit, recs in by_unit.items():
        arms = sorted({r["arm"] for r in recs})
        rec = OrderedDict(unit=unit, rows=[r["row"] for r in recs])
        if len(arms) > 1:
            rec["action"] = "excluded"
            rec["reason"] = "unit appears in multiple arms %r" % (arms,)
            conflicts.append({"unit": unit, "kind": "cross_arm", "arms": arms,
                              "rows": [r["row"] for r in recs]})
        else:
            arm = arms[0]
            vals = [r["value"] for r in recs]
            distinct = sorted(set(vals))
            if len(distinct) == 1:
                rec["action"] = "kept"
                rec["arm"] = arm
                rec["value"] = vals[0]
                rec["n_obs"] = len(vals)
                unit_records.append({"unit": unit, "arm": arm, "value": vals[0],
                                     "n_obs": len(vals), "rows": [r["row"] for r in recs]})
            else:
                rec["action"] = "kept_aggregated"
                rec["arm"] = arm
                rec["value"] = mean(vals)
                rec["n_obs"] = len(vals)
                rec["distinct_values"] = distinct
                conflicts.append({"unit": unit, "kind": "within_unit_conflict",
                                  "arm": arm, "distinct_values": distinct,
                                  "rows": [r["row"] for r in recs]})
                unit_records.append({"unit": unit, "arm": arm, "value": mean(vals),
                                     "n_obs": len(vals), "rows": [r["row"] for r in recs],
                                     "distinct_values": distinct})
        unit_audit.append(rec)
    # re-check: a unit must appear exactly once in unit_records
    seen = Counter(u["unit"] for u in unit_records)
    dup = [u for u, c in seen.items() if c > 1]
    if dup:
        # shouldn't happen; guard against silent amplification
        unit_records = [u for u in unit_records if u["unit"] not in set(dup)]
        conflicts.append({"kind": "guard", "units": dup})
    return unit_records, conflicts, unit_audit

# --------------------------------------------------------------- diagnostics
def outlier_bounds(xs):
    """Tukey fences on sample quantiles (type 7). Returns (lo, hi)."""
    if len(xs) < 4:
        return None, None
    q1 = quantile_linear(xs, 0.25)
    q3 = quantile_linear(xs, 0.75)
    iqr = q3 - q1
    return q1 - 1.5 * iqr, q3 + 1.5 * iqr


def describe(xs, unit=""):
    n = len(xs)
    shape = skew_kurt(xs)
    if n == 0:
        return {"n": 0, "unit": unit, "mean": None, "sd": None, "median": None,
                "min": None, "max": None, "q1": None, "q3": None, "iqr": None,
                "outlier_fence_low": None, "outlier_fence_high": None,
                "outliers_tukey_1.5iqr": [], "outlier_count": 0,
                "skewness": None, "excess_kurtosis": None}
    m = mean(xs)
    s = sd(xs)
    lo, hi = outlier_bounds(xs)
    outliers = []
    if lo is not None:
        outliers = [x for x in xs if x < lo or x > hi]
    q1 = quantile_linear(xs, 0.25)
    q3 = quantile_linear(xs, 0.75)
    return {
        "n": n,
        "mean": m,
        "sd": s,
        "median": median(xs),
        "min": min(xs),
        "max": max(xs),
        "q1": q1,
        "q3": q3,
        "iqr": (q3 - q1) if q1 is not None and q3 is not None else None,
        "unit": unit,
        "outlier_fence_low": lo,
        "outlier_fence_high": hi,
        "outliers_tukey_1.5iqr": outliers,
        "outlier_count": len(outliers),
        "skewness": shape["skewness"],
        "excess_kurtosis": shape["excess_kurtosis"],
    }


def shapiro_wilk(xs):
    """Shapiro-Wilk W and p (Royston 1995 / scipy-compatible coefficients)."""
    n = len(xs)
    if n < 3:
        return {"n": n, "W": None, "p": None, "note": "n<3"}
    if n > 5000:
        return {"n": n, "W": None, "p": None, "note": "n>5000 not supported"}
    s = sorted(xs)
    if s[0] == s[-1]:
        return {"n": n, "W": None, "p": None, "note": "all values identical"}
    m = [0.0] * n
    for i in range(1, n + 1):
        m[i - 1] = _norm_ppf((i - 0.375) / (n + 0.25))
    mTm = sum(x * x for x in m)
    c = [x / math.sqrt(mTm) for x in m]
    if n == 3:
        a = [-math.sqrt(2.0) / 2.0, 0.0, math.sqrt(2.0) / 2.0]
        num = sum(a[i] * s[i] for i in range(n))
        mm = mean(s)
        den = sum((x - mm) ** 2 for x in s)
        W = num * num / den if den else None
        if W is None:
            return {"n": n, "W": None, "p": None, "note": "zero variance"}
        W = max(0.75, min(1.0, W))
        pv = max(0.0, min(1.0, 1.0 - 6.0 / math.pi * math.acos(math.sqrt(W))))
        return {"n": n, "W": W, "p": pv}
    u = n ** -0.5
    an = c[n - 1] + 0.221157 * u - 0.147981 * u ** 2 - 2.071190 * u ** 3 \
        + 4.434685 * u ** 4 - 2.706056 * u ** 5
    anm1 = c[n - 2] + 0.042981 * u - 0.293762 * u ** 2 - 1.752461 * u ** 3 \
        + 5.682633 * u ** 4 - 3.582633 * u ** 5
    if n <= 5:
        phi = (mTm - 2 * m[n - 1] ** 2) / (1.0 - 2.0 * an ** 2)
    else:
        phi = (mTm - 2 * m[n - 1] ** 2 - 2 * m[n - 2] ** 2) / (1.0 - 2.0 * an ** 2 - 2.0 * anm1 ** 2)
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
    W = num * num / den
    W = min(W, 1.0)
    if n <= 11:
        uu = float(n)
        gamma = -2.273 + 0.459 * uu
        mu = 0.5440 - 0.39978 * uu + 0.025054 * uu ** 2 - 0.0006714 * uu ** 3
        sigma = math.exp(1.3822 - 0.77857 * uu + 0.062767 * uu ** 2 - 0.0020322 * uu ** 3)
        gW = -math.log(gamma - math.log(1.0 - W)) if 0.0 < gamma - math.log(1.0 - W) else None
        if gW is None:
            return {"n": n, "W": W, "p": None, "note": "p not computable"}
    else:
        ul = math.log(n)
        mu = -1.5861 - 0.31082 * ul - 0.083751 * ul ** 2 + 0.0038915 * ul ** 3
        sigma = math.exp(-0.4803 - 0.082676 * ul + 0.0030302 * ul ** 2)
        gW = math.log(1.0 - W) if W < 1.0 else -1e9
    z = (gW - mu) / sigma
    pv = 0.5 * math.erfc(z / math.sqrt(2.0))
    return {"n": n, "W": W, "p": pv}


def _norm_ppf(p):
    """Inverse standard normal CDF (Acklam's rational approximation)."""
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


def levene_center(xs, center="median"):
    if center == "median":
        c = median(xs)
    else:
        c = mean(xs)
    return [abs(x - c) for x in xs]


def levene_test(a, b, center="median"):
    """Levene (median = Brown-Forsythe) two-sample equal-variance test.
    One-way ANOVA on absolute deviations; returns F and p (F(1, n-2))."""
    da = [abs(x - (median(a) if center == "median" else mean(a))) for x in a]
    db = [abs(x - (median(b) if center == "median" else mean(b))) for x in b]
    na, nb = len(da), len(db)
    if na < 2 or nb < 2:
        return {"n_a": na, "n_b": nb, "F": None, "p": None, "note": "need n>=2 per group"}
    ga, gb = mean(da), mean(db)
    grand = mean(da + db)
    ssb = na * (ga - grand) ** 2 + nb * (gb - grand) ** 2
    ssw = sum((x - ga) ** 2 for x in da) + sum((x - gb) ** 2 for x in db)
    df1 = 1
    df2 = na + nb - 2
    if ssw == 0.0:
        return {"n_a": na, "n_b": nb, "F": None, "p": None,
                "note": "zero within-group deviation variance"}
    F = (ssb / df1) / (ssw / df2)
    # p = P(F_1,df2 > F) = P(|t_df2| > sqrt(F)) = 2 * t_sf_two_sided
    p = t_sf_two_sided(math.sqrt(F), df2)
    return {"n_a": na, "n_b": nb, "center": center, "F": F, "df1": df1, "df2": df2, "p": p}

# ---------------------------------------------------------------------- output
def fmt(x, nd=10):
    """Format a float with `nd` significant digits (>=7 by default)."""
    if x is None:
        return "NA"
    if isinstance(x, float):
        return ("%." + str(nd) + "g") % x
    return str(x)


def _us(unit):
    return (" " + unit) if unit else ""


def interpret_test(res, effect, alpha=0.05, unit="", label_a="A", label_b="B", ci_level=0.95):
    diff = res["diff_b_minus_a"]
    lo, hi = res["ci_lower"], res["ci_upper"]
    p = res["p"]
    if p is None:
        return ("Degenerate data: the comparison has zero standard error, so a t-test is not defined; "
                "both groups show no variability (all within-group values identical). Report descriptively.")
    sig = p < alpha
    direction = "higher" if diff > 0 else ("lower" if diff < 0 else "equal")
    p_txt = "p = %s" % fmt(p, 10)
    stat_txt = ("statistically significant at alpha=%s" if sig else
                "not statistically significant at alpha=%s") % fmt(alpha, 2)
    d, g = effect.get("cohens_d"), effect.get("hedges_g")
    d_part = (" Standardized effect (Cohen d, %s - %s) = %s (Hedges g = %s)."
              % (label_b, label_a, fmt(d, 4), fmt(g, 4))) if d is not None else ""
    s = ("%s minus %s mean difference = %s%s (%s%% CI %s to %s; df=%s; t=%s; %s). "
         "The %s group mean is %s than %s. The test result is %s.%s "
         "The %s%% CI is the uncertainty range for the mean difference, not an individual-value range."
         % (label_b, label_a, fmt(diff, 10), _us(unit), fmt(ci_level * 100, 2), fmt(lo, 10),
            fmt(hi, 10), fmt(res["df"], 6), fmt(res["t"], 8), p_txt, label_b, direction,
            label_a, stat_txt, d_part, fmt(ci_level * 100, 2)))
    if not sig:
        s += (" The CI includes 0, so the data do not rule out no difference; "
              "this is not evidence of equivalence.")
    if sig and d is not None and abs(d) < 0.2:
        s += (" The difference is statistically significant but small relative to the pooled SD; "
              "judge practical importance separately.")
    return s


def interpret_paired(res, unit="", label_base="baseline", label_comp="comparison",
                     alpha=0.05, dz=None, ci_level=0.95):
    if res.get("t") is None or res.get("p") is None:
        return ("Paired comparison not computed: " + (res.get("note") or "insufficient data") +
                ". Report descriptively; do not infer a population difference.")
    diff = res["mean_diff"]
    sig = res["p"] < alpha
    direction = "higher" if diff > 0 else ("lower" if diff < 0 else "equal")
    p_txt = "p = %s" % fmt(res["p"], 10)
    s = ("Mean paired difference (%s - %s) = %s%s (sample SD of differences = %s%s; n=%d; "
         "df=%d; t=%s; %s). The %s%% t interval for the mean difference is [%s, %s]%s. "
         "The %s measurement is %s than %s on average."
         % (label_comp, label_base, fmt(diff, 10), _us(unit), fmt(res["sd_diff"], 10), _us(unit),
            res["n"], res["df"], fmt(res["t"], 8), p_txt, fmt(ci_level * 100, 2),
            fmt(res["ci_low"], 10), fmt(res["ci_high"], 10), _us(unit),
            label_comp, direction, label_base))
    s += (" Test result: " + (("statistically significant" if sig else "not statistically significant")
                              + " at alpha=%s." % fmt(alpha, 2)))
    if not sig:
        s += (" The interval includes 0, so the data do not rule out no mean difference; "
              "this is not evidence of equivalence.")
    if dz is not None:
        s += (" Standardized mean difference dz = %s (mean difference / SD of differences; "
              "descriptive effect size for the paired design)." % fmt(dz, 4))
    s += (" The interval describes uncertainty of the mean difference under the paired design "
          "and the normality assumption; it is not an individual-range interval.")
    return s


def write_out(out_dir, rel, obj):
    full = os.path.join(out_dir, rel)
    parent = os.path.dirname(full)
    if parent:
        os.makedirs(parent, exist_ok=True)
    write_json(full, obj)


def write_report(path, case_id, status, analysis, warnings, limitations, plan, source_info, audit_rows):
    L = []
    c = analysis["cleaning"]
    L.append("# Statistical analysis report (case %s)" % case_id)
    L.append("")
    L.append("Status: **%s**" % status)
    L.append("")
    L.append("## 1. Input and cleaning")
    L.append("- Input file: `%s` (source sha256 recorded in audit.json)." % source_info["name"])
    if plan["design"] == "paired":
        L.append("- Design: paired wide table. Id=`%s`; baseline=`%s`; comparison=`%s`; direction `%s - %s`."
                 % (plan["columns"]["id"], plan["columns"]["baseline"],
                    plan["columns"]["comparison"], plan["columns"]["comparison"],
                    plan["columns"]["baseline"]))
    else:
        L.append("- Design: independent two-group. Unit=`%s`; arm=`%s`; value=`%s`."
                 % (plan["columns"]["unit"], plan["columns"]["arm"], plan["columns"]["value"]))
    L.append("- Data rows: %d; kept: %d; exact duplicates removed: %d; incomplete: %d; excluded: %d."
             % (c["rows_total"], c["rows_kept"], c["duplicates_removed"],
                c.get("incomplete", 0), c.get("rows_excluded", 0)))
    if plan["design"] == "paired":
        L.append("- Complete pairs analysed: n=%d; conflicting-id pairs excluded: %d."
                 % (c["n_pairs"], c.get("conflict_pairs", 0)))
    else:
        L.append("- Unit records after aggregation: %d (analysed: %s=%d, %s=%d)."
                 % (c["units_total"], plan["comparison"]["a"], c["units_a"],
                    plan["comparison"]["b"], c["units_b"]))
    L.append("")
    if plan["design"] == "paired":
        L.append("## 2. Paired differences (per pair)")
        L.append("")
        L.append("| row | id | %s | %s | %s - %s |" % (plan["columns"]["baseline"],
                 plan["columns"]["comparison"], plan["columns"]["comparison"],
                 plan["columns"]["baseline"]))
        L.append("|-|-|-|-|-|")
        kept_rows = [r for r in audit_rows if r.get("action") == "keep"]
        for r in kept_rows[:200]:
            L.append("| %s | %s | %s | %s | %s |" % (
                r["row"], r["id"], fmt(r.get(plan["columns"]["baseline"] + "_value"), 10),
                fmt(r.get(plan["columns"]["comparison"] + "_value"), 10), fmt(r.get("diff"), 10)))
        if len(kept_rows) > 200:
            L.append("")
            L.append("(first 200 of %d kept pairs shown; full rows in audit.json)" % len(kept_rows))
        other = [r for r in audit_rows if r.get("action") != "keep"]
        if other:
            L.append("")
            L.append("Excluded/non-kept rows: " + "; ".join(
                "row %s %s" % (r["row"], r["action"]) for r in other[:50]))
        L.append("")
        L.append("## 3. Descriptive statistics")
        L.append("")
        L.append("| series | n | mean | SD | median | min | max | IQR | outliers (1.5 IQR) |")
        L.append("|-|-|-|-|-|-|-|-|-|")
        for name in ("baseline", "comparison", "paired_differences"):
            d = analysis["descriptive"][name]
            label = {"baseline": plan["columns"]["baseline"],
                     "comparison": plan["columns"]["comparison"],
                     "paired_differences": "difference"}[name]
            L.append("| %s | %d | %s | %s | %s | %s | %s | %s | %d |" % (
                label, d["n"], fmt(d.get("mean")), fmt(d.get("sd")), fmt(d.get("median")),
                fmt(d.get("min")), fmt(d.get("max")), fmt(d.get("iqr")), d.get("outlier_count", 0)))
        L.append("")
        L.append("## 4. Assumption diagnostics (paired differences)")
        L.append("")
        diag = analysis["diagnostics"]
        sw = diag["normality"]
        if sw.get("W") is None:
            L.append("- Shapiro-Wilk: n=%d, %s" % (sw["n"], sw.get("note", "not computed")))
        else:
            L.append("- Shapiro-Wilk: W=%s, p=%s (n=%d)" % (fmt(sw["W"]), fmt(sw["p"]), sw["n"]))
        shape = diag["difference_distribution"]
        L.append("- Skewness=%s, excess kurtosis=%s (population-moment conventions)."
                 % (fmt(shape.get("skewness")), fmt(shape.get("excess_kurtosis"))))
        d = analysis["descriptive"]["paired_differences"]
        if d.get("outliers_tukey_1.5iqr"):
            L.append("- Tukey 1.5*IQR outliers (retained, flagged): %s"
                     % ", ".join(fmt(x) for x in d["outliers_tukey_1.5iqr"]))
        else:
            L.append("- No points outside Tukey 1.5*IQR fences.")
        L.append("- Normality tests have low power at small n; the preset paired t-test is kept, "
                 "not selected or switched by test p-values.")
        L.append("")
        L.append("## 5. Primary comparison: paired t-test (%s - %s)"
                 % (plan["columns"]["comparison"], plan["columns"]["baseline"]))
        L.append("")
        p = analysis["primary"]
        L.append("- n pairs: %s; df: %s" % (p["n"], fmt(p["df"])))
        L.append("- Mean difference: %s%s" % (fmt(p.get("mean_diff")), _us(plan["unit"])))
        L.append("- SD of differences (sample, n-1): %s%s" % (fmt(p.get("sd_diff")), _us(plan["unit"])))
        L.append("- SE: %s; t: %s; p (two-sided): %s"
                 % (fmt(p.get("se")), fmt(p.get("t"), 8), fmt(p.get("p"), 10)))
        L.append("- %s%% CI: [%s, %s]%s" % (fmt(plan["ci_level"] * 100, 2),
                 fmt(p.get("ci_low")), fmt(p.get("ci_high")), _us(plan["unit"])))
        eff = analysis["effect_size"]
        L.append("- Effect size: Cohen dz=%s (descriptive, difference/SD of differences)."
                 % fmt(eff.get("cohens_dz"), 6))
        L.append("")
        L.append("Interpretation: " + analysis["interpretation"])
        L.append("")
    else:
        L.append("## 2. Descriptive statistics by group (per independent unit)")
        L.append("")
        L.append("| group | n | mean | SD | median | min | max | IQR | outliers (1.5 IQR) |")
        L.append("|-|-|-|-|-|-|-|-|-|")
        for g in plan["group_order"]:
            d = analysis["descriptive"][g]
            L.append("| %s | %d | %s | %s | %s | %s | %s | %s | %d |" % (
                g, d["n"], fmt(d.get("mean")), fmt(d.get("sd")), fmt(d.get("median")),
                fmt(d.get("min")), fmt(d.get("max")), fmt(d.get("iqr")),
                d.get("outlier_count", 0)))
        L.append("")
        L.append("## 3. Assumption diagnostics")
        L.append("")
        for g in plan["group_order"]:
            diag = analysis["diagnostics"]["normality_by_group"][g]
            if diag.get("W") is None:
                L.append("- Shapiro-Wilk %s: n=%d, %s" % (g, diag["n"], diag.get("note", "not computed")))
            else:
                L.append("- Shapiro-Wilk %s: W=%s, p=%s (n=%d)"
                         % (g, fmt(diag["W"]), fmt(diag["p"]), diag["n"]))
        lev = analysis["diagnostics"]["variance"]
        if lev.get("F") is None:
            L.append("- Levene: %s" % lev.get("note", "not computed"))
        else:
            L.append("- Levene (center=median): F=%s, df=(%d,%d), p=%s"
                     % (fmt(lev["F"]), lev["df1"], lev["df2"], fmt(lev["p"])))
        L.append("- Note: with small n, normality/variance tests have low power and are not used "
                 "to switch the preset test.")
        L.append("")
        L.append("## 4. Primary comparison: %s minus %s"
                 % (plan["comparison"]["b"], plan["comparison"]["a"]))
        L.append("")
        p = analysis["primary"]
        L.append("- Preset test: %s" % p["method"])
        L.append("- n: %s=%d, %s=%d" % (plan["comparison"]["a"], p["n_a"],
                                        plan["comparison"]["b"], p["n_b"]))
        L.append("- Mean difference (%s - %s): %s%s"
                 % (plan["comparison"]["b"], plan["comparison"]["a"],
                    fmt(p.get("diff_b_minus_a")), _us(plan["unit"])))
        L.append("- %s%% CI: [%s, %s]%s" % (fmt(plan["ci_level"] * 100, 2),
                 fmt(p.get("ci_lower")), fmt(p.get("ci_upper")), _us(plan["unit"])))
        L.append("- df: %s; t: %s; p (two-sided): %s"
                 % (fmt(p["df"]), fmt(p["t"], 8), fmt(p.get("p"), 10)))
        eff = analysis["effect_size"]
        L.append("- Effect size: Cohen d=%s, Hedges g=%s (b-a, pooled SD)"
                 % (fmt(eff.get("cohens_d"), 6), fmt(eff.get("hedges_g"), 6)))
        L.append("")
        L.append("Interpretation: " + analysis["interpretation"])
        L.append("")
    L.append("## 6. Quality checks and warnings")
    if warnings:
        for w in warnings:
            L.append("- " + w)
    else:
        L.append("- No warnings.")
    L.append("")
    L.append("## 7. Limitations")
    if limitations:
        for w in limitations:
            L.append("- " + w)
    else:
        L.append("- None recorded beyond the stated assumptions.")
    L.append("")
    L.append("## 8. Reproducibility")
    L.append("- Script version: %s; Python: %s." % (VERSION, sys.version.split()[0]))
    L.append("- Command: `python analyze.py --input <input> --case <case.json> --out <out>`"
             + (" --design paired" if plan["design"] == "paired" else ""))
    L.append("- Plan: plan.json; results: analysis.json; sorted audit: sorted_audit.csv; "
             "row audit: audit.json.")
    L.append("- Random seed for any permutation: %d." % plan["seed"])
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(L) + "\n")

def _is_numeric_column(header, body, col):
    ci = header.index(col)
    vals = []
    for row in body:
        raw = row[ci].strip() if ci < len(row) else ""
        if not is_missing(raw):
            vals.append(raw)
    if not vals:
        return False
    return sum(1 for v in vals if to_float(v) is not None) >= 0.8 * len(vals)


def _guess_unit_from_task(path):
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


def _find_input(input_path, case_path):
    p = Path(input_path)
    if p.is_dir():
        if case_path is None and (p / "case.json").is_file():
            case_path = str(p / "case.json")
        cands = [f for f in sorted(p.iterdir()) if f.is_file()
                 and f.suffix.lower() in (".csv", ".tsv", ".txt", ".sqlite", ".sqlite3", ".db")
                 and f.name.lower() not in ("task.md",)]
        if len(cands) == 1:
            return str(cands[0]), case_path
        if not cands:
            die("no data file found in directory %s" % p)
        die("multiple data files in %s: %r; pass --input <file>" % (p, [c.name for c in cands]))
    return str(p), case_path


def _contract_aliases(contract, result, out_dir):
    if not isinstance(contract, dict):
        return
    files = {f for f in os.listdir(out_dir) if os.path.isfile(os.path.join(out_dir, f))}
    for k, spec in contract.items():
        if k in result:
            continue
        if isinstance(spec, dict) and spec.get("type") == "path":
            v = spec.get("value")
            if isinstance(v, str) and v in files:
                result[k] = v


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, help="input CSV/TSV/SQLite file or directory")
    ap.add_argument("--case", default=None, help="case.json path (optional)")
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--design", default="auto", choices=["auto", "independent", "paired"],
                    help="independent two-group long format or paired wide format")
    ap.add_argument("--pair", default=None, help="paired columns as BASELINE:COMPARISON (direction comparison - baseline)")
    ap.add_argument("--baseline-col", default=None, help="paired baseline column")
    ap.add_argument("--comparison-col", default=None, help="paired comparison column")
    ap.add_argument("--table", default=None, help="SQLite table name")
    ap.add_argument("--where", default=None, help="SQLite equality filter as JSON object")
    ap.add_argument("--task", default=None, help="task.md path (optional unit hint)")
    ap.add_argument("--unit", default=None, help="id/unit column override")
    ap.add_argument("--arm", default=None, help="arm/group column override")
    ap.add_argument("--value", default=None, help="value column override")
    ap.add_argument("--group-a", default=None, help="baseline group label (default: first in case/observed)")
    ap.add_argument("--group-b", default=None, help="comparison group label (default: second)")
    ap.add_argument("--test", default="welch", choices=["welch", "student", "permutation"])
    ap.add_argument("--alpha", type=float, default=0.05)
    ap.add_argument("--ci-level", type=float, default=0.95)
    ap.add_argument("--n-perm", type=int, default=2000)
    ap.add_argument("--seed", type=int, default=SEED_DEFAULT)
    ap.add_argument("--expected-unit", default=None, help="measurement unit label (from task/dictionary)")
    args = ap.parse_args(argv)

    input_path, case_path = _find_input(args.input, args.case)
    case = {}
    if case_path:
        try:
            case = read_json(case_path)
        except Exception as exc:
            die("cannot read case json: %s" % exc)
    out_dir = args.out
    os.makedirs(out_dir, exist_ok=True)
    contract = case.get("output_contract") if isinstance(case.get("output_contract"), dict) else {}
    paths = {"analysis": "analysis.json", "report": "report.md", "audit": "audit.json",
             "plan": "plan.json", "script": "analyze.py"}
    for k in list(paths):
        if isinstance(contract.get(k), dict) and isinstance(contract[k].get("value"), str):
            v = contract[k]["value"]
            if v and not os.path.isabs(v) and ".." not in v.replace("\\", "/").split("/"):
                paths[k] = v
    if len(set(paths.values())) < len(paths):
        die("output_contract paths collide: %r" % (paths,))
    where = json.loads(args.where) if args.where else None
    header, body, meta = read_input(input_path, table=args.table, where=where)
    cid = case.get("case_id") or Path(input_path).stem
    unit_label = (args.expected_unit or case.get("unit") or
                  _guess_unit_from_task(args.task or str(Path(input_path).parent / "task.md")) or "")

    # ---------- choose design ----------
    arm_try = None
    if args.arm:
        arm_try = args.arm if args.arm in header else die("--arm column %r not in %r" % (args.arm, header))
    else:
        arm_try = detect_column(header, ARM_CANDIDATES, None, "arm")
    design = args.design
    if design == "auto":
        if args.pair or args.baseline_col or args.comparison_col:
            design = "paired"
        elif arm_try is not None:
            design = "independent"
        else:
            id_try = args.unit or detect_column(header, UNIT_CANDIDATES, None, "unit")
            nums = [h for h in header if h != id_try and _is_numeric_column(header, body, h)]
            design = "paired" if len(nums) >= 2 else "independent"

    warnings, limitations = [], []
    import hashlib
    with open(input_path, "rb") as fh:
        snapshot_hash = hashlib.sha256(fh.read()).hexdigest()

    if design == "paired":
        # ---------- paired wide format ----------
        if args.unit:
            id_col = args.unit if args.unit in header else die("--unit column %r not in %r" % (args.unit, header))
        else:
            id_col = detect_column(header, UNIT_CANDIDATES, None, "unit")
            if id_col is None:
                id_col = header[0]
                limitations.append("identifier column auto-selected as first column %r; pass --unit to override" % id_col)
        base_col = comp_col = None
        if args.pair:
            parts = [p.strip() for p in re.split(r"[:>,]", args.pair) if p.strip()]
            if len(parts) != 2:
                die("--pair must be BASELINE:COMPARISON")
            base_col, comp_col = parts
        elif args.baseline_col or args.comparison_col:
            if not (args.baseline_col and args.comparison_col):
                die("pass both --baseline-col and --comparison-col")
            base_col, comp_col = args.baseline_col, args.comparison_col
        else:
            nums = [h for h in header if h != id_col and _is_numeric_column(header, body, h)]
            if len(nums) == 2:
                base_col, comp_col = nums[0], nums[1]
            elif args.value and len(nums) >= 2:
                other = [h for h in nums if h != args.value]
                base_col, comp_col = other[0], args.value
            else:
                die("paired design needs two numeric measurement columns; numeric candidates=%r in header %r; "
                    "pass --pair BASELINE:COMPARISON" % (nums, header))
        for c in (base_col, comp_col):
            if c not in header:
                die("paired column %r not in header %r" % (c, header))
        if len({id_col, base_col, comp_col}) < 3:
            die("id/baseline/comparison columns must be distinct: %r" % ([id_col, base_col, comp_col],))

        records, audit_rows, conflicts = clean_paired(header, body, id_col, base_col, comp_col)
        action_counts = Counter(r["action"] for r in audit_rows)
        n_rows = len(body)
        n_kept = action_counts["keep"]
        n_dups = action_counts["duplicate"]
        n_incomplete = action_counts["incomplete"]
        n_excluded = action_counts["excluded"] + action_counts["conflict"]
        cleaning_summary = {
            "rows_total": n_rows, "rows_kept": n_kept,
            "duplicates_removed": n_dups, "incomplete": n_incomplete,
            "rows_excluded": n_excluded, "conflict_pairs": len(conflicts),
            "n_pairs": len(records), "rows_not_analysed": n_rows - len(records),
            "action_counts": dict(sorted(action_counts.items())),
        }
        base_vals = [r["base"] for r in records]
        comp_vals = [r["comp"] for r in records]
        diffs = [r["diff"] for r in records]
        primary = paired_stats(diffs, args.ci_level)
        primary["diff_b_minus_a"] = primary.get("mean_diff")
        primary["ci_lower"] = primary.get("ci_low")
        primary["ci_upper"] = primary.get("ci_high")
        primary["n_a"] = primary.get("n")
        primary["n_b"] = primary.get("n")
        primary["mean_a"] = mean(base_vals) if base_vals else None
        primary["mean_b"] = mean(comp_vals) if comp_vals else None
        diag_sw = shapiro_wilk(diffs)
        diff_desc = describe(diffs, unit_label)
        diagnostics = {
            "normality": diag_sw,
            "difference_distribution": skew_kurt(diffs),
            "outliers_tukey_1.5iqr": diff_desc["outliers_tukey_1.5iqr"],
            "note": "Diagnostics describe the paired differences; the paired t-test is preset and not switched by test p-values.",
        }
        if not unit_label:
            limitations.append("measurement unit not specified in case.json/task.md/--expected-unit; numerical labels omit units")
        if n_dups:
            warnings.append("%d exact duplicate pair row(s) removed (first occurrence kept); different ids with equal values were kept." % n_dups)
        if n_incomplete:
            warnings.append("%d row(s) with missing baseline or comparison value excluded as incomplete (no imputation)." % n_incomplete)
        if conflicts:
            limitations.append("%d id(s) had conflicting value pairs after duplicate removal and were excluded: %r"
                               % (len(conflicts), [c["id"] for c in conflicts]))
        if primary.get("t") is None:
            status = "partial"
            limitations.append("Paired t-test not computed: " + (primary.get("note") or "insufficient complete pairs"))
        else:
            status = "ok"
        if primary.get("n", 0) < 5:
            limitations.append("Small sample (n=%d pairs): normality cannot be assessed reliably; paired t-test used as preset with approximate-normal assumption." % primary.get("n", 0))
        elif diag_sw.get("p") is not None and diag_sw["p"] < 0.05:
            warnings.append("Shapiro-Wilk p=%s flags non-normality of paired differences; interpret the preset paired t-test with caution." % fmt(diag_sw["p"], 6))
        if diff_desc["outlier_count"]:
            warnings.append("%d possible outlier difference(s) by 1.5*IQR fence (%s); retained and flagged, not deleted."
                            % (diff_desc["outlier_count"], ", ".join(fmt(x) for x in diff_desc["outliers_tukey_1.5iqr"])))
        dz = None
        if primary.get("sd_diff"):
            dz = primary["mean_diff"] / primary["sd_diff"]
        effect = {"cohens_dz": dz, "definition": "mean paired difference / sample SD of differences",
                  "note": "descriptive standardized effect for paired design"}
        if primary.get("t") is not None:
            interpretation = interpret_paired(primary, unit_label, base_col, comp_col,
                                              args.alpha, dz, args.ci_level)
        else:
            interpretation = "Paired comparison not computed: " + (primary.get("note") or "insufficient data")
        plan = {
            "case_id": cid,
            "analysis_type": "paired two-condition comparison of means (wide paired records)",
            "design": "paired",
            "input": meta["file"],
            "columns": {"id": id_col, "baseline": base_col, "comparison": comp_col},
            "comparison": {"a": base_col, "b": comp_col,
                           "direction": "%s - %s" % (comp_col, base_col), "two_sided": True},
            "unit": unit_label, "primary_test": "paired t-test (two-sided)",
            "alpha": args.alpha, "ci_level": args.ci_level, "seed": args.seed,
            "missing_policy": "a pair missing either measurement is excluded as incomplete; no imputation",
            "duplicate_policy": "exact duplicate (id + two values) keeps first; different ids are never duplicates",
            "conflict_policy": "same id with distinct value pairs after exact-dedup is excluded, never averaged",
            "outlier_policy": "flag by 1.5*IQR fence (Tukey) and retain; no deletion",
            "normality_policy": "report Shapiro-Wilk on differences; preset paired t-test is not switched on test p-values",
            "script_version": VERSION,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "output_paths": {"analysis": paths["analysis"], "report": paths["report"],
                             "audit": paths["audit"], "plan": paths["plan"], "script": paths["script"]},
        }
        analysis_obj = OrderedDict()
        analysis_obj["case_id"] = cid
        analysis_obj["design"] = "paired"
        analysis_obj["methods"] = {
            "primary_test": "paired t-test (two-sided), difference = %s - %s" % (comp_col, base_col),
            "assumptions": "pairs are independent; paired differences approximately normal (checked diagnostically, not used to switch methods)",
            "effect_size": "Cohen dz = mean(diff) / sample SD(diff) (descriptive)",
            "ci": "%.0f%% t interval for the mean paired difference" % (args.ci_level * 100),
        }
        analysis_obj["cleaning"] = cleaning_summary
        analysis_obj["descriptive"] = {
            "baseline": describe(base_vals, unit_label),
            "comparison": describe(comp_vals, unit_label),
            "paired_differences": diff_desc,
        }
        analysis_obj["diagnostics"] = diagnostics
        analysis_obj["primary"] = primary
        analysis_obj["effect_size"] = effect
        analysis_obj["interpretation"] = interpretation
        analysis_obj["conflicts"] = conflicts
        # flattened root fields required by reporting contracts
        for k in ("n", "mean_diff", "sd_diff", "df", "t", "p", "ci_low", "ci_high"):
            analysis_obj[k] = primary.get(k)
        analysis_obj["alpha"] = args.alpha
        analysis_obj["ci_level"] = args.ci_level
        analysis_obj["unit"] = unit_label
        audit_obj = {
            "case_id": cid,
            "source_snapshot": {"file": meta["file"], "sha256": snapshot_hash,
                                "rows": n_rows, "columns": header},
            "rules": [
                "exact duplicate pair rows (same id and both values) collapse to first occurrence",
                "a row missing either measurement is incomplete and excluded (complete-pair analysis), not imputed",
                "different ids with equal values are NOT duplicates",
                "one id contributes one baseline/comparison pair; conflicting pairs for one id are excluded",
                "paired difference = comparison - baseline",
            ],
            "rows": audit_rows,
            "row_audit": audit_rows,
            "unit_audit": [],
            "conflicts": conflicts,
            "counts": cleaning_summary,
        }
        sorted_header = ["row", "id", base_col, comp_col, "diff", "action", "reason"]
        def sorted_row(r):
            return [r["row"], r["id"], r.get(base_col, ""), r.get(comp_col, ""),
                    "" if r.get("diff") is None else repr(r.get("diff")),
                    r["action"], r["reason"]]
    else:
        # ---------- independent two-group long format ----------
        unit_col = args.unit if args.unit else detect_column(header, UNIT_CANDIDATES, None, "unit")
        if unit_col is None:
            die("cannot auto-detect unit/id column in %r; pass --unit" % (header,))
        arm_col = arm_try
        if arm_col is None:
            die("cannot auto-detect arm/group column in %r; pass --arm or --design paired" % (header,))
        value_col = args.value if args.value else detect_column(header, VALUE_CANDIDATES, None, "value")
        if value_col is None:
            nums = [h for h in header if h not in (unit_col, arm_col) and _is_numeric_column(header, body, h)]
            if len(nums) == 1:
                value_col = nums[0]
            else:
                die("cannot auto-detect value column in %r; pass --value (numeric candidates=%r)" % (header, nums))
        if len({unit_col, arm_col, value_col}) < 3 or any(c not in header for c in (unit_col, arm_col, value_col)):
            die("unit/arm/value columns must be distinct header names: %r" % ([unit_col, arm_col, value_col],))
        idx_arm = header.index(arm_col)
        observed_arms = []
        for r in body:
            if idx_arm < len(r):
                v = r[idx_arm].strip()
                if v:
                    observed_arms.append(v)
        groups = detect_group_order(case, observed_arms, [])
        spelling = {}
        for v in observed_arms:
            spelling.setdefault(v.lower(), v)
        if len(groups) < 2:
            uniq = sorted(set(spelling.values()))
            if len(uniq) < 2:
                die("fewer than two group levels found in arm column: %r" % (uniq,))
            groups = uniq
        canon = {g.lower(): g for g in groups}
        groups = [canon.get(spelling.get(g.lower(), g).lower(), g) for g in groups]
        if args.group_a and args.group_b:
            ga, gb = args.group_a, args.group_b
            if ga not in groups or gb not in groups:
                die("--group-a/--group-b must be among %r" % (groups,))
        else:
            if len(groups) != 2:
                die("independent mode supports exactly two groups; observed %r (set case group_order/groups "
                    "to select two or use paired mode)" % (groups,))
            ga, gb = groups[0], groups[1]
        groups = [ga, gb]

        records, audit_rows = clean_data(header, body, unit_col, arm_col, value_col, groups)
        unit_records, conflicts, unit_audit = aggregate_by_unit(records, groups)
        action_counts = Counter(r["action"] for r in audit_rows)
        n_rows = len(body)
        n_dups = action_counts["duplicate"]
        n_kept = action_counts["keep"]
        n_incomplete = action_counts["incomplete"]
        n_excl = action_counts["excluded"]
        vals = {ga: [], gb: []}
        for u in unit_records:
            if u["arm"] in vals:
                vals[u["arm"]].append(u["value"])
        a_vals, b_vals = vals[ga], vals[gb]
        cleaning_summary = {
            "rows_total": n_rows, "rows_kept": n_kept,
            "rows_excluded": n_excl, "duplicates_removed": n_dups,
            "incomplete": n_incomplete,
            "rows_after_row_level_cleaning": len(records),
            "units_total": len(unit_audit), "units_analysed": len(unit_records),
            "units_a": len(a_vals), "units_b": len(b_vals),
            "excluded_units_cross_arm": sum(1 for c in conflicts if c["kind"] == "cross_arm"),
            "units_aggregated_within_arm": sum(1 for c in conflicts if c["kind"] == "within_unit_conflict"),
            "missing_values_excluded": n_incomplete,
            "rows_not_analysed": n_rows - len(records),
            "action_counts": dict(sorted(action_counts.items())),
        }
        if n_dups:
            warnings.append("%d exact duplicate record(s) removed (first occurrence kept); same value "
                            "on different units was not treated as a duplicate." % n_dups)
        if n_incomplete:
            warnings.append("%d row(s) with missing value excluded (complete-case; no imputation)." % n_incomplete)
        if cleaning_summary["excluded_units_cross_arm"]:
            limitations.append("%d unit(s) appeared in both arms and were excluded from analysis."
                               % cleaning_summary["excluded_units_cross_arm"])
        if cleaning_summary["units_aggregated_within_arm"]:
            limitations.append("%d unit(s) had multiple distinct values within one arm; their mean was "
                               "used as one unit (see conflicts in audit.json)."
                               % cleaning_summary["units_aggregated_within_arm"])
        if n_excl:
            warnings.append("%d row(s) excluded for reasons other than missing value (invalid arm/value/unit); "
                            "see audit.json." % n_excl)
        if not unit_label:
            limitations.append("measurement unit not specified in case.json/task.md/--expected-unit; numerical labels omit units")
        descriptive = {g: describe(vals[g], unit_label) for g in groups}
        diagnostics = {
            "normality_by_group": {g: shapiro_wilk(vals[g]) for g in groups},
            "variance": levene_test(a_vals, b_vals),
            "note": ("Normality and variance tests are diagnostic only for very small n; the preset "
                     "test is not switched based on their p-values."),
        }
        for g in groups:
            if descriptive[g]["outlier_count"]:
                warnings.append("group %s: %d possible outlier(s) by 1.5*IQR fence (values %r); "
                                "retained and flagged, not deleted."
                                % (g, descriptive[g]["outlier_count"], descriptive[g]["outliers_tukey_1.5iqr"]))
            if len(vals[g]) < 2:
                limitations.append("group %s has fewer than 2 independent units; variance/CI not estimable." % g)
        if len(a_vals) < 2 or len(b_vals) < 2:
            primary = {"method": "not computed", "n_a": len(a_vals), "n_b": len(b_vals),
                       "degenerate": True, "note": "need at least 2 units per group"}
            for k in ("mean_a", "mean_b", "diff_b_minus_a", "se", "df", "t", "p",
                      "ci_lower", "ci_upper", "ci_low", "ci_high"):
                primary[k] = None
            primary["ci_level"] = args.ci_level
            limitations.append("Primary test not computed: fewer than 2 independent units per group.")
        elif args.test == "student":
            primary = student_tests(a_vals, b_vals, ga, gb, args.ci_level)
        else:
            primary = welch_tests(a_vals, b_vals, ga, gb, args.ci_level)
            if args.test == "permutation":
                primary["method"] = "Welch t-test (two-sided) with permutation sensitivity check"
        primary["ci_low"] = primary.get("ci_lower")
        primary["ci_high"] = primary.get("ci_upper")
        if primary.get("degenerate") and primary.get("note"):
            warnings.append("Degenerate comparison: " + primary["note"])
        if args.test == "permutation" and len(a_vals) >= 2 and len(b_vals) >= 2:
            perm = permutation_test(a_vals, b_vals, ga, gb, args.n_perm, args.seed)
            primary["permutation"] = perm
            if primary.get("p") is not None and abs(perm["p"] - primary["p"]) > 0.02:
                warnings.append("Permutation p=%s differs from Welch p=%s; inspect distribution and outliers."
                                % (fmt(perm["p"], 6), fmt(primary["p"], 6)))
        effect = effect_size(a_vals, b_vals, args.ci_level) if len(a_vals) >= 2 and len(b_vals) >= 2 else {
            "cohens_d": None, "hedges_g": None, "d_ci_lower": None, "d_ci_upper": None, "d_df": None,
            "d_ci_level": args.ci_level}
        if primary.get("cohens_d") is None:
            for k in ("cohens_d", "hedges_g", "d_ci_lower", "d_ci_upper"):
                primary[k] = effect.get(k)
        if effect.get("note"):
            warnings.append("Effect size: " + effect["note"])
        if primary.get("t") is not None:
            interpretation = interpret_test(primary, effect, args.alpha, unit_label, ga, gb, args.ci_level)
            status = "ok"
        else:
            interpretation = "Primary comparison not computed: " + (primary.get("note") or "insufficient data")
            status = "partial"
        if args.test in ("welch", "student"):
            norm = diagnostics["normality_by_group"]
            small = min(len(a_vals), len(b_vals)) < 5
            if small:
                limitations.append("Small group size (n_min=%d): normality and variance tests have very "
                                   "low power; Welch t is used as preset, distributional assumptions "
                                   "cannot be verified." % min(len(a_vals), len(b_vals)))
            elif any(norm[g].get("p") is not None and norm[g]["p"] < 0.05 for g in groups):
                limitations.append("Normality test flagged a group (p<0.05); Welch t relies on CLT for "
                                   "large n. Interpret with caution; do not switch methods on one test.")
            if diagnostics["variance"].get("p") is not None and diagnostics["variance"]["p"] < 0.05:
                warnings.append("Levene test p=%s indicates unequal variances; Welch t (default) does "
                                "not assume equal variances, so the preset test remains valid."
                                % fmt(diagnostics["variance"]["p"], 6))
        plan = {
            "case_id": cid,
            "analysis_type": "two-group comparison of means (independent experimental units)",
            "design": "independent",
            "input": meta["file"],
            "columns": {"unit": unit_col, "arm": arm_col, "value": value_col},
            "group_order": groups,
            "comparison": {"a": ga, "b": gb, "direction": "%s - %s" % (gb, ga), "two_sided": True},
            "unit": unit_label,
            "primary_test": primary.get("method"),
            "alpha": args.alpha, "ci_level": args.ci_level,
            "seed": args.seed, "n_perm": args.n_perm,
            "missing_policy": "complete-case per available field (row-level exclusion, no imputation)",
            "duplicate_policy": "exact duplicate (unit, arm, value) -> keep first; same value on different units is kept",
            "unit_aggregation": "one independent unit = one row; multiple distinct values in same arm averaged and flagged; cross-arm unit excluded",
            "outlier_policy": "flag by 1.5*IQR fence (Tukey) and retain; no deletion",
            "normality_policy": "report Shapiro-Wilk and Levene; do not switch preset test on test p-values",
            "script_version": VERSION,
            "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "output_paths": {"analysis": paths["analysis"], "report": paths["report"],
                             "audit": paths["audit"], "plan": paths["plan"], "script": paths["script"]},
        }
        analysis_obj = OrderedDict()
        analysis_obj["case_id"] = cid
        analysis_obj["design"] = "independent"
        analysis_obj["methods"] = {
            "primary_test": primary.get("method"),
            "assumptions": "independent units; Welch t does not assume equal variances; approximate normality of sampling distribution",
            "effect_size": "Cohen d (b-a) with pooled SD; Hedges g small-sample correction",
            "ci": "%.0f%% CI for mean difference b-a (t interval)" % (args.ci_level * 100),
        }
        analysis_obj["cleaning"] = cleaning_summary
        analysis_obj["descriptive"] = descriptive
        analysis_obj["diagnostics"] = diagnostics
        analysis_obj["primary"] = primary
        analysis_obj["effect_size"] = effect
        analysis_obj["interpretation"] = interpretation
        analysis_obj["conflicts"] = conflicts
        for k in ("n_a", "n_b", "mean_diff", "df", "t", "p", "ci_low", "ci_high"):
            if k == "mean_diff":
                analysis_obj[k] = primary.get("diff_b_minus_a")
            else:
                analysis_obj[k] = primary.get(k)
        analysis_obj["alpha"] = args.alpha
        analysis_obj["ci_level"] = args.ci_level
        analysis_obj["unit"] = unit_label
        audit_obj = {
            "case_id": cid,
            "source_snapshot": {"file": meta["file"], "sha256": snapshot_hash,
                                "rows": n_rows, "columns": header},
            "rules": [
                "exact duplicate rows (unit, arm, value) collapse to first occurrence",
                "missing values excluded from analysis (complete-case), not imputed",
                "same value on different units is NOT a duplicate",
                "one experimental unit contributes exactly one value per comparison",
            ],
            "rows": audit_rows,
            "row_audit": audit_rows,
            "unit_audit": unit_audit,
            "conflicts": conflicts,
            "counts": cleaning_summary,
        }
        sorted_header = ["row", "unit", "arm", "value", "action", "reason"]
        def sorted_row(r):
            return [r["row"], r["unit"], r["arm_raw"], r.get("value", ""), r["action"], r["reason"]]

    # ---------- assemble & write ----------
    write_json(os.path.join(out_dir, paths["analysis"]), analysis_obj)
    write_json(os.path.join(out_dir, paths["audit"]), audit_obj)
    write_json(os.path.join(out_dir, paths["plan"]), plan)
    with open(os.path.join(out_dir, "sorted_audit.csv"), "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(sorted_header)
        for r in audit_rows:
            w.writerow(sorted_row(r))

    result = OrderedDict()
    result["case_id"] = cid
    result["status"] = status
    result["limitations"] = list(limitations)
    result["warnings"] = list(warnings)
    for k in ("analysis", "report", "audit", "script", "plan"):
        result[k] = paths[k]
    result["inputs"] = {"input_file": meta["file"], "sha256": snapshot_hash}
    result["script_version"] = VERSION
    write_report(os.path.join(out_dir, paths["report"]), cid, status,
                 analysis_obj, warnings, limitations, plan,
                 {"name": meta["file"]}, audit_rows)
    script_target = os.path.join(out_dir, paths["script"])
    try:
        with open(os.path.abspath(__file__), "rb") as fh:
            here_script = fh.read()
        with open(script_target, "rb") as fh:
            existing = fh.read()
    except Exception:
        existing = None
    if existing != here_script:
        parent = os.path.dirname(script_target)
        if parent:
            os.makedirs(parent, exist_ok=True)
        with open(script_target, "wb") as fh:
            fh.write(here_script)
    _contract_aliases(contract, result, out_dir)
    write_json(os.path.join(out_dir, "result.json"), result)
    print("OK case=%s design=%s status=%s -> %s" % (cid, design, status, out_dir))


if __name__ == "__main__":
    main()
