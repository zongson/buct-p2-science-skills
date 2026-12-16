#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Range-scoped, label-backed PPTX editing toolkit + runner.

Subcommands: inspect | layouts | edit | render | check | run
  run --case <dir> --out <dir> [--ops ops.json] (full pipeline; result.json;
  edit mode can auto-build a scoped plan from the quoted workorder request)

In edit mode never rebuild the deck. A change is applied only when it is pinned
to exactly one object by positive evidence (slide number, original slide title,
placeholder/name/id, exact old text). Everything outside the authorized range
is compared by XML part hash before/after.

Exit codes: 0 ok, 2 refusal/verification failure, 3 renderer unavailable.
"""
import argparse, copy, hashlib, json, os, re, shutil, subprocess, sys, warnings, zipfile

sys.dont_write_bytecode = True
warnings.filterwarnings('ignore')

try:
    from lxml import etree
except Exception:  # pragma: no cover - handled with a clean error at entry
    etree = None

A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
NS = {'a': A, 'p': P, 'r': R}
RELS_SLIDE_LAYOUT = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout'
RELS_NOTES = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide'
RELS_SLIDE = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide'
RELS_NOTES_MASTER = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster'
RELS_MASTER = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster'
RELS_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'
CT_NS = 'http://schemas.openxmlformats.org/package/2006/content-types'
NOTES_CT = 'application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml'
TITLE_TYPES = ('title', 'ctrTitle')
SKIP_PH = ('dt', 'ftr', 'sldNum', 'hdr', 'sldImg')
MISSING_LXML = ('missing_dependency: lxml>=5,<7 required for OOXML parsing; ''install with pip install "lxml>=5,<7"')
def sha(data):
    return hashlib.sha256(data).hexdigest()
def norm(x):
    return ' '.join((x or '').split())
def require_lxml():
    if etree is None:
        print(json.dumps({'status': 'failed', 'exceptions': [MISSING_LXML]}, ensure_ascii=False))
        raise SystemExit(2)
class Pkg:
    """Zip-level package: parts kept as bytes, XML parsed on demand."""
    def __init__(self, path):
        self.path = path
        with zipfile.ZipFile(path) as z:
            self.bad = z.testzip()
            self.order = z.namelist()
            self.parts = {n: z.read(n) for n in self.order}
        if self.bad or len(self.order) != len(self.parts):
            raise ValueError('corrupt or duplicate ZIP member')
        self._x = {}
    def xml(self, name):
        if name not in self._x:
            self._x[name] = etree.fromstring( self.parts[name], etree.XMLParser(resolve_entities=False, no_network=True))
        return self._x[name]
    def set_xml(self, name, el):
        self._x[name] = el
        if name not in self.parts and name not in self.order:
            self.order.append(name)
        self.parts[name] = etree.tostring( el, xml_declaration=True, encoding='UTF-8', standalone=True)
    def rels(self, part):
        d, b = os.path.split(part)
        rp = (d + '/_rels/' + b + '.rels') if d else ('_rels/' + b + '.rels')
        out = {}
        if rp in self.parts:
            for rel in etree.fromstring(self.parts[rp]):
                out[rel.get('Id')] = (rel.get('Type'), rel.get('Target'))
        return out
    def resolve(self, part, tgt):
        import posixpath
        return posixpath.normpath( posixpath.join(posixpath.dirname(part), tgt)).lstrip('/')
    def save(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + '.tmp'
        with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as z:
            for n in self.order:
                z.writestr(n, self.parts[n])
        os.replace(tmp, path)
def content_sha(pkg):
    """Canonical content hash over sorted part bytes (zip timestamps ignored)."""
    h = hashlib.sha256()
    for name in sorted(pkg.parts):
        h.update(name.encode('utf-8') + b'\x00' + sha(pkg.parts[name]).encode('ascii'))
    return h.hexdigest()
def tx_text(tx):
    if tx is None:
        return ''
    lines = []
    for p in tx.findall('a:p', NS):
        buf = []
        for node in p:
            tag = etree.QName(node).localname
            if tag in ('r', 'fld'):
                t = node.find('a:t', NS)
                buf.append((t.text or '') if t is not None else '')
            elif tag == 'br':
                buf.append('\n')
            elif tag == 'tab':
                buf.append('\t')
        lines.append(''.join(buf))
    return '\n'.join(lines)
def p_text(sp):
    return tx_text(sp.find('p:txBody', NS))
def shape_ph(sp):
    ph = sp.find('p:nvSpPr/p:nvPr/p:ph', NS)
    if ph is None:
        return None, None
    return ph.get('type'), ph.get('idx')
def shape_nv(sp):
    return sp.find('p:nvSpPr/p:cNvPr', NS)
def safe_set_text(sp, new_text):
    """Replace a shape's text, keeping paragraph/run properties and placeholders."""
    tx = sp.find('p:txBody', NS)
    if tx is None:
        raise ValueError('shape has no text body')
    if tx.findall('.//a:fld', NS) or tx.findall('.//a:hlinkClick', NS):
        raise ValueError('field or hyperlink requires manual run-level editing')
    paras = tx.findall('a:p', NS)
    if not paras:
        raise ValueError('shape has no paragraphs')
    lines = new_text.split('\n')
    for p in paras[len(lines):]:
        tx.remove(p)
    while len(tx.findall('a:p', NS)) < len(lines):
        clone = copy.deepcopy(tx.findall('a:p', NS)[0])
        for r in clone.findall('a:r', NS)[1:]:
            clone.remove(r)
        for f in clone.findall('a:fld', NS):
            clone.remove(f)
        tx.append(clone)
    for p, line in zip(tx.findall('a:p', NS), lines):
        runs, flds = p.findall('a:r', NS), p.findall('a:fld', NS)
        if runs:
            first = runs[0]
            t = first.find('a:t', NS)
            if t is None:
                t = etree.SubElement(first, '{%s}t' % A)
            t.text = line
            for extra in runs[1:] + flds:
                p.remove(extra)
        elif flds:
            f0 = flds[0]
            r = etree.Element('{%s}r' % A)
            rpr = f0.find('a:rPr', NS)
            if rpr is not None:
                r.append(copy.deepcopy(rpr))
            etree.SubElement(r, '{%s}t' % A).text = line
            p.replace(f0, r)
            for extra in flds[1:]:
                p.remove(extra)
        else:
            r = etree.SubElement(p, '{%s}r' % A)
            epr = p.find('a:endParaRPr', NS)
            if epr is not None:
                rpr = copy.deepcopy(epr)
                rpr.tag = '{%s}rPr' % A
                r.append(rpr)
            etree.SubElement(r, '{%s}t' % A).text = line
        for br in p.findall('a:br', NS):
            p.remove(br)
