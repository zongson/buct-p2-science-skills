"""Inventory and deterministic SVG edits for reusable scientific figure series."""
import argparse
import copy
import hashlib
import io
import json
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

NS="http://www.w3.org/2000/svg"
ET.register_namespace("", NS)
ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
PROPERTIES={"fill","fill-opacity","stroke","stroke-width","stroke-linejoin","stroke-linecap",
            "stroke-dasharray","opacity","font-size","font-family","font-weight","font-style","color"}
GEOMETRY=set("id class x y x1 x2 y1 y2 width height viewBox r cx cy rx ry points d transform marker-end marker-start".split())


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def local(root, name):
    if name is None or not isinstance(name,str) or not name.strip():
        raise ValueError("Expected relative file name")
    dest=(root/name).resolve()
    if Path(name).is_absolute() or root.resolve() not in dest.parents or ".." in Path(name).parts:
        raise ValueError("Expected path within root: "+name)
    return dest


def tag(node):
    return node.tag.rsplit("}",1)[-1]


def read_svg(path):
    raw=path.read_bytes()
    if b'<!ENTITY' in raw.upper():
        raise ValueError("Unsupported external XML entities")
    root=ET.fromstring(raw)
    if tag(root)!="svg":
        raise ValueError("Expected SVG")
    ids=set()
    for obj in root.iter():
        ident=obj.get("id")
        if ident is not None:
            if ident in ids:
                raise ValueError("Ambiguous duplicate id "+ident)
            ids.add(ident)
        if tag(obj) in {"script","foreignObject"}:
            raise ValueError("Active content is not supported")
        for key,val in obj.attrib.items():
            if key.rsplit("}",1)[-1].lower().startswith("on"):
                raise ValueError("Event handler not supported")
            if key.rsplit("}",1)[-1]=="href" and not val.startswith(("#","data:image/png;base64,","data:image/jpeg;base64,")):
                raise ValueError("Inline external references first: "+val[:90])
        for val in [*obj.attrib.values(),obj.text or ""]:
            if re.search(r"@import|url\(\s*['\"]?(?:[a-zA-Z]+:|/|\.)",val,re.I):
                raise ValueError("External resource in SVG")
    return root


def inventory(root):
    records=[]
    for i,n in enumerate(root.iter()):
        rec={k:v[:140] for k,v in n.attrib.items() if k in GEOMETRY|PROPERTIES|{"style","data-stage","data-role"}}
        if tag(n) in ("text","tspan","title","desc","style"):
            rec["content"]="".join(n.itertext())[:300]
        records.append({"selector":"@"+str(i),"tag":tag(n),**rec})
    return records


def select(root, selector):
    if selector.startswith("#"):
        return [n for n in root.iter() if n.get("id")==selector[1:]]
    if selector.startswith("."):
        return [n for n in root.iter() if selector[1:] in n.get("class","").split()]
    if selector.startswith("@"):
        return [n for i,n in enumerate(root.iter()) if str(i)==selector[1:]]
    if "=" in selector:
        k,v=selector.split("=",1)
        return [n for n in root.iter() if n.get(k)==v]
    return [n for n in root.iter() if tag(n)==selector]


def exactly_one(root, selector):
    nodes=select(root,selector)
    if len(nodes)!=1:
        raise ValueError(f"Expected one {selector}, got {len(nodes)}")
    return nodes[0]


def styles(node, properties):
    # Inline declaration and presentation attribute agree even if source has a class.
    old={}
    for item in node.get("style","").split(";"):
        if ":" in item:
            k,v=item.split(":",1)
            old[k.strip()]=v.strip()
    for key,value in properties.items():
        if key not in PROPERTIES:
            raise ValueError("Not a supported presentation property: "+key)
        if any(c in str(value) for c in (";","{","}")):
            raise ValueError("Invalid presentation property")
        node.set(key,str(value))
        old[key]=str(value)
    node.set("style",";".join(k+":"+v for k,v in old.items()))


def signature(root):
    return [(tag(n),{k:v for k,v in n.attrib.items() if k in GEOMETRY},
             n.text if tag(n) in ("text","tspan") else None) for n in root.iter()]


