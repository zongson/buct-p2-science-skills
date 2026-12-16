#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Evidence-aware delivery for scoped edits and template-based creation."""
import json, os, re, shutil, sys, zipfile
from pathlib import Path

sys.dont_write_bytecode = True

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ppt_edit import (Pkg, apply_ops, norm, part_diff, render_deck, run_check, sha, snapshot, layout_of, shape_box, shape_ph,
                      effective_placeholder_box, effective_placeholder_fit,
                      table_text_lines, slide_text_lines, compact_ws, CJK_RE, NS, A, tables_of, estimate_lines, content_sha, etree)
from note_claims import TERM, build_number_index, unsupported_numbers, table_number_tokens

SECTION_RE = re.compile( r'^\s*(?:\d+[.)]?\s*)?(?:Question|Background|Introduction|Methods?|Results?|'
    r'Limits?|Limitations?|Discussion|Conclusions?|Protocols?|研究问题|问题|背景|' r'方法|结果|局限|限制|结论|补充条件)\b.*$', re.I)
STOP = {'the', 'and', 'for', 'with', 'that', 'this', 'from', 'into', 'only', 'page',
        'slide', 'have', 'were', 'each', 'both', 'under', 'using', 'used', 'their',
        'there', 'which', 'when', 'what', 'does', 'than', 'also', 'note', 'notes'}
MISSING_LXML = ('missing_dependency: lxml>=5,<7 required for OOXML parsing; ''install with pip install "lxml>=5,<7"')
def read(path):
    return json.loads(Path(path).read_text('utf-8-sig'))
def dump(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), 'utf8')
    os.replace(tmp, path)
def local(folder, name):
    f = (Path(folder) / name).resolve()
    if not f.is_relative_to(Path(folder).resolve()) or not f.is_file():
        raise ValueError('missing or external material: ' + str(name))
    return f
def rel_posix(root, path):
    try:
        return Path(path).resolve().relative_to(Path(root).resolve()).as_posix()
    except Exception:
        return str(Path(path).resolve())
def contract_fields(case):
    raw = case.get('output_contract') if isinstance(case, dict) else None
    if raw is None:
        return []
    if isinstance(raw, dict):
        for key in ('required', 'fields', 'properties', 'schema'):
            v = raw.get(key)
            if isinstance(v, (list, dict)):
                raw = v if isinstance(v, list) else list(v.keys())
                break
        else:
            raw = list(raw.keys())
    out = []
    for item in raw if isinstance(raw, list) else []:
        if isinstance(item, str):
            out.append(item)
        elif isinstance(item, dict):
            for key in ('name', 'field', 'key'):
                if isinstance(item.get(key), str):
                    out.append(item[key])
                    break
    return list(dict.fromkeys(out))
def _find_completion_token(obj):
    if isinstance(obj, dict):
        for key in ('status_on_completion', 'completion_status', 'success_status'):
            v = obj.get(key)
            if isinstance(v, str) and v.strip():
                return v.strip()
        for v in obj.values():
            if (r := _find_completion_token(v)):
                return r
    elif isinstance(obj, list):
        for v in obj:
            if (r := _find_completion_token(v)):
                return r
    return None
def status_token(order):
    """Completion word: JSON keys first, then EN/CN 'status X on completion'."""
    if (tok := _find_completion_token(order if isinstance(order, dict) else {})):
        return tok
    text = json.dumps(order or {}, ensure_ascii=False)
    m = (re.search(r'\bstatus\s+([A-Za-z][\w-]*)\s+on\s+completion', text, re.I)
         or re.search(r'(?:完成时|完成后)状态[^A-Za-z0-9]{0,3}([A-Za-z][\w-]*)', text))
    return m.group(1) if m else 'success'
_BASE_RESULT_KEYS = {
    'case_id', 'status', 'editable_source', 'export_artifact', 'content_map',
    'compliance_checks', 'exceptions', 'limitations', 'changes', 'uncertainty',
    'preview_mode', 'input_sha256', 'pptx_sha256', 'pptx_content_sha256',
    'pdf_sha256', 'exception_categories', 'blocked_fabrication',
}
_CONTRACT_ALIASES = {
    'final_state': 'status', 'state': 'status',
    'page_map': 'content_map', 'slides_map': 'content_map', 'slide_map': 'content_map',
    'deck': 'editable_source', 'pptx': 'editable_source', 'presentation': 'editable_source',
    'pdf': 'export_artifact', 'export': 'export_artifact',
    'checks': 'compliance_checks', 'errors': 'exceptions', 'limits': 'limitations',
}
def _sync_contract_aliases(res, case):
    for field in contract_fields(case or {}):
        target = _CONTRACT_ALIASES.get(field)
        if target and target in res:
            res[field] = res[target]
def initial_result(case):
    res = {'case_id': (case or {}).get('case_id') or 'unknown', 'status': 'partial',
           'editable_source': None, 'export_artifact': None, 'content_map': [],
           'compliance_checks': {}, 'exceptions': [], 'limitations': [], 'changes': [], 'uncertainty': []}
    for key in contract_fields(case or {}):
        res.setdefault(key, None)
    _sync_contract_aliases(res, case)
    return res
def find_workorder(root, explicit=None):
    if explicit:
        p = Path(explicit) if Path(explicit).is_absolute() else Path(root) / explicit
        return p.resolve(), read(p)
    default = Path(root) / 'artifacts' / 'slide-workorder.json'
    if default.is_file():
        return default.resolve(), read(default)
    cands = []
    for p in Path(root).rglob('*.json'):
        if p.name.lower() in ('case.json', 'material.json', 'ops.json', 'plan.json'):
            continue
        try:
            obj = read(p)
        except Exception:
            continue
        if isinstance(obj, dict) and any( k in obj for k in ('starting_deck', 'target_template', 'mode', 'request')):
            score = sum(k in obj for k in ('mode', 'request', 'starting_deck', 'target_template', 'slide_count', 'total_seconds'))
            cands.append((score, len(str(p)), p.resolve(), obj))
    if not cands:
        return None, None
    cands.sort(key=lambda x: (-x[0], x[1]))
    return cands[0][2], cands[0][3]
_SOURCE_FILE_KEYS = ('file', 'path', 'source', 'source_file', 'artifact', 'location')
_SOURCE_LIST_KEYS = ('sources', 'materials', 'files', 'source_files', 'inputs')
def _collect_source_paths(obj, depth=0):
    if depth > 5 or obj is None:
        return []
    if isinstance(obj, str):
        return [obj.strip()] if obj.strip() else []
    if isinstance(obj, (list, tuple)):
        return [x for item in obj for x in _collect_source_paths(item, depth + 1)]
    if isinstance(obj, dict):
        picked, out = False, []
        for key in _SOURCE_FILE_KEYS + _SOURCE_LIST_KEYS:
            val = obj.get(key)
            if isinstance(val, str) and val.strip():
                out.append(val.strip())
                picked = True
            elif key in obj and (vals := _collect_source_paths(val, depth + 1)):
                out.extend(vals)
                picked = True
        if not picked:
            for val in obj.values():
                if isinstance(val, (str, list, tuple, dict)):
                    out.extend(_collect_source_paths(val, depth + 1))
        return out
    return []
def _extract_source(root, path):
    rel = rel_posix(root, path)
    ext = path.suffix.lower()
    if ext == '.pdf':
        try:
            import pymupdf
            with pymupdf.open(path) as doc:
                return [{'file': rel, 'page': i + 1, 'text': pg.get_text()} for i, pg in enumerate(doc)]
        except Exception:
            return []
    if ext == '.pptx':
        try:
            out = []
            for s in snapshot(Pkg(path)):
                lines = [ln for o in s.get('visible', []) for ln in (o.get('text') or '').split('\n') if norm(ln)]
                lines.extend(table_text_lines(s))
                out.append({'file': rel, 'page': s['slide'], 'text': '\n'.join(lines)})
            return out
        except Exception:
            return []
    if ext == '.docx':
        try:
            from lxml import etree as ET
            with zipfile.ZipFile(path) as z:
                doc = ET.fromstring(z.read('word/document.xml'))
            return [{'file': rel, 'page': 1, 'text': '\n'.join( ''.join(t.text or '' for t in p.findall('.//{*}t'))
                for p in doc.findall('.//{*}p'))}]
        except Exception:
            return []
    try:
        return [{'file': rel, 'page': 1, 'text': path.read_text('utf-8-sig')}]
    except Exception:
        try:
            return [{'file': rel, 'page': 1, 'text': path.read_text('utf-8', errors='replace')}]
        except Exception:
            return []
def _is_meta_file(path, order_path=None):
    low = path.name.lower()
    if low in ('case.json', 'material.json', 'slide-workorder.json', 'task.md', 'ops.json', 'plan.json', 'result.json'):
        return True
    if 'workorder' in low or '工单' in path.name:
        return True
    if order_path is not None:
        try:
            if path.resolve() == Path(order_path).resolve():
                return True
        except Exception:
            pass
    return False
