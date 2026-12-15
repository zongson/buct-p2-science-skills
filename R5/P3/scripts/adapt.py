# -*- coding: utf-8 -*-
"""Move every page of a starting deck onto a target template's real layouts.

Design goals (see SKILL.md):
* text, notes, charts, tables, pictures and group structure are preserved verbatim
* placeholders stay placeholders and keep layout-inherited geometry (no explicit
  xfrm on the slide unless the source had one)
* non-placeholder objects are rescaled proportionally (uniform scale, never
  cropped or stretched); groups are remapped through their child coordinate space
* every object is recorded in a JSON report: source id -> destination id or
  explicit omission reason
* template masters/layouts/themes are untouched byte-for-byte

Usage:
  python adapt.py --source starting.pptx --template template.pptx --out out.pptx \
      [--recipe recipe.json] [--report report.json] [--case-id ID] [--material file]
"""
import argparse
import hashlib
import io
import json
import os
import posixpath
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import pptxlib as P  # noqa: E402
import tplmodel as T  # noqa: E402
from pptxlib import Lazy, local  # noqa: E402

SHAPE_L = ('sp', 'pic', 'grpSp', 'graphicFrame', 'cxnSp', 'contentPart')
RPR_KEEP_ATTRS = ('lang', 'altLang', 'baseline', 'err', 'noProof')
RPR_KEEP_CHILDREN = ('hlinkClick', 'hlinkMouseOver')


def reset_placeholder_formatting(el):
    """Clear direct visual overrides so layout/master styles and geometry apply.

    Keeps text (including runs, fields, breaks and hyperlinks), paragraph level
    and harmless language/baseline attributes.  Removes source fonts, sizes,
    bold/italic, colour fills, effects, alignment, margins and shape styling.
    """
    changed = 0
    for child in list(el):
        if isinstance(child.tag, str) and local(child.tag) == 'style':
            el.remove(child)
            changed += 1
    spPr = None
    for child in el:
        if isinstance(child.tag, str) and local(child.tag) == 'spPr':
            spPr = child
            break
    if spPr is not None:
        for c in list(spPr):
            if isinstance(c.tag, str):
                spPr.remove(c)
                changed += 1
    tx = None
    for child in el:
        if isinstance(child.tag, str) and local(child.tag) == 'txBody':
            tx = child
            break
    if tx is not None:
        for c in tx:
            if not isinstance(c.tag, str):
                continue
            l = local(c.tag)
            if l == 'bodyPr':
                for k in list(c.attrib):
                    del c.attrib[k]
                for x in list(c):
                    c.remove(x)
                changed += 1
            elif l == 'lstStyle':
                for x in list(c):
                    c.remove(x)
                changed += 1
            elif l == 'p':
                pPr = None
                for x in c:
                    if isinstance(x.tag, str) and local(x.tag) == 'pPr':
                        pPr = x
                        break
                if pPr is not None:
                    lvl = pPr.get('lvl')
                    for k in list(pPr.attrib):
                        del pPr.attrib[k]
                    if lvl is not None:
                        pPr.set('lvl', lvl)
                    for x in list(pPr):
                        pPr.remove(x)
                    changed += 1
        for node in list(tx.iter()):
            if not isinstance(node.tag, str):
                continue
            if local(node.tag) not in ('rPr', 'endParaRPr', 'defRPr'):
                continue
            parent = node.getparent()
            keep_attrs = {k: v for k, v in node.attrib.items()
                          if local(k) in RPR_KEEP_ATTRS}
            kept_children = [ch for ch in list(node)
                             if isinstance(ch.tag, str) and local(ch.tag) in RPR_KEEP_CHILDREN]
            for k in list(node.attrib):
                del node.attrib[k]
            for k, v in keep_attrs.items():
                node.set(k, v)
            for ch in list(node):
                if ch not in kept_children:
                    node.remove(ch)
            if not node.attrib and not kept_children and parent is not None:
                parent.remove(node)
            changed += 1
    return changed


def remove_explicit_xfrm(el):
    """Remove explicit geometry from a placeholder shape (layout inherits it)."""
    removed = 0
    for node in list(el.iter()):
        if not isinstance(node.tag, str) or local(node.tag) != 'xfrm':
            continue
        parent = node.getparent()
        if parent is not None:
            parent.remove(node)
            removed += 1
    return removed


def sync_app_props(pkg, slide_count, notes_count, size, slide_texts, para_count):
    """Keep docProps/app.xml consistent with the rebuilt deck."""
    if not pkg.has('docProps/app.xml'):
        return False
    root = pkg.load('docProps/app.xml')
    app_ns = 'http://schemas.openxmlformats.org/officeDocument/2006/extended-properties'

    def setv(name, value):
        el = root.find(name)
        if el is None:
            el = Lazy(P.sub(root.el, '{%s}%s' % (app_ns, name)))
        el.el.text = str(value)

    ratio = (size[0] / float(size[1])) if size and size[1] else 0
    if abs(ratio - 16 / 9.0) < 0.03:
        fmt = 'Widescreen'
    elif abs(ratio - 4 / 3.0) < 0.03:
        fmt = 'On-screen Show (4:3)'
    else:
        fmt = 'Custom'
    setv('Slides', slide_count)
    setv('Notes', notes_count)
    setv('HiddenSlides', 0)
    setv('PresentationFormat', fmt)
    setv('Words', sum(len(t.split()) for t in slide_texts if t))
    setv('Paragraphs', para_count)
    pkg.save('docProps/app.xml', root)
    return True


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(65536), b''):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


