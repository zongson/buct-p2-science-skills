"""figlib.kinds -- box, histogram and correlation-heatmap figure kinds.

Each kind keeps the audit contract of the grouped comparison: the figure is
rendered from display-unit values, marks.csv carries one row per reported
statistic (five-number summary per group, one row per bin, one row per matrix
cell) and the same numbers are recomputed by scripts/audit.py straight from
the input file with independent code.
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import csv
import math
from pathlib import Path

from figlib import qa as Q
from figlib import stats as S
from figlib.kit import PALETTE, axis_limits, choose_font, jitter, luma, tick_fontsize
from figlib.stats import fmt_sig


def _fmt4(value):
    return "%.4g" % value


def _figure(label_text, requested, width_mm, height_mm, dpi):
    """Shared matplotlib setup: Agg backend, font choice, deterministic rc."""
    import matplotlib
    matplotlib.use("Agg")
    from matplotlib import font_manager
    import matplotlib.pyplot as plt
    weights = {}
    for f in font_manager.fontManager.ttflist:
        weights.setdefault(f.name, set()).add(f.weight)
    chosen = choose_font(label_text, weights, requested)
    plt.rcParams.update({"font.family": "sans-serif",
                         "font.sans-serif": ([chosen] if chosen else []) + ["DejaVu Sans"],
                         "axes.unicode_minus": False, "pdf.fonttype": 42,
                         "ps.fonttype": 42, "svg.hashsalt": "figkit"})
    return plt, plt.figure(figsize=(width_mm / 25.4, height_mm / 25.4), dpi=dpi), chosen


def _finish_axes(ax, y_label, title, y_ticks, integer=False):
    from matplotlib.ticker import FuncFormatter, MaxNLocator
    if y_ticks:
        ax.set_yticks([float(t) for t in y_ticks])
    else:
        ax.yaxis.set_major_locator(MaxNLocator(nbins=6, min_n_ticks=3, integer=integer))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, pos: "%g" % v))
    ax.set_ylabel(y_label, fontsize=10.5)
    if title:
        ax.set_title(title, fontsize=10)
    ax.grid(axis="y", color="#d9dde3", linewidth=0.6, zorder=0)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)


# ------------------------------------------------------------------ rendering
def render_box(png_path, pdf_path, items, *, y_label, groups_label="Group", title=None,
               width_mm=150.0, height_mm=95.0, dpi=300, font=None, y_ticks=None):
    """Box plots (whiskers = min..max, box = q1..q3, line = median) with the
    raw observations overlaid; returns a manifest of the drawn points."""
    groups = [s["group"] for s in items]
    plt, fig, chosen = _figure(
        " ".join([y_label, groups_label, title or ""] + groups), font, width_mm, height_mm, dpi)
    rect = [0.13, 0.16, 0.8, 0.74]
    ax = fig.add_axes(rect)
    marks = []
    for ix, s in enumerate(items):
        st = PALETTE[ix % len(PALETTE)]
        cx = ix + 1
        ax.boxplot([s["values"]], positions=[cx], widths=0.5, whis=(0, 100),
                   showfliers=False, patch_artist=True,
                   boxprops=dict(facecolor=st["face"], edgecolor=st["edge"], linewidth=1.0),
                   whiskerprops=dict(color=st["edge"], linewidth=1.0),
                   capprops=dict(color=st["edge"], linewidth=1.0),
                   medianprops=dict(color="#111111", linewidth=1.6))
        for off, v in zip(jitter(len(s["values"])), s["values"]):
            ax.scatter([cx + off], [v], s=20, marker="o", facecolor=st["face"],
                       edgecolor=st["edge"], linewidths=0.8, zorder=3, alpha=0.95)
            marks.append({"group": s["group"], "kind": "point", "x": cx + off, "y": float(v)})
    x_lim = [0.55, len(groups) + 0.45]
    ax.set_xlim(*x_lim)
    ax.set_xticks(range(1, len(groups) + 1))
    ax.set_xticklabels(groups, fontsize=tick_fontsize(groups))
    ax.set_xlabel(groups_label, fontsize=10.5)
    vals = [m["y"] for m in marks]
    lo, hi = axis_limits(vals, [0.0] * len(vals))
    if vals and min(vals) <= lo:
        lo = min(vals) - max(0.04 * (hi - lo), 1e-6)
    ax.set_ylim(lo, hi)
    _finish_axes(ax, y_label, title, y_ticks)
    fig.savefig(png_path, dpi=dpi, facecolor="white")
    fig.savefig(pdf_path, facecolor="white",
                metadata={"CreationDate": None, "ModDate": None})
    plt.close(fig)
    return {"font": chosen, "dpi": dpi, "width_mm": width_mm, "height_mm": height_mm,
            "axes_rect": rect, "x_lim": x_lim, "y_lim": [lo, hi], "marks": marks,
            "face_luminance": [{"group": s["group"], "marker": "box",
                                "luma_0_255": luma(PALETTE[i % len(PALETTE)]["face"])}
                               for i, s in enumerate(items)]}


def render_hist(png_path, pdf_path, edges, counts, *, x_label, y_label="Count",
                title=None, width_mm=150.0, height_mm=95.0, dpi=300, font=None):
    """Histogram drawn as bars from the computed bin edges and counts."""
    plt, fig, chosen = _figure(" ".join([x_label, y_label, title or ""]),
                               font, width_mm, height_mm, dpi)
    rect = [0.14, 0.16, 0.78, 0.74]
    ax = fig.add_axes(rect)
    st = PALETTE[0]
    ax.bar(edges[:-1], counts, width=[edges[i + 1] - edges[i] for i in range(len(counts))],
           align="edge", facecolor=st["face"], edgecolor=st["edge"], linewidth=0.9, zorder=3)
    span = (edges[-1] - edges[0]) or 1.0
    x_lim = [edges[0] - 0.02 * span, edges[-1] + 0.02 * span]
    y_lim = [0.0, max(counts or [1]) * 1.07]
    ax.set_xlim(*x_lim)
    ax.set_ylim(*y_lim)
    ax.set_xlabel(x_label, fontsize=10.5)
    _finish_axes(ax, y_label, title, None, integer=True)
    fig.savefig(png_path, dpi=dpi, facecolor="white")
    fig.savefig(pdf_path, facecolor="white",
                metadata={"CreationDate": None, "ModDate": None})
    plt.close(fig)
    return {"font": chosen, "dpi": dpi, "width_mm": width_mm, "height_mm": height_mm,
            "axes_rect": rect, "x_lim": x_lim, "y_lim": y_lim,
            "face_luminance": [{"group": "histogram", "marker": "bar",
                                "luma_0_255": luma(st["face"])}]}


def render_heatmap(png_path, pdf_path, names, matrix, ns, *, title=None,
                   width_mm=150.0, height_mm=95.0, dpi=300, font=None):
    """Pearson correlation matrix as vector rectangles + per-cell annotation.

    Up to 6x6 variables every cell is annotated with r and the pairwise
    valid n; larger matrices annotate r only (smaller font) so 300 dpi
    labels stay legible -- the complete (r, n) table always stays in
    marks.csv.
    """
    import matplotlib.colors
    plt, fig, chosen = _figure(" ".join([title or ""] + names), font,
                               width_mm, height_mm, dpi)
    try:
        cmap = plt.colormaps["RdBu_r"]
    except (AttributeError, KeyError):
        cmap = plt.get_cmap("RdBu_r")
    k = len(names)
    annotate_n = k <= 6
    rect = [0.32, 0.12, 0.58, 0.76]
    ax = fig.add_axes(rect)
    for i in range(k):
        for j in range(k):
            r = matrix[i][j]
            face = "#bdbdbd" if r is None else matplotlib.colors.to_hex(cmap((r + 1) / 2))
            ax.add_patch(plt.Rectangle((j - .5, k - 1 - i - .5), 1, 1, facecolor=face,
                                       edgecolor="white", linewidth=1.2))
            label = ("n/a" if r is None else "%+.2f" % r)
            if annotate_n:
                label += "\nn=%d" % ns[i][j]
            ax.text(j, k - 1 - i, label,
                    ha="center", va="center", fontsize=7 if annotate_n else 6,
                    color="#ffffff" if luma(face) < 110 else "#111111")
    ax.set_xlim(-.5, k - .5)
    ax.set_ylim(-.5, k - .5)
    ax.set_aspect("equal")
    ax.xaxis.set_ticks(range(k))
    ax.xaxis.set_ticklabels(names, rotation=45, ha="right", fontsize=8)
    ax.yaxis.set_ticks(range(k))
    ax.yaxis.set_ticklabels(list(reversed(names)), fontsize=8)
    if title:
        ax.set_title(title, fontsize=10)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    cb = fig.add_axes([0.94, 0.12, 0.024, 0.76])  # manual vector colour bar
    for t in range(64):
        val = 1 - 2 * t / 63
        cb.add_patch(plt.Rectangle((0, t / 64), 1, 1 / 64,
                                   facecolor=matplotlib.colors.to_hex(cmap((val + 1) / 2)),
                                   edgecolor="none"))
    cb.set_xlim(0, 1)
    cb.set_ylim(0, 1)
    cb.set_yticks([0, .25, .5, .75, 1])
    cb.set_yticklabels(["-1", "-0.5", "0", "0.5", "1"], fontsize=7)
    cb.set_xticks([])
    cb.set_ylabel("Pearson r", fontsize=8)
    fig.savefig(png_path, dpi=dpi, facecolor="white")
    fig.savefig(pdf_path, facecolor="white",
                metadata={"CreationDate": None, "ModDate": None})
    plt.close(fig)
    return {"font": chosen, "dpi": dpi, "width_mm": width_mm, "height_mm": height_mm,
            "axes_rect": rect, "x_lim": [-.5, k - .5], "y_lim": [-.5, k - .5],
            "grayscale_encoding": {"colormap": "RdBu_r (diverging, fixed range [-1, 1])",
                                   "note": "luminance encodes |r|, hue encodes the sign; "
                                           "grey cells mark a non-computable r"},
            "annotation": "r and pairwise n per cell" if annotate_n else
                          "r only (matrix larger than 6x6); full (r, n) in marks.csv"}


# ----------------------------------------------------------------- marks/CSV
def write_box_marks(path, items, axis_unit):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["group", "n", "min", "q1", "median", "q3", "max", "iqr", "unit"])
        for s in items:
            w.writerow([s["group"], s["n"]]
                       + [fmt_sig(s[key]) for key in ("min", "q1", "median", "q3", "max", "iqr")]
                       + [axis_unit or ""])


def write_hist_marks(path, edges, counts, axis_unit):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["bin_left", "bin_right", "count", "unit"])
        for i, c in enumerate(counts):
            w.writerow([fmt_sig(edges[i]), fmt_sig(edges[i + 1]), c, axis_unit or ""])


def write_heatmap_marks(path, names, matrix, ns):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["row_var", "col_var", "r", "n"])
        for i, rn in enumerate(names):
            for j, cn in enumerate(names):
                w.writerow([rn, cn, "" if matrix[i][j] is None else fmt_sig(matrix[i][j]),
                            ns[i][j]])


def write_cleaned_values(path, plan, kept, prov, axis_unit, scale):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow([plan["value"], "_source_loc", "_cleaned_row", "_raw_value",
                    "_display_value", "_display_unit"])
        for i, k in enumerate(kept, start=1):
            w.writerow([fmt_sig(k["value"]), prov["locs"][k["row"] - 1], i,
                        k["value_raw"], fmt_sig(k["value"] * scale), axis_unit])


def write_matrix_cleaned(path, names, col_data, prov):
    with open(path, "w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(names + ["_source_loc"])
        for i, values in enumerate(zip(*[vals for _, vals in col_data])):
            w.writerow(["" if v is None else fmt_sig(v) for v in values] + [prov["locs"][i]])


# ------------------------------------------------------------------- captions
def box_caption(plan, items, audit, axis_unit, y_label, x_label):
    order = ", ".join(s["group"] for s in items)
    stats = "; ".join(
        "%s: n=%d, min=%s, q1=%s, median=%s, q3=%s, max=%s, IQR=%s" % (
            s["group"], s["n"], _fmt4(s["min"]), _fmt4(s["q1"]), _fmt4(s["median"]),
            _fmt4(s["q3"]), _fmt4(s["max"]), _fmt4(s["iqr"])) for s in items)
    body = ("**Figure.** Box plots with raw observations: each box spans the interquartile "
            "range (q1 to q3, IQR), the horizontal line marks the median, whiskers reach "
            "the minimum and maximum, and every dot is one valid observation. "
            "X axis: %s; Y axis: %s. Unit: %s."
            % (x_label, y_label, axis_unit or "not specified"))
    clean = ("Cleaning: %d raw data row(s); %d identical duplicate row(s) removed (first "
             "kept); %d empty value(s), %d row(s) without a group and %d non-numeric "
             "value(s) not plotted."
             % (audit["n_raw"], len(audit["duplicates_removed"]), len(audit["missing_value"]),
                len(audit["missing_group"]), len(audit["non_numeric"])))
    if plan.get("unit_column"):
        clean += (" Per-row units in %s were converted with the supplied factors before "
                  "display; rows with unknown units were not plotted." % plan["unit_column"])
    return ("# Figure caption\n\n%s\n\nGroups in order: %s.\n\nGroup statistics: %s.\n\n%s\n\n"
            "Quantiles use linear interpolation (type 7). No significance testing was "
            "performed and no significance markers are shown.\n" % (body, order, stats, clean))


def hist_caption(plan, audit, axis_unit, edges, counts, n, x_label):
    body = ("**Figure.** Histogram of %s (unit: %s): %d observation(s) in %d bins covering "
            "[%.6g, %.6g] in display units. Bar height is the number of observations in "
            "each [bin_left, bin_right) bin; the last bin includes its right edge. No "
            "density estimate, smoothing or distributional inference is applied."
            % (plan["value"], axis_unit or "not specified", n, len(counts), edges[0], edges[-1]))
    clean = ("Cleaning: %d raw data row(s); %d identical duplicate row(s) removed (first "
             "kept); %d missing and %d non-numeric value(s) not plotted."
             % (audit["n_raw"], len(audit["duplicates_removed"]),
                len(audit["missing_value"]), len(audit["non_numeric"])))
    if plan.get("unit_column"):
        clean += " Per-row unit conversion (unit_column) is not applied in hist mode."
    return ("# Figure caption\n\n%s\n\nTotal observations plotted: %d.\n\n%s\n\n"
            "No significance testing was performed and no significance markers are shown.\n"
            % (body, n, clean))


def heatmap_caption(names, ns, cells):
    flat = [v for row in ns for v in row]
    body = ("**Figure.** Pearson correlation heatmap of %d numeric variables. Each cell "
            "shows the correlation r computed over the rows where both variables are "
            "valid (pairwise complete; the valid sample size n is annotated in every "
            "cell). The colour scale is fixed to r in [-1, 1]; grey cells mark a "
            "correlation that cannot be computed (zero variance or n < 2)." % len(names))
    extra = ("" if len(names) <= 6 else
             " Cell annotations show r only because the matrix exceeds 6x6; the valid "
             "n for every pair is listed in marks.csv.")
    return ("# Figure caption\n\n%s\n\nVariables: %s.\n\nPairwise valid n range: %d to %d. "
            "Cells: %d. Rows are not de-duplicated in this mode; a missing or non-numeric "
            "cell reduces only the pairwise n of its row/column pairs.\n\nCorrelation does "
            "not imply causation; no significance testing was performed and no p-values "
            "are shown.\n%s\n" % (body, ", ".join(names), min(flat), max(flat), cells, extra))


# ------------------------------------------------------------- marks recompute
def _read_marks(path):
    with open(path, encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh)
        return list(reader.fieldnames or []), list(reader)


def box_mark_check(path, items):
    issues = []
    _, rows = _read_marks(path)
    if len(rows) != len(items):
        issues.append("rows %d != groups %d" % (len(rows), len(items)))
    for r, s in zip(rows, items):
        if r.get("group") != s["group"]:
            issues.append("group %r != %r" % (r.get("group"), s["group"]))
            continue
        try:
            if int(r["n"]) != s["n"]:
                issues.append("%s: n %r != %r" % (s["group"], r.get("n"), s["n"]))
        except (KeyError, TypeError, ValueError):
            issues.append("%s: n non-numeric" % s["group"])
            continue
        for key in ("min", "q1", "median", "q3", "max", "iqr"):
            try:
                got = float(r[key])
            except (KeyError, TypeError, ValueError):
                issues.append("%s: %s non-numeric" % (s["group"], key))
                continue
            if abs(got - s[key]) > 1e-9 * max(1.0, abs(s[key])):
                issues.append("%s: %s %r != %r" % (s["group"], key, got, s[key]))
    return {"rows": len(rows), "ok": not issues, "mismatch": issues[:20]}


def hist_mark_check(path, edges, counts):
    issues = []
    _, rows = _read_marks(path)
    if len(rows) != len(counts):
        issues.append("rows %d != bins %d" % (len(rows), len(counts)))
    for i, r in enumerate(rows):
        if i >= len(counts):
            break
        try:
            lo, hi, got = float(r["bin_left"]), float(r["bin_right"]), int(r["count"])
        except (KeyError, TypeError, ValueError):
            issues.append("bin %d non-numeric" % (i + 1))
            continue
        if (abs(lo - edges[i]) > 1e-9 * max(1.0, abs(edges[i]))
                or abs(hi - edges[i + 1]) > 1e-9 * max(1.0, abs(edges[i + 1]))):
            issues.append("bin %d edges (%r, %r) != (%r, %r)"
                          % (i + 1, lo, hi, edges[i], edges[i + 1]))
        if got != counts[i]:
            issues.append("bin %d count %r != %r" % (i + 1, got, counts[i]))
    return {"rows": len(rows), "ok": not issues, "mismatch": issues[:20]}


def heatmap_mark_check(path, names, matrix, ns):
    issues = []
    _, rows = _read_marks(path)
    if len(rows) != len(names) ** 2:
        issues.append("rows %d != cells %d" % (len(rows), len(names) ** 2))
    idx = 0
    for i, rn in enumerate(names):
        for j, cn in enumerate(names):
            if idx >= len(rows):
                break
            r = rows[idx]
            idx += 1
            if r.get("row_var") != rn or r.get("col_var") != cn:
                issues.append("row %d (%r, %r) != (%r, %r)"
                              % (idx, r.get("row_var"), r.get("col_var"), rn, cn))
                continue
            try:
                if int(r["n"]) != ns[i][j]:
                    issues.append("%s/%s: n %r != %r" % (rn, cn, r.get("n"), ns[i][j]))
            except (KeyError, TypeError, ValueError):
                issues.append("%s/%s: n non-numeric" % (rn, cn))
                continue
            want, raw = matrix[i][j], (r.get("r") or "").strip()
            if want is None:
                if raw:
                    issues.append("%s/%s: r should be empty" % (rn, cn))
            else:
                try:
                    got = float(raw)
                except ValueError:
                    issues.append("%s/%s: r non-numeric" % (rn, cn))
                    continue
                if abs(got - want) > 1e-9 * max(1.0, abs(want)):
                    issues.append("%s/%s: r %r != %r" % (rn, cn, got, want))
    return {"rows": len(rows), "ok": not issues, "mismatch": issues[:20]}


def _resolve_edges(values, plan):
    raw_edges = plan.get("bin_edges")
    if raw_edges is not None:
        if not isinstance(raw_edges, list) or len(raw_edges) < 2:
            raise ValueError("plan.bin_edges must be a list of at least 2 numbers")
        try:
            edges = [float(e) for e in raw_edges]
        except (TypeError, ValueError):
            raise ValueError("plan.bin_edges must contain numbers only")
        if any(b <= a for a, b in zip(edges, edges[1:])):
            raise ValueError("plan.bin_edges must be strictly increasing")
        return edges, len(edges) - 1
    nbins = 10 if plan.get("bins") is None else plan.get("bins")
    if isinstance(nbins, bool) or not isinstance(nbins, int) or nbins < 1:
        raise ValueError("plan.bins must be an integer >= 1")
    lo, hi = min(values), max(values)
    if hi <= lo:
        return [lo - 0.5, lo + 0.5], 1
    return [lo + (hi - lo) * i / nbins for i in range(nbins + 1)], nbins


# --------------------------------------------------------------------- drivers
def _tail(src, out, plan, header, prov, cid, contract, outs, cleaned_name, audit_name, o,
          manifest, mk, expect_texts, limitations, problems, defs, cleaning, duplicates,
          missing, settings_keys, settings_extra, extra_result, extra_checks):
    """Shared QA + result assembly + finish for the box/hist/heatmap kinds."""
    from make_figure import finish, sha256
    w_mm, h_mm, dpi = float(plan["width_mm"]), float(plan["height_mm"]), int(plan["dpi"])
    png = Q.png_report(o["figure"], w_mm, h_mm, dpi)
    if png.get("skipped"):
        limitations.append("PNG size/dpi check skipped: Pillow not installed")
    pdf = Q.pdf_report(o["vector"], w_mm, h_mm, expect_texts=expect_texts)
    font = manifest["font"]
    if font is None and any(ord(ch) > 0x2E7F for ch in
                            " ".join(expect_texts + [plan.get("title") or ""])):
        limitations.append("no CJK font found: Chinese characters in the labels will not "
                           "render (install Noto Sans CJK SC)")
    if not png.get("skipped") and not png["ok"]:
        problems.append("PNG size/dpi check failed")
    if pdf.get("skipped"):
        limitations.append("PDF vector check unavailable")
    elif (not pdf.get("size_ok") or pdf.get("missing_texts") or pdf.get("images")
          or not pdf.get("fonts_embedded")):
        problems.append("PDF size/text/pure-vector/font check failed")
    if not mk["ok"]:
        problems.append("marks recompute does not match the written marks.csv")
    checks = {
        "status": "failed" if problems else "ok",
        "limitations": limitations, "duplicates": duplicates, "missing": missing,
        "png_size_dpi": png, "pdf_vector": pdf, "marks_recompute": mk,
        "grayscale_encoding": manifest.get("face_luminance") or manifest.get("grayscale_encoding"),
        "font_used": font, "definitions": defs,
        "file_sizes": {k: Q.file_report(v) for k, v in o.items() if k != "qa"},
        "problems": problems,
    }
    checks.update(extra_checks)
    prov_out = {k: v for k, v in prov.items() if k not in ("source", "locs")}
    prov_out["file"] = Path(src).name
    result = {
        "case_id": cid, "status": checks["status"], "limitations": checks["limitations"],
        "figure": outs["figure"], "vector": outs["vector"], "caption": outs["caption"],
        "marks": outs["marks"], "script": outs["script"], "qa": outs["qa"],
        "input": {"file": Path(src).name, "sha256": sha256(src), "rows": prov["rows"],
                  "format": prov["format"], "header": header,
                  "encoding": prov.get("encoding"), "table": prov.get("table")},
        "settings": dict({k: plan.get(k) for k in settings_keys}, **settings_extra),
        "cleaning": cleaning, "duplicates": duplicates, "missing": missing,
        "cleaned_file": cleaned_name, "audit": "pending",
        "significance": "none (no statistical basis supplied)",
        "sources": [prov_out, {"script": o["script"].name, "sha256": sha256(o["script"])}],
    }
    result.update(extra_result)
    return finish(out, result, checks, contract, plan, src, prov, header, o,
                  [pdf.get("skipped"), png.get("skipped")], audit_name)


def run_box(src, out, plan, header, rows, prov, cid, contract, outs, cleaned_name,
            audit_name, kept, audit, limitations, items, scale, axis_unit,
            y_label, x_label, o):
    """Box-kind driver; cleaning and labels were resolved by make_figure.run."""
    from make_figure import replay, write_cleaned
    for item in items:
        item.update(S.box_stats(item["values"]))
    manifest = render_box(o["figure"], o["vector"], items, y_label=y_label,
                          groups_label=x_label, title=plan.get("title"),
                          width_mm=float(plan["width_mm"]), height_mm=float(plan["height_mm"]),
                          dpi=int(plan["dpi"]), font=plan.get("font"),
                          y_ticks=plan.get("y_ticks"))
    write_box_marks(o["marks"], items, axis_unit)
    write_cleaned(out / cleaned_name, plan, kept, rows, header, prov, axis_unit,
                  scale, plan.get("unit_column"))
    o["caption"].write_text(box_caption(plan, items, audit, axis_unit, y_label, x_label),
                            encoding="utf-8")
    replay(out, plan, contract, cid)
    mk = box_mark_check(o["marks"], items)
    ov = Q.overlap_check(manifest["marks"], manifest["y_lim"], manifest["x_lim"])
    problems = ["some observations lie outside the axes"] if not ov["ok"] else []
    return _tail(src, out, plan, header, prov, cid, contract, outs, cleaned_name, audit_name,
                 o, manifest, mk, [x_label, y_label] + [s["group"] for s in items],
                 limitations, problems,
                 {"kind": "box", "box": "q1 to q3 (IQR)", "whiskers": "min to max",
                  "median": "line inside the box", "quantile": "linear (type 7)",
                  "n_plotted": "rows actually plotted = cleaned.csv rows = sum of group n; "
                               "one row per group in marks.csv",
                  "source_loc": "1-based data row for CSV; SQLite rowid for databases",
                  "scale": scale, "axis_units": axis_unit, "y_label": y_label,
                  "x_label": x_label,
                  "axis_limits": {"y": manifest["y_lim"], "x": manifest["x_lim"]}},
                 audit, len(audit["duplicates_removed"]), len(audit["missing_value"]),
                 ("kind", "group", "value", "id", "unit", "width_mm", "height_mm", "dpi",
                  "y_label", "x_label", "group_order", "table", "where", "scale",
                  "scale_unit", "title", "unit_column", "unit_factors"), {},
                 {"groups": [{"group": s["group"], "n": s["n"], "min": s["min"],
                              "q1": s["q1"], "median": s["median"], "q3": s["q3"],
                              "max": s["max"], "iqr": s["iqr"]} for s in items]},
                 {"all_marks_inside_axes": ov["ok"], "clipped_marks": ov["clipped"]})


def run_hist(src, out, plan, header, rows, prov, cid, contract, outs, cleaned_name,
             audit_name, o):
    """Histogram driver: value column, whole-row dedup, explicit bin edges."""
    from make_figure import replay
    limitations = []
    if plan.get("include_significance"):
        limitations.append("ignored: no statistical basis supplied; no significance markers added")
    if plan.get("unit_column"):
        limitations.append("unit_column is not applied in hist mode; convert the values "
                           "beforehand or use scale/unit")
    scale = float(plan["scale"])
    if scale <= 0 or not math.isfinite(scale):
        raise ValueError("scale must be > 0")
    unit = (plan.get("unit") or "").strip()
    axis_unit = (plan.get("scale_unit") or unit).strip()
    kept, audit = S.clean_values(rows, header, plan["value"])
    for item in (audit["duplicates_removed"] + audit["missing_value"]
                 + audit["non_numeric"]):
        item["source_loc"] = (prov["locs"][item["row"] - 1]
                              if item["row"] - 1 < len(prov["locs"]) else None)
    values = [k["value"] * scale for k in kept]
    if not values:
        raise RuntimeError("no valid rows after cleaning")
    edges, nbins = _resolve_edges(values, plan)
    counts = S.histogram(values, edges)
    x_label = plan.get("x_label")
    if not x_label or x_label == "Group":
        x_label = f"{plan['value']} ({axis_unit})" if axis_unit else plan["value"]
    y_label = plan.get("y_label") or "Count"
    if not axis_unit:
        limitations.append("unit not given in plan: axis label carries no unit; "
                           "confirm before submission")
    manifest = render_hist(o["figure"], o["vector"], edges, counts, x_label=x_label,
                           y_label=y_label, title=plan.get("title"),
                           width_mm=float(plan["width_mm"]), height_mm=float(plan["height_mm"]),
                           dpi=int(plan["dpi"]), font=plan.get("font"))
    write_hist_marks(o["marks"], edges, counts, axis_unit)
    write_cleaned_values(out / cleaned_name, plan, kept, prov, axis_unit, scale)
    o["caption"].write_text(hist_caption(plan, audit, axis_unit, edges, counts,
                                          len(values), x_label), encoding="utf-8")
    replay(out, plan, contract, cid)
    mk = hist_mark_check(o["marks"], edges, counts)
    problems = (["bin counts do not sum to the plotted observations"]
                if sum(counts) != len(values) else [])
    return _tail(src, out, plan, header, prov, cid, contract, outs, cleaned_name, audit_name,
                 o, manifest, mk, [x_label, y_label], limitations, problems,
                 {"kind": "hist", "bins": nbins, "bin_edges": edges,
                  "bin_rule": "[left, right); the last bin includes its right edge",
                  "counts": "number of observations per bin; sum = n plotted",
                  "source_loc": "1-based data row for CSV; SQLite rowid for databases",
                  "scale": scale, "axis_units": axis_unit,
                  "x_label": x_label, "y_label": y_label,
                  "axis_limits": {"y": manifest["y_lim"], "x": manifest["x_lim"]}},
                 audit, len(audit["duplicates_removed"]), len(audit["missing_value"]),
                 ("kind", "value", "unit", "bins", "bin_edges", "width_mm", "height_mm",
                  "dpi", "y_label", "x_label", "table", "where", "scale", "scale_unit",
                  "title"), {},
                 {"histogram": {"variable": plan["value"], "unit": axis_unit, "bins": nbins,
                                "bin_edges": edges, "counts": counts,
                                "total_count": len(values)}}, {})


def run_heatmap(src, out, plan, header, rows, prov, cid, contract, outs, cleaned_name,
                audit_name, col_data, excluded, o):
    """Correlation-heatmap driver: pairwise-complete Pearson r, no dedup."""
    from make_figure import replay
    limitations = []
    if plan.get("include_significance"):
        limitations.append("ignored: no statistical basis supplied; no significance markers added")
    if float(plan["scale"]) != 1.0:
        limitations.append("scale is not applied in heatmap mode (correlation is "
                           "scale-invariant)")
    if plan.get("unit_column"):
        limitations.append("unit_column is not applied in heatmap mode")
    if excluded:
        limitations.append("columns not usable as numeric variables (non-numeric cells or "
                           "fewer than 2 valid values): %s"
                           % [e["column"] for e in excluded])
    names = [n for n, _ in col_data]
    if len(names) > 6:
        limitations.append("cell annotations show r only (%dx%d matrix); the pairwise "
                           "valid n for every cell stays in marks.csv"
                           % (len(names), len(names)))
    matrix, ns = [], []
    for _, xs in col_data:
        row_r, row_n = [], []
        for _, ys in col_data:
            r, n = S.pearson(xs, ys)
            row_r.append(r)
            row_n.append(n)
        matrix.append(row_r)
        ns.append(row_n)
    manifest = render_heatmap(o["figure"], o["vector"], names, matrix, ns,
                              title=plan.get("title"),
                              width_mm=float(plan["width_mm"]), height_mm=float(plan["height_mm"]),
                              dpi=int(plan["dpi"]), font=plan.get("font"))
    write_heatmap_marks(o["marks"], names, matrix, ns)
    write_matrix_cleaned(out / cleaned_name, names, col_data, prov)
    o["caption"].write_text(heatmap_caption(names, ns, len(names) ** 2), encoding="utf-8")
    replay(out, plan, contract, cid)
    mk = heatmap_mark_check(o["marks"], names, matrix, ns)
    missing_cells = sum(1 for _, vals in col_data for v in vals if v is None)
    return _tail(src, out, plan, header, prov, cid, contract, outs, cleaned_name, audit_name,
                 o, manifest, mk, names, limitations, [],
                 {"kind": "heatmap", "method": "Pearson r, pairwise-complete rows",
                  "dedup": "no whole-row de-duplication in this mode",
                  "color_scale": "fixed [-1, 1], diverging RdBu_r; grey = n/a",
                  "source_loc": "1-based data row for CSV; SQLite rowid for databases",
                  "variables": names},
                 {"n_raw": prov["rows"], "de_duplicated": False,
                  "excluded_columns": excluded},
                 0, missing_cells,
                 ("kind", "columns", "width_mm", "height_mm", "dpi", "title", "table", "where"),
                 {"columns": names},
                 {"variables": names,
                  "correlations": [{"row_var": names[i], "col_var": names[j],
                                    "r": matrix[i][j], "n": ns[i][j]}
                                   for i in range(len(names)) for j in range(len(names))]},
                 {})
