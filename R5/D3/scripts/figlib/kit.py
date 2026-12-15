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
"""
from __future__ import annotations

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


# ---------------------------------------------------------------- statistics
def sample_mean(values):
    return sum(values) / len(values)


def sample_sd(values):
    """Sample standard deviation (ddof=1); None for n < 2."""
    n = len(values)
    if n < 2:
        return None
    m = sample_mean(values)
    return math.sqrt(sum((v - m) ** 2 for v in values) / (n - 1))


def sample_sem(values):
    sd = sample_sd(values)
    return None if sd is None else sd / math.sqrt(len(values))


def error_length(values, error="sd"):
    if error == "sd":
        return sample_sd(values)
    if error == "sem":
        return sample_sem(values)
    if error == "none":
        return None
    raise ValueError("unknown error definition: %r (use sd | sem | none)" % (error,))


def group_summary(kept, error="sd", group_order=None):
    """kept: list of dict(group, value). First-appearance order unless given."""
    order, vals = [], {}
    for k in kept:
        if k["group"] not in vals:
            order.append(k["group"])
            vals[k["group"]] = []
        vals[k["group"]].append(float(k["value"]))
    if group_order:
        seen = set(group_order)
        order = [g for g in group_order if g in vals] + [g for g in order if g not in seen]
    out = []
    for g in order:
        v = vals[g]
        out.append({"group": g, "n": len(v), "mean": sample_mean(v),
                    "sd": sample_sd(v), "sem": sample_sem(v),
                    "err": error_length(v, error), "values": v, "err_def": error})
    return out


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
                             markersize=6, label="single specimen")]
    if any(s.get("err") is not None and len(s["values"]) >= 2 for s in summary if error_def != "none"):
        symbol_handles.append(Line2D([0], [0], marker="D", linestyle="none",
                                     markerfacecolor=MEAN_COLOR, markeredgecolor=MEAN_COLOR,
                                     markersize=6.5, label="mean"))
        symbol_handles.append(Line2D([0], [0], color=MEAN_COLOR, linewidth=1.6,
                                     label={"sd": "\u00b1 1 sample SD",
                                            "sem": "\u00b1 1 SEM"}.get(error_def, "error")))
    group_handles = []
    for ix, s in enumerate(summary):
        style = pal[ix % len(pal)]
        group_handles.append(Line2D([0], [0], marker=style["marker"], linestyle="none",
                                    markerfacecolor=style["face"], markeredgecolor=style["edge"],
                                    markeredgewidth=0.9, markersize=6.5,
                                    label="%s (n=%d)" % (s["group"], len(s["values"]))))
    x_lim = [X_PAD, k + 1 - X_PAD]
    ax.set_xlim(*x_lim)
    ax.set_xticks(range(1, k + 1))
    ax.set_xticklabels(groups, fontsize=10)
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

    if len(symbol_handles)==1:
        symbol_handles.append(Line2D([0],[0],marker="D",linestyle="none",color=MEAN_COLOR,label="mean"))
    symbol_handles[0].set_label("observation")
    leg=ax.legend(handles=group_handles+symbol_handles, title=groups_label, loc="upper left",
                  bbox_to_anchor=(1.02,1),frameon=False,fontsize=8.5,handlelength=1.4,
                  title_fontsize=9,handletextpad=.35,borderaxespad=0,labelspacing=.55)
    fig.canvas.draw()
    bounds=leg.get_window_extent(fig.canvas.get_renderer())
    if bounds.x1>fig.bbox.width-3 or bounds.y0<3:
        raise ValueError("legend exceeds canvas; increase width_mm/height_mm or shorten labels")
    fig.savefig(png_path, dpi=dpi, facecolor="white")
    fig.savefig(pdf_path, facecolor="white")
    plt.close(fig)
    if pre is not None and pre["marks"] != marks:
        raise ValueError("manifest differs from the pre-flight plan")
    return {"font": chosen, "dpi": dpi, "width_mm": width_mm, "height_mm": height_mm,
            "axes_rect": rect, "x_lim": x_lim, "y_lim": [lo, hi],
            "marks": marks,
            "face_luminance": [{"group": s["group"], "marker": pal[i % len(pal)]["marker"],
                                "luma_0_255": luma(pal[i % len(pal)]["face"])}
                               for i, s in enumerate(summary)]}