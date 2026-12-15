# -*- coding: utf-8 -*-
"""Low-level OOXML (.pptx zip) helpers. No third-party imports.

Everything works on the package level, so multi-master templates, nested groups,
charts, tables and relationship graphs are handled uniformly.
"""
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

R_NS = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
P_NS = 'http://schemas.openxmlformats.org/presentationml/2006/main'
A_NS = 'http://schemas.openxmlformats.org/drawingml/2006/main'

# Fixed member timestamp for deterministic package bytes.  ZIP stores MS-DOS
# timestamps with a two-second resolution, so this is exactly reproducible and
# still a legal value for every reader.
ZIP_FIXED_TIME = (1980, 1, 1, 0, 0, 0)

DEFAULT_CT = {  # fallback content types for part-name extensions
    'rels': 'application/vnd.openxmlformats-package.relationships+xml',
    'xml': 'application/xml', 'png': 'image/png', 'jpeg': 'image/jpeg', 'jpg': 'image/jpeg',
    'gif': 'image/gif', 'emf': 'image/x-emf', 'wmf': 'image/x-wmf',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
}


class PptxError(Exception):
    pass


LXML_SPEC = 'lxml>=5,<7'
LXML_HINT = 'Missing required dependency: lxml; install with pip install "lxml>=5,<7"'


def lxml_module():
    """Return the lxml etree module, or None when lxml is unavailable."""
    try:
        from lxml import etree
        return etree
    except Exception:
        return None


def lxml_available():
    return lxml_module() is not None


def el(tag, attrib=None, **kw):
    """Create a raw element (single lxml import point for the whole skill)."""
    etree = lxml_module()
    if etree is None:
        raise PptxError(LXML_HINT)
    return etree.Element(tag, attrib or {}, **kw)


def sub(parent, tag, attrib=None, **kw):
    """SubElement of a raw element or of a Lazy wrapper."""
    etree = lxml_module()
    if etree is None:
        raise PptxError(LXML_HINT)
    return etree.SubElement(parent.el if isinstance(parent, Lazy) else parent,
                            tag, attrib or {}, **kw)


def parse_bytes(data):
    """Parse bytes/str into a raw element; the only XMLParser construction site."""
    etree = lxml_module()
    if etree is None:
        raise PptxError(LXML_HINT)
    if isinstance(data, str):
        data = data.encode('utf-8')
    parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False, huge_tree=True)
    return etree.fromstring(data, parser)


def tostring(node):
    """Serialise a raw element or Lazy wrapper with the standard declaration."""
    etree = lxml_module()
    if etree is None:
        raise PptxError(LXML_HINT)
    return etree.tostring(node.el if isinstance(node, Lazy) else node,
                          xml_declaration=True, encoding='UTF-8', standalone=True)


def lxml_versions():
    """(lxml, libxml2) version strings, or (None, None)."""
    etree = lxml_module()
    if etree is None:
        return None, None
    lx = ly = None
    try:
        from lxml import etree as _e
        lx = getattr(_e, '__version__', None)
    except Exception:
        pass
    try:
        lx = lx or __import__('lxml').__version__
    except Exception:
        pass
    try:
        ly = etree.LIBXML_VERSION
        ly = '.'.join(str(x) for x in ly) if isinstance(ly, tuple) else str(ly)
    except Exception:
        ly = None
    return lx, ly


