# -*- coding: utf-8 -*-
"""One-step adapt -> editable PPTX -> PDF/preview -> verified result.json.

Shortest use:
  python -B verify.py --case /input/case.json --out /app/output

A plan.json is optional; when omitted the workorder beside the case is read
automatically (layout names, seconds, paths, status wording).  result.json is
written before adaptation and updated after each stage, so an editable deck is
still delivered if PDF export or a later check fails.
"""
from pathlib import Path
import argparse
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

LXML_SPEC = 'lxml>=5,<7'
LXML_INSTALL = 'pip install "lxml>=5,<7"'
LXML_MISSING = 'Missing required dependency: lxml; install with pip install "lxml>=5,<7"'

# The OOXML layer needs lxml.  Import it defensively so that a missing package
# still produces a structured result.json instead of a bare traceback.
try:
    import pptxlib as P
    from adapt import adapt, sha256
    from export import export_pdf
    DEPENDENCY_ERROR = None
except ImportError as exc:  # missing lxml (or a sibling module) at import time
    P = None
    adapt = None
    export_pdf = None
    sha256 = None
    DEPENDENCY_ERROR = str(exc) or exc.__class__.__name__

A_NS = P.A_NS
R_NS = P.R_NS
P_NS = P.P_NS


def read_json(path):
    return json.loads(Path(path).read_text('utf-8-sig'))


def dump(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + '.tmp')
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), 'utf8')
    os.replace(tmp, path)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def compact(s):
    return re.sub(r'\s+', '', s or '').casefold()


def strings(pkg, part):
    root = pkg.load(part)
    if root is None:
        return []
    return [e.text for e in root.el.iter()
            if isinstance(e.tag, str) and e.tag == '{%s}t' % A_NS and e.text]


def contract_fields(case):
    raw = case.get('output_contract') if isinstance(case, dict) else None
    if raw is None:
        return []
    if isinstance(raw, dict):
        picked = None
        for key in ('required', 'fields', 'properties', 'schema'):
            val = raw.get(key)
            if isinstance(val, list):
                picked = val
                break
            if isinstance(val, dict):
                picked = list(val.keys())
                break
        raw = picked if picked is not None else list(raw.keys())
    out = []
    if isinstance(raw, list):
        for item in raw:
            if isinstance(item, str):
                out.append(item)
            elif isinstance(item, dict):
                for key in ('name', 'field', 'key'):
                    if isinstance(item.get(key), str):
                        out.append(item[key])
                        break
                else:
                    req = item.get('required')
                    if isinstance(req, list):
                        out.extend(x for x in req if isinstance(x, str))
    return list(dict.fromkeys(out))


def initial_result(case):
    result = {
        'case_id': (case or {}).get('case_id') or 'unknown',
        'status': 'partial',
        'editable_source': None,
        'export_artifact': None,
        'content_map': [],
        'compliance_checks': {},
        'exceptions': [],
        'limitations': ['Inspect rendered previews for visual overlap, line breaks and font substitution.'],
    }
    for field in contract_fields(case or {}):
        if field not in result:
            result[field] = None
    return result


def json_active():
    return P is not None and adapt is not None and export_pdf is not None


def dependency_failure(out, case_path, error):
    """Write a structured result.json when a required module is unavailable.

    Reads --case for the case_id and output_contract names, then reports the
    failure in exceptions/limitations with an exact install hint.  No deck can be
    produced, so status stays "failed" (never a fabricated success).
    """
    case = {}
    read_error = None
    try:
        case = read_json(case_path)
        if not isinstance(case, dict):
            case = {}
            read_error = 'case.json is not a JSON object'
    except Exception as exc:
        read_error = '%s: %s' % (type(exc).__name__, str(exc)[:200])
    result = initial_result(case)
    result['status'] = 'failed'
    hint = 'Missing required dependency: lxml; install with ' + LXML_INSTALL
    message = error or 'lxml is not importable'
    result['exceptions'] = [hint, 'Import error: ' + message]
    if read_error:
        result['exceptions'].append('case.json unreadable: ' + read_error)
    result['limitations'] = [
        'No PPTX/PDF was produced: the OOXML layer requires lxml and the import failed.',
        'Install the dependency (%s) and re-run the same command; no other change is needed.' % LXML_INSTALL,
    ]
    result['dependency_check'] = {
        'lxml': 'missing',
        'required': LXML_SPEC,
        'install': LXML_INSTALL,
        'python': sys.version.split()[0],
        'import_error': message,
    }
    result['editable_source'] = None
    result['export_artifact'] = None
    dump(Path(out) / 'result.json', result)
    return result


