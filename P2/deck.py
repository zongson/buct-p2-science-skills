#!/usr/bin/env python3
"""Scan → build → review. Relative input paths are confined to the case root."""
import argparse, json, sys, time, hashlib, platform, traceback
from pathlib import Path
from native import package, pages, layouts, dimensions, digest, save
from build import source_path, inspect_deck
from render import office, extract, review, compact
import topic

def load(path):
    return json.loads(path.read_text('utf-8-sig'))

def write(path,value):
    path.parent.mkdir(exist_ok=True,parents=True)
    temp=path.with_suffix('.tmp')
    temp.write_text(json.dumps(value,ensure_ascii=False,indent=2,allow_nan=False)+'\n',encoding='utf8')
    temp.replace(path)

def fingerprint(path):
    h=hashlib.sha256()
    with path.open('rb') as f:
        for b in iter(lambda:f.read(1024*1024),b''):h.update(b)
    return h.hexdigest()

def inventory(root):
    found={}
    for path in sorted(root.rglob('*')):
        if not path.is_file() or path.is_symlink() or root not in path.resolve().parents:continue
        key=path.relative_to(root).as_posix()
        row=found[key]=dict(bytes=path.stat().st_size,sha256=fingerprint(path))
        try:
            ext=path.suffix.lower()
            if ext=='.pptx':
                f=package(path)
                row.update(size_emu=dimensions(f),layouts=layouts(f),slides=pages(f))
            elif ext=='.pdf':
                row['pages']=extract(path)
                row['empty_text_pages']=[i for i,t in enumerate(row['pages'],1) if not t.strip()]
            elif ext in ('.md','.txt','.json','.csv','.tsv','.tex') and path.stat().st_size<10_000_000:
                data=path.read_text('utf-8-sig')
                row['text']=json.loads(data) if ext=='.json' else data
        except Exception as exc:row['read_error']=str(exc)
    return found

def find(root,name,explicit=None):
    if explicit:return source_path(root,explicit)
    matches=list(root.rglob(name))
    if len(matches)!=1:raise ValueError(f'Expected one {name}, found {len(matches)}. Set explicit relative path in plan.')
    return source_path(root,matches[0].relative_to(root))

def resolve_sources(page,root,inv):
    checks=[]
    for s in page['sources']:
        if isinstance(s,str):
            checks.append(dict(locator=s,anchor='manual'))
            continue
        which=s['file'].replace('\\','/')
        source_path(root,which)
        info=inv[which]
        anchor=s.get('quote','')
        area=s.get('page')
        if area is not None:
            values=info.get('pages',info.get('slides',[]))
            if type(area)!=int or not 1<=area<=len(values):raise ValueError(f'{which}: page out of range {area}')
            t=values[area-1]
        else:t=info.get('text',info.get('pages',info.get('slides','')))
        raw=t if isinstance(t,str) else json.dumps(t,ensure_ascii=False)
        if not s.get('where') and area is None:raise ValueError(f'{which} missing where or page')
        if anchor and compact(anchor) not in compact(raw):
            raise ValueError(f'Quote not found in {which} page {area}: {anchor[:120]}. Inspect extraction and retain exact source or use a manual locator for graphics.')
        checks.append(dict(**s,anchor='found' if anchor else 'manual',sha256=info['sha256']))
    return checks

def requirements(contract):
    if isinstance(contract,dict):
        if isinstance(contract.get('required'),list):return contract['required']
        if isinstance(contract.get('fields'),(list,dict)):contract=contract['fields']
        if isinstance(contract,dict):return list(contract)
    return [x if isinstance(x,str) else x.get('name') for x in contract or []]