def shape_box(el):
    """Read an explicit xfrm box as [x, y, cx, cy] EMU, or return None."""
    if el is None:
        return None
    xfrm = el.find('p:spPr/a:xfrm', NS)
    if xfrm is None:
        xfrm = el.find('p:xfrm', NS)
    if xfrm is None:
        return None
    off, ext = xfrm.find('a:off', NS), xfrm.find('a:ext', NS)
    if off is None or ext is None:
        return None
    try:
        return [int(off.get('x')), int(off.get('y')), int(ext.get('cx')), int(ext.get('cy'))]
    except (TypeError, ValueError):
        return None
CJK_RE = re.compile(r'[\u2e80-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]')
EMU_PER_PT = 12700
def char_width_em(ch):
    if ch == '\t':
        return 1.2
    if ch == ' ':
        return 0.30
    o = ord(ch)
    if 0x2E80 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF \
            or 0xFF00 <= o <= 0xFFEF or 0x3000 <= o <= 0x303F:
        return 1.02
    if ch in 'MW@%':
        return 0.86
    if ch in 'ilI.,:;\'|!':
        return 0.30
    if ch.isupper() or ch.isdigit():
        return 0.60
    if ch in '-–—/()[]{}':
        return 0.38
    return 0.52
def _tokens(text):
    out, word = [], ''
    for ch in text:
        if CJK_RE.match(ch):
            if word:
                out.append(word)
                word = ''
            out.append(ch)
        elif ch == ' ':
            if word:
                out.append(word)
                word = ''
            out.append(' ')
        else:
            word += ch
    if word:
        out.append(word)
    return out
def estimate_lines(text, font_pt, width_emu, bold=False, margin_emu=182880):
    """Conservative wrapped-line count for mixed CJK/Latin text."""
    font_pt = max(float(font_pt), 1.0)
    available = max(width_emu / EMU_PER_PT - margin_emu / EMU_PER_PT, font_pt)
    total = 0
    for para in (text or '').split('\n'):
        if not para.strip():
            total += 1
            continue
        lines, cur = 1, 0.0
        for tok in _tokens(para):
            w = sum(char_width_em(c) for c in tok) * font_pt * (1.06 if bold else 1.0)
            if tok == ' ':
                if cur > 0:
                    cur += w
                continue
            if cur + w <= available + 1e-6:
                cur += w
            else:
                if cur > 0:
                    lines += 1
                    cur = 0.0
                if w <= available:
                    cur = w
                else:
                    for c in tok:
                        cw = char_width_em(c) * font_pt * (1.06 if bold else 1.0)
                        if cur + cw > available + 1e-6 and cur > 0:
                            lines += 1
                            cur = 0.0
                        cur += cw
        total += lines
    return max(total, 1)
