"""Compose slides on actual template parts, then check the saved package independently."""
from native import *
from collections import Counter
import unicodedata

MIME='application/vnd.openxmlformats-officedocument.presentationml.'

def reserve(box,portion,gap=12*UNIT,horizontal=False):
    i=0 if horizontal else 1
    a=list(box)
    b=list(box)
    a[i+2]=round((box[i+2]-gap)*portion)
    b[i]+=a[i+2]+gap
    b[i+2]=box[i+2]-a[i+2]-gap
    if min(a[2:]+b[2:])<=0:raise ValueError("Template area too small. Choose a larger layout.")
    return a,b

def source_path(root,path):
    p=(root/path).resolve()
    if root.resolve() not in p.parents or not p.is_file():raise ValueError(f'Input unavailable: {path}')
    return p

def visual_bytes(root,source,location):
    if location.startswith('ppt/media/') and source:
        return source[location]
    return source_path(root,location).read_bytes()

def width_at(t,pt):
    return sum(1 if unicodedata.east_asian_width(c) in ('W','F') else .52 for c in t)*pt

def choose_font(lines,box,nominal,floor,log,region):
    w,h=box[2]/UNIT-15,box[3]/UNIT-9
    if min(w,h)<=0:raise ValueError(f'Template box too small for {region}')
    for pt in range(nominal,floor-1,-1):
        rows=sum(max(1,int(width_at(str(t),pt)/w)+1) for t in lines)
        if rows*pt*1.28<=h:return pt
    log.append(f'{region}: fit uncertain at {floor}pt. Shorten prose or choose a larger slot and inspect PDF.')
    return floor