def execute(a):
    t=time.monotonic()
    root=a.input.resolve()
    out=a.output.resolve()
    if root==out or root in out.parents:raise ValueError('Use a separate output folder outside the case')
    out.mkdir(parents=True,exist_ok=True)
    case=load(root/'case.json')
    plan=load(a.plan)
    result=dict(case_id=case['case_id'],status='partial',editable_source=None,export_artifact=None,content_map=[],
                compliance_checks={},exceptions=list(plan.get('exceptions',[])),uncertainties=plan.get('uncertainties',[]))
    result_path=out/'result.json'
    checks=result['compliance_checks']
    blockers=[]
    result['review_pending']=True
    write(result_path,result)
    def checkpoint():
        checks['elapsed_seconds']=round(time.monotonic()-t,3)
        result['unresolved']=blockers
        write(result_path,result)
    try:
        inv=inventory(root)
        checks['input_sha256']={k:x['sha256'] for k,x in inv.items()}
        checks['runtime']=dict(python=platform.python_version(),tool=topic.NAME,version='1.0',
                               files={p.name:fingerprint(p) for p in Path(__file__).parent.glob('*.py')})
        order_file=list(root.rglob('slide-workorder.json'))
        order=load(order_file[0]) if len(order_file)==1 else {}
        order=order if isinstance(order,dict) else {}
        target_path=find(root,'target-template.pptx',plan.get('template'))
        target=package(target_path)
        start=None
        if plan.get('start') or topic.needs_start(plan):
            start=package(find(root,'starting-deck.pptx',plan.get('start')))
        topic.prepare(plan,start,target)
        slide_count=len(plan['slides'])
        if slide_count<1:raise ValueError('Empty plan')
        prescribed=order.get('slide_count',order.get('total_slides',plan.get('count')))
        if str(prescribed).isdigit() and slide_count!=int(prescribed):
            raise ValueError(f'Required {prescribed} slides, received {slide_count}')
        total=sum(s['sec'] for s in plan['slides'])
        expected=order.get('total_seconds',plan.get('seconds'))
        if expected is not None and str(expected).isdigit() and total!=int(expected):
            raise ValueError(f'Expected {expected} seconds. Planned {total}.')
        checks.update(slide_count=slide_count,total_seconds=total,audience=plan['audience'],
                      expected_count=prescribed,expected_seconds=expected,template_sha256=fingerprint(target_path))
        events=[]
        for i,p in enumerate(plan['slides'],1):
            if not p.get('sources') or not p.get('role') or not p.get('notes','').strip() or p['sec']<=0:
                raise ValueError(f'Page {i} needs sources, role, spoken notes and positive sec')
            if not isinstance(p['sources'],list):raise ValueError(f'Page {i} sources must be a list')
            evidence=resolve_sources(p,root,inv)
            record=dict(slide=i,role=p['role'],claim=p.get('claim') or p.get('title'),sources=evidence,seconds=p['sec'],
                notes=p['notes'],change=p.get('change','Created from sources'),uncertainty=p.get('uncertainty',''),
                layout_warnings=[])
            topic.enrich(p,record,inv)
            events.append(record)
        result['content_map']=events
        write(out/'plan.json',plan)
        checkpoint()
        data=topic.compose(root,target,start,plan,events)
        source=out/'presentation.pptx'
        save(data,source)
        result['editable_source']=source.name
        checks['pptx_sha256']=fingerprint(source)
        checkpoint()
        actual,issues=inspect_deck(source,target,start,plan,events)
        blockers.extend(issues)
        checks['target_inheritance']=all(e['target_inheritance'] for e in events)
        checks['native_text_shapes']=sum(e['native_text_shapes'] for e in events)
        checks['notes_count']=sum(bool(x['notes']) for x in actual)
        topic.validate(plan,start,actual,events,blockers)
        checkpoint()
        engine=office(source,a.renderer)
        pdf=source.with_suffix('.pdf')
        result['export_artifact']=pdf.name
        checks['renderer']=engine
        checks['pdf_sha256']=fingerprint(pdf)
        checkpoint()
        blockers.extend(review(pdf,actual,events))
        checks['render_text_review']=True
        result['sources']=checks['input_sha256']
        result['change_log']=[dict(slide=r['slide'],change=r['change'],removed=r.get('removed',[]),added=r.get('added',[])) for r in events]
        for key,value in plan.get('extra',{}).items():
            if key in result:raise ValueError(f'Do not override existing result field {key}')
            result[key]=value
        missing=[k for k in requirements(case.get('output_contract')) if k and k not in result]
        if missing:blockers.append(f'Unmapped output_contract keys: {missing}. Supply plan.extra or adapt output types to the exact contract.')
        write(out/'content-map.json',events)
        write(out/'changes.json',result['change_log'])
    except Exception as exc:
        blockers.append(f'{type(exc).__name__}: {exc}')
        checkpoint()
        raise
    checkpoint()
    print(json.dumps(dict(output=str(out),pages=slide_count,seconds=total,blockers=blockers,review='Inspect the PDF, evidence and warnings. Run finish only after review.'),ensure_ascii=False))
    return int(bool(blockers))

def finish(a):
    path=a.output/'result.json'
    result=load(path)
    if result.get('unresolved') or result['exceptions']:
        raise ValueError('Unresolved checks or exceptions remain. Correct and rebuild or keep partial.')
    for key,kind in [('editable_source','pptx'),('export_artifact','pdf')]:
        if fingerprint(source_path(a.output,result[key]))!=result['compliance_checks'][kind+'_sha256']:
            raise ValueError(f'{kind} changed. Rebuild and review the current version.')
    if not a.review.strip():raise ValueError('Specify the actual review performed')
    result.update(status='success',review_pending=False,review=a.review)
    write(path,result)
    print(f'Updated {path}')

def main():
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest='action',required=True)
    s=sub.add_parser('scan')
    s.add_argument('input',type=Path)
    s.add_argument('report',type=Path)
    b=sub.add_parser('build')
    b.add_argument('input',type=Path)
    b.add_argument('plan',type=Path)
    b.add_argument('output',type=Path)
    b.add_argument('--renderer',default='auto',choices=('auto','none','powerpoint'))
    f=sub.add_parser('finish')
    f.add_argument('output',type=Path)
    f.add_argument('review')
    a=p.parse_args()
    if a.action=='scan':
        data=inventory(a.input.resolve())
        write(a.report,data)
        print(json.dumps({k:{'bytes':v['bytes'],'pages':len(v.get('pages',v.get('slides',[]))),
                                  'error':v.get('read_error')} for k,v in data.items()},ensure_ascii=False))
    elif a.action=='build':return execute(a)
    else:finish(a)

if __name__=='__main__':
    try:sys.exit(main())
    except Exception as exc:
        print(type(exc).__name__,str(exc),file=sys.stderr)
        sys.exit(2)