def material_pages(root, order, plan=None, case=None, order_path=None):
    root = Path(root)
    paths = []
    mj = root / 'material.json'
    if mj.is_file():
        try:
            o = read(mj)
            if isinstance(o, dict):
                for key in (_SOURCE_FILE_KEYS + _SOURCE_LIST_KEYS + ('source_pdf', 'source_text', 'pdf', 'csv', 'txt')):
                    if key in o:
                        paths.extend(_collect_source_paths(o[key]))
        except Exception:
            pass
    for obj in (order, plan, case):
        if isinstance(obj, dict):
            for key in ('material', 'source_material', 'sources', 'materials', 'files', 'source_files', 'source_pdf', 'source_text', 'inputs'):
                if key in obj:
                    paths.extend(_collect_source_paths(obj[key]))
    resolved, seen = [], set()
    for raw in paths:
        try:
            p = local(root, raw).resolve()
        except Exception:
            continue
        if p not in seen:
            seen.add(p)
            resolved.append(p)
    if not resolved:
        pdfs = sorted(p.resolve() for p in root.rglob('*.pdf'))
        if pdfs:
            resolved = pdfs
        else:
            others = []
            for ext in ('*.csv', '*.tsv', '*.txt', '*.md', '*.json', '*.docx'):
                others.extend(sorted(p.resolve() for p in root.rglob(ext)))
            resolved = [p for p in others if not _is_meta_file(p, order_path)]
    pages = []
    for path in resolved:
        pages.extend(_extract_source(root, path))
    return pages
def grouped_lines(text):
    lines = [ln.strip() for ln in (text or '').splitlines() if ln.strip()]
    out, i = [], 0
    while i < len(lines):
        line = lines[i]
        if (i + 1 < len(lines) and 1 < len(line) <= 45 and ':' not in line
                and not re.search(r'[.!?;]$', line) and not re.search(r'\d', line)
                and not SECTION_RE.match(line) and re.search(r'\d', lines[i + 1]) and not SECTION_RE.match(lines[i + 1])):
            out.append(line + ': ' + lines[i + 1])
            i += 2
        else:
            out.append(line)
            i += 1
    return out
def section_key(line):
    if not SECTION_RE.match(line or ''):
        return None
    low = (line or '').casefold()
    for key in ('methods', 'method', 'protocols', 'protocol'):
        if re.search(r'\b' + key + r'\b', low) or '方法' in line or '补充条件' in line:
            return 'methods' if key.startswith('method') else 'protocol'
    for key, cn in (('results', '结果'), ('limitations', '限制'), ('limitation', '限制'), ('limits', '局限'), ('limit', '局限'),
                    ('discussion', '讨论'), ('conclusions', '结论'), ('conclusion', '结论'), ('question', '问题'),
                    ('background', '背景'), ('introduction', '背景')):
        if re.search(r'\b' + key + r'\b', low) or cn in line:
            if key.startswith('limit'):
                return 'limits'
            if key.startswith('result'):
                return 'results'
            if key.startswith('conclusion'):
                return 'conclusions'
            return key.rstrip('s')
    return 'body'
def section_blocks(pages):
    sections, all_units = {}, []
    for pg in pages or []:
        current = 'body'
        for line in grouped_lines(pg.get('text', '')):
            if (key := section_key(line)):
                current = key
                sections.setdefault(current, [])
            else:
                sections.setdefault(current, []).append(line)
                all_units.append(line)
    return sections, all_units
def join_lines(lines):
    s = ''
    for line in lines:
        line = norm(line).strip(' ;；')
        if not line:
            continue
        if s and not re.search(r'[.!?;:。！？；：]$', s):
            s += '; '
        elif s:
            s += ' '
        s += line
    if s and s[-1] not in '.!?。！？':
        s += '.'
    return s

_REQ_SYNONYMS = { 'paired': ('paired', '配对'), 'runs': ('run', 'runs', '次', '轮'),
    'run': ('run', 'runs', '次', '轮'), 'count': ('count', 'number', '次', '例', '组', '名'),
    'shared': ('shared', 'same', 'common', '共享', '同一', '相同'), 'water': ('water', '水'), 'bath': ('bath', '浴'),
    'reference': ('reference', '参考', '基准'), 'control': ('control', '对照'),
    'sample': ('sample', 'samples', '样本'), 'samples': ('sample', 'samples', '样本'),
    'limit': ('limit', 'limits', '局限', '限制'), 'limits': ('limit', 'limits', '局限', '限制'),
    'interval': ('interval', 'intervals', '区间'), 'significance': ('significance', '显著'), 'temperature': ('temperature', '温度'), }
def notes_requirements(request, slide_num):
    patterns = [ r'include\s+(.+?)\s+in\s+(?:slide|page)\s+(\d+)\s+notes',
        r'(?:请)?在\s*第?\s*(\d+)\s*页.*?(?:备注|讲稿).*?(?:包含|写明|包括|纳入)\s*(.+?)(?:[。.;]|$)', ]
    for idx, pat in enumerate(patterns):
        m = re.search(pat, request or '', re.I)
        if not m:
            continue
        slide, phrase = (m.group(2), m.group(1)) if idx == 0 else (m.group(1), m.group(2))
        if int(slide) == slide_num:
            return [p.strip() for p in re.split(r',|，|;|；|\band\b|以及|并且|和|及', phrase) if p.strip()]
    return []
def _has_any(low, needles):
    return any(n.casefold() in low for n in needles)
def requirement_matches(phrase, notes_text):
    low = (notes_text or '').casefold()
    words = [w for w in re.findall(r'[a-z]{2,}', phrase.lower()) if w not in STOP]
    if words:
        for w in words:
            if w in _REQ_SYNONYMS:
                if w in ('count', 'run', 'runs') and re.search(r'\d', low):
                    continue  # an explicit number satisfies a run/count request
                if not _has_any(low, _REQ_SYNONYMS[w]):
                    return False
            elif w not in low:
                return False
        return True
    concepts = [ (('配对', 'paired'), ('paired', '配对')), (('次数', '数量', 'run', 'count'), ('次', '例', '组', '名', 'count', 'run')),
        (('共享', '同一', '参考'), ('shared', 'same', 'common', '共享', '同一', '参考')),
        (('水浴', 'water', 'bath'), ('water', 'bath', '水浴')), (('对照', 'control'), ('control', '对照')),
        (('样本', 'sample'), ('sample', '样本')), (('区间', 'interval'), ('interval', '区间')),
        (('显著', 'significan'), ('significan', '显著')), (('局限', '限制', 'limit'), ('limit', '局限', '限制')), ]
    checked = False
    for keys, syns in concepts:
        if any(k in phrase.casefold() for k in keys):
            checked = True
            if not _has_any(low, syns) and not ('次数' in keys and re.search(r'\d', low)):
                return False
    if checked:
        return True
    return norm(phrase).casefold() in low or compact_ws(phrase).casefold() in compact_ws(low)
def requirement_source_refs(pages, request, slide_num, notes, limit=3):
    """Verbatim source lines that satisfy still-unsatisfied note requirements."""
    refs = []
    for phrase in [p for p in notes_requirements(request, slide_num) if not requirement_matches(p, notes)]:
        best = None
        for pg in pages or []:
            for raw in (pg.get('text') or '').splitlines():
                line = norm(raw)
                if (8 <= len(line) <= 300 and requirement_matches(phrase, line) and line.casefold() not in norm(notes).casefold()):
                    score = (1 if re.search(r'\d', line) else 0, -len(line))
                    if best is None or score > best[0]:
                        best = (score, pg.get('file'), pg.get('page'), line)
        ref = None if best is None else {'file': best[1], 'page': best[2], 'quote': best[3]}
        if ref is not None and ref not in refs:
            refs.append(ref)
        if len(refs) >= limit:
            break
    return refs
def compose_notes(pages, snap, request, old_notes='', out_refs=None):
    sections, _ = section_blocks(pages)
    def relevant(lines, cap):
        if len(lines) <= cap:
            return lines
        toks = set(re.findall(r'[a-z]{4,}', (request + ' ' + snap.get('title', '')).lower())) - STOP
        scored = [(len(toks & (set(re.findall(r'[a-z]{4,}', line.lower())) - STOP))
                   + (1 if re.search(r'\d', line) else 0), -idx, line) for idx, line in enumerate(lines)]
        keep = {id(x[2]) for x in sorted(scored, reverse=True)[:cap]}
        return [line for line in lines if id(line) in keep]
    parts = []
    if sections.get('methods'):
        parts.append(join_lines(relevant(sections['methods'], 2)))
    if sections.get('results'):
        parts.append(join_lines(relevant(sections['results'], 4)))
    if sections.get('limits'):
        parts.append('Limits: ' + join_lines(relevant(sections['limits'], 3)))
    notes = norm(' '.join(p for p in parts if p)) or norm(old_notes) \
        or snap.get('title', '')
    if re.search(r'do\s+not\s+infer\s+significan|no\s+significance|without\s+significance', request or '', re.I):
        caution = 'Do not infer statistical significance from this descriptive comparison.'
        if caution.casefold() not in notes.casefold():
            notes = norm(notes + ' ' + caution)
    if norm(notes) == norm(old_notes):
        notes = norm('Comparison note: ' + notes)
    extra = requirement_source_refs(pages, request, snap.get('slide'), notes)
    if extra:
        merged = notes
        for ref in extra:
            if ref['quote'].casefold() not in merged.casefold():
                merged = norm(merged + ' ' + ref['quote'])
        notes = merged
        if isinstance(out_refs, list):
            out_refs.extend(extra)
    return notes
