"""figkit -- a single-file plotting toolkit (matplotlib only).

Each output directory carries this file as plot.py, so the complete plotting
code (statistics definitions, layout, palette, error bars, legend, export)
lives with its figure.  It is self-contained: no other project module needed.

Data contract (see render_plan)
    summary   list of {"group", "n", "mean", "err", "values": [display-unit values]}
    error     "sd" -> mean +/- 1 sample SD (ddof=1);  "sem" -> mean +/- SD/sqrt(n);
              "none" -> no error bars.  n < 2 or err None -> no bar for that group.
    marks     one manifest entry per drawn element (point / mean / error_low /
              error_high) in display units, the same rows as marks.csv.
Layout
    group i is centred at x = i + 1; x_lim = [0.55, k + 0.45]; points are spread
    horizontally (deterministic offsets) and never vertically: y = value.
    y_lim always strictly contains every value and every error-bar end.
Legend
    a compact legend (observation / mean / the error definition) is placed
    right of the axes; each group's n is written under its x tick label and
    in caption.md instead of the legend, so long group names never widen it.
    _place_legend tries three stages (right 8.5 pt, right 7 pt, one row below
    the tick labels with a reserved bottom margin) and never raises: the
    chosen stage is reported in the manifest so qa.json/limitations can
    state any fallback.
"""
from __future__ import annotations

import sys
sys.dont_write_bytecode = True

import math

AXES_RECT = [0.14, 0.175, 0.54, 0.72]   # left, bottom, width, height (figure fraction)
X_PAD = 0.55
JITTER = 0.11
MEAN_COLOR = "#111111"
PALETTE = [
    {"marker": "o", "edge": "#1f3b73", "face": "#5b8fd9"},
    {"marker": "s", "edge": "#8c2d04", "face": "#f4a582"},
    {"marker": "^", "edge": "#00664f", "face": "#7fc8a9"},
    {"marker": "D", "edge": "#5e3c99", "face": "#b9a3e3"},
    {"marker": "v", "edge": "#7f1d1d", "face": "#f28e8e"},
    {"marker": "P", "edge": "#1a4a4a", "face": "#9fd5d5"},
    {"marker": "X", "edge": "#4b3f1a", "face": "#d9c27a"},
]
CJK_FONTS = ["Noto Sans CJK SC", "Noto Sans SC", "Microsoft YaHei", "SimHei",
             "WenQuanYi Zen Hei", "Source Han Sans SC", "PingFang SC", "DengXian"]


# -------------------------------------------------------------------- layout
def axis_limits(values, errs, pad_frac=0.07, min_pad=0.2):
    """Y-limits that strictly contain every value and every error-bar end."""
    if not values:
        raise ValueError("no values to scale the y axis")
    lo_pts = [v - (e or 0.0) for v, e in zip(values, errs)]
    hi_pts = [v + (e or 0.0) for v, e in zip(values, errs)]
    lo, hi = min(lo_pts), max(hi_pts)
    span = hi - lo
    pad = max(pad_frac * span, min_pad if span == 0 else pad_frac * span)
    fix_lo = lo - pad
    if lo >= 0 and fix_lo < 0:
        fix_lo = 0.0
        pad = hi - lo
    fix_hi = hi + pad
    if fix_hi - fix_lo < 1e-9:
        fix_hi = fix_lo + 1.0
    return fix_lo, fix_hi


