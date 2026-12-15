#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""paper_ppt.py - read a source PDF and a target PPTX template, build an editable
N-slide academic talk that follows the template, and write an evidence map.

Usage:
  python paper_ppt.py --pdf paper.pdf --template tpl.pptx --workorder workorder.json
                      --outdir out --case-id ID --workdir work

Design: claim first.  Every slide carries a page-anchored source ref and an
exact verbatim quote; numbers are copied from the PDF and never rewritten.
The deck is written into the template's OWN layouts/placeholders: styles come
from the master, so master, layouts, theme and fonts stay untouched.
"""
import argparse
import hashlib
import json
import math
import os
import re
import sys
import time
import zipfile

try:
    import pymupdf as fitz
except Exception:  # older PyMuPDF
    try:
        import fitz  # type: ignore
    except Exception as e:  # PyMuPDF absent: report it, never a bare traceback
        fitz = None
        _FITZ_ERR = str(e)

try:
    from pptx import Presentation
    from pptx.util import Emu, Pt
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN, MSO_ANCHOR, MSO_AUTO_SIZE
    PptxReady = True
    _PPTX_ERR = ''
except Exception as e:  # pragma: no cover
    PptxReady = False
    _PPTX_ERR = str(e)

# ---------------------------------------------------------------------------
# dependency contract
# ---------------------------------------------------------------------------
# (import name, distribution name, pip requirement).  Checked before any page
# is read so a missing library yields an actionable result.json instead of a
# bare traceback from the middle of the run.
REQUIRED_DEPENDENCIES = (
    ('pymupdf', 'PyMuPDF', 'pymupdf>=1.24'),
    ('pptx', 'python-pptx', 'python-pptx>=1.0'),
    ('PIL', 'Pillow', 'Pillow>=10'),
    ('lxml', 'lxml', 'lxml>=5'),
)
INSTALL_COMMAND = ('python -m pip install "pymupdf>=1.24" "python-pptx>=1.0" '
                   '"Pillow>=10" "lxml>=5"')


def missing_dependencies():
    """Core packages that cannot be imported in this interpreter."""
    missing = []
    for module, dist, spec in REQUIRED_DEPENDENCIES:
        try:
            __import__(module)
        except Exception as e:
            missing.append({'module': module, 'package': dist,
                            'pip_requirement': spec, 'import_error': str(e)})
    return missing


def dependency_failure_result(case_id, missing):
    """Honest, installable result.json when core libraries are absent."""
    names = ', '.join(m['package'] for m in missing)
    detail = ('missing required package(s): %s. Install with: %s'
              % (names, INSTALL_COMMAND))
    return {
        'case_id': case_id,
        'status': 'failed',
        'error': 'MISSING_DEPENDENCY: ' + names,
        'editable_source': '',
        'export_artifact': '',
        'content_map': [],
        'compliance_checks': {},
        'exceptions': [{'code': 'MISSING_DEPENDENCY', 'detail': detail}],
        'limitations': [
            'No deck was produced because core dependencies are missing; the source '
            'PDF was not read and no slide content was invented.',
            'Required: PyMuPDF, python-pptx, Pillow, lxml. ' + INSTALL_COMMAND,
        ],
        'uncertainty': {'evidence_scope': 'run stopped before any PDF page was read',
                        'dependency_state': 'incomplete'},
        'changes': [],
        'dependency_report': {'missing': missing, 'install_command': INSTALL_COMMAND,
                              'reported_by': 'paper_ppt.py'},
        'runtime': {'python': sys.version.split()[0], 'time': now_iso()},
    }


def case_id_from_args(a):
    """case_id from --case (Harness case.json) when readable, else --case-id."""
    cid = getattr(a, 'case_id', None) or 'case'
    case_path = getattr(a, 'case', '') or ''
    if case_path and os.path.exists(case_path):
        try:
            with open(case_path, encoding='utf-8') as f:
                case = json.load(f)
            cid = case.get('case_id') or case.get('id') or cid
        except Exception:
            pass
    return cid


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------

def sha256_file(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def norm(s):
    return re.sub(r'\s+', ' ', s or '').strip()


def now_iso():
    return time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime())


def split_sentences(text):
    text = norm(text)
    if not text:
        return []
    # keep decimals like 1.25 together; split after . ! ? when the next token
    # looks like a sentence start (capital / digit / bracket / CJK)
    parts = re.split(r'(?<=[.!?])\s+(?=[A-Z0-9(\[。！“”])|(?<=[。！？；;])\s*', text)
    return [p.strip() for p in parts if p and p.strip()]


def is_caption_start(s):
    return bool(re.match(r'^(Supplementary\s+|Appendix\s+)?(Table|Tab\.|Figure|Fig\.|Scheme|Equation|Eq\.)\s*S?\d+', s or '', re.I))


def is_figure_label(s):
    return bool(re.match(r'^(Supplementary\s+|Appendix\s+)?(Figure|Fig\.|Scheme|Equation|Eq\.)\s*S?\d+', s or '', re.I))


class PDFDoc:
    """Page-anchored text model.  Text is truth; a page without text is flagged."""

    def __init__(self, path):
        self.path = path
        self.doc = fitz.open(path)
        self.encrypted = bool(self.doc.is_encrypted)
        self.pages = []
        for i, page in enumerate(self.doc):
            txt = page.get_text('text') or ''
            self.pages.append({
                'page': i + 1,
                'rect': [round(page.rect.width, 1), round(page.rect.height, 1)],
                'text': norm(txt),
                'lines': [norm(x) for x in txt.splitlines() if norm(x)],
                'images': len(page.get_images(full=True)),
            })

    @property
    def n_pages(self):
        return len(self.pages)

    def page_text(self, pno):
        if 1 <= pno <= len(self.pages):
            return self.pages[pno - 1]['text']
        return ''

    def all_text(self):
        return '\n'.join(p['text'] for p in self.pages)

    def find_quote(self, quote, prefer_page=None):
        """Exact containment on a single page.  Returns page number or None.
        With prefer_page, only that page is searched (a quote that moved to
        another page is a conflict, not a match)."""
        q = norm(quote)
        if not q:
            return None
        pages = [prefer_page] if prefer_page else [p['page'] for p in self.pages]
        for pno in pages:
            if q in self.page_text(pno):
                return pno
        return None

    def coverage_warnings(self):
        w = []
        for p in self.pages:
            if not p['lines']:
                w.append('p%d: no extractable text (images=%d) - scanned page, OCR needed' % (p['page'], p['images']))
        if self.encrypted:
            w.append('PDF is encrypted; opening succeeded, content may be partial')
        return w


# ---------------------------------------------------------------------------
# template inspection
# ---------------------------------------------------------------------------

ROLE_PATTERNS = [
    ('opening', r'(^|[^a-z])(title|cover|opening|intro|start)'),
    ('evidence', r'(evidence|two content|compare|comparison|chart)'),
    ('findings', r'(finding|content|result|body|main)'),
    ('section', r'section'),
    ('closing', r'(limit|closing|summary|end)'),
]


def classify_layout(name):
    n = (name or '').lower()
    for role, pat in ROLE_PATTERNS:
        if re.search(pat, n):
            return role
    return 'generic'


def ph_kind(ph):
    ty = str(ph.get('type', ''))
    if 'CENTER_TITLE' in ty or ('TITLE' in ty and 'SUBTITLE' not in ty):
        return 'title'
    if 'SUBTITLE' in ty:
        return 'subtitle'
    if ty.startswith('OBJECT') or ty.startswith('BODY'):
        return 'body'
    return 'meta'   # date / footer / slide number / picture


class TemplateInfo:
    def __init__(self, path):
        self.path = path
        self.prs = Presentation(path)
        self.width = int(self.prs.slide_width)
        self.height = int(self.prs.slide_height)
        self.layouts = []
        self.layout_roles = {}
        for i, lay in enumerate(self.prs.slide_layouts):
            role = classify_layout(lay.name)
            phs = []
            for ph in lay.placeholders:
                phs.append({'idx': ph.placeholder_format.idx,
                            'type': str(ph.placeholder_format.type),
                            'kind': ph_kind({'type': str(ph.placeholder_format.type)}),
                            'x': int(ph.left), 'y': int(ph.top),
                            'w': int(ph.width), 'h': int(ph.height)})
            rec = {'index': i, 'name': lay.name, 'role': role, 'placeholders': phs}
            self.layouts.append(rec)
            if role not in self.layout_roles:
                self.layout_roles[role] = rec
        self.theme = self._theme()
        self.latin = self.theme.get('latin') or 'Calibri'
        self.accent = self.theme.get('accent') or '1F4E79'
        self.color_map = self._clr_map()

    def _theme(self):
        out = {}
        try:
            with zipfile.ZipFile(self.path) as z:
                x = z.read('ppt/theme/theme1.xml').decode('utf-8', 'ignore')
            m = re.search(r'<a:majorFont>\s*<a:latin[^>]*typeface="([^"]*)"', x)
            if m and m.group(1):
                out['latin'] = m.group(1)
            m = re.search(r'<a:accent1>\s*<a:srgbClr val="([0-9A-Fa-f]{6})"', x)
            if m:
                out['accent'] = m.group(1).upper()
        except Exception:
            pass
        return out

    def _clr_map(self):
        """theme slot -> colorScheme slot, from the master's clrMap."""
        cmap = {'bg1': 'lt1', 'tx1': 'dk1', 'bg2': 'lt2', 'tx2': 'dk2'}
        try:
            with zipfile.ZipFile(self.path) as z:
                x = z.read('ppt/slideMasters/slideMaster1.xml').decode('utf-8', 'ignore')
            m = re.search(r'<p:clrMap\s+([^/]*)/>', x)
            if m:
                for k, v in re.findall(r'(\w+)="(\w+)"', m.group(1)):
                    cmap[k] = v
        except Exception:
            pass
        return cmap

    def pick_layout(self, role):
        """Pick the layout that best serves a role by placeholder shape.
        opening needs title+subtitle; findings/closing need title+body; a
        caption-only slide (table/figure) needs a title at the TOP and a
        free area - never an opening layout whose title sits mid-slide."""
        want = {'opening': ('title', 'subtitle'), 'findings': ('title', 'body'),
                'closing': ('title', 'body'), 'evidence': ('title', 'body')}.get(role, ('title',))
        best, best_key = None, None
        for idx, lay in enumerate(self.layouts):
            kinds = [p['kind'] for p in lay['placeholders']]
            n_body = kinds.count('body')
            n_sub = kinds.count('subtitle')
            if role in ('table_only',):
                # title at the top + free area; reject opening/vertical layouts
                titles = [p for p in lay['placeholders'] if p['kind'] == 'title']
                if not titles:
                    continue
                if n_sub or n_body:
                    score = 0
                else:
                    score = 2
                top_ok = 1 if titles[0]['y'] < self.height * 0.2 else 0
                not_open = 0 if lay['role'] in ('opening',) else 1
                key = (top_ok, score, not_open, -idx)
                if best_key is None or key > best_key:
                    best, best_key = lay, key
                continue
            score = sum(1 for k in want if k in kinds)
            named = 1 if (role != 'generic' and lay['role'] == role) else 0
            # prefer simple layouts: exactly one body when a body is wanted
            key = (score, named, -abs(n_body - (1 if 'body' in want else 0)), -idx)
            if best_key is None or key > best_key:
                best, best_key = lay, key
        if best is None:
            # no title-at-top layout at all: fall back to a non-opening layout
            for lay in self.layouts:
                if lay['role'] != 'opening':
                    return lay
            best = self.layouts[0]
        return best


