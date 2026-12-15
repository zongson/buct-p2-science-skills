#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Range-scoped, label-backed PPTX editing toolkit + runner.

Subcommands: inspect | edit | verify | render | check | run
  run --case <dir> --out <dir> [--ops ops.json] (full pipeline; result.json;
  edit mode can auto-build a scoped plan from the quoted workorder request)

In edit mode never rebuild the deck. A change is applied only when it is pinned to
exactly one object by positive evidence (slide number, original slide title,
placeholder/name/id, exact old text). Everything outside the authorized range
is compared by XML part hash before/after.

Exit codes: 0 ok, 2 refusal/verification failure, 3 renderer unavailable.
"""
import argparse, copy, hashlib, json, os, re, shutil, subprocess, sys, warnings, zipfile
warnings.filterwarnings('ignore')

try:
    from lxml import etree
except Exception:  # pragma: no cover
    etree = None

A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
NS = {'a': A, 'p': P, 'r': R}
RELS_SLIDE_LAYOUT = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout'
RELS_NOTES = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide'
TITLE_TYPES = ('title', 'ctrTitle')
SKIP_PH = ('dt', 'ftr', 'sldNum', 'hdr', 'sldImg')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def norm(x):
    return ' '.join((x or '').split())


class Pkg:
    """Zip-level package: parts kept as bytes, XML parsed on demand."""

    def __init__(self, path):
        self.path = path
        with zipfile.ZipFile(path) as z:
            self.bad = z.testzip()
            self.order = z.namelist()
            self.parts = {n: z.read(n) for n in self.order}
        if self.bad or len(self.order)!=len(self.parts):raise ValueError('corrupt or duplicate ZIP member')
        self._x = {}

    def xml(self, name):
        if name not in self._x:
            self._x[name] = etree.fromstring(self.parts[name],etree.XMLParser(resolve_entities=False,no_network=True))
        return self._x[name]

    def set_xml(self, name, el):
        self._x[name] = el
        self.parts[name] = etree.tostring(el, xml_declaration=True, encoding='UTF-8', standalone=True)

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
        return posixpath.normpath(posixpath.join(posixpath.dirname(part), tgt)).lstrip('/')

    def save(self, path):
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        tmp = path + '.tmp'
        with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as z:
            for n in self.order:
                z.writestr(n, self.parts[n])
        os.replace(tmp, path)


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
    paras = tx.findall('a:p', NS)
    if tx.findall('.//a:fld',NS) or tx.findall('.//a:hlinkClick',NS):
        raise ValueError('field or hyperlink requires manual run-level editing')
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
        runs = p.findall('a:r', NS)
        flds = p.findall('a:fld', NS)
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
        return [int(off.get('x')), int(off.get('y')),
                int(ext.get('cx')), int(ext.get('cy'))]
    except (TypeError, ValueError):
        return None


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


def effective_placeholder_box(pkg, part, sp):
    box = shape_box(sp)
    if box is not None:
        return box
    ph_type, ph_idx = shape_ph(sp)
    if ph_type is None and ph_idx is None:
        return None
    layout = layout_of(pkg, part)
    if layout and layout in pkg.parts:
        for lsp in pkg.xml(layout).findall('.//p:sp', NS):
            if _ph_matches(lsp, ph_type, ph_idx):
                box = shape_box(lsp)
                if box is not None:
                    return box
        master = _related_part(pkg, layout, 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster')
        if master and master in pkg.parts:
            for msp in pkg.xml(master).findall('.//p:sp', NS):
                if _ph_matches(msp, ph_type, ph_idx):
                    box = shape_box(msp)
                    if box is not None:
                        return box
    return None


def _body_fit_mode(sp):
    bp = sp.find('p:txBody/a:bodyPr', NS) if sp is not None else None
    if bp is None:
        return None
    for child in bp:
        tag = etree.QName(child).localname
        if tag in ('normAutofit', 'spAutoFit', 'noAutofit'):
            return tag
    return None


def effective_placeholder_fit(pkg, part, sp):
    mode = _body_fit_mode(sp)
    if mode:
        return mode
    ph_type, ph_idx = shape_ph(sp)
    if ph_type is None and ph_idx is None:
        return None
    layout = layout_of(pkg, part)
    if layout and layout in pkg.parts:
        for lsp in pkg.xml(layout).findall('.//p:sp', NS):
            if _ph_matches(lsp, ph_type, ph_idx):
                mode = _body_fit_mode(lsp)
                if mode:
                    return mode
                break
        master = _related_part(pkg, layout, 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster')
        if master and master in pkg.parts:
            for msp in pkg.xml(master).findall('.//p:sp', NS):
                if _ph_matches(msp, ph_type, ph_idx):
                    mode = _body_fit_mode(msp)
                    if mode:
                        return mode
                    break
    return None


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
            row = []
            for tc in tr.findall('a:tc', NS):
                row.append(tx_text(tc.find('a:txBody', NS)))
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
        out.append({
            'el': gf,
            'id': nv.get('id', '') if nv is not None else '',
            'name': nv.get('name', '') if nv is not None else '',
            'bbox': shape_box(gf) or [0, 0, 0, 0],
            'rows': rows,
            'row_heights': row_heights,
            'col_widths': widths,
        })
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
            cands = [(lt, li) for (lt, li, lsp) in layout_ph if
                     (ph_type is None or lt == ph_type) and (ph_idx is None or li == ph_idx)]
            if cands:
                eff = cands[0]
        text = p_text(sp)
        keep = not (ph_type in SKIP_PH and not text.strip())
        out.append({'sp': sp, 'name': nv.get('name', '') if nv is not None else '',
                    'id': nv.get('id', '') if nv is not None else '',
                    'ph_type': ph_type, 'ph_idx': ph_idx, 'text': text,
                    'placeholder': is_ph, 'layout_ph': eff, 'keep': keep,
                    'bbox': shape_box(sp)})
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
        vis = [{'id': o['id'], 'name': o['name'], 'placeholder': o['ph_type'], 'idx': o['ph_idx'],
                'text': o['text'], 'layout_ph': o['layout_ph'], 'bbox': o['bbox']}
               for o in objs if o['keep']]
        out.append({'slide': s['number'], 'part': s['part'], 'notes_part': s['notes'],
                    'title': title_of(objs), 'objects': objs, 'visible': vis,
                    'tables': tabs, 'notes': notes_text(pkg, s['notes'])})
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


def locate(slide, entry, kind, orig_title=None):
    """Return matching object for set_text; raise LookupError unless unique."""
    if entry.get('slide_title') is not None:
        want = orig_title if orig_title is not None else slide['title']
        if entry['slide_title'] != want:
            raise LookupError('slide %d title %r != slide_title %r' % (slide['slide'], want, entry['slide_title']))
    if kind == 'set_notes':
        if not slide['notes_part']:
            raise LookupError('slide %d has no notes slide' % slide['slide'])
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
    edited_titles = set()
    for entry in ops.get('edits', []):
        op = entry.get('op')
        if op not in ('set_text', 'set_notes'):
            raise LookupError('unknown op %r' % op)
        num = entry.get('slide')
        slides = orig_snaps if validate_only else snapshot(pkg)
        if not isinstance(num, int) or isinstance(num, bool) or not (1 <= num <= len(slides)):
            raise LookupError('slide index %r out of range 1..%d' % (num, len(slides)))
        slide = slides[num - 1]
        # slide_title always refers to the ORIGINAL title in ops (never one rewritten earlier in this run)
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
            if obj['ph_type'] in TITLE_TYPES:
                edited_titles.add(num)
            changes.append({'slide': num, 'kind': 'text', 'object': {
                'name': obj['name'], 'id': obj['id'], 'placeholder': obj['ph_type'], 'idx': obj['ph_idx']},
                'old': old, 'new': entry['new_text'], 'reason': entry.get('reason', '')})
        else:
            mode = entry.get('mode', 'replace')
            if mode not in ('replace', 'append'):
                raise LookupError('unknown notes mode %r' % mode)
            if not isinstance(entry.get('new_notes'), str):
                raise LookupError('set_notes requires string new_notes')
            if validate_only:
                continue
            sp = notes_body_shape(pkg, slide['notes_part'])
            if sp is None:
                raise LookupError('slide %d notes slide has no body placeholder' % num)
            old = p_text(sp)
            if 'old_notes' in entry and entry['old_notes'] != old:
                raise LookupError('slide %d notes do not match old_notes' % num)
            if mode == 'replace':
                new = entry['new_notes']
            else:
                new = (old + entry.get('separator', ' ') + entry['new_notes']) if old else entry['new_notes']
            if old != new:
                safe_set_text(sp, new)
                pkg.set_xml(slide['notes_part'], pkg.xml(slide['notes_part']))
            changes.append({'slide': num, 'kind': 'notes', 'mode': mode, 'old': old, 'new': new,
                            'reason': entry.get('reason', '')})
    return changes


# ------------------------------------------------------------------ inspect
def cmd_inspect(args):
    pkg = Pkg(args.pptx)
    snaps = snapshot(pkg)
    out = []
    for s in snaps:
        out.append({'slide': s['slide'], 'title': s['title'], 'notes': s['notes'],
                    'visible_objects': [{'id': o['id'], 'name': o['name'], 'placeholder': o['placeholder'],
                                         'idx': o['idx'], 'text': o['text'], 'bbox': o.get('bbox')}
                                        for o in s['visible']],
                    'tables': s.get('tables', [])})
    print(json.dumps({'pptx': args.pptx, 'slides': out}, ensure_ascii=False, indent=1))


# --------------------------------------------------------------------- edit
def cmd_edit(args):
    ops = json.load(open(args.ops, encoding='utf-8'))
    pkg = Pkg(args.inp)
    if pkg.bad is not None:
        print(json.dumps({'status': 'refused', 'reason': 'input zip corrupt at ' + pkg.bad, 'wrote': False},
                         ensure_ascii=False))
        sys.exit(2)
    try:
        apply_ops(Pkg(args.inp), ops, validate_only=True)  # validate on ORIGINAL, all-or-nothing
        changes = apply_ops(pkg, ops)
    except (LookupError, KeyError, ValueError, TypeError) as e:
        print(json.dumps({'status': 'refused', 'reason': str(e), 'wrote': False}, ensure_ascii=False))
        sys.exit(2)
    pkg.save(args.out)
    print(json.dumps({'status': 'ok', 'out': args.out, 'changes': changes}, ensure_ascii=False, indent=1))


# ------------------------------------------------------------------- verify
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


def cmd_verify(args):
    for p in (args.before, args.after):
        if not os.path.exists(p):
            print(json.dumps({'status': 'error', 'reason': 'file not found: ' + p}, ensure_ascii=False))
            sys.exit(2)
    b, a = Pkg(args.before), Pkg(args.after)
    ops = json.load(open(args.ops, encoding='utf-8')) if args.ops else {'edits': []}
    exp = Pkg(args.before)
    try:
        apply_ops(exp, ops)
    except Exception as e:
        print(json.dumps({'status': 'error', 'reason': 'ops invalid: %s' % e}, ensure_ascii=False))
        sys.exit(2)
    diff = part_diff(exp, a)
    drift = diff
    sb, sa = snapshot(b), snapshot(a)
    allowed = {}
    for c in ops.get('edits', []):
        allowed.setdefault(c['slide'], set()).add('text' if c['op'] == 'set_text' else 'notes')
    unauth = []
    if len(sb) != len(sa):
        unauth.append({'kind': 'slide_count', 'before': len(sb), 'after': len(sa)})
    for x, y in zip(sb, sa):
        n = x['slide']
        ok = allowed.get(n, set())
        if x['title'] != y['title'] and 'text' not in ok:
            unauth.append({'slide': n, 'kind': 'title', 'before': x['title'], 'after': y['title']})
        if x['notes'] != y['notes'] and 'notes' not in ok:
            unauth.append({'slide': n, 'kind': 'notes', 'before': x['notes'], 'after': y['notes']})
        vx, vy = x['visible'], y['visible']
        if len(vx) != len(vy):
            unauth.append({'slide': n, 'kind': 'visible_object_count', 'before': len(vx), 'after': len(vy)})
        for o1, o2 in zip(vx, vy):
            key = lambda o: (o['id'], o['name'], o['placeholder'], o['idx'], o['layout_ph'])
            if key(o1) != key(o2):
                unauth.append({'slide': n, 'kind': 'object_identity_or_inheritance', 'before': o1, 'after': o2})
            elif o1['text'] != o2['text'] and 'text' not in ok:
                unauth.append({'slide': n, 'kind': 'text', 'id': o1['id'], 'before': o1['text'], 'after': o2['text']})
        if x.get('tables', []) != y.get('tables', []):
            unauth.append({'slide': n, 'kind': 'table', 'before': x.get('tables', []),
                           'after': y.get('tables', [])})
    res = {'status': 'pass' if not drift and not unauth else 'fail',
           'expected_equals_actual': not diff, 'parts_changed': diff, 'unauthorized': unauth,
           'changed_slides': sorted({c['slide'] for c in ops.get('edits', [])}),
           'before': [{'slide': s['slide'], 'title': s['title'], 'notes': s['notes']} for s in sb],
           'after': [{'slide': s['slide'], 'title': s['title'], 'notes': s['notes']} for s in sa]}
    if args.before_pdf and args.after_pdf:
        if not (os.path.exists(args.before_pdf) and os.path.exists(args.after_pdf)):
            res['status']='fail'; res['pdf_check'] = 'skipped: pdf missing'
        else:
            try:
                import pymupdf
                d1, d2 = pymupdf.open(args.before_pdf), pymupdf.open(args.after_pdf)
                pdiff, pages = [], []
                for i in range(max(d1.page_count, d2.page_count)):
                    t1 = norm(d1[i].get_text()) if i < d1.page_count else ''
                    t2 = norm(d2[i].get_text()) if i < d2.page_count else ''
                    changed = t1 != t2
                    want = 'text' in allowed.get(i+1, set())
                    pages.append({'page': i + 1, 'text_changed': changed, 'allowed_page': want})
                    if (changed and not want) or i >= min(d1.page_count,d2.page_count):
                        pdiff.append({'page': i + 1, 'text_changed': changed, 'allowed_page': want})
                res['pdf_pages_before'] = d1.page_count
                res['pdf_pages_after'] = d2.page_count
                res['pdf_pages'] = pages
                res['pdf_text_change_diff'] = pdiff
                if pdiff:
                    res['status'] = 'fail'
            except Exception as e:
                res['status']='fail'; res['pdf_check_error'] = str(e)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    sys.exit(0 if res['status'] == 'pass' else 2)


# ------------------------------------------------------------------- render
def find_soffice():
    cands = [os.environ.get('SOFFICE'), 'soffice', 'libreoffice',
             r'C:\Program Files\LibreOffice\program\soffice.exe',
             r'C:\Program Files (x86)\LibreOffice\program\soffice.exe',
             '/usr/bin/soffice', '/usr/local/bin/soffice', '/opt/libreoffice/program/soffice']
    for c in cands:
        if not c:
            continue
        p = shutil.which(c) or (c if os.path.exists(c) else None)
        if p:
            return p
    return None


def find_powerpoint():
    cands = [
        r'C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE',
        r'C:\Program Files (x86)\Microsoft Office\root\Office16\POWERPNT.EXE',
        r'C:\Program Files\Microsoft Office\Office16\POWERPNT.EXE',
        r'C:\Program Files (x86)\Microsoft Office\Office16\POWERPNT.EXE',
    ]
    return next((p for p in cands if os.path.isfile(p)), None)


def _render_soffice(soffice, src, out_pdf):
    """Export with an isolated LibreOffice profile; never touches other processes."""
    import tempfile
    from pathlib import Path
    tmp = tempfile.mkdtemp(prefix='p2-lo-', dir=os.path.dirname(out_pdf))
    try:
        profile = Path(tmp) / 'profile'
        cmd = [soffice, '-env:UserInstallation=' + profile.resolve().as_uri(),
               '--headless', '--norestore', '--nolockcheck', '--convert-to', 'pdf',
               '--outdir', tmp, src]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True,
                                  encoding='utf-8', errors='replace', timeout=180)
        except Exception as exc:
            return False, 'LibreOffice error: ' + type(exc).__name__
        cand = os.path.join(tmp, os.path.splitext(os.path.basename(src))[0] + '.pdf')
        if os.path.isfile(cand) and os.path.getsize(cand) > 0:
            shutil.move(cand, out_pdf)
            return True, 'libreoffice'
        return False, 'LibreOffice produced no PDF (exit %s)' % proc.returncode
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def _render_powerpoint_safe(src, out_pdf):
    """Use PowerPoint COM only when no POWERPNT process exists beforehand."""
    shell = shutil.which('pwsh') or shutil.which('powershell')
    if not shell or not src.lower().endswith('.pptx'):
        return False, 'PowerPoint COM unavailable'
    ps = (
        "$ErrorActionPreference='Stop';"
        "$existing=@(Get-Process -Name POWERPNT -ErrorAction SilentlyContinue);"
        "if($existing.Count -gt 0){Write-Output 'PREEXISTING_POWERPNT';exit 7};"
        "$d=$null;$app=$null;"
        "try{"
        "$app=New-Object -ComObject PowerPoint.Application;"
        "try{$app.DisplayAlerts=1}catch{};"
        "$d=$app.Presentations.Open($env:P2_SRC,-1,0,0);"
        "$rng=$d.PrintOptions.Ranges.Add(1,$d.Slides.Count);"
        "$d.ExportAsFixedFormat($env:P2_DST,2,2,0,1,1,0,$rng,1,'',$true,$true,$true,$true,$true)"
        "}finally{"
        "if($d){try{$d.Close()}catch{}};"
        "if($app){try{$app.Quit()}catch{}}"
        "}"
    )
    import tempfile
    with tempfile.TemporaryDirectory(prefix='p2-ppt-', dir=os.path.dirname(out_pdf)) as tmp:
        cand = os.path.join(tmp, 'pages.pdf')
        try:
            proc = subprocess.run([shell, '-NoProfile', '-NonInteractive', '-Command', ps],
                                  env=dict(os.environ, P2_SRC=src, P2_DST=cand),
                                  capture_output=True, text=True, encoding='utf-8',
                                  errors='replace', timeout=180)
            if proc.returncode == 0 and os.path.isfile(cand) and os.path.getsize(cand) > 1000:
                shutil.move(cand, out_pdf)
                return True, 'powerpoint-pdfa'
            if proc.returncode == 7:
                return False, 'PowerPoint already running; skipped COM to avoid interfering'
            return False, 'PowerPoint COM failed (%s)' % proc.returncode
        except (OSError, subprocess.TimeoutExpired) as exc:
            return False, 'PowerPoint COM error: ' + type(exc).__name__


def render_deck(inp, pdf, png_dir=None, force_soffice=False):
    src = os.path.abspath(inp)
    out_pdf = os.path.abspath(pdf)
    os.makedirs(os.path.dirname(out_pdf), exist_ok=True)
    if os.path.exists(out_pdf):
        raise FileExistsError(out_pdf)
    method = None
    reasons = []
    soffice = find_soffice()
    ppt_flag = os.environ.get('P2_POWERPOINT')
    ppt_exe = find_powerpoint() if os.name == 'nt' else None
    ppt_safe_allowed = (os.name == 'nt' and not force_soffice and ppt_flag != '0'
                        and ppt_exe is not None)
    # LibreOffice with an isolated profile is preferred by default.  An explicit
    # P2_POWERPOINT=1 changes priority but still refuses to touch a running copy.
    order = ['lo', 'ppt'] if ppt_flag != '1' else ['ppt', 'lo']
    for choice in order:
        if method:
            break
        if choice == 'lo':
            if not soffice:
                reasons.append('LibreOffice not found')
                continue
            ok, detail = _render_soffice(soffice, src, out_pdf)
            if ok:
                method = detail
            else:
                reasons.append(detail)
        else:
            if not ppt_safe_allowed:
                if ppt_flag == '0':
                    reasons.append('PowerPoint COM disabled by P2_POWERPOINT=0')
                elif force_soffice:
                    reasons.append('PowerPoint COM skipped by force_soffice')
                elif ppt_exe is None:
                    reasons.append('PowerPoint executable not found')
                continue
            ok, detail = _render_powerpoint_safe(src, out_pdf)
            if ok:
                method = detail
            else:
                reasons.append(detail)
    if os.path.exists(out_pdf) and os.path.getsize(out_pdf) > 0:
        info = {'status': 'ok', 'method': method, 'pdf': out_pdf,
                'bytes': os.path.getsize(out_pdf), 'preview_only': False}
        if png_dir:
            try:
                import pymupdf
                os.makedirs(png_dir, exist_ok=True)
                d = pymupdf.open(out_pdf)
                pngs = []
                for i, pg in enumerate(d, 1):
                    p = os.path.join(png_dir, 'page-%02d.png' % i)
                    pg.get_pixmap(dpi=110).save(p)
                    pngs.append(p)
                d.close()
                info['pngs'] = pngs
            except Exception as e:
                info['png_error'] = str(e)
        return info
    # No real Office renderer is available: create a clearly-labelled OOXML
    # schematic preview so the author can still inspect layout and wrapping.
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
            return sch
        reasons.append('OOXML schematic preview failed: ' + sch.get('reason', 'unknown'))
    except Exception as exc:
        reasons.append('OOXML schematic preview error: ' + type(exc).__name__ + ': ' + str(exc))
    return {'status': 'error', 'reason': '; '.join(reasons) or 'no renderer succeeded'}


def cmd_render(args):
    info = render_deck(args.inp, args.pdf, args.png_dir)
    print(json.dumps(info, ensure_ascii=False, indent=1))
    sys.exit(0 if info['status'] == 'ok' else 3)


# -------------------------------------------------------------------- check
CJK_RE = re.compile(r'[\u2e80-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]')


def compact_ws(text):
    import unicodedata
    return re.sub(r'\s+', '', unicodedata.normalize('NFKC', text or ''))


def line_in_pdf(line, pdf_norm, pdf_compact):
    ln = norm(line)
    if not ln:
        return True
    if ln in pdf_norm:
        return True
    # CJK PDF extractors may insert line breaks without spaces between glyphs.
    if CJK_RE.search(ln):
        return compact_ws(ln) in pdf_compact
    return False


def run_check(pptx, pdf, ops=None):
    res = {'pptx': pptx, 'pdf': pdf, 'checks': {}, 'status': 'pass'}
    pkg = Pkg(pptx)
    snaps = snapshot(pkg)
    res['checks']['zip_ok'] = pkg.bad is None
    res['checks']['slide_count'] = len(snaps)
    res['checks']['native_tables'] = [
        {'slide': s['slide'], 'name': t['name'], 'rows': len(t['rows']),
         'cols': len(t['rows'][0]) if t['rows'] else 0, 'bbox': t['bbox']}
        for s in snaps for t in s.get('tables', [])]
    try:
        import pymupdf
        d = pymupdf.open(pdf)
        res['checks']['pdf_pages'] = d.page_count
        res['checks']['page_count_match'] = d.page_count == len(snaps)
        mism, not_embedded, fonts, outside = [], [], set(), []
        for i, s in enumerate(snaps):
            raw = d[i].get_text() if i < d.page_count else ''
            pdft = norm(raw)
            pdfc = compact_ws(raw)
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
                pg = d[i]
                rect = pg.rect
                for block in pg.get_text('blocks'):
                    bx0, by0, bx1, by1 = block[:4]
                    txt = norm(block[4] if len(block) > 4 else '')
                    if txt and (bx0 < rect.x0 - 1 or by0 < rect.y0 - 1 or
                                bx1 > rect.x1 + 1 or by1 > rect.y1 + 1):
                        outside.append({'page': i + 1, 'text': txt[:80],
                                        'bbox': [round(bx0, 1), round(by0, 1),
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
        if mism or outside or not res['checks']['page_count_match'] or not fonts or not_embedded:
            res['status'] = 'fail'
    except Exception as e:
        res['checks']['pdf_error'] = str(e)
        res['status'] = 'fail'
    try:
        sz = pkg.xml('ppt/presentation.xml').find('p:sldSz', NS)
        W, H = int(sz.get('cx')), int(sz.get('cy'))
        oob, table_oob, table_rows_over = [], [], []
        for s in snaps:
            for sp in pkg.xml(s['part']).findall('.//p:sp', NS):
                box = shape_box(sp)
                if box is None:
                    continue
                x, y, cx, cy = box
                if x < 0 or y < 0 or x + cx > W + 1 or y + cy > H + 1:
                    oob.append({'slide': s['slide'], 'name': shape_nv(sp).get('name'), 'box': box})
            for t in s.get('tables', []):
                x, y, cx, cy = t['bbox']
                if x < 0 or y < 0 or x + cx > W + 1 or y + cy > H + 1:
                    table_oob.append({'slide': s['slide'], 'name': t['name'], 'box': t['bbox']})
                if cy > 0 and sum(t.get('row_heights', [])) > cy + 1:
                    table_rows_over.append({'slide': s['slide'], 'name': t['name'],
                                            'row_sum': sum(t['row_heights']), 'frame_height': cy})
        res['checks']['shapes_out_of_bounds'] = oob
        res['checks']['tables_out_of_bounds'] = table_oob
        res['checks']['table_row_height_overflow'] = table_rows_over
        res['checks']['slide_size_emu'] = [W, H]
        if oob or table_oob or table_rows_over:
            res['status'] = 'fail'
    except Exception as e:
        res['status']='fail'; res['checks']['geometry_error'] = str(e)
    from collections import Counter
    titles = Counter(s['title'] for s in snaps if s['title'])
    res['checks']['duplicate_titles'] = {k: v for k, v in titles.items() if v > 1}
    res['checks']['empty_notes_slides'] = [s['slide'] for s in snaps if not s['notes'].strip()]
    if ops is not None:
        # projection: apply ops to AFTER? no - check that ops describe the observed change
        exp = Pkg(pptx)
        # verify expected final text from ops against actual deck
        exp_ok, issues = True, []
        by_slide = {s['slide']: s for s in snaps}
        for e in ops.get('edits', []):
            s = by_slide.get(e.get('slide'))
            if s is None:
                exp_ok = False; issues.append({'op': e, 'issue': 'slide missing'}); continue
            if e.get('op') == 'set_text':
                t = e.get('target', {})
                hits = [o for o in s['visible'] if o['text'] == e.get('new_text') and
                        all((o['placeholder'] == t.get('placeholder') if k == 'placeholder' else o[k] == t[k])
                            for k in ('placeholder', 'name', 'id') if k in t)]
                if not hits:
                    exp_ok = False; issues.append({'slide': s['slide'], 'issue': 'new_text not found in target object'})
            elif e.get('op') == 'set_notes':
                want = e.get('new_notes', '')
                if e.get('mode', 'replace') == 'append':
                    if not s['notes'].endswith(want):
                        exp_ok = False; issues.append({'slide': s['slide'], 'issue': 'append text not at end of notes'})
                elif s['notes'] != want:
                    exp_ok = False; issues.append({'slide': s['slide'], 'issue': 'notes != new_notes'})
        res['checks']['ops_projection'] = {'ok': exp_ok, 'issues': issues}
        res['checks']['ops_projection']['ok'] = exp_ok
        if not exp_ok:
            res['status'] = 'fail'
    res['checks']['duplicate_titles'] = res['checks'].get('duplicate_titles', {})
    return res


def cmd_check(args):
    ops = json.load(open(args.ops, encoding='utf-8')) if args.ops else None
    res = run_check(args.pptx, args.pdf, ops)
    print(json.dumps(res, ensure_ascii=False, indent=1))
    sys.exit(0 if res['status'] == 'pass' else 2)


# ---------------------------------------------------------------------- run
def cmd_run(args):
    from deliver import run
    run(args)


def main():
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('inspect'); p.add_argument('pptx')
    p = sub.add_parser('layouts'); p.add_argument('pptx')
    p = sub.add_parser('edit'); p.add_argument('--in', dest='inp', required=True)
    p.add_argument('--out', required=True); p.add_argument('--ops', required=True)
    p = sub.add_parser('verify'); p.add_argument('--before', required=True); p.add_argument('--after', required=True)
    p.add_argument('--ops'); p.add_argument('--before-pdf'); p.add_argument('--after-pdf')
    p = sub.add_parser('render'); p.add_argument('--in', dest='inp', required=True)
    p.add_argument('--pdf', required=True); p.add_argument('--png-dir')
    p = sub.add_parser('check'); p.add_argument('--pptx', required=True); p.add_argument('--pdf', required=True)
    p.add_argument('--ops')
    p = sub.add_parser('run'); p.add_argument('--case', required=True); p.add_argument('--out', required=True)
    p.add_argument('--ops', default=None); p.add_argument('--work'); p.add_argument('--workorder', default=None)
    args = ap.parse_args()
    if args.cmd=='layouts':
        from pptx import Presentation
        prs=Presentation(args.pptx)
        print(json.dumps([dict(layout=l.name,slots=[dict(idx=x.placeholder_format.idx,name=x.name,type=str(x.placeholder_format.type)) for x in l.placeholders]) for m in prs.slide_masters for l in m.slide_layouts],ensure_ascii=False,indent=1))
        return
    {'inspect': cmd_inspect, 'edit': cmd_edit, 'verify': cmd_verify, 'render': cmd_render,
     'check': cmd_check, 'run': cmd_run}[args.cmd](args)


if __name__ == '__main__':
    main()