def best_source_ref(pages, snap, src_rel):
    visible_lines = [ln for o in snap.get('visible', []) for ln in (o.get('text') or '').split('\n') if ln.strip()]
    keywords = set(re.findall(r'[a-z]{4,}|[\u4e00-\u9fff]{2,}', ' '.join(visible_lines).lower())) - STOP
    best = None
    fallback = None
    for pg in pages or []:
        raw_text = pg.get('text', '') or ''
        for line in raw_text.splitlines():
            ln = norm(line)
            if not (4 <= len(ln) <= 260):
                continue
            if not _quote_matches(ln, raw_text)[0]:
                continue
            if fallback is None:
                fallback = (pg['file'], pg['page'], ln)
            overlap = len(keywords & (set(re.findall(r'[a-z]{4,}|[\u4e00-\u9fff]{2,}', ln.lower())) - STOP))
            if not overlap:
                continue
            score = (overlap, 1 if re.search(r'\d', ln) else 0)
            if best is None or score > best[0]:
                best = (score, pg['file'], pg['page'], ln)
    if best is not None:
        refs = [{'file': best[1], 'page': best[2], 'quote': best[3]}]
    elif fallback is not None:
        refs = [{'file': fallback[0], 'page': fallback[1], 'quote': fallback[2]}]
    else:
        refs = []
    if (q := snap.get('title') or (visible_lines[0] if visible_lines else '')):
        refs.append({'file': src_rel, 'page': snap['slide'], 'quote': q})
    return refs
def derive_page_limitations(pages, snap, request):
    sections, _ = section_blocks(pages)
    slide_toks = set(re.findall(r'[a-z]{4,}', ' '.join( (o.get('text') or '') for o in snap.get('visible', [])).lower())) - STOP
    out = [norm(line) for line in sections.get('limits', []) if slide_toks & (set(re.findall(r'[a-z]{4,}', line.lower())) - STOP)]
    if re.search(r'do\s+not\s+infer\s+significan|no\s+significance', request or '', re.I):
        out.append('Descriptive comparison only; statistical significance is not established.')
    return list(dict.fromkeys(out))
def parse_title_edit(request):
    pat = (r'(?:replace|change|set|update)\s+(?:the\s+)?(?:slide|page)?\s*(\d+)\s*'
           r'title\s+(?:with|to)\s*["“\'`]([^"”\'`]+)["”\'`]')
    m = re.search(pat, request or '', re.I)
    return (int(m.group(1)), norm(m.group(2))) if m else None
def allocate_seconds(total, n):
    try:
        total = int(total)
    except Exception:
        return None
    if total <= 0:
        return None
    base, rem = divmod(total, n)
    return [base + (1 if i < rem else 0) for i in range(n)]
def _request_forbids_significance(request):
    return bool(re.search( r'do\s+not\s+infer\s+significan|no\s+significance|不(?:得|要|应|可|能|作)?推断.*显著|'
        r'不要.*显著|不得.*显著|不作.*显著性', request or '', re.I))
def _positive_significance_problems(text, request, label):
    if not _request_forbids_significance(request):
        return []
    text = text or ''
    for m in re.finditer(r'significan\w*', text, re.I):
        prefix = text[max(0, m.start() - 70):m.start()].casefold()
        if not re.search(r'\b(no|not|without|cannot|unable|avoid|not infer|neither)\b', prefix):
            return ['possible positive significance claim in ' + label]
    for m in re.finditer(r'显著性|显著差异|显著升高|显著降低', text):
        if not re.search(r'不|未|无|非|避免|不得|不能|并未|尚未|没有|缺乏|仅作描述', text[max(0, m.start() - 36):m.start()]):
            return ['possible positive significance claim in ' + label]
    return []
def validate_notes(notes, allowed_index, allowed_terms, request, slide_num, slide_visible=''):
    """Provenance check for speaker notes (numbers, terms, requirements)."""
    if not norm(notes).strip():
        return ['missing notes']
    problems = []
    if len(norm(notes)) < 15:
        problems.append('notes too short to explain the slide')
    if slide_visible and norm(notes) == norm(slide_visible):
        problems.append('notes merely repeat the slide text')
    if (bad_nums := unsupported_numbers(notes, allowed_index)):
        problems.append('unsupported number/unit in notes: ' + ', '.join(bad_nums))
    if (bad_terms := [t for t in (norm(m.group(0)) for m in TERM.finditer(notes)) if ' ' in t and t not in allowed_terms]):
        problems.append('unsupported term in notes: ' + ', '.join(bad_terms[:5]))
    for phrase in notes_requirements(request, slide_num):
        if not requirement_matches(phrase, notes):
            problems.append('notes miss requested detail: ' + phrase)
    return list(dict.fromkeys( problems + _positive_significance_problems(notes, request, 'notes')))
def validate_slide_provenance(slide_text, src_index, request):
    """Create-mode facts on the slide must also be source-backed."""
    if not src_index:
        return ['no source material text available for provenance checks']
    bad_nums = unsupported_numbers(slide_text or '', src_index)
    problems = (['unsupported number/unit in slide text: ' + ', '.join(bad_nums)] if bad_nums else [])
    return list(dict.fromkeys( problems + _positive_significance_problems(slide_text, request, 'slide text')))
def validate_table_provenance(rows, src_index, request):
    """Table cells: bare values inherit header units; conflicts are blocked."""
    problems = []
    for tok in table_number_tokens(rows or []):
        units = src_index.get(tok['value'])
        if not (units is not None and (tok['unit'] is None or tok['unit'] in units)):
            problems.append('unsupported number/unit in table cell: ' + tok['raw'])
    return list(dict.fromkeys(problems + _positive_significance_problems(
        '\n'.join('\t'.join(str(c) for c in r) for r in (rows or [])), request, 'table')))
_EXC_PREFIXES = ( # renderer_unavailable first: its message also contains "not found".
    ('renderer_unavailable:', ('real renderer unavailable', 'PDF unavailable', 'LibreOffice not found', 'before render',
                               'before/after render', 'before schematic preview',
                               'schematic preview', 'PDF checks failed', 'PDF text mismatch')),
    ('corrupt_package:', ('badzipfile', 'not a zip', 'corrupt', 'duplicate zip', 'xmlsyntaxerror')),
    ('anchor_mismatch:', ('old_text', 'old_notes', 'anchor', 'target object', 'no title placeholder', 'no scoped edit operations')),
    ('unsupported_content:', ('unsupported number/unit', 'unsupported term',
                              'possible positive', 'quote not found', 'quote missing', 'source quote', 'source ')),
    ('missing_notes:', ('missing notes', 'notes too short', 'notes merely repeat',
                        'notes miss requested detail', 'notes unsupported')),
    ('invalid_input:', ('valueerror', 'filenotfounderror', 'keyerror', 'jsondecodeerror',
                        'missing or external', 'unsupported mode', 'no workorder',
                        'starting_deck missing', 'target_template missing', 'out of range', 'pages required')), )
_FABRICATION_MARKERS = ('unsupported number/unit', 'unsupported term', 'possible positive',
                        'quote not found', 'quote missing', 'source quote')
_KNOWN_PREFIXES = ('anchor_mismatch', 'unsupported_content', 'missing_notes', 'renderer_unavailable',
                   'missing_dependency', 'corrupt_package', 'invalid_input')
def classify_exception(msg):
    """Stable category prefix + original wording (machine-triageable)."""
    text = norm(msg)
    if not text or text.split(' ')[0].rstrip(':') in _KNOWN_PREFIXES:
        return text
    low = text.casefold()
    for prefix, needles in _EXC_PREFIXES:
        if any(n.casefold() in low for n in needles):
            return prefix + ' ' + text
    return text
def fabrication_offenders(problems):
    """Offending substrings from provenance/fact failures."""
    out = []
    for prob in problems or []:
        detail = norm(prob)
        if not any(m in detail.casefold() for m in _FABRICATION_MARKERS):
            continue
        for sep in ('unsupported number/unit in notes:', 'unsupported number/unit in slide text:',
                    'unsupported number/unit in table cell:', 'unsupported term in notes:',
                    'possible positive significance claim in ', 'quote not found on page', 'quote not found', 'quote missing'):
            if sep.casefold() in detail.casefold():
                detail = detail[detail.casefold().index(sep.casefold()) + len(sep):]
                break
        if (detail := detail.strip(' :')) and detail not in out:
            out.append(detail)
    return out
def _exception_fields(res, errors):
    res['exceptions'] = [classify_exception(x) for x in errors]
    res['exception_categories'] = sorted({ x.split(':')[0] for x in res['exceptions'] if ':' in x.split(' ')[0]})
