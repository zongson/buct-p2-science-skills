#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PNG round-trip, FreeType-backed rasterizer and preview checks (imported by unify.py).

Standard library only for the main path; PIL (FreeType) or matplotlib.ft2font
are the optional glyph engines. fontTools (optional) is used when present to
read installed font names and character coverage; when it is absent the engine
falls back to pure PIL/metric-free font discovery so a standard Linux box with
DejaVu/Noto fonts still rasterizes text.
"""
import base64
import hashlib
import math
import os
import re
import shutil
import struct
import subprocess
import tempfile
import zlib

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"


def local(tag):
    return tag.split("}", 1)[1] if "}" in tag else tag


def fmt(v):
    return ("%.4f" % v).rstrip("0").rstrip(".")


def parse_vb(text):
    return [float(p) for p in re.split(r"[\s,]+", text.strip()) if p != ""]


def viewbox(root):
    vb = root.get("viewBox")
    if vb:
        parts = parse_vb(vb)
        if len(parts) == 4:
            return parts
    return [0.0, 0.0, float(root.get("width")), float(root.get("height"))]


def use_href(el):
    return el.get("{%s}href" % XLINK_NS) or el.get("href") or ""


def _texts(root):
    out = []

    def walk(el, inside):
        inside = inside or local(el.tag) == "symbol"
        if not inside and local(el.tag) == "text":
            out.append(el)
        for ch in el:
            walk(ch, inside)
    walk(root, False)
    return out


def _stage_tf_of_text(svg_root, target):
    """Device-space transform of the nearest stage ancestor (document coords)."""
    tf0 = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)
    found = {"tf": tf0}

    def walk(el, tf):
        for ch in el:
            t = local(ch.tag)
            if t in ("defs", "symbol"):
                continue
            tf2 = compose_tf(tf, ch)
            if ch is target:
                found["tf"] = tf
                return True
            if walk(ch, tf2):
                return True
        return False
    for stage in svg_root.iter():
        if local(stage.tag) == "g" and "stage" in (stage.get("class") or "").split():
            if walk(stage, compose_tf(IDENT, stage)):
                break
    return found["tf"]


def text_ink_signature(svg_root):
    out = []
    for t in _texts(svg_root):
        txt = " ".join("".join(t.itertext()).split())
        if not txt:
            continue
        size = _len(t.get("font-size"), 16.0)
        x, y = _len(t.get("x"), 0.0), _len(t.get("y"), 0.0)
        tf = _stage_tf_of_text(svg_root, t)
        dx, dy = apply_pt(tf, (x, y))
        x, y = dx, dy
        anchor = t.get("text-anchor", "start")
        widths = []
        for c in txt:
            if c == " ":
                widths.append(0.3 * size)
            elif ord(c) > 0x2e80:
                widths.append(1.04 * size)
            else:
                widths.append(0.6 * size)
        adv = sum(widths)
        x0 = x - (adv / 2 if anchor == "middle" else (adv if anchor == "end" else 0))
        out.append({"text": txt, "size": size, "x": x, "y": y, "anchor": anchor,
                    "widths": widths, "x0": x0, "fill": parse_color(t.get("fill")),
                    "box": (x0 - 0.3 * size, y - 1.05 * size, x0 + adv + 0.3 * size, y + 0.3 * size)})
    return out


def edge_elems(root):
    out = []

    def walk(el, inside):
        inside = inside or local(el.tag) in ("symbol", "defs")
        if not inside and local(el.tag) == "path" and el.get("d") is not None and \
                (el.get("id") or "").startswith("edge"):
            out.append(el)
        for ch in el:
            walk(ch, inside)
    walk(root, False)
    return out


# ------------------------------------------------------------------ PNG I/O

class Png:
    """Decoded 8-bit, non-interlaced PNG: rows of RGB triples."""
    __slots__ = ("w", "h", "px")

    def __init__(self, w, h, px):
        self.w, self.h, self.px = w, h, px

    def at(self, x, y):
        o = (y * self.w + x) * 3
        return self.px[o], self.px[o + 1], self.px[o + 2]


def png_size(path):
    if not os.path.exists(path):
        return None
    with open(path, "rb") as f:
        head = f.read(24)
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def _decode_png_data(data):
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    pos, idat, w, h, bpp = 8, bytearray(), None, None, None
    while pos + 8 <= len(data):
        ln, typ = struct.unpack(">I4s", data[pos:pos + 8])
        body = data[pos + 8:pos + 8 + ln]
        if typ == b"IHDR":
            w, h, depth, ct, _, _, inter = struct.unpack(">IIBBBBB", body[:13])
            if depth != 8 or inter != 0 or ct not in (2, 6):
                return None
            bpp = {2: 3, 6: 4}[ct]
        elif typ == b"IDAT":
            idat += body
        elif typ == b"IEND":
            break
        pos += 12 + ln
    if not w:
        return None
    try:
        raw = zlib.decompress(bytes(idat))
    except zlib.error:
        return None
    stride = w * bpp
    if len(raw) < (stride + 1) * h:
        return None
    px = bytearray(w * h * 3)
    prev = bytearray(stride)
    p = 0
    for y in range(h):
        ft = raw[p]
        line = bytearray(raw[p + 1:p + 1 + stride])
        p += 1 + stride
        if ft == 1:
            for i in range(bpp, stride):
                line[i] = (line[i] + line[i - bpp]) & 255
        elif ft == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 255
        elif ft == 3:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 255
        elif ft == 4:
            for i in range(stride):
                a = line[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = line[i - bpp] if i >= bpp else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 255
        elif ft != 0:
            return None
        o = y * w * 3
        if bpp == 3:
            px[o:o + w * 3] = line
        else:
            for x in range(w):
                px[o + x * 3:o + x * 3 + 3] = line[x * 4:x * 4 + 3]
        prev = line
    return Png(w, h, px)


def read_png(path):
    try:
        data = open(path, "rb").read()
    except OSError:
        return None
    return _decode_png_data(data)


def decode_png_bytes(data):
    return _decode_png_data(data)


def write_png(path, w, h, px):
    raw = bytearray()
    stride = w * 3
    for y in range(h):
        raw.append(0)
        raw += px[y * stride:(y + 1) * stride]

    def chunk(t, b):
        return len(b).to_bytes(4, "big") + t + b + (zlib.crc32(t + b) & 0xffffffff).to_bytes(4, "big")

    data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", w.to_bytes(4, "big") + h.to_bytes(4, "big") + bytes([8, 2, 0, 0, 0]))
    data += chunk(b"IDAT", zlib.compress(bytes(raw), 6)) + chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(data)


# ------------------------------------------------------------------ geometry

NAMED = {"black": (0, 0, 0), "white": (255, 255, 255), "red": (255, 0, 0), "green": (0, 128, 0),
         "blue": (0, 0, 255), "gray": (128, 128, 128), "grey": (128, 128, 128), "none": None,
         "transparent": None, "silver": (192, 192, 192), "navy": (0, 0, 128),
         "teal": (0, 128, 128), "orange": (255, 165, 0), "yellow": (255, 255, 0),
         "purple": (128, 0, 128), "maroon": (128, 0, 0), "olive": (128, 128, 0), "lime": (0, 255, 0),
         "aqua": (0, 255, 255), "fuchsia": (255, 0, 255)}
IDENT = (1.0, 0.0, 0.0, 1.0, 0.0, 0.0)


def parse_color(s):
    if not s:
        return None
    s = s.strip().lower()
    if s in NAMED:
        return NAMED[s]
    m = re.fullmatch(r"#([0-9a-f]{3}|[0-9a-f]{6})", s)
    if m:
        h = m.group(1)
        if len(h) == 3:
            h = "".join(c * 2 for c in h)
        return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))
    m = re.fullmatch(r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*(?:,\s*([\d.]+)\s*)?\)", s)
    if m:
        return tuple(int(float(m.group(i))) for i in (1, 2, 3))
    return None


def parse_transform(s):
    """-> list of affine matrices (a b c d e f) for translate, scale, rotate,
    skewX, skewY, matrix (SVG applies them left to right)."""
    out = []
    for name, args in re.findall(r"(\w+)\s*\(([^)]*)\)", s or ""):
        v = [float(x) for x in re.split(r"[\s,]+", args.strip()) if x]
        if name == "translate":
            n = [1, 0, 0, 1, v[0], v[1] if len(v) > 1 else 0]
        elif name == "scale":
            n = [v[0], 0, 0, v[1] if len(v) > 1 else v[0], 0, 0]
        elif name == "rotate":
            a = math.radians(v[0])
            cs, sn = math.cos(a), math.sin(a)
            n = [cs, sn, -sn, cs, 0, 0]
            if len(v) >= 3:
                n = mat_mul(mat_mul((1, 0, 0, 1, v[1], v[2]), n), (1, 0, 0, 1, -v[1], -v[2]))
        elif name == "skewX":
            n = [1, 0, math.tan(math.radians(v[0])), 1, 0, 0]
        elif name == "skewY":
            n = [1, math.tan(math.radians(v[0])), 0, 1, 0, 0]
        elif name == "matrix" and len(v) == 6:
            n = v
        else:
            raise ValueError("unsupported transform %s" % name)
        out.append(tuple(float(x) for x in n))
    return out


def mat_mul(m, n):
    """m after n (apply n first)."""
    a, b, c, d, e, f = m
    A, B, C, D, E, F = n
    return (a * A + c * B, b * A + d * B, a * C + c * D, b * C + d * D, a * E + c * F + e, b * E + d * F + f)


def compose_tf(tf, el):
    for m in parse_transform(el.get("transform")):
        tf = mat_mul(tf, m)
    return tf


def apply_pt(tf, p):
    a, b, c, d, e, f = tf
    x, y = p
    return (a * x + c * y + e, b * x + d * y + f)


def invert(tf):
    a, b, c, d, e, f = tf
    det = a * d - b * c
    if abs(det) < 1e-12:
        return None
    return (d / det, -b / det, -c / det, a / det, (c * f - d * e) / det, (b * e - a * f) / det)


def _num(v, default=0.0):
    if v is None or v == "":
        return default
    return float(str(v).replace("px", ""))


def _len(v, default):
    if v is None or v == "":
        return default
    s = str(v).strip()
    if s.endswith("%"):
        try:
            return float(s[:-1]) / 100.0 * default
        except ValueError:
            return default
    try:
        return float(s.replace("px", ""))
    except ValueError:
        return default


def interp_style(el, inh):
    st = dict(inh)
    for k in ("fill", "fill-rule", "stroke", "stroke-width", "stroke-linecap", "stroke-linejoin",
              "stroke-miterlimit", "stroke-dasharray", "stroke-opacity", "fill-opacity", "opacity",
              "font-size", "font-family", "font-weight", "font-style", "text-anchor",
              "marker-start", "marker-mid", "marker-end", "color"):
        if el.get(k) is not None:
            st[k] = el.get(k)
    if el.get("style"):
        for kv in el.get("style").split(";"):
            if ":" in kv:
                k, v = kv.split(":", 1)
                st[k.strip()] = v.strip()
    return st


def _opacity(st, key, default=1.0):
    v = st.get(key)
    if v is None:
        v = st.get("opacity")
    try:
        return max(0.0, min(1.0, default if v is None else float(v)))
    except ValueError:
        return default


def parse_path(d, tf):
    """Flatten a path d into [(points, closed), ...] in device space."""
    toks = re.findall(r"[a-zA-Z]|[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?", d or "")
    i = 0
    cmd = None
    cx = cy = sx = sy = 0.0
    subs, cur = [], []
    closed = False

    def flush():
        nonlocal cur, closed
        if cur:
            subs.append((cur, closed))
        cur, closed = [], False

    def cubic(p0, p1, p2, p3, n=16):
        for k in range(1, n + 1):
            t = k / n
            mt = 1 - t
            cur.append((mt ** 3 * p0[0] + 3 * mt * mt * t * p1[0] + 3 * mt * t * t * p2[0] + t ** 3 * p3[0],
                        mt ** 3 * p0[1] + 3 * mt * mt * t * p1[1] + 3 * mt * t * t * p2[1] + t ** 3 * p3[1]))

    def quad(p0, p1, p2, n=12):
        for k in range(1, n + 1):
            t = k / n
            mt = 1 - t
            cur.append((mt * mt * p0[0] + 2 * mt * t * p1[0] + t * t * p2[0],
                        mt * mt * p0[1] + 2 * mt * t * p1[1] + t * t * p2[1]))

    def arc(p0, rx, ry, rot, large, sweep, p1, n=16):
        x1, y1 = p0
        x2, y2 = p1
        rx, ry = abs(rx), abs(ry)
        if rx == 0 or ry == 0 or (x1 == x2 and y1 == y2):
            cur.append(p1)
            return
        phi = math.radians(rot)
        cp, sp_ = math.cos(phi), math.sin(phi)
        dx, dy = (x1 - x2) / 2, (y1 - y2) / 2
        xd, yd = cp * dx + sp_ * dy, -sp_ * dx + cp * dy
        lam = xd * xd / (rx * rx) + yd * yd / (ry * ry)
        if lam > 1:
            rx *= math.sqrt(lam); ry *= math.sqrt(lam)
        num = rx * rx * ry * ry - rx * rx * yd * yd - ry * ry * xd * xd
        den = rx * rx * yd * yd + ry * ry * xd * xd
        co = math.sqrt(max(0.0, num / den)) if den else 0.0
        if bool(large) == bool(sweep):
            co = -co
        cxd, cyd = co * rx * yd / ry, -co * ry * xd / rx
        ccx = cp * cxd - sp_ * cyd + (x1 + x2) / 2
        ccy = sp_ * cxd + cp * cyd + (y1 + y2) / 2
        a1 = math.atan2((yd - cyd) / ry, (xd - cxd) / rx)
        a2 = math.atan2((-yd - cyd) / ry, (-xd - cxd) / rx)
        da = a2 - a1
        if sweep and da < 0:
            da += 2 * math.pi
        if not sweep and da > 0:
            da -= 2 * math.pi
        for k in range(1, n + 1):
            a = a1 + da * k / n
            cur.append((ccx + rx * math.cos(a) * cp - ry * math.sin(a) * sp_,
                        ccy + rx * math.cos(a) * sp_ + ry * math.sin(a) * cp))

    last_ctrl = None
    last_cmd = None
    while i < len(toks):
        if toks[i].isalpha():
            cmd = toks[i]; i += 1
            if cmd in "Zz":
                closed = True
                flush()
                cx, cy = sx, sy
                last_ctrl = None
                last_cmd = "Z"
                continue
        elif cmd is None:
            raise ValueError("bad path data")
        try:
            need = {"M": 2, "L": 2, "T": 2, "H": 1, "V": 1, "C": 6, "S": 4, "Q": 4, "A": 7}[cmd.upper()]
        except KeyError:
            raise ValueError("unsupported path command %r" % cmd)
        try:
            nums = [float(t) for t in toks[i:i + need]]
        except ValueError:
            raise ValueError("bad path data")
        if len(nums) < need:
            raise ValueError("bad path data")
        i += need
        up = cmd.upper()
        rel_ = cmd.islower()
        bx, by = (cx, cy) if rel_ else (0.0, 0.0)
        if up == "M":
            flush()
            p = (bx + nums[0], by + nums[1])
            cur.append(p); cx, cy = p; sx, sy = p
            cmd = "l" if rel_ else "L"
            last_ctrl = None
            last_cmd = "M"
            continue
        if up in ("L", "T"):
            p = (bx + nums[-2], by + nums[-1])
        elif up == "C":
            p = (bx + nums[4], by + nums[5])
        elif up == "S":
            p = (bx + nums[2], by + nums[3])
        elif up == "Q":
            p = (bx + nums[2], by + nums[3])
        elif up == "A":
            p = (bx + nums[5], by + nums[6])
        else:
            p = None
        if up == "L":
            cur.append(p); cx, cy = p; last_ctrl = None
        elif up == "H":
            cx = (cx + nums[0]) if rel_ else nums[0]; cur.append((cx, cy)); last_ctrl = None
        elif up == "V":
            cy = (cy + nums[0]) if rel_ else nums[0]; cur.append((cx, cy)); last_ctrl = None
        elif up == "C":
            p1, p2 = (bx + nums[0], by + nums[1]), (bx + nums[2], by + nums[3])
            cubic((cx, cy), p1, p2, p); last_ctrl = p2; cx, cy = p
        elif up == "S":
            p1 = (2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]) if last_ctrl and last_cmd in ("C", "S") else (cx, cy)
            p2 = (bx + nums[0], by + nums[1])
            cubic((cx, cy), p1, p2, p); last_ctrl = p2; cx, cy = p
        elif up == "Q":
            p1 = (bx + nums[0], by + nums[1])
            quad((cx, cy), p1, p); last_ctrl = p1; cx, cy = p
        elif up == "T":
            p1 = (2 * cx - last_ctrl[0], 2 * cy - last_ctrl[1]) if last_ctrl and last_cmd in ("Q", "T") else (cx, cy)
            quad((cx, cy), p1, p); last_ctrl = p1; cx, cy = p
        elif up == "A":
            arc((cx, cy), nums[0], nums[1], nums[2], int(nums[3]), int(nums[4]), p)
            cx, cy = p; last_ctrl = None
        last_cmd = up
    flush()
    return [([apply_pt(tf, pt) for pt in sp], cl) for sp, cl in subs]


class Canvas:
    """RGB canvas with alpha compositing; fills through scanline crossings."""

    def __init__(self, w, h):
        self.w, self.h = w, h
        self.px = bytearray([255]) * (w * h * 3)

    def blend(self, x, y, color, alpha, clip=True):
        if alpha <= 0:
            return
        if not clip:
            x, y = min(max(x, 0), self.w - 1), min(max(y, 0), self.h - 1)
        if not (0 <= x < self.w and 0 <= y < self.h):
            return
        o = (y * self.w + x) * 3
        for k in range(3):
            self.px[o + k] = int(self.px[o + k] * (1 - alpha) + color[k] * alpha)

    def fill_poly(self, pts, color, alpha=1.0):
        if len(pts) < 3 or color is None or alpha <= 0:
            return
        ys = [p[1] for p in pts]
        y0, y1 = max(0, int(math.floor(min(ys) - 0.5))), min(self.h - 1, int(math.ceil(max(ys))))
        n = len(pts)
        for y in range(y0, y1 + 1):
            yc = y + 0.5
            xs = []
            for k in range(n):
                (x1, y1_), (x2, y2_) = pts[k], pts[(k + 1) % n]
                if (y1_ <= yc < y2_) or (y2_ <= yc < y1_):
                    xs.append(x1 + (yc - y1_) * (x2 - x1) / (y2_ - y1_))
            xs.sort()
            for k in range(0, len(xs) - 1, 2):
                xa, xb = xs[k], xs[k + 1]
                for x in range(max(0, int(math.floor(xa - 0.5))), min(self.w, int(math.ceil(xb)))):
                    if xa <= x + 0.5 < xb:
                        self.blend(x, y, color, alpha)
                    elif xa <= x + 0.75 and x + 0.25 < xb:
                        self.blend(x, y, color, 0.25 * alpha)

    def fill_contours(self, contours, color, alpha=1.0):
        contours = [c for c in contours if len(c) >= 3]
        if not contours or color is None or alpha <= 0:
            return
        ys = [p[1] for c in contours for p in c]
        xs_all = [p[0] for c in contours for p in c]
        y0, y1 = max(0, int(math.floor(min(ys) - 0.5))), min(self.h - 1, int(math.ceil(max(ys))))
        x0, x1 = max(0, int(math.floor(min(xs_all) - 0.5))), min(self.w - 1, int(math.ceil(max(xs_all))))
        for y in range(y0, y1 + 1):
            yc = y + 0.5
            xs = []
            for c in contours:
                n = len(c)
                for k in range(n):
                    (x1_, y1_), (x2_, y2_) = c[k], c[(k + 1) % n]
                    if (y1_ <= yc < y2_) or (y2_ <= yc < y1_):
                        xs.append(x1_ + (yc - y1_) * (x2_ - x1_) / (y2_ - y1_))
            xs.sort()
            for k in range(0, len(xs) - 1, 2):
                xa, xb = xs[k], xs[k + 1]
                for x in range(max(x0, int(math.floor(xa - 0.5))), min(x1, int(math.ceil(xb))) + 1):
                    if xa <= x + 0.5 < xb:
                        self.blend(x, y, color, alpha)

    def stroke_polyline(self, pts, color, width, closed=False, alpha=1.0, cap="butt", join="miter", miterlimit=4.0):
        if color is None or width <= 0 or alpha <= 0 or len(pts) < 2:
            return
        hw = width / 2.0
        pts = list(pts)
        if closed:
            pts = pts + [pts[0]]
        n = len(pts)
        for i in range(1, n - 1):
            px, py = pts[i - 1]
            x, y = pts[i]
            nx, ny = pts[i + 1]
            d1x, d1y = x - px, y - py
            d2x, d2y = nx - x, ny - y
            l1, l2 = math.hypot(d1x, d1y), math.hypot(d2x, d2y)
            if l1 == 0 or l2 == 0:
                continue
            ux, uy = d1x / l1, d1y / l1
            vx, vy = d2x / l2, d2y / l2
            cross = ux * vy - uy * vx
            if join == "round":
                self.disc(x, y, hw, color, alpha)
                continue
            if join == "bevel" or abs(cross) > 0.99:
                continue
            dot = ux * vx + uy * vy
            if dot < 0:
                self.disc(x, y, hw, color, alpha)
                continue
            cos_half = math.sqrt(max(1e-12, (1 + dot) / 2))
            mlen = hw / cos_half
            if mlen > miterlimit * hw:
                continue
            ox_, oy_ = vx - ux, vy - uy
            ol = math.hypot(ox_, oy_) or 1.0
            bx, by = x + ox_ / ol * mlen, y + oy_ / ol * mlen
            self.fill_poly([(x, y), (x + uy * hw, y - ux * hw), (bx, by)], color, alpha)
            self.fill_poly([(x, y), (x - uy * hw, y + ux * hw), (bx, by)], color, alpha)
        for (x1, y1), (x2, y2) in zip(pts, pts[1:]):
            self._seg(x1, y1, x2, y2, color, width, alpha)
        if cap == "round" and not closed:
            for (x1, y1) in (pts[0], pts[-1]):
                self.disc(x1, y1, hw, color, alpha)
        elif cap == "square" and not closed:
            for idx in (0, n - 1):
                (xa, ya) = pts[idx]
                (xb, yb) = pts[1] if idx == 0 else pts[-2]
                ln = math.hypot(xb - xa, yb - ya) or 1
                ux, uy = (xa - xb) / ln, (ya - yb) / ln
                self._seg(xa, ya, xa + ux * hw, ya + uy * hw, color, width, alpha)

    def _seg(self, x1, y1, x2, y2, color, width, alpha):
        dx, dy = x2 - x1, y2 - y1
        ln = math.hypot(dx, dy)
        if ln == 0:
            return
        hw = width / 2.0
        nx, ny = -dy / ln * hw, dx / ln * hw
        self.fill_poly([(x1 + nx, y1 + ny), (x2 + nx, y2 + ny), (x2 - nx, y2 - ny), (x1 - nx, y1 - ny)],
                       color, alpha)

    def disc(self, cx, cy, r, color, alpha=1.0, n=24):
        if r <= 0 or color is None or alpha <= 0:
            return
        self.fill_poly([(cx + r * math.cos(2 * math.pi * k / n), cy + r * math.sin(2 * math.pi * k / n))
                        for k in range(n)], color, alpha)

    def save(self, path):
        write_png(path, self.w, self.h, self.px)

    def blit_alpha(self, bx0, by0, gw, gh, cov, color, alpha, mapc):
        """Composite an 8-bit glyph coverage bitmap: bitmap pixel (row r, col c)
        covers the parallelogram with top-left (bx0, by0) + c*(m00, m10) +
        r*(m01, m11) where mapc = (m00, m10, m01, m11) is bitmap px -> device px."""
        if not cov or color is None or alpha <= 0:
            return
        m00, m10, m01, m11 = mapc
        det = m00 * m11 - m01 * m10
        if abs(det) < 1e-12:
            return
        i00, i10, i01, i11 = m11 / det, -m10 / det, -m01 / det, m00 / det
        xs = [bx0 + m00 * gx + m01 * gy for gx in (0, gw) for gy in (0, gh)]
        ys = [by0 + m10 * gx + m11 * gy for gx in (0, gw) for gy in (0, gh)]
        x0 = max(0, int(math.floor(min(xs))))
        x1 = min(self.w - 1, int(math.ceil(max(xs))))
        y0 = max(0, int(math.floor(min(ys))))
        y1 = min(self.h - 1, int(math.ceil(max(ys))))
        for y in range(y0, y1 + 1):
            dy = y + 0.5 - by0
            row_r = i11 * dy
            for x in range(x0, x1 + 1):
                dx = x + 0.5 - bx0
                gx = i00 * dx + i01 * dy
                gy = i10 * dx + row_r
                if 0 <= gx < gw and 0 <= gy < gh:
                    c = cov[int(gy) * gw + int(gx)] / 255.0
                    if c > 0.02:
                        self.blend(x, y, color, alpha * min(1.0, c))


# ------------------------------------------------------------------ fonts

FONT_EXTS = (".ttf", ".otf", ".ttc", ".otc")
WEIGHT_WORDS = {"thin": 100, "extralight": 200, "ultralight": 200, "light": 300, "regular": 400, "normal": 400,
                "book": 400, "roman": 400, "medium": 500, "semibold": 600, "demibold": 600, "bold": 700,
                "extrabold": 800, "ultrabold": 800, "black": 900, "heavy": 900}
FALLBACK_FAMILIES = ["Arial", "Segoe UI", "Liberation Sans", "DejaVu Sans", "Helvetica",
                     "Noto Sans SC", "Source Han Sans SC", "Microsoft YaHei", "SimHei", "SimSun",
                     "Noto Serif SC", "DengXian", "Arial Unicode MS",
                     "Noto Sans CJK SC", "Noto Sans CJK JP", "Noto Sans CJK TC", "Noto Sans CJK HK",
                     "Source Han Sans", "AR PL UMing CN", "AR PL UMing TW", "WenQuanYi Zen Hei",
                     "sans-serif"]

# codepoints used to fingerprint a face's .notdef ("tofu") glyph: they are
# unassigned/private-use so a font that maps any of them maps a real outline
# only by accident, which keeps the probe conservative.
TOFU_PROBE_CODEPOINTS = (0x10FFFF, 0x10FFFE, 0xFFFE, 0xFFFF, 0xE000, 0xE001, 0xF0000, 0xF0001)

# bump when the face-index cache format or discovery rules change, so a cache
# written by an older/less capable engine is ignored instead of reused.
_FONT_CACHE_VERSION = 2
GENERIC = {"sans-serif": ["Arial", "Helvetica", "Liberation Sans", "DejaVu Sans", "Noto Sans", "Segoe UI"],
           "serif": ["Times New Roman", "Times", "Liberation Serif", "DejaVu Serif", "Noto Serif", "Georgia"],
           "monospace": ["Courier New", "Courier", "DejaVu Sans Mono", "Consolas", "Liberation Mono"]}


def _system_font_dirs():
    dirs = [os.path.join(os.path.dirname(os.path.abspath(__file__)), "fonts")]
    if os.environ.get("UNIFY_FONT_DIR"):
        dirs.append(os.environ["UNIFY_FONT_DIR"])
    if os.name == "nt":
        windir = os.environ.get("WINDIR", r"C:\Windows")
        dirs += [os.path.join(windir, "Fonts"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "Windows", "Fonts")]
    else:
        dirs += ["/usr/share/fonts", "/usr/local/share/fonts", "/Library/Fonts", "/System/Library/Fonts",
                 os.path.expanduser("~/.fonts"), os.path.expanduser("~/.local/share/fonts")]
    return [d for d in dirs if d and os.path.isdir(d)]


def _module_available(name):
    """True when `name` can be imported, WITHOUT importing it (so the probe
    itself needs no import statement and leaves no unused binding)."""
    import importlib.util
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001
        return False


def font_dirs_and_files(extra=None):
    """(dirs, files): --font-dir may name a directory or a single font file;
    both are accepted and the standard system font dirs are always included."""
    dirs = _system_font_dirs()
    files = []
    if extra:
        for part in ([extra] if isinstance(extra, str) else list(extra)):
            if part and os.path.isdir(part):
                dirs.append(part)
            elif part and os.path.isfile(part) and part.lower().endswith(FONT_EXTS):
                files.append(part)
    seen = set()
    uniq = []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            uniq.append(d)
    return uniq, files


def _style_weight(style, family=""):
    """CSS weight inferred from a font's subfamily/style name."""
    toks = re.split(r"[^a-z0-9]+", (style or "").lower())
    best = None
    for t in toks:
        if t in WEIGHT_WORDS:
            best = WEIGHT_WORDS[t]
    if best is not None:
        return best
    low = style.lower()
    if "bold" in low:
        return 700
    if "light" in low:
        return 300
    return 400