def _ph_matches(sp, want_type, want_idx):
    typ, idx = shape_ph(sp)
    if want_idx is not None and str(idx) != str(want_idx):
        return False
    if want_type is not None and typ is not None and typ != want_type:
        return False
    if want_type is not None and typ is None and want_idx is None:
        return False
    return True
def _related_part(pkg, part, rel_type):
    for typ, tgt in pkg.rels(part).values():
        if typ == rel_type:
            return pkg.resolve(part, tgt)
    return None
def _inherited_placeholder(pkg, part, sp):
    """First matching layout/master placeholder element, or None."""
    ph_type, ph_idx = shape_ph(sp)
    if ph_type is None and ph_idx is None:
        return None
    roots = []
    layout = layout_of(pkg, part)
    if layout and layout in pkg.parts:
        roots.append(pkg.xml(layout))
        master = _related_part(pkg, layout, RELS_MASTER)
        if master and master in pkg.parts:
            roots.append(pkg.xml(master))
    for root in roots:
        for cand in root.findall('.//p:sp', NS):
            if _ph_matches(cand, ph_type, ph_idx):
                return cand
    return None
def effective_placeholder_box(pkg, part, sp):
    box = shape_box(sp)
    if box is None:
        cand = _inherited_placeholder(pkg, part, sp)
        box = shape_box(cand) if cand is not None else None
    return box
def _body_fit_mode(sp):
    bp = sp.find('p:txBody/a:bodyPr', NS) if sp is not None else None
    if bp is None:
        return None
    for child in bp:
        if etree.QName(child).localname in ('normAutofit', 'spAutoFit', 'noAutofit'):
            return etree.QName(child).localname
    return None
def effective_placeholder_fit(pkg, part, sp):
    mode = _body_fit_mode(sp)
    if mode:
        return mode
    cand = _inherited_placeholder(pkg, part, sp)
    return _body_fit_mode(cand) if cand is not None else None
def tables_of(pkg, part):
    root = pkg.xml(part)
    out = []
    for gf in root.findall('.//p:graphicFrame', NS):
        tbl = gf.find('a:graphic/a:graphicData/a:tbl', NS)
        if tbl is None:
            continue
        nv = gf.find('p:nvGraphicFramePr/p:cNvPr', NS)
        rows, row_heights = [], []
        for tr in tbl.findall('a:tr', NS):
            row = [tx_text(tc.find('a:txBody', NS)) for tc in tr.findall('a:tc', NS)]
            rows.append(row)
            try:
                row_heights.append(int(tr.get('h', '0') or 0))
            except ValueError:
                row_heights.append(0)
        widths = []
        for col in tbl.findall('a:tblGrid/a:gridCol', NS):
            try:
                widths.append(int(col.get('w', '0') or 0))
            except ValueError:
                widths.append(0)
        out.append({ 'el': gf, 'id': nv.get('id', '') if nv is not None else '',
            'name': nv.get('name', '') if nv is not None else '',
            'bbox': shape_box(gf) or [0, 0, 0, 0], 'rows': rows, 'row_heights': row_heights, 'col_widths': widths, })
    return out
def public_tables(tables):
    return [{k: v for k, v in t.items() if k != 'el'} for t in tables]
def table_text_lines(snap):
    lines = []
    for t in snap.get('tables', []):
        for row in t.get('rows', []):
            for cell in row:
                for ln in (cell or '').split('\n'):
                    if norm(ln):
                        lines.append(ln)
    return lines
def slide_text_lines(snap):
    lines = []
    for o in snap.get('visible', []):
        for ln in (o.get('text') or '').split('\n'):
            if norm(ln):
                lines.append(ln)
    lines.extend(table_text_lines(snap))
    return lines
def layout_of(pkg, part):
    for typ, tgt in pkg.rels(part).values():
        if typ == RELS_SLIDE_LAYOUT:
            return pkg.resolve(part, tgt)
    return None
def shapes_of(pkg, part):
    sl = pkg.xml(part)
    layout = layout_of(pkg, part)
    layout_ph = []
    if layout and layout in pkg.parts:
        for lsp in pkg.xml(layout).findall('.//p:sp', NS):
            lt, li = shape_ph(lsp)
            layout_ph.append((lt, li, lsp))
    out = []
    for sp in sl.findall('.//p:sp', NS):
        nv = shape_nv(sp)
        ph_type, ph_idx = shape_ph(sp)
        is_ph = ph_type is not None or ph_idx is not None
        eff = None
        if is_ph:
            cands = [(lt, li) for (lt, li, lsp) in layout_ph if (ph_type is None or lt == ph_type)
                     and (ph_idx is None or li == ph_idx)]
            if cands:
                eff = cands[0]
        text = p_text(sp)
        keep = not (ph_type in SKIP_PH and not text.strip())
        out.append({'sp': sp, 'name': nv.get('name', '') if nv is not None else '',
                    'id': nv.get('id', '') if nv is not None else '', 'ph_type': ph_type, 'ph_idx': ph_idx, 'text': text,
                    'placeholder': is_ph, 'layout_ph': eff, 'keep': keep, 'bbox': shape_box(sp)})
    return out
