#!/usr/bin/env python3
"""Continuous-predictor OLS regression with residual diagnostics.

Fits y = b0 + b1*x1 + ... + bp*xp by Householder QR (standard library only),
reports coefficients with classical and HC3 robust inference, overall fit,
and diagnostics: Shapiro-Wilk residual normality, Breusch-Pagan
heteroscedasticity, Durbin-Watson order statistic, VIF multicollinearity,
leverage, internally studentized residuals, and Cook's distance. Also writes a
residual CSV and a two-panel SVG diagnostic plot. Inputs are never modified.

Usage:
    python regression.py --input data.csv --y outcome --x x1,x2 --out out
    python regression.py --input trial.sqlite --table obs --y y --x x1,x2 --out out
"""
from __future__ import annotations

import argparse
import base64
import csv
import hashlib
import html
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
Y_CANDIDATES = ("y", "outcome", "response", "dependent", "target", "score", "result", "value", "measure")
UNIT_CANDIDATES = ("sample_id", "subject_id", "specimen_id", "unit_id", "pair_id",
                   "probe_id", "coupon", "specimen", "probe", "participant_id")
ALLOWED_SQLITE_ACTIONS = {
    sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ,
    sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE,
}
BLOCKED_SQLITE_FUNCTIONS = {"load_extension", "writefile", "readfile", "edit", "fts3_tokenizer"}


class LinearAlgebraError(Exception):
    pass


# --------------------------------------------------------------- basic helpers
def die(msg, code=2):
    sys.stderr.write("ERROR: " + msg + "\n")
    sys.exit(code)