# ---------------------------------------------------------------- xml helpers
class Lazy(object):
    """Namespace-agnostic XML element wrapper over lxml."""
    def __init__(self, el):
        self.el = el

    @property
    def tag(self):
        return self.el.tag

    @property
    def ln(self):
        t = self.el.tag
        return t.split('}', 1)[1] if '}' in t else t

    @property
    def ns(self):
        t = self.el.tag
        return t[1:].split('}', 1)[0] if t.startswith('{') else ''

    def get(self, attr, default=None):
        return self.el.get(attr, default)

    def set(self, attr, value):
        self.el.set(attr, value)

    def rel(self, name='id'):
        return self.el.get('{%s}%s' % (R_NS, name))

    def attrs(self):
        return dict(self.el.attrib)

    def children(self):
        return [Lazy(c) for c in self.el if isinstance(c.tag, str)]

    def __iter__(self):
        return iter(self.children())

    def __len__(self):
        return len(self.el)

    def find(self, ln, ns=None):
        nsuri = _nsuri(ns)
        for c in self.el:
            if not isinstance(c.tag, str):
                continue
            c_ln, c_ns = _split_tag(c.tag)
            if c_ln == ln and (ns is None or c_ns == nsuri):
                return Lazy(c)
        return None

    def findall(self, ln, ns=None):
        nsuri = _nsuri(ns)
        out = []
        for c in self.el:
            if not isinstance(c.tag, str):
                continue
            c_ln, c_ns = _split_tag(c.tag)
            if c_ln == ln and (ns is None or c_ns == nsuri):
                out.append(Lazy(c))
        return out

    def iter(self, ln=None, ns=None):
        nsuri = _nsuri(ns)
        for c in self.el.iter():
            if not isinstance(c.tag, str):
                continue
            c_ln, c_ns = _split_tag(c.tag)
            if ln is not None and c_ln != ln:
                continue
            if ns is not None and c_ns != nsuri:
                continue
            yield Lazy(c)


def _known_ctype(name):
    """Content type by part-name pattern for the parts this skill creates."""
    base = name.rsplit('/', 1)[-1]
    d = name.rsplit('/', 1)[0] if '/' in name else ''
    if name == 'ppt/presentation.xml':
        return 'application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml'
    if name.startswith('ppt/slides/') and base.endswith('.xml'):
        return 'application/vnd.openxmlformats-officedocument.presentationml.slide+xml'
    if name.startswith('ppt/slideLayouts/') and base.endswith('.xml'):
        return 'application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml'
    if name.startswith('ppt/slideMasters/') and base.endswith('.xml'):
        return 'application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml'
    if name.startswith('ppt/notesSlides/') and base.endswith('.xml'):
        return 'application/vnd.openxmlformats-officedocument.presentationml.notesSlide+xml'
    if name.startswith('ppt/notesMasters/') and base.endswith('.xml'):
        return 'application/vnd.openxmlformats-officedocument.presentationml.notesMaster+xml'
    if name.startswith('ppt/theme/') and base.endswith('.xml'):
        return 'application/vnd.openxmlformats-officedocument.theme+xml'
    if name.startswith('ppt/charts/') and base.endswith('.xml'):
        return 'application/vnd.openxmlformats-officedocument.drawingml.chart+xml'
    if name.startswith('ppt/embeddings/') and base.endswith('.xlsx'):
        return 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    if name.startswith('ppt/embeddings/') and base.endswith('.bin'):
        return 'application/vnd.openxmlformats-officedocument.oleObject'
    if name.startswith('ppt/media/'):
        ext = base.rsplit('.', 1)[-1].lower()
        return {'png': 'image/png', 'jpeg': 'image/jpeg', 'jpg': 'image/jpeg', 'gif': 'image/gif',
                'emf': 'image/x-emf', 'wmf': 'image/x-wmf', 'svg': 'image/svg+xml',
                'tiff': 'image/tiff', 'bmp': 'image/bmp'}.get(ext)
    return None


def ln_of(el):
    t = el.tag if isinstance(el.tag, str) else ''
    return t.split('}', 1)[1] if '}' in t else t


def ns_of(el):
    t = el.tag if isinstance(el.tag, str) else ''
    return t[1:].split('}', 1)[0] if t.startswith('{') else ''


def local(tag):
    return tag.split('}', 1)[1] if '}' in tag else tag


_NS_ALIAS = {'p': P_NS, 'a': A_NS, 'r': R_NS, 'presentationml': P_NS, 'drawingml': A_NS,
             'relationships': R_NS}


