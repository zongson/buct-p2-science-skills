#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""pdf_extract.py - page-anchored PDF text, table and figure extraction.

Shared by paper_ppt.py (deck build + `inspect`).  Text is truth: a page
without a text layer is flagged, never invented.  Tables come from PyMuPDF
page.find_tables() when a drawn grid exists, else value-first line pairing
that accepts numeric row labels (Run 1 / 样品 S1 / Trial 2) and same-line
tab / multi-space columns.  Headings are decided BEFORE value lines so
'1 Introduction' style section titles are never swallowed as numbers.
"""
import contextlib
import io
import os
import re
import sys

sys.dont_write_bytecode = True

try:
    import pymupdf as fitz
except Exception:
    try:
        import fitz  # type: ignore
    except Exception as e:
        fitz = None
        FITZ_IMPORT_ERROR = str(e)


# --------------------------------------------------------------------------- units

# Real scientific unit atoms only.  A bare English word such as
# "Introduction" is NEVER a unit, so '1 Introduction' cannot be a value line.
UNIT_ATOMS = (
    '%', '‰', '°', '°C', '°F', 'K', 'V', 'mV', 'kV', 'µV', 'uV', 'A', 'mA', 'µA', 'uA', 'nA',
    'Hz', 'kHz', 'MHz', 'GHz', 'THz', 's', 'ms', 'µs', 'us', 'ns', 'min', 'h', 'd', 'nm',
    'µm', 'um', 'mm', 'cm', 'm', 'km', 'Pa', 'kPa', 'MPa', 'GPa', 'bar', 'atm', 'g', 'mg',
    'µg', 'ug', 'ng', 'kg', 't', 'L', 'mL', 'ml', 'µL', 'uL', 'mol', 'mmol', 'µmol', 'umol',
    'nmol', 'M', 'mM', 'µM', 'uM', 'nM', 'ppm', 'ppb', 'ppt', 'lux', 'lx', 'lm', 'dB', 'W',
    'mW', 'kW', 'MW', 'J', 'kJ', 'mJ', 'µJ', 'uJ', 'eV', 'meV', 'keV', 'MeV', 'Ω', 'ohm',
    'S', 'N', 'kN', 'cal', 'kcal', 'Ci', 'Bq', 'Gy', 'Sv', 'cd', 'sr', 'kWh', 'Wh', 'Ah',
    'mAh', 'ct', 'U', 'IU', 'Eq', 'au', 'Å', 'Da', 'kDa', 'MDa', 'amu', 'lb', 'in', 'ft',
    'yd', 'mi', 'gal', 'oz', '次', '例', '组', '个', '倍', '层', '点', '天', '小时', '分钟',
    '秒', '年', '株', '只', '例',
)
_UNIT_LOOKUP = set(UNIT_ATOMS)


def is_unit_token(tok):
    """True only for a real scientific unit / compound unit token."""
    t = (tok or '').strip()
    if not t:
        return False
    if t in _UNIT_LOOKUP:
        return True
    if not re.fullmatch(r'[A-Za-zµμΩÅ°%‰²³0-9/()·.\-–]+', t):
        return False
    parts = [p for p in re.split(r'[/·]', t) if p]
    return len(parts) > 1 and all(
        p.strip('()') in _UNIT_LOOKUP or p.strip('()').rstrip('²³') in _UNIT_LOOKUP
        for p in parts)


def norm(s):
    return re.sub(r'\s+', ' ', s or '').strip()


def _first_word(s):
    m = re.match(r'[A-Za-z]+', s or '')
    return m.group(0) if m else ''


def is_short_unit_word(word):
    return bool(word) and len(word) <= 4 and bool(re.match(r'^[A-Za-zµμΩÅ°%]{1,4}$', word))


def split_sentences(text):
    parts = re.split(r'(?<=[.!?])\s+(?=[A-Z0-9(\[。！""\[])|(?<=[。！？；;])\s*', norm(text))
    return [p.strip() for p in parts if p.strip()]

TABLE_CAPTION_RE = re.compile(r'^(Supplementary\s+|Appendix\s+)?(Table|Tab\.|表)\s*(S?\d+)[.:：]?(?:\s+(.*))?$', re.I)
FIG_CAPTION_RE = re.compile(r'^(Supplementary\s+|Appendix\s+)?(Figure|Fig\.|Scheme|Equation|Eq\.|图)\s*(S?\d+)[.:：]?(?:\s+(.*))?$', re.I)
SUPP_RE = re.compile(r'(supplement(?:ary|al)?|appendix|supporting information|\bTable\s+S\d+|\bFig(?:ure)?\.?\s+S\d+|补充材料|附加材料|补充表|附录)', re.I)
INLINE_CAPTION_RE = re.compile(r'\b(Table|Tab\.|Figure|Fig\.|Scheme)\s*(S?\d+)\s*[.:]', re.I)

def is_caption_start(s):
    return bool(re.match(r'^(Supplementary\s+|Appendix\s+)?(Table|Tab\.|Figure|Fig\.|Scheme|Equation|Eq\.|表|图)\s*S?\d+', s or '', re.I))

def is_figure_label(s):
    return bool(re.match(r'^(Supplementary\s+|Appendix\s+)?(Figure|Fig\.|Scheme|Equation|Eq\.)\s*S?\d+', s or '', re.I))

# --------------------------------------------------------------------------- values

NUM = r'[-+±]?\d+(?:[.,]\d+)?'
UNIT = r'[A-Za-zµμΩÅ°%‰]{1,4}(?:[/\-–][A-Za-z0-9µμΩÅ°%²³]{1,8})*'
VALUE_TOKEN_RE = re.compile(r'^(?:%s(?:\s*[–—-]\s*%s)?(?:\s*±\s*%s)?)(?:\s+(%s))?\s*$' % (NUM, NUM, NUM, UNIT))
_ROW_LABEL_RE = re.compile(r'^[Ss]?\d{1,4}$')
_ROW_LABEL_WORD_RE = re.compile(r'^(?:Run|Trial|Sample|Group|Cat|Exp|Experiment|Lane|Row|Set|No|Batch|'
                                r'样品|试样|组|批次|编号|实验)\s*[.:#]?\s*(?:[Ss]?\d{1,3}|[A-Z]|[a-z])?$', re.I)


def _value_word_ok(word):
    """A trailing alpha token must be a real unit, never a heading word."""
    if not word:
        return True
    if is_unit_token(word):
        return True
    if all(p in _UNIT_LOOKUP or p.rstrip('²³') in _UNIT_LOOKUP or p.isdigit()
           for p in word.split('-')) and any(p for p in word.split('-')):
        return True
    if _first_word(word) in ('Run', 'Trial', 'Sample', 'Group', 'Cat', 'Exp', 'Lane', 'Row',
                             'Set', 'No', 'Fig', 'Table'):
        return False
    return is_short_unit_word(word)


def is_value_token(tok):
    """A measured value as printed: 71.6, 71.6 %, 68.2–74.1, 0.72 V, 21.8 ± 0.4 C."""
    tok = norm(tok)
    if not tok or not re.search(r'\d', tok) or not VALUE_TOKEN_RE.match(tok):
        return False
    m = re.match(r'^[-+±]?\d+(?:[.,]\d+)?(?:\s*[–—-]\s*[-+]?\d+(?:[.,]\d+)?)*'
                 r'(?:\s*±\s*[-+]?\d+(?:[.,]\d+)?)?'
                 r'(?:\s+([A-Za-zµμΩÅ°%‰][\wµμΩÅ°%‰²³/()·\-–]*))?$', tok)
    if not m:
        return False
    return _value_word_ok(m.group(1))


def is_row_label(tok):
    """Row labels allowed in value-first pairing: 'Run 1', '样品 S1', 'Trial 2'."""
    tok = norm(tok)
    return bool(tok and (_ROW_LABEL_RE.match(tok) or _ROW_LABEL_WORD_RE.match(tok)
                         or re.match(r'^[A-Za-z\u4e00-\u9fff]+\s+\d+$', tok)))


def is_value_line(line):
    return is_value_token(line)


def split_columns(line):
    """Same-line row: 'Run 1\t71.6 %' or 'Run 1   71.6 %' -> columns."""
    return [p.strip() for p in re.split(r'\t|\s{2,}', norm(line)) if p.strip()]


def split_row_line(line):
    """'Run 1 71.6 %' (spaces collapsed by norm) -> ['Run 1', '71.6 %'].
    Only a real row-label prefix is accepted, so prose is never split into a
    pseudo table row."""
    l = norm(line)
    if not l:
        return None
    tabs = split_columns(l)
    if len(tabs) >= 2 and all(is_value_token(c) for c in tabs[1:]) \
            and (is_row_label(tabs[0]) or not is_value_token(tabs[0])):
        return tabs
    tokens = l.split()
    if len(tokens) < 2:
        return None
    for k in range(1, len(tokens)):
        label, val = ' '.join(tokens[:k]), ' '.join(tokens[k:])
        if is_value_token(val) and is_row_label(label):
            return [label, val]
    for k in range(1, max(1, len(tokens) - 1)):
        label, vals = ' '.join(tokens[:k]), tokens[k:]
        if len(vals) >= 2 and is_row_label(label) and all(is_value_token(v) for v in vals):
            return [label] + vals
    return None


def is_table_row_line(line):
    """A data row of a caption block: pure value line or label+value line."""
    return is_value_line(line) or split_row_line(line) is not None

# --------------------------------------------------------------------------- document

class PDFDoc:
    """Page-anchored text model with per-line y positions, tables, images."""

    def __init__(self, path):
        self.path, self.doc = path, fitz.open(path)
        self.encrypted = bool(self.doc.is_encrypted)
        self.pages, self._tables, self.inline_caption_hits = [], {}, []
        self.backend_events = []
        for i, page in enumerate(self.doc):
            lines = []
            for b in page.get_text('dict').get('blocks', []):
                for ln in b.get('lines', []):
                    t = norm(''.join(sp.get('text', '') for sp in ln.get('spans', [])))
                    if t:
                        lines.append({'text': t, 'y': round(ln['bbox'][1], 1),
                                      'bbox': [round(v, 1) for v in ln['bbox']]})
                        m = INLINE_CAPTION_RE.search(t)
                        if m and not is_caption_start(t):
                            self.inline_caption_hits.append({'page': i + 1, 'excerpt': t[:120]})
            self.pages.append({'page': i + 1,
                                'rect': [round(page.rect.width, 1), round(page.rect.height, 1)],
                                'text': norm(page.get_text('text') or ''),
                                'lines': lines,
                                'images': len(page.get_images(full=True))})

    @property
    def n_pages(self):
        return len(self.pages)

    def page_text(self, pno):
        return self.pages[pno - 1]['text'] if 1 <= pno <= len(self.pages) else ''

    def all_text(self):
        return '\n'.join(p['text'] for p in self.pages)

    def find_quote(self, quote, prefer_page=None):
        q = norm(quote)
        if not q:
            return None
        for pno in ([prefer_page] if prefer_page else [p['page'] for p in self.pages]):
            if q in self.page_text(pno):
                return pno
        return None

    def tables_on_page(self, pno):
        """PyMuPDF find_tables() grids on one page, cached: [{bbox, rows}].
        A backend exception is captured (stderr kept quiet) and recorded as
        TABLE_GRID_BACKEND_FALLBACK in backend_events for honest reporting."""
        if pno not in self._tables:
            out = []
            try:
                with contextlib.redirect_stderr(io.StringIO()):
                    tabs = self.doc[pno - 1].find_tables().tables
                for t in tabs:
                    rows = [r for r in [[norm(c) for c in row] for row in (t.extract() or [])] if any(r)]
                    if rows:
                        out.append({'bbox': [round(v, 1) for v in t.bbox], 'rows': rows})
            except Exception as e:
                self.backend_events.append({
                    'code': 'TABLE_GRID_BACKEND_FALLBACK',
                    'page': pno,
                    'backend': 'find_tables',
                    'error': '%s: %s' % (type(e).__name__, str(e)[:200]),
                    'fallback': 'value-first line pairing (pair_rows)'})
                out = []
            self._tables[pno] = out
        return self._tables[pno]

    def crop_png(self, pno, bbox, dpi=150):
        """Real figure crop from the PDF page as PNG bytes."""
        clip = fitz.Rect(*[float(v) for v in bbox]) & self.doc[pno - 1].rect
        if clip.is_empty or abs(clip.width) < 1 or abs(clip.height) < 1:
            raise ValueError('empty crop bbox %r on page %s' % (bbox, pno))
        return self.doc[pno - 1].get_pixmap(dpi=dpi, clip=clip).tobytes('png')

    def coverage_warnings(self):
        w = ['p%d: no extractable text (images=%d) - scanned page, OCR needed'
             % (p['page'], p['images']) for p in self.pages if not p['lines']]
        if self.encrypted:
            w.append('PDF is encrypted; opening succeeded, content may be partial')
        return w

# --------------------------------------------------------------------------- sections / captions

HEADING_WORDS = (
    'question', 'research question', 'background', 'introduction', 'objective', 'objectives',
    'aim', 'aims', 'abstract', 'methods', 'method', 'methodology', 'materials and methods',
    'results', 'result', 'findings', 'discussion', 'results and discussion', 'limits',
    'limitations', 'scope', 'conclusion', 'conclusions', 'summary', 'references',
    'acknowledgements', 'supplementary', 'supplementary material', 'supplementary materials',
    'abbreviations', 'keywords', 'experimental', 'experiments', 'study design', 'materials',
    '引言', '研究问题', '研究背景', '摘要', '方法', '实验方法', '材料与方法', '结果', '讨论',
    '结论', '局限性', '局限', '补充材料')
HEADING_RE = re.compile(r'^(?P<num>\d{1,2}(?:\.\d{1,2})*\.?)[\s。、]+(?P<title>[A-Za-z\u4e00-\u9fff][A-Za-z0-9 ,:/()\u4e00-\u9fff\-–&%°]{1,70})$')
HEADING_NO_DOT_RE = re.compile(r'^(?P<num>\d{1,2})\s+(?P<title>[A-Za-z\u4e00-\u9fff][A-Za-z0-9 ,:/()\u4e00-\u9fff\-–&%°]{1,70})$')
CN_HEADING_RE = re.compile(r'^[一二三四五六七八九十]+[、.．]\s*(?P<title>[\u4e00-\u9fff][\u4e00-\u9fff0-9 ，、：]{1,30})$')


def heading_of(line):
    """Heading = numbered short line (with or without a dot; known section
    word or short title), a Chinese numbered heading, or an exact known
    heading such as 'Abstract'.  'Table 1. ...' is a caption; '1.25 lux' is a
    value.  A KNOWN section word after the number wins over the value check
    ('1 Introduction' / '1 Aims'), so headings are never swallowed as data."""
    l = norm(line)
    if not l or len(l) > 90 or is_caption_start(l):
        return None
    m = HEADING_NO_DOT_RE.match(l) or HEADING_RE.match(l)
    if m and m.group('title').strip(' .:').lower() in HEADING_WORDS:
        return {'num': m.group('num').rstrip('.'), 'title': m.group('title').strip(' .:')}
    if is_value_line(l):
        return None
    if m:
        title, words = m.group('title').strip(), m.group('title').split()
        if re.search(r'[.;!?]$', title):
            return None
        if len(words) > 6:
            return None
        if not all(re.match(r'^[\u4e00-\u9fff]', w) or w[:1].isupper() or len(w) <= 3
                   or '-' in w or ':' in w for w in words):
            return None
        return {'num': m.group('num').rstrip('.'), 'title': title.strip(' .:')}
    m = CN_HEADING_RE.match(l)
    if m:
        return {'num': '', 'title': m.group('title').strip(' .:、')}
    key = l.strip(' .:，、').lower()
    if key in HEADING_WORDS and (l.strip(' .:，、')[:1].isupper()
                                  or re.match(r'^[\u4e00-\u9fff]', l.strip(' .:，、'))):
        return {'num': '', 'title': l.strip(' .:，、')}
    return None


def _abstract_section(pdf):
    """The Abstract paragraph (unnumbered) as a fallback question claim."""
    for p in pdf.pages:
        for i, ln in enumerate(p['lines']):
            key = ln['text'].strip(' .:').lower()
            if key == 'abstract' or re.match(r'^(abstract|摘要)[:：]?\s*$', key, re.I):
                rest = [x['text'] for x in p['lines'][i + 1:]]
                if rest:
                    return {'num': '', 'title': 'Abstract', 'page': p['page'], 'lines': rest[:12]}
    return None


def parse_sections(pdf):
    sections, cur = [], None
    for p in pdf.pages:
        for ln in p['lines']:
            h = heading_of(ln['text'])
            if h:
                cur = {'num': h['num'], 'title': h['title'], 'page': p['page'], 'lines': []}
                sections.append(cur)
            else:
                if cur is None:
                    cur = {'num': '', 'title': '(front matter)', 'page': p['page'], 'lines': []}
                    sections.append(cur)
                cur['lines'].append(ln['text'])
    return [{'num': s['num'], 'title': s['title'], 'page': s['page'], 'lines': s['lines'],
             'text': norm(' '.join(s['lines']))} for s in sections]


def caption_match(line, kind):
    m = (TABLE_CAPTION_RE if kind == 'table' else FIG_CAPTION_RE).match(norm(line))
    return (m.group(3), norm(m.group(4))) if m else None


def _header_like(line):
    """A table header line right under a caption: 'Run Removal', '样品 去除率'."""
    l = norm(line)
    if not l or is_caption_start(l) or heading_of(l) or is_value_line(l):
        return False
    cols = split_columns(l)
    if len(cols) >= 2:
        return all(not is_value_token(c) for c in cols)
    words = l.split()
    return 2 <= len(words) <= 5 and all(
        re.match(r'^[A-Za-z\u4e00-\u9fff][\w\u4e00-\u9fff%()/–-]*$', w) for w in words)


def parse_captions(pdf):
    """Caption lines with the text that follows on the SAME page.  A caption
    must stand on its own line; an inline 'Table N.' inside a sentence is
    reported via pdf.inline_caption_hits (CAPTION_INLINE_UNPARSED), not
    silently dropped.  A header-like line directly after the caption is kept
    separately as the column header, so it no longer breaks row pairing."""
    caps = []
    for p in pdf.pages:
        lines = [ln['text'] for ln in p['lines']]
        for i, line in enumerate(lines):
            kind = 'table' if caption_match(line, 'table') else (
                'figure' if caption_match(line, 'figure') else None)
            if not kind:
                continue
            num, title = caption_match(line, kind)
            prefix = 'Supplementary ' if line.lower().startswith(('supplementary', 'appendix')) else ''
            rest, header = [], None
            for j, nxt in enumerate(lines[i + 1:]):
                if heading_of(nxt) or caption_match(nxt, 'table') or caption_match(nxt, 'figure'):
                    break
                if header is None and rest == [] and kind == 'table' and _header_like(nxt):
                    header = split_columns(nxt) if len(split_columns(nxt)) >= 2 else nxt.split()
                    continue
                if rest and len(nxt.split()) >= 6 and not is_value_line(nxt) \
                        and len(split_columns(nxt)) < 2 and not _header_like(nxt):
                    break     # long prose after the rows
                rest.append(nxt)
            y = next((ln['y'] for ln in p['lines'] if ln['text'] == norm(line)), None)
            caps.append({'kind': kind, 'label': prefix + ('Table %s' if kind == 'table' else 'Figure %s') % num,
                         'num': num, 'title': title, 'page': p['page'], 'rest': rest,
                         'header': header, 'caption_y': y,
                         'supplementary': bool(SUPP_RE.search(prefix + 'Table ' + num + ' ' + (title or ''))),
                         'preceded_by': lines[i - 1] if i > 0 else ''})
    return caps

# --------------------------------------------------------------------------- tables

def pair_rows(lines):
    """Value-first pairing -> (rows, failed_lines).  A row label may contain
    digits ('Run 1', '样品 S1'); a value line is NUMBER+real-UNIT / range / ±;
    same-line tab or 2+ space columns give multi-column rows."""
    rows, failed, pending = [], [], None
    for line in lines:
        cols = split_row_line(line)
        if cols:
            if pending is not None:
                failed.append(pending)
                pending = None
            rows.append(cols)
            continue
        if is_value_line(line):
            if pending is not None and is_row_label(pending):
                rows.append([pending, line])
                pending = None
            else:
                if pending is not None:
                    failed.append(pending)
                rows.append(['', line])
            continue
        if pending is not None:
            failed.append(pending)
        pending = line
    if pending is not None:
        failed.append(pending)
    return rows, failed


def table_for_caption(pdf, cap):
    """(rows, header, method).  A drawn grid below the caption wins; else
    value-first line pairing with an inferred header line."""
    if cap.get('caption_y') is not None:
        below = [t for t in pdf.tables_on_page(cap['page']) if t['bbox'][1] >= cap['caption_y'] - 2.0]
        if below:
            best = min(below, key=lambda t: t['bbox'][1])
            width = max(len(r) for r in best['rows'])
            rows = [r + [''] * (width - len(r)) for r in best['rows']]
            header = cap.get('header')
            if rows and all(not is_value_token(v) for v in rows[0][1:] if v) and header is None:
                header, rows = rows[0], rows[1:]
            return rows, header, 'find_tables'
    rows, failed = pair_rows(cap['rest'])
    return rows, cap.get('header'), 'pair_rows'


def assigned_page(section, cap):
    """A caption on page 2 can be the body of a Results heading on page 1."""
    if section is None or section['page'] == cap['page'] or cap['supplementary']:
        return cap['page'], False
    if cap['page'] == section['page'] + 1 and not any(
            l.strip() and not is_caption_start(l) for l in section['lines']):
        return section['page'], True
    return cap['page'], False

# --------------------------------------------------------------------------- claims

def build_claims(pdf):
    """One claim per section; captions become table/figure claims.  A
    supplementary item is reported, never promoted to main evidence.  A
    table claim's quote is the caption sentence exactly as printed on the
    cited page (never a synthesized caption+rows string); cell truth is
    carried by rows_verified."""
    sections = parse_sections(pdf)
    caps = parse_captions(pdf)
    by = lambda keys: next((s for s in sections if any(k in s['title'].lower() for k in keys)), None)
    q_sec, m_sec = by(('question', 'introduction', 'objective', 'aim', 'abstract', '引言',
                       '研究问题', '研究背景', '摘要')), by(('method', '方法'))
    r_sec = by(('result', 'finding', '结果'))
    l_sec = by(('limit', 'conclusion', 'discussion', 'summary', 'scope', '结论', '局限'))
    if q_sec is None or not any(s['lines'] for s in [q_sec] if q_sec):
        abs_sec = _abstract_section(pdf)
        if abs_sec and (q_sec is None or not q_sec['lines']):
            q_sec = q_sec if (q_sec and q_sec['lines']) else abs_sec
    claims = []

    def add_text_claim(sec, kind):
        if not sec:
            return
        prose, skipping = [], False
        for ln in sec['lines']:
            if is_caption_start(ln):
                skipping = True
                continue
            if skipping and (is_table_row_line(ln) or _header_like(ln)
                             or len(ln.split()) < 6):
                continue
            skipping = False
            prose.append(ln)
        sents = split_sentences(norm(' '.join(prose)))
        keep, dropped, skipped = [], [], False
        for s in sents:
            (dropped if (skipped or SUPP_RE.search(s)) else keep).append(s)
            if SUPP_RE.search(s):
                skipped = True
        if SUPP_RE.search(sec['title'] or ''):
            keep = []
        if keep:
            claims.append({'kind': kind, 'title': sec['title'], 'section_num': sec['num'],
                           'page': sec['page'], 'quote': keep[0], 'full': ' '.join(keep),
                           'sentences': keep, 'supplementary': False,
                           'supplementary_quote': ' '.join(dropped)[:200] if dropped else ''})
        elif dropped:
            claims.append({'kind': 'supp_' + kind, 'title': sec['title'], 'page': sec['page'],
                           'quote': dropped[0], 'full': ' '.join(dropped), 'sentences': dropped,
                           'supplementary': True, 'supplementary_quote': dropped[0][:200]})

    for sec, kind in ((q_sec, 'question'), (m_sec, 'method'), (r_sec, 'result'), (l_sec, 'limit')):
        add_text_claim(sec, kind)
    for cap in caps:
        owner, inferred = assigned_page(r_sec, cap) if not cap['supplementary'] else (cap['page'], False)
        if cap['kind'] == 'table':
            rows, header, method = table_for_caption(pdf, cap)
            failed = pair_rows([l for l in cap['rest']
                                if not (cap.get('header') and l in (' '.join(cap['header']),
                                                                    '\t'.join(cap['header'])))])[1] \
                if method == 'pair_rows' else []
            caption_sentence = norm(cap['title'] or cap['label'])
            quote = caption_sentence if caption_sentence and caption_sentence in pdf.page_text(cap['page']) \
                else (cap['label'] if cap['label'] in pdf.page_text(cap['page']) else caption_sentence)
            claims.append({'kind': 'table', 'title': cap['title'] or cap['label'], 'label': cap['label'],
                           'num': cap['num'], 'page': owner, 'caption_page': cap['page'], 'quote': quote,
                           'rows': rows, 'header': header or cap.get('header'), 'pair_method': method,
                           'pair_failed_lines': failed, 'supplementary': cap['supplementary'],
                           'source_quote': norm((cap['title'] or '') + ' ' + ' '.join(
                               ' '.join(r) for r in rows)) if cap['supplementary'] else '',
                           'quote_kind': 'caption_verbatim',
                           'quote_on_cited_page': bool(quote) and quote in pdf.page_text(cap['page']),
                           'page_inferred': inferred})
        else:
            claims.append({'kind': 'figure', 'title': cap['title'] or cap['label'], 'label': cap['label'],
                           'page': owner, 'caption_page': cap['page'], 'quote': cap['title'] or cap['label'],
                           'supplementary': cap['supplementary'], 'page_inferred': inferred,
                           'quote_on_cited_page': bool(cap['title']) and norm(cap['title'])
                           in pdf.page_text(cap['page'])})
    return claims


def inspect_pdf(path):
    """Lightweight index for the agent: per-page text, detected tables,
    image rectangles AND per-line bbox coordinates for figure crops."""
    pdf = PDFDoc(path)
    out = {'path': os.path.basename(path), 'pages': [],
           'inline_caption_hits': pdf.inline_caption_hits,
           'backend_events': pdf.backend_events}
    for p in pdf.pages:
        try:
            images = [{'bbox': [round(v, 1) for v in info['bbox']],
                       'width': info.get('width'), 'height': info.get('height')}
                      for info in pdf.doc[p['page'] - 1].get_image_info()]
        except Exception:
            images = []
        out['pages'].append({'page': p['page'], 'rect': p['rect'], 'text': p['text'],
                             'lines': [{'text': ln['text'], 'y': ln['y'], 'bbox': ln['bbox']}
                                       for ln in p['lines']],
                             'tables': pdf.tables_on_page(p['page']), 'images': images})
    return out
