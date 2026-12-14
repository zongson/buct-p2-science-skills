"""Paper-to-talk: audit quantitative statements against the cited source subset."""
from build import rebuild
from render import compact
import re, json
NAME='paper-to-evidence-talk'
compose=rebuild

def needs_start(plan):return False

def prepare(plan,start,target):
    for i,p in enumerate(plan['slides'],1):
        if not p.get('title'):raise ValueError(f'Page {i} needs a claim title')
        if p.get('notes','').strip()==p['title'].strip():
            raise ValueError(f'Page {i}: use notes to explain evidence or transition')
        if any(p.get(k) for k in ('figure','figures','table')) and not p.get('caption'):
            raise ValueError(f'Page {i}: identify the source and units in a caption')

def enrich(p,record,inv):
    matched=[]
    for src in record['sources']:
        if 'file' not in src:continue
        row=inv[src['file'].replace('\\','/')]
        if src.get('page') and 'pages' in row:matched.append(row['pages'][src['page']-1])
        elif 'text' in row:matched.append(json.dumps(row['text'],ensure_ascii=False))
        elif 'pages' in row:matched.extend(row['pages'])
    candidate=' '.join(json.dumps(p.get(k,''),ensure_ascii=False) for k in ['title','body','table','notes','caption','claim'])
    numbers=r'(?<![\d.])[−+\-]?\d+(?:[.,]\d+)*(?:[eE][+\-]?\d+)?%?'
    values=lambda s:set(re.findall(numbers,s.replace('−','-')))
    record['numbers_for_review']=sorted(values(candidate)-values('\n'.join(matched)))
    record['evidence_type']=p.get('kind','check source provenance')
    record['visual_source']=p.get('caption','')
    record['transition']=p.get('transition','')
    record['reading_note']='Lexical number check only. Verify the comparator, unit, denominator, direction and uncertainty against the original.'

def validate(plan,start,actual,events,blockers):
    for ev in events:
        if ev['numbers_for_review']:
            ev['layout_warnings'].append('Verify numbers absent from cited text, including values transcribed from plots and derived values.')