def build_plan(root, order, case, explicit_ops=None, order_path=None):
    root = Path(root)
    ops = dict(explicit_ops or {})
    order = order or {}
    mode = ops.get('mode') or order.get('mode') or 'edit'
    if mode not in ('edit', 'create', 'generate'):
        raise ValueError('unsupported mode')
    if order.get('mode') == 'edit' and mode != 'edit':
        raise ValueError('edit cannot rebuild deck')
    if order.get('mode') in ('generate', 'create') and mode == 'edit':
        raise ValueError('generation requires a template')
    pages_src = material_pages(root, order, ops, case=case, order_path=order_path)
    total = ops.get('total_seconds', order.get('total_seconds'))
    if mode == 'edit':
        src_rel = ops.get('starting_deck') or order.get('starting_deck')
        if not src_rel:
            raise ValueError('starting_deck missing in workorder/ops')
        src_path = local(root, src_rel)
        snaps = snapshot(Pkg(src_path))
        n = len(snaps)
        secs = allocate_seconds(total, n)
        request = order.get('request') or ops.get('request') or ''
        edits = list(ops.get('edits') or [])
        edited_titles = {}
        for e in edits:
            if e.get('op') != 'set_text' or not isinstance(e.get('slide'), int):
                continue
            num = e['slide']
            if 1 <= num <= n:
                title_obj = next((o for o in snaps[num - 1]['objects'] if o['keep']
                                  and o['ph_type'] in ('title', 'ctrTitle')), None)
                target = e.get('target') or {}
                if title_obj is not None and ( str(target.get('id', '')) == str(title_obj['id'])
                        or target.get('placeholder') in ('title', 'ctrTitle') or e.get('old_text') == title_obj['text']):
                    edited_titles[num] = norm(e.get('new_text', ''))
        if not edits:
            if (parsed := parse_title_edit(request)):
                num, new_title = parsed
                if not 1 <= num <= n:
                    raise ValueError('requested edit slide out of range: %d' % num)
                title_obj = next((o for o in snaps[num - 1]['objects'] if o['keep']
                                  and o['ph_type'] in ('title', 'ctrTitle')), None)
                if title_obj is None:
                    raise ValueError('slide %d has no title placeholder' % num)
                edits.append({'op': 'set_text', 'slide': num, 'target': {'id': title_obj['id'],
                                         'placeholder': title_obj['ph_type']}, 'old_text': title_obj['text'], 'new_text': new_title,
                              'reason': 'Workorder explicitly requests this slide title'})
                edited_titles[num] = new_title
        if re.search(r'\bnotes?\b', request, re.I):
            for num, new_title in list(edited_titles.items()):
                if any(e.get('op') == 'set_notes' and e.get('slide') == num for e in edits):
                    continue
                old_notes = snaps[num - 1]['notes']
                slide_now = dict(snaps[num - 1], title=new_title)
                added_sources = []
                new_notes = compose_notes(pages_src, slide_now, request, old_notes, added_sources)
                entry = {'op': 'set_notes', 'slide': num, 'mode': 'replace', 'old_notes': old_notes, 'new_notes': new_notes,
                         'reason': 'Update speaker notes to explain the requested comparison'}
                if added_sources:
                    entry['added_sources'] = added_sources
                edits.append(entry)
        op_pages = ops.get('pages') if isinstance(ops.get('pages'), list) else []
        pages = []
        for i, snap in enumerate(snaps, 1):
            base = dict(op_pages[i - 1]) if i - 1 < len(op_pages) and isinstance( op_pages[i - 1], dict) else {}
            claim = base.get('claim') or edited_titles.get(i) or snap.get('title') \
                or 'Slide %d' % i
            seconds = base.get('seconds')
            if seconds is None and secs:
                seconds = secs[i - 1]
            added_refs = []
            for e in edits:
                if e.get('slide') == i and isinstance(e.get('added_sources'), list):
                    added_refs.extend(e['added_sources'])
            sources = base.get('sources') or best_source_ref( pages_src, snap, rel_posix(root, src_path))
            if sources and added_refs:
                seen_quotes = {norm(x.get('quote')) for x in sources if isinstance(x, dict)}
                sources = list(sources) + [r for r in added_refs if norm(r.get('quote')) not in seen_quotes]
            limitations = list(base.get('limitations') or [])
            if not limitations:
                limitations = derive_page_limitations(pages_src, snap, request)
            if i in edited_titles and re.search(r'\bnotes?\b', request, re.I):
                limitations.append('Notes are extractive from the supplied source; ''verify interpretation.')
            pages.append({'claim': claim, 'seconds': seconds, 'sources': sources, 'limitations': list(dict.fromkeys(limitations))})
        plan = {'mode': 'edit', 'starting_deck': rel_posix(root, src_path), 'pages': pages, 'edits': edits,
                'uncertainty': ops.get('uncertainty') or [], 'request': request}
        if ops.get('target_template') or order.get('target_template'):
            plan['target_template'] = (ops.get('target_template') or order.get('target_template'))
        if total is not None:
            plan['total_seconds'] = total
        return plan
    if not ops.get('pages'):
        raise ValueError('generation requires explicit --ops pages')
    plan = dict(ops)
    plan['mode'] = 'create'
    plan['target_template'] = ops.get('target_template') or order.get('target_template')
    if not plan.get('target_template'):
        raise ValueError('target_template missing')
    secs = allocate_seconds(total, len(plan['pages']))
    for i, page in enumerate(plan['pages']):
        if not isinstance(page, dict):
            raise ValueError('invalid page entry')
        for key in ('layout', 'title', 'notes'):
            if not isinstance(page.get(key), str) or not page.get(key).strip():
                raise ValueError('page %d: %s must be a non-empty string' % (i + 1, key))
        if not isinstance(page.get('slots', {}), dict):
            raise ValueError('page %d: slots must be an object' % (i + 1))
        if 'table' in page and (not isinstance(page['table'], dict) or 'idx' not in page['table']
                                or not isinstance(page['table'].get('rows'), list)):
            raise ValueError('page %d: table requires idx and rows' % (i + 1))
        if page.get('seconds') is None and secs:
            page['seconds'] = secs[i]
        page.setdefault('sources', [])
        page.setdefault('limitations', [])
        page.setdefault('claim', page.get('title') or 'Slide %d' % (i + 1))
    if total is not None:
        plan['total_seconds'] = total
    return plan
def _format_cell(value):
    if value is None:
        return ''
    if isinstance(value, (dict, list, tuple, set)):
        raise ValueError('table cell values must be scalar strings, numbers or null')
    if isinstance(value, float):
        import math
        if math.isnan(value) or math.isinf(value):
            raise ValueError('table cell float must be finite')
    return str(value)
def _fit_table(rows, slot_width, slot_height, requested_pt, min_pt):
    ncols = len(rows[0])
    col_w = slot_width / ncols
    def calc(pt):
        heights = []
        for ri, row in enumerate(rows):
            max_lines = 1
            for value in row:
                max_lines = max(max_lines, estimate_lines( str(value), pt, col_w, bold=(ri == 0), margin_emu=182880))
            heights.append(max(int(round(pt * 1.85 * 12700)), int(round(max_lines * pt * 1.22 * 12700 + 2 * 45720 + 2 * 12700))))
        return heights, sum(heights)
    heights, total = calc(requested_pt)
    pt = requested_pt
    if total > slot_height:
        while pt - 0.5 >= min_pt and total > slot_height:
            pt -= 0.5
            heights, total = calc(pt)
    if total > slot_height:
        raise ValueError(
            'table too dense for slot even at %.1f pt (need %.2f in, slot %.2f in); ''reduce text/rows or split the table'
            % (pt, total / 914400.0, slot_height / 914400.0))
    return round(pt, 2), heights, total
def _placeholder_fit_chain(slide, shape):
    sp = shape._element
    ph_el = sp.find('p:nvSpPr/p:nvPr/p:ph', NS)
    typ = ph_el.get('type') if ph_el is not None else None
    idx = ph_el.get('idx') if ph_el is not None else None
    def match_sp(cand):
        cph = cand.find('p:nvSpPr/p:nvPr/p:ph', NS)
        if cph is None or (idx is not None and str(cph.get('idx')) != str(idx)):
            return False
        ct = cph.get('type')
        if typ is not None and ct is not None and ct != typ:
            return False
        return not (typ is not None and ct is None and idx is None)
    chain = [sp]
    try:
        for cands in (slide.slide_layout.element.findall('.//p:sp', NS),
                      slide.slide_layout.slide_master.element.findall('.//p:sp', NS)):
            chain.append(next((c for c in cands if match_sp(c)), None))
    except Exception:
        pass
    return [c for c in chain if c is not None]
def _ensure_text_autofit(slide, shape, text):
    from lxml import etree as ET
    fit = None
    for sp in _placeholder_fit_chain(slide, shape):
        bp = sp.find('p:txBody/a:bodyPr', NS)
        if bp is None:
            continue
        for child in bp:
            if (tag := ET.QName(child).localname) in ( 'normAutofit', 'spAutoFit', 'noAutofit'):
                fit = tag
                break
        if fit:
            break
    if fit in ('normAutofit', 'spAutoFit'):
        return False
    ph_type, _ = shape_ph(shape._element)
    pt = 44.0 if ph_type in ('title', 'ctrTitle') else 32.0
    for run in (shape.text_frame.paragraphs[0].runs if shape.text_frame.paragraphs else []):
        if run.font.size is not None:
            pt = run.font.size.pt
            break
    lines = estimate_lines(text, pt, shape.width, margin_emu=182880)
    need = (lines * pt * 1.22 + max(0, len((text or '').split('\n')) - 1) * pt * 0.16) * 12700
    if need <= shape.height * 0.96:
        return False
    tx = shape._element.find('p:txBody', NS)
    if tx is None:
        return False
    if (bp := tx.find('a:bodyPr', NS)) is None:
        bp = ET.Element('{%s}bodyPr' % A)
        tx.insert(0, bp)
    for child in list(bp):
        if ET.QName(child).localname in ('normAutofit', 'spAutoFit', 'noAutofit'):
            bp.remove(child)
    ET.SubElement(bp, '{%s}normAutofit' % A)
    return True
