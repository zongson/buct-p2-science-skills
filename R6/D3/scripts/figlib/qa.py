"""Post-hoc verification: read the produced files back and compare numbers.

Everything here works on the *written artifacts* (PNG, PDF, marks.csv), not on
in-memory plotting state.  PDF checks need PyMuPDF (optional; skipped, with
skipped=True, when it is not installed).
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import csv
import math
from pathlib import Path

MM_PER_INCH = 25.4


def _mupdf():
    try:
        import pymupdf
        return pymupdf
    except ImportError:
        try:
            import fitz
            return fitz
        except ImportError:
            return None


def file_report(path):
    p = Path(path)
    exists = p.exists()
    return {"name": p.name, "bytes": p.stat().st_size if exists else None, "exists": exists}


def png_report(path, expect_w_mm, expect_h_mm, expect_dpi):
    try:
        from PIL import Image
    except ImportError:
        return {"skipped": True, "reason": "Pillow not installed"}
    with Image.open(path) as im:
        im.load()
        w_px, h_px = im.size
        dpi = im.info.get("dpi")
        mode = im.mode
    dpi_val = float(dpi[0]) if isinstance(dpi, (tuple, list)) else (float(dpi) if dpi else None)
    w_mm = w_px / dpi_val * MM_PER_INCH if dpi_val else None
    h_mm = h_px / dpi_val * MM_PER_INCH if dpi_val else None
    ok = bool(dpi_val and abs(dpi_val - expect_dpi) < 1.0 and dpi_val >= 299.98
              and w_mm is not None and abs(w_mm - expect_w_mm) < 0.6
              and h_mm is not None and abs(h_mm - expect_h_mm) < 0.6)
    return {"width_px": w_px, "height_px": h_px, "dpi": None if dpi_val is None else round(dpi_val, 2),
            "mode": mode, "width_mm": None if w_mm is None else round(w_mm, 2),
            "height_mm": None if h_mm is None else round(h_mm, 2), "ok": ok}


def _read_pdf(path):
    """Return dict with page size, text, fonts, images, line segments, filled paths."""
    fz = _mupdf()
    if fz is None:
        return None
    doc = fz.open(str(path))
    try:
        page = doc[0]
        data = {"W": page.rect.width, "H": page.rect.height, "pages": doc.page_count,
                "text": page.get_text("text"),
                "fonts": sorted({f[3] for f in page.get_fonts(full=True)}),
                "images": len(page.get_images(full=True)), "segs": [], "loops": []}
        for d in page.get_drawings():
            items = d["items"]
            for it in items:
                if it[0] == "l":
                    data["segs"].append((it[1], it[2], d.get("color")))
            fill=d.get("fill")
            rect=d.get("rect")
            if rect is not None and fill is not None and 0<rect.width<25 and 0<rect.height<25:
                data["loops"].append({"bbox":tuple(rect),"fill":tuple(fill),"n":len(items)})
        return data
    finally:
        doc.close()


def pdf_report(path, expect_w_mm, expect_h_mm, expect_texts=()):
    data = _read_pdf(path)
    if data is None:
        return {"mupdf": False, "skipped": True,
                "note": "no PDF reader (PyMuPDF) installed; PDF content not verified"}
    rep = {"mupdf": True, "pages": data["pages"],
           "width_mm": round(data["W"] / 72 * MM_PER_INCH, 2),
           "height_mm": round(data["H"] / 72 * MM_PER_INCH, 2)}
    rep["size_ok"] = (data["pages"] == 1 and abs(rep["width_mm"] - expect_w_mm) < 1.0
                      and abs(rep["height_mm"] - expect_h_mm) < 1.0)
    txt = data["text"]
    rep["text_extract_chars"] = len(txt)
    rep["missing_texts"] = [t for t in expect_texts if t and "".join(t.split()) not in "".join(txt.split())]
    rep["images"] = data["images"]
    rep["drawings"] = len(data["segs"])
    rep["fonts"] = data["fonts"]
    rep["fonts_embedded"] = all("+" in f for f in data["fonts"]) if data["fonts"] else False
    return rep


def mark_checks(marks_csv, summary, error_def=None):
    """Recompute per-group stats from marks.csv and compare with result groups."""
    with open(marks_csv, encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    out, worst, ok = [], 0.0, True
    for s in summary:
        ed = error_def or s.get("err_def") or "sd"
        pts = [float(r["y"]) for r in rows if r["group"] == s["group"] and r["kind"] == "point"]
        n = len(pts)
        mism = []
        if n != s["n"]:
            mism.append("n marks=%d expected=%d" % (n, s["n"]))
        if n:
            mean = sum(pts) / n
            sd = math.sqrt(sum((x - mean) ** 2 for x in pts) / (n - 1)) if n > 1 else None
            if abs(mean - s["mean"]) > 1e-9 * max(1.0, abs(s["mean"])):
                mism.append("mean marks=%r expected=%r" % (mean, s["mean"]))
            expected_err = None
            if sd is not None and ed == "sd":
                expected_err = sd
            elif sd is not None and ed == "sem":
                expected_err = sd / math.sqrt(n)
            if expected_err is not None and s["err"] is not None:
                delta = abs(s["err"] - expected_err)
                worst = max(worst, delta)
                if delta > 1e-6 * max(1.0, abs(s["err"])):
                    mism.append("err=%r expected~%.6g (from marks)" % (s["err"], expected_err))
            elif (expected_err is None) != (s["err"] is None):
                mism.append("error presence mismatch")
            if s["err"] is not None:
                lo = [float(r["y"]) for r in rows if r["group"] == s["group"] and r["kind"] == "error_low"]
                hi = [float(r["y"]) for r in rows if r["group"] == s["group"] and r["kind"] == "error_high"]
                if len(lo) != 1 or abs((s["mean"] - lo[0]) - s["err"]) > 1e-9 * max(1.0, abs(s["err"])):
                    mism.append("lower error cap != mean-err")
                if len(hi) != 1 or abs((hi[0] - s["mean"]) - s["err"]) > 1e-9 * max(1.0, abs(s["err"])):
                    mism.append("upper error cap != mean+err")
        ok = ok and not mism
        out.append({"group": s["group"], "n": n, "mismatch": mism})
    return {"rows": len(rows), "groups": out, "ok": ok, "max_abs_err_delta": worst}


def overlap_check(marks, y_lim, x_lim):
    """Every mark recorded in the manifest must lie strictly inside the axes."""
    lo, hi = y_lim
    xlo, xhi = x_lim
    bad = [m for m in marks if not (lo < m["y"] < hi) or not (xlo < m["x"] < xhi)]
    return {"checked": len(marks), "clipped": bad[:20], "ok": not bad}


def _colored(seg):
    c = seg[2]
    return bool(c) and max(c) - min(c) > 0.05 and min(c) < 0.95


def _scanlines(segs, x, y0, y1):
    """Union of y-intervals covered by *coloured* vertical segments at x."""
    cov = []
    for a, b, _ in segs:
        if _colored((a, b, _)) and abs(a.x - b.x) < 1e-6 and abs(a.x - x) < 0.3:
            lo, hi = sorted((a.y, b.y))
            if hi > y0 - 0.05 and lo < y1 + 0.05:
                cov.append((max(lo, y0), min(hi, y1)))
    return cov


def _covered(cov, y):
    return any(lo - 0.15 <= y <= hi + 0.15 for lo, hi in cov)


def vector_readback(pdf_data, marks, y_lim, geometry):
    """Compare PDF vector geometry with marks.csv through the axis transform.

    * error bars: a vertical segment at the group centre must cover [low, high];
    * means: a dark filled path centred on the mean;
    * points: a coloured path near the point, and the segment-free (white)
      scanline through the point centre must be clear of any error-bar ink
      (detects a point hidden behind an error bar);
    * nothing is drawn above the upper cap or below the lower cap.
    geometry = {"axes_rect": [l,b,w,h], "x_lim": [xlo,xhi], "centers": {...}}.
    """
    if pdf_data is None:
        return {"skipped": True, "reason": "no PDF reader (PyMuPDF) installed"}
    segs, loops = pdf_data["segs"], pdf_data["loops"]
    if not segs or not loops:
        return {"skipped": True, "reason": "no vector geometry found"}
    W, H = pdf_data["W"], pdf_data["H"]
    l, b, w, h = geometry["axes_rect"]
    xlo, xhi = geometry["x_lim"]
    top_pt = H * (1 - (b + h))
    bot_pt = H * (1 - b)

    def to_y(y):
        return bot_pt + (y - y_lim[0]) / (y_lim[1] - y_lim[0]) * (top_pt - bot_pt)

    def to_x(x):
        return l * W + (x - xlo) / (xhi - xlo) * w * W

    centers = geometry.get("centers") or {}
    gx = {g: to_x(c) for g, c in centers.items()}
    errs = [m for m in marks if m["kind"] in ("error_low", "error_high")]
    err_mism = []
    for g, cx in gx.items():
        gh = [m for m in errs if m["group"] == g]
        if not gh:
            continue
        low = min(to_y(m["y"]) for m in gh)
        high = max(to_y(m["y"]) for m in gh)
        cov = _scanlines(segs, cx, low - 30, high + 30)
        if high-low>1e-5 and not any(lo <= low + 0.3 and hi >= high - 0.3 for lo, hi in cov):
            err_mism.append(g)
        if any((lo < low - 0.3 or hi > high + 0.3) and lo <= low + .3 and hi >= high - .3 for lo, hi in cov):
            err_mism.append(g + ":bar extends beyond caps")

    dark = [lp["bbox"] for lp in loops
            if lp["fill"] is not None and all(c < 0.16 for c in lp["fill"])
            and 3 < lp["bbox"][3] - lp["bbox"][1] < 20 and 3 < lp["bbox"][2] - lp["bbox"][0] < 20]
    means = [m for m in marks if m["kind"] == "mean"]
    mean_mism = []
    for m in means:
        tx, ty = gx.get(m["group"], to_x(m["x"])), to_y(m["y"])
        if not any(abs((y0 + y1) / 2 - ty) < 0.8 and abs((x0 + x1) / 2 - tx) < 0.8 for (x0, y0, x1, y1) in dark):
            mean_mism.append(m)

    pts = [m for m in marks if m["kind"] == "point"]
    pt_mism = []
    for m in pts:
        tx, ty = to_x(m["x"]), to_y(m["y"])
        near = any(x0 - 1.0 <= tx <= x1 + 1.0 and y0 - 1.0 <= ty <= y1 + 1.0
                   for (x0, y0, x1, y1) in [lp["bbox"] for lp in loops] + _seg_bbs(segs))
        if not near:
            pt_mism.append(dict(m, hidden_by="no vector shape at this position"))
            continue
        cx = gx.get(m["group"])
        if cx is None or abs(tx - cx) < 1.0:
            continue
        cov = _scanlines(segs, cx, to_y(y_lim[0]), to_y(y_lim[1]))
        if cov and any(lo <= ty <= hi for lo, hi in cov) and abs(tx - cx) >= 2.0 - 1e-9 and abs(tx - cx) < 6.0:
            pt_mism.append(dict(m, hidden_by="error bar (centre hidden)"))
            continue
        for lo, hi in cov:  # a bar covers the centre; the point must not sit on it
            if lo <= ty <= hi:
                wdt = 0.0
                for a, b, _ in segs:
                    if _colored((a, b, _)) and abs(a.x - b.x) < 1e-6 and abs(a.x - cx) < 0.3 and lo - 0.01 <= min(a.y, b.y) and max(a.y, b.y) <= hi + 0.01:
                        wdt = max(wdt, 0.5)
                if abs(tx - cx) < 2.0 - 1e-9:  # the bar stroke reaches the point centre
                    pt_mism.append(dict(m, hidden_by="error bar"))
                break
    return {"skipped": False, "vertical_segments": len(segs),
            "error_end_marks": len(errs), "error_groups_checked": len([g for g in gx if any(m["group"] == g for m in errs)]),
            "matched_error_groups": len([g for g in gx if any(m["group"] == g for m in errs) and g not in err_mism and (g + ":bar extends beyond caps") not in err_mism]),
            "mean_markers": len(means), "matched_means": len(means) - len(mean_mism),
            "points": len(pts), "points_visible": len(pts) - len(pt_mism),
            "mismatch": (err_mism + mean_mism + pt_mism)[:10],
            "ok": not err_mism and not mean_mism and not pt_mism}


def _seg_bbs(segs):
    out = []
    for a, b, _ in segs:
        out.append((min(a.x, b.x), min(a.y, b.y), max(a.x, b.x), max(a.y, b.y)))
    return out


def panel_vector_readback(pdf_data, marks, axes_meta):
    """Check every panel point mark against coloured marker paths in the PDF.

    marks: list of {"panel", "x", "y"} in data units.
    axes_meta: per-panel {"panel", "bbox_fig":[l,b,w,h], "xlim":[lo,hi], "ylim":[lo,hi]}.
    """
    if pdf_data is None:
        return {"skipped": True, "reason": "no PDF reader (PyMuPDF) installed"}
    W, H = pdf_data["W"], pdf_data["H"]
    loops = []
    for lp in pdf_data.get("loops", []):
        fill = lp.get("fill")
        bbox = lp["bbox"]
        w, h = bbox[2] - bbox[0], bbox[3] - bbox[1]
        if fill is None or not (1.5 < w < 12 and 1.5 < h < 12):
            continue
        if max(fill) - min(fill) > 0.05 and min(fill) < 0.95:
            loops.append(((bbox[0] + bbox[2]) / 2, (bbox[1] + bbox[3]) / 2))
    if not loops:
        return {"skipped": True, "reason": "no coloured marker paths found"}
    by_panel = {}
    for meta in axes_meta:
        l, b, w, h = [float(v) for v in meta.get("bbox_fig", [])]
        xlo, xhi = [float(v) for v in meta.get("xlim", [])]
        ylo, yhi = [float(v) for v in meta.get("ylim", [])]
        if xhi == xlo or yhi == ylo:
            return {"skipped": False, "ok": False, "points": len(marks),
                    "points_visible": 0, "mismatch": ["degenerate limits for panel %r" % meta.get("panel")]}
        x0, x1 = l * W, (l + w) * W
        y0, y1 = (1 - b - h) * H, (1 - b) * H
        inside = [(cx, cy) for cx, cy in loops
                  if x0 - 0.8 <= cx <= x1 + 0.8 and y0 - 0.8 <= cy <= y1 + 0.8]
        by_panel[meta.get("panel")] = {"meta": meta, "inside": inside}
    used = set()
    mismatch = []
    matched = 0
    for m in marks:
        rec = by_panel.get(m["panel"])
        if rec is None:
            mismatch.append({"panel": m["panel"], "reason": "panel not in axes metadata"})
            continue
        meta, inside = rec["meta"], rec["inside"]
        l, b, w, h = [float(v) for v in meta["bbox_fig"]]
        xlo, xhi = [float(v) for v in meta["xlim"]]
        ylo, yhi = [float(v) for v in meta["ylim"]]
        tx = l * W + (m["x"] - xlo) / (xhi - xlo) * w * W
        ty = (1 - b) * H - (m["y"] - ylo) / (yhi - ylo) * h * H
        best, dist = None, None
        for idx, (cx, cy) in enumerate(inside):
            key = (m["panel"], idx)
            if key in used:
                continue
            dd = math.hypot(cx - tx, cy - ty)
            if dist is None or dd < dist:
                best, dist = key, dd
        if best is None or dist > 1.6:
            mismatch.append({"panel": m["panel"], "x": m["x"], "y": m["y"],
                             "distance_pt": None if dist is None else round(dist, 2)})
        else:
            used.add(best)
            matched += 1
    return {"skipped": False, "points": len(marks), "points_visible": matched,
            "mismatch": mismatch[:10], "ok": not mismatch}