class FontEngine:
    """Glyph engine over locally installed fonts (plus --font-dir): PIL's
    FreeType binding when installed (fast), else matplotlib's ft2font. kind is
    None when neither is importable -> built-in 5x7 ASCII glyphs only.

    Face discovery is fontTools-based when fontTools is importable (it reads
    the real family/style names and the exact character table). When fontTools
    is missing the engine still works: faces are enumerated with PIL itself
    (``ImageFont.truetype(path, size, index=i)`` + ``getname()``) and glyph
    coverage is verified per character by rasterizing the glyph and comparing
    against the face's ``.notdef`` (tofu) bitmap. A standard Linux image with
    DejaVu/Noto fonts therefore rasterizes CJK/lowercase text without
    fontTools.
    """

    def __init__(self, extra_dir=None):
        self.kind = None
        self.files = []
        self._index = None
        self._cmap = {}        # fontTools: {(path, index): set(codepoints)}
        self._cov = {}         # PIL: {(path, index, ch): bool}
        self._tofu = {}        # PIL: {(path, index): sha1 or None}
        self._cache = {}
        self._pil = {}
        self.used_fonts = []
        self.used_font_files = []
        self.font_fallbacks = []
        self._fallback_keys = set()
        self.engine_note = ""
        dirs, extra_files = font_dirs_and_files(extra_dir)
        for d in dirs:
            for root, _, files in os.walk(d):
                for fn in files:
                    if fn.lower().endswith(FONT_EXTS):
                        self.files.append(os.path.join(root, fn))
        for f in extra_files:
            self.files.append(f)
        self.files = sorted(set(self.files))
        if _module_available("PIL"):
            try:
                from PIL import features
                if features.check("freetype2"):
                    self.kind = "pil"
            except Exception:  # noqa: BLE001
                self.kind = None
        if self.kind is None and _module_available("matplotlib.ft2font"):
            self.kind = "ft2font"
        self._has_fonttools = _module_available("fontTools.ttLib")
        if self.kind is not None and not self._has_fonttools:
            self.engine_note = ("fontTools unavailable; faces enumerated with %s and glyph "
                                "coverage verified against each face's .notdef bitmap" % self.kind)

    def _cache_path(self):
        key = "|".join(self.files)
        h = hashlib.sha1(key.encode("utf-8")).hexdigest()[:16]
        return os.path.join(tempfile.gettempdir(), "scientific-series-unify-fontindex-%s.json" % h)

    def _stamp(self):
        stamp = [int(os.path.getmtime(p)) for p in self.files]
        if os.name == "nt":
            stamp = [int(os.path.getmtime(p) // 60) for p in self.files]
        return stamp

    def faces(self):
        """[(path, face-index, family-lower, style-lower, weight)]. fontTools
        results are cached per font-file list (font files rarely change) so
        repeated runs skip the table scan; the PIL enumeration is cheap enough
        to rebuild per run."""
        if self._index is not None:
            return self._index
        self._index = []
        if self._has_fonttools:
            if self._faces_fonttools():
                return self._index
        for path in self.files:
            try:
                for fi, fam, style, weight in self._pil_face_info(path):
                    self._index.append((path, fi, fam.lower(), style.lower(), weight))
            except Exception:  # noqa: BLE001
                continue
        return self._index

    def _faces_fonttools(self):
        """Populate self._index from fontTools, using the on-disk cache when
        the file mtimes match. Returns True when the index is usable."""
        cp = self._cache_path()
        try:
            import json as _json
            cached = _json.load(open(cp, encoding="utf-8"))
            if cached.get("v") != _FONT_CACHE_VERSION or cached.get("files") != self._stamp() \
                    or not cached.get("index"):
                cached = None
        except Exception:  # noqa: BLE001
            cached = None
        if cached:
            self._index = [(f[0], f[1], f[2].lower(), f[3].lower(), f[4]) for f in cached["index"]]
            for k, v in cached["cmap"].items():
                path, _, idx = k.rpartition("|")
                self._cmap[(path, int(idx))] = set(v)
            return True
        if not _module_available("fontTools.ttLib"):
            self._has_fonttools = False
            return False
        self._cmap = {}
        for path in self.files:
            try:
                for fi, fam, style, weight in self._face_info(path):
                    self._index.append((path, fi, fam.lower(), style.lower(), weight))
            except Exception:  # noqa: BLE001
                continue
        try:
            import json as _json
            if self._index:
                _json.dump({"v": _FONT_CACHE_VERSION, "files": self._stamp(), "index": self._index,
                            "cmap": {"%s|%d" % k: sorted(v) for k, v in self._cmap.items()}},
                           open(cp, "w", encoding="utf-8"))
        except Exception:  # noqa: BLE001
            pass
        return True

    # ---- fontTools face metadata
    def _tt_cmap(self, f):
        if "cmap" not in f:
            return set()
        try:
            tables = f["cmap"].tables
            for t in tables:
                if t.isUnicode() and t.format in (4, 12) and len(t.cmap) > 0:
                    return set(t.cmap.keys())
            for t in tables:
                if t.cmap:
                    return set(t.cmap.keys())
        except Exception:  # noqa: BLE001
            pass
        return set()

    def _face_info(self, path):
        from fontTools.ttLib import TTFont, TTCollection
        out = []
        low = path.lower()
        if low.endswith((".ttc", ".otc")):
            try:
                fonts = list(TTCollection(path, lazy=True).fonts)
            except Exception:  # noqa: BLE001
                fonts = []
        else:
            fonts = [TTFont(path, lazy=True)]
        for i, f in enumerate(fonts):
            name = f["name"]
            # CSS-matching family name: the legacy family (nameID 1) is what
            # browsers and the OS use for 'Arial' vs 'Arial Narrow' vs
            # 'Arial Rounded MT Bold'; the typographic family (16) is only a
            # fallback. Style comes from the subfamily (17 then 2).
            fam = name.getDebugName(1) or name.getDebugName(16) or os.path.basename(path)
            style = name.getDebugName(17) or ""
            rec2 = (name.getDebugName(2) or "Regular").lower()
            if not style:
                bits = []
                if "bold" in rec2:
                    bits.append("Bold")
                if "italic" in rec2 or "oblique" in rec2:
                    bits.append("Italic")
                style = " ".join(bits) or "Regular"
            if not style or all(w.lower() in ("regular", "italic", "oblique", "bold") for w in style.split()):
                bits = []
                if "bold" in rec2:
                    bits.append("Bold")
                if "italic" in rec2 or "oblique" in rec2:
                    bits.append("Italic")
                style = " ".join(bits) or style or "Regular"
            weight = 700 if "bold" in style.lower() else (300 if "light" in style.lower() else 400)
            try:
                weight = int(f["OS/2"].usWeightClass)
            except Exception:  # noqa: BLE001
                pass
            self._cmap[(path, i)] = self._tt_cmap(f)
            out.append((i, fam, style, weight))
        return out

    # ---- PIL face metadata (fontTools-free path)
    def _pil_face_info(self, path):
        """Enumerate faces with PIL alone: real family/style names via
        ``getname()``. A .ttc/.otc exposes one face per index; the SC (Simplified
        Chinese) face of NotoSansCJK-Regular.ttc, for instance, is index 2 and
        is requested ahead of the JP/TC/HK faces through the ordered fallback
        list, so a generic CJK request resolves to the SC face first."""
        from PIL import ImageFont
        out = []
        low = path.lower()
        count = 12 if low.endswith((".ttc", ".otc")) else 1
        for i in range(count):
            try:
                f = ImageFont.truetype(path, 12, index=i)
            except Exception:  # noqa: BLE001
                break
            fam = style = ""
            try:
                fam, style = f.getname()
            except Exception:  # noqa: BLE001
                pass
            fam = (fam or "").strip() or os.path.splitext(os.path.basename(path))[0]
            style = (style or "").strip() or "Regular"
            out.append((i, fam, style, _style_weight(style, fam)))
        return out

    def _prefix_matches(self, prefix):
        """Faces whose family name equals `prefix` (case-insensitive). Variant
        families ('Arial Narrow', 'Arial Rounded MT Bold') are only matched
        by their own full name, never by 'Arial'."""
        prefix = (prefix or "").strip().lower()
        return [f for f in self.faces() if f[2].strip().lower() == prefix]

    def _style_of(self, f):
        return f[3] + " " + f[2]

    def _pil_font(self, face, size):
        from PIL import ImageFont
        key = (face[0], face[1], int(size))
        if key not in self._pil:
            self._pil[key] = ImageFont.truetype(face[0], size=max(1, int(size)), index=face[1])
        return self._pil[key]

    @staticmethod
    def _mask_has_ink(raw, size):
        if not raw or size[0] <= 0 or size[1] <= 0:
            return False
        return any(raw)

    def _tofu_signature(self, face):
        """sha1 of the face's .notdef ('tofu') bitmap at the coverage-probe
        size, or None when no probe codepoint draws ink (e.g. a blank .notdef)."""
        key = (face[0], face[1])
        if key in self._tofu:
            return self._tofu[key]
        font = self._pil_font(face, 100)
        sig = None
        for cp in TOFU_PROBE_CODEPOINTS:
            try:
                m = font.getmask(chr(cp))
                raw = bytes(m)
            except Exception:  # noqa: BLE001
                continue
            if self._mask_has_ink(raw, m.size):
                sig = hashlib.sha1(raw).hexdigest()
                break
        self._tofu[key] = sig
        return sig

    def _pil_has_glyph(self, face, ch):
        key = (face[0], face[1], ch)
        if key in self._cov:
            return self._cov[key]
        ok = False
        try:
            font = self._pil_font(face, 100)
            m = font.getmask(ch)
            raw = bytes(m)
            ok = self._mask_has_ink(raw, m.size)
            if ok:
                tofu = self._tofu_signature(face)
                if tofu is not None and hashlib.sha1(raw).hexdigest() == tofu:
                    ok = False
        except Exception:  # noqa: BLE001
            ok = False
        self._cov[key] = ok
        return ok

    def has_glyph(self, face, ch):
        cm = self._cmap.get((face[0], face[1]))
        if cm:
            return ord(ch) in cm
        if self.kind == "pil":
            return self._pil_has_glyph(face, ch)
        return True

    def _note_use(self, f):
        famkey = "%s/%s" % (f[2], f[3])
        if famkey not in self.used_fonts:
            self.used_fonts.append(famkey)
        if f[0] not in self.used_font_files:
            self.used_font_files.append(f[0])

    def _note_fallback(self, requested, f):
        want = [(n or "").strip().lower() for n in requested if (n or "").strip()]
        if f[2].strip().lower() in want:
            return
        key = (tuple(want), f[2], f[3], f[0])
        if key in self._fallback_keys:
            return
        self._fallback_keys.add(key)
        self.font_fallbacks.append({
            "requested": list(requested),
            "used_family": f[2], "used_style": f[3], "used_file": f[0],
            "reason": ("requested font-family not installed; fell back to an installed face "
                       "that covers the required characters")})

    def _select(self, families, weight, italic, ch):
        """Face for `ch`: the first requested family that has the glyph,
        else the fallback list in order. Variant families ('Arial Narrow')
        match only their own name. No generator: plain indexed loop for
        deterministic behaviour across Python builds."""
        rules = []
        i = 0
        while i < len(families) + len(FALLBACK_FAMILIES):
            nm = families[i] if i < len(families) else FALLBACK_FAMILIES[i - len(families)]
            low = (nm or "").lower()
            if low and low not in rules:
                rules.append(low)
            i += 1
        k = 0
        while k < len(rules):
            group = self._prefix_matches(rules[k])
            if group:
                scored = []
                for f in group:
                    it = "italic" in self._style_of(f) or "oblique" in self._style_of(f)
                    scored.append((abs(f[4] - weight) + (0 if it == italic else 1000), f[0], f))
                scored.sort(key=lambda t: (t[0], t[1]))
                for _, __, f in scored:
                    if self.has_glyph(f, ch):
                        self._note_fallback(families, f)
                        return f
            k += 1
        return None

    def choose(self, families, weight, italic):
        for fam in families:
            cands = self._prefix_matches(fam)
            if not cands:
                continue
            cands.sort(key=lambda f: abs(f[4] - weight) + (
                0 if ("italic" in self._style_of(f) or "oblique" in self._style_of(f)) == italic else 1000))
            return cands[0]
        return None

    def glyph(self, families, weight, italic, ch, size, px_size):
        """(advance user units, coverage or None, gw, gh, ox, oy): (ox, oy) is the
        bitmap top-left relative to the baseline-start pen, in pixels."""
        face = self._select(families, weight, italic, ch)
        if face is None:
            raise ValueError("no installed font has a glyph for %r (requested font-family %s); "
                             "install a font or pass --font-dir" % (ch, families))
        self._note_use(face)
        if ch.isspace():
            if self.kind == "pil":
                adv = self._pil_font(face, max(1, px_size)).getlength(ch)
            else:
                adv = size * 0.28
            return adv / px_size * size, None, 0, 0, 0, 0
        if self.kind == "pil":
            font = self._pil_font(face, px_size)
            adv = font.getlength(ch)
            asc, desc = font.getmetrics()
            pad = 24
            gw, gh = max(1, int(math.ceil(adv)) + 2), max(1, asc + desc + 2)
            from PIL import Image, ImageDraw
            im = Image.new("L", (gw + 2 * pad, gh + 2 * pad), 0)
            ImageDraw.Draw(im).text((pad, pad), ch, fill=255, font=font)
            bbox = im.getbbox()
            if bbox:
                crop = im.crop(bbox)
                gw, gh = crop.size
                cov = list(crop.tobytes())
                # PIL draws the text box with its top at 'pad' (default 'la'
                # anchor: ascender top + left); the baseline sits at
                # pad + ascender. Report the bitmap top relative to the
                # baseline so the caller's pen position is a baseline point.
                ox, oy = bbox[0] - pad, bbox[1] - pad - asc
            else:
                cov, gw, gh, ox, oy = [0], 1, 1, 0, 0
            return adv / px_size * size, cov, gw, gh, ox, oy
        if self.kind == "ft2font":
            import matplotlib.ft2font as ft
            key = ("ft", face[0], face[1])
            if key not in self._cache:
                self._cache[key] = ft.FT2Font(face[0], hinting_factor=1)
            f = self._cache[key]
            f.set_size(px_size, 72)
            g = f.load_char(ord(ch), flags=ft.LoadFlags.NO_HINTING)
            adv = g.horiAdvance / 64.0
            # matplotlib >= 3.10 removed Glyph.as_array(); render the single
            # glyph into the font's bitmap buffer and read it back instead (the
            # same grayscale bitmap as_array() returned).
            f.clear()
            f.set_text(ch, 0, 0)
            f.draw_glyphs_to_bitmap()
            im = f.get_image()
            gw, gh = int(im.shape[1]), int(im.shape[0])
            if gw <= 1 or gh <= 1 or not im.any():
                return adv / px_size * size, None, 0, 0, 0, 0
            # bitmap top-left relative to the baseline-start pen: the bitmap
            # offset x equals horiBearingX, and the top sits horiBearingY above
            # the baseline.
            ox = f.get_bitmap_offset()[0] / 64.0
            oy = -(g.horiBearingY / 64.0)
            cov = im[:, :gw].astype("uint8").flatten().tolist()
            return adv / px_size * size, cov, gw, gh, ox, oy
        raise ValueError("unknown glyph engine")


def _families(st):
    raw = st.get("font-family") or "sans-serif"
    out = []
    for part in raw.split(","):
        nm = part.strip().strip("'\"").strip()
        if not nm:
            continue
        if nm.lower() in GENERIC:
            out += GENERIC[nm.lower()]
        else:
            out.append(nm)
    return out or GENERIC["sans-serif"]


def _weight(st):
    raw = str(st.get("font-weight") or "normal").strip().lower()
    if raw in ("normal", "bold"):
        return 400 if raw == "normal" else 700
    if raw in WEIGHT_WORDS:
        return WEIGHT_WORDS[raw]
    try:
        return int(raw)
    except ValueError:
        return 400


GLYPHS = {
    "0": ["01110", "10001", "10011", "10101", "11001", "10001", "01110"],
    "1": ["00100", "01100", "00100", "00100", "00100", "00100", "01110"],
    "2": ["01110", "10001", "00001", "00010", "00100", "01000", "11111"],
    "3": ["11111", "00010", "00100", "00010", "00001", "10001", "01110"],
    "4": ["00010", "00110", "01010", "10010", "11111", "00010", "00010"],
    "5": ["11111", "10000", "11110", "00001", "00001", "10001", "01110"],
    "6": ["00110", "01000", "10000", "11110", "10001", "10001", "01110"],
    "7": ["11111", "00001", "00010", "00100", "01000", "01000", "01000"],
    "8": ["01110", "10001", "10001", "01110", "10001", "10001", "01110"],
    "9": ["01110", "10001", "10001", "01111", "00001", "00010", "01100"],
    "A": ["01110", "10001", "10001", "11111", "10001", "10001", "10001"],
    "B": ["11110", "10001", "10001", "11110", "10001", "10001", "11110"],
    "C": ["01110", "10001", "10000", "10000", "10000", "10001", "01110"],
    "D": ["11110", "10001", "10001", "10001", "10001", "10001", "11110"],
    "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
    "F": ["11111", "10000", "10000", "11110", "10000", "10000", "10000"],
    "G": ["01110", "10001", "10000", "10111", "10001", "10001", "01110"],
    "H": ["10001", "10001", "10001", "11111", "10001", "10001", "10001"],
    "I": ["01110", "00100", "00100", "00100", "00100", "00100", "01110"],
    "J": ["00111", "00010", "00010", "00010", "00010", "10010", "01100"],
    "K": ["10001", "10010", "10100", "11000", "10100", "10010", "10001"],
    "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
    "M": ["10001", "11011", "10101", "10101", "10001", "10001", "10001"],
    "N": ["10001", "11001", "10101", "10011", "10001", "10001", "10001"],
    "O": ["01110", "10001", "10001", "10001", "10001", "10001", "01110"],
    "P": ["11110", "10001", "10001", "11110", "10000", "10000", "10000"],
    "Q": ["01110", "10001", "10001", "10001", "10101", "10010", "01101"],
    "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
    "S": ["01111", "10000", "10000", "01110", "00001", "00001", "11110"],
    "T": ["11111", "00100", "00100", "00100", "00100", "00100", "00100"],
    "U": ["10001", "10001", "10001", "10001", "10001", "10001", "01110"],
    "V": ["10001", "10001", "10001", "10001", "10001", "01010", "00100"],
    "W": ["10001", "10001", "10001", "10101", "10101", "11011", "10001"],
    "X": ["10001", "10001", "01010", "00100", "01010", "10001", "10001"],
    "Y": ["10001", "10001", "01010", "00100", "00100", "00100", "00100"],
    "Z": ["11111", "00001", "00010", "00100", "01000", "10000", "11111"],
    "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
    ".": ["00000", "00000", "00000", "00000", "00000", "00110", "00110"],
    ",": ["00000", "00000", "00000", "00000", "00110", "00100", "01000"],
    "/": ["00001", "00010", "00010", "00100", "01000", "01000", "10000"],
    "_": ["00000", "00000", "00000", "00000", "00000", "00000", "11111"],
    "(": ["00010", "00100", "01000", "01000", "01000", "00100", "00010"],
    ")": ["01000", "00100", "00010", "00010", "00010", "00100", "01000"],
    " ": ["00000"] * 7,
    "%": ["11001", "11010", "00010", "00100", "01000", "01011", "10011"],
    "+": ["00000", "00100", "00100", "11111", "00100", "00100", "00000"],
    "=": ["00000", "00000", "11111", "00000", "11111", "00000", "00000"],
    ":": ["00000", "00110", "00110", "00000", "00110", "00110", "00000"],
    "?": ["01110", "10001", "00001", "00010", "00100", "00000", "00100"],
    "&": ["01100", "10010", "10100", "01000", "10101", "10010", "01101"],
    "*": ["00000", "00100", "10101", "01110", "10101", "00100", "00000"],
    "<": ["00010", "00100", "01000", "10000", "01000", "00100", "00010"],
    ">": ["01000", "00100", "00010", "00001", "00010", "00100", "01000"],
}

def _ascii_glyph(ch, size):
    """Built-in 5x7 glyph; lowercase Latin has no glyphs and raises."""
    if "a" <= ch <= "z":
        raise ValueError("built-in ASCII font has no lowercase glyphs (%r): a glyph engine (PIL with "
                         "FreeType, or matplotlib) or a browser is required for faithful mixed-case "
                         "previews" % ch)
    if ch in GLYPHS:
        rows = GLYPHS[ch]
    elif ch.upper() in GLYPHS and ch.upper() != ch:
        rows = GLYPHS[ch.upper()]
    else:
        rows = GLYPHS["?"]
    scale = size / 7.0
    return rows, 6 * scale


def _round_rect_pts(x, y, w, h, rx, ry, n=4):
    rx = min(rx, w / 2)
    ry = min(ry, h / 2)
    pts = []
    for cx, cy, a0 in ((x + w - rx, y + ry, -90), (x + w - rx, y + h - ry, 0),
                       (x + rx, y + h - ry, 90), (x + rx, y + ry, 180)):
        for k in range(n + 1):
            a = math.radians(a0 + 90 * k / n)
            pts.append((cx + rx * math.cos(a), cy + ry * math.sin(a)))
    return pts


def _tokenize_points(s):
    v = [float(t) for t in re.split(r"[\s,]+", (s or "").strip()) if t]
    return [(v[i], v[i + 1]) for i in range(0, len(v) - 1, 2)]


class Rasterizer:
    """SVG -> Canvas. Device space = root viewBox scaled to (w, h) pixels."""

    def __init__(self, svg_root, font_engine=None, font_dir=None):
        self.root = svg_root
        self.vb = viewbox(svg_root)
        self.w = max(1, int(round(self.vb[2])))
        self.h = max(1, int(round(self.vb[3])))
        self.canvas = Canvas(self.w, self.h)
        self.ids = {el.get("id"): el for el in svg_root.iter() if el.get("id")}
        self.fe = font_engine if font_engine is not None else FontEngine(font_dir)
        self.warnings = []
        self.font_log = []
        self.used_fonts = set()
        self.sx = self.w / (self.vb[2] or 1.0)
        self.sy = self.h / (self.vb[3] or 1.0)

    def _sf(self, tf):
        return math.sqrt(abs(tf[0] * tf[3] - tf[1] * tf[2]))

    def _url_id(self, v):
        m = re.search(r"url\(\s*#([^)\s]+)\s*\)", v or "")
        return m.group(1) if m else None

    # ---- markers
    def _draw_marker(self, ref, anchor, ang, st, tf, reverse=False):
        mk = self.ids.get(ref)
        if mk is None or local(mk.tag) != "marker":
            return
        orient = str(mk.get("orient") or "0")
        if orient in ("auto", "auto-start-reverse"):
            if orient == "auto-start-reverse" and reverse:
                ang += math.pi
        else:
            try:
                ang += math.radians(float(orient.replace("deg", "")))
            except ValueError:
                pass
        mw = _len(mk.get("markerWidth"), 3.0)
        mh = _len(mk.get("markerHeight"), 3.0)
        units = mk.get("markerUnits") or "strokeWidth"
        mvb = parse_vb(mk.get("viewBox")) if mk.get("viewBox") else [0.0, 0.0, mw, mh]
        refx = _len(mk.get("refX"), 0.0)
        refy = _len(mk.get("refY"), 0.0)
        if units == "strokeWidth":
            # marker viewport side in device px = markerWidth * stroke-width
            # (user units of the referencing element) * |scale(tf)|
            sw = float(st.get("stroke-width", 1) or 1) * self._sf(tf)
            W, H = mw * sw, mh * sw
        else:
            W, H = mw * self.sx, mh * self.sy
        sx = W / (mvb[2] or 1.0)
        sy = H / (mvb[3] or 1.0)
        ca, sa = math.cos(ang), math.sin(ang)
        # marker-local (x, y) -> device: anchor + R * (s * ((x - refx), (y - refy)))
        # plus viewBox origin shift
        m = (ca * sx, sa * sx, -sa * sy, ca * sy,
             anchor[0] - (ca * sx * (refx - mvb[0]) - sa * sy * (refy - mvb[1])),
             anchor[1] - (sa * sx * (refx - mvb[0]) + ca * sy * (refy - mvb[1])))
        # marker artwork never inherits the referencing element's marker-*
        # properties (otherwise a path inside a marker re-triggers itself)
        mst = dict(st)
        for kk in ("marker-start", "marker-mid", "marker-end"):
            mst.pop(kk, None)
        for ch in mk:
            self.visit(ch, m, mst)

    # ---- leaves
    def draw_leaf(self, el, tf, st):
        tag = local(el.tag)
        fillv = st.get("fill", "black")
        fill = None
        if fillv and not fillv.startswith("url("):
            fill = parse_color(fillv)
        elif fillv and fillv.startswith("url("):
            self.warnings.append("gradient/pattern fill on <%s> not supported" % tag)
        strokev = st.get("stroke", "none")
        stroke = parse_color(strokev) if strokev and not strokev.startswith("url(") else None
        if strokev and strokev.startswith("url("):
            self.warnings.append("gradient/pattern stroke on <%s> not supported" % tag)
        fa = _opacity(st, "fill-opacity")
        sa = _opacity(st, "stroke-opacity")
        sf = self._sf(tf)
        try:
            sw = float(st.get("stroke-width", 1) or 1) * sf
        except ValueError:
            sw = sf
        cap = st.get("stroke-linecap", "butt") or "butt"
        join = st.get("stroke-linejoin", "miter") or "miter"
        try:
            miterlimit = float(st.get("stroke-miterlimit", 4) or 4)
        except ValueError:
            miterlimit = 4.0
        dash = st.get("stroke-dasharray")
        cv = self.canvas
        if tag == "rect":
            x, y = _num(el.get("x")), _num(el.get("y"))
            w, h = _num(el.get("width")), _num(el.get("height"))
            if w <= 0 or h <= 0:
                return
            rx = max(0.0, _num(el.get("rx"), _num(el.get("ry"))))
            ry = max(0.0, _num(el.get("ry"), rx))
            if rx > 0 or ry > 0:
                pts = [apply_pt(tf, p) for p in _round_rect_pts(x, y, w, h, rx, ry)]
            else:
                pts = [apply_pt(tf, p) for p in [(x, y), (x + w, y), (x + w, y + h), (x, y + h)]]
            cv.fill_poly(pts, fill, fa)
            cv.stroke_polyline(pts, stroke, sw, closed=True, alpha=sa, cap=cap, join=join, miterlimit=miterlimit)
        elif tag in ("circle", "ellipse"):
            cx, cy = _num(el.get("cx")), _num(el.get("cy"))
            rx = _num(el.get("r"), _num(el.get("rx")))
            ry = _num(el.get("r"), _num(el.get("ry")))
            n = max(24, int(min(180, 2 * math.pi * max(rx, ry) * sf)))
            pts = [apply_pt(tf, (cx + rx * math.cos(2 * math.pi * i / n), cy + ry * math.sin(2 * math.pi * i / n)))
                   for i in range(n)]
            cv.fill_poly(pts, fill, fa)
            cv.stroke_polyline(pts, stroke, sw, closed=True, alpha=sa, cap=cap, join=join, miterlimit=miterlimit)
        elif tag == "line":
            pts = [apply_pt(tf, (_num(el.get("x1")), _num(el.get("y1")))),
                   apply_pt(tf, (_num(el.get("x2")), _num(el.get("y2"))))]
            self._stroke([pts], stroke, sw, sa, cap, join, miterlimit, dash, tf)
        elif tag in ("polyline", "polygon"):
            pts = [apply_pt(tf, p) for p in _tokenize_points(el.get("points"))]
            if tag == "polygon":
                cv.fill_poly(pts, fill, fa)
                if len(pts) > 1:
                    self._stroke([pts], stroke, sw, sa, cap, join, miterlimit, dash, tf)
            else:
                self._stroke([pts], stroke, sw, sa, cap, join, miterlimit, dash, tf)
        elif tag == "path":
            subs = parse_path(el.get("d", ""), tf)
            if fill is not None:
                if (st.get("fill-rule") or "nonzero") == "evenodd" and len(subs) > 1:
                    cv.fill_contours([s[0] for s in subs], fill, fa)
                else:
                    for sub, _ in subs:
                        cv.fill_poly(sub, fill, fa)
            self._stroke([s[0] for s in subs], stroke, sw, sa, cap, join, miterlimit, dash, tf)
            for kind in ("start", "mid", "end"):
                ref = self._url_id(st.get("marker-" + kind))
                if not ref:
                    continue
                sp = [s[0] for s in subs if len(s[0]) >= 2]
                if not sp:
                    continue
                if kind == "start":
                    p, qq = sp[0][0], sp[0][1]
                    self._draw_marker(ref, p, math.atan2(qq[1] - p[1], qq[0] - p[0]), st, tf, reverse=False)
                elif kind == "end":
                    p, qq = sp[-1][-2], sp[-1][-1]
                    # the reference point of the marker (refX/refY) is placed
                    # at the path END, pointing along the incoming tangent
                    self._draw_marker(ref, qq, math.atan2(qq[1] - p[1], qq[0] - p[0]), st, tf, reverse=False)
                else:
                    for pts_ in sp:
                        mid = len(pts_) // 2
                        p, qq = pts_[mid - 1], pts_[mid]
                        self._draw_marker(ref, p, math.atan2(qq[1] - p[1], qq[0] - p[0]), st, tf, reverse=False)
        else:
            raise ValueError("unsupported element <%s>" % tag)

    def _stroke(self, polylines, stroke, sw, sa, cap, join, miterlimit, dash, tf):
        if stroke is None or sw <= 0 or sa <= 0:
            return
        cv = self.canvas
        if dash and dash != "none":
            try:
                dl = [float(v) for v in re.split(r"[\s,]+", dash.strip()) if v]
            except ValueError:
                dl = []
            if dl and any(v > 0 for v in dl):
                sc = self._sf(tf)
                dl = [v * sc for v in dl]
                if len(dl) % 2:
                    dl = dl * 2
                for pl in polylines:
                    if len(pl) < 2:
                        continue
                    curd = [pl[0]]
                    idx, remaining, on = 0, dl[0], True
                    for (x1, y1), (x2, y2) in zip(pl, pl[1:]):
                        segl = math.hypot(x2 - x1, y2 - y1)
                        pos = 0.0
                        while segl and segl - pos > remaining:
                            pos += remaining
                            t = pos / segl
                            pt = (x1 + (x2 - x1) * t, y1 + (y2 - y1) * t)
                            curd.append(pt)
                            if on and len(curd) >= 2:
                                cv.stroke_polyline(curd, stroke, sw, alpha=sa, cap=cap, join=join,
                                                   miterlimit=miterlimit)
                            idx = (idx + 1) % len(dl)
                            remaining = dl[idx]
                            on = not on
                            curd = [pt]
                        remaining -= segl - pos
                        curd.append((x2, y2))
                    if on and len(curd) >= 2:
                        cv.stroke_polyline(curd, stroke, sw, alpha=sa, cap=cap, join=join, miterlimit=miterlimit)
                return
        for pl in polylines:
            cv.stroke_polyline(pl, stroke, sw, closed=False, alpha=sa, cap=cap, join=join, miterlimit=miterlimit)

    # ---- text
    def _draw_text(self, el, tf, st):
        cv = self.canvas
        # a rendered text element is already positioned by its parent stage
        # transform; tf maps the stage's local coordinates to the canvas, and
        # x/y of the <text> are in these local coordinates, so nothing else
        # is added here. (The previous version double-applied the stage
        # offset: tf * (x, y) moved the glyphs by one stage transform.)
        fams = _families(st)
        weight = _weight(st)
        italic = "italic" in str(st.get("font-style") or "").lower() or "oblique" in str(st.get("font-style") or "").lower()
        fillv = st.get("fill", "black")
        if (fillv or "").startswith("url("):
            self.warnings.append("gradient text fill not supported")
            fill = None
        else:
            fill = parse_color(fillv if fillv else "black")
        if fill is None and not (fillv or "").startswith("url("):
            fill = (0, 0, 0)
        fa = _opacity(st, "fill-opacity")
        fe = self.fe
        use_ft = fe is not None and fe.kind is not None
        pen_x = _num(el.get("x")) + _num(el.get("dx"), 0.0)
        line_y = _num(el.get("y")) + _num(el.get("dy"), 0.0)
        anchor = st.get("text-anchor", "start")
        sf_dev = self._sf(tf)
        inv = invert(tf)
        # collect (tspan-or-None, text) in document order
        nodes = []

        def grab(node, t_st):
            if node.text:
                nodes.append((node, t_st, node.text))
            for ch in node:
                if local(ch.tag) == "tspan":
                    grab(ch, interp_style(ch, t_st))
                elif local(ch.tag) not in ("title", "desc"):
                    grab(ch, t_st)
                if ch.tail:
                    nodes.append((None, t_st, ch.tail))

        grab(el, st)
        for node, t_st, text in nodes:
            if node is not None and node is not el:
                if node.get("x") is not None or node.get("y") is not None:
                    pen_x = _num(node.get("x"), pen_x) + _num(node.get("dx"), 0.0)
                    line_y = _num(node.get("y"), line_y) + _num(node.get("dy"), 0.0)
                else:
                    pen_x += _num(node.get("dx"), 0.0)
                    line_y += _num(node.get("dy"), 0.0)
                anchor = t_st.get("text-anchor", anchor)
            text = re.sub(r"\s+", " ", text)
            if not text:
                continue
            size = _len(t_st.get("font-size"), 16.0)
            # split into visible runs; whitespace is measured but not drawn
            glyphs = []  # (advance, drawable)
            adv = 0.0
            for ch in text:
                if ch.isspace():
                    a = 0.28 * size if use_ft else 6 * size / 7.0
                    glyphs.append((a, None))
                    adv += a
                    continue
                if use_ft:
                    a, cov, gw, gh, ox, oy = fe.glyph(fams, weight, italic, ch, size, size * sf_dev)
                    glyphs.append((a, (cov, gw, gh, ox, oy)))
                else:
                    rows, a = _ascii_glyph(ch, size)
                    glyphs.append((a, ("rows", rows)))
                adv += a
            if use_ft:
                self.used_fonts.update(fe.used_fonts)
            start = pen_x - (adv / 2 if anchor == "middle" else (adv if anchor == "end" else 0))
            cx = start
            for a, g in glyphs:
                if g is None:
                    cx += a
                    continue
                if use_ft:
                    cov, gw, gh, ox, oy = g
                    if cov is None or inv is None:
                        cx += a
                        continue
                    # PIL anchors the glyph top at the baseline passed to
                    # draw.text(), so the bitmap top-left (ox, oy) is relative
                    # to the pen position at the BASELINE: glyph top-left in
                    # user space = (cx + ox/sf, line_y - ascender + oy/sf).
                    # oy already includes the minus-ascender shift, so the
                    # pen point for the bitmap is simply (cx + ox/sf, line_y).
                    bx0, by0 = apply_pt(tf, (cx + ox / sf_dev, line_y + oy / sf_dev))
                    # bitmap (c, r) -> device: (bx0, by0) + (c, r) * inv(1,0)/sf_dev ... i.e.
                    # device offset for one bitmap column = inv(1,0)/sf_dev ; let mapc be
                    # the matrix from BITMAP px to DEVICE px
                    m00, m10, m01, m11 = inv[0] / sf_dev, inv[1] / sf_dev, inv[2] / sf_dev, inv[3] / sf_dev
                    cv.blit_alpha(bx0, by0, gw, gh, cov, fill, fa, (m00, m10, m01, m11))
                else:
                    rows = g[1]
                    scale = size / 7.0
                    for ry_, row in enumerate(rows):
                        for rx_, bit in enumerate(row):
                            if bit != "1":
                                continue
                            x0s, y0s = cx + rx_ * scale, line_y - 7 * scale + ry_ * scale
                            pts = [apply_pt(tf, (x0s, y0s)), apply_pt(tf, (x0s + scale, y0s)),
                                   apply_pt(tf, (x0s + scale, y0s + scale)), apply_pt(tf, (x0s, y0s + scale))]
                            cv.fill_poly(pts, fill, fa)
                cx += a
            if use_ft and text.strip():
                self.font_log.append({"text": text, "size": size})
            pen_x = cx

    def visit(self, el, tf, inh):
        tag = local(el.tag)
        st = interp_style(el, inh)
        if tag in ("defs", "symbol", "title", "desc", "metadata", "style", "mask",
                   "linearGradient", "radialGradient", "pattern", "filter", "marker", "clipPath",
                   "textPath", "switch", "foreignObject"):
            return
        if tag == "image":
            href = (el.get("{%s}href" % "http://www.w3.org/1999/xlink") or el.get("href") or "")
            if href.startswith("data:image/png;base64,"):
                im = decode_png_bytes(base64.b64decode(href.split(",", 1)[1]))
                if im is None:
                    self.warnings.append("embedded <image> is not an 8-bit PNG; skipped")
                    return
                x, y = _num(el.get("x")), _num(el.get("y"))
                w, h = _num(el.get("width"), im.w), _num(el.get("height"), im.h)
                for py_ in range(im.h):
                    for px_ in range(im.w):
                        col = im.at(px_, py_)
                        p = apply_pt(tf, (x + px_ * w / im.w, y + py_ * h / im.h))
                        self.canvas.blend(int(p[0]), int(p[1]), col, 1.0, clip=False)
            else:
                self.warnings.append("external/non-PNG <image> not rendered")
            return
        if tag == "svg" and el is not self.root:
            x, y = _num(el.get("x")), _num(el.get("y"))
            w, h = _len(el.get("width"), 0), _len(el.get("height"), 0)
            uses = [u for u in el.iter() if local(u.tag) == "use"]
            sym = self.ids.get(use_href(uses[0]).lstrip("#")) if uses else None
            if el.get("viewBox"):
                nvb = parse_vb(el.get("viewBox"))
            elif sym is not None and sym.get("viewBox"):
                nvb = parse_vb(sym.get("viewBox"))
            else:
                nvb = [0.0, 0.0, w or 1.0, h or 1.0]
            if not w or not h:
                w, h = nvb[2], nvb[3]
            sx, sy = w / (nvb[2] or 1.0), h / (nvb[3] or 1.0)
            tf2 = compose_tf(tf, el)
            tf2 = mat_mul(tf2, (sx, 0, 0, sy, x - nvb[0] * sx, y - nvb[1] * sy))
            for ch in el:
                self.visit(ch, tf2, st)
            return
        if tag in ("g", "a"):
            tf2 = compose_tf(tf, el)
            for ch in el:
                self.visit(ch, tf2, st)
            return
        if tag == "use":
            target = self.ids.get(use_href(el).lstrip("#"))
            if target is None:
                raise ValueError("use references missing id")
            tf2 = compose_tf(tf, el)
            tf2 = mat_mul(tf2, (1, 0, 0, 1, _num(el.get("x")), _num(el.get("y"))))
            if local(target.tag) == "symbol":
                # A <use> of a <symbol> without width/height takes the symbol's
                # viewBox as its own viewport: the symbol content is drawn in
                # the user space of the referencing element (the nested <svg>
                # that already carries the slot's x/y/width/height scale).
                # tf2 is the nested-svg slot transform: slot(user units) ->
                # device. Symbol content is in the symbol viewBox user units,
                # so the identity mapping applies, shifted by the viewBox
                # origin (kept for non-zero viewBox origins).
                nvb = parse_vb(target.get("viewBox") or "0 0 1 1")
                tfb = mat_mul(tf2, (1.0, 0.0, 0.0, 1.0, -nvb[0], -nvb[1]))
                for ch in target:
                    self.visit(ch, tfb, st)
            else:
                self.visit(target, tf2, st)
            return
        if tag == "text":
            self._draw_text(el, tf, st)
            return
        self.draw_leaf(el, compose_tf(tf, el), st)

    def run(self, png_path):
        tf0 = (self.sx, 0, 0, self.sy, -self.vb[0] * self.sx, -self.vb[1] * self.sy)
        self.canvas.px[:] = bytes([255]) * (self.w * self.h * 3)
        for ch in self.root:
            self.visit(ch, tf0, {})
        self.canvas.save(png_path)
        return list(self.warnings)


# ---------------------------------------------------------------- checks

def icon_ink_colours(svg_root):
    out = set()
    for sym in svg_root.iter():
        if local(sym.tag) != "symbol":
            continue
        for e in sym.iter():
            for k in ("fill", "stroke"):
                v = e.get(k)
                if v is None:
                    continue
                c = parse_color(v)
                if c is not None:
                    out.add(c)
    return sorted(out)


def icon_stage_tf(svg_root, sx, sy, vb):
    out = {}
    root_tf = (sx, 0, 0, sy, -vb[0] * sx, -vb[1] * sy)

    def walk(el, tf):
        for ch in el:
            t = local(ch.tag)
            if t in ("defs", "symbol"):
                continue
            tf2 = compose_tf(tf, ch)
            if t == "g" and "stage" in (ch.get("class") or "").split():
                out[id(ch)] = (ch, tf2)
            walk(ch, tf2)
    walk(svg_root, root_tf)
    return out


def icon_boxes(svg_root, png_w, png_h):
    """[(icon, stage_tf, box_px(x0,y0,x1,y1), stage)] for every nested icon."""
    vb = viewbox(svg_root)
    sx, sy = png_w / (vb[2] or 1.0), png_h / (vb[3] or 1.0)
    st = icon_stage_tf(svg_root, sx, sy, vb)
    out = []
    for gid, (g, tf) in st.items():
        for ch in g:
            if local(ch.tag) == "svg" and (ch.get("id") or "").startswith("icon-"):
                ix, iy = _num(ch.get("x")), _num(ch.get("y"))
                iw, ih = _len(ch.get("width"), 0), _len(ch.get("height"), 0)
                corners = [apply_pt(tf, p) for p in ((ix, iy), (ix + iw, iy), (ix + iw, iy + ih), (ix, iy + ih))]
                box = (min(p[0] for p in corners), min(p[1] for p in corners),
                       max(p[0] for p in corners), max(p[1] for p in corners))
                out.append((ch, tf, box, g))
    return out


def colour_near(rgb, colours, tol=36):
    for cr, cg, cb in colours:
        if abs(rgb[0] - cr) + abs(rgb[1] - cg) + abs(rgb[2] - cb) <= tol:
            return True
    return False


def png_check_icons(svg_root, png):
    """Each icon's ink colour must appear inside the icon box mapped to PNG
    pixels (a blank icon fails)."""
    boxes = icon_boxes(svg_root, png.w, png.h)
    colours = icon_ink_colours(svg_root)
    if not boxes or not colours:
        return True, []
    msgs = []
    for ic, _, (x0, y0, x1, y1), _ in boxes:
        found = 0
        for y in range(max(0, int(math.floor(y0))), min(png.h, int(math.ceil(y1)))):
            for x in range(max(0, int(math.floor(x0))), min(png.w, int(math.ceil(x1)))):
                if colour_near(png.at(x, y), colours):
                    found += 1
        if found == 0:
            msgs.append("PNG has no icon ink inside icon box %s" % ic.get("id"))
    return not msgs, msgs


def text_bbox_ok(svg_root, png):
    """Every visible text shows ink at an ink height consistent with its
    font-size, and each non-space character's expected column has ink."""
    msgs = []
    vb = viewbox(svg_root)
    kx, ky = png.w / (vb[2] or 1.0), png.h / (vb[3] or 1.0)
    for t in text_ink_signature(svg_root):
        bx0, by0, bx1, by1 = t["box"]
        x0, y0 = int(math.floor((bx0 - vb[0]) * kx)), int(math.floor((by0 - vb[1]) * ky))
        x1, y1 = int(math.ceil((bx1 - vb[0]) * kx)), int(math.ceil((by1 - vb[1]) * ky))
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(png.w, x1), min(png.h, y1)
        ink_rows = []
        for y in range(y0, y1):
            for x in range(x0, x1):
                px = png.at(x, y)
                if abs(px[0] - 255) + abs(px[1] - 255) + abs(px[2] - 255) > 90:
                    ink_rows.append(y)
                    break
        if len(ink_rows) < 2:
            msgs.append("text %r shows no ink in the preview" % t["text"])
            continue
        height = max(ink_rows) - min(ink_rows) + 1
        # Real ink height for a run on one baseline is bounded by the font's
        # ascender plus descender: e.g. DejaVu Sans draws 'cell' 18px tall at
        # font-size 13 (1.39x) and a CJK glyph reaches ~1.2x, so the upper
        # bound is 1.5x rather than the old 1.3x. The per-character column
        # check below still rejects dropped, mis-placed or wrong-size glyphs.
        lo, hi = 0.38 * t["size"], 1.5 * t["size"]
        if not (lo <= height <= hi):
            msgs.append("text %r ink height %.1fpx is not consistent with font-size %s"
                        % (t["text"], height, t["size"]))
        # per-character columns: a renderer whose font metrics differ from the
        # estimate (browser, PyMuPDF) must still have ink in the neighbourhood
        # of every non-space character column
        cx = (t["x0"] - vb[0]) * kx
        for w, ch in zip([w * kx for w in t["widths"]], t["text"]):
            if ch != " ":
                n = 0
                for y in range(y0, y1):
                    for x in range(max(0, int(cx - 0.5 * w)), min(png.w, int(math.ceil(cx + 1.5 * w)))):
                        px = png.at(x, y)
                        if abs(px[0] - 255) + abs(px[1] - 255) + abs(px[2] - 255) > 90:
                            n += 1
                if n == 0:
                    msgs.append("text %r: character %r shows no ink at its expected position"
                                % (t["text"], ch))
            cx += w
    return not msgs, msgs


def _colour_pixels(png, box, colours, tol=48):
    x0, y0, x1, y1 = box
    found = 0
    for y in range(max(0, int(math.floor(min(y0, y1)))), min(png.h, int(math.ceil(max(y0, y1))) + 1)):
        for x in range(max(0, int(math.floor(min(x0, x1)))), min(png.w, int(math.ceil(max(x0, x1))) + 1)):
            if colour_near(png.at(x, y), colours, tol):
                found += 1
    return found


def png_check_edges(svg_root, png):
    """Connectors show their stroke colour at segment midpoints; a marker-end
    arrowhead shows ink near the path end."""
    msgs = []
    vb = viewbox(svg_root)
    sx, sy = png.w / (vb[2] or 1.0), png.h / (vb[3] or 1.0)
    root_tf = (sx, 0, 0, sy, -vb[0] * sx, -vb[1] * sy)
    for path in edge_elems(svg_root):
        st = interp_style(path, {})
        colour = parse_color(st.get("stroke", "none"))
        if colour is None:
            continue
        subs = parse_path(path.get("d") or "", root_tf)
        hit = total = 0
        for pts, closed in subs:
            seq = pts + ([pts[0]] if closed and pts else [])
            for (ax, ay), (bx, by) in zip(seq, seq[1:]):
                mx, my = (ax + bx) / 2, (ay + by) / 2
                total += 1
                if _colour_pixels(png, (mx - 3, my - 3, mx + 3, my + 3), [colour]) > 0:
                    hit += 1
        if total and hit == 0:
            msgs.append("connector %s does not show its stroke colour in the preview" % path.get("id"))
        mref = re.search(r"url\(\s*#([^)\s]+)", st.get("marker-end") or "")
        if mref and subs and subs[-1][0]:
            ex, ey = subs[-1][0][-1]
            if _colour_pixels(png, (ex - 14, ey - 14, ex + 14, ey + 14), [colour], 90) < 4:
                msgs.append("arrowhead of connector %s is missing in the preview" % path.get("id"))
    return not msgs, msgs


def png_preview_check(svg_root, png):
    ok_i, m_i = png_check_icons(svg_root, png)
    ok_t, m_t = text_bbox_ok(svg_root, png)
    ok_e, m_e = png_check_edges(svg_root, png)
    return ok_i and ok_t and ok_e, m_i + m_t + m_e


def overlap_report(svg_root, png):
    """Rendered-geometry check from PNG pixels: a visible text's estimated ink
    box must not intersect any icon box, and icon ink colours must not appear
    inside a text's ink box."""
    details = []
    boxes = icon_boxes(svg_root, png.w, png.h)
    colours = icon_ink_colours(svg_root)
    if not boxes:
        return True, details
    vb = viewbox(svg_root)
    kx, ky = png.w / (vb[2] or 1.0), png.h / (vb[3] or 1.0)
    for t in text_ink_signature(svg_root):
        bx0, by0, bx1, by1 = t["box"]
        x0, y0 = int(math.floor((bx0 - vb[0]) * kx)), int(math.floor((by0 - vb[1]) * ky))
        x1, y1 = int(math.ceil((bx1 - vb[0]) * kx)), int(math.ceil((by1 - vb[1]) * ky))
        x0, y0 = max(0, x0), max(0, y0)
        x1, y1 = min(png.w, x1), min(png.h, y1)
        # Opaque icon fills are painted with their exact colour; only icon
        # edges blend. A tight tolerance therefore still catches an icon drawn
        # over text while rejecting anti-aliased text glyph edges that merely
        # sit near a pale icon fill on a pale panel (they differ by >12 in
        # summed RGB distance).
        icon_px = _colour_pixels(png, (x0, y0, x1, y1), colours, 12) if colours else 0
        for ic, _, (bx0, by0, bx1, by1), g in boxes:
            ox0, oy0 = max(x0, int(math.floor(bx0))), max(y0, int(math.floor(by0)))
            ox1, oy1 = min(x1, int(math.ceil(bx1))), min(y1, int(math.ceil(by1)))
            if ox1 > ox0 and oy1 > oy0:
                details.append({"stage": g.get("id"), "text": t["text"], "icon": ic.get("id"),
                                "text_box": [x0, y0, x1, y1],
                                "icon_box": [round(bx0, 1), round(by0, 1), round(bx1, 1), round(by1, 1)],
                                "overlap_px": (ox1 - ox0) * (oy1 - oy0),
                                "icon_ink_in_text_box": icon_px})
        if icon_px > 0:
            details.append({"stage": None, "text": t["text"], "icon_ink_in_text_box": icon_px})
    return not details, details


# ---------------------------------------------------------------- export

BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome",
    "/usr/bin/microsoft-edge", "/snap/bin/chromium",
]


def find_browser(extra=None):
    if extra == "NONE":
        return None
    cands = ([extra] if extra else []) + BROWSERS
    for b in cands:
        if b and os.path.exists(b):
            return b
    for name in ("google-chrome", "chromium", "chromium-browser", "chrome", "msedge", "microsoft-edge"):
        p = shutil.which(name)
        if p:
            return p
    # browsers bundled in a Playwright cache (common on developer machines)
    for base in (os.environ.get("PLAYWRIGHT_BROWSERS_PATH"),
                 os.path.join(os.environ.get("LOCALAPPDATA", ""), "ms-playwright"),
                 os.path.expanduser("~/.cache/ms-playwright")):
        if not base or not os.path.isdir(base):
            continue
        for d in sorted(os.listdir(base), reverse=True):
            if d.startswith("chromium_headless_shell-"):
                for rel in (("chrome-win", "headless_shell.exe"), ("chrome-linux", "headless_shell")):
                    p = os.path.join(base, d, *rel)
                    if os.path.exists(p):
                        return p
            if d.startswith("chromium-"):
                for rel in (("chrome-win64", "chrome.exe"), ("chrome-win", "chrome.exe"),
                            ("chrome-linux", "chrome")):
                    p = os.path.join(base, d, *rel)
                    if os.path.exists(p):
                        return p
    return None


def export_browser(browser, svg_path, png_path, width, height):
    if os.path.exists(png_path):
        os.remove(png_path)
    src = "data:image/svg+xml;base64," + base64.b64encode(open(svg_path, "rb").read()).decode("ascii")
    html = ('<!doctype html><html><head><meta charset="utf-8"></head><body style="margin:0;background:#fff">'
            '<img src="%s" style="display:block;width:%spx;height:%spx"></body></html>'
            % (src, fmt(width), fmt(height)))
    url = "data:text/html;base64," + base64.b64encode(html.encode("utf-8")).decode("ascii")
    cmd = [browser, "--headless=new", "--disable-gpu", "--no-sandbox", "--hide-scrollbars",
           "--force-device-scale-factor=1", "--default-background-color=ffffffff",
           "--window-size=%d,%d" % (int(round(width)), int(round(height))),
           "--screenshot=" + os.path.abspath(png_path), url]
    try:
        subprocess.run(cmd, capture_output=True, timeout=120)
    except (subprocess.TimeoutExpired, OSError) as e:
        return "browser failed: %s" % e
    return None if png_size(png_path) else "browser produced no PNG"


def export_pymupdf(svg_root, svg_path, png_path, width, height):
    """Render with PyMuPDF. MuPDF does not render CSS markers and can drop
    nested-svg scale/position; the PNG is accepted only after the preview
    checks pass."""
    try:
        import pymupdf  # optional
    except ImportError:
        return None, None
    if os.path.exists(png_path):
        os.remove(png_path)
    text = open(svg_path, encoding="utf-8").read()
    if re.search(r"marker-(start|mid|end)\s*[=:]\s*[\"']?\s*url\(", text):
        return None, "pymupdf: CSS markers (arrowheads) not rendered"
    try:
        doc = pymupdf.open(stream=text.encode("utf-8"), filetype="svg")
        pix = doc[0].get_pixmap(dpi=72)
        pix.save(png_path)
    except Exception as e:  # noqa: BLE001
        return None, "pymupdf: %s" % e
    if png_size(png_path) != (int(round(width)), int(round(height))):
        return None, "pymupdf PNG size mismatch"
    png = read_png(png_path)
    if png is None:
        return None, "pymupdf wrote an unreadable PNG"
    ok, msgs = png_preview_check(svg_root, png)
    if not ok:
        return None, "pymupdf output rejected: " + "; ".join(msgs)
    return "pymupdf", None


def export_png(svg_root, svg_path, png_path, width, height, browser, font_dir=None):
    """-> (backend, error, info). A backend whose PNG is the right size but
    fails the preview checks is rejected, not delivered; when every backend
    fails the PNG is removed and the error returned."""
    errors = []
    want = (int(round(width)), int(round(height)))
    if browser:
        if os.path.exists(png_path):
            os.remove(png_path)
        err = export_browser(browser, svg_path, png_path, width, height)
        png = read_png(png_path) if not err else None
        if not err and png is not None:
            if (png.w, png.h) != want:
                errors.append("browser PNG size mismatch")
            else:
                ok, msgs = png_preview_check(svg_root, png)
                if ok:
                    return "browser", None, {"font": "browser (system fonts)"}
                errors.append("browser output rejected: " + "; ".join(msgs))
        else:
            errors.append(err or "browser produced no PNG")
        if os.path.exists(png_path):
            os.remove(png_path)
    backend, err = export_pymupdf(svg_root, svg_path, png_path, width, height)
    if backend:
        return backend, None, {"font": "pymupdf (system fonts)"}
    if err:
        errors.append(err)
    if os.path.exists(png_path):
        os.remove(png_path)
    info = {}
    try:
        rz = Rasterizer(svg_root, font_dir=font_dir)
        warns = rz.run(png_path)
        png = read_png(png_path)
        if png is None or (png.w, png.h) != want:
            errors.append("builtin PNG size mismatch")
        else:
            ok, msgs = png_preview_check(svg_root, png)
            if ok and not warns:
                eng = rz.fe.kind if rz.fe is not None else None
                info = {"font_engine": eng or "builtin-ascii-5x7",
                        "fonts": rz.fe.used_fonts if eng else [],
                        "font_files": rz.fe.used_font_files if eng else [],
                        "font_fallbacks": rz.fe.font_fallbacks if eng else [],
                        "font_engine_note": rz.fe.engine_note if eng else "",
                        "font_log": rz.font_log[:12]}
                return "builtin-raster", None, info
            errors.append("builtin output rejected: " + "; ".join(msgs + warns))
    except Exception as e:  # noqa: BLE001
        errors.append("builtin: %s" % e)
    if os.path.exists(png_path):
        os.remove(png_path)
    return None, "; ".join(errors), info
