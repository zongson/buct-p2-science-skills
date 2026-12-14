"""Small OOXML reader and writer for real PowerPoint templates. No pip packages."""
from pathlib import Path
from xml.dom.minidom import parseString
from xml.sax.saxutils import escape, quoteattr
from zipfile import ZipFile, ZIP_DEFLATED
from hashlib import sha256
import re, struct, posixpath as pp
from urllib.parse import unquote

P = "http://schemas.openxmlformats.org/presentationml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
NS = f'xmlns:p="{P}" xmlns:a="{A}" xmlns:r="{R}"'
G = '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
DOC = 'ppt/presentation.xml'
CT = '[Content_Types].xml'
UNIT = 12700
def digest(b):
    return sha256(b).hexdigest()

def read(x):
    if b'<!DOCTYPE' in (x if isinstance(x,bytes) else x.encode()):
        raise ValueError("DTD not supported")
    return parseString(x)

def tags(e,k):
    return e.getElementsByTagName(k) if e is not None else []

def first(e,k):
    return next(iter(tags(e,k)), None)

def attr(e,k,default=''):
    return (e.getAttribute(k) if e else '') or default

def xml(doc):
    return doc.toxml(encoding='UTF-8', standalone=True)

def text(e):
    return ''.join(c.data for c in e.childNodes if c.nodeType==3)

def lines(e):
    return [''.join(text(t) for t in tags(p,'a:t')) for p in tags(e,'a:p')]

def relpath(part):
    return pp.join(pp.dirname(part),'_rels',pp.basename(part)+'.rels')

def rels(files,part):
    data=files.get(relpath(part))
    if not data: return {}
    return {attr(x,'Id'):(attr(x,'Type').split('/')[-1], pp.normpath(pp.join(pp.dirname(part),unquote(attr(x,'Target')))).lstrip('/'))
        for x in tags(read(data),'Relationship') if attr(x,'TargetMode')!='External'}

def related(files,part,kind):
    return [p for k,p in rels(files,part).values() if k==kind]

def links(part,pairs):
    out=f'<Relationships xmlns="{REL}">'
    for idx,(kind,target) in enumerate(pairs,1):
        val=pp.relpath(target,pp.dirname(part))
        out+=f'<Relationship Id="rId{idx}" Type="{R}/{kind}" Target={quoteattr(val)}/>'
    return (out+'</Relationships>').encode('utf8')

def package(path):
    with ZipFile(path) as z:
        if sum(x.file_size for x in z.infolist())>800_000_000:
            raise ValueError('PPTX exceeds 800 MB expanded. Inspect in smaller parts.')
        x={n:z.read(n) for n in z.namelist() if not n.endswith('/')}
    if DOC not in x or not tags(read(x[DOC]),'p:presentation'):
        raise ValueError('Need an unencrypted transitional PPTX with p: namespace')
    if any('vbaProject' in n for n in x):
        raise ValueError('Macro-enabled input is unsupported')
    return x

def save(files,path):
    tmp=path.with_suffix('.new')
    with ZipFile(tmp,'w',ZIP_DEFLATED) as z:
        for n,b in files.items():
            z.writestr(n,b)
    tmp.replace(path)

def order(files):
    r=rels(files,DOC)
    return [r[attr(t,'r:id')][1] for t in tags(read(files[DOC]),'p:sldId')]

def getbox(x):
    t=first(x,'a:xfrm') or first(x,'p:xfrm')
    o,e=first(t,'a:off'),first(t,'a:ext')
    if not o or not e:return
    b=[int(attr(v,k,'0')) for v,k in ((o,'x'),(o,'y'),(e,'cx'),(e,'cy'))]
    if min(b[2:])>0:return b

def ph(shape):
    p=first(shape,'p:ph')
    if p is not None:return attr(p,'type','obj'),attr(p,'idx','0')
    return '',''

def shape_id(shape):
    return attr(first(shape,'p:cNvPr'),'id')

def note(files,path):
    n=related(files,path,'notesSlide')
    if not n:return ''
    return '\n'.join(t for s in tags(read(files[n[0]]),'p:sp') if ph(s)[0]=='body' for t in lines(s))

def visible(e):
    return [t for t in lines(e) if t.strip()]