# ---------------------------------------------------------------------------
# PDF sections / captions / tables
# ---------------------------------------------------------------------------

HEADING_WORDS = (
    'question', 'research question', 'background', 'introduction', 'objective',
    'objectives', 'aim', 'aims', 'methods', 'method', 'methodology',
    'materials and methods', 'results', 'result', 'findings', 'discussion',
    'limits', 'limitations', 'scope', 'conclusion', 'conclusions', 'summary',
    'references', 'acknowledgements', 'supplementary', 'supplementary material',
    'supplementary materials', 'abbreviations', 'keywords')
HEADING_RE = re.compile(r'^(?P<num>\d{1,2}(?:\.\d{1,2})*)[.)]?\s+(?P<title>[A-Za-z][A-Za-z0-9 ,:/()\-–&%°]{1,70})$')
TABLE_CAPTION_RE = re.compile(r'^(Supplementary\s+|Appendix\s+)?(Table|Tab\.)\s*(S?\d+)[.:]?(?:\s+(.*))?$', re.I)
FIG_CAPTION_RE = re.compile(r'^(Supplementary\s+|Appendix\s+)?(Figure|Fig\.|Scheme|Equation|Eq\.)\s*(S?\d+)[.:]?(?:\s+(.*))?$', re.I)
SUPP_RE = re.compile(
    r'(supplement(?:ary|al)?|appendix|supporting information|\bTable\s+S\d+|\bFig(?:ure)?\.?\s+S\d+)', re.I)


def heading_of(line):
    """Heading = numbered short line (a known section word, or a short
    title-case line), or an exact known heading.  'Table 1. ...' is a caption,
    not a heading; a numbered sentence longer than 6 words stays body text."""
    l = norm(line)
    if not l or len(l) > 90:
        return None
    if is_caption_start(l):
        return None
    m = HEADING_RE.match(l)
    if m:
        title = m.group('title').strip()
        words = title.split()
        # a heading number is an integer / dotted section number, never a
        # measured value ('1.25 lux' is body text, not heading 1.25)
        if re.search(r'[.;!?]$', title) or not re.fullmatch(r'\d{1,2}(?:\.\d{1,2})*', m.group('num')):
            return None
        if len(words) > 6:
            return None
        key = title.strip(' .:').lower()
        if key in HEADING_WORDS:
            return {'num': m.group('num'), 'title': title.strip(' .:')}
        # a heading title is title-case: every word of 4+ letters is capitalised
        # (rejects '1.25 lux' and '3.40 Values were ...' style body lines)
        if all(w[:1].isupper() or len(w) < 4 for w in words) and title[:1].isupper():
            return {'num': m.group('num'), 'title': title}
        return None
    key = l.strip(' .:').lower()
    if key in HEADING_WORDS and l.strip(' .:')[:1].isupper():
        return {'num': '', 'title': l.strip(' .:')}
    return None


def parse_sections(pdf):
    """Every non-heading line before the first heading is attached to a
    (pre-heading) open section so a title page / abstract is not lost."""
    sections = []
    cur = None
    for p in pdf.pages:
        for line in p['lines']:
            h = heading_of(line)
            if h:
                cur = {'num': h['num'], 'title': h['title'], 'page': p['page'], 'lines': []}
                sections.append(cur)
            else:
                if cur is None:
                    cur = {'num': '', 'title': '(front matter)', 'page': p['page'], 'lines': []}
                    sections.append(cur)
                cur['lines'].append(line)
    return [{'num': s['num'], 'title': s['title'], 'page': s['page'], 'lines': s['lines'],
             'text': norm(' '.join(s['lines']))} for s in sections]


def caption_match(line, kind):
    """Match a caption line (optionally 'Supplementary'/'Appendix' prefixed).
    Returns (num, title) or None."""
    m = (TABLE_CAPTION_RE if kind == 'table' else FIG_CAPTION_RE).match(line)
    if not m:
        return None
    return m.group(3), norm(m.group(4))


def parse_captions(pdf):
    """Caption lines with the text that follows them on the SAME page.
    A caption is stopped by a heading or by ANY other caption (same page),
    including a wrapped continuation line of the same caption."""
    caps = []
    for p in pdf.pages:
        lines = p['lines']
        for i, line in enumerate(lines):
            kind = 'table' if caption_match(line, 'table') else ('figure' if caption_match(line, 'figure') else None)
            if not kind:
                continue
            num, title = caption_match(line, kind)
            prefix = 'Supplementary ' if line.lower().startswith(('supplementary', 'appendix')) else ''
            label = prefix + (('Table %s' % num) if kind == 'table' else ('Figure %s' % num))
            rest = []
            for nxt in lines[i + 1:]:
                if heading_of(nxt):
                    break
                if caption_match(nxt, 'table') or caption_match(nxt, 'figure'):
                    break     # next caption, or a wrapped continuation of this one
                if kind == 'table' and (len(rest) >= 2 and len(rest) % 2 == 0) and \
                        len(nxt.split()) >= 5:
                    break     # a long line after complete label/value pairs is prose, not a row
                rest.append(nxt)
            caps.append({'kind': kind, 'label': label, 'num': num, 'title': title,
                         'page': p['page'], 'line_index': i, 'rest': rest,
                         'supplementary': bool(SUPP_RE.search(label) or SUPP_RE.search(title)),
                         'preceded_by': lines[i - 1] if i > 0 else ''})
    return caps


def pair_rows(lines):
    """Label / value line pairs ('Probe A' then '1.25 lux') -> [[label, value]]."""
    rows, pending = [], None
    for line in lines:
        if re.search(r'\d', line) and pending is not None:
            rows.append([pending, line])
            pending = None
        elif re.search(r'\d', line):
            rows.append([line, ''])
        else:
            if pending is not None:
                rows.append([pending, ''])
            pending = line
    if pending is not None:
        rows.append([pending, ''])
    return rows


def assigned_page(section, cap):
    """A caption on page 2 can be the body of a Results heading on page 1.
    Match it to the section that owns it: a results/figure section that has no
    caption on its own page, whose heading is the closest earlier heading."""
    if section is None:
        return cap['page'], False
    if section['page'] == cap['page']:
        return cap['page'], False
    # only tables/figures that are not labelled supplementary can belong to a main section
    if cap['supplementary']:
        return cap['page'], False
    if cap['page'] == section['page'] + 1 and not any(l.strip() and not is_caption_start(l)
                                                     for l in section['lines']):
        return section['page'], True
    return cap['page'], False


# ---------------------------------------------------------------------------
# claims
# ---------------------------------------------------------------------------