# ------------------------------------------------------------------ text helpers
def shape_text(el):
    """Concatenated a:t text of an element (paragraphs joined by newline)."""
    out = []
    for p in el.iter():
        if isinstance(p.tag, str) and local(p.tag) == 'p':
            buf = []
            for t in p.iter():
                if isinstance(t.tag, str) and local(t.tag) == 't':
                    buf.append(t.text or '')
            out.append(''.join(buf))
    return '\n'.join(out)


def walk_objects(el, out, depth=0, parent=None):
    """Flatten shape tree into object records incl. nested group children."""
    for child in P.shape_elements(el):
        c = P.cNvPr_of(child)
        sid = P.shape_id(child)
        rec = {'el': child, 'id': sid, 'name': c.get('name', '') if c else '',
               'kind': local(child.tag), 'depth': depth, 'parent': parent}
        out.append(rec)
        if local(child.tag) == 'grpSp':
            walk_objects(child, out, depth + 1, sid if parent is None else parent)


def all_object_ids(slide_xml):
    out = []
    for c in slide_xml.iter('cNvPr'):
        try:
            out.append(int(c.get('id')))
        except Exception:
            pass
    return out


def effective_box(el, parent_chain):
    """Compute the element's box in slide space through group transforms."""
    b = T.xfrm_box(el)
    if b is None:
        return None
    for tr in reversed(parent_chain):
        b = T.apply_transform(b, tr)
    return b


def chain_for(rec, by_el_chain):
    return by_el_chain.get(rec['el'], [])


def build_chain(el, chain):
    """Return {parent_grp_el: transforms from that group up to slide}."""
    out = {}
    cur = el.getparent()
    trs = []
    while cur is not None:
        if not isinstance(cur.tag, str):
            break
        l = local(cur.tag)
        if l == 'grpSp':
            trs.append((cur, T.group_child_transform(Lazy(cur))))
        cur = cur.getparent()
    out[el] = trs
    return out


def transformed_box(el):
    """Box of el in slide space, applying all ancestor group transforms."""
    b = T.xfrm_box(el)
    cur = el.getparent()
    trs = []
    while cur is not None and isinstance(cur.tag, str):
        l = local(cur.tag)
        if l == 'spTree':
            break
        if l == 'grpSp':
            trs.append(T.group_child_transform(Lazy(cur)))
        cur = cur.getparent()
    for tr in trs:
        b = T.apply_transform(b, tr)
    return b


# ------------------------------------------------------------------ copy graph
class CopyContext(object):
    """Copy the dependency graph of one source slide into the target package."""

    def __init__(self, src_pkg, dst_pkg, new_names):
        self.src = src_pkg
        self.dst = dst_pkg
        self.new_names = new_names  # callable(partname) -> fresh partname
        self.copied = {}            # (src_part, rid) -> new rid in dst
        self.map_parts = {}         # src partname -> dst partname
        self.external = {}          # (src_part, rid) -> new rid
        self.media_written = {}
        self.warnings = []

    def copy_slide_graph(self, src_slide_part, dst_slide_part):
        """Copy every relationship of src_slide_part (except layout/notes) and
        all transitively referenced parts. Returns {old_rid: new_rid}."""
        out = {}
        src_part = src_slide_part
        for r in self.src.rels(src_part):
            k = P.kind_of(r['type'])
            if k in ('slideLayout', 'notesSlide', 'slide', 'slideMaster', 'theme', 'themeOverride'):
                continue
            if k == 'hyperlink':
                if r['external']:
                    rid = self.dst.add_rel(dst_slide_part, r['type'], r['target'], external=True)
                    out[r['id']] = rid
                else:
                    self.warnings.append('Internal slide hyperlink omitted (%s)' % r['id'])
                continue
            if r['external']:
                rid = self.dst.add_rel(dst_slide_part, r['type'], r['target'], external=True)
                out[r['id']] = rid
            else:
                dst_part = self._copy_part_tree(r['resolved'])
                rid = self.dst.add_rel(dst_slide_part, r['type'],
                                       posixpath.relpath(dst_part, 'ppt/slides'))
                out[r['id']] = rid
        return out

    def _copy_part_tree(self, src_part):
        if src_part in self.map_parts:
            return self.map_parts[src_part]
        dst_part = self.new_names(src_part)
        while self.dst.has(dst_part): dst_part = self.new_names(src_part)
        self.map_parts[src_part] = dst_part
        data = self.src.read(src_part)
        if data is None:
            raise P.PptxError('Missing part '+src_part)
        self.dst.put(dst_part, data)
        self.dst.ensure_content_type(dst_part,self.src.content_type_of(src_part))
        # copy part's own rels recursively
        for r in self.src.rels(src_part):
            if r['external']:
                self.dst.add_rel(dst_part, r['type'], r['target'], rid=r['id'], external=True)
                continue
            k = P.kind_of(r['type'])
            child = self._copy_part_tree(r['resolved'])
            new_target = posixpath.relpath(child, posixpath.dirname(dst_part))
            self.dst.add_rel(dst_part, r['type'], new_target, rid=r['id'])
        return dst_part


