"""Usage: python export_artwork.py requirements.json plot.py output_directory"""
import io
import json
import math
import os
import runpy
import sys
import tempfile
import warnings
from pathlib import Path

import matplotlib as mpl
mpl.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.font_manager import FontProperties, findfont
from matplotlib.ft2font import FT2Font
import numpy as np
from PIL import Image

from contract import parse, preflight, write_result
from inspect_artwork import measure, gs


def font_for(text, preferred):
    prop = text.get_fontproperties().copy()
    if preferred:
        prop.set_family(preferred)
    needed={ord(ch) for ch in text.get_text() if ord(ch)>127}
    if not needed:
        return prop
    for family in [prop.get_family(), "Noto Sans CJK SC","Source Han Sans SC","Microsoft YaHei",
                   "SimHei","WenQuanYi Zen Hei","DejaVu Sans"]:
        item = prop.copy()
        item.set_family(family)
        try:
            if needed <= FT2Font(findfont(item, fallback_to_default=False)).get_charmap().keys():
                return item
        except (ValueError,RuntimeError):
            continue
    return prop


def audit_layout(fig):
    fig.canvas.draw()
    renderer=fig.canvas.get_renderer()
    inactive=set()
    for ax in fig.axes:
        for axis in (ax.xaxis,ax.yaxis):
            lo,hi=sorted(axis.get_view_interval())
            for tick in axis.get_major_ticks()+axis.get_minor_ticks():
                if not lo-1e-10<=tick.get_loc()<=hi+1e-10:
                    inactive.update([tick.label1,tick.label2])
    boxes=[]
    for t in fig.findobj(mpl.text.Text):
        if t in inactive or not t.get_visible() or not t.get_text().strip():
            continue
        if t.axes is not None and not t.axes.get_visible():
            continue
        b=t.get_window_extent(renderer)
        if b.width>0 and b.height>0:
            if t.get_clip_on() and t.get_clip_box() is not None and not t.get_clip_box().overlaps(b):
                continue
            boxes.append((t.get_text(), b))
    outside=[t for t,b in boxes if b.x0<0 or b.y0<0 or b.x1>fig.bbox.width or b.y1>fig.bbox.height]
    overlaps=[[n,m] for j,(n,b) in enumerate(boxes) for m,c in boxes[j+1:] if b.overlaps(c) and n!=m]
    return dict(labels=len(boxes), outside=outside[:20], possible_overlaps=overlaps[:20])


def prepare(path, req):
    sys.path.insert(0, str(path.resolve().parent))
    try:
        fig=runpy.run_path(str(path.resolve()),run_name="artwork_source")["make_figure"]()
    finally:
        sys.path.pop(0)
    if not isinstance(fig, mpl.figure.Figure):
        raise TypeError("make_figure() must return a matplotlib Figure")
    dpi=float(req.get("dpi",max(req.get("min_dpi",0),300)))
    if dpi<=0:
        raise ValueError("DPI must be positive")
    old=fig.get_size_inches()
    w=req.get("width_mm",req.get("width_px",0)*25.4/dpi)/25.4
    h=req.get("height_mm",req.get("height_px",0)*25.4/dpi)/25.4
    w=w or (h*old[0]/old[1] if h else old[0])
    h=h or w*old[1]/old[0]
    if req["format"]=="TIFF":
        w,h=(round(w*dpi)+1e-5)/dpi,(round(h*dpi)+1e-5)/dpi
    if min(w,h)<=0:
        raise ValueError("Invalid page size")
    fig.set_size_inches(w,h,forward=True)
    fig.set_dpi(min(dpi,180))
    FigureCanvasAgg(fig)
    fig.canvas.draw()
    floor=req.get("min_line_width_pt",0)
    for a in fig.findobj():
        if isinstance(a,mpl.text.Text):
            props=font_for(a,req.get("font_family"))
            props.set_size(max(props.get_size_in_points(),req.get("min_font_size_pt",0)))
            a.set_fontproperties(props)
        if floor and hasattr(a,"get_linewidth") and hasattr(a,"set_linewidth"):
            widths=np.asarray(a.get_linewidth())
            if not widths.size:
                continue
            if widths.ndim==0:
                if 0<float(widths)<floor:
                    a.set_linewidth(floor)
            else:
                a.set_linewidth(np.where((widths>0)&(widths<floor),floor,widths))
        if floor and isinstance(a,mpl.lines.Line2D) and 0<a.get_markeredgewidth()<floor:
            a.set_markeredgewidth(floor)
    layout=audit_layout(fig)
    if layout["outside"] or layout["possible_overlaps"] or any(abs(x-y)>.01 for x,y in zip(old,[w,h])):
        if fig.get_layout_engine() is None and all(hasattr(ax,"get_subplotspec") and ax.get_subplotspec() is not None for ax in fig.axes):
            fig.tight_layout(pad=.85)
        layout=audit_layout(fig)
    return fig,dpi,layout