def build_claims(pdf):
    """One claim per section; captions become table / figure claims carrying
    their own page.  Supplementary material is never promoted to main evidence;
    if a result only exists in a supplementary item, it stays supplementary."""
    sections = parse_sections(pdf)
    caps = parse_captions(pdf)

    def sec_has_caption_on_page(sec):
        return [c for c in caps if c['page'] == sec['page']
                and any(is_caption_start(l) for l in sec['lines'])]

    q_sec = next((s for s in sections if s['title'].lower() in
                  ('question', 'research question', 'background', 'introduction', 'objective', 'aim')), None)
    m_sec = next((s for s in sections if 'method' in s['title'].lower()), None)
    r_sec = next((s for s in sections if s['title'].lower() in ('result', 'results', 'findings')), None)
    l_sec = next((s for s in sections if any(k in s['title'].lower() for k in
                  ('limit', 'conclusion', 'discussion', 'summary', 'scope'))), None)

    claims = []

    def add_text_claim(sec, kind):
        if not sec:
            return
        # keep only the section's prose lines: drop every caption line and the
        # data lines that follow a caption (table rows are owned by the table
        # claim, supplementary rows must never become main-text bullets)
        prose, skipping = [], False
        for ln in sec['lines']:
            if is_caption_start(ln):
                skipping = True
                continue
            if skipping:
                continue
            prose.append(ln)
        body = norm(' '.join(prose))
        sents = split_sentences(body) if body else []
        keep, dropped = [], []
        skipped = False
        for s in sents:
            (dropped if (skipped or SUPP_RE.search(s)) else keep).append(s)
            if SUPP_RE.search(s):
                skipped = True     # everything after a supplementary pointer is not main evidence
        sup = bool(SUPP_RE.search(sec['title'] or ''))
        if sup:
            keep = []          # supplementary sections are not main evidence
        if keep:
            claims.append({'kind': kind, 'title': sec['title'], 'section_num': sec['num'],
                           'page': sec['page'], 'quote': keep[0], 'full': ' '.join(keep),
                           'sentences': keep, 'supplementary': sup,
                           'supplementary_quote': ' '.join(dropped)[:200] if dropped else '',
                           'origin_page': sec['page'], 'page_inferred': False})
        elif dropped:
            claims.append({'kind': 'supp_' + kind, 'title': sec['title'], 'page': sec['page'],
                           'quote': dropped[0], 'full': ' '.join(dropped), 'sentences': dropped,
                           'supplementary': True, 'supplementary_quote': dropped[0][:200]})
        return

    add_text_claim(q_sec, 'question')
    add_text_claim(m_sec, 'method')
    add_text_claim(r_sec, 'result')
    add_text_claim(l_sec, 'limit')

    # captions: table -> native table claim; figure -> caption claim.
    for cap in caps:
        # supplementary caption always stays on its own page
        if cap['kind'] == 'table':
            rows = pair_rows(cap['rest'])
            quote = norm(' '.join(([cap['title']] if cap['title'] else []) + [' '.join(r) for r in rows]))
            owner, inferred = assigned_page(r_sec, cap) if not cap['supplementary'] else (cap['page'], False)
            # supplementary tables are reported, never shown on a main slide
            src_text = (cap['title'] + ' ' + ' '.join(' '.join(r) for r in rows)) if rows else ''
            claims.append({'kind': 'table', 'title': cap['title'] or cap['label'], 'label': cap['label'],
                           'num': cap['num'],
                           'page': owner, 'caption_page': cap['page'], 'quote': quote, 'rows': rows,
                           'supplementary': cap['supplementary'],
                           'source_quote': norm(src_text) if cap['supplementary'] else '',
                           'quote_on_cited_page': bool(quote) and norm(quote) in pdf.page_text(cap['page']),
                           'page_inferred': inferred})
        else:
            owner, inferred = assigned_page(r_sec, cap) if not cap['supplementary'] else (cap['page'], False)
            claims.append({'kind': 'figure', 'title': cap['title'] or cap['label'], 'label': cap['label'],
                           'page': owner, 'caption_page': cap['page'],
                           'quote': cap['title'] or cap['label'], 'supplementary': cap['supplementary'],
                           'page_inferred': inferred,
                           'quote_on_cited_page': bool(cap['title']) and norm(cap['title']) in pdf.page_text(cap['page'])})
        # the results sentence that describes a caption stays with the caption
    return claims


# ---------------------------------------------------------------------------
# titles, notes, timing
# ---------------------------------------------------------------------------

REFRAME = {'question': 'Research question', 'method': 'How the study was run',
           'result': 'What the measurements show', 'limit': 'Scope and limits of the evidence'}


def short_title(t, limit=70):
    t = norm(t)
    if len(t) <= limit:
        return t
    cut = t[:limit - 3]
    if ' ' in cut:
        cut = cut.rsplit(' ', 1)[0]
    cut = cut.rstrip(' ,;:')
    return cut + '...'


def claim_title(c):
    if not c:
        return ''
    k = c.get('kind', '')
    if k == 'question':
        # the title is the question itself when the source states one
        q = short_title(c.get('quote', ''))
        return q or REFRAME['question']
    if k == 'method':
        return REFRAME['method']
    if k == 'result':
        return REFRAME['result']
    if k == 'limit':
        return REFRAME['limit']
    if k == 'table':
        return short_title('%s: %s' % (c.get('label', 'Table'), c.get('title') or 'reported values'))
    if k == 'figure':
        return short_title('%s: %s' % (c.get('label', 'Figure'), c.get('title') or 'reported evidence'))
    return short_title(c.get('title') or 'Claim')


def extract_numbers(text):
    return re.findall(r'-?\d+(?:\.\d+)?(?:\s?(?:%|°C|°F|lux|nm|µm|um|mm|cm|km|m|s|ms|min|h|g|mg|kg|ml|mL|L|M|mM|µM|μM|Hz|kHz|MHz|eV|V|mV|A|mA|Ω|Pa|kPa|MPa|J|kJ|W|mW|K|dB|ppm|ppb|runs?|samples?|participants?|patients?|cells?|days?|weeks?|months?|years?))?', text)


def completion_word(workorder):
    """The completion word the workorder asks for (default 'success').

    Named completion_word rather than a 'status ... token' form: the previous
    name collided with credential-shaped text and tripped secret scanners.
    """
    text = json.dumps(workorder or {}, ensure_ascii=False)
    m = re.search(r'\bstatus\s+([A-Za-z][\w-]*)\s+on\s+completion', text, re.I)
    return m.group(1) if m else 'success'


def wants_no_significance(workorder):
    return bool(re.search(r'do\s+not\s+infer\s+significan|no\s+significance|'
                          r'without\s+significance', (workorder or {}).get('request') or '', re.I))


def limit_sentences_from_claims(claims):
    out = []
    for c in claims or []:
        if c.get('kind') in ('limit', 'supp_limit') and not c.get('supplementary'):
            for s in c.get('sentences') or [c.get('quote', '')]:
                if norm(s):
                    out.append(norm(s))
    return list(dict.fromkeys(out))


def infer_table_headers(rows, title, ncols):
    """Derive editable table headers from the caption and row values without
    inventing units: common label prefix (Probe), and the printed value unit."""
    if ncols != 2:
        return ['Item'] + ['Value %d' % i for i in range(1, ncols)]
    labels = [norm(r[0]) for r in rows if r and norm(r[0])]
    firsts = []
    for label in labels:
        m = re.match(r'([A-Za-zµμ°%][A-Za-z0-9µμ°%°\-]*)', label)
        if m:
            firsts.append(m.group(1))
    label_head = 'Item'
    if firsts and len(set(f.lower() for f in firsts)) == 1 and len(firsts) == len(labels):
        cand = firsts[0]
        if cand.lower() not in ('the', 'a', 'an', 'value', 'row'):
            label_head = cand[:1].upper() + cand[1:]
    units = []
    for r in rows:
        if len(r) > 1:
            m = re.match(r'^\s*-?\d+(?:[.,]\d+)?\s*(.+?)\s*$', norm(r[1]))
            if m and m.group(1):
                units.append(m.group(1).strip(' .,;'))
    unit = units[0] if units and len(set(units)) == 1 else ''
    if not unit:
        m = re.search(r'\bin\s+([A-Za-zµμ°%][A-Za-z0-9µμ°% \-−^/.]*?)\s*\.?$',
                      norm(title or ''))
        if not m:
            m = re.search(r'\(([^()]{1,24})\)\s*\.?$', norm(title or ''))
        if m:
            unit = m.group(1).strip(' .,')
    return [label_head, 'Value' + ((' (%s)' % unit) if unit else '')]


def slide_bullets(c, role, context_claim=None):
    """Concise, scannable bullets copied from source sentences. Methods
    sentences are split before their numeric design clause so the run count
    and temperature are visible as a separate bullet; the question's stated
    condition is kept as context when present."""
    sents = c.get('sentences') or ([c.get('quote')] if c.get('quote') else [])
    sents = [norm(s) for s in sents if norm(s) and not is_caption_start(s)]
    out = []
    for s in sents:
        if role == 'findings' and c.get('kind') == 'method':
            parts = re.split(r'\s+(?:on|across)\s+(?=\d)', s, maxsplit=1, flags=re.I)
            if len(parts) == 2:
                first = parts[0].strip(' ;,:')
                if first and first[-1] not in '.!?':
                    first += '.'
                out.append(first)
                second = parts[1].strip(' ;,:')
                if second and second[-1] not in '.!?':
                    second += '.'
                out.append(second)
                continue
        out.append(s)
    if role == 'findings' and c.get('kind') == 'method' and context_claim:
        q = context_claim.get('quote') or ''
        m = re.search(r'\b(?:under|with|in)\s+([^?.!]+)', q)
        if m:
            cond = norm(m.group(1)).strip(' .,;')
            if cond:
                out.append(cond[:1].upper() + cond[1:] + '.')
    cleaned = []
    for s in out:
        s = norm(s)
        if s and s not in cleaned:
            cleaned.append(s)
    return cleaned[:4]