def jitter(n, amp=JITTER):
    """Deterministic, symmetric horizontal offsets for n points at one x."""
    # Leave the central channel free for means and error bars.
    return [(-1 if i%2==0 else 1)*(.145+.17*(i//2)/max(1,(n-1)//2)) for i in range(n)]


def luma(hex_color):
    h = hex_color.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return round(0.2126 * r + 0.7152 * g + 0.0722 * b, 1)


def _place_legend(fig, ax, handles):
    """Three-stage adaptive legend layout; never raises, never covers data.

    Stage 1: compact semantic legend to the right of the axes (8.5 pt).
    Stage 2: the same legend at 7 pt, then one row below the x tick labels
             with a reserved bottom margin (the axes shrink, marks stay in).
    Stage 3: the widest-margin layout is kept even when the fit is tight and
             the fallback is reported, so long group names on a default
             150x95 mm canvas can no longer fail the whole run.
    """
    def drawn(**kw):
        leg = ax.legend(handles=handles, frameon=False, handlelength=1.4,
                        handletextpad=.35, labelspacing=.55, borderaxespad=0, **kw)
        fig.canvas.draw()
        return leg, leg.get_window_extent(fig.canvas.get_renderer())

    def inside(b):
        return (b.x0 >= 0 and b.x1 <= fig.bbox.width - 2
                and b.y0 >= 2 and b.y1 <= fig.bbox.height - 2)

    def below_ticks(b):
        ticks = [t.get_window_extent(fig.canvas.get_renderer())
                 for t in ax.get_xticklabels() if t.get_text()]
        return not ticks or b.y1 <= min(t.y0 for t in ticks) - 1

    base = [float(v) for v in ax.get_position().bounds]
    stages = (
        ("right", 8.5, dict(loc="upper left", bbox_to_anchor=(1.02, 1)), None, False),
        ("right", 7.0, dict(loc="upper left", bbox_to_anchor=(1.02, 1)), None, False),
        ("below", 8.0, dict(loc="upper center", bbox_to_anchor=(0.5, -0.24),
                            ncol=min(3, len(handles))),
         [base[0], base[1] + 0.07, base[2], base[3] - 0.07], True),
        ("below", 7.0, dict(loc="upper center", bbox_to_anchor=(0.5, -0.20),
                            ncol=min(3, len(handles))),
         [base[0], base[1] + 0.06, base[2], base[3] - 0.06], True),
    )
    for mode, fs, kw, rect, below in stages:
        if ax.get_legend() is not None:
            ax.get_legend().remove()
        if rect is not None:
            ax.set_position(rect)
        _, bounds = drawn(fontsize=fs, **kw)
        if inside(bounds) and (not below or below_ticks(bounds)):
            return {"mode": mode, "fontsize": fs, "adaptive": fs < 8.5 or mode != "right"}
    # Stage 3: keep the below-axes layout even if a margin check is tight.
    if ax.get_legend() is not None:
        ax.get_legend().remove()
    ax.set_position([base[0], base[1] + 0.07, base[2], base[3] - 0.07])
    ax.legend(handles=handles, frameon=False, fontsize=7, handlelength=1.4,
              handletextpad=.35, labelspacing=.55, borderaxespad=0,
              loc="upper center", bbox_to_anchor=(0.5, -0.24), ncol=min(3, len(handles)))
    return {"mode": "below-tight", "fontsize": 7.0, "adaptive": True}


def wrap_tick_label(name, n, width=10):
    """Group tick label: long names wrap (width chars/line), n on its own line.

    PDF text extraction removes whitespace before comparison, so a wrapped
    label still matches the exact group name in qa/audit text checks.
    """
    s = str(name)
    body = s if len(s) <= width + 2 else "\n".join(
        s[i:i + width] for i in range(0, len(s), width))
    return body + "\n(n=%d)" % n


def tick_fontsize(groups):
    return 9.5 if all(len(str(g)) <= 12 for g in groups) else 8.5


def plan_render(summary, error_def="sd"):
    """Pre-flight: x positions, y limits and every mark.  Validates that each
    mark lies strictly inside the axes (no silent clipping)."""
    k = len(summary)
    x_lim = [X_PAD, k + 1 - X_PAD]
    vals, err_lo, err_hi = [], [], []
    marks = []
    for ix, s in enumerate(summary):
        cx = ix + 1
        n = len(s["values"])
        if n != s["n"]:
            raise ValueError("group %r: n=%s but %d values" % (s["group"], s["n"], n))
        err = s.get("err")
        if n < 2 or error_def == "none":
            err = None
        if err is not None:
            err = abs(float(err))
        for off, v in zip(jitter(n), s["values"]):
            x, v = cx + off, float(v)
            marks.append({"group": s["group"], "kind": "point", "x": x, "y": v})
            vals.append(v)
        if err is not None:
            marks.append({"group": s["group"], "kind": "error_low", "x": cx, "y": s["mean"] - err})
            marks.append({"group": s["group"], "kind": "error_high", "x": cx, "y": s["mean"] + err})
            err_lo.append(s["mean"] - err)
            err_hi.append(s["mean"] + err)
        marks.append({"group": s["group"], "kind": "mean", "x": cx, "y": float(s["mean"])})
    lo, hi = axis_limits(vals + err_lo + err_hi, [0.0] * (len(vals) + len(err_lo) + len(err_hi)))
    if any(e < lo or e > hi for e in err_lo + err_hi):
        raise ValueError("an error-bar end falls outside the y limits")
    bad = [m for m in marks if not (lo < m["y"] < hi and x_lim[0] < m["x"] < x_lim[1])]
    if bad:
        raise ValueError("marks outside the axes: %r" % bad[:3])
    centered = {s["group"]: float(s["mean"]) for s in summary}
    return {"marks": marks, "x_lim": x_lim, "y_lim": [lo, hi], "centers": centered}


def choose_font(label_text, weights, requested=None):
    """Pick a real installed font for the label script.

    ASCII-only labels use DejaVu Sans (regular face exists) so a bold-only CJK
    font never silently replaces the requested normal weight. CJK labels prefer
    a CJK family that provides a normal weight before falling back.
    """
    if requested and requested in weights:
        return requested
    cjk = any(ord(ch) > 0x2E7F for ch in label_text)
    if not cjk:
        for name in ("DejaVu Sans", "Arial", "Liberation Sans"):
            if name in weights:
                return name
        return next(iter(sorted(weights)), None)
    for name in CJK_FONTS:
        if name in weights and (400 in weights[name] or "normal" in weights[name]):
            return name
    for name in CJK_FONTS:
        if name in weights:
            return name
    return "DejaVu Sans" if "DejaVu Sans" in weights else next(iter(sorted(weights)), None)


def render(png_path, pdf_path, summary, *, y_label, groups_label="Group",
           error_def="sd", title=None, width_mm=150.0, height_mm=95.0, dpi=300,
           palette=None, validate=True, axes_rect=None, font=None, y_ticks=None):
    """Draw the figure; return a manifest with every drawn mark in data units."""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib import font_manager
    from matplotlib.lines import Line2D
    from matplotlib.ticker import FuncFormatter, MaxNLocator

    pre = plan_render(summary, error_def) if validate else None
    weights = {}
    for f in font_manager.fontManager.ttflist:
        weights.setdefault(f.name, set()).add(f.weight)
    label_text = " ".join([y_label, groups_label, title or ""]
                          + [str(s["group"]) for s in summary])
    chosen = choose_font(label_text, weights, requested=font)
    plt.rcParams["font.family"] = "sans-serif"
    plt.rcParams["font.sans-serif"] = ([chosen] if chosen else []) + ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["pdf.fonttype"] = 42
    plt.rcParams["svg.hashsalt"] = "figkit"
    plt.rcParams["ps.fonttype"] = 42
    rect = list(axes_rect or AXES_RECT)

    groups = [s["group"] for s in summary]
    k = len(groups)
    pal = palette or PALETTE
    fig = plt.figure(figsize=(width_mm / 25.4, height_mm / 25.4), dpi=dpi)
    ax = fig.add_axes(rect)
    marks = []
    for ix, s in enumerate(summary):
        style = pal[ix % len(pal)]
        cx = ix + 1
        for off, v in zip(jitter(len(s["values"])), s["values"]):
            ax.scatter([cx + off], [v], s=26, marker=style["marker"], facecolor=style["face"],
                       edgecolor=style["edge"], linewidths=0.9, zorder=3)
            marks.append({"group": s["group"], "kind": "point", "x": cx + off, "y": float(v)})
        err = s.get("err")
        if len(s["values"]) < 2 or error_def == "none":
            err = None
        if err is not None:
            err = abs(float(err))
            ax.errorbar([cx], [s["mean"]], yerr=[err], fmt="none",
                        ecolor=style["edge"], elinewidth=1.6, capsize=5, capthick=1.6, zorder=5)
            marks.append({"group": s["group"], "kind": "error_low", "x": cx, "y": s["mean"] - err})
            marks.append({"group": s["group"], "kind": "error_high", "x": cx, "y": s["mean"] + err})
        ax.scatter([cx], [s["mean"]], s=74, marker="D", facecolor=MEAN_COLOR,
                   edgecolor="#ffffff", linewidths=0.9, zorder=6)
        marks.append({"group": s["group"], "kind": "mean", "x": cx, "y": float(s["mean"])})

    symbol_handles = [Line2D([0], [0], marker="o", linestyle="none",
                             markerfacecolor="#9aa4b2", markeredgecolor="#1f2937",
                             markersize=6, label="observation"),
                      Line2D([0], [0], marker="D", linestyle="none",
                             markerfacecolor=MEAN_COLOR, markeredgecolor=MEAN_COLOR,
                             markersize=6.5, label="mean")]
    if any(s.get("err") is not None and len(s["values"]) >= 2 for s in summary if error_def != "none"):
        symbol_handles.append(Line2D([0], [0], color=MEAN_COLOR, linewidth=1.6,
                                     label={"sd": "\u00b1 1 sample SD",
                                            "sem": "\u00b1 1 SEM"}.get(error_def, "error")))
    x_lim = [X_PAD, k + 1 - X_PAD]
    ax.set_xlim(*x_lim)
    ax.set_xticks(range(1, k + 1))
    tick_labels = [wrap_tick_label(s["group"], s["n"]) for s in summary]
    tick_lines = max(l.count("\n") + 1 for l in tick_labels)
    if tick_lines > 2:  # wrapped long group names need a taller bottom margin
        grow = min(0.10, 0.035 * (tick_lines - 2))
        rect[1] += grow
        rect[3] -= grow
    ax.set_xticklabels(tick_labels, fontsize=tick_fontsize(groups))
    ax.set_position(rect)
    ax.set_xlabel(groups_label, fontsize=10.5)
    vals = [m["y"] for m in marks if m["kind"] in ("point", "error_low", "error_high")]
    lo, hi = axis_limits(vals, [0.0] * len(vals))
    ax.set_ylim(lo, hi)
    if y_ticks:
        ax.set_yticks([float(t) for t in y_ticks])
    else:
        ax.yaxis.set_major_locator(MaxNLocator(nbins=6, min_n_ticks=4))
    ax.yaxis.set_major_formatter(FuncFormatter(lambda v, pos: "%g" % v))
    ax.set_ylabel(y_label, fontsize=10.5)
    if title:
        ax.set_title(title, fontsize=10)
    ax.grid(axis="y", color="#d9dde3", linewidth=0.6, zorder=0)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)

    legend = _place_legend(fig, ax, symbol_handles)
    rect = [float(v) for v in ax.get_position().bounds]
    fig.savefig(png_path, dpi=dpi, facecolor="white")
    fig.savefig(pdf_path, facecolor="white",
                metadata={"CreationDate": None, "ModDate": None})
    plt.close(fig)
    if pre is not None and pre["marks"] != marks:
        raise ValueError("manifest differs from the pre-flight plan")
    return {"font": chosen, "dpi": dpi, "width_mm": width_mm, "height_mm": height_mm,
            "axes_rect": rect, "x_lim": x_lim, "y_lim": [lo, hi],
            "marks": marks, "legend": legend,
            "face_luminance": [{"group": s["group"], "marker": pal[i % len(pal)]["marker"],
                                "luma_0_255": luma(pal[i % len(pal)]["face"])}
                               for i, s in enumerate(summary)]}