def save(fig, req, path, dpi):
    fmt=req["format"]
    translucent=req.get("transparent",False) is True
    mpl.rcParams.update({"pdf.fonttype":42, "ps.fonttype":42, "pdf.use14corefonts":False,
                         "ps.useafm":False, "savefig.bbox":None, "pdf.compression":9})
    opts=dict(dpi=dpi, bbox_inches=None, transparent=translucent)
    if fmt=="TIFF":
        buf=io.BytesIO()
        fig.savefig(buf,format="png",**opts)
        buf.seek(0)
        with Image.open(buf) as rendered:
            mode=req.get("color_mode", "RGBA" if translucent else "RGB")
            if mode not in ("RGB","CMYK","L","RGBA"):
                raise ValueError("Unsupported TIFF mode "+str(mode))
            if mode!="RGBA":
                paper=Image.new("RGB", rendered.size, "white")
                paper.paste(rendered.convert("RGB"),mask=rendered.getchannel("A"))
                im=paper.convert(mode)
            else:
                im=rendered.convert(mode)
            codec=req.get("compression","lzw")
            im.save(path,format="TIFF",dpi=(dpi,dpi),compression={"deflate":"tiff_adobe_deflate","lzw":"tiff_lzw"}.get(codec,codec))
        return
    native={"PDF":"pdf","EPS":"eps"}[fmt]
    cmyk=req.get("color_mode")=="CMYK"
    flatten=fmt=="EPS" and any(a.get_alpha() is not None and np.any(np.asarray(a.get_alpha())<1)
                               for a in fig.findobj() if hasattr(a,"get_alpha") and a.get_visible())
    if cmyk or flatten:
        with tempfile.TemporaryDirectory() as tmp:
            src=Path(tmp)/"vector.pdf"
            fig.savefig(src,format="pdf",**opts)
            args=["-sDEVICE="+("eps2write" if fmt=="EPS" else "pdfwrite"),"-dEmbedAllFonts=true",
                  "-dSubsetFonts=true", "-r"+str(round(dpi))]
            if cmyk:
                args.extend(["-sColorConversionStrategy=CMYK","-sProcessColorModel=DeviceCMYK"])
            try:
                gs([*args,"-sOutputFile="+str(path.resolve()),str(src)])
                return
            except (OSError,RuntimeError) as e:
                warnings.warn(str(e))
    fig.savefig(path,format=native,**opts)


def main(spec, script, out):
    spec,script,out=Path(spec),Path(script),Path(out)
    out.mkdir(parents=True,exist_ok=True)
    cfg=json.loads(spec.read_text("utf-8-sig"))
    req,checks=parse(cfg)
    name=req["file_name"]
    if not name or any(c in name for c in ("/","\\",":")) or name in ("..","."):
        raise ValueError("file_name must be a basename within output directory")
    fmt=req["format"]
    if Path(name).suffix.lower() not in {"TIFF":(".tif",".tiff"), "PDF":(".pdf",), "EPS":(".eps",)}[fmt]:
        raise ValueError("Format and file_name extension conflict")
    path=out/name
    if path.is_symlink():
        raise ValueError("No output through links")
    with warnings.catch_warnings(record=True) as log:
        warnings.simplefilter("always")
        fig,dpi,layout=prepare(script,req)
        # Capture save-time glyph warnings after final font selection.
        log.clear()
        try:
            save(fig,req,path,dpi)
        finally:
            plt.close(fig)
    facts=measure(path)
    facts["export_warnings"]=list(dict.fromkeys(str(x.message) for x in log))[:20]
    facts["layout_diagnostic_agg"]=layout
    facts["no_missing_glyphs"]=not any("Glyph" in str(x.message) and "missing" in str(x.message) for x in log) and not facts.get("replacement_characters")
    facts["no_clipping"]=facts.get("no_clipping",False) and not layout["outside"]
    report=preflight(cfg,checks,facts)
    report["file_name"]=name
    report["limitations"]=["Edge clearance is a conservative raster test. Inspect labels, legends and formulae visually.",
        "Glyph flag uses renderer diagnostics plus PDF replacement characters. It does not certify all font substitutions.",
        "TIFF metadata DPI does not prove source bitmap detail. No external application compatibility is implied."]
    (out/"preflight.json").write_text(json.dumps(report,indent=2,ensure_ascii=False,allow_nan=False),encoding="utf8")
    case = spec.parent/"case.json"
    if not case.exists():
        case=Path("/input/case.json")
    write_result(out,case,{"artwork":name,"preflight":"preflight.json"},report["all_pass"])
    print(json.dumps(dict(file=name,all_pass=report["all_pass"],failed=[k for k,v in report["checks"].items() if not v["pass"]],
                          layout=layout),ensure_ascii=False))
    return report


if __name__=="__main__":
    main(*sys.argv[1:])