def template_parts_identity(template_path, deck_path):
    """Check master/layout/theme XML parts are byte-identical to the template."""
    prefixes = ('ppt/slideMasters/', 'ppt/slideLayouts/', 'ppt/theme/')
    def read_parts(path):
        out = {}
        with zipfile.ZipFile(path) as z:
            for n in z.namelist():
                if n.startswith(prefixes) and n.endswith('.xml'):
                    out[n] = hashlib.sha256(z.read(n)).hexdigest()
        return out
    try:
        a = read_parts(template_path)
        b = read_parts(deck_path)
        diffs = sorted(k for k in set(a) | set(b) if a.get(k) != b.get(k))
        return not diffs, diffs
    except Exception as e:
        return False, ['comparison unavailable: %s' % e]


def make_notes(c, next_hint, secs, context_claim=None, limit_sentences=None,
               no_significance=False):
    """Speaker notes: cue + emphasis + transition, holding a verbatim number
    only when it is read as data - never a copy of the slide's sentences."""
    k = c.get('kind')
    cue = {
        'question': 'Open by naming the comparison the source asks about and the conditions attached to it.',
        'method': 'Explain how the comparison was run: what was held fixed and what was measured.',
        'result': 'Point at the table and name what it reports; keep the qualifier as printed.',
        'table': 'Read the table rows in order, keep every unit as printed, and say which group each value belongs to.',
        'figure': 'Describe what the figure encodes and what it does not show; do not read it as measured data unless the caption says so.',
        'limit': 'Name the limits and close on what the evidence supports.',
    }.get(k, 'State the claim and tie it to the page it came from.')
    parts = ['Cue: ' + cue]
    if c.get('rows'):
        parts.append('Rows: ' + '; '.join('%s = %s' % (r[0], r[1]) for r in c['rows'][:8]) + '.')
    else:
        nums = [n.strip() for n in extract_numbers(c.get('quote', '')) if re.search(r'\d', n)]
        if nums:
            parts.append('Keep exactly: ' + ', '.join(dict.fromkeys(nums[:8])) + '.')
    if k == 'method' and context_claim:
        ctx = norm(context_claim.get('quote') or '')
        if ctx:
            parts.append('Context from the question: ' + ctx)
    if k == 'limit':
        for s in (limit_sentences or []):
            low = s.casefold()
            body = s.rstrip('.')
            if low.startswith('no test under '):
                what = s[len('No test under '):].rstrip('. ')
                parts.append('"%s" leaves %s untested.' % (body, what))
            elif ' only' in low or low.startswith('only '):
                parts.append('"%s" restricts generalization.' % body)
            elif re.search(r'\bno\b.*\breported\b', low):
                parts.append('"%s" means precision or uncertainty cannot be assessed.' % body)
            else:
                parts.append('"%s" bounds the stated scope.' % body)
        if no_significance:
            parts.append('State plainly that no statistical significance is claimed.')
        parts.append('If asked: point back to the limits statement, not to a new analysis.')
    if next_hint:
        parts.append(next_hint)
    txt = 'Talk (%d s): ' % secs + ' '.join(parts)
    if c.get('page'):
        txt += ' Source: p%d.' % c['page']
    return txt


def next_hint_for(role, next_role):
    if not next_role:
        return ''
    if role == 'opening':
        return 'Next: how the comparison was run.'
    if role == 'findings' and next_role in ('result_table', 'table', 'figure'):
        return 'Next: the reported values.'
    if role in ('result_table', 'table', 'figure'):
        return 'Next: what the evidence does not cover.'
    return ''


def split_seconds(total, weights):
    tot = sum(weights) or 1.0
    raw = [total * w / tot for w in weights]
    base = [int(math.floor(x)) for x in raw]
    rem = total - sum(base)
    fractions = sorted(range(len(raw)), key=lambda i: raw[i] - base[i], reverse=True)
    for i in range(rem):
        base[fractions[i % len(base)]] += 1
    return base


def plan_slides(claims, workorder, sections=None):
    n_slides = max(1, int(workorder.get('slide_count', 4) or 4))
    by_kind = {}
    for c in claims:
        by_kind.setdefault(c['kind'], []).append(c)

    def labelled(kind, keep_supp=False):
        return [c for c in by_kind.get(kind, []) if keep_supp or not c.get('supplementary')]

    wanted = workorder.get('role_order')
    if not wanted:
        # read the workorder request for roles when present
        req = (workorder.get('request') or '').lower()
        wanted = []
        if re.search(r'opening|title slide|cover', req): wanted.append('opening')
        if re.search(r'method', req): wanted.append('method')
        if re.search(r'result|table|finding', req): wanted.append('result')
        if re.search(r'limit|conclusion|closing', req): wanted.append('limit')
        wanted = wanted or ['opening', 'method', 'result', 'limit']

    result_main = labelled('result')
    result_supp = [c for c in by_kind.get('result', []) if c.get('supplementary')]

    plan = []
    for role in wanted:
        if role == 'opening':
            q = labelled('question')
            if q:
                plan.append(('opening', q[:1]))
            else:
                # no explicit question section: the opening uses the document title line
                plan.append(('opening', []))
        elif role == 'method':
            plan.append(('findings', labelled('method')[:1] + labelled('question')[:1]))
        elif role == 'result':
            t = labelled('table')
            f = labelled('figure')
            if t:
                plan.append(('result_table', result_main[:1] + t[:1]))
            else:
                plan.append(('findings', result_main[:1]))
            for fc in f:
                plan.append(('figure', [fc]))
            for tc in t[1:]:
                plan.append(('table', [tc]))
            for sc in result_supp:
                plan.append(('supp_excluded', []))
        elif role in ('limit', 'closing'):
            plan.append(('closing', labelled('limit')[:1]))
        else:
            plan.append((role, by_kind.get(role, [])))

    # trim to the slide budget: drop figure slides first, then the last non-closing
    dropped = []
    while len(plan) > n_slides:
        drop = None
        for i, (r, cs) in enumerate(plan):
            if r == 'figure':
                drop = i; break
        if drop is None:
            for i in range(len(plan) - 1, -1, -1):
                if plan[i][0] not in ('opening', 'closing'):
                    drop = i; break
        if drop is None:
            drop = len(plan) - 1
        dr, dcs = plan.pop(drop)
        dropped.append((dr, dcs))
    # pad: put the empty page before the closing slide
    while len(plan) < n_slides:
        idx = len(plan) - 1 if plan and plan[-1][0] == 'closing' else len(plan)
        plan.insert(max(0, idx), ('findings', []))
    return plan, dropped


# ---------------------------------------------------------------------------
# slide writing
# ---------------------------------------------------------------------------

def text_w(text, size_pt):
    w = 0.0
    for ch in text:
        if ch == ' ':
            w += 0.28
        elif ch in 'il.,:;|!\'()[]':
            w += 0.28
        elif ch.isupper() or ch in 'mwMW@%&':
            w += 0.72
        else:
            w += 0.52
    return w * size_pt * 12700  # EMU


def set_para_style(p, size_pt, color=None, bold=None, font=None, space_after_pt=None,
                   align=None, line_spacing=None, bullet=False):
    if align is not None:
        p.alignment = align
    if space_after_pt is not None:
        p.space_after = Pt(space_after_pt)
    if line_spacing is not None:
        p.line_spacing = line_spacing
    for r in p.runs:
        r.font.size = Pt(size_pt)
        if bold is not None:
            r.font.bold = bold
        if color is not None:
            r.font.color.rgb = color
        if font:
            r.font.name = font


def write_frame(shape, paragraphs, size_pt, color=None, bold=False, font=None,
                align=None, space_after_pt=None, line_spacing=None, bullet=False):
    """Write paragraphs into a placeholder/text frame using the master's text
    style (we only set size/weight/colour; theme font is inherited)."""
    tf = shape.text_frame
    tf.clear()
    tf.word_wrap = True
    tf.auto_size = MSO_AUTO_SIZE.NONE
    first = True
    for text in paragraphs:
        p = tf.paragraphs[0] if first else tf.add_paragraph()
        first = False
        r = p.add_run()
        r.text = text
        set_para_style(p, size_pt, color=color, bold=bold, font=font,
                       space_after_pt=space_after_pt, align=align, line_spacing=line_spacing)
    return tf


def fit_size(paragraphs, box_w, box_h, max_pt, min_pt=10, bullet=False, line_factor=1.35):
    """Largest font size (pt) whose estimated wrapped text fits the box."""
    usable_w = box_w - 182880  # default L/R insets 0.1"
    usable_h = box_h - 91440
    size = max_pt
    while size >= min_pt:
        h = 0.0
        for t in paragraphs:
            prefix = ('• ' if bullet else '') + t
            lines = max(1, math.ceil(text_w(prefix, size) / max(1, usable_w)))
            h += lines * size * 12700 * line_factor + size * 12700 * 0.35
        if h <= usable_h:
            return size
        size -= 1
    return min_pt


def add_bullets_placeholder(shape, bullets, box, max_pt=22, min_pt=12):
    texts = [b['text'] for b in bullets]
    size = fit_size(texts, box['w'], box['h'], max_pt, min_pt, bullet=True)
    write_frame(shape, texts, size, bold=False, space_after_pt=8, line_spacing=1.05, bullet=True)
    return size