def success_token(workorder, case=None):
    """Resolve the completion status this workorder expects.

    Priority: explicit status keys in the workorder or case (completion_status,
    required_status, success_status, output_contract.status, ...), then a generic
    sentence such as "status done on completion", else the default "success".
    Returns (value, source) so the provenance can be recorded in result.json.
    """
    default = 'success'
    status_keys = ('completion_status', 'required_status', 'success_status',
                   'status_on_completion', 'completion_state', 'required_state',
                   'expected_status', 'status')
    sources = []
    if isinstance(case, dict):
        sources.append(('case.output_contract', case.get('output_contract')))
        sources.append(('case', case))
    if isinstance(workorder, dict):
        sources.append(('workorder', workorder))
    for label, obj in sources:
        if not isinstance(obj, dict):
            continue
        for key in status_keys:
            val = obj.get(key)
            if isinstance(val, str) and val.strip() and len(val.strip()) <= 40:
                return val.strip(), '%s.%s' % (label, key)
            if isinstance(val, dict):
                for sub in status_keys:
                    inner = val.get(sub)
                    if isinstance(inner, str) and inner.strip() and len(inner.strip()) <= 40:
                        return inner.strip(), '%s.%s.%s' % (label, key, sub)
    text = json.dumps(workorder or {}, ensure_ascii=False)
    text += ' ' + json.dumps((case or {}).get('output_contract') or {}, ensure_ascii=False)
    m = re.search(r'\bstatus\s+([A-Za-z][\w-]*)\s+on\s+completion', text, re.I)
    if m:
        return m.group(1), 'workorder.status-sentence'
    m = re.search(r'(?:completion|final|required)[\s_-]*status[\s"\':=]+([A-Za-z][\w-]{1,30})', text, re.I)
    if m:
        return m.group(1), 'workorder.status-pattern'
    m = re.search(r'(?:完成状态|成功状态|状态)[\s:："]*([A-Za-z][\w-]{1,30})', text)
    if m:
        return m.group(1), 'workorder.status-pattern-zh'
    return default, 'default'


# ------------------------------------------------------------------ input discovery
def rel_posix(path, base):
    try:
        return Path(path).resolve().relative_to(Path(base).resolve()).as_posix()
    except Exception:
        return str(Path(path).resolve())


def resolve_input(raw, base_dirs):
    if not raw:
        return None
    p = Path(raw)
    if p.is_absolute() and p.is_file():
        return p.resolve()
    for base in base_dirs:
        if not base:
            continue
        q = (Path(base) / p)
        if q.is_file():
            return q.resolve()
    return None


def find_workorder(case_path, explicit=None):
    if explicit:
        p = Path(explicit)
        if not p.is_absolute():
            p = (Path.cwd() / p)
        return p.resolve(), read_json(p)
    root = Path(case_path).resolve().parent
    candidates = []
    for dirpath, dirnames, filenames in os.walk(root):
        depth = len(Path(dirpath).resolve().relative_to(root).parts)
        if depth >= 4:
            dirnames[:] = []
        for fn in filenames:
            if not fn.lower().endswith('.json') or fn.lower() in ('case.json', 'material.json'):
                continue
            p = Path(dirpath) / fn
            try:
                obj = read_json(p)
            except Exception:
                continue
            if not isinstance(obj, dict):
                continue
            if not (any(k in obj for k in ('starting_deck', 'target_template'))
                    or str(obj.get('mode', '')).lower().startswith('adapt')):
                continue
            score = 0
            if 'starting_deck' in obj:
                score += 2
            if 'target_template' in obj:
                score += 2
            if 'request' in obj:
                score += 1
            if 'workorder' in fn.lower() or 'order' in fn.lower():
                score += 3
            candidates.append((score, depth, len(str(p)), p, obj))
    if not candidates:
        return None, None
    candidates.sort(key=lambda x: (-x[0], x[1], x[2]))
    return candidates[0][3], candidates[0][4]


def parse_layouts_from_request(request, layout_names, n):
    """Map page numbers to exact template layout names mentioned in a workorder."""
    mapping = {}
    if not request:
        return mapping
    req = re.sub(r'\s+', ' ', str(request))
    low = req.casefold()
    # Locate non-overlapping mentions (longest names first) so context of one
    # layout name never spills into the next layout clause.
    mentions = []
    for name in sorted({x for x in layout_names if x}, key=len, reverse=True):
        needle = name.casefold()
        pos = 0
        while True:
            pos = low.find(needle, pos)
            if pos < 0:
                break
            end = pos + len(needle)
            if not any(pos < e and end > s for s, e, _ in mentions):
                mentions.append((pos, end, name))
            pos = end
    mentions.sort(key=lambda x: x[0])
    for idx, (pos, end, name) in enumerate(mentions):
        prev_end = mentions[idx - 1][1] if idx > 0 else 0
        next_start = mentions[idx + 1][0] if idx + 1 < len(mentions) else len(req)
        after_raw = req[end:min(next_start, end + 140)]
        m_punct = re.search(r'[.;](\s|$)', after_raw)
        after = after_raw[:m_punct.start() + 1] if m_punct else after_raw
        before = req[max(prev_end, pos - 60):pos]
        m = re.search(r'(?:on|for)\s+(?:the\s+)?(?:slide|page)s?\s*(\d+)'
                      r'(?:\s*(?:-|–|—|to|and)\s*(\d+))?', after, re.I)
        if not m:
            m = re.search(r'(?:slide|page)s?\s*(\d+)(?:\s*(?:-|–|—|to|and)\s*(\d+))?',
                          after, re.I)
        if m:
            a = int(m.group(1))
            b = int(m.group(2) or a)
            for p in range(a, min(b, n) + 1):
                mapping.setdefault(p, name)
            continue
        context = after[:100] + ' ' + before
        if re.search(r'every\s+later\s+(?:page|slide)|all\s+later|remaining\s+(?:page|slide)|'
                     r'all\s+other|other\s+(?:page|slide)|every\s+other|later\s+(?:page|slide)s?',
                     context, re.I):
            for p in range(2, n + 1):
                mapping.setdefault(p, name)
        elif re.search(r'title\s+slide|cover\s+slide|opening\s+slide', context, re.I):
            mapping.setdefault(1, name)
        elif re.search(r'content\s+slides?|body\s+slides?', context, re.I):
            for p in range(2, n + 1):
                mapping.setdefault(p, name)
    # Generic wording also records a requested layout absent from the template,
    # letting the adapter fall back honestly instead of ignoring the request.
    for m in re.finditer(r'\bUse\s+(.+?)\s+(?:on|for)\s+(?:the\s+)?(?:slide|page)s?\s*'
                         r'(\d+)(?:\s*(?:-|–|—|to|and)\s*(\d+))?', req, re.I):
        name = m.group(1).strip(' "\'`“”‘’,;:')
        if not name or len(name) > 80:
            continue
        a = int(m.group(2))
        b = int(m.group(3) or a)
        for p in range(a, min(b, n) + 1):
            mapping.setdefault(p, name)
    return mapping