def read_json(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def write_json(path, obj):
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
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


def _gamma_series(a, x):
    maxit, eps, fpmin = 500, 3e-15, 1e-300
    ap = a
    summ = 1.0 / a
    delt = summ
    for _ in range(1, maxit + 1):
        ap += 1.0
        delt *= x / ap
        summ += delt
        if abs(delt) < abs(summ) * eps:
            break
    return summ * math.exp(-x + a * math.log(x) - math.lgamma(a))


def _gamma_cf(a, x):
    maxit, eps, fpmin = 500, 3e-15, 1e-300
    b = x + 1.0 - a
    c = 1.0 / fpmin
    d = 1.0 / b if abs(b) > fpmin else 1.0 / fpmin
    h = d
    for i in range(1, maxit + 1):
        an = -i * (i - a)
        b += 2.0
        d = an * d + b
        if abs(d) < fpmin:
            d = fpmin
        c = b + an / c
        if abs(c) < fpmin:
            c = fpmin
        d = 1.0 / d
        delt = d * c
        h *= delt
        if abs(delt - 1.0) < eps:
            break
    return math.exp(-x + a * math.log(x) - math.lgamma(a)) * h


def chi2_sf_p(x, df):
    if x is None or df is None or df <= 0:
        return None
    if x <= 0.0:
        return 1.0
    a, xx = df / 2.0, x / 2.0
    if xx < a + 1.0:
        p_lower = _gamma_series(a, xx)
        return max(0.0, min(1.0, 1.0 - p_lower))
    q_upper = _gamma_cf(a, xx)
    return max(0.0, min(1.0, q_upper))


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
        inner = gamma - math.log(1.0 - W) if W < 1.0 else gamma + 700.0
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


# ------------------------------------------------------------------ OLS core
def ols_fit(X, y):
    """Householder QR least squares for full-rank X (intercept included)."""
    n = len(X)
    m = len(X[0]) if n else 0
    if m == 0 or n < m:
        raise LinearAlgebraError("design matrix has too few rows")
    R = [row[:] for row in X]
    reflectors = []
    for k in range(m):
        normx = math.sqrt(sum(R[i][k] * R[i][k] for i in range(k, n)))
        if normx == 0.0 or not math.isfinite(normx):
            raise LinearAlgebraError("rank-deficient column at position %d" % (k + 1))
        x0 = R[k][k]
        alpha = -math.copysign(normx, x0) if x0 != 0.0 else -normx
        v = [0.0] * n
        for i in range(k, n):
            v[i] = R[i][k]
        v[k] -= alpha
        vnorm = math.sqrt(sum(v[i] * v[i] for i in range(k, n)))
        if vnorm == 0.0:
            raise LinearAlgebraError("degenerate Householder vector at column %d" % (k + 1))
        for i in range(k, n):
            v[i] /= vnorm
        for j in range(k, m):
            dot = sum(v[i] * R[i][j] for i in range(k, n))
            for i in range(k, n):
                R[i][j] -= 2.0 * v[i] * dot
        R[k][k] = alpha
        for i in range(k + 1, n):
            R[i][k] = 0.0
        reflectors.append((k, v))
    diag = [R[i][i] for i in range(m)]
    max_diag = max(abs(d) for d in diag)
    if max_diag == 0.0 or not math.isfinite(max_diag):
        raise LinearAlgebraError("zero or non-finite design rank")
    if min(abs(d) for d in diag) <= max(1e-12 * max_diag, 1e-300):
        raise LinearAlgebraError("design matrix is rank deficient (collinear/constant predictors)")
    # Reduced Q (n x m) = H_0 H_1 ... H_{m-1} [I_m; 0]
    Q = [[1.0 if i == j else 0.0 for j in range(m)] for i in range(n)]
    for k, v in reversed(reflectors):
        for j in range(m):
            dot = sum(v[i] * Q[i][j] for i in range(k, n))
            for i in range(k, n):
                Q[i][j] -= 2.0 * v[i] * dot
    Qty = [sum(Q[i][j] * y[i] for i in range(n)) for j in range(m)]
    beta = [0.0] * m
    for i in range(m - 1, -1, -1):
        s = Qty[i] - sum(R[i][j] * beta[j] for j in range(i + 1, m))
        beta[i] = s / R[i][i]
    fitted = [sum(X[i][j] * beta[j] for j in range(m)) for i in range(n)]
    resid = [y[i] - fitted[i] for i in range(n)]
    Rinv = [[0.0] * m for _ in range(m)]
    for col in range(m):
        for i in range(m - 1, -1, -1):
            s = 1.0 if i == col else 0.0
            s -= sum(R[i][j] * Rinv[j][col] for j in range(i + 1, m))
            Rinv[i][col] = s / R[i][i]
    bread = [[sum(Rinv[i][k] * Rinv[j][k] for k in range(m)) for j in range(m)]
             for i in range(m)]
    leverage = [sum(Q[i][j] * Q[i][j] for j in range(m)) for i in range(n)]
    return {
        "beta": beta, "fitted": fitted, "resid": resid,
        "R": R, "Q": Q, "Rinv": Rinv, "bread": bread,
        "Qty": Qty, "leverage": leverage, "diag": diag,
    }


def ols_r_squared(X, y):
    fit = ols_fit(X, y)
    sse = sum(e * e for e in fit["resid"])
    ybar = mean(y)
    sst = sum((v - ybar) ** 2 for v in y)
    if sst <= 0.0:
        return None, fit
    return max(0.0, min(1.0, 1.0 - sse / sst)), fit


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


def numeric_column_share(header, body, col):
    idx = header.index(col)
    seen = []
    for row in body:
        raw = row[idx].strip() if idx < len(row) else ""
        if not is_missing(raw):
            seen.append(to_float(raw) is not None)
    return (sum(seen) / len(seen)) if seen else 0.0


def clean_rows(header, body, y_col, x_cols, unit_col, order_col):
    yi = header.index(y_col)
    xis = [header.index(c) for c in x_cols]
    ui = header.index(unit_col) if unit_col else None
    oi = header.index(order_col) if order_col else None

    def cell(row, idx):
        return row[idx].strip() if idx < len(row) else ""

    audit_rows, valid_records = [], []
    for i, row in enumerate(body):
        rownum = i + 1
        yraw = cell(row, yi)
        xraws = [cell(row, idx) for idx in xis]
        uraw = cell(row, ui) if ui is not None else None
        oraw = cell(row, oi) if oi is not None else None
        entry = OrderedDict()
        entry["row"] = rownum
        entry["action"] = ""
        entry["reason"] = ""
        if ui is not None:
            entry["unit"] = uraw or None
        entry["y_raw"] = yraw
        entry["y"] = to_float(yraw)
        for c, raw in zip(x_cols, xraws):
            entry[c + "_raw"] = raw
            entry[c] = to_float(raw)
        missing = []
        if is_missing(yraw):
            missing.append(y_col)
        for c, raw in zip(x_cols, xraws):
            if is_missing(raw):
                missing.append(c)
        yval = entry["y"]
        xvals = [to_float(raw) for raw in xraws]
        if missing:
            entry["action"] = "incomplete"
            entry["reason"] = "missing " + "/".join(missing) + "; complete-case exclusion, no imputation"
        elif yval is None or any(v is None for v in xvals):
            bad = [y_col] if yval is None else []
            bad += [c for c, v in zip(x_cols, xvals) if v is None]
            entry["action"] = "excluded"
            entry["reason"] = "non-numeric value in " + "/".join(bad)
        elif ui is not None and is_missing(uraw):
            entry["action"] = "excluded"
            entry["reason"] = "missing unit identifier"
        else:
            entry["action"] = "keep"
            entry["reason"] = "valid complete row"
            rec = {
                "row": rownum, "unit": uraw if ui is not None else None,
                "y": yval, "xs": xvals, "order_raw": oraw, "entry": entry,
            }
            valid_records.append(rec)
        audit_rows.append(entry)

    duplicates = 0
    audit_rows_note = 0
    if ui is not None:
        seen = {}
        kept = []
        for rec in valid_records:
            key = (rec["unit"], round(rec["y"], 12), tuple(round(v, 12) for v in rec["xs"]))
            if key in seen:
                rec["entry"]["action"] = "duplicate"
                rec["entry"]["reason"] = "exact duplicate of row %d (same unit, y, and predictors)" % seen[key]
                duplicates += 1
            else:
                seen[key] = rec["row"]
                kept.append(rec)
        valid_records = kept
    else:
        repeated = Counter((round(r["y"], 12), tuple(round(v, 12) for v in r["xs"])) for r in valid_records)
        n_identical = sum(c - 1 for c in repeated.values() if c > 1)
        if n_identical:
            audit_rows_note = n_identical
        else:
            audit_rows_note = 0

    kept_rows = len(valid_records)
    counts = {
        "rows_total": len(body),
        "rows_kept": kept_rows,
        "duplicates_removed": duplicates,
        "incomplete": sum(1 for e in audit_rows if e["action"] == "incomplete"),
        "excluded_invalid": sum(1 for e in audit_rows if e["action"] == "excluded"),
        "rows_not_analysed": len(body) - kept_rows,
    }
    if ui is None:
        counts["identical_model_rows_retained"] = audit_rows_note
    unit_rows = OrderedDict()
    if ui is not None:
        for rec in valid_records:
            unit_rows.setdefault(rec["unit"], []).append(rec)
    repeated_units = [{"unit": u, "rows": [r["row"] for r in recs]}
                      for u, recs in unit_rows.items() if len(recs) > 1]
    return valid_records, audit_rows, counts, repeated_units


# ------------------------------------------------------------------- plotting
def make_svg_plots(fitted, residuals, path):
    n = len(residuals)
    if n == 0:
        return
    W, H = 920, 380
    left1, right1 = 70, 430
    left2, right2 = 540, 890
    top, bottom = 55, 315

    def scale(v, vmin, vmax, lo, hi):
        if vmax == vmin:
            return (lo + hi) / 2.0
        return lo + (v - vmin) * (hi - lo) / (vmax - vmin)

    def padded(vals, pad_frac=0.08, include_zero=False):
        lo, hi = min(vals), max(vals)
        if include_zero:
            lo, hi = min(lo, 0.0), max(hi, 0.0)
        if hi == lo:
            d = 1.0 if hi == 0 else abs(hi) * 0.1
            lo, hi = lo - d, hi + d
        span = hi - lo
        return lo - pad_frac * span, hi + pad_frac * span

    fx0, fx1 = padded(fitted)
    ry0, ry1 = padded(residuals, include_zero=True)
    parts = [
        '<svg xmlns="http://www.w3.org/2000/svg" width="%d" height="%d" viewBox="0 0 %d %d">' % (W, H, W, H),
        '<rect x="0" y="0" width="%d" height="%d" fill="#ffffff"/>' % (W, H),
        '<text x="24" y="26" font-family="Arial, sans-serif" font-size="16" font-weight="bold" fill="#111">Residual diagnostics (n=%d)</text>' % n,
    ]

    def panel(xlo, xhi, ylo, yhi, lpx, rpx, xlabel, ylabel, title):
        def sx(v):
            return scale(v, xlo, xhi, lpx, rpx)

        def sy(v):
            return scale(v, ylo, yhi, bottom, top)
        out = [
            '<rect x="%d" y="%d" width="%d" height="%d" fill="#fbfbfb" stroke="#999"/>' % (
                lpx, top, rpx - lpx, bottom - top),
            '<text x="%d" y="46" font-family="Arial, sans-serif" font-size="13" fill="#222">%s</text>' % (
                lpx, html.escape(title)),
            '<text x="%d" y="350" text-anchor="middle" font-family="Arial, sans-serif" font-size="11" fill="#333">%s</text>' % (
                (lpx + rpx) // 2, html.escape(xlabel)),
            '<text x="18" y="%d" transform="rotate(-90 18 %d)" text-anchor="middle" font-family="Arial, sans-serif" font-size="11" fill="#333">%s</text>' % (
                (top + bottom) // 2, (top + bottom) // 2, html.escape(ylabel)),
        ]
        return out, sx, sy

    p1, sx1, sy1 = panel(fx0, fx1, ry0, ry1, left1, right1, "Fitted value", "Residual", "Residual vs fitted")
    parts += p1
    y0 = sy1(0.0)
    parts.append('<line x1="%d" y1="%.2f" x2="%d" y2="%.2f" stroke="#888" stroke-dasharray="4 3"/>' % (
        left1, y0, right1, y0))
    for f, r in zip(fitted, residuals):
        parts.append('<circle cx="%.2f" cy="%.2f" r="2.6" fill="#1f5aa6" fill-opacity="0.75"/>' % (
            sx1(f), sy1(r)))

    # Normal Q-Q panel: theoretical normal quantiles vs sorted standardized residuals
    sres = sorted(residuals)
    rmean = mean(residuals)
    rsd = sd(residuals)
    if rsd and rsd > 0:
        zvals = [(v - rmean) / rsd for v in residuals]
    else:
        zvals = [0.0 for _ in residuals]
    zsort = sorted(zvals)
    m = len(zsort)
    if m >= 2:
        probs = [(i - 0.375) / (m + 0.25) for i in range(1, m + 1)]
        qs = [_norm_ppf(min(max(p, 1e-12), 1 - 1e-12)) for p in probs]
    else:
        qs = [0.0]
    qlo, qhi = padded(qs, 0.08, include_zero=True)
    zlo, zhi = padded(zsort, 0.08, include_zero=True)
    p2, sx2, sy2 = panel(qlo, qhi, zlo, zhi, left2, right2,
                         "Theoretical normal quantile", "Standardized residual",
                         "Normal Q-Q plot")
    parts += p2
    # reference line y=x clipped to panel bounds
    line_lo = max(qlo, zlo)
    line_hi = min(qhi, zhi)
    if line_hi > line_lo:
        parts.append('<line x1="%.2f" y1="%.2f" x2="%.2f" y2="%.2f" stroke="#b03030" stroke-dasharray="5 3"/>' % (
            sx2(line_lo), sy2(line_lo), sx2(line_hi), sy2(line_hi)))
    for q, z in zip(qs, zsort):
        parts.append('<circle cx="%.2f" cy="%.2f" r="2.6" fill="#1f5aa6" fill-opacity="0.75"/>' % (
            sx2(q), sy2(z)))
    parts.append("</svg>")
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(parts) + "\n")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--input", required=True, help="CSV/TSV/SQLite file or directory")
    ap.add_argument("--out", required=True, help="output directory")
    ap.add_argument("--case", default=None, help="optional case.json")
    ap.add_argument("--y", default=None, help="continuous outcome column")
    ap.add_argument("--x", action="append", default=None,
                    help="predictor column(s), comma-separated or repeated; continuous numeric columns")
    ap.add_argument("--unit", default=None, help="optional experimental-unit identifier column")
    ap.add_argument("--order-by", default=None, help="column defining row sequence for Durbin-Watson/residual order")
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
        "analysis": "regression.json", "report": "report.md", "audit": "audit.json",
        "plan": "plan.json", "residuals": "residuals.csv", "plots": "residual_plots.svg",
        "script": "regression.py",
    })
    where = json.loads(args.where) if args.where else None
    header, body, meta = read_input(input_path, table=args.table, where=where)

    warnings, limitations = [], []
    y_col = args.y or case.get("outcome") or case.get("y")
    if y_col:
        if y_col not in header:
            die("outcome column %r not in header %r" % (y_col, header))
    else:
        y_col = detect_column(header, Y_CANDIDATES, None, "y")
        if y_col is None:
            die("could not detect outcome column in %r; pass --y" % header)
        limitations.append("outcome column auto-selected as %r; verify it is the intended response" % y_col)

    unit_col = detect_column(header, UNIT_CANDIDATES, args.unit, "unit")
    if args.unit and unit_col is None:
        die("--unit column %r not in header %r" % (args.unit, header))
    if unit_col is not None and (unit_col == y_col or (args.order_by and unit_col == args.order_by)):
        die("unit column must be distinct from y and order-by columns")

    x_cols = []
    if args.x:
        for chunk in args.x:
            for part in chunk.split(","):
                name = part.strip()
                if name:
                    x_cols.append(name)
    if x_cols:
        if len(x_cols) != len(set(x_cols)):
            die("--x contains duplicate predictor names")
        for name in x_cols:
            if name not in header:
                die("predictor column %r not in header %r" % (name, header))
        x_auto = False
    else:
        x_auto = True
        x_cols = [h for h in header if h not in (y_col, unit_col, args.order_by)
                  and numeric_column_share(header, body, h) >= 0.8]
        if not x_cols:
            die("no numeric predictor columns detected in %r; pass --x" % header)
        limitations.append("predictors auto-selected as %r; verify they are intended continuous predictors and pass --x to override" % x_cols)
    if y_col in x_cols:
        die("outcome column cannot also be a predictor")
    if unit_col in x_cols:
        die("unit column cannot be a predictor")
    if args.order_by and args.order_by not in header:
        die("--order-by column %r not in header %r" % (args.order_by, header))
    if any(c not in header for c in x_cols):
        bad = [c for c in x_cols if c not in header]
        die("predictor column(s) not found: %r" % bad)

    unit_label, unit_source, unit_ambiguity = resolve_unit_label(
        args, case, unit_col, header, args.task or str(Path(input_path).parent / "task.md"))
    if unit_ambiguity:
        warnings.append(unit_ambiguity)
    final_records, audit_rows, counts, repeated_units = clean_rows(
        header, body, y_col, x_cols, unit_col, args.order_by)
    if counts.get("identical_model_rows_retained", 0):
        warnings.append("%d rows repeat identical (y, predictors) values and were retained because no --unit identifier was supplied"
                        % counts["identical_model_rows_retained"])
    if repeated_units:
        warnings.append("%d unit identifier(s) occur on multiple distinct rows; OLS assumes independent rows and does not model within-unit correlation"
                        % len(repeated_units))
    if unit_col:
        limitations.append("Unit identifiers are used only for exact-duplicate removal and diagnostics; repeated-unit rows are retained as independent observations, which is not a substitute for a mixed/panel model")
    else:
        limitations.append("No unit identifier supplied; repeated measurements or clustered rows cannot be detected")
    if not unit_label and unit_ambiguity:
        limitations.append("measurement unit not specified; coefficients are reported in outcome units "
                           "per predictor unit without a unit symbol (case.json \"unit\" was an "
                           "experimental-unit column name, not a physical unit)")
    elif not unit_label:
        limitations.append("measurement unit not specified; coefficients are reported in outcome units per predictor unit without a unit symbol")

    n = len(final_records)
    p = len(x_cols)
    m = p + 1
    df_resid = n - m
    if n <= m:
        die("need more observations than parameters: n=%d, parameters=%d (intercept + %d predictor(s)); no residual degrees of freedom"
            % (n, m, p))

    # Optional sequence ordering for residuals / Durbin-Watson.
    order_info = {"column": args.order_by, "sorted": bool(args.order_by), "missing_order_values": 0}
    if args.order_by:
        oi = header.index(args.order_by)
        # raw order values were not stored in rec; recover by source row number from body
        def order_raw(rec):
            row = body[rec["row"] - 1]
            return row[oi].strip() if oi < len(row) else ""
        parsed = [to_float(order_raw(r)) for r in final_records]
        if all(v is not None for v in parsed):
            keyed = sorted(zip(parsed, final_records), key=lambda t: (t[0], t[1]["row"]))
            order_info["kind"] = "numeric"
        else:
            vals = [order_raw(r).strip() for r in final_records]
            missing_n = sum(1 for v in vals if is_missing(v))
            order_info["missing_order_values"] = missing_n
            keyed = sorted(zip(vals, final_records),
                           key=lambda t: (1 if is_missing(t[0]) else 0, t[0].casefold(), t[1]["row"]))
            order_info["kind"] = "text"
            if missing_n:
                warnings.append("%d row(s) have missing --order-by values; they were placed last in residual order" % missing_n)
        final_records = [rec for _, rec in keyed]
    else:
        limitations.append("Durbin-Watson and residual order use retained input row order; interpret them only if that order is meaningful (e.g. time or run sequence)")

    y = [r["y"] for r in final_records]
    X = [[1.0] + list(r["xs"]) for r in final_records]
    # explicit constant/duplicate predictor checks for clearer errors
    for j, name in enumerate(x_cols):
        col = [row[j + 1] for row in X]
        if sample_var(col) == 0.0:
            die("predictor %r is constant; it is collinear with the intercept" % name)
        if sd(col) == 0.0:
            die("predictor %r has zero variance" % name)
    for i in range(p):
        for j in range(i + 1, p):
            if all(abs(X[r][i + 1] - X[r][j + 1]) <= 1e-12 * max(1.0, abs(X[r][i + 1]), abs(X[r][j + 1]))
                   for r in range(n)):
                die("predictors %r and %r are identical/collinear" % (x_cols[i], x_cols[j]))
    try:
        fit = ols_fit(X, y)
    except LinearAlgebraError as exc:
        die("OLS design is rank deficient or unusable (%s); remove redundant predictors or inspect the data" % exc)

    beta = fit["beta"]
    fitted = fit["fitted"]
    resid = fit["resid"]
    h = fit["leverage"]
    bread = fit["bread"]
    ybar = mean(y)
    sst = sum((v - ybar) ** 2 for v in y)
    sse = sum(e * e for e in resid)
    ssr = max(0.0, sst - sse)
    residual_zero_tol = 1e-24 * max(1.0, sst)
    constant_outcome = (sst <= 0.0)
    perfect_fit = (not constant_outcome) and (sse <= residual_zero_tol)
    sigma2 = None
    if not constant_outcome and not perfect_fit and df_resid > 0:
        sigma2 = sse / df_resid
    residual_sd = math.sqrt(sigma2) if sigma2 is not None else (0.0 if perfect_fit else None)
    rmse = math.sqrt(sse / n) if not constant_outcome else 0.0

    if constant_outcome:
        r_squared = None
        adj_r_squared = None
        overall_f = None
        overall_p = None
        overall_note = "outcome is constant; R^2 and F test are undefined"
    elif perfect_fit:
        r_squared = 1.0
        adj_r_squared = 1.0
        overall_f = None
        overall_p = None
        overall_note = "residual sum of squares is numerically zero; F/test statistics are undefined"
    else:
        r_squared = max(0.0, min(1.0, 1.0 - sse / sst))
        adj_r_squared = 1.0 - (1.0 - r_squared) * (n - 1) / df_resid
        if ssr > 0.0 and sigma2 is not None and sigma2 > 0.0:
            overall_f = (ssr / p) / sigma2
            overall_p = f_sf_p(overall_f, p, df_resid)
            overall_note = None
        else:
            overall_f = None
            overall_p = None
            overall_note = "no regression variance to test"

    status = "partial" if (constant_outcome or perfect_fit) else "ok"
    if constant_outcome:
        limitations.append("Outcome has zero variance; only the intercept is identified, slopes are 0, and no inferential test is defined")
        warnings.append("All outcome values are identical; regression inference is not meaningful")
    if perfect_fit:
        limitations.append("Residual variance is numerically zero (perfect linear fit); coefficient SEs, t/p values and residual diagnostics are not defined")
        warnings.append("Perfect linear fit: null standard errors/tests reported rather than dividing by zero")

    crit = t_ppf(1.0 - (1.0 - args.ci_level) / 2.0, df_resid)
    sdy = sd(y)
    coefficients = []
    for j, term in enumerate(["intercept"] + x_cols):
        est = beta[j]
        se = None
        tval = None
        pval = None
        ci_lo = ci_hi = None
        if not constant_outcome and not perfect_fit and sigma2 is not None and sigma2 > 0.0:
            var_j = sigma2 * bread[j][j]
            se = math.sqrt(max(0.0, var_j)) if var_j >= 0 else None
            if se is not None and se > 0.0:
                tval = est / se
                pval = t_two_sided_p(tval, df_resid)
                ci_lo = est - crit * se
                ci_hi = est + crit * se
            else:
                se = 0.0
        elif perfect_fit:
            se = 0.0
        std_beta = None
        if j > 0 and sdy and sdy > 0.0:
            sdx = sd([row[j] for row in X])
            if sdx and sdx > 0.0:
                std_beta = est * sdx / sdy
        coefficients.append({
            "term": term if j == 0 else term,
            "kind": "intercept" if j == 0 else "predictor",
            "estimate": est,
            "standard_error": se,
            "t": tval,
            "p": pval,
            "ci_low": ci_lo,
            "ci_high": ci_hi,
            "standardized_beta": std_beta,
            "se_hc3": None,
            "t_hc3": None,
            "p_hc3": None,
            "ci_low_hc3": None,
            "ci_high_hc3": None,
        })

    # HC3 heteroscedasticity-robust covariance sensitivity.
    hc3_note = None
    hc3_available = False
    if not constant_outcome and not perfect_fit and sigma2 is not None and sigma2 > 0.0:
        if min(1.0 - hi for hi in h) <= 1e-12:
            hc3_note = "near-unit leverage makes HC3 weights unstable; robust SEs not reported"
        else:
            meat = [[0.0] * m for _ in range(m)]
            for i in range(n):
                w = (resid[i] * resid[i]) / ((1.0 - h[i]) ** 2)
                xi = X[i]
                for a in range(m):
                    for b in range(m):
                        meat[a][b] += w * xi[a] * xi[b]
            cov_hc3 = [[sum(bread[a][k] * meat[k][l] * bread[l][b]
                            for k in range(m) for l in range(m))
                        for b in range(m)] for a in range(m)]
            hc3_available = True
            for j, coef in enumerate(coefficients):
                var_j = cov_hc3[j][j]
                se_h = math.sqrt(max(0.0, var_j)) if var_j >= 0 else None
                coef["se_hc3"] = se_h
                if se_h is not None and se_h > 0.0:
                    coef["t_hc3"] = beta[j] / se_h
                    coef["p_hc3"] = t_two_sided_p(coef["t_hc3"], df_resid)
                    coef["ci_low_hc3"] = beta[j] - crit * se_h
                    coef["ci_high_hc3"] = beta[j] + crit * se_h
    else:
        hc3_note = "not computed because residual variance is zero/undefined"

    # Residual and influence diagnostics.
    std_resid = []
    cooks_d = []
    for i in range(n):
        denom = 1.0 - h[i]
        if sigma2 is not None and sigma2 > 0.0 and denom > 0.0:
            sr = resid[i] / (math.sqrt(sigma2) * math.sqrt(denom))
            cd = (resid[i] * resid[i] / (m * sigma2)) * h[i] / (denom * denom)
        else:
            sr = None
            cd = None
        std_resid.append(sr)
        cooks_d.append(cd)
    leverage_threshold = 2.0 * m / n
    cooks_threshold = 4.0 / n
    residual_rows = []
    large_resid_count = high_leverage_count = high_cooks_count = 0
    for i, rec in enumerate(final_records):
        sr = std_resid[i]
        cd = cooks_d[i]
        flags = []
        if h[i] > leverage_threshold:
            flags.append("high_leverage")
            high_leverage_count += 1
        if cd is not None and cd > cooks_threshold:
            flags.append("high_cooks_d")
            high_cooks_count += 1
        if sr is not None and abs(sr) > 2.0:
            flags.append("abs_std_residual_gt_2")
            large_resid_count += 1
        row = OrderedDict()
        row["row"] = i + 1
        row["source_row"] = rec["row"]
        if unit_col:
            row["unit"] = rec["unit"]
        row["y"] = rec["y"]
        row["fitted"] = fitted[i]
        row["residual"] = resid[i]
        row["standardized_residual"] = sr
        row["leverage"] = h[i]
        row["cooks_d"] = cd
        row["flags"] = ",".join(flags)
        residual_rows.append(row)

    res_summary = {
        "n": n, "mean": mean(resid), "sd": sd(resid) if n > 1 else None,
        "median": median(resid), "min": min(resid), "max": max(resid),
        "skewness": skew_kurt(resid)["skewness"],
        "excess_kurtosis": skew_kurt(resid)["excess_kurtosis"],
    }
    shapiro = shapiro_wilk(resid)

    # Breusch-Pagan LM test: regress squared residuals on the design matrix.
    bp = {"method": "Breusch-Pagan LM (Koenker n*R^2 form)", "lm": None,
          "df": p, "p": None, "auxiliary_r_squared": None, "note": None}
    if not constant_outcome and not perfect_fit and sigma2 is not None and sigma2 > 0.0:
        e2 = [e * e for e in resid]
        e2bar = mean(e2)
        sst_aux = sum((v - e2bar) ** 2 for v in e2)
        if sst_aux <= 1e-30 * max(1.0, max(e2)):
            bp.update({"lm": 0.0, "p": 1.0, "auxiliary_r_squared": 0.0,
                       "note": "squared residuals are nearly constant; LM set to 0"})
        else:
            try:
                _, fit_aux = ols_r_squared(X, e2)
                sse_aux = sum(e * e for e in fit_aux["resid"])
                r2_aux = max(0.0, min(1.0, 1.0 - sse_aux / sst_aux))
                lm = n * r2_aux
                bp.update({"lm": lm, "auxiliary_r_squared": r2_aux,
                           "p": chi2_sf_p(lm, p)})
            except LinearAlgebraError as exc:
                bp["note"] = "auxiliary regression failed: %s" % exc
    else:
        bp["note"] = "not computed because residual variance is zero/undefined"

    # VIF from R^2 of each predictor on the other predictors.
    vif = OrderedDict()
    vif_notes = []
    if p == 1:
        vif[x_cols[0]] = 1.0
    else:
        for j, name in enumerate(x_cols):
            others = [k for k in range(p) if k != j]
            Xo = [[1.0] + [X[i][k + 1] for k in others] for i in range(n)]
            xj = [X[i][j + 1] for i in range(n)]
            if sample_var(xj) == 0.0:
                vif[name] = None
                continue
            try:
                r2j, _ = ols_r_squared(Xo, xj)
                if r2j is None or (1.0 - r2j) <= 1e-12:
                    vif[name] = None
                    vif_notes.append("%s: VIF not finite (near-perfect collinearity)" % name)
                else:
                    vif[name] = 1.0 / (1.0 - r2j)
            except LinearAlgebraError as exc:
                vif[name] = None
                vif_notes.append("%s: VIF not computed (%s)" % (name, exc))
    vif_values = [v for v in vif.values() if v is not None and math.isfinite(v)]
    max_vif = max(vif_values) if vif_values else None

    # Durbin-Watson in final residual order.
    if sse > residual_zero_tol:
        dw_num = sum((resid[i] - resid[i - 1]) ** 2 for i in range(1, n))
        dw = dw_num / sse
    else:
        dw = None

    assumption_warnings = []
    if shapiro.get("p") is not None and shapiro["p"] < args.alpha:
        assumption_warnings.append("Shapiro-Wilk rejects residual normality at alpha=%s (W=%s, p=%s)"
                                   % (fmt(args.alpha), fmt(shapiro.get("W")), fmt(shapiro.get("p"))))
    if bp.get("p") is not None and bp["p"] < args.alpha:
        assumption_warnings.append("Breusch-Pagan indicates non-constant residual variance at alpha=%s (LM=%s, df=%s, p=%s); consider HC3 SEs and inspect residual plot"
                                   % (fmt(args.alpha), fmt(bp.get("lm")), p, fmt(bp.get("p"))))
    if dw is not None and (dw < 1.5 or dw > 2.5):
        assumption_warnings.append("Durbin-Watson=%s deviates from 2 in the analysed row order; check for serial/order dependence" % fmt(dw))
    if max_vif is not None and max_vif > 10.0:
        assumption_warnings.append("max VIF=%s (>10) indicates severe multicollinearity; coefficient estimates may be unstable" % fmt(max_vif))
    elif max_vif is not None and max_vif > 5.0:
        assumption_warnings.append("max VIF=%s (>5) indicates moderate-to-high multicollinearity" % fmt(max_vif))
    if high_leverage_count:
        assumption_warnings.append("%d observation(s) exceed leverage threshold 2*p/n=%s" % (
            high_leverage_count, fmt(leverage_threshold)))
    if high_cooks_count:
        assumption_warnings.append("%d observation(s) exceed Cook's D screening threshold 4/n=%s" % (
            high_cooks_count, fmt(cooks_threshold)))
    if large_resid_count:
        assumption_warnings.append("%d observation(s) have |standardized residual|>2; screening flags, not automatic deletions" % large_resid_count)
    if df_resid < 10:
        assumption_warnings.append("residual df=%d is small; diagnostics have low power and tests rely on distributional approximations" % df_resid)

    limitations.append("OLS estimates conditional associations, not causal effects; linearity, independence, and correct model specification cannot be proved by these diagnostics")
    limitations.append("Residual diagnostics are screening tools; Shapiro-Wilk, Breusch-Pagan and Durbin-Watson do not automatically select or rescue a model")

    # Interpretation text.
    if constant_outcome:
        interpretation = ("Outcome is constant across retained rows; R^2 and F are undefined and coefficient tests are not computed. "
                          "No inferential conclusion about predictors is supported.")
    elif perfect_fit:
        interpretation = ("The linear model fits the retained data with zero numerical residual variance (R^2=1); coefficient standard errors, p-values and residual diagnostics are undefined. "
                          "With noiseless data, do not present inferential p-values as evidence.")
    else:
        sig = overall_p is not None and overall_p < args.alpha
        unit_txt = (" Outcome unit: %s." % unit_label) if unit_label else ""
        if sig:
            interpretation = (
                "At alpha=%s the linear model provides evidence that the predictors together are associated with the outcome: "
                "R^2=%s, adjusted R^2=%s, F(%s, %s)=%s, p=%s. Coefficients are conditional associations (per one-unit predictor change holding others fixed), not causal effects.%s"
                % (fmt(args.alpha), fmt(r_squared), fmt(adj_r_squared), p, df_resid,
                   fmt(overall_f), fmt(overall_p), unit_txt))
        else:
            interpretation = (
                "At alpha=%s there is no statistically significant overall linear association: "
                "R^2=%s, adjusted R^2=%s, F(%s, %s)=%s, p=%s. This does not establish that no association exists; inspect coefficient CIs and statistical power.%s"
                % (fmt(args.alpha), fmt(r_squared), fmt(adj_r_squared), p, df_resid,
                   fmt(overall_f), fmt(overall_p), unit_txt))
        if assumption_warnings:
            interpretation += " Residual diagnostics raised %d warning(s); see warnings and diagnostic plot." % len(assumption_warnings)

    regression = OrderedDict()
    regression["case_id"] = cid
    regression["status"] = status
    regression["design"] = "OLS linear regression with continuous predictors and intercept"
    regression["unit"] = unit_label or None
    regression["unit_source"] = unit_source
    regression["outcome_column"] = y_col
    regression["predictor_columns"] = x_cols
    regression["unit_column"] = unit_col
    regression["order_by"] = order_info
    regression["n"] = n
    regression["parameters"] = m
    regression["residual_df"] = df_resid
    regression["cleaning"] = counts
    regression["overall"] = {
        "r_squared": r_squared,
        "adj_r_squared": adj_r_squared,
        "f": overall_f,
        "df1": p,
        "df2": df_resid,
        "p": overall_p,
        "rmse": rmse,
        "residual_standard_error": residual_sd,
        "residual_variance": sigma2,
        "sst": sst,
        "ssr": ssr,
        "sse": sse,
        "note": overall_note,
    }
    regression["coefficients"] = coefficients
    regression["robust_hc3"] = {
        "available": hc3_available,
        "method": "HC3 sandwich covariance (leverage-adjusted squared residuals)",
        "note": hc3_note,
    }
    regression["diagnostics"] = {
        "residual_summary": res_summary,
        "shapiro_wilk": shapiro,
        "breusch_pagan": bp,
        "durbin_watson": {
            "statistic": dw,
            "range": "[0, 4]; values near 2 indicate little first-order serial correlation in the analysed order",
            "order_by": args.order_by,
            "order_kind": order_info.get("kind"),
            "p_value": None,
            "note": "no p-value is computed; interpret only when row order is meaningful",
        },
        "vif": vif,
        "max_vif": max_vif,
        "vif_notes": vif_notes,
        "influence": {
            "leverage_threshold_2p_over_n": leverage_threshold,
            "cooks_d_threshold_4_over_n": cooks_threshold,
            "standardized_residual_flag_abs_gt": 2.0,
            "n_high_leverage": high_leverage_count,
            "n_high_cooks_d": high_cooks_count,
            "n_large_standardized_residual": large_resid_count,
            "note": "thresholds are screening aids, not formal outlier tests; flagged rows are retained",
        },
        "assumption_warnings": assumption_warnings,
    }
    regression["interpretation"] = interpretation
    regression["warnings"] = warnings + assumption_warnings
    regression["limitations"] = limitations
    # Convenient root-level primary fields.
    regression["r_squared"] = r_squared
    regression["adj_r_squared"] = adj_r_squared
    regression["f"] = overall_f
    regression["df1"] = p
    regression["df2"] = df_resid
    regression["p"] = overall_p
    regression["rmse"] = rmse
    regression["residual_sd"] = residual_sd

    audit_obj = OrderedDict()
    audit_obj["case_id"] = cid
    audit_obj["model_columns"] = {"y": y_col, "x": x_cols, "unit": unit_col, "order_by": args.order_by}
    audit_obj["rows"] = audit_rows
    audit_obj["row_audit"] = audit_rows
    audit_obj["counts"] = counts
    audit_obj["repeated_units"] = repeated_units

    plan = OrderedDict()
    plan["case_id"] = cid
    plan["script"] = "regression.py"
    plan["script_version"] = VERSION
    plan["design"] = "ordinary least squares with intercept and continuous predictors"
    plan["input"] = {k: v for k, v in meta.items() if k != "sha256"}
    plan["columns"] = {"y": y_col, "x": x_cols, "unit": unit_col, "order_by": args.order_by}
    plan["predictor_selection"] = "explicit --x" if not x_auto else "auto-detected numeric columns; verify"
    plan["methods"] = {
        "estimation": "Householder QR least squares on [1, x1..xp]; no normal-equation inversion",
        "classical_inference": "t tests and t-based CIs with residual df=n-(p+1); overall F test",
        "robust_sensitivity": "HC3 sandwich covariance and t(df_resid) tests/CI",
        "normality": "Shapiro-Wilk on residuals (Royston 1995)",
        "heteroscedasticity": "Breusch-Pagan LM = n * R^2_aux on squared residuals, chi-square df=p",
        "serial_order": "Durbin-Watson statistic in retained or --order-by row order",
        "multicollinearity": "VIF=1/(1-R_j^2) from each predictor regressed on the others",
        "influence": "hat leverage, internally studentized residuals, Cook's distance; screening flags retained",
    }
    plan["alpha"] = args.alpha
    plan["ci_level"] = args.ci_level

    # Write canonical artifacts.
    analysis_path = os.path.join(out_dir, paths["analysis"])
    write_json(analysis_path, regression)
    write_json(os.path.join(out_dir, paths["audit"]), audit_obj)
    write_json(os.path.join(out_dir, paths["plan"]), plan)

    residuals_csv_path = os.path.join(out_dir, paths["residuals"])
    parent = os.path.dirname(residuals_csv_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    fields = ["row", "source_row"] + (["unit"] if unit_col else []) + [
        "y", "fitted", "residual", "standardized_residual", "leverage", "cooks_d", "flags"]
    with open(residuals_csv_path, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in residual_rows:
            writer.writerow(row)

    plots_path = os.path.join(out_dir, paths["plots"])
    make_svg_plots(fitted, resid, plots_path)

    # Human-readable report.
    report = []
    report += [
        "# 线性回归与残差诊断报告",
        "",
        "- case_id: `%s`" % cid,
        "- 状态: `%s`" % status,
        "- 模型: `%s` ~ 截距 + %s（OLS，连续预测变量）" % (y_col, " + ".join("`%s`" % x for x in x_cols)),
        "- 输入文件: `%s`" % meta["file"],
        "- 测量单位: `%s`" % (unit_label or "未指定"),
        "- 单位口径: `--unit` 是实验单位标识列（如 `specimen`）；物理测量单位取自 "
        "`--expected-unit` 或 `case.json` 的 `measurement_unit`/`value_unit`/`outcome_unit`"
        "（旧键 `unit` 仅在非单位列名时兼容）。生效来源: `%s`。" % unit_source,
        "- 清洗: 总行 %d，保留 %d，重复移除 %d，缺失 %d，非法 %d" % (
            counts["rows_total"], counts["rows_kept"], counts["duplicates_removed"],
            counts["incomplete"], counts["excluded_invalid"]),
        "- 样本量 n=%d；参数数 %d；残差 df=%d" % (n, m, df_resid),
        "",
        "## 整体拟合",
        "",
        "- R² = %s；调整 R² = %s" % (fmt(r_squared), fmt(adj_r_squared)),
        "- 总体 F(%s, %s) = %s；p = %s" % (p, df_resid, fmt(overall_f), fmt(overall_p)),
        "- 残差标准误（sqrt(SSE/df)）= %s%s；RMSE（sqrt(SSE/n)）= %s%s" % (
            fmt(residual_sd), us(unit_label), fmt(rmse), us(unit_label)),
        "- SST=%s；SSR=%s；SSE=%s" % (fmt(sst), fmt(ssr), fmt(sse)),
    ]
    if overall_note:
        report.append("- 说明: " + overall_note)
    report += [
        "",
        "## 系数表",
        "",
        "| 项 | 估计 | 经典 SE | t | p | %s%% CI | 标准化 beta | HC3 SE | HC3 p | HC3 CI |" % fmt(args.ci_level * 100),
        "|---|---:|---:|---:|---:|---|---:|---:|---:|---|",
    ]
    for c in coefficients:
        ci = ("[%s, %s]" % (fmt(c["ci_low"]), fmt(c["ci_high"]))) if c["ci_low"] is not None else "NA"
        ci_h = ("[%s, %s]" % (fmt(c["ci_low_hc3"]), fmt(c["ci_high_hc3"]))) if c["ci_low_hc3"] is not None else "NA"
        report.append("| %s | %s | %s | %s | %s | %s | %s | %s | %s | %s |" % (
            c["term"], fmt(c["estimate"]), fmt(c["standard_error"]), fmt(c["t"]), fmt(c["p"]),
            ci, fmt(c["standardized_beta"]), fmt(c["se_hc3"]), fmt(c["p_hc3"]), ci_h))
    report += [
        "",
        "## 残差诊断",
        "",
        "- Shapiro-Wilk: W=%s, p=%s%s" % (
            fmt(shapiro.get("W")), fmt(shapiro.get("p")),
            ("；" + shapiro["note"]) if shapiro.get("note") else ""),
        "- 残差偏度=%s；超额峰度=%s" % (fmt(res_summary["skewness"]), fmt(res_summary["excess_kurtosis"])),
        "- Breusch-Pagan: LM=%s, df=%s, p=%s%s" % (
            fmt(bp.get("lm")), p, fmt(bp.get("p")),
            ("；" + bp["note"]) if bp.get("note") else ""),
        "- Durbin-Watson = %s（顺序: %s%s）" % (
            fmt(dw), "按 `%s` 排序" % args.order_by if args.order_by else "保留输入行顺序",
            "" if args.order_by else "；仅当该顺序有意义时解释"),
        "- 最大 VIF = %s；逐变量 VIF: %s" % (
            fmt(max_vif), ", ".join("%s=%s" % (k, fmt(v)) for k, v in vif.items())),
        "- 影响点筛查: 高杠杆 %d 个（阈值 2p/n=%s）；Cook's D>4/n 的 %d 个（阈值 %s）；|标准化残差|>2 的 %d 个" % (
            high_leverage_count, fmt(leverage_threshold), high_cooks_count,
            fmt(cooks_threshold), large_resid_count),
        "- 残差逐行表: `%s`；诊断图: `%s`" % (paths["residuals"], paths["plots"]),
        "",
        "## 结论与边界",
        "",
        interpretation,
        "",
        "系数是控制其他预测变量后的条件关联，不是因果效应；经典 SE 依赖同方差与模型设定，HC3 作为异方差稳健敏感性核对。",
        "",
        "## 警告",
        "",
    ]
    if warnings or assumption_warnings:
        seen_w = []
        for w in warnings + assumption_warnings:
            if w not in seen_w:
                seen_w.append(w)
                report.append("- " + w)
    else:
        report.append("- 无")
    report += ["", "## 限制", ""]
    if limitations:
        report += ["- " + x for x in limitations]
    else:
        report.append("- 无")
    report += [
        "",
        "## 口径边界",
        "",
        "- 残差 Shapiro-Wilk 适用于 `3 <= n <= 5000`；超出范围返回 null 并给出原因。",
        "- HC3 为异方差稳健敏感性核对，不替代经典点估计；Durbin-Watson 不提供 p 值，"
        "仅在 `--order-by` 顺序有意义时解释。",
        "- 诊断均为筛查工具，不会自动增删变量、变换或因变量或删除影响点。",
        "",
        "本报告不包含本机绝对路径；所有数字来自脚本输出 JSON。",
        "",
    ]
    report_path = os.path.join(out_dir, paths["report"])
    parent = os.path.dirname(report_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    with open(report_path, "w", encoding="utf-8") as fh:
        fh.write("\n".join(report))

    copy_self(Path(os.path.join(out_dir, paths["script"])))

    result = OrderedDict()
    result["case_id"] = cid
    result["status"] = status
    result["limitations"] = limitations
    result["warnings"] = regression["warnings"]
    result["analysis"] = paths["analysis"]
    result["report"] = paths["report"]
    result["audit"] = paths["audit"]
    result["plan"] = paths["plan"]
    result["residuals"] = paths["residuals"]
    result["plots"] = paths["plots"]
    result["script"] = paths["script"]
    result["inputs"] = {"input_file": meta["file"], "sha256": meta["sha256"],
                        "format": meta["format"]}
    if meta.get("format") == "sqlite":
        result["inputs"].update({"table": meta["table"], "where": meta["where"],
                                 "read_only_verified": meta["read_only_verified"]})
    result["script_version"] = VERSION
    add_contract_aliases(contract, result, out_dir)
    write_json(os.path.join(out_dir, "result.json"), result)
    print("OK case=%s n=%d predictors=%d status=%s -> %s" % (
        cid, n, p, status, out_dir))


if __name__ == "__main__":
    main()
