"""Measure the saved file independently. No input requirements are used here."""
import hashlib
import io
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from PIL import Image, ImageChops, ImageOps


def gs_executable():
    return next((shutil.which(k) for k in ("gs", "gswin64c", "gswin32c", "mgs") if shutil.which(k)), None)


def gs(args):
    exe = gs_executable()
    if not exe:
        raise RuntimeError("Ghostscript unavailable")
    subprocess.run([exe, "-dSAFER", "-dBATCH", "-dNOPAUSE", "-q", *args], check=True, timeout=90)


def pixel_audit(img):
    rgb = img.convert("RGB")
    if "A" in img.getbands():
        rgb = Image.new("RGB", img.size, "white")
        rgb.paste(img.convert("RGB"), mask=img.getchannel("A"))
    # Compare with actual corner, including dark or non-white paper.
    diff = ImageChops.difference(rgb, Image.new("RGB", img.size, rgb.getpixel((0, 0))))
    mask = ImageChops.lighter(ImageChops.lighter(*diff.split()[:2]), diff.getchannel(2))
    box = mask.point(lambda x: 255 if x > 12 else 0).getbbox()
    edge = [box[0],box[1],img.width-box[2],img.height-box[3]] if box else [0]*4
    return dict(nonblank=bool(box), ink_bbox_px=box, min_edge_clearance_px=min(edge),
                no_clipping=min(edge)>0, preview_size_px=img.size)


def tiff(path):
    with Image.open(path) as im:
        im.load()
        tag=im.tag_v2
        dx,dy = [float(tag[t]) for t in (282,283)]
        if tag.get(296)==3:
            dx,dy=dx*2.54,dy*2.54
        if tag.get(296) not in (2,3):
            raise ValueError("TIFF resolution unit absent or ambiguous")
        code = tag.get(259)
        return dict(format=im.format, width_px=im.width, height_px=im.height,
                    width_mm=im.width*25.4/dx, height_mm=im.height*25.4/dy,
                    dpi=min(dx,dy), min_dpi=min(dx,dy), dpi_xy=[dx,dy],
                    color_mode=im.mode, compression={1:"raw",5:"lzw",7:"jpeg",8:"deflate",
                    32946:"deflate",32773:"packbits"}.get(code,str(code)),
                    compression_tag=code, transparent="A" in im.getbands() and im.getchannel("A").getextrema()[0]<255,
                    readable=True, vector=False, **pixel_audit(im))


def pdf(path):
    try:
        import pymupdf as fitz
    except ImportError:
        import fitz
    with fitz.open(str(path)) as doc:
        page=doc[0]
        pix=page.get_pixmap(dpi=180,alpha=False)
        info = pixel_audit(Image.frombytes("RGB",(pix.width,pix.height),pix.samples))
        drawings=page.get_drawings()
        widths=[x["width"] for x in drawings if x.get("type") in ("s","fs") and x.get("width") is not None]
        fonts=page.get_fonts(full=True)
        embedded=[]
        for font in fonts:
            if font[2]=="Type3":
                embedded.append("/CharProcs" in doc.xref_object(font[0]))
            else:
                embedded.append(bool(doc.extract_font(font[0])[-1]))
        spans=[s for block in page.get_text("dict",flags=0)["blocks"] for line in block.get("lines",[]) for s in line["spans"]]
        text="".join(s["text"] for s in spans)
        images=page.get_image_info()
        dpis=[min(im["width"]*72/rect.width,im["height"]*72/rect.height) for im in images
              if (rect:=fitz.Rect(im["bbox"])).width>0 and rect.height>0]
        modes=set()
        for x in drawings:
            for c in [x.get("color"), x.get("fill")]:
                if c:
                    modes.add({1:"L",3:"RGB",4:"CMYK"}.get(len(c),"other"))
        for im in images:
            modes.add({1:"L",3:"RGB",4:"CMYK"}.get(im.get("colorspace"),"other"))
        # MuPDF converts some vector colors into RGB. Use page operators for CMYK.
        stream=page.read_contents()
        if re.search(rb"[\d.] (?:K|k)\b",stream) and not re.search(rb"[\d.] (?:RG|rg)\b",stream):
            if all(im.get("colorspace") in (1,4) for im in images):
                modes={"CMYK"}
        transparent=any(x.get(name,1) is not None and x.get(name,1)<.9999
                        for x in drawings for name in ("fill_opacity","stroke_opacity"))
        transparent |= any(x[1] for x in page.get_images())
        transparent |= any(s.get("alpha",255)<255 for s in spans)
        wp,hp=page.rect.width,page.rect.height
        return dict(format="PDF", readable=doc.is_pdf and len(doc)==1,
                    width_mm=wp*25.4/72, height_mm=hp*25.4/72,
                    vector=bool(drawings or spans), drawing_count=len(drawings), image_count=len(images),
                    effective_image_dpi=dpis, min_image_dpi=min(dpis,default=None),
                    min_dpi=min(dpis,default=None), dpi=min(dpis,default=None),
                    min_line_width_pt=min(widths,default=None), fonts_embedded=all(embedded) if fonts else None,
                    font_family=sorted(set(f[3].split("+")[-1] for f in fonts)),
                    font_types=sorted(set(f[2] for f in fonts)), no_type3=all(f[2]!="Type3" for f in fonts),
                    min_font_size_pt=min((s["size"] for s in spans),default=None), text_runs=len(spans),
                    replacement_characters=text.count("\ufffd"), transparent=bool(transparent),
                    color_mode=next(iter(modes)) if len(modes)==1 else sorted(modes), **info)


