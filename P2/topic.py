"""Scoped OOXML edits. Exact text preconditions protect unrelated slides and notes."""
from native import *
from build import rebuild, MIME
from collections import Counter
NAME='scope-checked-slide-edit'

def needs_start(plan):
    return plan.get('mode','edit')!='generate'

def title_of(pg):
    return next((s['text'][0] for s in pg['shapes'] if s['slot'] in ('title','ctrTitle')),pg['text'][0] if pg['text'] else '')

def prepare(plan,start,target):
    mode=plan.get('mode','edit')
    if mode not in ('edit','generate','recompose'):raise ValueError('Expected edit, generate or recompose')
    if mode=='generate':
        return
    initial=pages(start)
    if mode=='edit' and len(plan['slides'])!=len(initial):
        raise ValueError('Include one record per original page in edit mode. Use recompose for authorized structural changes.')
    for i,p in enumerate(plan['slides'],1):
        idx=p.setdefault('from',i)
        if mode=='edit' and i!=idx:raise ValueError(f'Page {i}: reordering requires recompose mode')
        if not idx and mode=='recompose':continue
        if not 1<=idx<=len(initial):raise ValueError(f'Bad source page {idx}')
        src=initial[idx-1]
        title=title_of(src)
        if mode=='edit':
            if any(k in p for k in ('table','body','figure','figures','layout')):
                raise ValueError('Use replace records to edit text, or recompose for new layout, figure or table.')
            patches=p.setdefault('replace',[])
            if 'title' in p and p['title']!=title and not any(op['old']==title for op in patches):
                ids=[s['id'] for s in src['shapes'] if s['slot'] in ('title','ctrTitle')]
                if len(ids)!=1:raise ValueError('Use explicit replacement and shape ID for nonstandard title.')
                patches.append(dict(old=title,new=p['title'],shape=ids[0]))
            wanted=title
            for op in patches:
                if not op.get('old') or 'new' not in op or not isinstance(op['new'],str):
                    raise ValueError('Each replacement needs unique old text and a new string')
                if op.get('shape') is None or any(s['id']==str(op['shape']) and s['slot'] in ('title','ctrTitle') for s in src['shapes']):
                    wanted=wanted.replace(op['old'],op['new'])
            if wanted:p.setdefault('title',wanted)
            p['preserve_text']=not patches
        if 'notes' not in p:
            p['notes']=src['notes']
            p['preserve_notes']=True
        if not p.get('change'):
            changed=p.get('replace') or p.get('notes')!=src['notes'] or mode=='recompose'
            if changed:raise ValueError(f'Page {i}: describe authorized changes in change')
            p['change']='Retain original content and notes'

def enrich(p,record,inv):
    record['operations']=p.get('replace',[])
    record['requested_reason']=p.get('reason',p.get('change','New page'))
    record['retained_scope']=p.get('protected',[])

def anchored_replace(doc,op):
    old,new=op['old'],op['new']
    if not isinstance(old,str) or not old or '\n' in old or '\n' in new:
        raise ValueError('Use one nonempty exact span per paragraph')
    shapes=tags(doc,'p:sp')+tags(doc,'p:graphicFrame')
    if 'shape' in op:
        shapes=[s for s in shapes if shape_id(s)==str(op['shape'])]
    matches=[]
    for s in shapes:
        for para in tags(s,'a:p'):
            nodes=list(tags(para,'a:t'))
            full=''.join(text(x) for x in nodes)
            for m in re.finditer(re.escape(old),full):
                matches.append((nodes,m.start(),m.end(),shape_id(s)))
    if len(matches)!=1:raise ValueError(f'{len(matches)} matches for {old!r}. Use unique context and correct shape ID.')
    nodes,begin,end,sid=matches[0]
    pos=0
    for node in nodes:
        val=text(node)
        n=pos+len(val)
        if pos<end and n>begin:
            edited=val[:max(0,begin-pos)]+(new if pos<=begin<n else '')+val[max(0,end-pos):]
            while node.lastChild:node.removeChild(node.lastChild)
            node.appendChild(doc.createTextNode(edited))
        pos=n
    return sid

def replace_note(files,path,words):
    ids=related(files,path,'notesSlide')
    if ids:
        part=ids[0]
        doc=read(files[part])
        sp=next((s for s in tags(doc,'p:sp') if ph(s)[0]=='body'),None)
        frame=first(sp,'p:txBody')
        if frame:
            for para_node in list(tags(frame,'a:p')):frame.removeChild(para_node)
            for line in words.splitlines():
                element=read(f'<x {NS}>'+para(line)+'</x>').documentElement.firstChild
                frame.appendChild(doc.importNode(element,True))
            files[part]=xml(doc)
            return
    else:
        n=1
        while f'ppt/notesSlides/notesSlide{n}.xml' in files:n+=1
        part=f'ppt/notesSlides/notesSlide{n}.xml'
        relations=read(files[relpath(path)])
        add_relation(relations,path,'notesSlide',part)
        files[relpath(path)]=xml(relations)
        ct=read(files[CT])
        set_type(ct,part,MIME+'notesSlide+xml')
        files[CT]=xml(ct)
    write_note(files,path,part,words)

def compose(root,target,start,plan,events):
    if plan.get('mode','edit')!='edit':
        return rebuild(root,target,start,plan,events)
    files=start.copy()
    for path,p,event in zip(order(files),plan['slides'],events):
        if p.get('replace'):
            doc=read(files[path])
            event['edited_shapes']=[anchored_replace(doc,op) for op in p['replace']]
            files[path]=xml(doc)
        if p['notes']!=note(files,path):
            replace_note(files,path,p['notes'])
        event['expected_text']=visible(read(files[path]))
    return files

def validate(plan,start,actual,events,blockers):
    if plan.get('mode','edit')!='edit':return
    before=pages(start)
    for i,(pg,event,original) in enumerate(zip(actual,events,before),1):
        if event['expected_text']!=pg['text']:blockers.append(f'Page {i}: text differs after saving')
        if original['pictures']!=pg['pictures'] or original['charts']!=pg['charts']:
            blockers.append(f'Page {i}: changed figure or chart references')
        if not event['operations'] and not event['unchanged_part']:blockers.append(f'Page {i}: unexpected slide mutation')
        changed=set(event.get('edited_shapes',[]))
        untouched=lambda page:[x for x in page['shapes'] if x['id'] not in changed]
        if untouched(original)!=untouched(pg):blockers.append(f'Page {i}: unrelated text changed')
        for lock in event['retained_scope']:
            if lock not in '\n'.join(pg['text']):blockers.append(f'Page {i}: protected span missing {lock}')