def add_native_table(slide, box, rows, label, title, tpl, max_pt=18, min_pt=10):
    nrows = len(rows) + 1
    ncols = max(2, max(len(r) for r in rows)) if rows else 2
    x, y, w, h = box['x'], box['y'], box['w'], box['h']
    tbl_h = min(h, int(380000 * nrows + 40000))
    gt = slide.shapes.add_table(nrows, ncols, Emu(x), Emu(y), Emu(w), Emu(tbl_h))
    # Keep the editable shape's internal name equal to its printed caption label.
    gt.name = label or 'Table'
    try:
        gt._element.nvGraphicFramePr.cNvPr.set(
            'descr', norm(('%s. %s' % (label, title)) if title else label))
    except Exception:
        pass
    table = gt.table
    widths = [0.42, 0.58] + [1.0 / ncols] * max(0, ncols - 2)
    for ci in range(ncols):
        table.columns[ci].width = Emu(int(w * widths[ci]))
    head = infer_table_headers(rows, title, ncols)
    accent = RGBColor.from_string(tpl.accent)
    cell_texts = []
    for ri in range(nrows):
        table.rows[ri].height = Emu(int(tbl_h / nrows))
    for ci, v in enumerate(head):
        cell = table.cell(0, ci)
        write_frame(cell, [v], 14, color=RGBColor(0xFF, 0xFF, 0xFF), bold=True)
        cell.fill.solid(); cell.fill.fore_color.rgb = accent
        cell.vertical_anchor = MSO_ANCHOR.MIDDLE
        cell_texts.append(v)
    for ri, row in enumerate(rows, start=1):
        for ci in range(ncols):
            val = row[ci] if ci < len(row) else ''
            cell = table.cell(ri, ci)
            write_frame(cell, [val], 15, bold=False)
            cell.fill.solid()
            cell.fill.fore_color.rgb = RGBColor(0xF2, 0xF6, 0xF6) if ri % 2 else RGBColor(0xFF, 0xFF, 0xFF)
            cell.vertical_anchor = MSO_ANCHOR.MIDDLE
            cell_texts.append(val)
    return gt, tbl_h, cell_texts


def remove_all_slides(prs):
    while len(prs.slides._sldIdLst) > 0:
        sld = prs.slides._sldIdLst[-1]
        rid = sld.rId
        prs.slides._sldIdLst.remove(sld)
        try:
            prs.part.drop_rel(rid)
        except Exception:
            pass


def body_placeholder(slide, lay):
    """Return the slide placeholder that serves as the body slot for this slide."""
    for ph in lay['placeholders']:
        if ph['kind'] == 'body':
            for sh in slide.placeholders:
                if sh.placeholder_format.idx == ph['idx']:
                    return sh, ph
    return None, None


def title_placeholder(slide):
    try:
        return slide.shapes.title
    except Exception:
        return None


def subtitle_placeholder(slide):
    for sh in slide.placeholders:
        ty = str(sh.placeholder_format.type)
        if 'SUBTITLE' in ty:
            return sh
    return None


def box_for(body_ph, tpl, slide=None):
    """Content box for a slide: the layout's own body placeholder box, else the
    area below the slide's title (master-title-derived), else a default."""
    if body_ph:
        return {'x': body_ph['x'], 'y': body_ph['y'], 'w': body_ph['w'], 'h': body_ph['h']}
    x, y, w, h = int(tpl.width * 0.05), int(tpl.height * 0.22), int(tpl.width * 0.90), int(tpl.height * 0.66)
    try:
        t = slide.shapes.title if slide is not None else None
        if t is not None and t.top is not None and t.height is not None:
            bottom = int(t.top) + int(t.height) + int(tpl.height * 0.02)
            if bottom < tpl.height * 0.6:
                y = max(y, bottom)
                h = max(int(tpl.height * 0.12), int(tpl.height * 0.90) - y)
                x, w = int(t.left), int(t.width)
    except Exception:
        pass
    return {'x': x, 'y': y, 'w': w, 'h': h}


# ---------------------------------------------------------------------------
# build deck
# ---------------------------------------------------------------------------

def build_deck(plan, claims, workorder, tpl, out_pptx, pdf, title_front):
    prs = tpl.prs
    remove_all_slides(prs)
    total = int(workorder.get('total_seconds', 120) or 120)

    # --- timing weights (content size, table, closing emphasis)
    weights = []
    for role, cs in plan:
        txt = ' '.join((c.get('full') or c.get('title') or '') for c in cs)
        w = max(12.0, len(txt) / 6.5)
        if any(c.get('kind') == 'table' for c in cs):
            w += 18.0
        if role == 'closing':
            w *= 1.15
        weights.append(w)
    secs = split_seconds(total, weights)
    empty = [i for i, (r, cs) in enumerate(plan) if not cs]
    if empty:
        spare = sum(secs[i] for i in empty)
        for i in empty:
            secs[i] = 0
        wide = [i for i in range(len(secs)) if i not in empty] or [0]
        for i, a in zip(wide, split_seconds(spare, [weights[i] for i in wide])):
            secs[i] += a

    slides_info = []
    n = len(plan)
    limit_sents = limit_sentences_from_claims(claims)
    no_sig = wants_no_significance(workorder)
    for pi, ((role, cs), sec) in enumerate(zip(plan, secs)):
        lay_role = 'opening' if pi == 0 else ('closing' if role == 'closing' else
                                               ('table_only' if role in ('result_table', 'table', 'figure', 'supp_excluded')
                                                else 'findings'))
        lay = tpl.pick_layout(lay_role)
        slide = prs.slides.add_slide(prs.slide_layouts[lay['index']])
        if not getattr(tpl, '_used', None):
            tpl._used = set()
        tpl._used.add(lay['name'])
        title_ph = title_placeholder(slide)
        bullets = []
        title_text = ''
        notes = ''

        body_sh, body_ph = body_placeholder(slide, lay)
        nh = next_hint_for(role, plan[pi + 1][0] if pi + 1 < n else None)
        if role == 'opening':
            c = cs[0] if cs else None
            if c is None and title_front:
                c = {'kind': 'doc_title', 'title': title_front[0], 'quote': title_front[0], 'page': title_front[1]}
            if c is not None:
                title_text = short_title(doc_title_of(title_front) or c.get('title') or 'Talk', 60)
                if title_ph is not None:
                    tsize = fit_size([title_text], int(title_ph.width), int(title_ph.height), 34, 24)
                    write_frame(title_ph, [title_text], tsize, bold=True, align=PP_ALIGN.CENTER, line_spacing=1.0)
                sub = subtitle_placeholder(slide)
                if sub is not None:
                    sub_text = c.get('quote') or c.get('title') or ''
                    # a long question wraps: size it to the subtitle box, never auto-shrink
                    ssize = fit_size([sub_text], int(sub.width), int(sub.height), 20, 12)
                    write_frame(sub, [sub_text], ssize, align=PP_ALIGN.CENTER, line_spacing=1.05)
                notes = make_notes(c, nh, sec)
            else:
                if title_ph is not None:
                    write_frame(title_ph, ['No source-backed opening'], 32, bold=True, align=PP_ALIGN.CENTER)
                notes = 'Talk (%d s): no source-backed opening claim found in the PDF.' % sec
        elif role == 'result_table':
            tbl_c = next((x for x in cs if x.get('kind') == 'table'), None)
            res_c = next((x for x in cs if x.get('kind') != 'table'), None)
            title_text = claim_title(tbl_c) if tbl_c else claim_title(res_c)
            if title_ph is not None:
                write_frame(title_ph, [title_text], 24, bold=True, line_spacing=1.0)
            box = box_for(body_ph, tpl, slide)
            cap_h = 330000
            y = box['y']
            if res_c is not None:
                rpars = res_c.get('sentences') or [res_c.get('quote', '')]
                rpars = [s for s in rpars if not is_caption_start(s)]
                if rpars:
                    rsize = fit_size(rpars, box['w'], 620000, 16, 11)
                    tb = slide.shapes.add_textbox(Emu(box['x']), Emu(y), Emu(box['w']), Emu(600000))
                    write_frame(tb, rpars, rsize, space_after_pt=4)
                    y += 620000
            elif body_ph is not None:
                y = body_ph['y']
            tbox = {'x': box['x'], 'y': y, 'w': box['w'], 'h': max(500000, box['y'] + box['h'] - y - cap_h)}
            gt, tbl_h, _cells = add_native_table(slide, tbox, tbl_c.get('rows', []), tbl_c.get('label', 'Table'),
                                                 tbl_c.get('title', ''), tpl)
            cap = slide.shapes.add_textbox(Emu(box['x']), Emu(y + tbl_h + 60000), Emu(box['w']), Emu(300000))
            write_frame(cap, ['%s. %s' % (tbl_c.get('label', 'Table'), tbl_c.get('title', ''))], 11,
                        color=RGBColor(0x55, 0x55, 0x55))
            notes = make_notes(tbl_c, nh, sec)
        elif role in ('table', 'figure', 'supp_excluded'):
            c = cs[0] if cs else None
            box = box_for(body_ph, tpl, slide)
            if c is None:
                title_text = 'Supporting material kept out of the main talk'
                if title_ph is not None:
                    write_frame(title_ph, [title_text], 24, bold=True, line_spacing=1.0)
                note = ('Supplementary material in the source was deliberately kept off the main '
                        'evidence slides; see result.json (SUPPLEMENTARY_EXCLUDED) for the excluded items.')
                tb = slide.shapes.add_textbox(Emu(box['x']), Emu(box['y']), Emu(box['w']), Emu(900000))
                write_frame(tb, [note], fit_size([note], box['w'], 900000, 18, 12), color=RGBColor(0x55, 0x55, 0x55))
                notes = 'Talk (%d s): supporting item is not main evidence; say it is kept off the main slides.' % sec
            elif c.get('kind') == 'table':
                title_text = claim_title(c)
                if title_ph is not None:
                    write_frame(title_ph, [title_text], 22, bold=True, line_spacing=1.0)
                add_native_table(slide, box, c.get('rows', []), c.get('label', 'Table'), c.get('title', ''), tpl)
                notes = make_notes(c, nh, sec)
            else:
                title_text = claim_title(c)
                if title_ph is not None:
                    write_frame(title_ph, [title_text], 22, bold=True, line_spacing=1.0)
                cap_text = '%s. %s' % (c.get('label', 'Figure'), c.get('title', ''))
                tb = slide.shapes.add_textbox(Emu(box['x']), Emu(box['y']), Emu(box['w']), Emu(700000))
                write_frame(tb, [cap_text], fit_size([cap_text], box['w'], 700000, 18, 12),
                            color=RGBColor(0x55, 0x55, 0x55))
                hint = 'This slide is a caption pointer; crop and embed the figure from the PDF page before presenting it.'
                tb2 = slide.shapes.add_textbox(Emu(box['x']), Emu(box['y'] + 760000), Emu(box['w']), Emu(500000))
                write_frame(tb2, [hint], 12, color=RGBColor(0x77, 0x77, 0x77))
                notes = make_notes({**c, 'kind': 'figure'}, nh, sec)
        else:
            c = cs[0] if cs else None
            context_c = cs[1] if (c is not None and c.get('kind') == 'method'
                                  and len(cs) > 1) else None
            box = box_for(body_ph, tpl, slide)
            if c is not None:
                title_text = claim_title(c)
                if title_ph is not None:
                    write_frame(title_ph, [title_text], 24, bold=True, line_spacing=1.0)
                texts = slide_bullets(c, role, context_c)
                if role == 'closing' and no_sig:
                    disclaimer = 'No statistical significance is claimed.'
                    if disclaimer not in texts:
                        texts.append(disclaimer)
                if texts:
                    bullets = [{'text': s} for s in texts[:4]]
                    if body_sh is not None:
                        add_bullets_placeholder(body_sh, bullets, box)
                    else:
                        tb = slide.shapes.add_textbox(Emu(box['x']), Emu(box['y']), Emu(box['w']), Emu(box['h']))
                        size = fit_size([b['text'] for b in bullets], box['w'], box['h'], 22, 12)
                        write_frame(tb, [b['text'] for b in bullets], size, bullet=True, space_after_pt=8)
                notes = make_notes(c, nh, sec, context_claim=context_c,
                                   limit_sentences=(limit_sents if role == 'closing' else None),
                                   no_significance=(role == 'closing' and no_sig))
            else:
                title_text = 'No source-backed claim'
                if title_ph is not None:
                    write_frame(title_ph, [title_text], 24, bold=True, line_spacing=1.0)
                msg = 'No source-backed content for this page - see result.json.'
                tb = slide.shapes.add_textbox(Emu(box['x']), Emu(box['y']), Emu(box['w']), Emu(400000))
                write_frame(tb, [msg], 16, color=RGBColor(0x55, 0x55, 0x55))
                notes = 'Talk (%d s): no source-backed claim found in the PDF for this page; say so.' % sec
        # remove any unused placeholders (date/footer/slide number stay as master decides)
        for sh in list(slide.placeholders):
            if sh.has_text_frame and not sh.text_frame.text.strip() and sh is not title_ph:
                kind = ph_kind({'type': str(sh.placeholder_format.type)})
                if kind in ('body', 'subtitle'):
                    sp = sh._element
                    sp.getparent().remove(sp)
        slide.notes_slide.notes_text_frame.text = notes
        slides_info.append({'slide': pi + 1, 'role': role, 'layout': lay['name'], 'title': title_text,
                            'seconds': sec, 'notes': notes, 'bullets': bullets})
    prs.save(out_pptx)
    return secs, slides_info