def eps(path):
    src=path.read_bytes().decode("latin-1").replace("\r\n","\n")
    if not src.startswith("%!PS-Adobe") or "EPSF" not in src[:80]:
        raise ValueError("Missing EPS header")
    match=re.search(r"%%HiResBoundingBox:\s+([-+.\d ]+)",src) or re.search(r"%%BoundingBox:\s+([-+.\d ]+)",src)
    a,b,c,d=map(float,match[1].split())
    widths=[float(s) for s in re.findall(r"^([\d.]+) setlinewidth\b", src, re.M)]
    font_types=re.findall(r"/FontType\s+(\d+)",src)
    font_names=re.findall(r"/FontName\s+/([^\s]+)",src)
    font_sizes=re.findall(r"/\S+\s+([\d.]+)\s+selectfont\b",src)
    info=dict(format="EPS", width_mm=(c-a)*25.4/72, height_mm=(d-b)*25.4/72,
              min_line_width_pt=min(widths,default=None), min_font_size_pt=min(map(float,font_sizes),default=None),
              fonts_embedded=bool(font_types and ("sfnts" in src or "/CharProcs" in src)),
              font_types=font_types, font_family=sorted(set(font_names)), no_type3="3" not in font_types,
              vector=bool(re.search(r"^(?:stroke|fill|[.\d -]+ [ml])$",src,re.M)),
              color_mode="CMYK" if "setcmykcolor" in src else "RGB" if "setrgbcolor" in src else "L",
              image_count=len(re.findall(r"\b(?:colorimage|image)\b",src)), transparent=False, readable=False)
    with tempfile.TemporaryDirectory() as tmp:
        target=Path(tmp)/"page.png"
        try:
            gs(["-dEPSCrop","-sDEVICE=png16m","-r180","-dTextAlphaBits=4","-dGraphicsAlphaBits=4",
                "-sOutputFile="+str(target),str(path.resolve())])
            with Image.open(target) as img:
                info.update(pixel_audit(img))
            info.update(readable=True, renderer="Ghostscript")
            # A distiller prolog can contain unused color/font definitions.
            # Measure painted content via a second GS pass instead of treating
            # operator names in that prolog as page marks.
            if "eps2write" in src[:500]:
                for key in ("vector","min_line_width_pt","min_font_size_pt","fonts_embedded",
                            "font_family","font_types","no_type3","color_mode","image_count"):
                    info[key]=None
                proxy=Path(tmp)/"roundtrip.pdf"
                gs(["-dEPSCrop", "-sDEVICE=pdfwrite", "-dEmbedAllFonts=true",
                    "-sOutputFile="+str(proxy),str(path.resolve())])
                indirect=pdf(proxy)
                for key in ("vector","min_line_width_pt","min_font_size_pt","color_mode","image_count",
                            "min_image_dpi","effective_image_dpi"):
                    info[key]=indirect.get(key)
                info["eps_analysis"]="Geometry and color from a GS PDF round-trip. Original font embedding not certified."
                info["roundtrip_fonts"]=indirect["font_family"]
        except (OSError,RuntimeError,subprocess.SubprocessError) as e:
            info["render_error"]=str(e)
    return info


def measure(path):
    n=path.stat().st_size
    first=path.read_bytes()[:8]
    if first.startswith(b"%PDF-"):
        info=pdf(path)
    elif first.startswith(b"%!PS"):
        info=eps(path)
    else:
        info=tiff(path)
    info.update(file_name=path.name, sha256=hashlib.sha256(path.read_bytes()).hexdigest(),
                max_file_size_mb=n/1e6, max_file_size_bytes=n, max_file_size_kb=n/1e3)
    return info