def structured_layouts(obj, n):
    out = {}
    if not isinstance(obj, dict):
        return out
    layouts = obj.get('layouts')
    if isinstance(layouts, dict):
        for k, v in layouts.items():
            try:
                i = int(k)
            except Exception:
                continue
            if isinstance(v, str) and 1 <= i <= n:
                out[i] = v
    elif isinstance(layouts, list):
        for i, item in enumerate(layouts[:n], 1):
            if isinstance(item, str):
                out[i] = item
            elif isinstance(item, dict) and isinstance(item.get('layout'), str):
                out[i] = item['layout']
    pages = obj.get('pages')
    if isinstance(pages, list):
        for i, item in enumerate(pages[:n], 1):
            if isinstance(item, dict) and isinstance(item.get('layout'), str):
                out[i] = item['layout']
    return out


def find_material(input_root, workorder, plan):
    raw = None
    mat_json = Path(input_root) / 'material.json'
    if mat_json.is_file():
        try:
            mj = read_json(mat_json)
            raw = mj.get('source') or mj.get('path') or mj.get('file')
        except Exception:
            raw = None
    if not raw and isinstance(workorder, dict):
        raw = workorder.get('material') or workorder.get('source_material')
    if not raw and isinstance(plan, dict):
        raw = plan.get('material')
    p = resolve_input(raw, [Path(input_root), Path(input_root) / 'artifacts'])
    if p and p.suffix.lower() == '.pdf':
        return p
    pdfs = sorted(Path(input_root).rglob('*.pdf'))
    if pdfs:
        return pdfs[0].resolve()
    return None


def pdf_page_texts(path):
    """Extract PDF page texts with PyMuPDF, falling back to pdftotext."""
    try:
        import pymupdf
        doc = pymupdf.open(str(path))
        texts = [page.get_text() for page in doc]
        doc.close()
        return texts
    except Exception:
        pass
    exe = shutil.which('pdftotext')
    if exe:
        try:
            r = subprocess.run([exe, '-layout', str(path), '-'], capture_output=True, timeout=60)
            if r.returncode == 0:
                parts = r.stdout.decode('utf-8', 'replace').split('\f')
                if parts and not parts[-1].strip():
                    parts.pop()
                return parts
        except Exception:
            pass
    return None


STOPWORDS = {'this', 'that', 'with', 'from', 'into', 'only', 'page', 'slide', 'table',
             'figure', 'under', 'each', 'both', 'been', 'were', 'have', 'using', 'used'}


def locate_material_pages(src_path, material_path):
    """Conservatively locate exact material pages; return (mapping, readable)."""
    texts = pdf_page_texts(material_path) if material_path else None
    if not texts:
        return {}, False
    pkg = P.Pptx(str(src_path))
    pres = P.Presentation(pkg)
    compact_pages = [compact(t) for t in texts]
    found = {}
    for i, s in enumerate(pres.slides(), 1):
        toks = []
        for text in strings(pkg, s['part']):
            toks.extend(re.findall(r'[A-Za-z][A-Za-z0-9°µ%.-]{3,}|\d+(?:[.,]\d+)?', text))
        toks = list(dict.fromkeys(t.casefold() for t in toks if t.casefold() not in STOPWORDS))
        if len(toks) < 3:
            continue
        has_number = any(re.search(r'\d', t) for t in toks)
        best = None
        for pno, page_text in enumerate(compact_pages, 1):
            hits = [t for t in toks if t in page_text]
            coverage = len(hits) / float(len(toks))
            number_hit = (not has_number) or any(re.search(r'\d', t) for t in hits)
            score = (coverage, len(hits))
            if len(hits) >= 3 and coverage >= 0.6 and number_hit:
                if best is None or score > best[0]:
                    best = (score, pno)
        if best is not None:
            found[i] = best[1]
    return found, True


def allocate_seconds(total, n):
    if total is None:
        return [None] * n
    try:
        total = int(total)
    except Exception:
        return [None] * n
    if total <= 0:
        return [0] * n
    base, rem = divmod(total, n)
    return [base + (1 if i < rem else 0) for i in range(n)]