def canvas(layout,wh,page,root,start,files,rels_out,ct,log):
    w,h=wh
    slots=layout['slots']
    title=next((s for s in slots if s['kind'] in ('title','ctrTitle')),None)
    content=[s for s in slots if s['kind'] in ('obj','body','subTitle','pic','tbl','chart')]
    body=next((s for s in content if s['kind'] in ('obj','body','subTitle')),None)
    titlebox=(title or {}).get('box') or [w//16,h//18,w*7//8,h//7]
    bodybox=(body or {}).get('box') or [w//16,h//4,w*7//8,round(h*.62)]
    if not title or not title.get('box'):log.append('Title placeholder geometry unavailable. Explicit coordinates used.')
    if not body or not body.get('box'):log.append('Body placeholder geometry unavailable. Explicit coordinates used.')
    title_size=choose_font(page['title'].splitlines(),titlebox,int(page.get('title_pt',32)),22,log,'title')
    shapes=textbox(2,'Claim',page['title'],title,None if title and title['box'] else titlebox,title_size)
    rows=page.get('table',[])
    illustrations=page.get('figures',[])
    if page.get('figure'):illustrations=[page['figure']]+illustrations
    items=[('table',rows)] if rows else []
    items.extend(('image',x) for x in illustrations)
    words=page.get('body',[])
    if isinstance(words,str):words=words.splitlines()
    caption=page.get('caption')
    region=bodybox
    if items and len(content)>1 and content[1]['box'] and body is not content[1] and words:
        region=content[1]['box']
    elif items and words:
        bodybox,region=reserve(bodybox,float(page.get('share',.36)),horizontal=True)
    if caption:
        region,foot=reserve(region,.8,gap=6*UNIT)
        if not items:bodybox=region
        pt=choose_font([caption],foot,16,13,log,'caption')
        shapes+=textbox(4,'Source caption',caption,None,foot,pt)
    if words:
        nominal=int(page.get('body_pt',23))
        pt=choose_font(words,bodybox,nominal,16,log,'body')
        inherited=bool(body and body['box']==bodybox)
        shapes+=textbox(3,'Evidence',words,body,None if inherited else bodybox,pt)
    if len(items)>2:
        log.append('More than two visuals. Check final legibility.')
    for j,(kind,value) in enumerate(items):
        if j==len(items)-1:box=region
        else:box,region=reserve(region,1/(len(items)-j),horizontal=True)
        if kind=='table':
            pt=int(page.get('table_pt',18))
            if len(rows)*pt*1.55>box[3]/UNIT:log.append('Table height requires inspection')
            shapes+=table(5+j,rows,box,pt)
        else:
            data=visual_bytes(root,start,value)
            fmt,_,_=image_size(data)
            path='ppt/media/evidence-'+digest(data)[:18]+'.'+fmt
            files[path]=data
            set_type(ct,path,'image/'+fmt)
            rels_out.append(('image',path))
            shapes+=picture(5+j,'rId'+str(len(rels_out)),data,box,caption or page['title'])
    return shapes

def rebuild(root,target,start,plan,events):
    files=target.copy()
    catalog=layouts(files)
    wh=dimensions(files)
    ct=read(files[CT])
    for name in list(files):
        if name.startswith(('ppt/slides/','ppt/notesSlides/','ppt/comments/')):
            del files[name]
    paths=[]
    for i,page in enumerate(plan['slides'],1):
        log=events[i-1]['layout_warnings']
        layout=choose(catalog,page.get('layout'),i==1 and page.get('role','') not in ('results','evidence'),log)
        s=f'ppt/slides/slide{i}.xml'
        note_part=f'ppt/notesSlides/notesSlide{i}.xml'
        pairs=[('slideLayout',layout['path']),('notesSlide',note_part)]
        shapes=canvas(layout,wh,page,root,start,files,pairs,ct,log)
        files[s]=slide_xml(shapes)
        files[relpath(s)]=links(s,pairs)
        write_note(files,s,note_part,page['notes'])
        set_type(ct,s,MIME+'slide+xml')
        set_type(ct,note_part,MIME+'notesSlide+xml')
        paths.append(s)
    switch_slides(files,paths,ct)
    return files

def inspect_deck(path,target,start,plan,events):
    files=package(path)
    actual=pages(files)
    catalog={e['path']:e for e in layouts(target)}
    original=pages(start) if start else []
    if len(actual)!=len(plan['slides']):raise ValueError('Wrong slide count on reopening')
    issues=[]
    for row,req,ev in zip(actual,plan['slides'],events):
        n=row['page']
        layout=row['layout']
        ll=catalog.get(layout)
        inherited=bool(ll) and all(files.get(part)==target[part] for part in [layout,ll['master'],*ll['theme']])
        if not inherited:issues.append(f'Page {n}: target layout, master or theme mismatch')
        if not row['notes'].strip():issues.append(f'Page {n}: no speaker notes')
        if not row['shapes']:issues.append(f'Page {n}: no editable text')
        if 'title' in req and req['title'].strip() not in '\n'.join(row['text']):
            issues.append(f'Page {n}: title mismatch')
        if req.get('notes') and row['notes'].strip()!=req['notes'].strip():issues.append(f'Page {n}: notes differ')
        for t in req.get('body',[]) if isinstance(req.get('body'),list) else []:
            if t and t not in row['text']:issues.append(f'Page {n}: missing body text {t[:80]}')
        if req.get('table'):
            vals=[[[''.join(map(str,[c]))] for c in r] for r in req['table']]
            flat=lambda x: [[str(v) for v in r] for r in x]
            if [[ ''.join(c) for c in r ] for r in row['tables'][0]]!=flat(req['table']):
                issues.append(f'Page {n}: native table differs')
        if req.get('from'):
            old=original[req['from']-1]
            removed=list((Counter(old['text'])-Counter(row['text'])).elements())
            added=list((Counter(row['text'])-Counter(old['text'])).elements())
            ev.update(source_page=old['page'],removed=removed,added=added,
                notes_changed=old['notes']!=row['notes'],unchanged_part=start[old['path']]==files[row['path']])
            if req.get('preserve_text') and (removed or added):issues.append(f'Page {n}: protected text changed')
            if req.get('preserve_notes') and old['notes']!=row['notes']:issues.append(f'Page {n}: protected notes changed')
        for img in row['pictures']:
            if not files.get(img):issues.append(f'Page {n}: missing image {img}')
        ev.update(layout=layout,master=ll['master'] if ll else None,theme=ll['theme'] if ll else None,
                  target_inheritance=inherited,native_text_shapes=len(row['shapes']),native_tables=len(row['tables']),
                  figures=[digest(files[p]) for p in row['pictures'] if p in files],notes_chars=len(row['notes']),
                  content_sha256=digest(files[row['path']]))
    return actual,issues
