#!/usr/bin/env python3
"""audit.py -- independent re-check of a produced output directory.

    python audit.py --input data.csv --out out/

Recomputes cleaning counts, group means/errors, point coordinates and panel
scatter pairs straight from the *input* file with its own code (standard
library only; never imports figlib), reads marks/cleaned/caption and
figure.png/figure.pdf back, and compares everything with result.json.
Exit code 0 = every check passed.  The report is printed as one JSON line
(and written to out/audit.json when --write is given).
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import re
import sqlite3
import sys
from pathlib import Path

MISSING = {"", "na", "n/a", "nan", "null", "none", "missing", "."}
PATH_RE = re.compile(r"(?:[A-Za-z]:[\\/]|/Users/|/home/|\\\\Users\\)")
GROUP_MARK_HEADER = ["group", "kind", "x", "y", "unit"]
PANEL_MARK_HEADER = ["panel", "series", "source_loc", "raw_x", "raw_y", "x", "y", "unit"]


def _num(x):
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return None
    s = str(x).strip().replace("\u2212", "-").replace("\u00a0", "").replace(" ", "")
    if s.lower() in MISSING:
        return None
    if s.count(",") and s.count("."):
        if s.rfind(",") > s.rfind("."):
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif s.count(",") == 1:
        s = s.replace(",", ".")
    try:
        v = float(s)
    except ValueError:
        return None
    return None if (math.isnan(v) or math.isinf(v)) else v


def _norm(c):
    f = _num(c)
    if f is not None:
        return round(f, 12)
    if str(c).strip().lower() in MISSING:
        return None
    return " ".join(str(c).split()).casefold()


def _quote(name):
    return '"' + str(name).replace('"', '""') + '"'


def _close(a, b, rel=1e-9, abs_tol=1e-9):
    return abs(a - b) <= max(abs_tol, rel * max(1.0, abs(a), abs(b)))


def _read_input(input_path, res):
    p = Path(input_path)
    st = res.get("settings", {})
    if p.suffix.lower() in (".db", ".sqlite", ".sqlite3"):
        conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True)
        try:
            conn.execute("PRAGMA query_only = ON")
            table = res.get("input", {}).get("table")
            if not table:
                table = conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'table' "
                    "AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchone()[0]
            columns = [r[1] for r in conn.execute("PRAGMA table_info(" + _quote(table) + ")")]
            declared = {str(c).casefold() for c in columns}
            alias = next((a for a in ("rowid", "_rowid_", "oid")
                          if a.casefold() not in declared), None)
            if alias is None:
                raise ValueError("no unused SQLite rowid alias")
            filters = st.get("where") or {}
            sql = "SELECT " + _quote(alias) + ", * FROM " + _quote(table)
            params = []
            if filters:
                sql += " WHERE " + " AND ".join(_quote(k) + " IS ?" for k in filters)
                params = list(filters.values())
            sql += " ORDER BY " + _quote(alias)
            cur = conn.execute(sql, params)
            header = [d[0] for d in cur.description][1:]
            rows = [(int(row[0]), ["" if v is None else str(v) for v in row[1:]])
                    for row in cur.fetchall()]
        finally:
            conn.close()
    else:
        raw = p.read_text(encoding=res.get("input", {}).get("encoding") or "utf-8-sig")
        table = list(csv.reader(io.StringIO(raw, newline="")))
        header = [h.strip() for h in table[0]]
        rows = []
        for i, r in enumerate(table[1:], start=1):
            if not any(c.strip() for c in r):
                continue
            rows.append((i, (r + [""] * len(header))[: len(header)]))
    return header, rows


def _jitter_offsets(n):
    return [(-1 if i % 2 == 0 else 1) * (0.145 + 0.17 * (i // 2) / max(1, (n - 1) // 2))
            for i in range(n)]


def _check_points_marks(out, res, st, kept, header, rows, expect, scale, error, issues):
    schema = st.get("marks_schema") or {}
    with open(out / res["marks"], encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        cols = list(reader.fieldnames or [])
        marks = list(reader)
    id_name = schema.get("id") or st.get("id") or "source_loc"
    group_col = schema.get("group") or st.get("group")
    value_col = schema.get("value") or st.get("value")
    stats = list(schema.get("stats") or ["n", "mean", "sem"])
    exp_cols = [id_name, group_col, value_col] + stats
    if cols != exp_cols:
        issues.append("marks.csv header %r != %r" % (cols, exp_cols))
    if len(marks) != len(kept):
        issues.append("marks.csv rows %d != kept %d" % (len(marks), len(kept)))
    for i, (m, (loc, g, v, ident)) in enumerate(zip(marks, kept)):
        want_id = str(loc) if id_name == "source_loc" else ident
        if str(m.get(id_name, "")).strip() != want_id:
            issues.append("marks row %d id mismatch: %r != %r"
                          % (i + 1, m.get(id_name), want_id))
        if m.get(group_col) != g:
            issues.append("marks row %d group mismatch" % (i + 1))
        try:
            mv = float(m.get(value_col, ""))
        except ValueError:
            issues.append("marks row %d value non-numeric" % (i + 1))
            continue
        if not _close(mv, v * scale):
            issues.append("marks row %d value mismatch: %r vs %r" % (i + 1, mv, v * scale))
    known = set(expect)
    extra = sorted({m.get(group_col, "") for m in marks} - known)
    if extra:
        issues.append("unexpected groups in marks.csv: %r" % extra)
    for g, e in expect.items():
        grp = [m for m in marks if m.get(group_col) == g]
        if len(grp) != e["n"]:
            issues.append("%s: marks rows %d != %d" % (g, len(grp), e["n"]))
            continue
        vals = []
        for m in grp:
            try:
                vals.append(float(m[value_col]))
            except (ValueError, TypeError):
                pass
        if len(vals) != len(grp):
            continue
        # marks.csv values are already in display units (unit factor * scale).
        mean = sum(vals) / len(vals)
        sd = (math.sqrt(sum((x - mean) ** 2 for x in vals) / (len(vals) - 1))
              if len(vals) > 1 else None)
        sem = sd / math.sqrt(len(vals)) if sd is not None else None
        err = None
        if sd is not None:
            if error == "sd":
                err = sd
            elif error == "sem":
                err = sem
        recomp = {"n": len(vals), "mean": mean, "sd": sd, "sem": sem, "err": err}
        for ridx, m in enumerate(grp, start=1):
            for stn in stats:
                raw_val = m.get(stn, "")
                try:
                    got = int(float(raw_val)) if stn == "n" and raw_val != "" else (
                        float(raw_val) if raw_val != "" else None)
                except (ValueError, TypeError):
                    got = None
                reported = e.get(stn)
                wanted = recomp.get(stn)
                for label, want in (("reported", reported), ("recomputed", wanted)):
                    if want is None:
                        if stn == "n" or got is not None:
                            issues.append("%s row %d: %s %s should be empty"
                                          % (g, ridx, stn, label))
                    elif got is None or not _close(got, want):
                        issues.append("%s row %d: %s %s %r != %r"
                                      % (g, ridx, stn, label, got, want))


def _check_cleaned(out, res, st, meta, scale, axis_unit, issues):
    path = out / res.get("cleaned_file", "cleaned.csv")
    if not path.is_file():
        issues.append("cleaned.csv missing")
        return
    with open(path, encoding="utf-8-sig", newline="") as fh:
        table = list(csv.reader(fh))
    unit_col = st.get("unit_column")
    head = [st.get("group"), st.get("value")]
    if unit_col:
        head += [unit_col, "unit_factor"]
    head += ["_source_loc", "_cleaned_row", "_raw_value", "_display_value", "_display_unit"]
    if not table or table[0] != head:
        issues.append("cleaned.csv header %r != %r" % (table[0] if table else None, head))
        return
    body = table[1:]
    if len(body) != len(meta):
        issues.append("cleaned.csv rows %d != kept %d" % (len(body), len(meta)))
    for i, (row, m) in enumerate(zip(body, meta), start=1):
        off = 0
        if row[off] != m["group"]:
            issues.append("cleaned row %d group mismatch" % i)
        off += 1
        try:
            if not _close(float(row[off]), m["value"]):
                issues.append("cleaned row %d value mismatch" % i)
        except ValueError:
            issues.append("cleaned row %d value non-numeric" % i)
        off += 1
        if unit_col:
            if row[off] != m["source_unit"]:
                issues.append("cleaned row %d unit mismatch" % i)
            off += 1
            try:
                if not _close(float(row[off]), float(m["unit_factor"])):
                    issues.append("cleaned row %d unit factor mismatch" % i)
            except (ValueError, TypeError):
                issues.append("cleaned row %d unit factor non-numeric" % i)
            off += 1
        want_loc = str(m["loc"])
        if row[off] != want_loc:
            issues.append("cleaned row %d source_loc %r != %r" % (i, row[off], want_loc))
        off += 1
        if row[off] != str(i):
            issues.append("cleaned row %d _cleaned_row %r != %r" % (i, row[off], str(i)))
        off += 1
        if row[off] != m["raw_value"]:
            issues.append("cleaned row %d raw_value %r != %r" % (i, row[off], m["raw_value"]))
        off += 1
        try:
            if not _close(float(row[off]), m["value"] * scale):
                issues.append("cleaned row %d display_value mismatch" % i)
        except ValueError:
            issues.append("cleaned row %d display_value non-numeric" % i)
        off += 1
        if row[off] != (axis_unit or ""):
            issues.append("cleaned row %d display_unit %r != %r"
                          % (i, row[off], axis_unit or ""))


def _check_manifest_marks(out, res, st, keep, expect, order, scale, axis_unit, issues):
    with open(out / res["marks"], encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        head = list(reader.fieldnames or [])
        rows = list(reader)
    if head != GROUP_MARK_HEADER:
        issues.append("marks.csv header %r != %r" % (head, GROUP_MARK_HEADER))
    expected = []
    vals_by_group = {}
    for loc, g, v, ident in keep:
        vals_by_group.setdefault(g, []).append(v)
    for ix, g in enumerate(order):
        vals = vals_by_group.get(g, [])
        n = len(vals)
        if n != expect[g]["n"]:
            issues.append("%s: independent value count %d != %d" % (g, n, expect[g]["n"]))
            continue
        offsets = _jitter_offsets(n)
        for j, v in enumerate(vals):
            expected.append((g, "point", ix + 1 + offsets[j], v * scale))
        e = expect[g]
        if e["err"] is not None:
            expected.append((g, "error_low", ix + 1.0, e["mean"] - e["err"]))
            expected.append((g, "error_high", ix + 1.0, e["mean"] + e["err"]))
        expected.append((g, "mean", ix + 1.0, e["mean"]))
    if len(rows) != len(expected):
        issues.append("marks.csv rows %d != expected %d" % (len(rows), len(expected)))
    for i, (row, exp_row) in enumerate(zip(rows, expected), start=1):
        eg, ek, ex, ey = exp_row
        if row.get("group") != eg or row.get("kind") != ek:
            issues.append("marks row %d group/kind %r/%r != %r/%r"
                          % (i, row.get("group"), row.get("kind"), eg, ek))
            continue
        try:
            x, y = float(row.get("x", "")), float(row.get("y", ""))
        except ValueError:
            issues.append("marks row %d non-numeric coordinates" % i)
            continue
        if not _close(x, ex, rel=1e-8, abs_tol=1e-5):
            issues.append("marks row %d x %r != %r" % (i, x, ex))
        if not _close(y, ey):
            issues.append("marks row %d y %r != %r" % (i, y, ey))
        if row.get("unit") != (axis_unit or ""):
            issues.append("marks row %d unit %r != %r"
                          % (i, row.get("unit"), axis_unit or ""))


def _legend_text(error):
    if error == "sd":
        return "sample SD"
    if error == "sem":
        return "SEM"
    return ""


def _pdf_png_checks(out, res, st, issues, want_texts, pdf=None, png=None):
    want_w, want_h, want_d = (float(st.get("width_mm") or 150), float(st.get("height_mm") or 95),
                              float(st.get("dpi") or 300))
    if png is None:
        from PIL import Image
        with Image.open(out / res["figure"]) as im:
            w, h = im.size
            dpi = float(im.info.get("dpi", (0,))[0])
        png = (w, h, dpi)
    else:
        w, h, dpi = png
    png_mm = (w / dpi * 25.4, h / dpi * 25.4)
    if abs(png_mm[0] - want_w) > 0.6 or abs(png_mm[1] - want_h) > 0.6 or abs(dpi - want_d) > 1:
        issues.append("PNG %dx%d dpi=%s mm=(%.2f,%.2f) expected %sx%s@%s"
                      % (w, h, dpi, png_mm[0], png_mm[1], want_w, want_h, want_d))
    if dpi < 299.98:
        issues.append("PNG dpi %s < 300" % dpi)
    try:
        import pymupdf
        fitz = pymupdf
    except ImportError:
        try:
            import fitz
        except ImportError:
            fitz = None
    if fitz is not None:
        d = fitz.open(str(out / res["vector"]))
        try:
            p = d[0]
            info = {"pages": d.page_count,
                    "width_mm": round(p.rect.width / 72 * 25.4, 2),
                    "height_mm": round(p.rect.height / 72 * 25.4, 2),
                    "images": len(p.get_images(full=True)),
                    "fonts": sorted({f[3] for f in p.get_fonts(full=True)})}
            if info["pages"] != 1 or abs(info["width_mm"] - want_w) > 1 or abs(info["height_mm"] - want_h) > 1:
                issues.append("PDF page size/count mismatch %s" % info)
            if info["images"] != 0:
                issues.append("PDF contains raster images (expected pure vector)")
            txt = "".join(p.get_text("text").split()).casefold()
            seen_t = set()
            for t in want_texts:
                if not t:
                    continue
                nt = "".join(str(t).split()).casefold()
                if nt in seen_t:
                    continue
                seen_t.add(nt)
                if nt not in txt:
                    issues.append("PDF text missing: %r" % t)
            for font in info["fonts"]:
                if "+" not in font:
                    issues.append("PDF font not subset/embedded: %r" % font)
            if pdf is not None:
                pdf.update(info)
        finally:
            d.close()
    return png


def _check_labels_caption(out, res, st, defs, order, expect, error, axis_unit, pdf, issues):
    x_label = defs.get("x_label") or st.get("x_label")
    y_label = defs.get("y_label")
    cap_path = out / res["caption"]
    if not cap_path.is_file():
        issues.append("caption missing")
    else:
        cap = cap_path.read_text(encoding="utf-8")
        if x_label and x_label not in cap:
            issues.append("caption missing x label %r" % x_label)
        if y_label and y_label not in cap:
            issues.append("caption missing y label %r" % y_label)
        for g in order:
            if g not in cap:
                issues.append("caption missing group %r" % g)
            if ("%s n=%d" % (g, expect[g]["n"])) not in cap:
                issues.append("caption missing sample size for %r" % g)
        if "Groups in order: " + ", ".join(order) + "." not in cap:
            issues.append("caption group order differs from result")
        if axis_unit and ("Unit: %s." % axis_unit) not in cap:
            issues.append("caption missing unit %r" % axis_unit)
        if error == "sd":
            if "sample standard deviation" not in cap or "ddof = 1" not in cap:
                issues.append("caption does not define sample SD (ddof=1)")
        elif error == "sem":
            if "standard error of the mean" not in cap or "SEM" not in cap:
                issues.append("caption does not define SEM")
        elif "No error bars are shown." not in cap:
            issues.append("caption should state that no error bars are shown")
        if "No significance testing was performed" not in cap:
            issues.append("caption missing no-significance statement")
        if st.get("unit_column") and "Per-row units" not in cap:
            issues.append("caption missing per-row unit conversion note")
    if pdf is not None:
        compact = "".join(pdf.get("_text", "").split()).casefold()
        if x_label and "".join(x_label.split()).casefold() not in compact:
            issues.append("PDF missing x label %r" % x_label)
        if y_label and "".join(y_label.split()).casefold() not in compact:
            issues.append("PDF missing y label %r" % y_label)
        legend = _legend_text(error).replace(" ", "").casefold()
        if legend and legend not in compact:
            issues.append("PDF legend missing error definition %r" % _legend_text(error))
        for g in order:
            if "".join(str(g).split()).casefold() not in compact:
                issues.append("PDF missing group label %r" % g)


def _audit_group(input_path, res, out, st, header, rows):
    group, value, error = st.get("group"), st.get("value"), st.get("error", "sd")
    scale = float(st.get("scale") or 1.0)
    issues = []
    gi, vi = header.index(group), header.index(value)
    schema_cfg = st.get("marks_schema") or {}
    if schema_cfg.get("layout") == "points":
        id_col = schema_cfg.get("id") or st.get("id")
        if id_col == "source_loc":
            id_col = None
    else:
        id_col = st.get("id")
    ii = header.index(id_col) if id_col and id_col in header else None
    unit_col = st.get("unit_column")
    ui = header.index(unit_col) if unit_col and unit_col in header else None
    factors = st.get("unit_factors") or {}
    seen, keep, meta = set(), [], []
    dups, miss_v, miss_g, nonnum, bad_unit = 0, 0, 0, 0, 0
    for loc, r in rows:
        key = tuple(_norm(c) for c in r)
        if key in seen:
            dups += 1
            continue
        seen.add(key)
        g = " ".join(str(r[gi]).split())
        vraw = r[vi]
        v = _num(vraw)
        ident = str(r[ii]).strip() if ii is not None else str(loc)
        if not g:
            miss_g += 1
            continue
        if v is None:
            if str(vraw).strip().lower() in MISSING:
                miss_v += 1
            else:
                nonnum += 1
            continue
        source_unit, factor = None, None
        if ui is not None:
            source_unit = str(r[ui]).strip()
            if source_unit not in factors:
                bad_unit += 1
                continue
            factor = float(factors[source_unit])
            v = v * factor
        keep.append((loc, g, v, ident))
        meta.append({"loc": loc, "group": g, "value": v, "ident": ident,
                     "raw_value": str(vraw), "source_unit": source_unit, "unit_factor": factor})
    expect, order, by_g = {}, [], {}
    for loc, g, v, ident in keep:
        if g not in by_g:
            by_g[g] = []
            order.append(g)
        by_g[g].append(v)
    for g in order:
        vals = by_g[g]
        n = len(vals)
        mean = sum(vals) / n
        sd = math.sqrt(sum((x - mean) ** 2 for x in vals) / (n - 1)) if n > 1 else None
        err = None if (n < 2 or error == "none") else (sd if error == "sd" else sd / math.sqrt(n))
        expect[g] = {"n": n, "mean": mean * scale,
                     "sd": None if sd is None else sd * scale,
                     "sem": None if sd is None else sd / math.sqrt(n) * scale,
                     "err": None if err is None else err * scale}
    cl = res.get("cleaning", {})
    got_counts = (cl.get("n_raw"), len(cl.get("duplicates_removed", [])),
                  len(cl.get("missing_value", [])), len(cl.get("missing_group", [])),
                  len(cl.get("non_numeric", [])))
    exp_counts = (len(rows), dups, miss_v, miss_g, nonnum)
    if got_counts != exp_counts:
        issues.append("cleaning counts differ from independent recount: expected %s got %s"
                      % (exp_counts, got_counts))
    if res.get("duplicates") != dups:
        issues.append("result duplicates %r != independent %d" % (res.get("duplicates"), dups))
    if res.get("missing") != miss_v:
        issues.append("result missing %r != independent %d" % (res.get("missing"), miss_v))
    if len(cl.get("invalid_unit", [])) != bad_unit:
        issues.append("invalid_unit count %d != independent %d"
                      % (len(cl.get("invalid_unit", [])), bad_unit))
    n_plotted = cl.get("n_plotted")
    if n_plotted != len(keep):
        issues.append("cleaning.n_plotted %r != independent plotted rows %d"
                      % (n_plotted, len(keep)))
    group_n = sum(e["n"] for e in expect.values())
    if n_plotted != group_n:
        issues.append("cleaning.n_plotted %r != sum of group n %d" % (n_plotted, group_n))

    got = {s["group"]: s for s in res.get("groups", [])}
    if set(expect) != set(got):
        issues.append("groups differ: expected %s got %s" % (sorted(expect), sorted(got)))
    want_order = st.get("group_order")
    if want_order:
        exp_order = [g for g in want_order if g in expect] + [g for g in order if g not in want_order]
    else:
        exp_order = order
    if [s["group"] for s in res.get("groups", [])] != exp_order:
        issues.append("group order %s != expected %s"
                      % ([s["group"] for s in res.get("groups", [])], exp_order))
    for g, e in expect.items():
        s = got.get(g)
        if s is None:
            continue
        for key in ("n", "mean", "sd", "sem", "err"):
            want, have = e[key], s.get(key)
            if key == "n":
                if have != want:
                    issues.append("%s: %s %r != %r" % (g, key, have, want))
            else:
                if (have is None) != (want is None) or (
                        have is not None and not _close(have, want)):
                    issues.append("%s: %s %r != %r" % (g, key, have, want))
        if s.get("err_def") != error:
            issues.append("%s: err_def %r != %r" % (g, s.get("err_def"), error))

    qa_path = out / str(res.get("qa", "export.json"))
    qa = json.loads(qa_path.read_text(encoding="utf-8"))
    defs = qa.get("definitions") or {}
    axis_unit = defs.get("axis_units")
    if not axis_unit:
        axis_unit = st.get("scale_unit") or st.get("unit") or ""
    if qa.get("duplicates") != dups or qa.get("missing") != miss_v:
        issues.append("export.json duplicates/missing %r/%r != independent %d/%d"
                      % (qa.get("duplicates"), qa.get("missing"), dups, miss_v))
    if defs.get("axis_units") != axis_unit:
        issues.append("definitions.axis_units missing or inconsistent")

    schema = st.get("marks_schema") or {}
    if schema.get("layout") == "points":
        _check_points_marks(out, res, st, keep, header, rows, expect, scale, error, issues)
    else:
        _check_manifest_marks(out, res, st, keep, expect, exp_order, scale, axis_unit, issues)
    _check_cleaned(out, res, st, meta, scale, axis_unit, issues)

    pdf_report = qa.get("pdf_vector") or {}
    if qa.get("clipped_marks"):
        issues.append("qa reports clipped marks")
    if not qa.get("all_marks_inside_axes", False):
        issues.append("qa reports marks outside axes")
    if not qa.get("vector_readback", {}).get("skipped", True) and not qa.get("vector_readback", {}).get("ok"):
        issues.append("qa vector read-back failed")
    if qa.get("marks_recompute") and not qa["marks_recompute"].get("ok"):
        issues.append("qa marks recompute failed")
    if qa.get("file_sizes") and any(not v["exists"] or not v["bytes"] for v in qa["file_sizes"].values()):
        issues.append("qa reports a missing or empty artifact")

    want_texts = [defs.get("x_label"), defs.get("y_label"), st.get("unit"),
                  st.get("scale_unit")] + [s["group"] for s in res.get("groups", [])]
    pdf_extra = {"_text": ""}
    # Capture text while reusing the size/font/image checks below.
    try:
        import pymupdf
        fitz = pymupdf
    except ImportError:
        try:
            import fitz
        except ImportError:
            fitz = None
    if fitz is not None:
        d = fitz.open(str(out / res["vector"]))
        try:
            pdf_extra["_text"] = d[0].get_text("text") if d.page_count else ""
        finally:
            d.close()
    png = _pdf_png_checks(out, res, st, issues, want_texts)
    if fitz is not None and pdf_report.get("skipped"):
        issues.append("qa PDF checks skipped")
    _check_labels_caption(out, res, st, defs, exp_order, expect, error, axis_unit,
                          pdf_extra if fitz is not None else None, issues)

    for k in ("figure", "vector", "caption", "marks", "script", "qa", "cleaned_file"):
        if not (out / str(res.get(k, ""))).is_file():
            issues.append("artifact missing: %s=%r" % (k, res.get(k)))
    if res.get("audit") not in (None, "", "pending") and not (out / str(res["audit"])).is_file():
        issues.append("artifact missing: audit=%r" % res.get("audit"))
    return {"ok": not issues, "issues": issues, "groups_expected": len(expect),
            "png_px": [png[0], png[1]], "png_dpi": png[2],
            "marks_layout": schema.get("layout") or "manifest"}


def _audit_panels(input_path, res, out, st, header, rows):
    issues = []
    kind = st.get("kind")
    xcol = st.get("x")
    ys = st.get("values") or [st.get("value")]
    series_col = st.get("series")
    units = st.get("units") or {}
    if kind not in ("scatter", "line") or not isinstance(ys, list) or not 1 <= len(ys) <= 4:
        return {"ok": False, "issues": ["invalid panel settings in result.json"], "mode": "panels"}

    def label(name):
        return name + (" (" + str(units[name]) + ")" if units.get(name) else "")

    def num(s):
        try:
            v = float(s)
            return v if math.isfinite(v) else None
        except (TypeError, ValueError):
            return None

    cols = [xcol, *ys] + ([series_col] if series_col else [])
    if set(cols) - set(header):
        return {"ok": False, "issues": ["settings refer to columns not in the input"], "mode": "panels"}
    series, series_order, dropped = {}, [], []
    for loc, r in rows:
        raw = dict(zip(header, r))
        g = raw[series_col].strip() if series_col else "All"
        xv = num(raw[xcol])
        if xv is None or not g:
            if kind == "line":
                issues.append("line input has missing x or series at row %s" % loc)
            dropped.append([loc, raw[xcol], g])
            continue
        if g not in series:
            series[g] = []
            series_order.append(g)
        series[g].append((xv, loc, raw))
    if not 1 <= len(series_order) <= 7:
        issues.append("series count %d outside 1..7" % len(series_order))

    expected, missing = [], []
    for yname in ys:
        for g in series_order:
            seq = sorted(series[g], key=lambda item: item[0])
            for xv, loc, raw in seq:
                yv = num(raw[yname])
                if yv is None:
                    missing.append([loc, yname, raw[yname]])
                    continue
                expected.append({"panel": yname, "series": g, "source_loc": loc,
                                 "raw_x": raw[xcol], "raw_y": raw[yname],
                                 "x": xv, "y": yv, "unit": units.get(yname, "")})
    cl = res.get("cleaning", {})
    if cl.get("excluded") != dropped:
        issues.append("excluded rows differ from independent recount: expected %r got %r"
                      % (dropped, cl.get("excluded")))
    if cl.get("missing_response") != missing:
        issues.append("missing_response rows differ from independent recount: expected %r got %r"
                      % (missing, cl.get("missing_response")))
    if res.get("duplicates") != 0:
        issues.append("panels mode removes no duplicate rows; duplicates should be 0")
    if res.get("missing") != len(missing):
        issues.append("result missing %r != independent %d" % (res.get("missing"), len(missing)))
    if res.get("dropped") != len(dropped):
        issues.append("result dropped %r != independent %d" % (res.get("dropped"), len(dropped)))

    with open(out / res["marks"], encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        got_head = list(reader.fieldnames or [])
        marks = list(reader)
    if got_head != PANEL_MARK_HEADER:
        issues.append("marks.csv header %r != %r" % (got_head, PANEL_MARK_HEADER))
    if len(marks) != len(expected):
        issues.append("marks.csv rows %d != expected %d" % (len(marks), len(expected)))
    loc_rows = {int(loc): r for loc, r in rows}
    for i, (m, e) in enumerate(zip(marks, expected), start=1):
        for key in ("panel", "series", "raw_x", "raw_y"):
            if m.get(key) != str(e[key]):
                issues.append("marks row %d %s %r != %r" % (i, key, m.get(key), e[key]))
        if m.get("unit") != e["unit"]:
            issues.append("marks row %d unit %r != %r" % (i, m.get("unit"), e["unit"]))
        try:
            loc = int(m.get("source_loc", ""))
            xv, yv = float(m.get("x", "")), float(m.get("y", ""))
        except ValueError:
            issues.append("marks row %d has invalid source_loc/x/y" % i)
            continue
        if loc not in loc_rows:
            issues.append("marks row %d source_loc %r not in input" % (i, loc))
        else:
            src_row = loc_rows[loc]
            if (src_row[header.index(e["panel"])] != e["raw_y"]
                    or src_row[header.index(xcol)] != e["raw_x"]):
                issues.append("marks row %d source values differ from input row %d" % (i, loc))
        if not _close(xv, num(m.get("raw_x")), rel=1e-12, abs_tol=1e-12):
            issues.append("marks row %d x != raw_x" % i)
        if not _close(yv, num(m.get("raw_y")), rel=1e-12, abs_tol=1e-12):
            issues.append("marks row %d y != raw_y" % i)

    qa_path = out / str(res.get("qa", "export.json"))
    qa = json.loads(qa_path.read_text(encoding="utf-8"))
    if qa.get("pairs_checked") != len(expected):
        issues.append("qa pairs_checked %r != %d" % (qa.get("pairs_checked"), len(expected)))
    if qa.get("duplicates") != 0 or qa.get("missing") != len(missing) or qa.get("dropped") != len(dropped):
        issues.append("qa duplicates/missing/dropped mismatch with independent recount")
    rb = qa.get("vector_readback") or {}
    if not rb.get("skipped") and not rb.get("ok"):
        issues.append("qa panel vector read-back failed")

    want_texts = [label(t) for t in [xcol, *ys]] + ([*series_order] if series_col else [])
    png = _pdf_png_checks(out, res, st, issues, want_texts)

    cap = (out / res["caption"]).read_text(encoding="utf-8") if (out / res["caption"]).is_file() else ""
    for t in [label(t) for t in [xcol, *ys]]:
        if t not in cap:
            issues.append("caption missing axis label %r" % t)
    if ("%d markers" % len(expected)) not in cap:
        issues.append("caption marker count differs from independent recount")
    if ("%d row(s) excluded" % len(dropped)) not in cap:
        issues.append("caption excluded count differs from independent recount")
    if ("%d missing or invalid responses" % len(missing)) not in cap:
        issues.append("caption missing count differs from independent recount")
    if kind == "scatter" and "No trend or causal relationship is inferred." not in cap:
        issues.append("caption missing scatter interpretation limit")
    if kind == "line" and "Lines connect distinct ordered x" not in cap:
        issues.append("caption missing line-connection definition")

    # Independent PDF coordinate read-back using the axes geometry recorded in qa.
    axes_meta = qa.get("axes") or []
    if len(axes_meta) != len(ys):
        issues.append("qa axes geometry count %d != panels %d" % (len(axes_meta), len(ys)))
    try:
        import pymupdf
        fitz = pymupdf
    except ImportError:
        try:
            import fitz
        except ImportError:
            fitz = None
    if fitz is not None and len(axes_meta) == len(ys):
        doc = fitz.open(str(out / res["vector"]))
        try:
            page = doc[0]
            W, H = page.rect.width, page.rect.height
            loops = []
            for d in page.get_drawings():
                rect, fill = d.get("rect"), d.get("fill")
                if rect is None or fill is None:
                    continue
                if 1.5 < rect.width < 12 and 1.5 < rect.height < 12:
                    if max(fill) - min(fill) > 0.05 and min(fill) < 0.95:
                        loops.append(((rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2))
            used = set()
            for meta in axes_meta:
                yname = meta.get("panel")
                l, b, w, h = [float(v) for v in meta.get("bbox_fig", [])]
                xlo, xhi = [float(v) for v in meta.get("xlim", [])]
                ylo, yhi = [float(v) for v in meta.get("ylim", [])]
                if xhi == xlo or yhi == ylo:
                    issues.append("degenerate axis limits for panel %r" % yname)
                    continue
                in_axes = []
                for cx, cy in loops:
                    x0, x1 = l * W, (l + w) * W
                    y0, y1 = (1 - b - h) * H, (1 - b) * H
                    if x0 - 1 <= cx <= x1 + 1 and y0 - 1 <= cy <= y1 + 1:
                        in_axes.append((cx, cy))
                loose = 0
                for e in [row for row in expected if row["panel"] == yname]:
                    tx = l * W + (e["x"] - xlo) / (xhi - xlo) * w * W
                    ty = (1 - b) * H - (e["y"] - ylo) / (yhi - ylo) * h * H
                    best, dist = None, None
                    for idx, (cx, cy) in enumerate(in_axes):
                        if (yname, idx) in used:
                            continue
                        dd = math.hypot(cx - tx, cy - ty)
                        if dist is None or dd < dist:
                            best, dist = (yname, idx), dd
                    if best is None or dist > 1.6:
                        loose += 1
                        if loose <= 3:
                            issues.append("PDF point off expected coordinates: panel=%r series=%r "
                                          "source_loc=%s dist=%.2fpt" % (yname, e["series"], e["source_loc"],
                                                                         -1 if dist is None else dist))
                    else:
                        used.add(best)
                if len(in_axes) < len({(e["x"], e["y"]) for e in expected if e["panel"] == yname}):
                    issues.append("PDF panel %r has fewer coloured markers than data points" % yname)
        finally:
            doc.close()

    for k in ("figure", "vector", "caption", "marks", "script", "qa"):
        if not (out / str(res.get(k, ""))).is_file():
            issues.append("artifact missing: %s=%r" % (k, res.get(k)))
    return {"ok": not issues, "issues": issues, "mode": "panels",
            "points_expected": len(expected), "panels": len(ys),
            "png_px": [png[0], png[1]], "png_dpi": png[2]}


def audit(input_path, out_dir):
    out = Path(out_dir)
    res = json.loads((out / "result.json").read_text(encoding="utf-8"))
    st = res.get("settings", {})
    if res.get("status") not in ("ok", "partial"):
        return {"ok": False, "issues": ["result status is %r" % (res.get("status"))]}
    issues = []
    header, rows = _read_input(input_path, res)
    if st.get("kind") in ("scatter", "line"):
        rep = _audit_panels(input_path, res, out, st, header, rows)
    else:
        rep = _audit_group(input_path, res, out, st, header, rows)
    issues = rep["issues"]
    # Portable text artifacts: no absolute machine paths in root JSON/CSV/MD files
    for p in sorted(out.iterdir()):
        if p.is_file() and p.suffix.lower() in (".json", ".csv", ".md"):
            try:
                body = p.read_text(encoding="utf-8")
            except (UnicodeDecodeError, OSError):
                continue
            if PATH_RE.search(body):
                issues.append("machine path leaked in %s" % p.name)
    rep["ok"] = not issues
    rep["issues"] = issues
    return rep


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--write", action="store_true", help="also write out/audit.json")
    a = ap.parse_args()
    r = audit(a.input, a.out)
    if a.write:
        Path(a.out, "audit.json").write_text(json.dumps(r, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(r, ensure_ascii=False))
    sys.exit(0 if r["ok"] else 1)