def choose_decks(input_root, case_path, workorder, plan, args):
    bases = [Path(case_path).resolve().parent,
             Path(args.workorder).resolve().parent if args.workorder else None,
             Path(input_root)]
    wo = workorder or {}
    pl = plan or {}
    src_raw = args.source or pl.get('starting_deck') or wo.get('starting_deck') or pl.get('source')
    tpl_raw = args.template or pl.get('target_template') or wo.get('target_template') or pl.get('template')
    src = resolve_input(src_raw, bases)
    tpl = resolve_input(tpl_raw, bases)
    if src is None or tpl is None:
        pptxs = sorted(Path(input_root).rglob('*.pptx'))
        for p in pptxs:
            n = p.name.casefold()
            if tpl is None and 'template' in n:
                tpl = p.resolve()
            elif src is None and any(k in n for k in ('start', 'deck', 'draft', 'source')):
                src = p.resolve()
        if len(pptxs) == 2 and (src is None or tpl is None):
            rest = [p.resolve() for p in pptxs if p.resolve() not in (src, tpl)]
            if len(rest) == 1:
                if src is None:
                    src = rest[0]
                elif tpl is None:
                    tpl = rest[0]
    if src is None or tpl is None:
        raise ValueError('Cannot locate starting_deck/target_template; pass --plan or --workorder')
    return src, tpl


def build_plan(case_path, workorder, provided_plan, args):
    input_root = Path(case_path).resolve().parent
    plan_in = dict(provided_plan or {})
    wo = workorder or {}
    problems = []
    src_path, tpl_path = choose_decks(input_root, case_path, wo, plan_in, args)
    src_pkg = P.Pptx(str(src_path))
    src_pres = P.Presentation(src_pkg)
    n = len(src_pres.slides())
    if n == 0:
        raise ValueError('Starting deck has no slides')
    tpl_pkg = P.Pptx(str(tpl_path))
    tpl_pres = P.Presentation(tpl_pkg)
    layout_names = [l['name'] for l in tpl_pres.layout_parts()]
    total = plan_in.get('total_seconds')
    if total is None:
        total = wo.get('total_seconds')
    if plan_in.get('slide_count') is not None and int(plan_in['slide_count']) != n:
        problems.append('Plan slide_count %s differs from source deck (%d); preserved all source slides.'
                        % (plan_in['slide_count'], n))
    if wo.get('slide_count') is not None and int(wo['slide_count']) != n:
        problems.append('Workorder slide_count %s differs from source deck (%d); preserved all source slides.'
                        % (wo['slide_count'], n))
    explicit = {}
    explicit.update(structured_layouts(wo, n))
    explicit.update(structured_layouts(plan_in, n))
    parsed = parse_layouts_from_request(wo.get('request') or plan_in.get('request'), layout_names, n)
    for k, v in parsed.items():
        explicit.setdefault(k, v)
    material = find_material(input_root, wo, plan_in)
    matched, material_readable = locate_material_pages(src_path, material) if material else ({}, False)
    mat_rel = rel_posix(material, input_root) if material else None
    src_rel = rel_posix(src_path, input_root)
    secs = allocate_seconds(total, n)
    plan_pages = plan_in.get('pages') if isinstance(plan_in.get('pages'), list) else []
    wo_pages = wo.get('pages') if isinstance(wo.get('pages'), list) else []
    pages = []
    for i in range(1, n + 1):
        base = {}
        if i - 1 < len(wo_pages) and isinstance(wo_pages[i - 1], dict):
            base.update(wo_pages[i - 1])
        if i - 1 < len(plan_pages) and isinstance(plan_pages[i - 1], dict):
            base.update(plan_pages[i - 1])
        page = {}
        layout = base.get('layout') or explicit.get(i)
        if layout:
            page['layout'] = layout
        seconds = base.get('seconds')
        page['seconds'] = seconds if seconds is not None else secs[i - 1]
        if isinstance(base.get('sources'), list) and base['sources']:
            page['sources'] = base['sources']
        else:
            sources = ['%s#slide=%d' % (src_rel, i)]
            limitations = list(base.get('limitations') or [])
            if material:
                if i in matched:
                    sources.append('%s#p.%d' % (mat_rel, matched[i]))
                else:
                    sources.append(mat_rel)
                    if material_readable:
                        limitations.append('Material cited at document level; exact page not unambiguous for this slide.')
                    else:
                        limitations.append('Material page text could not be inspected; cited at document level.')
            else:
                limitations.append('No separate material file found; source points to the starting deck slide.')
            page['sources'] = sources
            if limitations:
                page['limitations'] = list(dict.fromkeys(limitations))
        if base.get('limitations') and page.get('limitations') != base.get('limitations'):
            page['limitations'] = list(dict.fromkeys(list(base.get('limitations') or [])))
        pages.append(page)
    plan = {
        'starting_deck': src_rel,
        'target_template': rel_posix(tpl_path, input_root),
        'slide_count': n,
        'total_seconds': total,
        'pages': pages,
    }
    if wo.get('request') or plan_in.get('request'):
        plan['request'] = wo.get('request') or plan_in.get('request')
    if plan_in.get('source') or plan_in.get('template'):
        plan['note'] = 'Source/template paths resolved from plan or workorder.'
    return plan, problems