def pages(files):
    data=[]
    for i,path in enumerate(order(files),1):
        d=read(files[path])
        shapes=[dict(id=shape_id(s),name=attr(first(s,'p:cNvPr'),'name'),slot=ph(s)[0],text=visible(s))
            for s in tags(d,'p:sp') if visible(s)]
        data.append(dict(page=i,path=path,layout=related(files,path,'slideLayout')[0],
            shapes=shapes,text=visible(d),tables=[[[visible(c) for c in tags(row,'a:tc')] for row in tags(tbl,'a:tr')] for tbl in tags(d,'a:tbl')],
            pictures=related(files,path,'image'),charts=related(files,path,'chart'),notes=note(files,path)))
    return data

def layouts(files):
    result=[]
    for master in related(files,DOC,'slideMaster'):
        m=read(files[master])
        boxes={ph(s)[0]:getbox(s) for s in tags(m,'p:sp') if ph(s)[0]}
        for part in related(files,master,'slideLayout'):
            d=read(files[part])
            slots=[]
            for s in tags(d,'p:sp'):
                kind,idx=ph(s)
                if not kind:continue
                k='title' if kind=='ctrTitle' else 'body' if kind in ('obj','subTitle','pic','tbl','chart') else kind
                slots.append(dict(kind=kind,idx=idx,box=getbox(s) or boxes.get(k)))
            result.append(dict(path=part,name=attr(first(d,'p:cSld'),'name'),kind=attr(first(d,'p:sldLayout'),'type'),
                master=master,theme=related(files,master,'theme'),slots=slots))
    return result

def dimensions(files):
    size=first(read(files[DOC]),'p:sldSz')
    return [int(attr(size,k)) for k in ('cx','cy')]

def choose(catalog, spec, cover, warnings):
    if spec is not None:
        rows=[r for i,r in enumerate(catalog) if spec in (i,r['path'],r['name'])]
        if len(rows)!=1: raise ValueError(f'Invalid or ambiguous layout {spec}. Use path from scan.')
        return rows[0]
    def priority(r):
        kinds={x['kind'] for x in r['slots']}
        score=2*bool(kinds&{'title','ctrTitle'})+3*bool(kinds&{'body','obj','subTitle'})
        return score+4*(r['kind']==('title' if cover else 'obj'))
    return max(catalog,key=priority)

def transform(box):
    if not box:return ''
    x,y,w,h=box
    return f'<a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'

def para(t,size=None,bold=False,color=None,align=None):
    size=f' sz="{round(size*100)}"' if size else ''
    bold=' b="1"' if bold else ''
    fill=f'<a:solidFill><a:schemeClr val="{color}"/></a:solidFill>' if color else ''
    aln=f' algn="{align}"' if align else ''
    return f'<a:p><a:pPr{aln}><a:buNone/></a:pPr><a:r><a:rPr{size}{bold}>{fill}</a:rPr><a:t>{escape(str(t))}</a:t></a:r></a:p>'

def textbox(sid,name,data,slot=None,box=None,size=None,bold=False):
    marker=''
    if slot:
        marker='<p:ph type="'+slot['kind']+'" idx="'+slot['idx']+'"/>'
    if not isinstance(data,list):data=str(data).splitlines()
    body=''.join(para(t,size,bold) for t in data) or '<a:p/>'
    return (f'<p:sp><p:nvSpPr><p:cNvPr id="{sid}" name={quoteattr(name)}/><p:cNvSpPr/><p:nvPr>{marker}</p:nvPr></p:nvSpPr>'
            f'<p:spPr>{transform(box)}</p:spPr><p:txBody><a:bodyPr wrap="square"/><a:lstStyle/>{body}</p:txBody></p:sp>')

def table(sid,rows,box,points):
    if not rows or not rows[0] or any(len(r)!=len(rows[0]) for r in rows):
        raise ValueError('A table needs equally long nonempty rows')
    x,y,w,h=box
    h=min(h,round(UNIT*points*2.4*len(rows)))
    lengths=[max(4,max(len(str(v)) for v in col)**0.75) for col in zip(*rows)]
    grid=''.join(f'<a:gridCol w="{round(n*w/sum(lengths))}"/>' for n in lengths)
    body=''
    for i,row in enumerate(rows):
        body+=f'<a:tr h="{h//len(rows)}">'
        for j,t in enumerate(row):
            content=para(t,points,not i,'lt1' if not i else 'tx1','l' if not j else 'r')
            fill='<a:solidFill><a:schemeClr val="dk2"/></a:solidFill>' if not i else '<a:noFill/>'
            body+=f'<a:tc><a:txBody><a:bodyPr/><a:lstStyle/>{content}</a:txBody><a:tcPr anchor="ctr">{fill}</a:tcPr></a:tc>'
        body+='</a:tr>'
    return (f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="{sid}" name="Evidence table"/><p:cNvGraphicFramePr/><p:nvPr/></p:nvGraphicFramePr>'
        f'<p:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></p:xfrm>'
        f'<a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/drawingml/2006/table"><a:tbl><a:tblPr firstRow="1" bandRow="1"/><a:tblGrid>{grid}</a:tblGrid>{body}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>')