def slide_list(pkg):
    pres = pkg.xml('ppt/presentation.xml')
    out = []
    for i, sid in enumerate(pres.findall('p:sldIdLst/p:sldId', NS), 1):
        rid = sid.get('{%s}id' % R)
        if rid not in pkg.rels('ppt/presentation.xml'):
            raise LookupError('presentation rel %r missing' % rid)
        _, tgt = pkg.rels('ppt/presentation.xml')[rid]
        part = pkg.resolve('ppt/presentation.xml', tgt)
        if part not in pkg.parts:
            raise LookupError('slide part %r missing' % part)
        notes = None
        for rtyp, rtgt in pkg.rels(part).values():
            if rtyp == RELS_NOTES:
                notes = pkg.resolve(part, rtgt)
        out.append({'number': i, 'part': part, 'notes': notes})
    return out
def title_of(objs):
    for o in objs:
        if o['ph_type'] in TITLE_TYPES:
            return o['text']
    return ''
def notes_body_shape(pkg, notes_part):
    if not notes_part or notes_part not in pkg.parts:
        return None
    for sp in pkg.xml(notes_part).findall('.//p:sp', NS):
        t, _ = shape_ph(sp)
        if t == 'body':
            return sp
    return None
def notes_text(pkg, notes_part):
    sp = notes_body_shape(pkg, notes_part)
    return p_text(sp) if sp is not None else ''
def snapshot(pkg):
    out = []
    for s in slide_list(pkg):
        objs = shapes_of(pkg, s['part'])
        tabs = public_tables(tables_of(pkg, s['part']))
        vis = [{'id': o['id'], 'name': o['name'], 'placeholder': o['ph_type'],
                'idx': o['ph_idx'], 'text': o['text'], 'layout_ph': o['layout_ph'], 'bbox': o['bbox']} for o in objs if o['keep']]
        out.append({'slide': s['number'], 'part': s['part'], 'notes_part': s['notes'],
                    'title': title_of(objs), 'objects': objs, 'visible': vis, 'tables': tabs, 'notes': notes_text(pkg, s['notes'])})
    return out
def match(o, cond):
    for k, v in cond.items():
        if k == 'placeholder':
            if o['ph_type'] != v:
                return False
        elif k == 'idx':
            if o['ph_idx'] != v:
                return False
        elif k in ('name', 'id'):
            if str(o[k]) != str(v):
                return False
        else:
            raise ValueError('unsupported target field %r' % k)
    return True