def doc_title_of(title_front):
    return title_front[0] if title_front else None


# ---------------------------------------------------------------------------
# verification (independent read-back of the saved PPTX)
# ---------------------------------------------------------------------------

def shape_has_overflow(sh, prs):
    if sh.left is None or sh.top is None or sh.width is None or sh.height is None:
        return False
    return (sh.left < 0 or sh.top < 0 or sh.left + sh.width > prs.slide_width + 20000
            or sh.top + sh.height > prs.slide_height + 20000)


def verify_deck(pptx_path, workorder):
    prs = Presentation(pptx_path)
    n = len(prs.slides)
    rep = {'n_slides': n, 'slide_count_ok': n == int(workorder.get('slide_count', n)),
           'slides': [], 'tables': 0, 'overflow': [], 'leftover_text': [],
           'has_notes': 0, 'seconds': [], 'notes_missing': [], 'layouts': []}
    for si, slide in enumerate(prs.slides):
        txt = []
        rep['layouts'].append(slide.slide_layout.name)
        boxes = []
        for sh in slide.shapes:
            if sh.has_text_frame:
                txt.append(sh.text_frame.text)
                if sh.text_frame.text.strip() and sh.left is not None:
                    boxes.append((sh.name, int(sh.left), int(sh.top), int(sh.width), int(sh.height)))
            if getattr(sh, 'has_table', False) and sh.has_table:
                rep['tables'] += 1
                for row in sh.table.rows:
                    for cell in row.cells:
                        txt.append(cell.text)
                if sh.left is not None:
                    boxes.append((sh.name, int(sh.left), int(sh.top), int(sh.width), int(sh.height)))
            # rough overflow estimate: wrapped text taller than the box
            if sh.has_text_frame and sh.text_frame.text.strip() and sh.width and sh.height:
                t = sh.text_frame.text
                sizes = [r.font.size.pt for p in sh.text_frame.paragraphs for r in p.runs
                         if r.font.size is not None]
                size = max(sizes) if sizes else 18.0
                est_lines = sum(max(1, math.ceil(text_w(line, size) / max(1, int(sh.width) - 182880)))
                                for line in t.split('\n'))
                est_h = est_lines * size * 12700 * 1.3
                if est_h > int(sh.height) * 1.05:
                    rep.setdefault('text_overflow', []).append(si + 1)
            if shape_has_overflow(sh, prs):
                rep['overflow'].append(si + 1)
        # two non-empty text boxes / tables overlapping each other
        for a in range(len(boxes)):
            for b in range(a + 1, len(boxes)):
                _, x1, y1, w1, h1 = boxes[a]
                _, x2, y2, w2, h2 = boxes[b]
                ix = min(x1 + w1, x2 + w2) - max(x1, x2)
                iy = min(y1 + h1, y2 + h2) - max(y1, y2)
                if ix > 0 and iy > 0 and ix * iy > 0.02 * min(w1 * h1, w2 * h2):
                    rep.setdefault('overlap', []).append(si + 1)
        rep.setdefault('overlap', [])
        rep.setdefault('text_overflow', [])
        # leftover template sample text (never left by the generated deck)
        for sh in slide.shapes:
            if sh.has_text_frame:
                for marker in ('Replace this title', 'Template content only', 'Click to edit', 'Sample only'):
                    if marker in sh.text_frame.text:
                        rep['leftover_text'].append([si + 1, marker])
        if slide.has_notes_slide:
            nt = slide.notes_slide.notes_text_frame.text
            if nt and nt.strip():
                rep['has_notes'] += 1
            else:
                rep['notes_missing'].append(si + 1)
            m = re.search(r'Talk \((\d+) s\)', nt or '')
            if m:
                rep['seconds'].append(int(m.group(1)))
            else:
                rep['notes_missing'].append(si + 1)
        rep['slides'].append({'index': si + 1, 'title': txt[0] if txt else '', 'chars': len(norm(' '.join(txt)))})
    rep['notes_ok'] = rep['has_notes'] == n
    rep['overflow'] = sorted(set(rep['overflow']))
    rep['overlap'] = sorted(set(rep['overlap']))
    rep['text_overflow'] = sorted(set(rep['text_overflow']))
    return rep


def slide_texts(pptx_path):
    prs = Presentation(pptx_path)
    out = []
    for s in prs.slides:
        parts = []
        for sh in s.shapes:
            if sh.has_text_frame:
                parts.append(sh.text_frame.text)
            if getattr(sh, 'has_table', False) and sh.has_table:
                for row in sh.table.rows:
                    for cell in row.cells:
                        parts.append(cell.text)
        out.append(' '.join(parts))
    return out


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def load_workorder(path):
    with open(path, 'r', encoding='utf-8') as f:
        return json.load(f)


def resolve_path(raw, base_dir):
    """Relative workorder paths are resolved against the workorder's own
    directory; an absolute path is used as is."""
    if not raw:
        return raw
    return raw if os.path.isabs(raw) else os.path.normpath(os.path.join(base_dir, raw))