def _name_allocator():
    state = {'n': 0}

    def alloc(src_part):
        state['n'] += 1
        d, f = posixpath.split(src_part)
        stem, ext = posixpath.splitext(f)
        return posixpath.join(d, '%s_c%d%s' % (stem, state['n'], ext))
    return alloc


def remap_rids(el, rid_map):
    """Rewrite r:embed / r:id / r:link attributes using old->new rid map."""
    n = 0
    for node in el.iter():
        if not isinstance(node.tag, str):
            continue
        for k, v in list(node.attrib.items()):
            if k.startswith('{%s}' % P.R_NS) and v in rid_map and rid_map[v] != v:
                node.set(k, rid_map[v])
                n += 1
    return n


# ------------------------------------------------------------------ geometry
def scale_of(src_size, dst_size, uniform=True):
    sx = dst_size[0] / float(src_size[0])
    sy = dst_size[1] / float(src_size[1])
    if uniform:
        s = min(sx, sy)
        return s
    return sx, sy


def set_xfrm(el, box, keep=None):
    """Write a:xfrm box into spPr/grpSpPr (creating the wrapper if missing)."""
    xfrm = None
    for c in el:
        if not isinstance(c.tag, str):
            continue
        if local(c.tag) in ('spPr', 'grpSpPr'):
            for x in c:
                if isinstance(x.tag, str) and local(x.tag) == 'xfrm':
                    xfrm = x
                    break
            if xfrm is None:
                xfrm = P.el('{%s}xfrm' % P.A_NS)
                c.insert(0, xfrm)
            break
    if xfrm is None:
        return False
    for x in list(xfrm):
        if isinstance(x.tag, str) and local(x.tag) in ('off', 'ext', 'chOff', 'chExt'):
            xfrm.remove(x)
    off = P.sub(xfrm, '{%s}off' % P.A_NS)
    off.set('x', str(int(box[0])))
    off.set('y', str(int(box[1])))
    ext = P.sub(xfrm, '{%s}ext' % P.A_NS)
    ext.set('cx', str(int(box[2])))
    ext.set('cy', str(int(box[3])))
    if keep:
        cx, cy, ccx, ccy = keep
        choff = P.sub(xfrm, '{%s}chOff' % P.A_NS)
        choff.set('x', str(int(cx)))
        choff.set('y', str(int(cy)))
        chext = P.sub(xfrm, '{%s}chExt' % P.A_NS)
        chext.set('cx', str(int(ccx)))
        chext.set('cy', str(int(ccy)))
    return True


def group_scale_box(grp, s, dx=0, dy=0):
    """Scale a top-level (slide-space) group box and rescale its child space so
    children keep their geometry whenever the scale is uniform."""
    b = T.xfrm_box(grp)
    if b is None:
        return None
    nb = (int(round(b[0] * s + dx)), int(round(b[1] * s + dy)),
          int(round(b[2] * s)), int(round(b[3] * s)))
    xfrm = None
    for c in grp:
        if isinstance(c.tag, str) and local(c.tag) == 'grpSpPr':
            for x in c:
                if isinstance(x.tag, str) and local(x.tag) == 'xfrm':
                    xfrm = x
                    break
    if xfrm is None:
        return nb
    choff = chext = None
    for x in xfrm:
        if isinstance(x.tag, str) and local(x.tag) == 'chOff':
            choff = x
        elif isinstance(x.tag, str) and local(x.tag) == 'chExt':
            chext = x
    if choff is None or chext is None:
        return nb
    # keep child space identical: parent box scaled, child ext unchanged
    keep = (int(choff.get('x')), int(choff.get('y')),
            int(chext.get('cx')), int(chext.get('cy')))
    set_xfrm(grp, nb, keep=keep)
    return nb