def ensure_notes_slide(pkg, slide_part, slide_num):
    """Create a minimal valid notesSlide part linked to slide_part when absent."""
    for typ, tgt in pkg.rels(slide_part).values():
        if typ == RELS_NOTES:
            existing = pkg.resolve(slide_part, tgt)
            if existing in pkg.parts:
                return existing
    idx = slide_num
    while ('ppt/notesSlides/notesSlide%d.xml' % idx) in pkg.parts:
        idx += 1
    notes_part = 'ppt/notesSlides/notesSlide%d.xml' % idx
    notes_xml = (
        '<p:notes xmlns:a="%s" xmlns:r="%s" xmlns:p="%s">'
        '<p:cSld><p:spTree>'
        '<p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
        '<p:grpSpPr><a:xfrm><a:off x="0" y="0"/><a:ext cx="0" cy="0"/>'
        '<a:chOff x="0" y="0"/><a:chExt cx="0" cy="0"/></a:xfrm></p:grpSpPr>'
        '<p:sp><p:nvSpPr><p:cNvPr id="2" name="Notes Placeholder 1"/>'
        '<p:cNvSpPr><a:spLocks noGrp="1"/></p:cNvSpPr>'
        '<p:nvPr><p:ph type="body" idx="1"/></p:nvPr></p:nvSpPr>'
        '<p:spPr/><p:txBody><a:bodyPr/><a:lstStyle/>'
        '<a:p><a:endParaRPr lang="en-US"/></a:p></p:txBody></p:sp>'
        '</p:spTree></p:cSld></p:notes>' % (A, R, P)
    ).encode('utf-8')
    pkg.set_xml(notes_part, etree.fromstring(notes_xml))
    # Notes slide relationships -> source slide (+ notesMaster if present)
    nrels = etree.Element('{%s}Relationships' % RELS_NS)
    etree.SubElement(nrels, '{%s}Relationship' % RELS_NS, Id='rId1', Type=RELS_SLIDE,
                     Target='../slides/' + os.path.basename(slide_part))
    nmasters = sorted(n for n in pkg.parts if n.startswith('ppt/notesMasters/') and n.endswith('.xml'))
    if nmasters:
        etree.SubElement(nrels, '{%s}Relationship' % RELS_NS, Id='rId2', Type=RELS_NOTES_MASTER,
                         Target='../notesMasters/' + os.path.basename(nmasters[0]))
    pkg.set_xml('ppt/notesSlides/_rels/notesSlide%d.xml.rels' % idx, nrels)
    # Link slide -> notesSlide
    d, b = os.path.split(slide_part)
    srels_part = (d + '/_rels/' + b + '.rels') if d else ('_rels/' + b + '.rels')
    if srels_part in pkg.parts:
        srels = pkg.xml(srels_part)
    else:
        srels = etree.Element('{%s}Relationships' % RELS_NS)
    used_ids = {r.get('Id') for r in srels}
    rid_n = 1
    while ('rId%d' % rid_n) in used_ids:
        rid_n += 1
    etree.SubElement(srels, '{%s}Relationship' % RELS_NS, Id='rId%d' % rid_n, Type=RELS_NOTES,
                     Target='../notesSlides/notesSlide%d.xml' % idx)
    pkg.set_xml(srels_part, srels)
    # Register Override in [Content_Types].xml
    if '[Content_Types].xml' in pkg.parts:
        ct = pkg.xml('[Content_Types].xml')
        part_name = '/' + notes_part
        if not any(el.get('PartName') == part_name for el in ct):
            etree.SubElement(ct, '{%s}Override' % CT_NS, PartName=part_name, ContentType=NOTES_CT)
            pkg.set_xml('[Content_Types].xml', ct)
    return notes_part
def locate(slide, entry, kind, orig_title=None):
    """Return matching object for set_text; raise LookupError unless unique."""
    if entry.get('slide_title') is not None:
        want = orig_title if orig_title is not None else slide['title']
        if entry['slide_title'] != want:
            raise LookupError('slide %d title %r != slide_title %r' % (slide['slide'], want, entry['slide_title']))
    if kind == 'set_notes':
        return None
    cond = dict(entry.get('target') or {})
    matches = []
    for o in slide['objects']:
        if not o['keep']:
            continue
        if 'old_text' in entry and o['text'] != entry['old_text']:
            continue
        if match(o, cond):
            matches.append(o)
    if len(matches) == 1:
        return matches[0]
    if not matches and 'old_text' in entry:
        raise LookupError('slide %d: old_text %r not found' % (slide['slide'], entry['old_text']))
    raise LookupError('slide %d: %d candidates match %r (need exactly 1)' % (slide['slide'], len(matches), cond))
def apply_ops(pkg, ops, validate_only=False):
    changes = []
    orig_snaps = snapshot(pkg)
    orig_titles = {s['slide']: s['title'] for s in orig_snaps}
    for entry in ops.get('edits', []):
        op = entry.get('op')
        if op not in ('set_text', 'set_notes'):
            raise LookupError('unknown op %r' % op)
        num = entry.get('slide')
        slides = orig_snaps if validate_only else snapshot(pkg)
        if not isinstance(num, int) or isinstance(num, bool) or not 1 <= num <= len(slides):
            raise LookupError('slide index %r out of range 1..%d' % (num, len(slides)))
        slide = slides[num - 1]
        # slide_title always refers to the ORIGINAL title in ops.
        obj = locate(slide, entry, op, orig_title=orig_titles.get(num))
        if op == 'set_text':
            if not isinstance(entry.get('new_text'), str):
                raise LookupError('set_text requires string new_text')
            if validate_only:
                continue
            old = obj['text']
            if old != entry['new_text']:
                safe_set_text(obj['sp'], entry['new_text'])
                pkg.set_xml(slide['part'], pkg.xml(slide['part']))
            changes.append({'slide': num, 'kind': 'text', 'object': {
                'name': obj['name'], 'id': obj['id'], 'placeholder': obj['ph_type'],
                'idx': obj['ph_idx']}, 'old': old, 'new': entry['new_text'], 'reason': entry.get('reason', '')})
        else:
            mode = entry.get('mode', 'replace')
            if mode not in ('replace', 'append'):
                raise LookupError('unknown notes mode %r' % mode)
            if not isinstance(entry.get('new_notes'), str):
                raise LookupError('set_notes requires string new_notes')
            if validate_only:
                if slide['notes_part']:
                    sp = notes_body_shape(pkg, slide['notes_part'])
                    if sp is None:
                        raise LookupError('slide %d notes slide has no body placeholder' % num)
                    old = p_text(sp)
                else:
                    old = ''
                if 'old_notes' in entry and entry['old_notes'] != old:
                    raise LookupError('slide %d notes do not match old_notes' % num)
                continue
            notes_part = slide['notes_part'] or ensure_notes_slide(pkg, slide['part'], num)
            sp = notes_body_shape(pkg, notes_part)
            if sp is None:
                raise LookupError('slide %d notes slide has no body placeholder' % num)
            old = p_text(sp)
            if 'old_notes' in entry and entry['old_notes'] != old:
                raise LookupError('slide %d notes do not match old_notes' % num)
            if mode == 'replace':
                new = entry['new_notes']
            else:
                new = (old + entry.get('separator', ' ') + entry['new_notes']) \
                    if old else entry['new_notes']
            if old != new or not slide['notes_part']:
                safe_set_text(sp, new)
                pkg.set_xml(notes_part, pkg.xml(notes_part))
            changes.append({'slide': num, 'kind': 'notes', 'mode': mode, 'old': old, 'new': new, 'reason': entry.get('reason', '')})
    return changes