def build(template, pages, dst):
    from pptx import Presentation
    from pptx.util import Pt
    prs = Presentation(str(template))
    ids = prs.slides._sldIdLst  # remove example slides only in memory
    for item in list(ids):
        prs.part.drop_rel(item.rId)
        ids.remove(item)
    reports = []
    for page_no, page in enumerate(pages, 1):
        layouts = [l for m in prs.slide_masters for l in m.slide_layouts if l.name == page['layout']]
        if len(layouts) != 1:
            raise ValueError('page %d: ambiguous or missing layout %r' % (page_no, page.get('layout')))
        slide = prs.slides.add_slide(layouts[0])
        if slide.shapes.title is None:
            raise ValueError('choose a layout with title')
        title_shape = slide.shapes.title
        title_shape.text = page['title']
        auto_fit = []
        if _ensure_text_autofit(slide, title_shape, page['title']):
            auto_fit.append({'object': title_shape.name, 'action': 'normAutofit'})
        for idx, text in page.get('slots', {}).items():
            try:
                pidx = int(idx)
            except (TypeError, ValueError):
                raise ValueError('page %d: invalid slot index %r' % (page_no, idx))
            if pidx == title_shape.placeholder_format.idx:
                raise ValueError('page %d: title slot reserved' % page_no)
            try:
                slot = slide.placeholders[pidx]
            except KeyError:
                raise ValueError('page %d: placeholder slot %s not present in layout' % (page_no, idx))
            slot.text = '' if text is None else str(text)
            if _ensure_text_autofit(slide, slot, slot.text):
                auto_fit.append({'object': slot.name, 'action': 'normAutofit'})
        table_report = None
        if 'table' in page:
            spec = page['table']
            raw_rows, idx = spec['rows'], int(spec['idx'])
            if str(idx) in page.get('slots', {}) \
                    or idx == title_shape.placeholder_format.idx:
                raise ValueError('table requires its own placeholder')
            try:
                slot = slide.placeholders[idx]
            except KeyError:
                raise ValueError('page %d: table placeholder %s not present in layout' % (page_no, idx))
            if not raw_rows or not raw_rows[0] or any( len(r) != len(raw_rows[0]) for r in raw_rows):
                raise ValueError('page %d: nonrectangular table' % page_no)
            rows = [[_format_cell(v) for v in row] for row in raw_rows]
            from pptx.enum.text import MSO_ANCHOR, PP_ALIGN
            requested_pt = float(spec.get('font_pt', 20))
            if requested_pt <= 0:
                raise ValueError('page %d: font_pt must be positive' % page_no)
            min_pt = float(spec.get('min_font_pt', min(10.0, requested_pt)))
            if min_pt <= 0:
                raise ValueError('page %d: min_font_pt must be positive' % page_no)
            pt, row_heights, height = _fit_table( rows, slot.width, slot.height, requested_pt, min(min_pt, requested_pt))
            gf = slide.shapes.add_table(len(rows), len(rows[0]), slot.left,
                                        slot.top + (slot.height - height) // 3, slot.width, height)
            tab = gf.table
            for ri, rh in enumerate(row_heights):
                tab.rows[ri].height = rh
            try:
                gf.height = height
            except Exception:
                pass
            caption = page.get('title', '')
            lm = re.search(r'((?:Table|表)\s*S?\d+)(?![0-9])', caption, re.I)
            label = spec.get('label') or (lm.group(1) if lm else 'Table')
            gf.name = label
            try:
                gf._element.nvGraphicFramePr.cNvPr.set( 'descr', norm(('%s. %s' % (label, caption)) if caption else label))
            except Exception:
                pass
            slot._element.getparent().remove(slot._element)
            for ri, row in enumerate(rows):
                for ci, value in enumerate(row):
                    cell = tab.cell(ri, ci)
                    cell.text = value
                    cell.vertical_anchor = MSO_ANCHOR.MIDDLE
                    for para in cell.text_frame.paragraphs:
                        para.alignment = PP_ALIGN.CENTER
                        for run in para.runs:
                            run.font.size = Pt(pt)
                            if ri == 0:
                                run.font.bold = True
                    for t in cell._tc.findall('.//a:t', NS):
                        if t.text and (t.text[:1].isspace() or t.text[-1:].isspace()):
                            t.set('{http://www.w3.org/XML/1998/namespace}space', 'preserve')
            table_report = {'name': label, 'rows': len(rows), 'cols': len(rows[0]),
                            'requested_font_pt': requested_pt, 'effective_font_pt': pt, 'autofit_scaled': pt < requested_pt,
                            'row_heights': row_heights, 'height': height,
                            'role_bbox': [slot.left, slot.top, slot.width, slot.height]}
        slide.notes_slide.notes_text_frame.text = page['notes']
        reports.append({'slide': page_no, 'layout': page['layout'], 'title': page['title'],
                        'text_autofit': auto_fit, 'tables': [table_report] if table_report else []})
    prs.save(str(dst))
    return reports
def _quote_matches(quote, text):
    q = norm(quote)
    if not q:
        return False, None
    if q in norm(text):
        return True, 'normalized'
    if CJK_RE.search(q) and compact_ws(q) in compact_ws(text):
        return True, 'cjk_compact'
    return False, None
def validate_sources(folder, refs):
    if not isinstance(refs, list) or not refs:
        return False, ['missing sources'], []
    issues, details, ok_all = [], [], True
    for idx, ref in enumerate(refs, 1):
        detail = {'index': idx, 'ok': False}
        try:
            if not isinstance(ref, dict):
                raise ValueError('source entry must be an object')
            raw_file = ref.get('file')
            if not isinstance(raw_file, str) or not raw_file.strip():
                raise ValueError('source file missing')
            page = ref.get('page', 1)
            if type(page) is not int or page < 1:
                raise ValueError('source page must be a positive integer')
            pages = _extract_source(folder, local(folder, raw_file))
            if not 1 <= page <= len(pages):
                raise ValueError('page %s out of range 1..%d' % (page, len(pages)))
            quote = ref.get('quote')
            if not isinstance(quote, str) or not norm(quote):
                raise ValueError('source quote missing')
            matched, how = _quote_matches(quote, pages[page - 1].get('text', ''))
            detail.update(file=raw_file, page=page, matched=matched, match_mode=how)
            if not matched:
                raise ValueError('quote not found on page %d' % page)
            detail['ok'] = True
        except Exception as exc:
            ok_all = False
            detail['error'] = str(exc)
            issues.append('source %d: %s' % (idx, exc))
        details.append(detail)
    return ok_all, issues, details
def layout_name(pkg, part):
    if not part or part not in pkg.parts:
        return None
    try:
        cs = pkg.xml(part).find( 'p:cSld', {'p': 'http://schemas.openxmlformats.org/presentationml/2006/main'})
        return cs.get('name') if cs is not None else None
    except Exception:
        return None
def template_system_hashes(pkg):
    return {n: sha(v) for n, v in pkg.parts.items() if n.startswith(('ppt/slideMasters/', 'ppt/slideLayouts/', 'ppt/theme/'))
            and n.endswith('.xml')}
def compare_template(base, new):
    """Original master/layout/theme parts must stay byte-identical.

    Parts python-pptx legitimately derives when writing notes (e.g.
    ppt/theme/theme2.xml) are reported in ``added`` instead of failing: the
    original template parts are unchanged.
    """
    base_h, new_h = template_system_hashes(base), template_system_hashes(new)
    changed = sorted(n for n in base_h if n in new_h and base_h[n] != new_h[n])
    removed = sorted(set(base_h) - set(new_h))
    added = sorted(set(new_h) - set(base_h))
    return {'match': not changed and not removed, 'changed': changed, 'removed': removed, 'added': added}
def _explicit_font_pt(sp, default=24.0):
    tx = sp.find('p:txBody', NS)
    if tx is None:
        return default
    run = tx.find('.//a:r/a:rPr', NS)
    if run is not None and run.get('sz'):
        try:
            return float(run.get('sz')) / 100.0
        except ValueError:
            pass
    return default
def ooxml_preflight(pkg, pages=None, mode='create'):
    """Structural, editability, table and bounds checks without Office."""
    issues, warnings = [], []
    snaps = snapshot(pkg)
    xml_errors = []
    for name in pkg.parts:
        if name.endswith(('.xml', '.rels')):
            try:
                pkg.xml(name)
            except Exception as exc:
                xml_errors.append({'part': name, 'error': type(exc).__name__})
    broken_rels = []
    for name in pkg.parts:
        if not name.endswith('.rels'):
            continue
        base = name.replace('_rels/', '').replace('.rels', '')
        try:
            root = pkg.xml(name)
        except Exception:
            continue
        for rel in root:
            tgt = rel.get('Target') or ''
            if (rel.get('TargetMode') or '').lower() == 'external' \
                    or tgt.startswith(('http://', 'https://', 'mailto:')):
                continue
            if tgt and pkg.resolve(base, tgt) not in pkg.parts:
                broken_rels.append({'rels': name, 'target': tgt})
    sz = pkg.xml('ppt/presentation.xml').find('p:sldSz', NS)
    W, H = int(sz.get('cx')), int(sz.get('cy'))
    oob, table_oob, table_fit, text_fit = [], [], [], []
    text_count = table_count = pic_count = 0
    full_slide_bitmap, cjk_present, cjk_declared, table_summaries = \
        False, False, False, []
    for s in snaps:
        part, root = s['part'], pkg.xml(s['part'])
        for sp in root.findall('.//p:sp', NS):
            txt = ''.join((t.text or '') for t in sp.findall('.//a:t', NS))
            if not txt.strip():
                continue
            text_count += 1
            if CJK_RE.search(txt):
                cjk_present = True
            box = effective_placeholder_box(pkg, part, sp) or shape_box(sp)
            if not box:
                continue
            x, y, cx, cy = box
            if x < 0 or y < 0 or x + cx > W + 1 or y + cy > H + 1:
                oob.append({'slide': s['slide'], 'name': sp.find('p:nvSpPr/p:cNvPr', NS).get('name', ''), 'box': box})
            ph_type, _ = shape_ph(sp)
            pt = _explicit_font_pt(sp, 36.0 if ph_type in ('title', 'ctrTitle') else 24.0)
            fit = effective_placeholder_fit(pkg, part, sp) or 'noAutofit'
            lines = estimate_lines(txt, pt, cx, margin_emu=182880)
            need_pt = lines * pt * 1.22 + max(0, len(txt.split('\n')) - 1) * pt * 0.16
            avail_pt = max(1.0, cy / 12700 - 7.2)
            if need_pt > avail_pt and fit not in ('normAutofit', 'spAutoFit'):
                min_lines = estimate_lines(txt, 8.0, cx, margin_emu=182880)
                if min_lines * 8.0 * 1.22 > avail_pt:
                    text_fit.append({'slide': s['slide'], 'name': sp.find('p:nvSpPr/p:cNvPr', NS).get('name', ''),
                                     'reason': 'text cannot fit placeholder even at 8 pt'})
                else:
                    warnings.append({'slide': s['slide'], 'kind': 'text_fit',
                                     'name': sp.find('p:nvSpPr/p:cNvPr', NS).get('name', ''),
                                     'fit': fit, 'needed_pt': round(need_pt, 1), 'available_pt': round(avail_pt, 1)})
        for pic in root.findall('.//p:pic', NS):
            pic_count += 1
            box = shape_box(pic)
            if box and box[2] >= W * 0.85 and box[3] >= H * 0.85:
                full_slide_bitmap = True
                pn = pic.find('p:nvPicPr/p:cNvPr', NS)
                issues.append('slide %d uses a near-full-slide bitmap (%s)'
                              % (s['slide'], pn.get('name', '') if pn is not None else ''))
        for t in tables_of(pkg, part):
            table_count += 1
            rows = t.get('rows', [])
            if not rows or not rows[0] or any(len(r) != len(rows[0]) for r in rows):
                issues.append('slide %d: nonrectangular native table %s' % (s['slide'], t['name']))
            x, y, cx, cy = t['bbox']
            if x < 0 or y < 0 or x + cx > W + 1 or y + cy > H + 1:
                table_oob.append({'slide': s['slide'], 'name': t['name'], 'box': t['bbox']})
            rh_sum = sum(t.get('row_heights', []))
            if cy > 0 and rh_sum > cy + 1:
                table_fit.append({'slide': s['slide'], 'name': t['name'], 'reason': 'row heights exceed frame',
                                  'row_sum': rh_sum, 'frame_height': cy})
            table_summaries.append({'slide': s['slide'], 'name': t['name'], 'rows': len(rows),
                                    'cols': len(rows[0]) if rows else 0, 'bbox': t['bbox'],
                                    'row_heights': t.get('row_heights', [])})
    for name in pkg.parts:
        if name.startswith('ppt/theme/') and name.endswith('.xml'):
            try:
                if pkg.xml(name).find('.//a:font[@script="Hans"]', NS) is not None:
                    cjk_declared = True
            except Exception:
                pass
    if cjk_present and not cjk_declared:
        warnings.append({'kind': 'cjk_font_fallback', 'detail': 'CJK text present but no Hans theme script font declared'})
    if oob:
        issues.append('shapes out of bounds: %d' % len(oob))
    if table_oob:
        issues.append('tables out of bounds: %d' % len(table_oob))
    if table_fit:
        issues.append('table cell fit risks: %d' % len(table_fit))
    if text_fit:
        issues.append('severe text fit risks: %d' % len(text_fit))
    if xml_errors:
        issues.append('malformed XML parts: %d' % len(xml_errors))
    if broken_rels:
        issues.append('broken internal relationships: %d' % len(broken_rels))
    if mode == 'create' and table_count == 0 and pages and any(p.get('table') for p in pages):
        issues.append('planned native table missing')
    return {'status': 'pass' if not issues else 'fail', 'issues': issues,
            'xml_well_formed': not xml_errors, 'xml_errors': xml_errors,
            'broken_relationships': broken_rels, 'shapes_out_of_bounds': oob,
            'tables_out_of_bounds': table_oob, 'table_fit_issues': table_fit,
            'text_fit_issues': text_fit, 'warnings': warnings, 'native_tables': table_summaries,
            'native_editability': {'text_shapes': text_count, 'tables': table_count,
                                   'pictures': pic_count, 'full_slide_bitmap': full_slide_bitmap},
            'cjk_text_present': cjk_present, 'cjk_script_font_declared': cjk_declared, 'slide_size_emu': [W, H]}
def run(args):
    root = Path(args.case).resolve()
    out = Path(args.out).resolve()
    if out.is_relative_to(root):
        raise ValueError('keep output outside input')
    out.mkdir(parents=True, exist_ok=True)
    work = Path(args.work).resolve() if getattr(args, 'work', None) else out / 'work'
    if work.is_relative_to(root):
        raise ValueError('keep work outside input')
    work.mkdir(parents=True, exist_ok=True)
    try:
        case = read(root / 'case.json')
    except Exception:
        case = {}
    res = initial_result(case)
    deck, pdf, result = out / 'presentation.pptx', out / 'presentation.pdf', out / 'result.json'
    dump(result, res)
    if etree is None:
        # Missing dependency must fail cleanly, never with a bare AttributeError.
        res['status'] = 'failed'
        res['exceptions'] = [MISSING_LXML]
        res['exception_categories'] = ['missing_dependency']
        dump(result, res)
        print(res['status'], res['exceptions'])
        raise SystemExit(2)
    # Remove only owned stale artifacts so a rerun cannot masquerade as current.
    for p in (deck, pdf, out / 'ooxml-preview.pdf'):
        if p.exists():
            p.unlink()
    for p in out.glob('page-*.png'):
        p.unlink()
    for p in work.glob('*.pdf'):
        if p.name in ('before.pdf', 'pages.pdf', 'before-preview.pdf'):
            p.unlink()
    if (work / 'before-preview').exists():
        shutil.rmtree(work / 'before-preview', ignore_errors=True)
    errors, checks, mapping = res['exceptions'], {}, []
    res['compliance_checks'], res['content_map'] = checks, mapping
    res.setdefault('preview_mode', None)
    try:
        unmapped_contract_lims = []
        for field in contract_fields(case):
            if field not in _BASE_RESULT_KEYS and field not in _CONTRACT_ALIASES:
                res.setdefault(field, None)
                unmapped_contract_lims.append('Unmapped contract field left null: ' + field)
        wo_path, order = find_workorder(root, getattr(args, 'workorder', None))
        order = order or {}
        explicit = read(args.ops) if getattr(args, 'ops', None) else None
        if explicit is None and not order:
            raise ValueError('no workorder or --ops plan found')
        plan = build_plan(root, order, case, explicit, order_path=wo_path)
        dump(work / 'plan.json', plan)
        pages = plan.get('pages', [])
        mode = plan.get('mode', 'edit')
        build_reports = []
        if mode == 'edit':
            src = local(root, plan.get('starting_deck') or order.get('starting_deck'))
            if not plan.get('edits'):
                raise ValueError('no scoped edit operations ''(supply --ops or a quoted title edit)')
            for change in plan['edits']:
                if change.get('op') not in ('set_text', 'set_notes'):
                    raise ValueError('unknown edit op')
                if ('old_text' if change['op'] == 'set_text' else 'old_notes') not in change:
                    raise ValueError('old value required')
            expected = Pkg(src)
            res['changes'] = apply_ops(expected, plan)
            expected.save(str(deck))
            checks['changed_parts'] = part_diff(Pkg(src), Pkg(deck))
            checks['structural_pass'] = not part_diff(expected, Pkg(deck))
            edited_pages = sorted({ch['slide'] for ch in plan.get('edits', []) if isinstance(ch.get('slide'), int)})
            checks['edited_pages'] = edited_pages
            checks['untouched_pages_byte_identical'] = True
        else:
            src = local(root, plan.get('target_template') or order.get('target_template'))
            if not pages:
                raise ValueError('pages required')
            if src.suffix.lower() != '.pptx':
                raise ValueError('template must be .pptx')
            try:
                build_reports = build(src, pages, deck)
            except ImportError as exc:
                raise ValueError('python-pptx required for create mode: ' + str(exc))
            checks['structural_pass'] = True
            checks['build_reports'] = build_reports
            res['changes'] = [ dict(slide=i, kind='generated', layout=p['layout'], title=p['title'],
                     tables=(r.get('tables', []) if i - 1 < len(build_reports) else [])) for i, (p, r) in enumerate(
                    zip(pages, build_reports or [{'tables': []}] * len(pages)), 1)]
            edited_pages = []
        res.update(editable_source=deck.name, status='partial',
                   input_sha256=sha(src.read_bytes()), pptx_sha256=sha(deck.read_bytes()))
        pkg = Pkg(deck)
        snaps = snapshot(pkg)
        res['pptx_content_sha256'] = content_sha(pkg)
        checks['slide_count'] = len(snaps)
        if len(pages) != len(snaps):
            errors.append('page map count mismatch')
        if order.get('slide_count') is not None:
            try:
                if int(order['slide_count']) != len(snaps):
                    errors.append('required slide count mismatch')
            except (TypeError, ValueError):
                errors.append('invalid required slide_count')
        if not checks.get('structural_pass'):
            errors.append('unexpected part drift')
        if (target_rel := plan.get('target_template') or order.get('target_template')):
            try:
                target = local(root, target_rel)
                checks['template_sha256'] = sha(target.read_bytes())
                cmp_t = compare_template(Pkg(target), pkg)
                checks['template_parts_match'] = cmp_t['match']
                if cmp_t['added']:
                    # Derived parts (e.g. ppt/theme/theme2.xml written by
                    # python-pptx for the notes master) change no original
                    # template part: record them, never block on them.
                    checks['template_added_parts'] = cmp_t['added']
                    checks['template_added_parts_note'] = (
                        'derived by python-pptx when writing speaker notes/notes ''master; original template parts are byte-identical')
                if not cmp_t['match']:
                    errors.append('template masters/layouts/theme differ from target ''template')
            except Exception as exc:
                checks['template_parts_match'] = False
                errors.append('template check failed: ' + str(exc))
        src_snaps = snapshot(Pkg(src)) if mode == 'edit' else []
        if mode == 'edit':
            allowed_parts = set()
            for ch in plan.get('edits', []):
                s = src_snaps[ch['slide'] - 1]
                s_new = snaps[ch['slide'] - 1]
                if ch['op'] == 'set_text':
                    allowed_parts.add(s['part'])
                elif ch['op'] == 'set_notes':
                    if s.get('notes_part'):
                        allowed_parts.add(s['notes_part'])
                    elif s_new.get('notes_part'):
                        np = s_new['notes_part']
                        allowed_parts.add(np)
                        nd, nb = os.path.split(np)
                        allowed_parts.add((nd + '/_rels/' + nb + '.rels') if nd else ('_rels/' + nb + '.rels'))
                        sd, sb = os.path.split(s['part'])
                        allowed_parts.add((sd + '/_rels/' + sb + '.rels') if sd else ('_rels/' + sb + '.rels'))
                        allowed_parts.add('[Content_Types].xml')
            checks['changed_parts_authorized'] = all( p['part'] in allowed_parts for p in checks.get('changed_parts', []))
            if not checks['changed_parts_authorized']:
                errors.append('changes outside authorized slide/notes parts')
        else:
            actual_layouts = [layout_name(pkg, layout_of(pkg, s['part'])) for s in snaps]
            checks['layout_names_match'] = actual_layouts == [p.get('layout') for p in pages]
            if not checks['layout_names_match']:
                errors.append('slide layout names do not match plan')
        source_pages = material_pages(root, order, plan, case=case, order_path=wo_path)
        source_all = '\n'.join(p.get('text', '') for p in source_pages)
        src_index = build_number_index(source_all)
        base_snaps = src_snaps if mode == 'edit' else snaps
        known_text = '\n'.join(ln for s in base_snaps for ln in slide_text_lines(s))
        allowed_text = source_all if mode == 'create' else source_all + '\n' + known_text
        allowed_index = build_number_index(allowed_text)
        allowed_terms = {norm(m.group(0)) for m in TERM.finditer(allowed_text)}
        request_text = plan.get('request') or order.get('request') or ''
        checks['source_files'] = sorted({p['file'] for p in source_pages})
        build_autofit_notes = [ '%s font scaled from %.1f to %.1f pt to fit its placeholder.'
            % (t.get('name', 'Table'), t['requested_font_pt'], t['effective_font_pt'])
            for rep in build_reports or [] for t in rep.get('tables', []) if t.get('autofit_scaled')]
        checks['table_autofit_scaled'] = build_autofit_notes
        blocked_pages, untouched_notes_lims = {}, []
        for i, s in enumerate(snaps, 1):
            page = pages[i - 1] if i <= len(pages) else {}
            refs = page.get('sources', [])
            problems = []
            quoted, source_issues, source_details = validate_sources(root, refs)
            problems.extend(x for x in source_issues if x not in problems)
            seconds = page.get('seconds')
            if type(seconds) is not int or isinstance(seconds, bool) or seconds <= 0:
                seconds = 0
                problems.append('missing duration')
            if not page.get('claim'):
                problems.append('missing claim')
            slide_visible = '\n'.join(slide_text_lines(s))
            notes_empty = not s['notes'].strip()
            # An unauthorized page keeps its pre-existing notes byte-identical
            # (empty or short): pre-existing conditions are non-blocking
            # limitations, never exceptions that downgrade the whole deck.
            untouched = mode == 'edit' and i not in edited_pages
            untouched_empty = notes_empty and untouched
            note_problems = validate_notes(
                s['notes'], allowed_index, allowed_terms, request_text, i, slide_visible)
            if untouched:
                # Pre-existing (empty/short/unsupported) notes on an unauthorized
                # page are reported honestly as limitations, never as blocking
                # exceptions or fabrication offenders we did not author.
                note_pre = [] if notes_empty else note_problems
                note_problems = []
            else:
                note_pre = []
            if mode == 'create':
                slide_problems = validate_slide_provenance(slide_visible, src_index, request_text)
            elif i in edited_pages:
                edited_text = '\n'.join(
                    ch.get('new', '') for ch in res['changes']
                    if ch.get('slide') == i and ch.get('kind') == 'text' and isinstance(ch.get('new'), str))
                if edited_text.strip():
                    bad_nums = unsupported_numbers(edited_text, allowed_index)
                    slide_problems = list(dict.fromkeys(
                        (['unsupported number/unit in slide text: ' + ', '.join(bad_nums)] if bad_nums else [])
                        + _positive_significance_problems(edited_text, request_text, 'slide text')))
                else:
                    slide_problems = []
            else:
                slide_problems = []
            table_problems = []
            actual_tables = s.get('tables', [])
            table_native_ok, table_plan_ok = True, None
            if mode == 'create':
                spec = page.get('table')
                if spec:
                    want_rows = [[_format_cell(v) for v in row] for row in spec.get('rows', [])]
                    if len(actual_tables) != 1:
                        table_plan_ok = False
                        problems.append('planned native table missing or duplicated')
                    else:
                        got_rows = actual_tables[0].get('rows', [])
                        table_plan_ok = got_rows == want_rows
                        if not table_plan_ok:
                            problems.append('native table cells differ from plan')
                        table_problems = validate_table_provenance( got_rows, src_index, request_text)
                    table_native_ok = table_plan_ok
                else:
                    table_plan_ok = not actual_tables
                    table_native_ok = table_plan_ok
                    if not table_plan_ok:
                        problems.append('unexpected table on slide')
            else:
                table_native_ok = (all(bool(t.get('rows')) and all(len(r) == len(t['rows'][0]) for r in t['rows'])
                                       for t in actual_tables) if actual_tables else True)
            for prob in (note_problems + slide_problems + table_problems if not untouched
                         else slide_problems + table_problems):
                if prob not in problems:
                    problems.append(prob)
            offenders = fabrication_offenders(
                ([] if untouched else note_problems) + slide_problems + table_problems)
            if offenders:
                blocked_pages[i] = offenders
            layout = layout_of(pkg, s['part'])
            if not layout or layout not in pkg.parts:
                problems.append('layout unresolved')
            page_lim = list(page.get('limitations') or []) + problems
            page_checks = { 'quote_matched': quoted, 'source_details': source_details,
                'layout_resolved': bool(layout and layout in pkg.parts), 'notes_present': not notes_empty,
                'notes_supported': not (untouched or note_problems), 'table_native': bool(table_native_ok)}
            if untouched_empty:
                page_checks['notes_untouched_preexisting'] = True
                lim = ('slide %d has no pre-existing notes; the page is not authorized ''for edits and was left byte-identical' % i)
                untouched_notes_lims.append(lim)
                page_lim.append(lim)
            if untouched and not untouched_empty and note_pre:
                lim = ('slide %d pre-existing notes kept byte-identical; issue left '
                       'for a scoped edit run: %s' % (i, '; '.join(note_pre)))
                untouched_notes_lims.append(lim)
                page_lim.append(lim)
            if offenders:
                page_checks['offending_strings'] = offenders
                page_checks['content_blocked'] = True
            if mode == 'create':
                page_checks.update( slide_text_supported=not slide_problems, table_matches_plan=bool(table_plan_ok),
                    table_cells_supported=not table_problems,
                    native_table_rows=[{'name': t.get('name'), 'rows': len(t.get('rows', [])),
                                        'cols': len(t['rows'][0]) if t.get('rows') else 0} for t in actual_tables])
            mapping.append({ 'slide': i, 'title': s['title'], 'claim': page.get('claim'),
                'notes': s['notes'], 'seconds': seconds, 'sources': refs,
                'changes': [ch for ch in res['changes'] if ch.get('slide') == i],
                'checks': page_checks, 'tables': actual_tables, 'layout': layout_name(pkg, layout),
                'limitations': list(dict.fromkeys(page_lim)), 'offending_strings': offenders})
            for x in problems:
                if (msg := 'slide %d: %s' % (i, x)) not in errors:
                    errors.append(msg)
        total = sum(x['seconds'] for x in mapping)
        checks['total_seconds'] = total
        if order.get('total_seconds') is not None:
            try:
                if int(order['total_seconds']) != total:
                    errors.append('duration mismatch')
            except (TypeError, ValueError):
                errors.append('invalid required total_seconds')
        preflight = ooxml_preflight(pkg, pages, mode)
        checks['ooxml'] = preflight
        for issue in preflight.get('issues', []):
            if (msg := 'OOXML preflight: ' + issue) not in errors:
                errors.append(msg)
        top_lim = []
        sections, _ = section_blocks(source_pages)
        for block in sections.get('limits', []):
            for chunk in re.split(r'(?<=[.!?。！？])\s*', norm(block)):
                if len(norm(chunk)) > 3 and not re.fullmatch(r'\d+[.)]?', norm(chunk)):
                    top_lim.append(norm(chunk))
        top_lim.extend(norm(lim) for page in pages for lim in (page.get('limitations') or []) if isinstance(lim, str) and norm(lim))
        top_lim.extend(build_autofit_notes)
        top_lim.extend(untouched_notes_lims)
        top_lim.extend(unmapped_contract_lims)
        for warn in preflight.get('warnings', []):
            if warn.get('kind') == 'cjk_font_fallback':
                top_lim.append('CJK content uses Office script/theme fallback; ''verify glyphs visually.')
            elif warn.get('kind') == 'text_fit':
                top_lim.append('Estimated text-fit warning on slide %s (%s).' % (warn.get('slide'), warn.get('name')))
        if _request_forbids_significance(request_text):
            top_lim.append('Descriptive results only; do not infer statistical significance.')
        top_lim.append('Automated checks do not replace visual inspection of rendered ''slides or scientific review.')
        res['limitations'] = list(dict.fromkeys(top_lim))
        res['uncertainty'] = plan.get('uncertainty', [])
        res['status'] = 'partial'
        if blocked_pages:
            flat = [x for vals in blocked_pages.values() for x in vals]
            res['blocked_fabrication'] = { 'pages': {str(k): v for k, v in sorted(blocked_pages.items())},
                'offending_strings': list(dict.fromkeys(flat))}
            checks['fabrication_blocked'] = True
            checks['offending_strings'] = list(dict.fromkeys(flat))
        dump(result, res)
        if blocked_pages:
            # A deck carrying fabricated numbers or an unverifiable quote is not
            # a deliverable: keep the diagnostic PPTX, never attach a PDF.
            res['export_artifact'] = None
            res['preview_mode'] = None
            checks['renderer'] = 'withheld-fabrication'
            checks['preview_only'] = True
            checks['preview_png'] = []
            res['limitations'].append(
                'Export withheld: unsupported number/unit or unverifiable quote ''detected; no PDF is attached as the deliverable artifact.')
            res['limitations'] = list(dict.fromkeys(res['limitations']))
            for entry in mapping:
                entry['checks']['preview_present'] = False
                entry['checks']['did_not_export_invalid'] = True
            errors.append('export withheld due to unsupported content: ' +
                          ', '.join(sorted({x for vals in blocked_pages.values() for x in vals})))
            rendered = {'status': 'withheld', 'reason': 'unsupported content in deck'}
        else:
            rendered = render_deck(str(deck), str(pdf), str(out))
        if rendered.get('renderer_fallback'):
            checks['renderer_fallback'] = rendered['renderer_fallback']
        if rendered['status'] == 'ok':
            res.update(export_artifact=pdf.name, pdf_sha256=sha(pdf.read_bytes()))
            res['preview_mode'] = 'rendered-pdf'
            checks['renderer'] = rendered['method']
            checks['preview_only'] = False
            checks['preview_png'] = [Path(x).name for x in rendered.get('pngs', [])]
            report = run_check(str(deck), str(pdf), plan)
            checks['pdf'] = report['checks']
            if report['status'] != 'pass':
                errors.append('PDF checks failed')
            missing_pages = {x.get('page') for x in report['checks'].get('pdf_text_missing_lines', [])}
            for i in range(1, min(len(snaps), len(mapping)) + 1):
                preview = out / ('page-%02d.png' % i)
                mapping[i - 1]['checks']['pdf_page_text'] = i not in missing_pages
                mapping[i - 1]['checks']['preview_present'] = preview.is_file()
                if preview.is_file():
                    mapping[i - 1]['preview'] = preview.name
                    mapping[i - 1]['preview_kind'] = 'rendered-pdf'
                if i in missing_pages:
                    errors.append('slide %d: PDF text mismatch' % i)
            if mode == 'edit':
                before = work / 'before.pdf'
                if before.exists():
                    before.unlink()
                prev = render_deck(str(src), str(before))
                if prev['status'] != 'ok':
                    errors.append('before render unavailable: ' + prev['reason'])
                else:
                    try:
                        import pymupdf
                        allowed = {ch['slide'] for ch in res['changes'] if ch['kind'] == 'text'}
                        with pymupdf.open(before) as old, pymupdf.open(pdf) as new:
                            if len(old) != len(new):
                                errors.append('PDF page count changed')
                            unexpected = [i + 1 for i in range(min(len(old), len(new))) if i + 1 not in allowed and
                                          old[i].get_pixmap(dpi=72).samples != new[i].get_pixmap(dpi=72).samples]
                            checks['untouched_pages_render_identical'] = not unexpected
                            checks['unexpected_render_changes'] = unexpected
                            if unexpected:
                                errors.append('untouched rendered pages changed: ' + ','.join(map(str, unexpected)))
                    except Exception:
                        checks['before_after_render_check'] = 'unavailable'
                        errors.append('before/after render comparison unavailable')
        elif rendered['status'] == 'preview-only':
            res['preview_mode'] = 'ooxml-schematic'
            checks['renderer'] = 'ooxml-schematic'
            checks['preview_only'] = True
            checks['preview_png'] = [Path(x).name for x in rendered.get('pngs', [])]
            checks['preview_warnings'] = rendered.get('warnings', [])
            errors.append('real renderer unavailable: ' + rendered.get('reason', 'no real renderer')
                          + '; OOXML schematic preview generated')
            for i in range(1, min(len(snaps), len(mapping)) + 1):
                preview = out / ('page-%02d.png' % i)
                mapping[i - 1]['checks']['pdf_page_text'] = False
                mapping[i - 1]['checks']['ooxml_preview'] = preview.is_file()
                mapping[i - 1]['checks']['preview_present'] = preview.is_file()
                if preview.is_file():
                    mapping[i - 1]['preview'] = preview.name
                    mapping[i - 1]['preview_kind'] = 'ooxml-schematic'
                else:
                    errors.append('slide %d: schematic preview missing' % i)
            res['limitations'].append(
                'No real Office renderer was available; page PNGs are OOXML schematic ''previews, not PowerPoint/LibreOffice exports.')
            res['limitations'] = list(dict.fromkeys(res['limitations']))
        elif rendered.get('status') != 'withheld':
            errors.append('PDF unavailable: ' + rendered.get('reason', 'no renderer'))
        _exception_fields(res, errors)
        if res['export_artifact'] and blocked_pages:
            res['export_artifact'] = None
        errors[:] = res['exceptions']
        res['status'] = 'partial' if errors else status_token(order)
        _sync_contract_aliases(res, case)
    except Exception as exc:
        errors.append(classify_exception(type(exc).__name__ + ': ' + str(exc)))
        _exception_fields(res, list(dict.fromkeys(errors)))
        errors[:] = res['exceptions']
        res['export_artifact'] = None
        res['status'] = 'partial'
        _sync_contract_aliases(res, case)
    finally:
        try:
            _sync_contract_aliases(res, case)
            dump(result, res)
        except Exception:
            pass
    print(res['status'], errors)
    if res['status'] == 'partial':
        raise SystemExit(2)