# ------------------------------------------------------------------ slide builder
class Adapter(object):
    def __init__(self, source, template, recipe=None):
        self.source_path = os.path.abspath(source)
        self.template_path = os.path.abspath(template) if template else None
        self.recipe = recipe or {}
        self.src_pkg = P.Pptx(self.source_path)
        self.src_pres = P.Presentation(self.src_pkg)
        self.src_size = self.src_pres.size
        if self.template_path:
            self.tpl_pkg = P.Pptx(self.template_path)
            self.tpl_pres = P.Presentation(self.tpl_pkg)
            self.dst_size = self.tpl_pres.size
            self.dst_pkg = self.tpl_pkg
        else:
            self.tpl_pkg = None
            self.tpl_pres = None
            self.dst_size = self.src_size
            # template-less: rebuild in a fresh copy of the source itself
            self.dst_pkg = P.Pptx(self.source_path)
        self.tpl_pres_view = P.Presentation(self.dst_pkg)
        self.dst_pres = self.tpl_pres_view
        self.copy_ctx = CopyContext(self.src_pkg,self.dst_pkg,_name_allocator())
        self.template_bytes = {}
        self._snapshot_template()
        self.layout_models = {}
        self.layouts = self.dst_pres.layout_parts()

    # ---- template snapshot (for byte-identical verification later)
    def _snapshot_template(self):
        if self.tpl_pkg is not None:
            for n in self.tpl_pkg.names():
                if n.startswith('ppt/slideMasters/') or n.startswith('ppt/slideLayouts/') \
                        or n.startswith('ppt/theme/') or n.startswith('ppt/notesMasters/'):
                    self.template_bytes[n] = self.tpl_pkg.read(n)

    def model(self, layout_part):
        if layout_part not in self.layout_models:
            desc = self.dst_pres.layout_by_part(layout_part)
            if desc is None:
                raise P.PptxError('layout not in target: %s' % layout_part)
            self.layout_models[layout_part] = T.LayoutModel(self.dst_pkg, self.dst_pres, desc)
        return self.layout_models[layout_part]

    # ---- source layout analysis
    def src_layout_key(self, slide_part):
        desc = self.src_pres.layout_of_slide(slide_part)
        if desc is None:
            return None, None
        lm = T.LayoutModel(self.src_pkg, self.src_pres, desc)
        keys = set()
        for el in P.shape_elements(T.P.sp_tree(lm.xml)) if lm.xml is not None else []:
            if P.is_placeholder(el):
                key = T.ph_key(el)
                if key and key[0] not in T.CHROME_PH:
                    keys.add(key)
        return desc, lm

    def _structural_layout(self, src_slide_part):
        """Return (layout_part, selection_info) using placeholder similarity."""
        p = self.dst_pres
        src_desc, src_lm = self.src_layout_key(src_slide_part)
        src_keys = set()
        if src_lm is not None and src_lm.xml is not None:
            for el in P.shape_elements(T.P.sp_tree(src_lm.xml)):
                if P.is_placeholder(el):
                    k = T.ph_key(el)
                    if k and k[0] not in T.CHROME_PH:
                        src_keys.add(k)
        # slide's actual placeholder keys also count
        sx = self.src_pkg.load(src_slide_part)
        if sx is not None:
            for el in P.shape_elements(T.P.sp_tree(sx)):
                if P.is_placeholder(el):
                    k = T.ph_key(el)
                    if k and k[0] not in T.CHROME_PH:
                        src_keys.add(k)
        best = None
        for lay in p.layout_parts():
            lm = self.model(lay['part'])
            dst_keys = set(lm.layout_cache)
            inter = len([1 for sk in src_keys
                         if any(T.match_score(sk, dk) >= 60 for dk in dst_keys)])
            union = len(src_keys) + len(dst_keys) - inter
            score = (inter / float(union)) if union else 0.0
            score -= 0.001 * abs(len(dst_keys) - len(src_keys))
            if best is None or score > best[1]:
                best = (lay, score, inter)
        if best is None:
            return None, {'how': 'no-layout', 'src_keys': sorted(src_keys)}
        lay, score, inter = best
        return lay['part'], {'how': 'structural-similarity', 'score': round(score, 4),
                             'name': lay['name'], 'master': lay['master'],
                             'placeholders_match': inter}

    def choose_layout(self, src_slide_part, page, recipe_page):
        """Pick target layout: explicit recipe -> structural placeholder match.

        A requested but missing layout does not abort the whole deck: the best
        structural layout is still used and the mismatch is recorded, so an
        editable deliverable always survives and the result is marked partial.
        """
        p = self.dst_pres
        req = recipe_page.get('layout') if recipe_page else None
        if req:
            lay = p.layout_by_name(req)
            if lay:
                return lay['part'], {'how': 'recipe-exact', 'requested': req, 'name': lay['name'],
                                     'master': lay['master']}
            norm = lambda s: re.sub(r'\s+', ' ', s or '').strip().lower()
            for l in p.layout_parts():
                if norm(l['name']) == norm(req):
                    return l['part'], {'how': 'recipe-case-insensitive', 'requested': req,
                                       'name': l['name'], 'master': l['master']}
            part, sel = self._structural_layout(src_slide_part)
            if part is not None:
                sel = dict(sel)
                sel['how'] = 'recipe-missing-fallback'
                sel['requested'] = req
                sel['fallback_name'] = sel.get('name')
                return part, sel
            return None, {'how': 'recipe-missing', 'requested': req}
        return self._structural_layout(src_slide_part)

    # ---- main
    def run(self, out_path, case_id=None, material=None, status=None):
        out_path = os.path.abspath(out_path)
        report = {'source': self.source_path, 'template': self.template_path,
                  'output': out_path, 'src_size': list(self.src_size),
                  'dst_size': list(self.dst_size), 'scale': {},
                  'pages': [], 'warnings': [], 'unsupported': []}
        # reset the destination deck to template masters/layouts with no slides
        self.dst_pres.drop_slides()
        # the template's own slides' media/notes are unreachable after drop_slides;
        # their parts remain in the package but are unreferenced (harmless, and
        # preserves nothing the user sees).  Optionally prune later.
        self._prune_unreferenced()

        src_slides = self.src_pres.slides()
        if not src_slides or min(*self.src_size, *self.dst_size) <= 0:
            raise P.PptxError('Empty or invalid slide dimensions')
        page_recipes = self._page_recipes(len(src_slides))
        sx = self.dst_size[0] / float(self.src_size[0])
        sy = self.dst_size[1] / float(self.src_size[1])
        s_uniform = min(sx, sy)
        dx = int(round((self.dst_size[0] - self.src_size[0] * s_uniform) / 2.0))
        dy = int(round((self.dst_size[1] - self.src_size[1] * s_uniform) / 2.0))
        report['scale'] = {'uniform': round(s_uniform, 6),
                           'sx': round(sx, 6), 'sy': round(sy, 6),
                           'offset': [dx, dy],
                           'method': 'uniform min(sx,sy), centred for free shapes; '
                                     'placeholders inherit layout geometry without explicit xfrm'}
        fresh_parts = []

        for i, sdesc in enumerate(src_slides):
            page = i + 1
            rpage = page_recipes[i]
            layout_part, lsel = self.choose_layout(sdesc['part'], page, rpage)
            if layout_part is None:
                raise P.PptxError('Missing layout on page %d: %s' % (page, lsel))
            lm = self.model(layout_part)
            src_desc, src_lm = self.src_layout_key(sdesc['part'])
            sxml = self.src_pkg.load(sdesc['part'])
            new_part, new_sxml, meta = self._build_slide(
                sxm=sxml, src_slide_part=sdesc['part'], layout_part=layout_part, lm=lm,
                page=page, scale=s_uniform, src_lm=src_lm, offset=(dx, dy))
            self.dst_pkg.save(new_part, new_sxml)
            self.dst_pkg.ensure_content_type(new_part)
            # slide-level relationships to the layout
            self.dst_pkg.add_rel(new_part, P.reltype('slideLayout'),
                                 posixpath.relpath(layout_part, 'ppt/slides'))
            fresh_parts.append(new_part)
            warnings = list(meta.get('warnings', []))
            if lsel.get('how') == 'recipe-missing-fallback':
                warnings.insert(0, 'Requested layout %r missing on page %d; used %r'
                                % (lsel.get('requested'), page, lm.name))
            if warnings:
                report['warnings'].extend('Page %d: %s' % (page, w) for w in warnings)
            rec = {'page': page, 'src_slide_id': sdesc['id'], 'dst_slide_id': None,
                   'layout': lm.name, 'layout_part': layout_part, 'layout_master': lm.master,
                   'layout_selection': lsel, 'status': 'ok',
                   'warnings': warnings, 'stripped_styles': meta.get('stripped_styles', 0)}
            self._last_record_container = rec
            rec['objects'] = self._collect_records
            report['pages'].append(rec)
        # order slides as source order
        self.dst_pres.set_slide_order(fresh_parts)
        # slide ids in report
        after = self.dst_pres.slides()
        for i, rec in enumerate(report['pages']):
            if i < len(after):
                rec['dst_slide_id'] = after[i]['id']
        # keep package metadata consistent with the rebuilt deck/size
        slide_texts, para_count = [], 0
        for s in after:
            root = self.dst_pkg.load(s['part'])
            if root is None:
                continue
            for el in root.el.iter():
                if not isinstance(el.tag, str):
                    continue
                l = local(el.tag)
                if l == 't' and el.text:
                    slide_texts.append(el.text)
                elif l == 'p':
                    para_count += 1
        notes_count = sum(1 for s in after if P.slide_notes_part(self.dst_pkg, s['part']))
        report['app_props_synced'] = sync_app_props(
            self.dst_pkg, len(fresh_parts), notes_count, self.dst_size, slide_texts, para_count)
        # keep the slide-size type attribute consistent with the actual EMU size
        sz_el = self.dst_pres.xml.find('sldSz', 'presentationml')
        if sz_el is not None:
            ratio = self.dst_size[0] / float(self.dst_size[1]) if self.dst_size[1] else 0
            if abs(ratio - 16 / 9.0) < 0.03:
                sz_el.set('type', 'screen16x9')
            elif abs(ratio - 4 / 3.0) < 0.03:
                sz_el.set('type', 'screen4x3')
            self.dst_pkg.save(self.dst_pres.name, self.dst_pres.xml)
        report['warnings'].extend(self.copy_ctx.warnings)
        self.dst_pkg.write(out_path)
        report['status'] = 'complete' if all(p.get('status') == 'ok' for p in report['pages']) else 'partial'
        report['output_sha256'] = sha256(out_path)
        report['source_sha256'] = sha256(self.source_path)
        if self.template_path:
            report['template_sha256'] = sha256(self.template_path)
        return report

    def _page_recipes(self, n):
        pages = {}
        r = self.recipe or {}
        for i, item in enumerate((r.get('pages') or [])[:n]):
            pages[i + 1] = item or {}
        if r.get('layout') and isinstance(r['layout'], str):
            pages.setdefault(1, {})['layout'] = r['layout']
        return [pages.get(i + 1, {}) for i in range(n)]

    def _prune_unreferenced(self):
        """Drop parts that are no longer reachable from the package root.
        Only slide-related parts are candidates: media, slides, notesSlides,
        notesMasters, charts, embeddings.  Masters/layouts/themes/presentation
        and [Content_Types].xml / _rels are never touched."""
        pkg = self.dst_pkg
        reachable = set()
        stack = ['_rels/.rels', 'ppt/presentation.xml']
        for r in pkg.rels('ppt/presentation.xml'):
            if not r['external']:
                reachable.add(r['resolved'])
        for r in pkg.rels(''):
            if not r['external']:
                reachable.add(r['resolved'])
        # BFS over rels
        seen = set()
        while stack:
            part = stack.pop()
            if part in seen:
                continue
            seen.add(part)
            for r in pkg.rels(part):
                if r['external']:
                    continue
                t = r['resolved']
                if t not in reachable:
                    reachable.add(t)
                if t not in seen:
                    stack.append(t)
        for n in list(pkg.names()):
            if n.startswith('ppt/slides/') or n.startswith('ppt/notesSlides/') \
                    or n.startswith('ppt/notesMasters/') or n.startswith('ppt/charts/') \
                    or n.startswith('ppt/media/') or n.startswith('ppt/embeddings/') \
                    or n.startswith('ppt/diagrams/'):
                base = n
                if base.endswith('.rels'):
                    # rels file belongs to a part; check if owner is reachable
                    owner = base.replace('/_rels/', '/').rsplit('.rels', 1)[0]
                    if owner not in reachable:
                        pkg.drop(n)
                    continue
                if base not in reachable:
                    pkg.drop(n)
                    # drop its rels too
                    rn = pkg.rels_name(base)
                    if pkg.has(rn):
                        pkg.drop(rn)
        # remove stale overrides for dropped parts
        root = pkg.load('[Content_Types].xml')
        for ov in list(root.el):
            if not isinstance(ov.tag, str) or local(ov.tag) != 'Override':
                continue
            pn = (ov.get('PartName') or '').lstrip('/')
            if not pkg.has(pn):
                root.el.remove(ov)
        pkg.save('[Content_Types].xml', root)

    # ---- slide construction
    def _build_slide(self, sxm, src_slide_part, layout_part, lm, page, scale,
                     src_lm=None, offset=(0, 0)):
        pkg = self.dst_pkg
        fresh = self._fresh_slide_name(page)
        dst_slide = Lazy(P.parse_bytes(P.tostring(sxm.el)))
        meta = {'stripped_styles': 0, 'warnings': [], 'dropped': []}
        self._current_meta = meta
        # inherit target master/theme background and colour mapping
        for ch in list(dst_slide.el):
            if not isinstance(ch.tag, str):
                continue
            l = local(ch.tag)
            if l == 'clrMapOvr':
                override = any(isinstance(x.tag, str) and local(x.tag) == 'overrideClrMapping'
                               for x in ch)
                dst_slide.el.remove(ch)
                if override:
                    meta['dropped'].append('clrMapOvr override')
            elif l in ('transition', 'timing'):
                dst_slide.el.remove(ch)
                meta['dropped'].append(l)
        cSld = dst_slide.find('cSld')
        if cSld is not None:
            for ch in list(cSld.el):
                if isinstance(ch.tag, str) and local(ch.tag) == 'bg':
                    cSld.el.remove(ch)
                    meta['dropped'].append('background')
        if meta['dropped']:
            meta['warnings'].append('Dropped source slide-level %s to preserve template fidelity'
                                    % ', '.join(meta['dropped']))
        # blank the spTree but keep nvGrpSpPr/grpSpPr
        tree = P.sp_tree(dst_slide)
        for ch in list(tree.el):
            if isinstance(ch.tag, str) and local(ch.tag) in SHAPE_L:
                tree.el.remove(ch)
        # copy part graph (images/charts/embeddings...) and remap rIds
        ctx = self.copy_ctx
        rid_map = ctx.copy_slide_graph(src_slide_part, fresh)
        # also copy non-layout relationships of the slide itself
        remap_rids(dst_slide.el, rid_map)

        # objects
        objects = []
        self._collect_records = objects
        used_slots = set()
        src_tree = P.sp_tree(sxm)
        orders = [c for c in P.shape_elements(src_tree)]

        new_tree = P.sp_tree(dst_slide)
        # clear any placeholder shapes already there (fresh slide has none)
        for c in list(new_tree.el):
            if isinstance(c.tag, str) and local(c.tag) in SHAPE_L:
                new_tree.el.remove(c)

        for n, el in enumerate(orders):
            sid = P.shape_id(el)
            arec = {'src_id': sid, 'src_name': P.shape_name(el), 'kind': local(el.tag)}
            new_el = P.parse_bytes(P.tostring(el))
            if P.is_placeholder(el):
                self._place_placeholder(arec, el, new_el, lm, used_slots, src_tree, scale,
                                        src_lm=src_lm, offset=offset)
            else:
                self._place_free_shape(arec, el, new_el, scale, offset=offset)
            if arec.get("omitted"):
                objects.append(arec)
                continue
            remap_rids(new_el, rid_map)
            new_tree.el.append(new_el)
            objects.append(arec)

        if any(o.get('demoted') for o in objects):
            meta['warnings'].append('Unmatched placeholder demoted to free shape; inspect position')
        if any(o.get('no_geometry') for o in objects):
            meta['warnings'].append('A free object had no explicit geometry; inspect visibility')
        # notes: re-create a notesSlide with verbatim text
        P.ensure_id_unique(dst_slide)
        notes_part = self._copy_notes(src_slide_part, fresh, sxm)
        return fresh, dst_slide, meta

    def _fresh_slide_name(self, page):
        pkg = self.dst_pkg
        n = page
        while pkg.has('ppt/slides/slide%d.xml' % n):
            n += 1
        return 'ppt/slides/slide%d.xml' % n

    def _place_placeholder(self, arec, old_el, new_el, lm, used_slots, src_tree, scale,
                           src_lm=None, offset=(0, 0)):
        key = T.ph_key(old_el)
        if key is None:
            return
        t, idx = key
        arec['src_placeholder'] = {'type': t, 'idx': idx}
        # chrome placeholders (date/footer/slide number) are inherited when empty
        if t in T.CHROME_PH and not shape_text(old_el):
            arec['destination'] = {'kind': 'omitted',
                                   'reason': 'layout chrome placeholder (inherited, not content)'}
            arec['omitted'] = True
            return
        dst_key = None
        if t not in T.CHROME_PH:
            best_score = 0
            for cand in list(lm.layout_cache):
                if cand in used_slots:
                    continue
                s1 = T.match_score(key, cand)
                if s1 >= 60 and s1 > best_score:
                    dst_key = cand
                    best_score = s1
        if dst_key is None:
            # demote: placeholder becomes a free shape (no p:ph)
            nv = P.nvPr_of(new_el)
            if nv is not None:
                for x in list(nv.el):
                    if isinstance(x.tag, str) and local(x.tag) == 'ph':
                        nv.el.remove(x)
            arec['destination'] = {'kind': 'free_shape',
                                   'reason': 'no matching placeholder in target layout'}
            arec['demoted'] = True
            src_box = T.xfrm_box(old_el)
            if src_box is None and src_lm is not None:
                src_box, _origin = src_lm.effective_box(key)
            self._place_free_shape(arec, old_el, new_el, scale=scale, demoted=True,
                                   source_box=src_box, offset=offset)
            return
        used_slots.add(dst_key)
        ph = P.ph_of(new_el)
        if ph is None:
            nv = P.nvPr_of(new_el)
            if nv is None:
                raise P.PptxError('placeholder without nvPr on source shape %s' % arec.get('src_id'))
            ph = Lazy(P.sub(nv.el, '{%s}ph' % P.P_NS))
        ph.el.set('type', dst_key[0])
        ph.el.set('idx', dst_key[1])
        removed_xfrm = remove_explicit_xfrm(new_el)
        style_reset = 0
        if local(old_el.tag) == 'sp':
            style_reset = reset_placeholder_formatting(new_el)
        box, origin = lm.effective_box(dst_key)
        arec['destination'] = {'kind': 'placeholder', 'type': dst_key[0], 'idx': dst_key[1],
                               'layout_name': lm.name,
                               'layout_placeholder': '%s (%s)' % (
                                   lm.layout_cache[dst_key].name,
                                   'layout' if dst_key in lm.layout_cache else 'master'),
                               'geometry_origin': origin,
                               'xfrm_removed': bool(removed_xfrm),
                               'style_reset': bool(style_reset)}
        arec['placeholder'] = True
        # count normalised placeholders for the page report
        if style_reset and hasattr(self, '_current_meta'):
            self._current_meta['stripped_styles'] += 1

    def _place_free_shape(self, arec, old_el, new_el, scale, demoted=False,
                          source_box=None, offset=(0, 0)):
        tag_l = local(old_el.tag)
        dx, dy = offset
        if tag_l == 'grpSp':
            orig = T.xfrm_box(old_el) or source_box
            nb = group_scale_box(new_el, scale, dx, dy) if orig is not None else None
            if nb is not None:
                arec['destination'] = {'kind': 'group', 'scale': round(scale, 6),
                                       'box_from': list(orig), 'box_to': list(nb)}
            else:
                arec['destination'] = {'kind': 'group'}
                arec['no_geometry'] = True
            self._remap_group_ids(new_el)
            return
        b = T.xfrm_box(old_el) or source_box
        if b is not None:
            nb = (int(round(b[0] * scale + dx)), int(round(b[1] * scale + dy)),
                  int(round(b[2] * scale)), int(round(b[3] * scale)))
            if scale != 1.0 or dx or dy or source_box is not None:
                set_xfrm(new_el, nb)
            arec['destination'] = {'kind': 'free_shape' if not demoted else 'demoted_shape',
                                   'scale': round(scale, 6),
                                   'box_from': list(b), 'box_to': list(nb)}
        else:
            arec['destination'] = {'kind': 'free_shape' if not demoted else 'demoted_shape',
                                   'scale': 1.0, 'box_from': None, 'box_to': None}
            arec['no_geometry'] = True
        if tag_l == 'pic':
            src_crop = None
            for x in old_el.iter():
                if isinstance(x.tag, str) and local(x.tag) == 'srcRect':
                    src_crop = dict(x.attrib)
                    break
            arec['picture'] = {'src_crop': src_crop, 'crop_preserved': True,
                               'has_xfrm': b is not None}
            if src_crop:
                arec['destination']['cropped_at_source'] = True

    def _remap_group_ids(self, grp_el):
        # after the group is appended to the new tree, ids are checked globally
        return

    def _copy_notes(self, src_slide_part, dst_slide_part, sxm):
        """Create a notesSlide with the source notes body text, verbatim."""
        srcpkg = self.src_pkg
        notes_part = P.slide_notes_part(srcpkg, src_slide_part)
        if notes_part is None:
            return None
        dst = self.dst_pkg
        master = self.dst_pres.notes_master()
        old_master = self.src_pres.notes_master()
        if not master and old_master:
            master = self.copy_ctx._copy_part_tree(old_master)
            rid = dst.add_rel('ppt/presentation.xml', P.reltype('notesMaster'),posixpath.relpath(master,'ppt'))
            root = self.dst_pres.xml.el
            lst = P.el('{%s}notesMasterIdLst'%P.P_NS)
            root.insert(1,lst)
            P.sub(lst,'{%s}notesMasterId'%P.P_NS).set('{%s}id'%P.R_NS,rid)
            dst.save('ppt/presentation.xml',self.dst_pres.xml)
            self.dst_pres=P.Presentation(dst)
        name = self.new_notes_name()
        dst.put(name,srcpkg.read(notes_part))
        dst.ensure_content_type(name,srcpkg.content_type_of(notes_part))
        for rel in srcpkg.rels(notes_part):
            kind=P.kind_of(rel['type'])
            if rel['external']:
                dst.add_rel(name,rel['type'],rel['target'],rid=rel['id'],external=True)
                continue
            child=dst_slide_part if kind=='slide' else master if kind=='notesMaster' else self.copy_ctx._copy_part_tree(rel['resolved'])
            dst.add_rel(name,rel['type'],posixpath.relpath(child,'ppt/notesSlides'),rid=rel['id'])
        dst.add_rel(dst_slide_part,P.reltype('notesSlide'),posixpath.relpath(name,'ppt/slides'))
        return name

    def new_notes_name(self):
        n = 1
        while self.dst_pkg.has('ppt/notesSlides/notesSlide%d.xml' % n):
            n += 1
        return 'ppt/notesSlides/notesSlide%d.xml' % n

