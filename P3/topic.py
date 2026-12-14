"""Map old pages into actual target layouts. Audit source conservation and inherited parts."""
from native import *
from build import rebuild
from collections import Counter
NAME='master-aware-deck-transfer'
compose=rebuild

def needs_start(plan):
    return plan.get('mode','adapt')!='generate'

def prepare(plan,start,target):
    if plan.get('mode','adapt')=='generate':return
    original=pages(start)
    used=[]
    for i,page in enumerate(plan['slides'],1):
        idx=page.setdefault('from',i)
        if not isinstance(idx,int) or not 1<=idx<=len(original):
            raise ValueError(f'Page {i}: invalid source page {idx}')
        used.append(idx)
        item=original[idx-1]
        titles=[s for s in item['shapes'] if s['slot'] in ('title','ctrTitle')]
        title=titles[0] if titles else next(iter(item['shapes']),None)
        if not title and not page.get('title'):raise ValueError(f'Page {idx} needs a manually restored title')
        if title:
            page.setdefault('title',title['text'][0])
            body=[t for s in item['shapes'] for j,t in enumerate(s['text']) if not (s is title and not j)]
            page.setdefault('body',body)
        if len(item['tables'])>1:
            raise ValueError(f'Page {idx} has multiple tables. Map explicitly with a native table editor.')
        if item['tables']:
            page.setdefault('table',[['\n'.join(cell) for cell in row] for row in item['tables'][0]])
        if item['charts']:
            raise ValueError(f'Page {idx} has a chart. Transfer its chart, workbook and relationships via native editing. Do not flatten it.')
        if item['pictures'] and not page.get('figure') and not page.get('figures'):
            page['figures']=item['pictures']
        page.setdefault('preserve_text',True)
        page.setdefault('preserve_notes',bool(item['notes']))
        if (not page['preserve_text'] or (item['notes'] and not page['preserve_notes'])) and not page.get('change'):
            raise ValueError(f'Page {idx}: explicitly document any permitted changes')
        page.setdefault('notes',item['notes'])
        page.setdefault('change',f'Transfer original page {idx} into target layout and verify content')
        page['source_layout']=item['layout']
        page['source_size_emu']=dimensions(start)
    if sorted(used)!=list(range(1,len(original)+1)) and not plan.get('selection_reason'):
        raise ValueError('Missing or repeated input slide. Specify selection_reason only when authorized by the work order.')

def enrich(p,record,inv):
    record.update(source_layout=p.get('source_layout'),source_size_emu=p.get('source_size_emu'),
                  requested_layout=p.get('layout'),preserve_text=p.get('preserve_text'),
                  preserve_notes=p.get('preserve_notes'),figure_source=p.get('figure') or p.get('figures',[]))

def validate(plan,start,actual,events,blockers):
    for ev,pg in zip(events,actual):
        n=pg['page']
        ev['native_placeholder_types']=[s['slot'] for s in pg['shapes'] if s['slot']]
        if not ev['native_placeholder_types']:
            ev['layout_warnings'].append('No editable text placeholders inherited. Check blank or custom layout.')
        if ev.get('source_page'):
            src=pages(start)[ev['source_page']-1]
            old=[digest(start[k]) for k in src['pictures']]
            ev['source_image_hashes']=old
            ev['same_image_payloads']=Counter(old)==Counter(ev['figures'])
            if not ev['same_image_payloads']:
                blockers.append(f'Page {n}: source media differ. Inspect roles, crops and intended replacements.')
            ev['nonempty_text_count']=[len(src['text']),len(pg['text'])]
            ev['source_order_equal']=src['text']==pg['text']
            if not ev['source_order_equal']:
                ev['layout_warnings'].append('Review layout reading order or permitted edits against source')
    requested=plan.get('consistency_groups',[])
    for group in requested:
        names={events[i-1]['layout'] for i in group}
        if len(names)>1:blockers.append(f'Inconsistent required layouts on {group}')
