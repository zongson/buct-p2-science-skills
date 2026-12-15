"""Cleaning + group summarisation + error propagation.

Definitions (documented again in qa.json -> definitions):
  * empty / NA / NaN / null / None / missing / "." (case-insensitive, stripped) -> missing
  * a record is an "identical duplicate" when the whole row (after whitespace /
    number normalisation) equals an earlier record; only the first is kept
  * group order: first appearance in the cleaned table, or plan.group_order
  * mean: arithmetic mean of non-missing values
  * error length (ddof = 1):
      sd   : sample standard deviation        (needs n >= 2, else None + warning)
      sem  : sd / sqrt(n)
      none : no error bar
  * single-value groups never get an error bar
"""
from __future__ import annotations

import math
import re
from collections import OrderedDict

MISSING_TOKENS = {"", "na", "n/a", "nan", "null", "none", "missing", "."}
_NUM_RE = re.compile(r"^[+-]?(\d+([.,]\d*)?|[.,]\d+)([eE][+-]?\d+)?$")
ERRORS = ("sd", "sem", "none")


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
    try:
        f = float(s)
    except ValueError:
        return None
    if math.isnan(f):
        return None
    if math.isinf(f):
        return None
    return f


def norm_token(v):
    """Normalised cell text used for whole-row duplicate detection."""
    if is_missing(v):
        return None
    f = to_number(v)
    if f is not None:
        return round(f, 12)
    return " ".join(str(v).split()).casefold()


def clean(rows, header, group_col, value_col, id_col=None):
    """Return (kept, audit). kept: dict(loc, group, value, value_raw)."""
    gi = header.index(group_col)
    vi = header.index(value_col)
    ii = header.index(id_col) if id_col and id_col in header else None

    seen = {}
    kept, audit = [], {
        "n_raw": len(rows), "duplicates_removed": [], "missing_value": [],
        "missing_group": [], "non_numeric": [], "id_conflicts": [],
    }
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