def icon(body, box, prefix):
    source=copy.deepcopy(body)
    if not source.get("viewBox"):
        dims=[float(source.get(k,"").replace("px","")) for k in ("width","height")]
        source.set("viewBox","0 0 %g %g"%tuple(dims))
    x,y,w,h=map(float,box)
    if min(w,h)<=0:
        raise ValueError("Invalid placement box")
    vb=list(map(float,source.get("viewBox").replace(","," ").split()))
    if len(vb)!=4 or min(vb[2:])<=0:
        raise ValueError("Invalid asset viewBox")
    factor=min(w/vb[2],h/vb[3])
    tx=x+(w-vb[2]*factor)/2-vb[0]*factor
    ty=y+(h-vb[3]*factor)/2-vb[1]*factor
    source.tag="{"+NS+"}g"
    for attr in ("width","height","x","y","viewBox","preserveAspectRatio","version"):
        source.attrib.pop(attr,None)
    source.set("transform",f"translate({tx:g} {ty:g}) scale({factor:g}) "+source.get("transform",""))
    ids={n.get("id"):prefix+n.get("id") for n in source.iter() if n.get("id")}
    for n in source.iter():
        if tag(n)=="style":
            raise ValueError("Inline the asset stylesheet to avoid cross-figure CSS leakage")
        for k,v in list(n.attrib.items()):
            if k=="id":
                n.set(k,ids[v])
            elif k.rsplit("}",1)[-1]=="href" and v.startswith("#"):
                n.set(k,"#"+ids.get(v[1:],v[1:]))
            else:
                n.set(k,re.sub(r"url\(#([^)]+)\)",lambda m:"url(#"+ids.get(m[1],m[1])+")",v))
    return source


def render(svg, png):
    failures=[]
    for backend in ("cairosvg","rsvg-convert","inkscape","pymupdf"):
        try:
            if backend=="cairosvg":
                import cairosvg
                cairosvg.svg2png(bytestring=svg.read_bytes(),write_to=str(png))
            elif backend=="pymupdf":
                try:
                    import pymupdf as fitz
                except ImportError:
                    import fitz
                with fitz.open(stream=svg.read_bytes(),filetype="svg") as doc:
                    doc[0].get_pixmap(alpha=False).save(str(png))
            else:
                args=[backend,str(svg),"-o",str(png)] if backend=="rsvg-convert" else [backend,str(svg),"--export-filename="+str(png)]
                subprocess.run(args,check=True,capture_output=True,timeout=45)
            from PIL import Image,ImageStat
            with Image.open(png) as im:
                im.load()
                if im.format!="PNG" or max(ImageStat.Stat(im.convert("RGBA")).var)<0.1:
                    raise ValueError("Blank or invalid PNG")
                return {"renderer":backend,"size_px":im.size,"sha256":sha(png)}
        except Exception as e:
            failures.append(backend+": "+str(e)[:140])
    raise RuntimeError("No validated renderer. "+" | ".join(failures))