def _nsuri(ns):
    if ns is None:
        return None
    return _NS_ALIAS.get(ns, ns)


def _split_tag(tag):
    if '}' in tag:
        return tag.split('}', 1)[1], tag[1:].split('}', 1)[0]
    return tag, ''


# ---------------------------------------------------------------- package
class Pptx(object):
    def __init__(self, path):
        self.path = os.path.abspath(path)
        if not os.path.isfile(self.path):
            raise PptxError('file not found: %s' % path)
        self.files = {}
        try:
            with zipfile.ZipFile(self.path) as z:
                for n in z.namelist():
                    self.files[n] = z.read(n)
        except zipfile.BadZipFile:
            raise PptxError('not a valid pptx/zip: %s' % path)
        if 'ppt/presentation.xml' not in self.files:
            raise PptxError('missing ppt/presentation.xml: %s' % path)

    # ---- parts
    def names(self):
        return list(self.files)

    def read(self, name, default=None):
        return self.files.get(name, default)

    def has(self, name):
        return name in self.files

    def put(self, name, data):
        self.files[name] = data

    def drop(self, name):
        self.files.pop(name, None)

    def rels_name(self, part):
        if part == '':
            return '_rels/.rels'
        d, f = posixpath.split(part)
        return posixpath.join(d, '_rels', f + '.rels')

    def rels_path(self, part, target):
        """Resolve a relationship target relative to its source part."""
        if target.startswith('/'):
            return target.lstrip('/')
        base = posixpath.dirname(part)
        return posixpath.normpath(posixpath.join(base, target))

    def load(self, name):
        etree = lxml_module()
        if etree is None:
            raise PptxError(LXML_HINT)
        data = self.read(name)
        if data is None:
            return None
        if isinstance(data, str):
            data = data.encode('utf-8')
        parser = etree.XMLParser(remove_blank_text=False, resolve_entities=False, huge_tree=True)
        return Lazy(etree.fromstring(data, parser))

    def save(self, name, xml):
        etree = lxml_module()
        if etree is None:
            raise PptxError(LXML_HINT)
        data = etree.tostring(xml.el, xml_declaration=True, encoding='UTF-8', standalone=True)
        self.files[name] = data

    def rels(self, part):
        """Return list of {id, type, target, external, resolved} for a part."""
        rn = self.rels_name(part)
        out = []
        rx = self.load(rn)
        if rx is None:
            return out
        for r in rx.el:
            if not isinstance(r.tag, str) or local(r.tag) != 'Relationship':
                continue
            target = r.get('Target', '')
            ext = r.get('TargetMode', '') == 'External'
            out.append({'id': r.get('Id', ''), 'type': r.get('Type', ''), 'target': target,
                        'external': ext,
                        'resolved': target if ext else self.rels_path(part, target),
                        'rid': r.get('Id', '')})
        return out

    def rel_map(self, part):
        return {r['id']: r for r in self.rels(part)}

    def is_external(self, part, rid):
        r = self.rel_map(part).get(rid)
        return bool(r and r['external'])

    # ---- content types
    def content_types(self):
        root = self.load('[Content_Types].xml')
        if root is None:
            raise PptxError('missing [Content_Types].xml')
        defaults, overrides = {}, {}
        for c in root.el:
            if not isinstance(c.tag, str):
                continue
            l = local(c.tag)
            if l == 'Default':
                defaults[c.get('Extension', '').lower()] = c.get('ContentType', '')
            elif l == 'Override':
                overrides[c.get('PartName', '').lstrip('/')] = c.get('ContentType', '')
        return defaults, overrides

    def content_type_of(self, name):
        d, o = self.content_types()
        if name in o:
            return o[name]
        ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
        return d.get(ext, '')

    def ensure_content_type(self, name, ctype=None):
        """Add an Override for `name` if no Override exists for it.

        Some part kinds (slides, notesSlides, notesMasters, charts...) need an
        Override even though .xml has a Default; so Overrides win whenever a
        known type is supplied or inferable."""
        etree = lxml_module()
        if etree is None:
            raise PptxError(LXML_HINT)
        root = self.load('[Content_Types].xml')
        d, o = self.content_types()
        if name in o:
            return
        if ctype is None:
            ctype = _known_ctype(name)
        if ctype is None:
            ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
            ctype = d.get(ext) or DEFAULT_CT.get(ext)
        if not ctype:
            return
        ov = etree.SubElement(root.el, '{http://schemas.openxmlformats.org/package/2006/content-types}Override')
        ov.set('PartName', '/' + name)
        ov.set('ContentType', ctype)
        self.save('[Content_Types].xml', root)

    def ensure_default_ext(self, ext, ctype):
        etree = lxml_module()
        if etree is None:
            raise PptxError(LXML_HINT)
        root = self.load('[Content_Types].xml')
        d, _ = self.content_types()
        if ext.lower() in d:
            return
        el = etree.Element('{http://schemas.openxmlformats.org/package/2006/content-types}Default')
        el.set('Extension', ext.lower())
        el.set('ContentType', ctype)
        root.el.insert(0, el)
        self.save('[Content_Types].xml', root)

    # ---- write
    def write(self, path, fixed_time=ZIP_FIXED_TIME):
        """Write the package with deterministic member metadata.

        Every member is stored with the same fixed timestamp and default
        external attributes, so the same input package always produces the same
        bytes and therefore the same whole-file SHA-256 across repeated runs.
        """
        os.makedirs(os.path.dirname(os.path.abspath(path)) or '.', exist_ok=True)
        order = list(self.files)
        tmp = path + '.tmp'
        with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as z:
            for n in order:
                data = self.files[n]
                if isinstance(data, str):
                    data = data.encode('utf-8')
                info = zipfile.ZipInfo(filename=n, date_time=fixed_time)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.create_system = 0
                info.external_attr = 0
                z.writestr(info, data)
        os.replace(tmp, path)

    # ---- relationships mutation
    def add_rel(self, part, reltype, target, rid=None, external=False):
        rn = self.rels_name(part)
        rx = self.load(rn)
        used = set()
        if rx is not None:
            for r in rx.el:
                if isinstance(r.tag, str) and r.get('Id'):
                    used.add(r.get('Id'))
        if rid is None:
            i = 1
            while 'rId%d' % i in used:
                i += 1
            rid = 'rId%d' % i
        etree = lxml_module()
        if etree is None:
            raise PptxError(LXML_HINT)
        if rx is None:
            rx = Lazy(etree.fromstring(
                b'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                b'<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>'))
        r = etree.SubElement(rx.el, '{http://schemas.openxmlformats.org/package/2006/relationships}Relationship')
        r.set('Id', rid)
        r.set('Type', reltype)
        if external:
            r.set('TargetMode', 'External')
        r.set('Target', target)
        self.save(rn, rx)
        return rid

    def remove_rel(self, part, rid):
        rn = self.rels_name(part)
        rx = self.load(rn)
        if rx is None:
            return
        for r in list(rx.el):
            if isinstance(r.tag, str) and r.get('Id') == rid:
                rx.el.remove(r)
        self.save(rn, rx)


def reltype(kind):
    kinds = {
        'slide': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/slide',
        'slideLayout': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideLayout',
        'slideMaster': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/slideMaster',
        'notesSlide': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesSlide',
        'notesMaster': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/notesMaster',
        'theme': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/theme',
        'image': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/image',
        'chart': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/chart',
        'package': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/package',
        'hyperlink': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink',
        'tableStyles': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/tableStyles',
        'diagramData': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramData',
        'diagramLayout': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramLayout',
        'diagramQuickStyle': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramQuickStyle',
        'diagramColors': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/diagramColors',
        'diagramDrawing': 'http://schemas.microsoft.com/office/2007/relationships/diagramDrawing',
        'presProps': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/presProps',
        'viewProps': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/viewProps',
        'themeOverride': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/themeOverride',
        'tags': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/tags',
    }
    if kind in kinds:
        return kinds[kind]
    if '://' in kind:
        return kind
    raise PptxError('unknown relationship kind: %s' % kind)


def kind_of(reltype_str):
    return reltype_str.rsplit('/', 1)[-1]


# ---------------------------------------------------------------- presentation graph
class Presentation(object):
    """Thin view of ppt/presentation.xml: slides, masters and layouts."""

    def __init__(self, pkg):
        self.pkg = pkg
        self.name = 'ppt/presentation.xml'
        self.xml = pkg.load(self.name)
        if self.xml is None:
            raise PptxError('presentation.xml missing')
        self.rels = pkg.rel_map(self.name)

    # ---- slide size
    @property
    def size(self):
        sz = self.xml.find('sldSz', 'presentationml')
        try:
            return int(sz.get('cx')), int(sz.get('cy'))
        except Exception:
            return 9144000, 6858000

    # ---- master / layout graph
    def layouts(self):
        """All layouts grouped by master: [{name, part, master, layouts:[{name, part, master}]}].

        Returns a flat list of masters with nested layouts."""
        out = []
        mids = self.xml.find('sldMasterIdLst', 'presentationml')
        if mids is None:
            return out
        for mid in mids.el:
            if not isinstance(mid.tag, str) or local(mid.tag) != 'sldMasterId':
                continue
            rid = mid.get('{%s}id' % R_NS)
            rel = self.rels.get(rid)
            if not rel:
                continue
            mpart = rel['resolved']
            mxml = self.pkg.load(mpart)
            if mxml is None:
                continue
            mrels = self.pkg.rel_map(mpart)
            lrels = {}
            lidl = mxml.find('sldLayoutIdLst', 'presentationml')
            lay_list = []
            if lidl is not None:
                for lid in lidl.el:
                    if not isinstance(lid.tag, str) or local(lid.tag) != 'sldLayoutId':
                        continue
                    lrid = lid.get('{%s}id' % R_NS)
                    lrel = mrels.get(lrid)
                    if not lrel:
                        continue
                    lpart = lrel['resolved']
                    lxml = self.pkg.load(lpart)
                    name = ''
                    if lxml is not None:
                        cs = lxml.find('cSld', 'presentationml')
                        if cs is not None:
                            name = cs.get('name') or ''
                    lay_list.append({'name': name, 'part': lpart, 'master': mpart,
                                     'layout_index': len(lay_list), 'rid': lrid})
            out.append({'part': mpart, 'name': posixpath.basename(mpart),
                        'layouts': lay_list})
        return out

    def layout_parts(self):
        out = []
        for m in self.layouts():
            out.extend(m['layouts'])
        return out

    def layout_by_name(self, name):
        """Exact, then case-insensitive/whitespace-normalised match."""
        lays = self.layout_parts()
        for l in lays:
            if l['name'] == name:
                return l
        norm = lambda s: re.sub(r'\s+', ' ', (s or '')).strip().lower()
        for l in lays:
            if norm(l['name']) == norm(name):
                return l
        return None

    def layout_by_part(self, part):
        for l in self.layout_parts():
            if l['part'] == part:
                return l
        return None

    def layout_of_slide(self, slide_part):
        for r in self.pkg.rels(slide_part):
            if kind_of(r['type']) == 'slideLayout':
                return self.layout_by_part(r['resolved'])
        return None

    def master_of(self, layout_part):
        for m in self.layouts():
            if any(l['part'] == layout_part for l in m['layouts']):
                return m['part']
        mm = self.pkg.load(layout_part)
        if mm is not None:
            for r in self.pkg.rels(layout_part):
                if kind_of(r['type']) == 'slideMaster':
                    return r['resolved']
        return None

    # ---- slides
    def slides(self):
        """Ordered list of slide descriptors {part, rid, id}."""
        out = []
        lst = self.xml.find('sldIdLst', 'presentationml')
        if lst is None:
            return out
        for el in lst.el:
            if not isinstance(el.tag, str) or local(el.tag) != 'sldId':
                continue
            rid = el.get('{%s}id' % R_NS)
            rel = self.rels.get(rid)
            if not rel:
                continue
            out.append({'part': rel['resolved'], 'rid': rid, 'id': el.get('id')})
        return out

    def set_slide_order(self, parts):
        """Rewrite sldIdLst to the given list of slide parts (all must exist)."""
        cur = {s['part']: s for s in self.slides()}
        etree = lxml_module()
        if etree is None:
            raise PptxError(LXML_HINT)
        lst = self.xml.find('sldIdLst', 'presentationml')
        if lst is None:
            lst = Lazy(etree.SubElement(self.xml.el, '{%s}sldIdLst' % P_NS))
        # move existing elements, keep their rid; drop ones not wanted
        by_part = {}
        for el in list(lst.el):
            if not isinstance(el.tag, str) or local(el.tag) != 'sldId':
                continue
            rid = el.get('{%s}id' % R_NS)
            rel = self.rels.get(rid)
            if rel:
                by_part[rel['resolved']] = el
            lst.el.remove(el)
        for part in parts:
            el = by_part.get(part)
            if el is None:
                sid = 300 + len(lst.el) + 1
                rid = self.pkg.add_rel(self.name, reltype('slide'), posixpath.relpath(part, 'ppt'))
                self.rels = self.pkg.rel_map(self.name)
                el = etree.SubElement(lst.el, '{%s}sldId' % P_NS)
                el.set('id', str(sid))
                el.set('{%s}id' % R_NS, rid)
            lst.el.append(el)
        self.pkg.save(self.name, self.xml)

    def next_slide_id(self):
        lst = self.xml.find('sldIdLst', 'presentationml')
        ids = []
        if lst is not None:
            for el in lst.el:
                if isinstance(el.tag, str) and local(el.tag) == 'sldId' and (el.get('id') or '').isdigit():
                    ids.append(int(el.get('id')))
        return (max(ids) + 1) if ids else 256

    def drop_slides(self):
        """Remove every slide from the deck (masters, layouts, theme stay)."""
        lst = self.xml.find('sldIdLst', 'presentationml')
        if lst is None:
            return
        for el in list(lst.el):
            if isinstance(el.tag, str) and local(el.tag) == 'sldId':
                rid = el.get('{%s}id' % R_NS)
                lst.el.remove(el)
                self.pkg.remove_rel(self.name, rid)
        self.pkg.save(self.name, self.xml)
        self.rels = self.pkg.rel_map(self.name)

    # ---- notes master lookup
    def notes_master(self):
        for r in self.pkg.rels(self.name):
            if kind_of(r['type']) == 'notesMaster':
                return r['resolved']
        return None


# ---------------------------------------------------------------- slide XML helpers
SHAPE_TAGS = ('sp', 'pic', 'grpSp', 'graphicFrame', 'cxnSp', 'contentPart', 'AlternateContent')


def sp_tree(slide_xml):
    cs = slide_xml.find('cSld', 'presentationml')
    if cs is None:
        raise PptxError('slide without cSld')
    t = cs.find('spTree', 'presentationml')
    if t is None:
        raise PptxError('slide without spTree')
    return t


def cNvPr_of(el):
    """First p:cNvPr of a shape element (top-level nv property)."""
    for name in ('nvSpPr', 'nvGrpSpPr', 'nvPicPr', 'nvGraphicFramePr', 'nvCxnSpPr', 'nvContentPartPr'):
        nv = None
        for c in el:
            if isinstance(c.tag, str) and local(c.tag) == name:
                nv = c
                break
        if nv is not None:
            for x in nv:
                if isinstance(x.tag, str) and local(x.tag) == 'cNvPr':
                    return Lazy(x)
    return None


def nvPr_of(el):
    for c in el:
        if isinstance(c.tag, str) and local(c.tag).startswith('nv') and local(c.tag) != 'nvPr':
            for x in c:
                if isinstance(x.tag, str) and local(x.tag) == 'nvPr':
                    return Lazy(x)
    return None


def ph_of(el):
    nv = nvPr_of(el)
    if nv is None:
        return None
    for x in nv:
        if isinstance(x.tag, str) and local(x.tag) == 'ph':
            return Lazy(x)
    return None


def is_placeholder(el):
    return ph_of(el) is not None


def shape_id(el):
    c = cNvPr_of(el)
    if c is None:
        return None
    try:
        return int(c.get('id'))
    except Exception:
        return None


def shape_name(el):
    c = cNvPr_of(el)
    return c.get('name', '') if c is not None else ''


def shape_elements(tree):
    """Direct children shapes of an spTree/grpSp, in document order.
    Returns raw lxml elements (accepts either Lazy or raw element)."""
    el = tree.el if isinstance(tree, Lazy) else tree
    out = []
    for c in el:
        if not isinstance(c.tag, str):
            continue
        l = local(c.tag)
        if l in ('sp', 'pic', 'grpSp', 'graphicFrame', 'cxnSp', 'contentPart'):
            out.append(c)
    return out


def set_id(el, new_id):
    c = cNvPr_of(el)
    if c is not None:
        c.el.set('id', str(new_id))


def ensure_id_unique(slide_xml, subtree=None):
    """Make p:cNvPr ids unique. When `subtree` (a group element) is given,
    only ids inside that subtree are renumbered (collisions with the rest of
    the slide are avoided by collecting the ids used outside)."""
    if subtree is not None:
        scope = subtree
        outer = set()
        for c in slide_xml.iter('cNvPr'):
            inside = False
            p = c.el
            while p is not None:
                if p is subtree:
                    inside = True
                    break
                p = p.getparent()
            if not inside:
                try:
                    outer.add(int(c.get('id')))
                except Exception:
                    pass
        used = set(outer)
        targets = list(scope.iter('cNvPr'))
        # keep first occurrences inside
        first = set()
        for c in targets:
            try:
                i = int(c.get('id'))
            except Exception:
                i = None
            if i is not None and i not in used and i not in first:
                first.add(i)
                used.add(i)
        changed = False
        for c in targets:
            try:
                i = int(c.get('id'))
            except Exception:
                i = None
            if i is not None and i in first:
                continue
            nid = 1
            while nid in used:
                nid += 1
            c.el.set('id', str(nid))
            used.add(nid)
            first.add(nid)
            changed = True
        return
    used = set()
    ids = []
    for c in slide_xml.iter('cNvPr'):
        i = c.get('id')
        if i is None:
            continue
        ids.append(c)
    for c in ids:
        try:
            i = int(c.get('id'))
        except Exception:
            i = None
        if i is None or i in used:
            nid = 1
            while nid in used:
                nid += 1
            c.el.set('id', str(nid))
            used.add(nid)
        else:
            used.add(i)


def notes_text_of(pkg, slide_part):
    for r in pkg.rels(slide_part):
        if kind_of(r['type']) == 'notesSlide':
            nx = pkg.load(r['resolved'])
            if nx is None:
                return ''
            lines = []
            for ph in nx.el.iter():
                if not isinstance(ph.tag, str) or local(ph.tag) != 'sp':
                    continue
                # only body placeholder
                phd = ph_of(Lazy(ph))
                if phd is None:
                    continue
                t = (phd.get('type') or 'body')
                if t != 'body':
                    continue
                for p in ph.iter():
                    if isinstance(p.tag, str) and local(p.tag) == 'p':
                        buf = []
                        for t2 in p.iter():
                            if isinstance(t2.tag, str) and local(t2.tag) == 't':
                                buf.append(t2.text or '')
                        lines.append(''.join(buf))
            if lines:
                return '\n'.join(lines).strip('\n')
    return ''


def slide_notes_part(pkg, slide_part):
    for r in pkg.rels(slide_part):
        if kind_of(r['type']) == 'notesSlide':
            return r['resolved']
    return None
