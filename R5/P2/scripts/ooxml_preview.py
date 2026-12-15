#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lightweight OOXML schematic preview and text-fit estimator.

This module never opens PowerPoint or LibreOffice.  It reads a PPTX package
with lxml and draws a clearly-labelled, approximate raster preview with
Pillow so authors and tests can inspect text wrapping, tables and bounds when
no real Office renderer is allowed or installed.  It is not a substitute for
PowerPoint/LibreOffice PDF export.
"""
from __future__ import annotations

import io
import math
import os
import re
import zipfile
from pathlib import Path

from lxml import etree

A = 'http://schemas.openxmlformats.org/drawingml/2006/main'
P = 'http://schemas.openxmlformats.org/presentationml/2006/main'
R = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships'
NS = {'a': A, 'p': P, 'r': R}
CJK_RE = re.compile(r'[\u2e80-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]')
EMU_PER_PT = 12700
DEFAULT_INSETS = (91440, 45720, 91440, 45720)  # l, t, r, b


def norm(s):
    return ' '.join((s or '').split())


def has_cjk(text):
    return bool(CJK_RE.search(text or ''))


def char_width_em(ch):
    if ch == '\t':
        return 1.2
    if ch == ' ':
        return 0.30
    o = ord(ch)
    if 0x2E80 <= o <= 0x9FFF or 0xF900 <= o <= 0xFAFF or 0xFF00 <= o <= 0xFFEF or 0x3000 <= o <= 0x303F:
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


def text_height_pt(text, font_pt, width_emu, bold=False, margin_emu=182880):
    paras = (text or '').split('\n')
    lines = estimate_lines(text, font_pt, width_emu, bold=bold, margin_emu=margin_emu)
    return lines * font_pt * 1.22 + max(0, len(paras) - 1) * font_pt * 0.16


def _local(el):
    return etree.QName(el).localname if el is not None else ''


def _find_text(tx):
    if tx is None:
        return ''
    out = []
    for p in tx.findall('a:p', NS):
        buf = []
        for n in p:
            tag = _local(n)
            if tag in ('r', 'fld'):
                t = n.find('a:t', NS)
                buf.append((t.text or '') if t is not None else '')
            elif tag == 'br':
                buf.append('\n')
            elif tag == 'tab':
                buf.append('\t')
        out.append(''.join(buf))
    return '\n'.join(out)


class _Pkg:
    def __init__(self, path):
        with zipfile.ZipFile(path) as z:
            self.parts = {n: z.read(n) for n in z.namelist()}
        self._xml = {}

    def xml(self, name):
        if name not in self._xml:
            self._xml[name] = etree.fromstring(
                self.parts[name], etree.XMLParser(resolve_entities=False, no_network=True))
        return self._xml[name]

    def rels(self, part):
        d, b = os.path.split(part)
        rp = (d + '/_rels/' + b + '.rels') if d else ('_rels/' + b + '.rels')
        out = {}
        if rp in self.parts:
            for rel in etree.fromstring(self.parts[rp]):
                out[rel.get('Id')] = (rel.get('Type'), rel.get('Target'), rel.get('TargetMode'))
        return out

    def resolve(self, part, target):
        import posixpath
        if target.startswith('/'):
            return target.lstrip('/')
        return posixpath.normpath(posixpath.join(posixpath.dirname(part), target)).lstrip('/')

    def related(self, part, suffix):
        for typ, tgt, mode in self.rels(part).values():
            if typ.endswith(suffix) and mode != 'External':
                p = self.resolve(part, tgt)
                if p in self.parts:
                    return p
        return None

    def slides(self):
        pres = self.xml('ppt/presentation.xml')
        rels = self.rels('ppt/presentation.xml')
        out = []
        for sid in pres.findall('p:sldIdLst/p:sldId', NS):
            rid = sid.get('{%s}id' % R)
            if rid in rels:
                p = self.resolve('ppt/presentation.xml', rels[rid][1])
                if p in self.parts:
                    out.append(p)
        return out


def _shape_ph(sp):
    ph = sp.find('p:nvSpPr/p:nvPr/p:ph', NS)
    if ph is None:
        return None, None
    return ph.get('type'), ph.get('idx')


def _matches_ph(sp, want_type, want_idx):
    typ, idx = _shape_ph(sp)
    if want_idx is not None and str(idx) != str(want_idx):
        return False
    if want_type is not None and typ is not None and typ != want_type:
        return False
    if want_type is not None and typ is None and want_idx is None:
        return False
    return True


def _box(el):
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


def _placeholder_elements(pkg, slide_part, sp):
    """Return (layout_sp, master_sp, layout_part, master_part) for a placeholder."""
    ph_type, ph_idx = _shape_ph(sp)
    if ph_type is None and ph_idx is None:
        return None, None, None, None
    layout = pkg.related(slide_part, 'slideLayout')
    master = pkg.related(layout, 'slideMaster') if layout else None
    lsp = msp = None
    if layout:
        for cand in pkg.xml(layout).findall('.//p:sp', NS):
            if _matches_ph(cand, ph_type, ph_idx):
                lsp = cand
                break
    if master:
        for cand in pkg.xml(master).findall('.//p:sp', NS):
            if _matches_ph(cand, ph_type, ph_idx):
                msp = cand
                break
    return lsp, msp, layout, master


def _body_props(pkg, slide_part, sp):
    """Merge bodyPr attributes and fit mode from slide, layout and master."""
    lsp, msp, layout, master = _placeholder_elements(pkg, slide_part, sp)
    chain = [sp, lsp, msp]
    attrs = {}
    for el in reversed(chain):
        bp = el.find('p:txBody/a:bodyPr', NS) if el is not None else None
        if bp is not None:
            for k, v in bp.attrib.items():
                attrs[k] = v
    fit = None
    for el in chain:
        bp = el.find('p:txBody/a:bodyPr', NS) if el is not None else None
        if bp is not None:
            for ch in bp:
                tag = _local(ch)
                if tag in ('normAutofit', 'spAutoFit', 'noAutofit'):
                    fit = tag
                    break
        if fit:
            break
    def _int(key, default):
        try:
            return int(attrs.get(key, default))
        except (TypeError, ValueError):
            return default
    return {
        'lIns': _int('lIns', DEFAULT_INSETS[0]),
        'tIns': _int('tIns', DEFAULT_INSETS[1]),
        'rIns': _int('rIns', DEFAULT_INSETS[2]),
        'bIns': _int('bIns', DEFAULT_INSETS[3]),
        'anchor': attrs.get('anchor', 't'),
        'fit': fit or 'noAutofit',
    }, layout, master


def _theme(pkg):
    colors = {}
    fonts = {'latin': None, 'ea': None, 'cjk': {}}
    for name in pkg.parts:
        if name.startswith('ppt/theme/') and name.endswith('.xml'):
            try:
                root = pkg.xml(name)
            except Exception:
                continue
            cs = root.find('.//a:clrScheme', NS)
            if cs is not None:
                for el in cs:
                    key = _local(el)
                    val = None
                    for ch in el:
                        if _local(ch) == 'srgbClr':
                            val = ch.get('val')
                        elif _local(ch) == 'sysClr':
                            val = ch.get('lastClr')
                    if val:
                        colors[key] = val
            mf = root.find('.//a:minorFont', NS)
            if mf is not None:
                lat = mf.find('a:latin', NS)
                ea = mf.find('a:ea', NS)
                if lat is not None:
                    fonts['latin'] = lat.get('typeface')
                if ea is not None:
                    fonts['ea'] = ea.get('typeface')
                for f in mf.findall('a:font', NS):
                    fonts['cjk'][f.get('script')] = f.get('typeface')
            break
    return {'colors': colors, 'fonts': fonts}


def _color_from_fill(parent, theme, default=None):
    if parent is None:
        return default
    for tag in ('srgbClr', 'schemeClr', 'sysClr', 'prstClr'):
        el = parent.find('.//a:' + tag, NS)
        if el is None:
            continue
        if tag == 'srgbClr':
            return '#' + el.get('val', '333333')
        if tag == 'sysClr':
            return '#' + (el.get('lastClr') or '333333')
        if tag == 'schemeClr':
            val = el.get('val')
            mapname = {'tx1': 'dk1', 'bg1': 'lt1', 'tx2': 'dk2', 'bg2': 'lt2'}.get(val, val)
            if mapname in theme['colors']:
                return '#' + theme['colors'][mapname]
            return default
        if tag == 'prstClr':
            return {'black': '#000000', 'white': '#FFFFFF'}.get(el.get('val'), default)
    return default


def _master_style(pkg, layout, master, kind):
    root = None
    if master and master in pkg.parts:
        root = pkg.xml(master).find('p:txStyles', NS)
    if root is None:
        return {}
    tag = 'p:titleStyle' if kind == 'title' else 'p:bodyStyle'
    style = root.find(tag, NS)
    if style is None:
        return {}
    return _lvl_style(style)


def _lvl_style(lst):
    out = {}
    if lst is None:
        return out
    lvl = lst.find('a:lvl1pPr', NS)
    if lvl is None:
        return out
    out['algn'] = lvl.get('algn')
    defr = lvl.find('a:defRPr', NS)
    if defr is not None:
        for k in ('sz', 'b', 'i'):
            if defr.get(k) is not None:
                out[k] = defr.get(k)
        out['color'] = _color_from_fill(defr, {'colors': {}, 'fonts': {}}, None)
    bu = lvl.find('a:buChar', NS)
    if bu is not None:
        out['bullet'] = bu.get('char', '•')
    if lvl.find('a:buNone', NS) is not None:
        out['bullet'] = None
    return out


def _paragraph_style(pkg, p, sp, lsp, msp, layout, master, theme, kind):
    ppr = p.find('a:pPr', NS)
    run = p.find('a:r', NS)
    rpr = run.find('a:rPr', NS) if run is not None else None
    if rpr is None:
        rpr = p.find('a:endParaRPr', NS)
    style = _master_style(pkg, layout, master, kind)
    # Layout placeholder list style is more specific than the master text style.
    if lsp is not None:
        ls = _lvl_style(lsp.find('p:txBody/a:lstStyle', NS))
        style.update({k: v for k, v in ls.items() if v is not None})
    style_sp = _lvl_style(sp.find('p:txBody/a:lstStyle', NS))
    style.update({k: v for k, v in style_sp.items() if v is not None})
    if ppr is not None and ppr.get('algn'):
        style['algn'] = ppr.get('algn')
    if ppr is not None:
        if ppr.find('a:buNone', NS) is not None:
            style['bullet'] = None
        bu = ppr.find('a:buChar', NS)
        if bu is not None:
            style['bullet'] = bu.get('char', '•')
    if rpr is not None:
        for k in ('sz', 'b', 'i'):
            if rpr.get(k) is not None:
                style[k] = rpr.get(k)
        c = _color_from_fill(rpr, theme, None)
        if c:
            style['color'] = c
    if not style.get('color'):
        default_fill = None
        if rpr is not None:
            default_fill = rpr.find('a:solidFill', NS)
        if default_fill is not None:
            style['color'] = _color_from_fill(default_fill, theme, '#202020')
        else:
            style['color'] = '#202020'
    try:
        style['font_pt'] = float(style.get('sz', 3200)) / 100.0
    except (TypeError, ValueError):
        style['font_pt'] = 32.0 if kind == 'title' else 28.0
    style['bold'] = str(style.get('b', '0')).lower() in ('1', 'true')
    style['italic'] = str(style.get('i', '0')).lower() in ('1', 'true')
    if style.get('algn') is None:
        style['algn'] = 'ctr' if kind == 'title' else 'l'
    if kind != 'title' and 'bullet' not in style:
        style['bullet'] = '•'
    return style


def _find_font(cjk=False):
    cands = []
    win_fonts = Path(os.environ.get('WINDIR', r'C:\Windows')) / 'Fonts'
    if cjk:
        cands += [str(win_fonts / 'msyh.ttc'), str(win_fonts / 'simhei.ttf'),
                  str(win_fonts / 'simsun.ttc'),
                  '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
                  '/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc',
                  '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
                  '/System/Library/Fonts/PingFang.ttc']
    cands += [str(win_fonts / 'arial.ttf'), str(win_fonts / 'segoeui.ttf'),
              '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf',
              '/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf',
              '/System/Library/Fonts/Helvetica.ttc']
    for c in cands:
        if Path(c).is_file():
            return c
    return None


def _font_cache():
    cache = {}
    from PIL import ImageFont
    paths = {'cjk': _find_font(True), 'latin': _find_font(False)}
    def get(pt, dpi_scale, cjk=False, bold=False):
        px = max(8, int(round(pt * dpi_scale)))
        key = (px, bool(cjk or (bold and False)))
        path = paths['latin'] if not cjk and paths['latin'] else paths['cjk']
        if path is None:
            return ImageFont.load_default()
        k = (path, px)
        if k not in cache:
            cache[k] = ImageFont.truetype(path, px)
        return cache[k]
    return get, paths


def _wrap_pil(draw, text, font, max_width):
    lines = []
    for para in (text or '').split('\n'):
        if not para:
            lines.append('')
            continue
        units = _tokens(para)
        cur = ''
        for tok in units:
            cand = cur + tok
            if cur and draw.textlength(cand, font=font) > max_width:
                lines.append(cur.rstrip())
                cur = tok.lstrip() if tok == ' ' else tok
            else:
                cur = cand
            if cur and draw.textlength(cur, font=font) > max_width:
                # Break an overlong token or wide CJK sequence by characters.
                buf = ''
                for ch in cur:
                    if buf and draw.textlength(buf + ch, font=font) > max_width:
                        lines.append(buf)
                        buf = ch
                    else:
                        buf += ch
                cur = buf
        if cur or not units:
            lines.append(cur.rstrip())
    return lines or ['']


def _blend(hex1, hex2, t):
    def rgb(h):
        h = h.lstrip('#')
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    a, b = rgb(hex1), rgb(hex2)
    return tuple(int(round(a[i] * (1 - t) + b[i] * t)) for i in range(3))


def schematic_render(pptx, pdf, png_dir=None):
    """Render a deterministic schematic preview and a raster PDF."""
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        return {'status': 'error', 'reason': 'Pillow unavailable: ' + type(exc).__name__}
    pkg = _Pkg(pptx)
    slides = pkg.slides()
    if not slides:
        return {'status': 'error', 'reason': 'no slides'}
    pres = pkg.xml('ppt/presentation.xml')
    sz = pres.find('p:sldSz', NS)
    if sz is None:
        return {'status': 'error', 'reason': 'slide size missing'}
    SW, SH = int(sz.get('cx')), int(sz.get('cy'))
    theme = _theme(pkg)
    accent = '#' + theme['colors'].get('accent1', '2F75B5')
    header_fill = _blend(accent, '#FFFFFF', 0.72)
    image_w = 1280
    image_h = max(1, int(round(image_w * SH / SW)))
    scale = image_w / SW
    px_per_pt = image_h / (SH / EMU_PER_PT)
    get_font, font_paths = _font_cache()
    pages, warnings = [], []
    if png_dir:
        os.makedirs(png_dir, exist_ok=True)
    for si, slide_part in enumerate(slides, 1):
        im = Image.new('RGB', (image_w, image_h), '#FFFFFF')
        draw = ImageDraw.Draw(im)
        root = pkg.xml(slide_part)
        sp_tree = root.find('p:cSld/p:spTree', NS)
        # Draw text shapes/placeholders first and tables in document order.
        for child in list(sp_tree) if sp_tree is not None else []:
            tag = _local(child)
            if tag == 'sp':
                text = _find_text(child.find('p:txBody', NS))
                if not text.strip():
                    continue
                ph_type, ph_idx = _shape_ph(child)
                lsp, msp, layout, master = _placeholder_elements(pkg, slide_part, child)
                box = _box(child) or _box(lsp) or _box(msp)
                if box is None:
                    continue
                bx, by, bcx, bcy = box
                x, y = int(round(bx * scale)), int(round(by * scale))
                w, h = max(1, int(round(bcx * scale))), max(1, int(round(bcy * scale)))
                props, layout, master = _body_props(pkg, slide_part, child)
                kind = 'title' if ph_type in ('title', 'ctrTitle') else 'body'
                paras = child.findall('p:txBody/a:p', NS)
                if not paras:
                    continue
                info = []
                max_pt = 8.0
                for p in paras:
                    st = _paragraph_style(pkg, p, child, lsp, msp, layout, master, theme, kind)
                    ptxt = _find_text_from_p(p)
                    info.append((ptxt, st))
                    max_pt = max(max_pt, st['font_pt'])
                avail_w_px = max(1, w - int(round((props['lIns'] + props['rIns']) * scale)))
                avail_h_px = max(1, h - int(round((props['tIns'] + props['bIns']) * scale)))
                chosen = max_pt
                def layout_paras(pt):
                    total_h = 0.0
                    result = []
                    for idx, (ptxt, st) in enumerate(info):
                        font = get_font(pt, px_per_pt, cjk=has_cjk(ptxt), bold=st['bold'])
                        bullet = st.get('bullet') if kind == 'body' else None
                        indent = 0
                        if bullet:
                            indent = int(round(pt * px_per_pt * 1.15))
                        lines = _wrap_pil(draw, ptxt, font, max(8, avail_w_px - indent))
                        lh = pt * px_per_pt * 1.18
                        total_h += len(lines) * lh + (pt * px_per_pt * 0.12 if idx else 0)
                        result.append((ptxt, st, font, bullet, indent, lines, lh))
                    return total_h, result
                total_h, laid = layout_paras(chosen)
                if props['fit'] == 'normAutofit':
                    while total_h > avail_h_px and chosen > 8.0:
                        chosen = max(8.0, chosen - 0.5)
                        total_h, laid = layout_paras(chosen)
                elif total_h > avail_h_px:
                    warnings.append({'slide': si, 'shape': child.find('p:nvSpPr/p:cNvPr', NS).get('name', ''),
                                     'kind': 'text_overflow', 'fit': props['fit'],
                                     'needed_px': round(total_h, 1), 'available_px': avail_h_px})
                if total_h > avail_h_px + 1:
                    warnings.append({'slide': si, 'shape': child.find('p:nvSpPr/p:cNvPr', NS).get('name', ''),
                                     'kind': 'text_overflow_after_fit',
                                     'needed_px': round(total_h, 1), 'available_px': avail_h_px})
                box_img = Image.new('RGBA', (w, h), (0, 0, 0, 0))
                bd = ImageDraw.Draw(box_img)
                ox = int(round(props['lIns'] * scale))
                oy = int(round(props['tIns'] * scale))
                if props['anchor'] == 'ctr':
                    cury = max(0, int(round((avail_h_px - total_h) / 2))) + oy
                elif props['anchor'] == 'b':
                    cury = max(0, int(round(avail_h_px - total_h))) + oy
                else:
                    cury = oy
                for idx, (ptxt, st, font, bullet, indent, lines, lh) in enumerate(laid):
                    if idx:
                        cury += int(round(chosen * px_per_pt * 0.12))
                    color = st.get('color', '#202020')
                    align = st.get('algn', 'l')
                    for li, ln in enumerate(lines):
                        tx = st.get('buffer', 0)
                        if align == 'ctr':
                            tx = int(max(0, (avail_w_px - draw.textlength(ln, font=font)) / 2))
                        elif align == 'r':
                            tx = int(max(0, avail_w_px - draw.textlength(ln, font=font)))
                        if li == 0 and bullet:
                            bd.text((ox, cury), bullet, font=font, fill=color)
                        bd.text((ox + tx + (indent if bullet else 0), cury), ln, font=font, fill=color)
                        cury += int(round(lh))
                # Clip the box layer so schematic preview never paints outside its placeholder.
                im.paste(box_img, (x, y), box_img)
            elif tag == 'graphicFrame':
                tbl = child.find('a:graphic/a:graphicData/a:tbl', NS)
                if tbl is None:
                    continue
                box = _box(child)
                if box is None:
                    continue
                bx, by, bcx, bcy = box
                tx, ty = int(round(bx * scale)), int(round(by * scale))
                tw, th = max(1, int(round(bcx * scale))), max(1, int(round(bcy * scale)))
                rows = tbl.findall('a:tr', NS)
                cols = tbl.findall('a:tblGrid/a:gridCol', NS)
                widths = [int(c.get('w', '0') or 0) for c in cols]
                if len(widths) != (len(rows[0].findall('a:tc', NS)) if rows else 0) or not all(widths):
                    ncols = len(rows[0].findall('a:tc', NS)) if rows else 1
                    widths = [bcx // max(1, ncols)] * max(1, ncols)
                heights = [int(r.get('h', '0') or 0) for r in rows]
                if sum(heights) <= 0:
                    heights = [bcy // max(1, len(rows))] * len(rows)
                if sum(heights) != bcy and sum(heights) > 0:
                    factor = bcy / sum(heights)
                    heights = [int(round(h * factor)) for h in heights]
                y0 = ty
                for ri, row in enumerate(rows):
                    cells = row.findall('a:tc', NS)
                    row_h = max(1, int(round(heights[ri] * scale)))
                    x0 = tx
                    for ci, tc in enumerate(cells):
                        col_w = max(1, int(round(widths[ci] * scale)))
                        fillc = '#FFFFFF'
                        if ri == 0:
                            fillc = header_fill
                        elif ri % 2 == 0:
                            fillc = '#F8FAFC'
                        draw.rectangle([x0, y0, x0 + col_w - 1, y0 + row_h - 1], fill=fillc,
                                       outline='#8A94A6', width=1)
                        text = _find_text(tc.find('a:txBody', NS))
                        st = {'font_pt': 14.0, 'bold': ri == 0, 'color': '#1F2937', 'algn': 'ctr'}
                        p0 = tc.find('a:txBody/a:p', NS)
                        if p0 is not None:
                            r0 = p0.find('a:r', NS)
                            rp = r0.find('a:rPr', NS) if r0 is not None else None
                            if rp is not None:
                                try:
                                    if rp.get('sz'):
                                        st['font_pt'] = float(rp.get('sz')) / 100.0
                                except ValueError:
                                    pass
                                if rp.get('b') in ('1', 'true'):
                                    st['bold'] = True
                                c = _color_from_fill(rp, theme, None)
                                if c:
                                    st['color'] = c
                        pt = st['font_pt']
                        font = get_font(pt, px_per_pt, cjk=has_cjk(text), bold=st['bold'])
                        inner_w = max(8, col_w - int(round(0.2 * 914400 * scale)))
                        lines = _wrap_pil(draw, text, font, inner_w)
                        lh = pt * px_per_pt * 1.18
                        while len(lines) * lh > row_h - 4 and pt > 7.0:
                            pt = max(7.0, pt - 0.5)
                            font = get_font(pt, px_per_pt, cjk=has_cjk(text), bold=st['bold'])
                            lines = _wrap_pil(draw, text, font, inner_w)
                            lh = pt * px_per_pt * 1.18
                        if len(lines) * lh > row_h - 2:
                            warnings.append({'slide': si, 'kind': 'table_cell_overflow',
                                             'row': ri + 1, 'col': ci + 1,
                                             'needed_px': round(len(lines) * lh, 1),
                                             'row_height_px': row_h})
                        box_cell = Image.new('RGBA', (col_w, row_h), (0, 0, 0, 0))
                        cd = ImageDraw.Draw(box_cell)
                        cury = max(0, int(round((row_h - len(lines) * lh) / 2)))
                        for ln in lines:
                            lw = draw.textlength(ln, font=font)
                            cx = max(0, int(round((col_w - lw) / 2)))
                            cd.text((cx, cury), ln, font=font, fill=st['color'])
                            cury += int(round(lh))
                        im.paste(box_cell, (x0, y0), box_cell)
                        x0 += col_w
                    y0 += row_h
        footer = 'OOXML schematic preview - not an Office rendering'
        draw.text((12, image_h - 18), footer, fill='#6B7280',
                  font=get_font(7.5, px_per_pt, cjk=False))
        draw.text((image_w - 42, image_h - 18), f'{si}/{len(slides)}', fill='#6B7280',
                  font=get_font(7.5, px_per_pt, cjk=False))
        pages.append(im)
        if png_dir:
            im.save(os.path.join(png_dir, 'page-%02d.png' % si), 'PNG')
    os.makedirs(os.path.dirname(os.path.abspath(pdf)), exist_ok=True)
    pages[0].save(pdf, 'PDF', resolution=96.0, save_all=True, append_images=pages[1:])
    pngs = [os.path.join(png_dir, 'page-%02d.png' % i)
            for i in range(1, len(pages) + 1)] if png_dir else []
    return {'status': 'ok', 'method': 'ooxml-schematic', 'pdf': os.path.abspath(pdf),
            'bytes': os.path.getsize(pdf), 'pngs': pngs, 'warnings': warnings,
            'font_cjk': font_paths.get('cjk'), 'font_latin': font_paths.get('latin'),
            'pages': len(pages)}


def _find_text_from_p(p):
    buf = []
    for n in p:
        tag = _local(n)
        if tag in ('r', 'fld'):
            t = n.find('a:t', NS)
            buf.append((t.text or '') if t is not None else '')
        elif tag == 'br':
            buf.append('\n')
        elif tag == 'tab':
            buf.append('\t')
    return ''.join(buf)


if __name__ == '__main__':
    import argparse, json
    ap = argparse.ArgumentParser()
    ap.add_argument('--pptx', required=True)
    ap.add_argument('--pdf', required=True)
    ap.add_argument('--png-dir')
    a = ap.parse_args()
    print(json.dumps(schematic_render(a.pptx, a.pdf, a.png_dir), ensure_ascii=False, indent=1))
