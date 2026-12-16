#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OOXML schematic preview: fallback-only approximation, never an Office render.

Imported lazily by ppt_edit.render_deck only when no real renderer is
available. Text-fit estimation lives in ppt_edit so the normal pipeline never
loads this module (or Pillow).
"""
import os, sys

sys.dont_write_bytecode = True

from ppt_edit import (Pkg, NS, p_text, shape_ph, shape_box, slide_list, effective_placeholder_box, tables_of)

_FONT_CANDIDATES = [ '/usr/share/fonts/truetype/fonts-japanese-gothic.ttf',
    '/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc', '/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc',
    '/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf', ]
_FONTS = {}
def _find_font():
    import glob
    for p in _FONT_CANDIDATES:
        if os.path.exists(p):
            return p
    for pat in ('*CJK*', '*cjk*', '*wqy*', '*zenhei*', '*DejaVuSans*'):
        hits = [h for h in sorted(glob.glob('/usr/share/fonts/**/' + pat, recursive=True))
                if h.lower().endswith(('.ttf', '.ttc', '.otf'))]
        if hits:
            return hits[0]
    return None
def _font(px, path):
    from PIL import ImageFont
    k = (path, px)
    if k not in _FONTS:
        _FONTS[k] = ImageFont.truetype(path, px) if path else ImageFont.load_default()
    return _FONTS[k]
def _wrap(draw, text, font, max_w):
    lines = []
    for para in (text or '').split('\n'):
        if not para:
            lines.append('')
            continue
        cur = ''
        for ch in para:
            if cur and draw.textlength(cur + ch, font=font) > max_w:
                lines.append(cur.rstrip())
                cur = ch if ch != ' ' else ''
            else:
                cur += ch
        if cur:
            lines.append(cur.rstrip())
    return lines or ['']
def _explicit_sz(sp, default):
    r = sp.find('p:txBody/a:p/a:r/a:rPr', NS)
    if r is not None and r.get('sz'):
        try:
            return float(r.get('sz')) / 100.0
        except ValueError:
            pass
    return default
def schematic_render(pptx, pdf, png_dir=None):
    """Deterministic schematic raster preview + PDF (clearly labelled)."""
    try:
        from PIL import Image, ImageDraw
    except Exception as exc:
        return {'status': 'error', 'reason': 'Pillow unavailable: ' + type(exc).__name__}
    pkg = Pkg(pptx)
    slides = slide_list(pkg)
    if not slides:
        return {'status': 'error', 'reason': 'no slides'}
    sz = pkg.xml('ppt/presentation.xml').find('p:sldSz', NS)
    if sz is None:
        return {'status': 'error', 'reason': 'slide size missing'}
    SW, SH = int(sz.get('cx')), int(sz.get('cy'))
    W, H = 1280, max(1, int(round(1280 * SH / SW)))
    scale, px_pt = W / SW, 1280 / (SW / 12700.0)
    font_path = _find_font()
    pages, warnings = [], []
    if png_dir:
        os.makedirs(png_dir, exist_ok=True)
    for si, s in enumerate(slides, 1):
        im = Image.new('RGB', (W, H), '#FFFFFF')
        draw = ImageDraw.Draw(im)
        part, root = s['part'], pkg.xml(s['part'])
        for sp in root.findall('.//p:sp', NS):
            text = p_text(sp)
            if not text.strip():
                continue
            ph_type, _ = shape_ph(sp)
            box = effective_placeholder_box(pkg, part, sp) or shape_box(sp)
            if box is None:
                continue
            x, y = int(round(box[0] * scale)), int(round(box[1] * scale))
            w, h = max(1, int(round(box[2] * scale))), max(1, int(round(box[3] * scale)))
            pt = _explicit_sz(sp, 36.0 if ph_type in ('title', 'ctrTitle') else 24.0)
            font = _font(max(8, int(round(pt * px_pt))), font_path)
            lines = _wrap(draw, text, font, max(8, w - 12))
            lh = pt * px_pt * 1.22
            if len(lines) * lh > h - 2:
                warnings.append({'slide': si, 'kind': 'text_overflow', 'needed_px': round(len(lines) * lh, 1), 'available_px': h})
            cy = y + 4
            for ln in lines:
                draw.text((x + 6, cy), ln, font=font, fill='#111827')
                cy += int(round(lh))
        for t in tables_of(pkg, part):
            x, y = int(round(t['bbox'][0] * scale)), int(round(t['bbox'][1] * scale))
            cx, cyf = int(round(t['bbox'][2] * scale)), int(round(t['bbox'][3] * scale))
            rows, widths, heights = t['rows'], t['col_widths'], t['row_heights']
            ncols = len(rows[0]) if rows else 0
            if len(widths) != ncols or not all(widths):
                widths = [cx // max(1, ncols)] * max(1, ncols)
            if sum(heights) <= 0:
                heights = [cyf // max(1, len(rows))] * len(rows)
            font = _font(max(8, int(round(12 * px_pt))), font_path)
            lh, y0 = 12 * px_pt * 1.22, y
            for ri, row in enumerate(rows):
                row_h, x0 = max(1, int(round(heights[ri] * scale))), x
                for ci, cell in enumerate(row):
                    col_w = max(1, int(round(widths[ci] * scale)))
                    fill = '#E8F0FE' if ri == 0 else ('#F8FAFC' if ri % 2 == 0 else '#FFFFFF')
                    draw.rectangle([x0, y0, x0 + col_w - 1, y0 + row_h - 1], fill=fill, outline='#8A94A6', width=1)
                    lines = _wrap(draw, cell, font, max(8, col_w - 6))
                    if len(lines) * lh > row_h - 2:
                        warnings.append({'slide': si, 'kind': 'table_cell_overflow', 'row': ri + 1, 'col': ci + 1})
                    cyy = y0 + max(0, int(round((row_h - len(lines) * lh) / 2)))
                    for ln in lines:
                        lw = draw.textlength(ln, font=font)
                        draw.text((x0 + max(0, int(round((col_w - lw) / 2))), cyy), ln, font=font, fill='#1F2937')
                        cyy += int(round(lh))
                    x0 += col_w
                y0 += row_h
        draw.text((12, H - 20), 'OOXML schematic preview - not an Office rendering', fill='#6B7280', font=_font(14, font_path))
        pages.append(im)
        if png_dir:
            im.save(os.path.join(png_dir, 'page-%02d.png' % si), 'PNG')
    os.makedirs(os.path.dirname(os.path.abspath(pdf)), exist_ok=True)
    pages[0].save(pdf, 'PDF', resolution=96.0, save_all=True, append_images=pages[1:])
    pngs = [os.path.join(png_dir, 'page-%02d.png' % i) for i in range(1, len(pages) + 1)] if png_dir else []
    return {'status': 'ok', 'method': 'ooxml-schematic', 'pdf': os.path.abspath(pdf),
            'bytes': os.path.getsize(pdf), 'pngs': pngs, 'warnings': warnings, 'font': font_path, 'pages': len(pages)}

if __name__ == '__main__':
    import argparse, json
    ap = argparse.ArgumentParser()
    ap.add_argument('--pptx', required=True)
    ap.add_argument('--pdf', required=True)
    ap.add_argument('--png-dir')
    a = ap.parse_args()
    print(json.dumps(schematic_render(a.pptx, a.pdf, a.png_dir), ensure_ascii=False, indent=1))



