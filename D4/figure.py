"""Produce traceable group or scatter plots and inspect what was drawn."""
import argparse
import math
import statistics
import warnings
from pathlib import Path

import matplotlib as mpl
mpl.use("Agg")
from matplotlib import pyplot as plt
from matplotlib import font_manager
from matplotlib.ft2font import FT2Font
import numpy as np
import PIL
from PIL import Image
from cohort import collect, prepare, write_csv, write_json, sha

COLORS=["#006A85","#A33B09","#5F4690","#007356","#82436F","#384454"]
SHAPES=["o","^","s","D","v","P"]


def font_for(texts, requested=None):
    codes={ord(c) for c in "".join(texts) if not c.isspace()}
    candidates=[requested] if requested else ["DejaVu Sans","Noto Sans CJK SC","Microsoft YaHei",
                                             "SimHei","WenQuanYi Zen Hei","Source Han Sans SC"]
    available={x.name for x in font_manager.fontManager.ttflist}
    for family in candidates:
        if family in available:
            path=font_manager.findfont(font_manager.FontProperties(family=family))
            if codes<=FT2Font(path).get_charmap().keys():
                return family
    raise ValueError("No font covers the labels. Check installed families or use authorized translations.")


def check_png(path,width,height,dpi):
    with Image.open(path) as im:
        im.load()
        measured=im.info.get("dpi")
        expected=[width*dpi/25.4,height*dpi/25.4]
        if (im.format!="PNG" or not measured or max(abs(v-dpi) for v in measured)>.1 or
                max(abs(a-b) for a,b in zip(expected,im.size))>1.01):
            raise ValueError("Reopen failed, check PNG DPI and pixels")
        return dict(format=im.format,pixels=im.size,mode=im.mode,dpi=measured,
                    actual_mm=[s*25.4/d for s,d in zip(im.size,measured)],sha256=sha(path))


def check_pdf(path,width,height):
    if not path.read_bytes().startswith(b"%PDF-"):
        raise ValueError("Invalid PDF header")
    report={"sha256":sha(path),"rendered":False}
    try:
        try:
            import pymupdf as fitz
        except ImportError:
            import fitz
        if not hasattr(fitz,"open"):
            return report
    except ImportError:
        return report
    with fitz.open(path) as doc:
        page=doc[0]
        mm=[s*25.4/72 for s in (page.rect.width,page.rect.height)]
        if len(doc)!=1 or max(abs(a-b) for a,b in zip(mm,[width,height]))>.02:
            raise ValueError("PDF page dimensions mismatch")
        page.get_pixmap(matrix=fitz.Matrix(1.5,1.5)).save(str(path.with_name("preview.png")))
        fonts=[]
        for f in page.get_fonts(full=True):
            fonts.append(dict(name=f[3],embedded_bytes=len(doc.extract_font(f[0])[-1])))
        report.update(rendered=True,actual_mm=mm,fonts=fonts,images=len(page.get_images()),
                      drawing_objects=len(page.get_drawings()))
    return report


def narrate(cfg,groups,meta,mode,interval):
    desc=[f"{cfg.get('ylabel',cfg['y'])} ({cfg['unit']})."]
    if mode=="group":
        desc.append("Left points are individual observations, offset horizontally within each category. "
                    "Right diamonds mark arithmetic means.")
        if interval!="none":
            how="sample standard deviation" if interval=="sd" else "standard error of the mean"
            desc.append(f"Whiskers show ±1 {how}, omitted for n=1.")
    else:
        desc.append(f"Each marker is one observed pair with {cfg.get('xlabel',cfg['x'])} "
                    f"({cfg['xunit']}). Coincident values may overlap.")
    desc.append("Sample sizes by plotted series: "+", ".join(f"{k} (n={len(v)})" for k,v in groups.items())+".")
    desc.append(f"Excluded {meta['excluded_n']} of {meta['input_n']} input records. "
                "See audit.json for rules and source records. All axes linear. No significance test shown.")
    return " ".join(desc)+"\n"