# ------------------------------------------------------------------ PDF inspection
def inspect_pdf(pdf_path, n, outdir):
    info = {'ok': False, 'pages': 0, 'texts': [], 'previews': [], 'error': None}
    try:
        import pymupdf
        doc = pymupdf.open(str(pdf_path))
        info['pages'] = len(doc)
        fonts = {}
        for i, page in enumerate(doc, 1):
            info['texts'].append(page.get_text())
            try:
                for f in page.get_fonts(full=True):
                    xref, ext, ftype, basefont = f[:4]
                    if basefont:
                        embedded = bool(xref and ext and ext.lower() not in ('n/a', 'none'))
                        fonts[basefont] = fonts.get(basefont, False) or embedded
            except Exception:
                pass
            preview = Path(outdir) / ('page-%03d.png' % i)
            page.get_pixmap(matrix=pymupdf.Matrix(1, 1)).save(str(preview))
            info['previews'].append(preview.name)
        info['fonts'] = sorted(fonts)
        info['fonts_not_embedded'] = sorted(k for k, v in fonts.items() if not v)
        info['fonts_embedded_ok'] = bool(fonts) and not info['fonts_not_embedded']
        doc.close()
        info['ok'] = True
        return info
    except Exception as e:
        info['error'] = '%s: %s' % (type(e).__name__, str(e)[:160])
    # fallback: poppler command line tools (pdfinfo/pdftotext/pdftoppm)
    try:
        pdfinfo = shutil.which('pdfinfo')
        pdftotext = shutil.which('pdftotext')
        pdftoppm = shutil.which('pdftoppm')
        if pdfinfo:
            r = subprocess.run([pdfinfo, str(pdf_path)], capture_output=True, timeout=60)
            m = re.search(r'^Pages:\s*(\d+)', r.stdout.decode('utf-8', 'replace'), re.M)
            if m:
                info['pages'] = int(m.group(1))
        if pdftotext:
            r = subprocess.run([pdftotext, '-layout', str(pdf_path), '-'], capture_output=True, timeout=60)
            if r.returncode == 0:
                parts = r.stdout.decode('utf-8', 'replace').split('\f')
                if parts and not parts[-1].strip():
                    parts.pop()
                info['texts'] = parts
        if pdftoppm and info['pages']:
            for i in range(1, info['pages'] + 1):
                base = Path(outdir) / ('page-%03d' % i)
                r = subprocess.run([pdftoppm, '-png', '-r', '72', '-f', str(i), '-l', str(i),
                                    '-singlefile', str(pdf_path), str(base)],
                                   capture_output=True, timeout=90)
                if r.returncode == 0 and base.with_suffix('.png').is_file():
                    info['previews'].append(base.with_suffix('.png').name)
        info['ok'] = info['pages'] > 0 and len(info['texts']) >= info['pages']
        if not info['ok']:
            info['error'] = info['error'] or 'PDF tools did not return complete page information'
    except Exception as e:
        info['error'] = (info['error'] or '') + '; fallback ' + type(e).__name__
    return info


def placeholder_records_in_slide(pkg, slide_part):
    root = pkg.load(slide_part)
    out = []
    if root is None:
        return out
    try:
        tree = P.sp_tree(root)
    except Exception:
        return out
    for el in P.shape_elements(tree):
        if not P.is_placeholder(el):
            continue
        key = None
        ph = P.ph_of(el)
        if ph is not None:
            t = ph.get('type') or 'obj'
            idx = str(ph.get('idx')) if ph.get('idx') is not None else '0'
            key = (t, idx)
        out.append({'el': el, 'kind': P.local(el.tag), 'key': key})
    return out


def has_visual_override(el):
    for child in el:
        if isinstance(child.tag, str) and P.local(child.tag) == 'style':
            return True
    spPr = None
    for child in el:
        if isinstance(child.tag, str) and P.local(child.tag) == 'spPr':
            spPr = child
            break
    if spPr is not None and len([c for c in spPr if isinstance(c.tag, str)]) > 0:
        return True
    for node in el.iter():
        if not isinstance(node.tag, str):
            continue
        if P.local(node.tag) not in ('rPr', 'endParaRPr', 'defRPr'):
            continue
        for attr in ('sz', 'b', 'i', 'u', 'strike', 'kern', 'cap', 'spc', 'normalise'):
            if attr in node.attrib:
                return True
        for child in node:
            if not isinstance(child.tag, str):
                continue
            if P.local(child.tag) in ('solidFill', 'gradFill', 'pattFill', 'noFill', 'latin', 'ea',
                                      'cs', 'sym', 'highlight', 'ln', 'effectLst', 'effectDag'):
                return True
    return False


def picture_signature(pkg, slide_part):
    root = pkg.load(slide_part)
    out = []
    if root is None:
        return out
    rels = pkg.rel_map(slide_part)
    for el in root.el.iter():
        if not isinstance(el.tag, str) or P.local(el.tag) != 'pic':
            continue
        crops = [dict(x.attrib) for x in el.iter()
                 if isinstance(x.tag, str) and P.local(x.tag) == 'srcRect']
        hashes = []
        for blip in el.iter():
            if not isinstance(blip.tag, str) or P.local(blip.tag) != 'blip':
                continue
            rid = blip.get('{%s}embed' % R_NS)
            rel = rels.get(rid)
            if rel and not rel['external'] and pkg.has(rel['resolved']):
                hashes.append(sha256_bytes(pkg.read(rel['resolved'])))
            else:
                hashes.append(None)
        out.append((tuple(hashes), tuple(sorted(tuple(sorted(c.items())) for c in crops))))
    return out