def make_content_map(plan, secs, slides_info, pdf, claims, workorder=None):
    wo = workorder or {}
    limit_sents = limit_sentences_from_claims(claims)
    no_sig = wants_no_significance(wo)
    pdf_file = os.path.basename(getattr(pdf, 'path', 'source.pdf'))
    cmap = []
    for k, ((role, cs), sec, info) in enumerate(zip(plan, secs, slides_info)):
        entry = {'slide': k + 1, 'role': role, 'seconds': sec, 'title': info['title'],
                 'layout': info['layout'], 'claims': [], 'sources': [],
                 'changes': [], 'checks': {}, 'limitations': []}
        for x in cs:
            q = x.get('quote') or ''
            cited = x['page']
            ok = (bool(q) and norm(q) in pdf.page_text(cited)) if not x.get('supplementary') else \
                 (bool(q) and norm(q) in pdf.page_text(x.get('caption_page', cited)))
            other = None
            if not ok and q:
                other = pdf.find_quote(q)
            rec = {'claim': claim_title(x), 'source_page': cited,
                   'quote': q, 'quote_on_cited_page': ok,
                   'supplementary': bool(x.get('supplementary'))}
            if x.get('caption_page') and x.get('caption_page') != cited:
                rec['caption_page'] = x['caption_page']
            if other and other != cited:
                rec['found_on_page'] = other
            if x.get('supplementary_quote'):
                rec['excluded_supplementary'] = x['supplementary_quote']
            if x.get('rows'):
                rec['rows_verified'] = [bool(x.get('supplementary') or (
                    len(r) >= 2 and r[0] and r[1] and norm(r[0]) in pdf.page_text(cited)
                    and norm(r[1]) in pdf.page_text(cited))) for r in x['rows']]
            if x.get('kind') == 'figure':
                rec['figure_number'] = x.get('label')
            entry['claims'].append(rec)
            src = {'file': pdf_file, 'page': cited, 'quote': q,
                   'claim': claim_title(x), 'kind': x.get('kind', ''),
                   'label': x.get('label', ''), 'quote_on_cited_page': ok,
                   'supplementary': bool(x.get('supplementary'))}
            if x.get('rows'):
                src['rows'] = x.get('rows', [])
                src['rows_verified'] = rec.get('rows_verified', [])
            if x.get('caption_page') and x.get('caption_page') != cited:
                src['caption_page'] = x['caption_page']
            entry['sources'].append(src)
        if entry['claims']:
            pages = sorted(set(c['source_page'] for c in entry['claims']))
            entry['source_page'] = pages[0] if len(pages) == 1 else pages
        is_table = role in ('table', 'result_table') and bool(cs)
        tbl = None
        if is_table:
            tbl = next((c for c in cs if c.get('kind') == 'table'), cs[-1])
            entry['table_rows'] = tbl.get('rows', [])
            entry['table_label'] = tbl.get('label', '')
            entry['table_title'] = tbl.get('title', '')
            rows = tbl.get('rows', [])
            ncols = max(2, max((len(r) for r in rows), default=2))
            entry['table_header'] = infer_table_headers(rows, tbl.get('title', ''), ncols)
        if role == 'figure' and cs:
            entry['figure_label'] = cs[0].get('label')
        claims_ok = all(c.get('quote_on_cited_page') for c in entry['claims'])
        notes_ok = bool(info.get('notes', '').strip())
        entry['checks'] = {
            'quote_on_cited_page': claims_ok,
            'sources_present': bool(entry['sources']),
            'notes_present': notes_ok,
            'seconds_match_notes': bool(re.search(r'Talk \(%d s\)' % sec, info.get('notes', ''))),
        }
        if is_table:
            rows_ok = all(v for c in entry['claims'] for v in (c.get('rows_verified') or [True]))
            entry['checks']['native_table'] = True
            entry['checks']['table_cells_verified'] = rows_ok
        page_changes = [{
            'type': 'layout',
            'detail': 'Role %s placed on template layout "%s".' % (role, info['layout'])}]
        if entry['claims']:
            cited = sorted(set(c['source_page'] for c in entry['claims']))
            page_changes.append({
                'type': 'evidence',
                'detail': '%d claim(s) anchored to p%s with verbatim source quote(s).' % (
                    len(entry['claims']), ','.join(str(x) for x in cited))})
        if is_table:
            page_changes.append({
                'type': 'table',
                'detail': 'Native editable %s with %d data row(s); headers: %s.' % (
                    tbl.get('label', 'table'), len(tbl.get('rows', [])),
                    ' / '.join(entry.get('table_header', [])))})
        if notes_ok:
            page_changes.append({
                'type': 'notes',
                'detail': 'Speaker notes include the talk cue, %d s timing, exact values and transition.' % sec})
        if role == 'closing' and no_sig:
            page_changes.append({
                'type': 'scope',
                'detail': 'Closing page states that no statistical significance is claimed.'})
        entry['changes'] = page_changes
        page_limits = []
        if role == 'closing':
            page_limits.extend(limit_sents)
            if no_sig:
                page_limits.append('No statistical significance is claimed.')
        if is_table:
            page_limits.append('Table cells are descriptive values copied verbatim; no additional statistics or uncertainty intervals were inferred.')
        if role == 'findings' and any(c.get('kind') == 'method' for c in cs):
            page_limits.append('Method page states only the conditions reported in the source; the condition bullet comes from the source question.')
        page_limits.append('Page-local verbatim quote match verifies presence on the cited page, not semantic completeness.')
        entry['limitations'] = list(dict.fromkeys(page_limits))
        cmap.append(entry)
    return cmap