def cmd_inspect(args):
    require_lxml()
    pkg = Pkg(args.pptx)
    out = []
    for s in snapshot(pkg):
        out.append({'slide': s['slide'], 'title': s['title'], 'notes': s['notes'],
                    'visible_objects': [{'id': o['id'], 'name': o['name'], 'placeholder': o['placeholder'], 'idx': o['idx'],
                                         'text': o['text'], 'bbox': o.get('bbox')}
                                        for o in s['visible']], 'tables': s.get('tables', [])})
    print(json.dumps({'pptx': args.pptx, 'slides': out}, ensure_ascii=False, indent=1))
def cmd_edit(args):
    require_lxml()
    ops = json.load(open(args.ops, encoding='utf-8'))
    pkg = Pkg(args.inp)
    if pkg.bad is not None:
        print(json.dumps({'status': 'refused', 'reason': 'input zip corrupt at ' + pkg.bad, 'wrote': False}, ensure_ascii=False))
        sys.exit(2)
    try:
        apply_ops(Pkg(args.inp), ops, validate_only=True)  # all-or-nothing
        changes = apply_ops(pkg, ops)
    except (LookupError, KeyError, ValueError, TypeError) as e:
        print(json.dumps({'status': 'refused', 'reason': str(e), 'wrote': False}, ensure_ascii=False))
        sys.exit(2)
    pkg.save(args.out)
    print(json.dumps({'status': 'ok', 'out': args.out, 'changes': changes,
                      'pptx_content_sha256': content_sha(pkg)}, ensure_ascii=False, indent=1))
def part_diff(b, a):
    out = []
    for n in sorted(set(b.parts) | set(a.parts)):
        if n not in b.parts:
            out.append({'part': n, 'change': 'added'})
        elif n not in a.parts:
            out.append({'part': n, 'change': 'removed'})
        elif b.parts[n] != a.parts[n]:
            out.append({'part': n, 'change': 'modified'})
    return out
def find_soffice():
    """Return (path, fallback_reason). Honors SOFFICE, then the system PATH."""
    env = (os.environ.get('SOFFICE') or '').strip()
    fallback = None
    if env:
        p = shutil.which(env) or (env if os.path.exists(env) else None)
        if p:
            return p, None
        fallback = ('SOFFICE=%s does not exist; fell back to system PATH lookup' % env)
    for c in ('soffice', 'libreoffice', '/usr/bin/soffice', '/usr/local/bin/soffice', '/opt/libreoffice/program/soffice'):
        p = shutil.which(c) or (c if os.path.exists(c) else None)
        if p:
            return p, fallback
    return None, fallback
