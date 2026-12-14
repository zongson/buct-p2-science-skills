"""Precise, bounded label replacement in PNG figures. Execute probe before edit."""
import argparse
import csv
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import unicodedata
from functools import lru_cache
from statistics import median

from PIL import Image, ImageChops, ImageColor, ImageDraw, ImageFont


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text("utf-8-sig"))


def write(path,obj):
    path.parent.mkdir(parents=True,exist_ok=True)
    path.write_text(json.dumps(obj,indent=2,ensure_ascii=False),encoding="utf8")


def safe(folder,path):
    p=(folder/path).resolve()
    if Path(path).is_absolute() or folder.resolve() not in p.parents or ".." in Path(path).parts:
        raise ValueError("Expected local relative path: "+path)
    return p


def delta(first,second):
    diff=ImageChops.difference(first,second)
    channels=diff.split()
    mask=channels[0]
    for channel in channels[1:]:
        mask=ImageChops.lighter(mask,channel)
    return mask


def count(im):
    return im.width*im.height-im.histogram()[0]


def box_from(item, size):
    x,y,w,h=item["box"]
    if not all(isinstance(v,int) for v in (x,y,w,h)) or min(x,y)<0 or min(w,h)<1 or x+w>size[0] or y+h>size[1]:
        raise ValueError("Invalid pixel box [x, y, width, height] for "+str(item["id"]))
    return (x,y,x+w,y+h)


def color(spec):
    if isinstance(spec,str):
        return ImageColor.getcolor(spec,"RGBA")
    if len(spec)==3:
        return tuple(spec)+(255,)
    return tuple(spec)


def edge_color(im):
    w,h=im.size
    if min(w,h)<3:
        raise ValueError("Box too small for automatic background")
    edge=[im.getpixel((x,y)) for x in range(w) for y in (0,h-1)]
    edge.extend(im.getpixel((x,y)) for y in range(1,h-1) for x in (0,w-1))
    bg=tuple(int(median(c)) for c in zip(*edge))
    noise=sum(max(abs(a-b) for a,b in zip(p,bg))>14 for p in edge)
    if noise:
        raise ValueError("Non-uniform box edge. Refine box or specify a verified background, patch and/or mask.")
    return bg


def ink_color(im,bg):
    colors=im.getcolors(maxcolors=1000000)
    if not colors:
        raise ValueError("Provide a text color for this complex region")
    choices=[(n*max(abs(a-b) for a,b in zip(p,bg))**2,p)
             for n,p in colors if p[3]>100 and max(abs(a-b) for a,b in zip(p,bg))>38]
    if not choices:
        raise ValueError("No clear original ink. Check location or supply approved foreground color.")
    return max(choices)[1]


def font_paths():
    roots=[Path("/usr/share/fonts"),Path("/usr/local/share/fonts"),Path.home()/".fonts",
           Path("/System/Library/Fonts"),Path(os.environ.get("WINDIR","C:/Windows"))/"Fonts"]
    try:
        import matplotlib
        roots.append(Path(matplotlib.get_data_path())/"fonts/ttf")
    except ImportError:
        pass
    for d in roots:
        if d.is_dir():
            yield from (p for p in d.rglob("*") if p.suffix.lower() in (".ttf",".otf",".ttc",".otc"))


@lru_cache(maxsize=32)
def cmap(name,index):
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        return None
    try:
        with TTFont(name,fontNumber=index,lazy=True) as face:
            return frozenset(face.getBestCmap() or {})
    except Exception:
        return None


def supports(path,index,text):
    f=ImageFont.truetype(str(path),size=24,index=index)
    needed={ord(ch) for ch in text if not ch.isspace()}
    codes=cmap(str(path),index)
    if codes is not None:
        return "fontTools cmap" if needed<=codes else None
    # Missing-glyph probe if fontTools is unavailable. This is a heuristic.
    tofu=bytes(f.getmask("\U0010ffff"))
    if any(not bytes(f.getmask(chr(n))) or bytes(f.getmask(chr(n)))==tofu for n in needed):
        return None
    return "Pillow missing-glyph comparison"


@lru_cache(maxsize=1)
def font_list():
    return sorted(font_paths(),key=lambda p:str(p).lower())