def app_metadata_ok(pkg, n, size):
    if not pkg.has('docProps/app.xml'):
        return True, 'no docProps/app.xml'
    root = pkg.load('docProps/app.xml')
    slides_el = root.find('Slides')
    fmt_el = root.find('PresentationFormat')
    slides = slides_el.el.text if slides_el is not None else None
    fmt = fmt_el.el.text if fmt_el is not None else ''
    ratio = size[0] / float(size[1]) if size and size[1] else 0
    ok_slides = str(slides).strip() == str(n)
    low = (fmt or '').strip().casefold()
    if abs(ratio - 16 / 9.0) < 0.03:
        ok_fmt = ('widescreen' in low) or ('16:9' in low)
    elif abs(ratio - 4 / 3.0) < 0.03:
        ok_fmt = ('4:3' in low) and ('16:9' not in low)
    else:
        ok_fmt = bool(fmt)
    return ok_slides and ok_fmt, 'Slides=%s PresentationFormat=%s' % (slides, fmt)


def check_deck(case, plan, src, tpl, dest, report, output, result, workorder=None,
               plan_problems=None, save_cb=None, required_status=None, status_source=None):
    a, b, t = [P.Pptx(str(x)) for x in (src, dest, tpl)]
    original, converted, target = map(P.Presentation, (a, b, t))
    before, after = original.slides(), converted.slides()
    n = len(before)
    issues = result['exceptions']
    flags = result['compliance_checks']
    flags['page_count'] = bool(n) and n == len(after) and (
        plan.get('slide_count') is None or n == int(plan['slide_count']))
    flags['canvas'] = converted.size == target.size
    sz_el = converted.xml.find('sldSz', 'presentationml')
    size_type = sz_el.get('type') if sz_el is not None else None
    ratio = converted.size[0] / float(converted.size[1]) if converted.size[1] else 0
    flags['slide_size_type'] = (
        size_type == 'screen16x9' if abs(ratio - 16 / 9.0) < 0.03 else
        size_type == 'screen4x3' if abs(ratio - 4 / 3.0) < 0.03 else bool(size_type))
    templates = [x for x in t.names()
                 if x.startswith(('ppt/slideMasters/', 'ppt/slideLayouts/', 'ppt/theme/'))]
    flags['template_parts'] = bool(templates) and all(
        t.has(x) and b.has(x) and t.read(x) == b.read(x) for x in templates)
    flags['metadata'], meta_detail = app_metadata_ok(b, n, converted.size)
    if not flags['metadata']:
        issues.append('app.xml metadata not synced: ' + meta_detail)
    pdf = output / 'presentation.pdf'
    ok, engine, logs = export_pdf(str(dest), str(pdf))
    result['export_engine'] = engine
    if ok:
        result['export_artifact'] = pdf.name
        result['hashes']['pdf'] = sha256(str(pdf))
    else:
        issues.append('No PDF export. Install LibreOffice Impress or use Windows PowerPoint.')
    pdfinfo = inspect_pdf(pdf, n, output) if ok else {
        'ok': False, 'pages': 0, 'texts': [], 'previews': [], 'error': 'no PDF'}
    flags['pdf_pages'] = bool(ok and pdfinfo['ok'] and pdfinfo['pages'] == n)
    if 'fonts' in pdfinfo:
        flags['pdf_fonts'] = bool(pdfinfo.get('fonts_embedded_ok'))
        if not flags['pdf_fonts']:
            issues.append('PDF fonts not embedded: %s' % ', '.join(pdfinfo.get('fonts_not_embedded') or ['unknown']))
    if ok and not pdfinfo['ok']:
        issues.append('PDF exists but could not be inspected: ' + str(pdfinfo.get('error') or 'unknown'))
    if ok and pdfinfo['ok'] and pdfinfo['pages'] != n:
        issues.append('PDF page count %s != %s' % (pdfinfo['pages'], n))
    total = plan.get('total_seconds')
    if total is not None:
        try:
            flags['timing'] = sum(
                (x.get('seconds') if isinstance(x.get('seconds'), (int, float)) else -1)
                for x in result.get('content_map', []) if x.get('seconds') is not None) == int(total) \
                and all(isinstance(x.get('seconds'), (int, float)) and x.get('seconds') >= 0
                        for x in result.get('content_map', [])) and len(result.get('content_map', [])) == n
        except Exception:
            flags['timing'] = False
    specs = plan.get('pages', [])
    result['content_map'] = []
    map_len = min(len(before), len(after), len(report.get('pages', [])))
    if len(after) != n or len(report.get('pages', [])) != n:
        issues.append('Slide/page mapping mismatch after adaptation: source=%d dest=%d report=%d'
                      % (n, len(after), len(report.get('pages', []))))
    for i in range(map_len):
        x, y, rec = before[i], after[i], report['pages'][i]
        srcpart, outpart = x['part'], y['part']
        layout = converted.layout_of_slide(outpart)
        spec = specs[i] if i < len(specs) and isinstance(specs[i], dict) else {}
        checks = {
            'layout': bool(layout and layout['part'] == rec['layout_part'] and
                           layout['name'] == rec['layout'] and
                           (not spec.get('layout') or layout['name'] == spec.get('layout'))),
            'notes': P.notes_text_of(a, srcpart) == P.notes_text_of(b, outpart),
            'source_text': strings(a, srcpart) == strings(b, outpart),
            'unique_ids': False,
            'slide_relationships': False,
            'object_types': False,
            'placeholder_inheritance': True,
            'no_crop': True,
            'media_bytes': True,
        }
        body = b.load(outpart).el
        ids = [e.get('id') for e in body.iter()
               if isinstance(e.tag, str) and P.local(e.tag) == 'cNvPr']
        checks['unique_ids'] = len(set(ids)) == len(ids)
        refs = {v for el in body.iter() for k, v in el.attrib.items()
                if k.startswith('{' + R_NS + '}')}
        checks['slide_relationships'] = refs <= {
            r['id'] for r in b.rels(outpart) if r['external'] or b.has(r['resolved'])}

        def kinds(pkg, name):
            root = pkg.load(name)
            if root is None:
                return []
            return [P.local(e.tag) for e in root.el.iter()
                    if isinstance(e.tag, str) and P.local(e.tag) in
                    ('graphicFrame', 'pic', 'grpSp', 'cxnSp', 'tbl', 'chart')]

        checks['object_types'] = kinds(a, srcpart) == kinds(b, outpart)
        out_ph = placeholder_records_in_slide(b, outpart)
        out_by_key = {}
        for phrec in out_ph:
            if phrec['key'] is not None:
                out_by_key.setdefault(phrec['key'], []).append(phrec)
        mapped_ok = True
        for obj in rec.get('objects', []):
            dest_info = obj.get('destination') or {}
            if dest_info.get('kind') != 'placeholder':
                continue
            key = (dest_info.get('type'), str(dest_info.get('idx')))
            matches = out_by_key.get(key) or []
            if not matches:
                mapped_ok = False
                continue
            if obj.get('kind') == 'sp':
                el = matches[0]['el']
                if has_visual_override(el):
                    mapped_ok = False
        checks['placeholder_inheritance'] = mapped_ok
        src_sig = picture_signature(a, srcpart)
        dst_sig = picture_signature(b, outpart)
        checks['media_bytes'] = [s[0] for s in src_sig] == [s[0] for s in dst_sig]
        checks['no_crop'] = [s[1] for s in src_sig] == [s[1] for s in dst_sig]
        warnings = list(rec.get('warnings') or []) + list(spec.get('limitations') or [])
        if pdfinfo['ok'] and i < len(pdfinfo['texts']):
            rendered = pdfinfo['texts'][i]
            compact_text = compact(rendered)
            src_strings = [s for s in strings(a, srcpart) if s]
            checks['rendered_text'] = bool(compact_text) and all(compact(s) in compact_text for s in src_strings)
        else:
            checks['rendered_text'] = False
            warnings.append('PDF text/preview unavailable for this page.')
        changes = ['Rebound to ' + rec['layout']]
        if rec.get('stripped_styles'):
            changes.append('Inherited template styling on %s placeholder(s); removed direct visual overrides'
                           % rec.get('stripped_styles'))
        if any((o.get('destination') or {}).get('kind') == 'demoted_shape' for o in rec.get('objects', [])):
            changes.append('Unmatched placeholder(s) demoted to free shape with recorded geometry')
        page = {
            'page': i + 1,
            'sources': spec.get('sources') or ['%s#slide=%d' % (Path(src).name, i + 1)],
            'seconds': spec.get('seconds'),
            'changes': changes,
            'checks': checks,
            'limitations': list(dict.fromkeys(warnings)),
            'objects': rec.get('objects', []),
            'layout': rec.get('layout'),
            'layout_part': rec.get('layout_part'),
            'master': rec.get('layout_master'),
            'layout_selection': rec.get('layout_selection'),
        }
        if i < len(pdfinfo.get('previews', [])):
            page['preview'] = pdfinfo['previews'][i]
        result['content_map'].append(page)
        bad = [k for k, v in checks.items() if not v]
        if bad:
            issues.append('Check page %d: %s %s' % (i + 1, ','.join(bad), ' '.join(warnings)))
    # add missing contract fields and fill timing if plan/result mismatch
    for field in contract_fields(case):
        if field not in result:
            result[field] = None
            issues.append('Additional contract field requires explicit mapping: ' + field)
    failed_global = [k for k, v in flags.items() if v is False]
    if failed_global:
        issues.append('Global checks failed: ' + ','.join(failed_global))
    for p in plan_problems or []:
        result['limitations'].append(p)
    if required_status:
        result['required_status'] = required_status
        result['required_status_source'] = status_source
    result['status'] = required_status if not issues else 'partial'
    if save_cb:
        save_cb()