def image_size(b):
    if b.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png',*struct.unpack('>II',b[16:24])
    if b[:2]==b'\xff\xd8':
        pos=2
        while pos+9<len(b) and b[pos]==255:
            tag=b[pos+1]
            if tag in (192,193,194,195):
                h,w=struct.unpack('>HH',b[pos+5:pos+9])
                return 'jpeg',w,h
            pos+=2+int.from_bytes(b[pos+2:pos+4],'big')
    raise ValueError('Use an original PNG or JPEG. Rasterize only the figure region if allowed.')

def picture(sid,rid,b,box,alt):
    x,y,w,h=box
    _,iw,ih=image_size(b)
    s=min(w/iw,h/ih)
    nw,nh=round(iw*s),round(ih*s)
    t=transform([x+(w-nw)//2,y+(h-nh)//2,nw,nh])
    return (f'<p:pic><p:nvPicPr><p:cNvPr id="{sid}" name="Evidence figure" descr={quoteattr(alt)}/><p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/></p:nvPicPr>'
        f'<p:blipFill><a:blip r:embed="{rid}"/><a:stretch><a:fillRect/></a:stretch></p:blipFill>'
        f'<p:spPr>{t}<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>')

def slide_xml(shapes,kind='sld'):
    return (f'<p:{kind} {NS}><p:cSld><p:spTree>{G}{shapes}</p:spTree></p:cSld>'
        f'<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:{kind}>').encode('utf8')

def write_note(files,slide,part,words):
    pairs=[('slide',slide)]
    nm=related(files,DOC,'notesMaster')
    if nm:pairs.append(('notesMaster',nm[0]))
    files[part]=slide_xml(textbox(2,'Notes',words,{'kind':'body','idx':'3'}),'notes')
    files[relpath(part)]=links(part,pairs)

def set_type(doc,name,kind):
    for e in tags(doc,'Override'):
        if attr(e,'PartName')=='/'+name:
            e.setAttribute('ContentType',kind)
            return
    e=doc.createElement('Override')
    e.setAttribute('PartName','/'+name)
    e.setAttribute('ContentType',kind)
    doc.documentElement.appendChild(e)

def add_relation(doc,part,kind,target):
    existing={attr(x,'Id') for x in tags(doc,'Relationship')}
    i=1
    while f'rId{i}' in existing:i+=1
    e=doc.createElement('Relationship')
    e.setAttribute('Id',f'rId{i}')
    e.setAttribute('Type',R+'/'+kind)
    e.setAttribute('Target',pp.relpath(target,pp.dirname(part)))
    doc.documentElement.appendChild(e)
    return f'rId{i}'

def switch_slides(files,parts,ct):
    p=read(files[DOC])
    r=read(files[relpath(DOC)])
    for e in list(tags(r,'Relationship')):
        if attr(e,'Type')==R+'/slide':e.parentNode.removeChild(e)
    for k in ('p:custShowLst','p14:sectionLst'):
        for e in list(tags(p,k)):e.parentNode.removeChild(e)
    lst=first(p,'p:sldIdLst')
    if not lst:
        lst=p.createElement('p:sldIdLst')
        p.documentElement.insertBefore(lst,first(p,'p:sldSz'))
    while lst.lastChild:lst.removeChild(lst.lastChild)
    for i,path in enumerate(parts,256):
        rid=add_relation(r,DOC,'slide',path)
        el=p.createElement('p:sldId')
        el.setAttribute('id',str(i))
        el.setAttributeNS(R,'r:id',rid)
        lst.appendChild(el)
    files[DOC]=xml(p)
    files[relpath(DOC)]=xml(r)
    for e in list(tags(ct,'Override')):
        if attr(e,'PartName').lstrip('/') not in files:e.parentNode.removeChild(e)
    files[CT]=xml(ct)
    if 'docProps/app.xml' in files:
        d=read(files['docProps/app.xml'])
        for k in ('Slides','Notes'):
            el=first(d,k)
            if el and el.firstChild:el.firstChild.data=str(len(parts))
        for k in ('HeadingPairs','TitlesOfParts'):
            for el in list(tags(d,k)):el.parentNode.removeChild(el)
        files['docProps/app.xml']=xml(d)

