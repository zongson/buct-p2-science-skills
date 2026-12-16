"""Cleaning, group statistics, quantiles, histograms and correlations.

Definitions (reported again in the qa output -> definitions):
  * empty / NA / NaN / null / None / missing / "." (case-insensitive, stripped)
    count as missing; nothing is imputed
  * an "identical duplicate" is a whole row equal to an earlier row after
    whitespace / number normalisation; only the first is kept (table kinds)
  * mean: arithmetic mean of non-missing values
  * sample SD (ddof = 1), SEM = SD / sqrt(n); single-value groups get no error
  * quantiles: linear interpolation (type 7, the numpy default)
  * histogram counts: bisect on the bin edges; the last bin includes its right
    edge, values outside the edges clamp to the nearest bin
  * Pearson r: pairwise-complete rows, population moments
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import bisect
import math
import re
from collections import OrderedDict

MISSING_TOKENS = {"", "na", "n/a", "nan", "null", "none", "missing", "."}
_NUM_RE = re.compile(r"^[+-]?(\d+([.,]\d*)?|[.,]\d+)([eE][+-]?\d+)?$")
ERRORS = ("sd", "sem", "none")


def fmt_sig(value, sig=12):
    """Plain decimal rounded to `sig` significant digits (half-even)."""
    from decimal import Decimal, InvalidOperation, ROUND_HALF_EVEN
    if value is None or value == "":
        return ""
    try:
        d = Decimal(str(value))
    except (InvalidOperation, ValueError):
        return ""
    if not d.is_finite():
        return ""
    if d == 0:
        return "0." + "0" * sig
    q = Decimal(1).scaleb(d.adjusted() - (sig - 1))
    return format(d.quantize(q, rounding=ROUND_HALF_EVEN), "f")


def is_missing(v):
    return v is None or str(v).strip().lower() in MISSING_TOKENS


def to_number(v):
    """Parse a finite number; thousands separators (1,234.5 / 1.234,5) accepted."""
    if is_missing(v):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        return None if math.isnan(f) or math.isinf(f) else f
    s = str(v).strip().replace("\u2212", "-").replace("\u00a0", "").replace(" ", "")
    if s.count(",") and s.count("."):
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif s.count(",") == 1:
        s = s.replace(",", ".")
    if not _NUM_RE.match(s):
        return None
    f = float(s)
    return None if math.isnan(f) or math.isinf(f) else f


def norm_token(v):
    """Normalised cell text used for whole-row duplicate detection."""
    if is_missing(v):
        return None
    f = to_number(v)
    if f is not None:
        return round(f, 12)
    return " ".join(str(v).split()).casefold()


def clean(rows, header, group_col, value_col, id_col=None):
    """Return (kept, audit). kept: dict(row, group, value, value_raw)."""
    gi = header.index(group_col)
    vi = header.index(value_col)
    ii = header.index(id_col) if id_col and id_col in header else None
    seen, kept = {}, []
    audit = {"n_raw": len(rows), "duplicates_removed": [], "missing_value": [],
             "missing_group": [], "non_numeric": [], "id_conflicts": []}
    id_first = {}
    for loc, r in enumerate(rows, start=1):
        key = tuple(norm_token(c) for c in r)
        if key in seen:
            audit["duplicates_removed"].append(
                {"row": loc, "first_seen": seen[key], "values": list(r)})
            continue
        seen[key] = loc
        g = " ".join(str(r[gi]).split())
        if ii is not None:
            ident = str(r[ii]).strip()
            if ident != "":
                if ident in id_first:
                    audit["id_conflicts"].append({"id": ident, "row": loc,
                                                  "first_seen": id_first[ident],
                                                  "note": "kept: content differs"})
                else:
                    id_first[ident] = loc
        if g == "":
            audit["missing_group"].append({"row": loc})
            continue
        vraw = r[vi]
        if is_missing(vraw):
            audit["missing_value"].append({"row": loc, "group": g})
            continue
        v = to_number(vraw)
        if v is None:
            audit["non_numeric"].append({"row": loc, "group": g, "value": str(vraw)})
            continue
        kept.append({"row": loc, "group": g, "value": v, "value_raw": str(vraw).strip()})
    audit["n_plotted"] = len(kept)
    return kept, audit


def clean_values(rows, header, value_col):
    """Single-column cleaning for histograms: whole-row de-duplication plus
    missing / non-numeric removal on the value column."""
    vi = header.index(value_col)
    seen, kept = {}, []
    audit = {"n_raw": len(rows), "duplicates_removed": [], "missing_value": [],
             "non_numeric": []}
    for loc, r in enumerate(rows, start=1):
        key = tuple(norm_token(c) for c in r)
        if key in seen:
            audit["duplicates_removed"].append(
                {"row": loc, "first_seen": seen[key], "values": list(r)})
            continue
        seen[key] = loc
        vraw = r[vi]
        if is_missing(vraw):
            audit["missing_value"].append({"row": loc})
            continue
        v = to_number(vraw)
        if v is None:
            audit["non_numeric"].append({"row": loc, "value": str(vraw)})
            continue
        kept.append({"row": loc, "value": v, "value_raw": str(vraw).strip()})
    audit["n_plotted"] = len(kept)
    return kept, audit


def numeric_columns(rows, header, min_valid=2):
    """Auto-select numeric variables for the heatmap: a column qualifies when
    it has no non-missing non-numeric cell and at least `min_valid` values.
    Returns ([(name, values)], excluded) with values as floats or None."""
    cols, excluded = [], []
    for ci, name in enumerate(header):
        vals, bad = [], 0
        for r in rows:
            c = r[ci]
            if is_missing(c):
                vals.append(None)
                continue
            v = to_number(c)
            if v is None:
                bad += 1
            vals.append(v)
        if bad == 0 and sum(1 for v in vals if v is not None) >= min_valid:
            cols.append((name, vals))
        else:
            excluded.append({"column": name, "non_numeric": bad,
                             "valid": sum(1 for v in vals if v is not None)})
    return cols, excluded


def summarise(kept, error="sd", group_order=None):
    """Group in first-appearance order; return list of per-group dicts."""
    groups = OrderedDict()
    for k in kept:
        groups.setdefault(k["group"], []).append(k["value"])
    order = list(groups.keys())
    if group_order:
        extra = [g for g in order if g not in group_order]
        order = [g for g in group_order if g in groups] + extra
    out = []
    for g in order:
        vals = groups[g]
        n = len(vals)
        mean = sum(vals) / n
        sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / (n - 1)) if n > 1 else None
        sem = (sd / math.sqrt(n)) if sd is not None else None
        err = None
        if n > 1 and error == "sd":
            err = sd
        elif n > 1 and error == "sem":
            err = sem
        out.append({"group": g, "n": n, "mean": mean, "sd": sd, "sem": sem,
                    "err": err, "err_def": error, "values": vals})
    return out


def quantile(values, q):
    """Linear (type 7) quantile of a *sorted* sequence."""
    if not values:
        raise ValueError("quantile of an empty list")
    pos = (len(values) - 1) * float(q)
    lo = math.floor(pos)
    if lo >= len(values) - 1:
        return float(values[-1])
    frac = pos - lo
    return float(values[lo]) + frac * (float(values[lo + 1]) - float(values[lo]))


def box_stats(values):
    """Five-number summary + IQR (quantiles via linear type 7)."""
    s = sorted(float(v) for v in values)
    q1, med, q3 = quantile(s, .25), quantile(s, .5), quantile(s, .75)
    return {"n": len(s), "min": s[0], "q1": q1, "median": med, "q3": q3,
            "max": s[-1], "iqr": q3 - q1}


def histogram(values, edges):
    """Counts per [left, right) bin; the last bin includes its right edge."""
    counts = [0] * (len(edges) - 1)
    last = len(counts) - 1
    for v in values:
        i = bisect.bisect_left(edges, v) - 1
        i = 0 if i < 0 else (last if i > last else i)
        counts[i] += 1
    return counts


def pearson(xs, ys):
    """Pearson r over pairwise-complete positions; returns (r, n).
    r is None when n < 2 or a variable has zero variance."""
    pairs = [(x, y) for x, y in zip(xs, ys) if x is not None and y is not None]
    n = len(pairs)
    if n < 2:
        return None, n
    mx = sum(x for x, _ in pairs) / n
    my = sum(y for _, y in pairs) / n
    cov = sum((x - mx) * (y - my) for x, y in pairs)
    vx = sum((x - mx) ** 2 for x, _ in pairs)
    vy = sum((y - my) ** 2 for _, y in pairs)
    if vx <= 0 or vy <= 0:
        return None, n
    return cov / math.sqrt(vx * vy), n


def error_param(error):
    """Validate the error definition string; raise ValueError on unknown names."""
    if error not in ERRORS:
        raise ValueError("unknown error definition %r; use sd | sem | none" % (error,))
    return error


class MissingColumnError(KeyError):
    pass


def resolve_col(header, col, role):
    if col not in header:
        raise MissingColumnError("column %r (%s) not in header %s" % (col, role, header))
    return header.index(col)