def main(argv=None):
    ap = argparse.ArgumentParser(description='Adapt a research deck to a real PPTX template and verify it.')
    ap.add_argument('--case', required=True, type=Path)
    ap.add_argument('--plan', type=Path, default=None, help='optional explicit plan; auto-read from workorder otherwise')
    ap.add_argument('--out', required=True, type=Path)
    ap.add_argument('--workorder', type=Path, default=None)
    ap.add_argument('--source', default=None, help='override starting deck path')
    ap.add_argument('--template', default=None, help='override target template path')
    ns = ap.parse_args(argv)
    out = ns.out
    out.mkdir(parents=True, exist_ok=True)
    # clear stale artifacts from an earlier run so failures cannot look current
    for name in ('presentation.pptx', 'presentation.pdf', 'plan.json'):
        p = out / name
        if p.is_file():
            p.unlink()
    for p in out.glob('page-*.png'):
        if p.is_file():
            p.unlink()
    if not json_active():
        # A missing lxml must not crash: report it in a machine-readable result.
        result = dependency_failure(out, ns.case, DEPENDENCY_ERROR)
        print('failed [dependency]: ' + LXML_MISSING)
        for item in result.get('exceptions', []):
            print('  ' + item)
        return 3
    case = {}
    result = initial_result(case)
    save = lambda: dump(out / 'result.json', result)
    save()
    plan_problems = []
    fatal = None
    try:
        case = read_json(ns.case)
        result = initial_result(case)
        wo_path, workorder = find_workorder(ns.case, ns.workorder)
        required_status, status_source = success_token(workorder, case)
        result['required_status'] = required_status
        result['required_status_source'] = status_source
        plan_in = read_json(ns.plan) if ns.plan else None
        if plan_in is None and workorder is None:
            raise ValueError('No plan supplied and no slide workorder found beside case.json')
        plan, plan_problems = build_plan(ns.case, workorder, plan_in, ns)
        dump(out / 'plan.json', plan)
        result['hashes'] = {}
        result['plan'] = plan
        result['inputs'] = {
            'case': rel_posix(ns.case, Path(ns.case).resolve().parent),
            'workorder': rel_posix(wo_path, Path(ns.case).resolve().parent) if wo_path else None,
            'starting_deck': plan['starting_deck'],
            'target_template': plan['target_template'],
        }
        save()
        src = resolve_input(plan['starting_deck'], [Path(ns.case).resolve().parent])
        tpl = resolve_input(plan['target_template'], [Path(ns.case).resolve().parent])
        if src is None or tpl is None:
            raise FileNotFoundError('Resolved plan paths are missing')
        dest = out / 'presentation.pptx'
        if dest.resolve() in (src.resolve(), tpl.resolve()):
            raise ValueError('Output overlaps input')
        lx, libxml = P.lxml_versions()
        if not P.lxml_available():
            raise P.PptxError(LXML_MISSING)
        result['dependency_check'] = {
            'lxml': lx or 'present',
            'required': LXML_SPEC,
            'libxml2': libxml,
            'python': sys.version.split()[0],
            'import_error': None,
        }
        report = adapt(str(src), str(tpl), str(dest), recipe=plan)
        result.update(editable_source=dest.name,
                      hashes={'source': report['source_sha256'],
                              'template': report['template_sha256'],
                              'output': report['output_sha256']},
                      scale=report.get('scale'), app_props_synced=report.get('app_props_synced'))
        # provisional page map is persisted before PDF export, preserving early value
        specs = plan.get('pages', [])
        result['content_map'] = []
        for i, rec in enumerate(report.get('pages', [])):
            spec = specs[i] if i < len(specs) and isinstance(specs[i], dict) else {}
            result['content_map'].append({
                'page': i + 1,
                'sources': spec.get('sources') or ['%s#slide=%d' % (Path(src).name, i + 1)],
                'seconds': spec.get('seconds'),
                'changes': ['Rebound to ' + rec.get('layout', '')],
                'checks': {},
                'limitations': list(dict.fromkeys(list(rec.get('warnings') or []) +
                                                  list(spec.get('limitations') or []))),
                'layout': rec.get('layout'),
                'layout_part': rec.get('layout_part'),
                'master': rec.get('layout_master'),
            })
        save()
        check_deck(case, plan, src, tpl, dest, report, out, result,
                   workorder=workorder, plan_problems=plan_problems, save_cb=save,
                   required_status=required_status, status_source=status_source)
    except P.PptxError as e:
        if 'lxml' in str(e):
            result['exceptions'] = [LXML_MISSING, 'Details: ' + str(e)[:200]]
            result['status'] = 'failed'
            result['dependency_check'] = {
                'lxml': 'missing',
                'required': LXML_SPEC,
                'install': LXML_INSTALL,
                'python': sys.version.split()[0],
                'import_error': str(e)[:200],
            }
            result['limitations'] = list(dict.fromkeys(
                list(result.get('limitations') or []) +
                ['No editable deck was produced; install lxml and re-run.']))
        else:
            fatal = e
    except Exception as e:
        fatal = e
    if fatal is not None:
        result.setdefault('exceptions', []).append(type(fatal).__name__ + ': ' + str(fatal)[:300])
        result['status'] = 'partial'
        result.setdefault('limitations', [])
        if plan_problems:
            result['limitations'].extend(plan_problems)
    try:
        save()
    except Exception:
        pass
    status = result.get('status')
    print(status, result.get('exceptions', []))
    if status in ('failed', 'error'):
        return 2
    return 0 if status != 'partial' else 3


if __name__ == '__main__':
    sys.exit(main())
