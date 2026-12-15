# -*- coding: utf-8 -*-
"""Template model: layouts/masters/placeholders, effective geometry, theme lookup."""
import posixpath
import re

import pptxlib as P
from pptxlib import Lazy, local

EMU_PER_INCH = 914400

# placeholder types that are inherited chrome, never content
CHROME_PH = ('dt', 'ftr', 'sldNum', 'hdr')

ROLE = {
    'title': 'title', 'ctrTitle': 'ctrTitle', 'subTitle': 'subTitle',
    'body': 'body', 'obj': 'body', 'tbl': 'body', 'chart': 'body', 'dgm': 'body', 'media': 'body',
    'clipArt': 'body', 'pic': 'pic', 'sldImg': 'pic', 'sldTxt': 'body',
}

ALL_MATCH_GROUP = ('title', 'ctrTitle')
BODY_GROUP = ('body', 'obj', 'tbl', 'chart', 'dgm', 'media', 'clipArt', 'sldTxt',
              'sldImg', 'pic')
TITLE_GROUP = ('title', 'ctrTitle')
SUB_GROUP = ('subTitle',)


def ph_key(el):
    """(type, idx) of a shape element, or None."""
    ph = P.ph_of(el)
    if ph is None:
        return None
    t = ph.get('type') or 'obj'
    idx = ph.get('idx')
    if idx is None:
        idx = '0'
    return (t, str(idx))


def ph_type_el(el):
    ph = P.ph_of(el)
    if ph is None:
        return None
    return ph.get('type') or 'obj'


def ph_idx_el(el):
    ph = P.ph_of(el)
    if ph is None:
        return None
    idx = ph.get('idx')
    return str(idx) if idx is not None else '0'


def xfrm_box(shp):
    """(x, y, cx, cy) from spPr/a:xfrm or xfrm, else None."""
    for c in shp:
        if not isinstance(c.tag, str):
            continue
        l = local(c.tag)
        if l in ('spPr', 'grpSpPr', 'xfrm'):
            xf = None
            if l == 'xfrm':
                xf = c
            else:
                for x in c:
                    if isinstance(x.tag, str) and local(x.tag) == 'xfrm':
                        xf = x
                        break
            if xf is None:
                continue
            off = ext = None
            for x in xf:
                if not isinstance(x.tag, str):
                    continue
                if local(x.tag) == 'off':
                    off = x
                elif local(x.tag) == 'ext':
                    ext = x
            if off is not None and ext is not None:
                try:
                    return (int(off.get('x')), int(off.get('y')),
                            int(ext.get('cx')), int(ext.get('cy')))
                except Exception:
                    return None
            return None
    return None


def group_child_transform(grp):
    """Map child coordinate space to parent: returns (ox, oy, sx, sy) with
    parent = ox + sx*child_x, or None when no xfrm."""
    b = xfrm_box(grp)
    xfrm = None
    for c in grp:
        if isinstance(c.tag, str) and local(c.tag) == 'grpSpPr':
            for x in c:
                if isinstance(x.tag, str) and local(x.tag) == 'xfrm':
                    xfrm = x
                    break
    if xfrm is None or b is None:
        return None
    choff = chext = None
    for x in xfrm:
        if not isinstance(x.tag, str):
            continue
        if local(x.tag) == 'chOff':
            choff = x
        elif local(x.tag) == 'chExt':
            chext = x
    if choff is None or chext is None:
        return None
    try:
        cx = int(choff.get('x'))
        cy = int(choff.get('y'))
        ccx = int(chext.get('cx'))
        ccy = int(chext.get('cy'))
    except Exception:
        return None
    sx = (b[2] / float(ccx)) if ccx else 1.0
    sy = (b[3] / float(ccy)) if ccy else 1.0
    ox = b[0] - cx * sx
    oy = b[1] - cy * sy
    return (ox, oy, sx, sy)


def apply_transform(box, tr):
    """Parent-space box of a child box under group transform tuple."""
    if box is None or tr is None:
        return box
    ox, oy, sx, sy = tr
    return (int(round(ox + box[0] * sx)), int(round(oy + box[1] * sy)),
            int(round(box[2] * sx)), int(round(box[3] * sy)))


class PlaceholderSpec(object):
    def __init__(self, el, part, source):
        self.el = el
        self.part = part
        self.source = source  # 'layout' or 'master'
        self.type = ph_type_el(el) or 'obj'
        self.idx = ph_idx_el(el) or '0'
        self.name = P.shape_name(el)
        self.explicit_box = xfrm_box(el)

    def as_dict(self):
        d = {'type': self.type, 'idx': self.idx, 'name': self.name,
             'source': self.source, 'box': list(self.explicit_box) if self.explicit_box else None}
        return d