def transform(src, dest, plan, entry):
    svg=local(src,entry["source"])
    out=local(dest,entry["svg"])
    if out.suffix.lower()!=".svg":
        raise ValueError("SVG path expected")
    root=read_svg(svg)
    before=signature(root)
    original_texts=["".join(n.itertext()) for n in root.iter() if tag(n)=="text"]
    scope=list(root.iter())
    changes=[]
    for rule in plan.get("rules",[])+entry.get("rules",[]):
        selector=rule["selector"]
        selected=select(root,selector)
        if not selected and not rule.get("optional"):
            raise ValueError("No match for "+selector)
        if "count" in rule and len(selected)!=rule["count"]:
            raise ValueError("Unexpected selector match count "+selector)
        props={k:plan["tokens"][v[1:]] if isinstance(v,str) and v.startswith("$") else v
               for k,v in rule["set"].items()}
        for node in selected:
            styles(node,props)
        changes.append({"selector":selector,"count":len(selected),"applied":props})
    if signature(root)!=before:
        raise ValueError("Style change altered structure")
    terms=entry.get("terms",[])
    for term in terms:
        node=exactly_one(root,term["selector"])
        if len(node) or tag(node) not in ("text","tspan") or node.text!=term["from"]:
            raise ValueError("Term target differs from approved source: "+term["selector"])
        node.text=term["to"]
    desired_texts=["".join(n.itertext()) for n in root.iter() if tag(n)=="text"]
    uses=[]
    # Resolve selector indices before introducing any new elements.
    items=[(it,exactly_one(root,it["parent"])) for it in entry.get("placements",[])]
    for j,(it,parent) in enumerate(items):
        asset=plan["assets"][it["asset"]]
        path=local(src,asset)
        group=icon(read_svg(path),it["box"],f"series{j}_")
        group.set("data-asset",it["asset"])
        group.set("data-stage",it["stage"])
        if tag(parent) not in ("g","svg"):
            raise ValueError("Placement requires an SVG or group parent")
        if "replace" in it:
            old=exactly_one(root,it["replace"])
            if old not in list(parent) or old in [q for q in list(parent) if tag(q)=="text"]:
                raise ValueError("replace must designate a direct icon child")
            index=list(parent).index(old)
            parent.remove(old)
            parent.insert(index,group)
        else:
            parent.append(group)
        uses.append({**it,"source":asset,"asset_sha256":sha(path)})
    out.parent.mkdir(parents=True,exist_ok=True)
    ET.ElementTree(root).write(out,encoding="utf-8",xml_declaration=True)
    result=read_svg(out)
    if signature(result)!=signature(root):
        raise ValueError("Written SVG failed round-trip geometry/text check")
    final_texts=["".join(n.itertext()) for n in result.iter() if tag(n)=="text"]
    if not all(final_texts.count(t)>=desired_texts.count(t) for t in desired_texts):
        raise ValueError("A protected label disappeared")
    summary={"source":entry["source"],"source_sha256":sha(svg),"svg":entry["svg"],"svg_sha256":sha(out),
             "viewBox":result.get("viewBox"), "source_labels":original_texts,"final_labels":final_texts,
             "styles":changes,"terms":terms,"asset_to_stage":uses,"geometry_unchanged_by_styles":True,
             "node_counts":{}}
    for check in entry.get("counts",[]):
        actual=len(select(result,check["selector"]))
        summary["node_counts"][check["selector"]]=actual
        if actual!=check["expected"]:
            raise ValueError("Unexpected final node count "+check["selector"])
    if entry.get("png"):
        png=local(dest,entry["png"])
        png.parent.mkdir(parents=True,exist_ok=True)
        summary["preview"]={"path":entry["png"],**render(out,png)}
    return summary


def build(src, dest, plan):
    src,dest=src.resolve(),dest.resolve()
    if src==dest or src in dest.parents or dest in src.parents:
        raise ValueError("Separate input and output trees required")
    dest.mkdir(parents=True,exist_ok=True)
    paths=[plan["config"],"result.json"]
    for entry in plan["figures"]:
        paths.extend(entry[k] for k in ("svg","png") if entry.get(k))
    if len({local(dest,q) for q in paths})!=len(paths):
        raise ValueError("Duplicate output path")
    if not plan["figures"]:
        raise ValueError("No figures requested")
    audit=[]
    for entry in plan["figures"]:
        audit.append(transform(src,dest,plan,entry))
    target=local(dest,plan["config"])
    target.parent.mkdir(parents=True,exist_ok=True)
    data={"schema":"series-style/1",**plan,"evidence":audit}
    target.write_text(json.dumps(data,indent=2,ensure_ascii=False),encoding="utf8")
    case=json.loads((src/"case.json").read_text("utf-8-sig"))
    contract=case.get("output_contract",{})
    result={"case_id":case["case_id"],"status":"partial"}
    for name in contract:
        field=contract[name] if isinstance(contract,dict) else {}
        val=field.get("value") if isinstance(field,dict) else field
        if val in paths and val!="result.json":
            result[name]=val
    (dest/"result.json").write_text(json.dumps(result,indent=2,ensure_ascii=False),encoding="utf8")
    return {"figures":len(audit),"files":paths,"review":"Check renders, mappings, model use and contract before finalizing status."}


if __name__=="__main__":
    ap=argparse.ArgumentParser()
    sub=ap.add_subparsers(dest="mode",required=True)
    sub.add_parser("inventory").add_argument("svg",type=Path,nargs="+")
    job=sub.add_parser("build")
    for field in ("input","output","plan"):
        job.add_argument(field,type=Path)
    args=ap.parse_args()
    if args.mode=="inventory":
        print(json.dumps({str(f):inventory(read_svg(f)) for f in args.svg},ensure_ascii=False,indent=2))
    else:
        print(json.dumps(build(args.input,args.output,json.loads(args.plan.read_text("utf-8-sig"))),ensure_ascii=False))