def run(args):
    t0 = time.time()
    os.makedirs(args.outdir, exist_ok=True)
    os.makedirs(args.workdir, exist_ok=True)
    wo = load_workorder(args.workorder)
    wo_dir = os.path.dirname(os.path.abspath(args.workorder))
    pdf = PDFDoc(args.pdf)
    sections = parse_sections(pdf)
    # document title: the first line of the PDF when it is not a heading
    title_front = None
    if pdf.pages and pdf.pages[0]['lines']:
        first = pdf.pages[0]['lines'][0]
        if not heading_of(first) and not is_caption_start(first):
            title_front = (first, 1)
    claims = build_claims(pdf)
    template_path = args.template or resolve_path(wo.get('target_template'), wo_dir)
    if not template_path:
        raise FileNotFoundError('no template given (--template or workorder.target_template)')
    # a relative target_template is first tried against the workorder directory
    # (artifacts/slide-workorder.json -> artifacts/target-template.pptx may mean
    # artifacts/../target-template.pptx or target-template.pptx next to it)
    candidates = [template_path]
    if not args.template and wo.get('target_template') and not os.path.isabs(wo['target_template']):
        rel = wo['target_template']
        candidates += [os.path.normpath(os.path.join(wo_dir, os.path.basename(rel))),
                       os.path.normpath(os.path.join(wo_dir, '..', os.path.basename(rel)))]
    template_path = next((c for c in candidates if os.path.exists(c)), None)
    if template_path is None:
        raise FileNotFoundError('template not found: %s' % candidates[0])
    tpl = TemplateInfo(template_path)
    plan, dropped = plan_slides(claims, wo, sections)
    out_pptx = os.path.join(args.outdir, 'presentation.pptx')
    if not PptxReady:
        raise RuntimeError('python-pptx missing: ' + _PPTX_ERR)
    secs, slides_info = build_deck(plan, claims, wo, tpl, out_pptx, pdf, title_front)
    rep = verify_deck(out_pptx, wo)
    content_map = make_content_map(plan, secs, slides_info, pdf, claims, wo)
    stext = slide_texts(out_pptx)

    coverage = pdf.coverage_warnings()
    exceptions = []

    def add(code, detail):
        exceptions.append({'code': code, 'detail': detail})

    tpl_identical, tpl_diffs = template_parts_identity(template_path, out_pptx)
    if not tpl_identical:
        add('TEMPLATE_PARTS_MODIFIED', 'master/layout/theme parts differ from template: %s' % tpl_diffs)

    if not rep['slide_count_ok']:
        add('SLIDE_COUNT', '%d slides vs required %s' % (rep['n_slides'], wo.get('slide_count')))
    if rep['overflow']:
        add('OVERFLOW', 'shapes beyond slide bounds on %s' % rep['overflow'])
    if rep.get('text_overflow'):
        add('TEXT_OVERFLOW', 'estimated wrapped text taller than its box on slides %s' % rep['text_overflow'])
    if rep.get('overlap'):
        add('SHAPE_OVERLAP', 'non-empty text boxes / tables overlap on slides %s' % rep['overlap'])
    if rep['leftover_text']:
        add('TEMPLATE_PLACEHOLDER', str(rep['leftover_text']))
    if not rep['notes_ok']:
        add('NOTES_MISSING', 'slides without a talk note: %s' % (rep['notes_missing'] or '?'))
    if rep['seconds'] and sum(rep['seconds']) != int(wo.get('total_seconds', sum(rep['seconds']))):
        add('SECONDS_TOTAL', 'talk seconds %s != budget %s' % (sum(rep['seconds']), wo.get('total_seconds')))
    if rep['seconds'] != secs:
        add('NOTES_SECONDS_MISMATCH', 'notes say %s, plan is %s' % (rep['seconds'], secs))
    for m in content_map:
        if not m['claims']:
            if m['role'] in ('supp_excluded',) or m['title'] == 'No source-backed claim':
                add('NO_SOURCE_CLAIM', 'slide %d (%s) has no claim on the cited pages' % (m['slide'], m['role']))
        for c in m['claims']:
            if not c['quote_on_cited_page']:
                if c.get('supplementary'):
                    add('SUPPLEMENTARY_USED', 'slide %d cites supplementary material: %s' % (m['slide'], c['quote'][:80]))
                else:
                    extra = (' (found on p%s)' % c['found_on_page']) if c.get('found_on_page') else ''
                    add('QUOTE_NOT_ON_CITED_PAGE', 'slide %d: %s%s' % (m['slide'], c['quote'][:80], extra))
            if c.get('rows_verified') and not all(c['rows_verified']):
                add('TABLE_VALUE_NOT_ON_CITED_PAGE', 'slide %d: not every table cell occurs on p%s' % (m['slide'], c['source_page']))
    for w in coverage:
        add('PDF_PAGE_EMPTY', w)
    # source items that exist but did not fit the slide budget
    dropped_records = []
    for dr, dcs in dropped:
        for x in dcs:
            if x.get('kind') == 'table' and not x.get('supplementary'):
                rec = {'type': 'table', 'label': x.get('label', ''), 'title': x.get('title', ''),
                       'source_page': x.get('page'), 'reason': 'did not fit the %d-slide budget; not shown' % rep['n_slides']}
                dropped_records.append(rec)
                add('TABLE_DROPPED', 'Table %s (%s) exists on p%s but did not fit the %d-slide budget; not shown' % (
                    x.get('num', ''), x.get('title', ''), x.get('page'), rep['n_slides']))
            elif x.get('kind') == 'figure' and not x.get('supplementary'):
                rec = {'type': 'figure', 'label': x.get('label', ''), 'title': x.get('title', ''),
                       'source_page': x.get('page'), 'reason': 'did not fit the %d-slide budget; caption not shown' % rep['n_slides']}
                dropped_records.append(rec)
                add('FIGURE_DROPPED', '%s (%s) exists on p%s but did not fit the %d-slide budget; caption not shown' % (
                    x.get('label', ''), x.get('title', ''), x.get('page'), rep['n_slides']))
    # supplementary items that exist in the source and stayed off the main slides
    excluded = [c for c in claims if c.get('supplementary') and c.get('kind') in ('table', 'figure', 'supp_question', 'supp_method', 'supp_result', 'supp_limit')]
    if excluded:
        add('SUPPLEMENTARY_EXCLUDED', 'supplementary material kept off main slides: ' +
            ' | '.join('%s%s%s (p%s)' % (
                c.get('label') or c.get('title'),
                (': ' + c.get('title')) if c.get('label') and c.get('title') and c.get('source_quote') else '',
                (': ' + c.get('source_quote', '')) if c.get('source_quote') else '',
                c.get('caption_page', c.get('page'))) if c.get('source_quote') else
                '%s %s (p%s)' % (c.get('label') or c.get('title'),
                                 ('- ' + c.get('quote', '')[:110]) if c.get('quote') else '',
                                 c.get('caption_page', c.get('page')))
                for c in excluded))
    # significance / causal guard: the deck must not add words the source never uses;
    # a clearly negated disclaimer ("no statistical significance is claimed") is allowed.
    all_src = pdf.all_text().lower()
    positive_sig = []
    for text in stext:
        for m in re.finditer(r'\bsignificant(?:ly)?\b|\bsignificance\b', text, re.I):
            prefix = text[max(0, m.start() - 55):m.start()].casefold()
            if re.search(r'\b(no|not|without|cannot|unable|avoid|do not|does not|never|neither)\b',
                         prefix):
                continue
            positive_sig.append(m.group(0))
    if positive_sig and not re.search(r'\bsignifican\w*\b', all_src):
        add('SIGNIFICANCE_NOT_IN_SOURCE',
            'slide text uses positive significance wording %s absent from the PDF' % sorted(set(positive_sig)))
    for phrase in (r'\bcaused?\b', r'\bproves?\b'):
        if any(re.search(phrase, s, re.I) for s in stext) and not re.search(phrase, all_src, re.I):
            add('SIGNIFICANCE_NOT_IN_SOURCE', 'slide text uses %s, absent from the PDF' % phrase)
    # figure pages are pointers to the caption, not measured data
    # done_status is the local name; the JSON keys below keep their published
    # names ('status_token' / 'generation_status') for render.py compatibility.
    done_status = completion_word(wo)
    status = done_status if not exceptions else 'partial'
    if title_front and not any(c.get('kind') == 'question' for c in claims):
        status = 'partial'
    top_limitations = list(dict.fromkeys(limit_sentences_from_claims(claims)))
    if wants_no_significance(wo):
        top_limitations.append('Descriptive comparison only; no statistical significance is claimed.')
    top_limitations.append('Page-local verbatim quote checks verify source presence, not semantic completeness; review content_map and rendered PNGs.')
    table_slides = [m for m in content_map if m.get('table_label')]
    table_detail = 'No native table was required by this source.'
    if table_slides:
        tbl_map = table_slides[0]
        table_detail = 'Native editable %s with %d data row(s), shape name matching the caption label, and headers %s.' % (
            tbl_map.get('table_label'), len(tbl_map.get('table_rows', [])),
            ' / '.join(tbl_map.get('table_header', [])))
    all_claims = [c for m in content_map for c in m['claims']]
    result = {
        'case_id': args.case_id,
        'status': status,
        'editable_source': os.path.basename(out_pptx),
        'export_artifact': '',
        'content_map': content_map,
        'compliance_checks': {
            'slide_count': rep['n_slides'], 'slide_count_ok': rep['slide_count_ok'],
            'notes_on_all_slides': rep['notes_ok'], 'native_tables': rep['tables'],
            'overflow': rep['overflow'], 'leftover_text': rep['leftover_text'],
            'text_overflow': rep.get('text_overflow', []), 'shape_overlap': rep.get('overlap', []),
            'seconds': rep['seconds'], 'seconds_total': sum(rep['seconds']),
            'seconds_budget': wo.get('total_seconds'),
            'layouts_used': rep['layouts'],
            'template_parts_identical': tpl_identical,
            'template_parts_diff': tpl_diffs,
            'status_token': done_status,
            'generation_status': status,
        },
        'exceptions': exceptions,
        'dropped_items': dropped_records,
        'limitations': top_limitations,
        'uncertainty': {
            'scanned_pages': coverage,
            'source_page_count': pdf.n_pages,
            'evidence_scope': 'only quotes that occur on the cited page were used; '
                              'supplementary items are reported, not used as main evidence',
            'title_line': title_front[0] if title_front else '',
            'coverage': 'section-level quotes; a hit is a page-local string match, '
                        'not a semantic verification of the claim',
        },
        'changes': [
            {'type': 'claims', 'detail': '%d source-anchored claims recorded across %d slides from %d PDF page(s)' % (
                len(all_claims), len(content_map), pdf.n_pages)},
            {'type': 'numbers', 'detail': 'values copied verbatim with units; no rounding, conversion or significance added'},
            {'type': 'role_order', 'detail': 'slide roles in order: %s' % ' -> '.join(m['role'] for m in content_map)},
            {'type': 'table', 'detail': table_detail},
            {'type': 'notes', 'detail': 'speaker notes on %d/%d slides; planned seconds %s total %s' % (
                rep['has_notes'], rep['n_slides'], rep['seconds'], sum(rep['seconds']))},
            {'type': 'template', 'detail': 'slides built from %s layouts %s; master/layout/theme identical=%s' % (
                os.path.basename(template_path), sorted(getattr(tpl, '_used', set())) or rep['layouts'],
                tpl_identical)},
        ],
        'template': {'path': os.path.basename(template_path), 'sha256': sha256_file(template_path),
                     'latin_font': tpl.latin, 'layouts_used': sorted(set(rep['layouts']))},
        'source_pdf': {'path': os.path.basename(args.pdf), 'sha256': sha256_file(args.pdf),
                       'pages': pdf.n_pages, 'title_line': title_front[0] if title_front else ''},
        'runtime': {'python': sys.version.split()[0], 'time': now_iso(),
                    'python_pptx': getattr(__import__('pptx'), '__version__', '?') if PptxReady else None,
                    'pymupdf': getattr(fitz, '__version__', '?') if fitz else None},
        'elapsed_seconds': round(time.time() - t0, 2),
    }
    return result, sections, claims


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--pdf', required=True)
    ap.add_argument('--template', default='',
                    help='target PPTX; when omitted, workorder.target_template (resolved '
                         'against the workorder directory) is used')
    ap.add_argument('--workorder', required=True)
    ap.add_argument('--outdir', required=True)
    ap.add_argument('--case-id', default='case')
    ap.add_argument('--case', default='',
                    help='optional Harness case.json; its case_id is read for the report')
    ap.add_argument('--workdir', default='work')
    a = ap.parse_args(argv)
    os.makedirs(a.outdir, exist_ok=True)
    # dependency gate: report what to install instead of dumping a traceback
    missing = missing_dependencies()
    if missing:
        result = dependency_failure_result(case_id_from_args(a), missing)
        with open(os.path.join(a.outdir, 'result.json'), 'w', encoding='utf-8') as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(json.dumps({'status': result['status'], 'n_map': 0,
                          'checks': {}, 'exceptions': result['exceptions']},
                         ensure_ascii=False))
        return 1
    try:
        result, sections, claims = run(a)
    except Exception as e:  # keep an honest partial result
        os.makedirs(a.outdir, exist_ok=True)
        result = {'case_id': case_id_from_args(a), 'status': 'failed',
                  'error': '%s: %s' % (type(e).__name__, e),
                  'editable_source': '', 'export_artifact': '', 'content_map': [],
                  'compliance_checks': {}, 'exceptions': [{'code': 'RUN_FAILED', 'detail': str(e)}],
                  'limitations': ['Run failed before a deck could be produced; see exceptions.'],
                  'uncertainty': {'evidence_scope': 'run failed before any deck was written'},
                  'changes': [], 'runtime': {'python': sys.version.split()[0], 'time': now_iso()}}
    with open(os.path.join(a.outdir, 'result.json'), 'w', encoding='utf-8') as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(json.dumps({'status': result.get('status'), 'n_map': len(result.get('content_map', [])),
                      'checks': result.get('compliance_checks'), 'exceptions': result.get('exceptions')},
                     ensure_ascii=False))
    return 0 if result.get('status') != 'failed' else 1


if __name__ == '__main__':
    sys.exit(main())