def _render_soffice(soffice, src, out_pdf):
    """Export with an isolated LibreOffice profile; never touches other processes."""
    import tempfile
    from pathlib import Path
    tmp = tempfile.mkdtemp(prefix='p2-lo-', dir=os.path.dirname(out_pdf))
    try:
        profile = Path(tmp) / 'profile'
        cmd = [soffice, '-env:UserInstallation=' + profile.resolve().as_uri(),
               '--headless', '--norestore', '--nolockcheck', '--convert-to', 'pdf', '--outdir', tmp, src]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=180)
        except Exception as exc:
            return False, 'LibreOffice error: ' + type(exc).__name__
        cand = os.path.join(tmp, os.path.splitext(os.path.basename(src))[0] + '.pdf')
        if os.path.isfile(cand) and os.path.getsize(cand) > 0:
            shutil.move(cand, out_pdf)
            return True, 'libreoffice'
        return False, 'LibreOffice produced no PDF (exit %s)' % proc.returncode
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
def render_deck(inp, pdf, png_dir=None):
    src = os.path.abspath(inp)
    out_pdf = os.path.abspath(pdf)
    os.makedirs(os.path.dirname(out_pdf), exist_ok=True)
    if os.path.exists(out_pdf):
        raise FileExistsError(out_pdf)
    soffice, fallback = find_soffice()
    reasons = []
    method = None
    if not soffice:
        reasons.append('LibreOffice not found')
    else:
        ok, detail = _render_soffice(soffice, src, out_pdf)
        if ok:
            method = detail
        else:
            reasons.append(detail)
    if os.path.exists(out_pdf) and os.path.getsize(out_pdf) > 0:
        info = {'status': 'ok', 'method': method, 'pdf': out_pdf, 'bytes': os.path.getsize(out_pdf), 'preview_only': False,
                'renderer_fallback': fallback}
        if png_dir:
            try:
                import pymupdf
                os.makedirs(png_dir, exist_ok=True)
                with pymupdf.open(out_pdf) as d:
                    pngs = []
                    for i, pg in enumerate(d, 1):
                        p = os.path.join(png_dir, 'page-%02d.png' % i)
                        pg.get_pixmap(dpi=110).save(p)
                        pngs.append(p)
                info['pngs'] = pngs
            except Exception as e:
                info['png_error'] = str(e)
        return info
    # No real renderer: create a clearly-labelled OOXML schematic preview so the
    # author can still inspect layout and wrapping. Never claim Office output.
    preview_pdf = os.path.join(os.path.dirname(out_pdf), 'ooxml-preview.pdf')
    if os.path.exists(preview_pdf):
        os.unlink(preview_pdf)
    try:
        from ooxml_preview import schematic_render
        sch = schematic_render(src, preview_pdf, png_dir)
        if sch.get('status') == 'ok':
            sch['status'] = 'preview-only'
            sch['preview_only'] = True
            sch['reason'] = '; '.join(reasons) or 'no real renderer succeeded'
            sch['real_pdf'] = out_pdf
            sch['renderer_fallback'] = fallback
            return sch
        reasons.append('OOXML schematic preview failed: ' + sch.get('reason', 'unknown'))
    except Exception as exc:
        reasons.append('OOXML schematic preview error: %s: %s' % (type(exc).__name__, exc))
    return {'status': 'error', 'reason': '; '.join(reasons) or 'no renderer succeeded', 'renderer_fallback': fallback}
def cmd_render(args):
    require_lxml()
    info = render_deck(args.inp, args.pdf, args.png_dir)
    print(json.dumps(info, ensure_ascii=False, indent=1))
    sys.exit(0 if info['status'] == 'ok' else 3)
def compact_ws(text):
    import unicodedata
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text or ''))
def line_in_pdf(line, pdf_norm, pdf_compact):
    ln = norm(line)
    if not ln:
        return True
    if ln in pdf_norm:
        return True
    if CJK_RE.search(ln):  # CJK extractors may drop spaces between glyphs
        return compact_ws(ln) in pdf_compact
    return False