def draw(groups,cfg,meta,out):
    mode=cfg["kind"]
    if mode not in ("group","scatter") or len(groups)>6:
        raise ValueError("Use group or scatter with <=6 series, otherwise facet explicitly")
    y=cfg["y"]
    interval=cfg.get("interval","sd") if mode=="group" else "none"
    if interval not in ("sd","se","none"):
        raise ValueError("Choose sd, se or none. Supply explicit code for confidence intervals.")
    width,height=map(float,cfg.get("mm",[154,96]))
    dpi=int(cfg.get("dpi",400))
    if not (40<=width<=500 and 40<=height<=500 and 72<=dpi<=1200 and width*height*(dpi/25.4)**2<=65000000):
        raise ValueError("Review requested export dimensions")
    yl=f"{cfg.get('ylabel',y)} ({cfg['unit']})"
    xl=cfg.get("xlabel",cfg.get("group",""))
    if mode=="scatter":
        xl=f"{cfg.get('xlabel',cfg['x'])} ({cfg['xunit']})"
    labels=[xl,yl,*groups]
    font=font_for(labels,cfg.get("font"))
    style={"font.family":font,"font.size":9,"axes.labelsize":10,"axes.edgecolor":"#536575",
           "axes.linewidth":.8,"axes.spines.right":False,"axes.spines.top":False,
           "xtick.color":"#273749","ytick.color":"#273749","axes.labelcolor":"#192D40",
           "axes.labelpad":7,"pdf.fonttype":42,"savefig.bbox":None}
    marks=[]
    coords=[]
    checks=[]
    flags={}
    with mpl.rc_context(style), warnings.catch_warnings():
        warnings.filterwarnings("error",message="Glyph .*missing.*")
        warnings.filterwarnings("error",message=".*constrained_layout not applied.*")
        fig,ax=plt.subplots(figsize=(width/25.4,height/25.4),dpi=dpi,layout="constrained")
        try:
            ax.set_axisbelow(True)
            ax.grid(axis="y",color="#DDE4EB",lw=.65)
            for i,(label,rows) in enumerate(groups.items()):
                a=np.asarray([r[y] for r in rows])
                n=len(a)
                idx=i if mode=="scatter" else 0
                c=COLORS[idx]
                q1,q3=np.quantile(a,[.25,.75])
                flags[label]=[r["_record"] for r in rows if
                              not q1-1.5*(q3-q1)<=r[y]<=q3+1.5*(q3-q1)]
                if mode=="group":
                    # Keep measurements and summaries horizontally separated.
                    x=i-.16+(np.arange(n)*.61803398875%1-.5)*.22 if n>6 else np.linspace(i-.27,i-.05,n) if n>1 else np.array([i-.16])
                else:
                    x=np.array([r[cfg["x"]] for r in rows])
                artist=ax.scatter(x,a,s=20 if n<75 else 10,marker=SHAPES[idx],facecolor="white",
                                  linewidths=.9,edgecolor=c,label=f"{label}  (n={n})",zorder=3)
                observed=np.asarray(artist.get_offsets(),float)
                np.testing.assert_allclose(observed,np.column_stack([x,a]),rtol=1e-12,atol=1e-12)
                coords.extend(dict(group=label,record=r["_record"],plot_x=xy[0],plot_y=xy[1],
                                   color=c,marker=SHAPES[idx]) for r,xy in zip(rows,observed))
                if mode=="scatter":
                    continue
                mean=float(np.mean(a))
                sd=float(np.std(a,ddof=1)) if n>=2 else None
                err=None if sd is None or interval=="none" else sd/(math.sqrt(n) if interval=="se" else 1)
                px=i+.16
                line,_,bars=ax.errorbar(px,mean,yerr=err,color="#162C45",fmt="D",ms=5,lw=1.25,capsize=4,zorder=4)
                np.testing.assert_allclose(np.asarray(line.get_ydata(),float),[statistics.mean(a.tolist())],rtol=1e-10,atol=1e-10)
                if err is not None:
                    check_err=statistics.stdev(a.tolist())/(math.sqrt(n) if interval=="se" else 1)
                    np.testing.assert_allclose(bars[0].get_segments()[0],[[px,mean-check_err],[px,mean+check_err]],
                                               rtol=1e-10,atol=1e-10)
                marks.append(dict(group=label,n=n,mean=mean,sample_sd=sd,interval=interval,
                                  low=mean-err if err is not None else None,high=mean+err if err is not None else None,
                                  source_records=" ".join(str(r["_record"]) for r in rows)))
            ax.set(xlabel=xl,ylabel=yl)
            ax.margins(x=.065,y=.13)
            if mode=="group":
                ax.set_xticks(range(len(groups)),[f"{k}\n(n={len(v)})" for k,v in groups.items()])
                ax.set_xlim(-.57,len(groups)-.43)
                error_text={"sd":"Mean ± SD","se":"Mean ± SE","none":"Mean"}[interval]
                from matplotlib.lines import Line2D
                entries=[Line2D([],[],marker="o",color=COLORS[0],markerfacecolor="white",ls="",label="Observations"),
                         Line2D([],[],marker="D",color="#162C45",ls="",label=error_text)]
                ax.legend(handles=entries,frameon=False,ncol=2,loc="lower center",bbox_to_anchor=(.5,1),fontsize=8)
            elif len(groups)>1 or cfg.get("group"):
                ax.legend(frameon=False,ncol=min(len(groups),3),loc="lower center",bbox_to_anchor=(.5,1),fontsize=8)
            fig.canvas.draw()
            renderer=fig.canvas.get_renderer()
            boxes=[t.get_window_extent(renderer) for t in ax.get_xticklabels() if t.get_visible()]
            if any(a.overlaps(b) for a,b in zip(boxes,boxes[1:])):
                raise ValueError("Overlapping x labels. Increase width, wrap labels or facet.")
            extent=fig.get_tightbbox(renderer)
            if extent.xmin<-.01 or extent.ymin<-.01 or extent.xmax>width/25.4+.01 or extent.ymax>height/25.4+.01:
                raise ValueError("Labels beyond canvas. Increase dimensions or shorten verified labels.")
            checks.extend(["data offsets","x tick overlap","canvas extent"])
            if mode=="group":
                checks.append("means and applicable error endpoints")
            fig.savefig(out/"figure.png",dpi=dpi,facecolor="white")
            fig.savefig(out/"figure.pdf",facecolor="white",metadata={"CreationDate":None})
            info=dict(style=mode,axis={"x":xl,"y":yl,"xlim":ax.get_xlim(),"ylim":ax.get_ylim()},
                      inspected=checks,records=len(coords),IQR_y_flags_retained=flags,
                      font=font,requested_mm=[width,height],requested_dpi=dpi,
                      matplotlib=mpl.__version__,numpy=np.__version__,pillow=PIL.__version__,
                      source_sha256=meta["sha256"],randomness="none")
        finally:
            plt.close(fig)
    write_csv(out/"marks.csv",marks or coords)
    write_csv(out/"points.csv",coords)
    (out/"caption.md").write_text(narrate(cfg,groups,meta,mode,interval),encoding="utf8")
    info["png"]=check_png(out/"figure.png",width,height,dpi)
    info["pdf"]=check_pdf(out/"figure.pdf",width,height)
    write_json(out/"export.json",info)
    return info


def run(source,plan,out):
    cfg=prepare(source,plan,out,__file__)
    cols=[cfg["y"]]+([cfg["x"]] if cfg["kind"]=="scatter" else [])
    groups,meta=collect(source,cfg,cols,out)
    info=draw(groups,cfg,meta,out)
    print("Checked",info["records"],"points.",info["png"]["pixels"],"px. PDF rendered:",info["pdf"]["rendered"])


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    for arg in ("source","plan","out"):
        parser.add_argument(arg,type=Path)
    run(**vars(parser.parse_args()))