def choose_font(options,src,text):
    given=options.get("font")
    if given:
        candidate=Path(given)
        paths=[candidate] if candidate.is_absolute() else [safe(src,given)]
        if not paths[0].is_file():
            paths=[p for p in font_list() if p.name.lower()==given.lower()]
    else:
        priority=["notosanscjk-regular.ttc","notosanssc-regular.otf","msyh.ttc","simhei.ttf","wqy-zenhei.ttc"] if re.search("[\u3400-\u9fff]",text) else []
        priority.extend(["dejavusans.ttf","arial.ttf","liberationsans-regular.ttf","notosans-regular.ttf"])
        paths=sorted(font_list(),key=lambda p:priority.index(p.name.lower()) if p.name.lower() in priority else 100)
        paths=[p for p in paths if p.name.lower() in priority or any(x in p.name.lower() for x in ("sans","cjk","hei","unicode"))]
    for path in paths:
        index=options.get("font_index")
        if index is None:
            index=2 if path.name.lower()=="notosanscjk-regular.ttc" and re.search("[\u3400-\u9fff]",text) else 0
        try:
            method=supports(path,index,text)
            if method:
                return path,index,method
        except (OSError,ValueError):
            continue
    raise ValueError("No verified font covering approved text. Check font name, index, CJK and technical symbols.")


def tokenize(line):
    # Keep Latin labels, numerals and adjacent scientific symbols together.
    raw=re.findall(r"\s+|[\u3400-\u9fff]|[^\s\u3400-\u9fff]+",line)
    parts=[]
    for part in raw:
        if parts and (part[0] in "，。；）】、？！,.；：:)]" or parts[-1][-1] in "（【(["):
            parts[-1]+=part
        else:
            parts.append(part)
    return parts


def block(text,font,w,max_lines):
    lines=[]
    for para in text.split("\n"):
        if not para:
            lines.append("")
            continue
        row=""
        for part in tokenize(para):
            attempt=row+part
            if not part.isspace() and row and font.getlength(attempt)>w:
                if not row.strip():
                    return None
                lines.append(row.rstrip())
                row=part
            else:
                row=attempt
        lines.append(row.rstrip())
    if len(lines)>max_lines:
        return None
    if "".join("".join(lines).split())!="".join(text.split()):
        raise ValueError("Line wrapping changed content")
    return "\n".join(lines)