def run_check(pptx, pdf, ops=None):
    res = {'pptx': pptx, 'pdf': pdf, 'checks': {}, 'status': 'pass'}
    pkg = Pkg(pptx)
    snaps = snapshot(pkg)
    res['checks']['zip_ok'] = pkg.bad is None
    res['checks']['slide_count'] = len(snaps)
    res['checks']['pptx_content_sha256'] = content_sha(pkg)
    res['checks']['native_tables'] = [ {'slide': s['slide'], 'name': t['name'], 'rows': len(t['rows']),
         'cols': len(t['rows'][0]) if t['rows'] else 0, 'bbox': t['bbox']} for s in snaps for t in s.get('tables', [])]
    try:
        import pymupdf
        d = pymupdf.open(pdf)
        res['checks']['pdf_pages'] = d.page_count
        res['checks']['page_count_match'] = d.page_count == len(snaps)
        mism, not_embedded, fonts, outside = [], [], set(), []
        for i, s in enumerate(snaps):
            raw = d[i].get_text() if i < d.page_count else ''
            pdft, pdfc = norm(raw), compact_ws(raw)
            checks = [(o['name'], o['text']) for o in s['visible']]
            for t in s.get('tables', []):
                for row in t.get('rows', []):
                    for cell in row:
                        checks.append((t['name'], cell))
            for name, text in checks:
                for line in (text or '').split('\n'):
                    if norm(line) and not line_in_pdf(line, pdft, pdfc):
                        mism.append({'page': i + 1, 'object': name, 'missing_line': line})
            if i < d.page_count:
                pg, rect = d[i], d[i].rect
                for block in pg.get_text('blocks'):
                    bx0, by0, bx1, by1 = block[:4]
                    txt = norm(block[4] if len(block) > 4 else '')
                    if txt and (bx0 < rect.x0 - 1 or by0 < rect.y0 - 1 or bx1 > rect.x1 + 1 or by1 > rect.y1 + 1):
                        outside.append({'page': i + 1, 'text': txt[:80], 'bbox': [round(bx0, 1), round(by0, 1),
                                                 round(bx1, 1), round(by1, 1)]})
        for i in range(d.page_count):
            for f in d[i].get_fonts():
                fonts.add(f[3])
                try:
                    if not d.extract_font(f[0])[3]:
                        not_embedded.append(f[3])
                except Exception:
                    not_embedded.append(f[3])
        res['checks']['pdf_text_missing_lines'] = mism
        res['checks']['pdf_text_outside_page'] = outside
        res['checks']['pdf_fonts'] = sorted(fonts)
        res['checks']['pdf_fonts_not_embedded'] = sorted(set(not_embedded))
        if mism or outside or not res['checks']['page_count_match'] \
                or not fonts or not_embedded:
            res['status'] = 'fail'
    except Exception as e:
        res['checks']['pdf_error'] = str(e)
        res['status'] = 'fail'
    # Geometry/bounds checks live in deliver.ooxml_preflight, which always runs.
    from collections import Counter
    titles = Counter(s['title'] for s in snaps if s['title'])
    res['checks']['duplicate_titles'] = {k: v for k, v in titles.items() if v > 1}
    res['checks']['empty_notes_slides'] = [s['slide'] for s in snaps if not s['notes'].strip()]
    if ops is not None:
        # Ops (edits) vs observed deck projection.
        exp_ok, issues = True, []
        by_slide = {s['slide']: s for s in snaps}
        for e in ops.get('edits', []):
            s = by_slide.get(e.get('slide'))
            if s is None:
                exp_ok = False
                issues.append({'op': e, 'issue': 'slide missing'})
            elif e.get('op') == 'set_text':
                t = e.get('target', {})
                if not [o for o in s['visible'] if o['text'] == e.get('new_text') and all((o['placeholder'] == t.get('placeholder')
                                 if k == 'placeholder' else o[k] == t[k]) for k in ('placeholder', 'name', 'id') if k in t)]:
                    exp_ok = False
                    issues.append({'slide': s['slide'], 'issue': 'new_text not found in target object'})
            elif e.get('op') == 'set_notes' and not ( s['notes'].endswith(e.get('new_notes', ''))
                    if e.get('mode', 'replace') == 'append' else s['notes'] == e.get('new_notes', '')):
                exp_ok = False
                issues.append({'slide': s['slide'], 'issue': 'notes != new_notes'})
        res['checks']['ops_projection'] = {'ok': exp_ok, 'issues': issues}
        if not exp_ok:
            res['status'] = 'fail'
    return res
def cmd_check(args):
    require_lxml()
    ops = json.load(open(args.ops, encoding='utf-8')) if args.ops else None
    res = run_check(args.pptx, args.pdf, ops)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    sys.exit(0 if res['status'] == 'pass' else 2)
def cmd_run(args):
    from deliver import run
    run(args)
def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    for name, req, opt in ( ('inspect', ('pptx',), ()), ('layouts', ('pptx',), ()), ('edit', ('--in:inp', '--out', '--ops'), ()),
            ('render', ('--in:inp', '--pdf',), ('--png-dir',)), ('check', ('--pptx', '--pdf'), ('--ops',)),
            ('run', ('--case', '--out'), ('--ops', '--work', '--workorder'))):
        p = sub.add_parser(name)
        for tok in req + opt:
            if tok.startswith('--'):
                key, _, dest = tok.partition(':')
                p.add_argument(key, dest=dest or None, required=tok in req)
            else:
                p.add_argument(tok)
    args = ap.parse_args()
    if etree is None and args.cmd != 'run':
        # OOXML-dependent subcommands fail cleanly here; 'run' is handled inside
        # deliver.run, which writes result.json before the dependency check.
        require_lxml()
    if args.cmd == 'layouts':
        from pptx import Presentation
        prs = Presentation(args.pptx)
        print(json.dumps([dict(layout=l.name, slots=[dict(idx=x.placeholder_format.idx, name=x.name,
                                           type=str(x.placeholder_format.type)) for x in l.placeholders])
                          for m in prs.slide_masters for l in m.slide_layouts], ensure_ascii=False, indent=1))
        return
    {'inspect': cmd_inspect, 'edit': cmd_edit, 'render': cmd_render, 'check': cmd_check, 'run': cmd_run}[args.cmd](args)

if __name__ == '__main__':
    main()