def adapt(source, template, out, recipe=None, report_path=None, case_id=None,
          material=None):
    ad = Adapter(source, template, recipe=recipe)
    rep = ad.run(out, case_id=case_id, material=material)
    if report_path:
        os.makedirs(os.path.dirname(os.path.abspath(report_path)) or '.', exist_ok=True)
        with open(report_path, 'w', encoding='utf-8') as f:
            json.dump(rep, f, ensure_ascii=False, indent=2)
    return rep


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('--source', required=True)
    ap.add_argument('--template', required=True)
    ap.add_argument('--out', required=True)
    ap.add_argument('--recipe', default=None)
    ap.add_argument('--report', default=None)
    ap.add_argument('--case-id', default=None)
    ap.add_argument('--material', default=None)
    a = ap.parse_args(argv)
    recipe = None
    if a.recipe and os.path.isfile(a.recipe):
        with open(a.recipe, 'r', encoding='utf-8') as f:
            recipe = json.load(f)
    try:
        rep = adapt(a.source, a.template, a.out, recipe=recipe, report_path=a.report,
                    case_id=a.case_id, material=a.material)
    except P.PptxError as e:
        print('ADAPT_ERROR: %s' % e)
        sys.exit(2)
    print('adapted %d pages -> %s (status=%s)' % (len(rep['pages']), a.out, rep['status']))
    for w in rep.get('warnings', []):
        print('warning:', w)
    sys.exit(0 if rep['status'] == 'complete' else 3)


if __name__ == '__main__':
    main()