class LayoutModel(object):
    """Parsed view of one layout + its master + theme."""

    def __init__(self, pkg, pres, layout_desc):
        self.pkg = pkg
        self.pres = pres
        self.part = layout_desc['part']
        self.name = layout_desc['name']
        self.master = layout_desc['master']
        self.xml = pkg.load(self.part)
        self.master_xml = pkg.load(self.master)
        self.layout_cache = {}
        if self.xml is not None:
            t = P.sp_tree(self.xml)
            for el in P.shape_elements(t):
                if P.is_placeholder(el):
                    spec = PlaceholderSpec(el, self.part, 'layout')
                    if spec.type not in CHROME_PH:
                        self.layout_cache[(spec.type, spec.idx)] = spec
        self.master_cache = self._parse_master()
        self.theme = self._theme_info()

    def _parse_master(self):
        out = {}
        if self.master_xml is None:
            return out
        t = P.sp_tree(self.master_xml)
        for el in P.shape_elements(t):
            if P.is_placeholder(el):
                spec = PlaceholderSpec(el, self.master, 'master')
                out[(spec.type, spec.idx)] = spec
        return out

    def content_placeholders(self):
        """Layout placeholders that can receive content (chrome excluded)."""
        return [self.layout_cache[k] for k in self.layout_cache]

    def effective_box(self, ph_tuple):
        """(box, origin) for a (type, idx) placeholder key: layout xfrm, else
        master placeholder of same (type, idx), else master by role."""
        t, idx = ph_tuple
        spec = self.layout_cache.get((t, idx))
        if spec is not None and spec.explicit_box is not None:
            return spec.explicit_box, 'layout_placeholder'
        m = self.master_cache.get((t, idx))
        if m is not None and m.explicit_box is not None:
            return m.explicit_box, 'master_placeholder'
        # layout placeholders often omit xfrm and/or type: inherit from the
        # master placeholder with the same idx, then same role
        for (mt, mi), ms in self.master_cache.items():
            if ms.explicit_box is not None and mi == idx:
                return ms.explicit_box, 'master_placeholder_by_idx'
        for (mt, mi), ms in self.master_cache.items():
            if ms.explicit_box is None:
                continue
            if role_of(mt) == role_of(t) and role_of(t) != 'body':
                return ms.explicit_box, 'master_placeholder_by_role'
        if role_of(t) == 'body':
            for (mt, mi), ms in self.master_cache.items():
                if ms.explicit_box is not None and mt in ('body', 'obj'):
                    return ms.explicit_box, 'master_placeholder_by_role'
        return None, None

    def effective_box_for_shape(self, ph):
        """ph = (type, idx) of the slide-level placeholder to be placed."""
        return self.effective_box(ph)

    # ---- theme
    def _theme_path(self, part):
        for r in self.pkg.rels(part):
            if P.kind_of(r['type']) == 'theme':
                return r['resolved']
        return None

    def _theme_info(self):
        """Return {major_font, minor_font, color_map, scheme_colors}."""
        out = {'major_font': None, 'minor_font': None, 'color_map': {}, 'scheme_colors': {}}
        if self.layout_xml_exists():
            # layout may override theme (rare); else master, else notes master
            pass
        theme_part = self._theme_path(self.master)
        if not theme_part:
            for r in self.pkg.rels('ppt/presentation.xml'):
                if P.kind_of(r['type']) == 'notesMaster':
                    theme_part = self._theme_path(r['resolved'])
        th = self.pkg.load(theme_part) if theme_part else None
        if th is not None:
            ts = th.find('themeElements', 'drawingml')
            if ts is not None:
                fs = ts.find('fontScheme', 'drawingml')
                if fs is not None:
                    mj = fs.find('majorFont', 'drawingml')
                    mn = fs.find('minorFont', 'drawingml')
                    out['major_font'] = _font_of(mj)
                    out['minor_font'] = _font_of(mn)
                cs = ts.find('clrScheme', 'drawingml')
                if cs is not None:
                    for c in cs.el:
                        if not isinstance(c.tag, str):
                            continue
                        lname = local(c.tag)
                        for x in c:
                            if isinstance(x.tag, str) and local(x.tag) in ('srgbClr', 'sysClr'):
                                out['scheme_colors'][lname] = x.get('val') or x.get('lastClr') or ''
                                break
        # color map from master
        if self.master_xml is not None:
            for c in self.master_xml.el:
                if isinstance(c.tag, str) and local(c.tag) == 'clrMap':
                    for k, v in c.attrib.items():
                        out['color_map'][local(k)] = v
                    break
        return out

    def layout_xml_exists(self):
        return self.xml is not None


def _font_of(font_el):
    if font_el is None:
        return None
    for c in font_el:
        if isinstance(c.tag, str) and local(c.tag) in ('latin', 'ea'):
            # prefer latin
            if local(c.tag) == 'latin':
                return c.get('typeface')
    return None


def role_of(t):
    return ROLE.get(t, 'body')


def match_score(src_key, dst_key):
    """Higher is better. src/dst are (type, idx).

    Compatible placeholders inherit geometry from the target layout, so a
    picture/table/chart placeholder may occupy a generic content placeholder
    and title/centred-title types are interchangeable.  Exact type wins, then
    matching index within the same role group.
    """
    st, si = src_key
    dt, di = dst_key
    if st == dt and si == di:
        return 100
    if st == dt:
        return 95
    if st in TITLE_GROUP and dt in TITLE_GROUP:
        return 88 if si == di else 84
    if st in SUB_GROUP and dt in SUB_GROUP:
        return 88 if si == di else 84
    if st in BODY_GROUP and dt in BODY_GROUP:
        score = 72 if si == di else 64
        if st in ('pic', 'sldImg') and dt in ('pic', 'sldImg'):
            score += 12
        elif st in ('tbl', 'chart', 'dgm') and dt in ('tbl', 'chart', 'dgm', 'obj', 'body'):
            score += 6
        return score
    if st in SUB_GROUP and dt in BODY_GROUP:
        return 52
    if st in BODY_GROUP and dt in SUB_GROUP:
        return 46
    return 0


def choose_slot(src_key, layout, used, take_title=True):
    """Pick a free destination placeholder key from `layout` for source key.

    Returns (dst_key, score) or (None, 0)."""
    best = None
    for key in layout.layout_cache:
        if key in used:
            continue
        if take_title and role_of(key[0]) == 'title' and role_of(src_key[0]) != 'title':
            pass
        s = match_score(src_key, key)
        if s == 0:
            continue
        if best is None or s > best[1]:
            best = (key, s)
    return best if best else (None, 0)