def render_label(text,roi,options,src,fg):
    path,index,method=choose_font(options,src,text)
    angle=int(options.get("rotation",0))
    if angle not in (-90,0,90,180):
        raise ValueError("rotation must be 0, 90, -90 or 180")
    size=roi[::-1] if abs(angle)==90 else roi
    pad=int(options.get("padding",2))
    max_size=int(options.get("size",min(96,size[1]-pad*2)))
    minimum=int(options.get("min_size",10))
    max_lines=int(options.get("max_lines",3))
    align=options.get("align","center")
    if not (0<=pad and 1<=minimum<=max_size and align in ("left","center","right")):
        raise ValueError("Invalid size range, padding or alignment")
    usable_w=size[0]-2*pad
    canvas=Image.new("RGBA",size)
    draw=ImageDraw.Draw(canvas)
    for points in range(max_size,minimum-1,-1):
        font=ImageFont.truetype(str(path),size=points,index=index)
        lines=block(text,font,usable_w,max_lines)
        if not lines:
            continue
        kwargs=dict(font=font,align=align,spacing=int(options.get("spacing",max(2,round(points*.15)))))
        x0,y0,x1,y1=draw.multiline_textbbox((0,0),lines,**kwargs)
        width,height=x1-x0,y1-y0
        if width>usable_w or height>size[1]-2*pad:
            continue
        left={"left":pad,"center":(size[0]-width)//2,"right":size[0]-width-pad}[align]
        top=(size[1]-height)//2
        draw.multiline_text((left-x0,top-y0),lines,fill=fg,**kwargs)
        layer=canvas.rotate(angle,expand=True) if angle else canvas
        bbox=layer.getchannel("A").getbbox()
        if (not bbox or min(bbox[0],bbox[1],roi[0]-bbox[2],roi[1]-bbox[3])<pad):
            raise ValueError("Text touches boundary")
        return layer,dict(lines=lines.splitlines(),font_file=path.name,font_face=font.getname(),font_index=index,
                          font_size_px=points,coverage_test=method,ink_box_local_xyxy=bbox,rotation=angle,ink_rgba=fg)
    raise ValueError("Text does not fit within allowed size and box. Do not truncate.")


def patch_region(base,item,defaults,src,work):
    cfg={**defaults,**item}
    text=item["to"]
    if not isinstance(text,str) or (text and not text.strip()):
        raise ValueError("Use an empty string only for explicit deletion")
    mask=None
    if "mask" in item:
        with Image.open(safe(work,item["mask"])) as im:
            if im.size!=base.size:
                raise ValueError("Mask must match exact crop dimensions")
            mask=im.convert("L").point(lambda x:255 if x>=128 else 0)
    info={}
    if "patch" in item:
        path=safe(work,item["patch"])
        with Image.open(path) as im:
            if im.size!=base.size:
                raise ValueError("Clean patch must match the original crop exactly")
            plate=im.convert("RGBA")
        info["patch_sha256"]=sha(path)
        bg=plate.getpixel((0,0))
    else:
        bg=edge_color(base) if cfg.get("background","auto")=="auto" else color(cfg["background"])
        plate=Image.new("RGBA",base.size,bg)
        info["background_rgba"]=bg
    if text:
        fg=ink_color(base,bg) if cfg.get("color","auto")=="auto" else color(cfg["color"])
        label,details=render_label(text,base.size,cfg,src,fg)
        if mask and ImageChops.subtract(label.getchannel("A"),mask).getbbox():
            raise ValueError("Mask would cut text")
        plate=Image.alpha_composite(plate,label)
        info.update(details)
    if mask:
        plate=Image.composite(plate,base,mask)
    changed=count(delta(plate,base))
    if not changed and item.get("from")!=text:
        raise ValueError("No pixels changed. Inspect the target.")
    return plate,{"changed_pixels":changed,"operation":"replace" if text else "delete",**info}


def apply(src,dest,plan,work):
    src,dest=src.resolve(),dest.resolve()
    if src==dest or src in dest.parents or dest in src.parents:
        raise ValueError("Use separate source and destination trees")
    source=safe(src,plan["source"])
    figure=safe(dest,plan.get("figure","figure.png"))
    audit=safe(dest,plan.get("labels_check","labels_check.json"))
    if figure.suffix.lower()!=".png" or audit.suffix.lower()!=".json" or audit==dest/"result.json":
        raise ValueError("Expected separate PNG and audit JSON")
    with Image.open(source) as im:
        if getattr(im,"n_frames",1)!=1 or im.mode not in ("RGB","RGBA","P","L","LA"):
            raise ValueError("Expected single-frame 8-bit RGB/RGBA, palette or grayscale input")
        original=im.convert("RGBA")
        mode=im.mode
        extra={k:im.info[k] for k in ("dpi","icc_profile") if k in im.info}
    result=original.copy()
    if not plan.get("edits"):
        raise ValueError("No confirmed edit supplied")
    occupied=Image.new("L",original.size)
    records=[]
    seen=set()
    for item in plan["edits"]:
        if item["id"] in seen:
            raise ValueError("Duplicate edit ID")
        seen.add(item["id"])
        rect=box_from(item,original.size)
        if occupied.crop(rect).getbbox():
            raise ValueError("Overlapping edit boxes. Separate protected zones or merge approved lines.")
        occupied.paste(255,rect)
        updated,attrs=patch_region(original.crop(rect),item,plan.get("defaults",{}),src,work)
        result.paste(updated,rect)
        records.append({"id":item["id"],"from":item.get("from"),"to":item["to"],"box":item["box"],
                        "source":item.get("source"),"manual_review":"pending",**attrs})
    dest.mkdir(parents=True,exist_ok=True)
    figure.parent.mkdir(parents=True,exist_ok=True)
    if mode=="RGB" and result.getchannel("A").getextrema()==(255,255):
        result=result.convert("RGB")
    result.save(figure,format="PNG",**extra)
    with Image.open(figure) as check:
        check.load()
        final=check.convert("RGBA")
    if final.size!=original.size:
        raise ValueError("Canvas changed")
    diff=delta(original,final)
    outside=count(ImageChops.subtract(diff,occupied))
    if outside or count(diff)!=sum(r["changed_pixels"] for r in records):
        raise ValueError("Changes outside approved boxes or unexpected encoding changes")
    case=read(src/"case.json")
    facts={"case_id":case["case_id"],"language":plan["language"],"source_sha256":sha(source),
           "figure_sha256":sha(figure),"canvas_px":original.size,"box_units":"top-left x,y,width,height in source pixels",
           "labels":records,"changed_pixels":count(diff),"outside_changed_pixels":outside,
           "review":"Character rendering, meaning and protected elements within boxes require independent review."}
    write(audit,facts)
    manifest={"case_id":case["case_id"],"status":"partial"}
    mapping={"figure":figure.relative_to(dest).as_posix(),"labels_check":audit.relative_to(dest).as_posix()}
    contract=case.get("output_contract",mapping)
    for k in contract:
        v=contract[k] if isinstance(contract,dict) else None
        path=v.get("value") if isinstance(v,dict) else v
        if path in mapping.values():
            manifest[k]=path
        elif k in mapping:
            manifest[k]=mapping[k]
    write(dest/"result.json",manifest)
    return {"file":figure.name,"labels":len(records),"outside_changed_pixels":outside,"review":"pending"}


def probe(path,out,lang,psm):
    out.mkdir(parents=True,exist_ok=True)
    with Image.open(path) as im:
        diagnostic={"size":im.size,"mode":im.mode,"sha256":sha(path)}
        scale=min(1,1600/max(im.size))
        grid=im.convert("RGB").resize(tuple(max(1,round(k*scale)) for k in im.size))
        d=ImageDraw.Draw(grid,"RGBA")
        step=max(25,int(80/scale/25)*25)
        for x in range(0,im.width,step):
            d.line((x*scale,0,x*scale,grid.height),fill=(255,20,60,88))
            d.text((x*scale+2,2),str(x),fill="#af003a",stroke_width=1,stroke_fill="white")
        for y in range(0,im.height,step):
            d.line((0,y*scale,grid.width,y*scale),fill=(255,20,60,88))
            d.text((2,y*scale+2),str(y),fill="#af003a",stroke_width=1,stroke_fill="white")
        grid.save(out/"grid.png")
    ocr=shutil.which("tesseract")
    if ocr:
        try:
            p=subprocess.run([ocr,str(path),"stdout","-l",lang,"--psm",str(psm),"tsv"],
                             capture_output=True,timeout=90,check=True)
            rows=csv.DictReader(io.StringIO(p.stdout.decode("utf8")),delimiter="\t",quoting=csv.QUOTE_NONE)
            diagnostic["ocr_candidates"]=[{"text":r["text"],"conf":r["conf"],
                 "box":[int(r[k]) for k in ("left","top","width","height")]} for r in rows if r.get("text","").strip()]
        except Exception as e:
            diagnostic["ocr_error"]=str(e)[:200]
    else:
        diagnostic["ocr_error"]="No tesseract on PATH. Use supplied geometry, grid or an approved visual tool."
    write(out/"probe.json",diagnostic)
    return diagnostic


def main():
    ap=argparse.ArgumentParser()
    modes=ap.add_subparsers(dest="mode",required=True)
    probe_cli=modes.add_parser("probe")
    probe_cli.add_argument("image",type=Path)
    probe_cli.add_argument("work",type=Path)
    probe_cli.add_argument("--lang",default="eng")
    probe_cli.add_argument("--psm",default=11,type=int)
    run=modes.add_parser("edit")
    for k in ("input","output","plan"):
        run.add_argument(k,type=Path)
    args=ap.parse_args()
    if args.mode=="probe":
        print(json.dumps(probe(args.image,args.work,args.lang,args.psm),ensure_ascii=False))
    else:
        print(json.dumps(apply(args.input,args.output,read(args.plan),args.plan.parent),ensure_ascii=False))


if __name__=="__main__":
    main()
