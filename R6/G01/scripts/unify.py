#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unify a series of editable SVG figures (assets, style, terms) with honest result.json; see preview.py for PNG backends. Pure Python 3.9+ stdlib."""
import sys

sys.dont_write_bytecode = True

import argparse
import copy
import csv
import difflib
import hashlib
import json
import os
import re
import shutil
import subprocess
import unicodedata
import xml.etree.ElementTree as ET
SVG_NS = "http://www.w3.org/2000/svg"; XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS); ET.register_namespace("xlink", XLINK_NS); RESULT_NAME = "result.json"; MAPPING_NAME = "style_mapping.json"
SHAPE_TAGS = ("circle", "ellipse", "rect", "polygon"); RASTER_EXT = (".png", ".jpg", ".jpeg"); TERM_HEADERS = (("raw", "canonical"), ("alias", "term"), ("source", "target")); XHREF = "{%s}href" % XLINK_NS
DEFAULT_PANEL_STROKE = "#334155"; CJK_FALLBACK_FONT = "Noto Sans CJK SC"; CJK_RE = re.compile("[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")
class InputError(Exception): pass
class SemanticError(Exception): pass
def q(name):
    return "{%s}%s" % (SVG_NS, name)
def local(tag):
    return tag.split("}", 1)[1] if isinstance(tag, str) and tag.startswith("{") else tag
def is_str_el(el):
    return isinstance(el.tag, str)
def load_json(path):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError) as exc:
        raise InputError("cannot read JSON %s: %s" % (path, exc))
def file_sha256(path):
    dig = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""): dig.update(chunk)
    return dig.hexdigest()
def parent_map(root):
    return {c: p for p in root.iter() if is_str_el(p) for c in p if is_str_el(c)}
def inside_defs(el, pm):
    node = pm.get(el)
    while node is not None:
        if local(node.tag) in ("defs", "symbol"): return True
        node = pm.get(node)
    return False
def parse_svg(path):
    try:
        with open(path, "rb") as fh:
            root = ET.fromstring(fh.read())
    except OSError as exc:
        raise InputError("cannot read SVG %s: %s" % (path, exc))
    except ET.ParseError as exc:
        raise InputError("SVG parse error in %s: %s" % (path, exc))
    if local(root.tag) != "svg": raise InputError("%s: root element is not <svg>" % path)
    _reject_active(root, path); return root
def _reject_active(el, path):
    if not is_str_el(el): return
    if local(el.tag) == "script": raise InputError("%s: active content <script> refused" % path)
    for key in el.attrib:
        if re.match(r"^on[a-z]+$", local(key), re.IGNORECASE): raise InputError("%s: event attribute %s refused" % (path, key))
    for child in el:
        _reject_active(child, path)
def text_content(el):
    """Space-joined text of a <text>: multi-<tspan> lines are joined with a
    real separator, so "μ-reactor" + "chamber A" never fuses into
    "μ-reactorchamber A" (which no label matcher could hit)."""
    parts = [t.strip() for t in el.itertext() if t and t.strip()]
    return " ".join(parts)
def fmt(value):
    return "%g" % value if isinstance(value, float) else str(value)
def norm_label(text):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", text or "").strip().casefold())
def split_words(text):
    return [p for p in re.split(r"[\s()（）\[\]【】{}<>,，;；:：_\-–—/]+", norm_label(text)) if p]
def slug(text):
    return re.sub(r"[^0-9A-Za-z]+", "-", unicodedata.normalize("NFKD", text or "")).strip("-").lower()
def role_symbol_id(role, taken):
    if role and all(ord(c) < 128 for c in role): sid = "asset-" + slug(role)
    else: sid = "asset-x" + hashlib.sha256(role.encode("utf-8")).hexdigest()[:10]
    if sid in taken and taken[sid] != role: sid += "-" + hashlib.sha256(role.encode("utf-8")).hexdigest()[:6]
    return sid
def _floats(el, names, defaults):
    out = []
    for name, default in zip(names, defaults):
        try:
            out.append(float(el.get(name, default)))
        except (TypeError, ValueError):
            out.append(float(default))
    return out
def shape_bbox(el):
    tag = local(el.tag)
    if tag == "circle":
        cx, cy, r = _floats(el, ("cx", "cy", "r"), ("0", "0", "0"))
        return (cx - r, cy - r, 2 * r, 2 * r)
    if tag == "ellipse":
        cx, cy, rx, ry = _floats(el, ("cx", "cy", "rx", "ry"), ("0",) * 4)
        return (cx - rx, cy - ry, 2 * rx, 2 * ry)
    if tag == "rect":
        x, y, w, h = _floats(el, ("x", "y", "width", "height"), ("0",) * 4)
        return (x, y, w, h)
    if tag == "polygon":
        nums = [float(v) for v in re.findall(r"[-+0-9.eE]+", el.get("points", ""))]
        if len(nums) < 4: return (0, 0, 0, 0)
        xs, ys = nums[0::2], nums[1::2]
        return (min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys))
    return (0, 0, 0, 0)
def make_icon(fig_key, group, idx, slot, sym_id, asset_vb, raster_rel):
    x, y, size = slot
    gid = re.sub(r"[^0-9A-Za-z]+", "-", group.get("id") or "g").strip("-") or "g"; fkey = re.sub(r"[^0-9A-Za-z]+", "-", fig_key or "fig").strip("-") or "fig"
    attrs = {"id": "icon-%s-%s-%d" % (fkey, gid, idx), "class": "asset-icon", "x": fmt(x), "y": fmt(y), "width": fmt(size), "height": fmt(size)}
    if asset_vb and not raster_rel: attrs["viewBox"] = " ".join(fmt(v) for v in asset_vb)
    svg = ET.Element(q("svg"), attrs)
    if raster_rel:
        ET.SubElement(svg, q("image"), {XHREF: raster_rel, "href": raster_rel, "width": "100%", "height": "100%", "preserveAspectRatio": "xMidYMid meet"})
    else: ET.SubElement(svg, q("use"), {XHREF: "#" + sym_id})
    return svg
def replace_element(parent, old, new):
    idx = list(parent).index(old); parent.remove(old); parent.insert(idx, new)
def parse_viewbox(root):
    vb = root.get("viewBox")
    if vb:
        try:
            nums = [float(v) for v in re.split(r"[ ,]+", vb.strip())]
            if len(nums) == 4: return nums
        except ValueError:
            pass
    width = re.sub(r"[a-z%]+$", "", root.get("width", "") or "", flags=re.I); height = re.sub(r"[a-z%]+$", "", root.get("height", "") or "", flags=re.I)
    try:
        return [0.0, 0.0, float(width), float(height)] if width and height else None
    except ValueError:
        return None
def _rename_ids(el, prefix, idmap):
    if is_str_el(el):
        old = el.get("id")
        if old: idmap[old] = prefix + old; el.set("id", prefix + old)
        for child in el:
            _rename_ids(child, prefix, idmap)
def _fix_refs(el, idmap):
    if not idmap or not is_str_el(el): return
    for key in (XHREF, "href"):
        val = el.get(key)
        if val and val.startswith("#") and val[1:] in idmap: el.set(key, "#" + idmap[val[1:]])
    for attr in ("fill", "stroke", "clip-path", "mask", "filter", "marker-end", "marker-start", "marker-mid"):
        val = el.get(attr)
        if val and "url(#" in val:
            for old, new in sorted(idmap.items()): val = val.replace("url(#%s)" % old, "url(#%s)" % new)
            el.set(attr, val)
    for child in el:
        _fix_refs(child, idmap)
def build_symbol(role, asset_path, taken):
    if asset_path.lower().endswith(RASTER_EXT): return None, None
    root = parse_svg(asset_path); vb = parse_viewbox(root); sid = role_symbol_id(role, taken); taken[sid] = role; sym = ET.Element(q("symbol"), {"id": sid})
    if vb: sym.set("viewBox", " ".join(fmt(v) for v in vb))
    idmap = {}
    for child in root:
        if is_str_el(child): clone = copy.deepcopy(child); _rename_ids(clone, sid + "-", idmap); sym.append(clone)
    _fix_refs(sym, idmap); return sym, vb
class Resolver(object):

    def __init__(self, assets, alias, terms, strict=False):
        self.assets, self.alias, self.terms = dict(assets or {}), dict(alias or {}), dict(terms or {})
        self.strict = bool(strict)
    def _tables(self):
        return ((self.alias, "alias", lambda k: self.alias[k]), (self.assets, "assets", lambda k: k), (self.terms, "terms", lambda k: self.terms[k]))
    def _via_terms(self, raw):
        canon = self.terms.get(raw)
        if canon is None: return None
        return canon if canon in self.assets else self.alias.get(canon)
    def resolve(self, label, max_level=4):
        """Levels: 1 exact, 2 normalized, 3 token/substring containment,
        4 controlled reverse-unique. max_level lets callers prefer exact
        fragment matches before any fuzzy whole-sentence match."""
        lab = (label or "").strip()
        if not lab: return None, None, None
        if lab in self.alias: return self.alias[lab], "exact:alias", None
        if lab in self.assets: return lab, "exact:assets", None
        hit = self._via_terms(lab)
        if hit: return hit, "exact:terms", None
        norm = norm_label(lab)
        for table, kind, keyfn in self._tables():
            for key in table:
                if norm_label(key) == norm:
                    if kind == "terms":
                        hit = self._via_terms(key)
                        if hit: return hit, "normalized:terms", None
                        continue
                    return keyfn(key), "normalized:%s" % kind, None
        if max_level >= 3:
            words = set(split_words(lab)); best = None
            if words:
                for table, kind, keyfn in self._tables()[:2]:
                    for key in table:
                        kw = set(split_words(key))
                        if kw and kw <= words and (best is None or len(kw) > best[2]):
                            best = (keyfn(key), "contains:%s" % kind, len(kw))
                if best is None:
                    for table, kind, keyfn in self._tables()[:2]:
                        for key in table:
                            if norm_label(key) and norm_label(key) in norm: return keyfn(key), "substring:%s" % kind, None
            if best is not None: return best[0], best[1], None
        if max_level >= 4 and not self.strict:
            role, kind, conf = self._reverse_unique(norm, words)
            if role: return role, "reverse_unique:%s" % kind, conf
        return None, None, None
    def _reverse_unique(self, norm, words):
        """Level 4 (default on, off with --strict-labels): controlled reverse match.

        The label is a proper abbreviation of exactly one asset/alias key (label
        contained in key, or all label words contained in the key's words).
        Ambiguous (>=2 distinct roles) or empty matches never guess."""
        if len(norm) < 2: return None, None, None
        hits = {}
        for table, kind, keyfn in self._tables()[:2]:
            for key in table:
                nk, conf = norm_label(key), None
                if nk and norm != nk and norm in nk:
                    conf = round(len(norm) / float(len(nk)), 3)
                elif words:
                    kw = set(split_words(key))
                    if kw and words < kw: conf = round(len(words) / float(len(kw)), 3)
                if conf is None: continue
                role = keyfn(key)
                if role not in hits or conf > hits[role][1]: hits[role] = (kind, conf)
        if len(hits) == 1:
            role, (kind, conf) = next(iter(hits.items()))
            return role, kind, conf
        return None, None, None
    def suggest(self, label):
        norm = norm_label(label); cands = [k for k in list(self.assets) + list(self.alias) if difflib.SequenceMatcher(None, norm, norm_label(k)).ratio() >= 0.4]; return sorted(cands)[:3]
def outermost(groups, pm):
    chosen = set(groups); out = []
    for group in groups:
        node, nested = pm.get(group), False
        while node is not None:
            if node in chosen: nested = True; break
            node = pm.get(node)
        if not nested: out.append(group)
    return out
def _is_object_group(g):
    """A candidate object group: holds a <text> label and simple placeholder
    geometry (circle/ellipse/rect/polygon)."""
    return (any(is_str_el(t) and local(t.tag) == "text" for t in g.iter())
            and any(is_str_el(s) and local(s.tag) in SHAPE_TAGS for s in g.iter()))
def leaf_object_groups(auto):
    """Auto-detection picks leaf-level object groups, never an outer wrapper.

    When a <g> has a descendant <g> that is itself an object group (text +
    placeholder geometry), the outer <g> is a container wrapper (e.g. a
    <g id="row"> around <g id="a1"> catalyst and <g id="a2"> probe) and is
    never merged into one stage -- doing so would give every inner object the
    first label's asset. Descend to the innermost object groups instead."""
    chosen = set(auto); out = []
    for group in auto:
        wrapped = False
        for desc in group.iter(q("g")):
            if desc is not group and is_str_el(desc) and desc in chosen:
                wrapped = True; break
        if not wrapped: out.append(group)
    return out
def detect_stages(root, spec):
    pm = parent_map(root); groups = [g for g in root.iter(q("g")) if is_str_el(g) and not inside_defs(g, pm)]; sel = spec.get("stage_selector") if isinstance(spec, dict) else None
    if isinstance(sel, dict) and sel.get("class"):
        want = [sel["class"]] if isinstance(sel["class"], str) else list(sel["class"]); hit = [g for g in groups if any(c in (g.get("class") or "").split() for c in want)]
        if hit: return outermost(hit, pm), "stage_selector.class"
    hit = [g for g in groups if "stage" in (g.get("class") or "").split()]
    if hit: return outermost(hit, pm), "class:stage"
    auto = [g for g in groups if _is_object_group(g)]
    return (leaf_object_groups(auto), "auto") if auto else ([], "none")
def placeholder_shapes(group, spec):
    shapes = [s for s in group.iter() if is_str_el(s) and local(s.tag) in SHAPE_TAGS]; sel = spec.get("placeholder_selector") if isinstance(spec, dict) else None
    if isinstance(sel, dict):
        if sel.get("id_prefix"): shapes = [s for s in shapes if (s.get("id") or "").startswith(sel["id_prefix"])]
        if sel.get("class"):
            want = [sel["class"]] if isinstance(sel["class"], str) else list(sel["class"]); shapes = [s for s in shapes if any(c in (s.get("class") or "").split() for c in want)]
    return shapes
def _label_candidates(el):
    """Label variants of one <text>: the space-joined whole sentence and each
    independent text slot (<text> or <tspan> text), so a multi-<tspan> label
    like "μ-reactor" + "chamber A" is tried both as the whole sentence and as
    its per-line fragments."""
    whole = text_content(el).strip()
    cands = [whole] if whole else []
    for owner, attr in _text_slots(el):
        raw = (getattr(owner, attr) or "").strip()
        if raw and raw not in cands: cands.append(raw)
    return cands
def group_label(group, resolver):
    """Resolve the object role of one stage group from its <text> labels.

    Both the space-joined whole sentence and each independent <tspan> text are
    tried (exact/normalized levels first, then fuzzy levels). Safety guard:
    when labels inside one group resolve to two or more different roles the
    role is not silently guessed as the first one -- the conflict is reported
    so the caller records it in unresolved_labels and degrades to partial."""
    per_text = []
    for el in group.iter(q("text")):
        if not is_str_el(el): continue
        cands = _label_candidates(el)
        best = None
        for max_level in (2, 4):
            for cand in cands:
                role, method, conf = resolver.resolve(cand, max_level=max_level)
                if role: best = (cand, role, method, conf); break
            if best: break
        if best: per_text.append(best)
    distinct = {}
    for cand, role, method, conf in per_text:
        distinct.setdefault(role, (cand, method, conf))
    if len(distinct) == 1:
        role, (cand, method, conf) = next(iter(distinct.items()))
        return cand, role, method, conf, None
    if len(distinct) >= 2:
        conflict = [{"label": info[0], "role": role} for role, info in sorted(distinct.items())]
        return None, None, None, None, conflict
    return None, None, None, None, None
def parse_selector(text):
    text = (text or "").strip()
    if text.startswith("."): return ("class", None, text[1:])
    if "." in text:
        tag, cls = text.split(".", 1)
        return ("tagclass", tag, cls)
    return ("tag", text, None)
def selector_match(el, sel):
    kind, first, second = sel
    classes = (el.get("class") or "").split()
    if kind == "class": return second in classes
    if kind == "tagclass": return local(el.tag) == first and second in classes
    return local(el.tag) == first
def normalize_style(style, override):
    sections = []
    if not isinstance(style, dict): return sections
    flat = {"font-family", "font-size", "text-color", "color", "palette", "stroke-width"}
    if not any(isinstance(v, dict) for v in style.values()) and \
            any(k.replace("_", "-") in flat for k in style):
        textp, panelp = {}, {}
        for key, val in style.items():
            kk = key.replace("_", "-")
            if kk in ("font-family", "font"): textp["font-family"] = val
            elif kk == "font-size": textp["font-size"] = val
            elif kk in ("text-color", "color"): textp["fill"] = val
            elif kk == "palette": panelp["fill"] = val
            elif kk == "stroke-width": panelp["stroke-width"] = val
        if textp: sections.append({"name": "text", "selectors": ["text"], "props": textp})
        if panelp: sections.append({"name": "panel", "selectors": [".panel", "rect.panel"], "props": panelp})
        return sections
    for name, value in style.items():
        if not isinstance(value, dict): continue
        sels = None
        if isinstance(override, dict) and override.get(name):
            sels = [override[name]] if isinstance(override[name], str) else list(override[name])
        base = ["text"] if name == "text" else ([".panel", "rect.panel"] if name == "panel" else ["." + name, name]); sections.append({"name": name, "selectors": sels or base, "props": dict(value)})
    return sections
def set_inline_style(el, props):
    style = el.get("style")
    if not style: return
    decls, order = {}, []
    for decl in style.split(";"):
        if ":" in decl:
            key, val = decl.split(":", 1)
            key = key.strip().lower()
            if key not in decls: order.append(key)
            decls[key] = val.strip()
    for key in props:
        if key not in decls: order.append(key)
        decls[key] = str(props[key])
    el.set("style", "; ".join("%s: %s" % (k, decls[k]) for k in order))
def style_candidates(root, sec, pm):
    sels = [parse_selector(s) for s in sec["selectors"]]; out = []
    for el in root.iter():
        if not is_str_el(el) or inside_defs(el, pm): continue
        if local(el.tag) == "path" and sec["name"] != "edge" and _is_edge_path(el): continue
        if any(selector_match(el, s) for s in sels): out.append(el)
    return out
def _is_edge_path(el):
    if (el.get("id") or "").startswith("edge"): return True
    if any(el.get(k) for k in ("marker-start", "marker-mid", "marker-end")): return True
    return any(c in ("edge", "connector", "arrow") for c in (el.get("class") or "").split())
def apply_style(root, sections, stats):
    pm = parent_map(root)
    for sec in sections:
        stats[sec["name"]] = 0
        for el in style_candidates(root, sec, pm):
            for key, val in sec["props"].items(): el.set(key, str(val))
            set_inline_style(el, sec["props"])
            stats[sec["name"]] += 1
    return stats
def load_terms_csv(path):
    try:
        with open(path, newline="", encoding="utf-8-sig") as fh:
            rows = [r for r in csv.reader(fh) if r and any(c.strip() for c in r)]
    except (OSError, UnicodeDecodeError) as exc:
        raise InputError("cannot read terms %s: %s" % (path, exc))
    if rows and tuple(c.strip().lower() for c in rows[0][:2]) in TERM_HEADERS: rows = rows[1:]
    return {r[0].strip(): r[1].strip() for r in rows if len(r) >= 2 and r[0].strip() and r[1].strip()}
def term_for(content, terms):
    stripped = content.strip()
    if stripped in terms: return terms[stripped]
    norm = norm_label(stripped)
    for raw, canon in terms.items():
        if norm_label(raw) == norm: return canon
    return None
def apply_terms(root, terms):
    reps, pm = [], parent_map(root)
    for el in root.iter(q("text")):
        if not is_str_el(el) or inside_defs(el, pm): continue
        hit = False
        for owner, attr in _text_slots(el):
            raw = getattr(owner, attr) or ""
            stripped = raw.strip()
            if not stripped: continue
            new = term_for(stripped, terms)
            if new and new != stripped:
                setattr(owner, attr, new); reps.append({"from": stripped, "to": new}); hit = True
        if not hit:
            whole = text_content(el).strip(); new = term_for(whole, terms)
            if new and new != whole:
                nonempty = [(owner, attr) for owner, attr in _text_slots(el) if (getattr(owner, attr) or "").strip()]
                if len(nonempty) == 1:
                    owner, attr = nonempty[0]; setattr(owner, attr, new); reps.append({"from": whole, "to": new})
                # whole-text match across several non-empty slots is NOT collapsed into the
                # first slot: multi-<tspan> text keeps its line/local-style structure.
    return reps
def _text_slots(el):
    """(owner, attr) text slots of a <text> in document order, tspan structure kept."""
    slots = [(el, "text")]
    def walk(node):
        for child in node:
            if is_str_el(child):
                if local(child.tag) == "tspan":
                    slots.append((child, "text")); walk(child)
                slots.append((child, "tail"))
            else:
                slots.append((child, "tail"))
    walk(el)
    return slots
def figure_slot(fig_spec, group, shape):
    slots = fig_spec.get("slots") if isinstance(fig_spec, dict) else None; stages = fig_spec.get("stages") if isinstance(fig_spec, dict) else None; pergroup = literal = None
    if isinstance(slots, dict) and slots:
        if all(isinstance(v, dict) for v in slots.values()): pergroup = slots
        else: literal = slots
    gid = group.get("id"); chosen = pergroup.get(gid) if pergroup and gid else None
    if chosen is None and isinstance(stages, dict) and gid: chosen = stages.get(gid)
    if chosen is None: chosen = literal
    if isinstance(chosen, dict) and chosen.get("x") is not None:
        try:
            return (float(chosen.get("x", chosen.get("cx"))), float(chosen.get("y", chosen.get("cy"))), float(chosen.get("size", chosen.get("width"))))
        except (TypeError, ValueError): pass
    bb = shape_bbox(shape); side = max(bb[2], bb[3])
    if side <= 0: side = 1.0
    return (bb[0] + (bb[2] - side) / 2.0, bb[1] + (bb[3] - side) / 2.0, side)
def locate(in_dir, name, skip=None):
    for dirpath, dirnames, filenames in os.walk(in_dir):
        if skip and os.path.abspath(dirpath) == os.path.abspath(skip): dirnames[:] = []; continue
        if dirpath != in_dir and os.path.relpath(dirpath, in_dir).count(os.sep) > 2: dirnames[:] = []; continue
        if name in filenames: return os.path.join(dirpath, name)
    return None
def svg_dir_of(in_dir):
    best, best_count = in_dir, -1
    for cand in (os.path.join(in_dir, "inputs", "series"), os.path.join(in_dir, "series"), os.path.join(in_dir, "inputs"), in_dir):
        if not os.path.isdir(cand): continue
        try:
            count = len([f for f in os.listdir(cand) if f.lower().endswith((".svg",) + RASTER_EXT)])
        except OSError:
            continue
        if count > best_count: best, best_count = cand, count
    return best
def raster_href(out_dir, out_name, asset_name):
    """Raster href relative to the SVG's own output directory, so real SVG
    renderers (which resolve hrefs against the SVG file location) find the
    copied asset, e.g. "../assets/catalyst.png" for outputs/f1.svg."""
    svg_dir = os.path.dirname(os.path.join(out_dir, out_name)) or out_dir
    return os.path.relpath(os.path.join(out_dir, "assets", asset_name), svg_dir).replace(os.sep, "/")
def declared_figure_paths(case, spec):
    """Figure paths declared by case.json / spec.json (figures, figure,
    figure_paths, files, inputs lists) -- honored before any directory guess."""
    paths = []
    for src in (case, spec):
        if not isinstance(src, dict): continue
        for key in ("figures", "figure", "figure_paths", "files", "inputs"):
            val = src.get(key)
            if isinstance(val, str): val = [val]
            if isinstance(val, list): paths.extend(v for v in val if isinstance(v, str))
    return paths
def scan_figure_files(in_dir, out_dir, asset_real):
    """Recursive figure discovery: every .svg / raster file under --input,
    excluding asset dirs (assets/, icons/), the output tree and files already
    resolved as assets. Deterministic (sorted) order."""
    skip_names = {"assets", "icons", "__pycache__"}
    found = []
    for dirpath, dirnames, filenames in os.walk(in_dir):
        dirnames.sort()
        if os.path.abspath(dirpath) == os.path.abspath(out_dir):
            dirnames[:] = []; continue
        rel = os.path.relpath(dirpath, in_dir)
        if rel != "." and any(part in skip_names for part in rel.split(os.sep)):
            dirnames[:] = []; continue
        for name in sorted(filenames):
            low = name.lower()
            if not (low.endswith(".svg") or low.endswith(RASTER_EXT)): continue
            full = os.path.join(dirpath, name)
            if os.path.realpath(full) in asset_real: continue
            found.append(full)
    return found
def _figure_like(path):
    return path.lower().endswith((".svg",) + RASTER_EXT)
def _cjk_in_file(path):
    try:
        with open(path, "r", encoding="utf-8", errors="ignore") as fh:
            return bool(CJK_RE.search(fh.read()))
    except OSError:
        return False
def _font_fallback_stacks(sections, figures):
    """Single Latin font-family + CJK text in the figures -> explicit fallback
    stack (font, Noto Sans CJK SC, sans-serif) applied to the text section so
    mixed CJK/Latin labels keep one traceable font rule per series."""
    if not any(not f["raster"] and _cjk_in_file(f["input"]) for f in figures or []): return sections
    out = []
    for sec in sections or []:
        props = dict(sec.get("props") or {}); ff = props.get("font-family")
        if sec.get("name") == "text" and isinstance(ff, str):
            ff = ff.strip()
            if ff and "," not in ff and ff.isascii(): props["font-family"] = ", ".join([ff, CJK_FALLBACK_FONT, "sans-serif"])
        out.append({"name": sec["name"], "selectors": sec["selectors"], "props": props})
    return out
def _panel_visible_stroke(sections, warnings):
    """panel section with stroke-width but no stroke -> default visible stroke,
    so the panel border never turns invisible."""
    out = []
    for sec in sections or []:
        props = sec.get("props") or {}
        if sec.get("name") == "panel" and "stroke-width" in props and not props.get("stroke"):
            props = dict(props); props["stroke"] = DEFAULT_PANEL_STROKE
            warnings.append("panel section sets stroke-width without stroke; added default visible stroke %s" % DEFAULT_PANEL_STROKE)
        out.append({"name": sec["name"], "selectors": sec["selectors"], "props": dict(props)})
    return out
def normalize_assets_map(raw):
    assets = {}
    def add(role, path):
        if isinstance(path, str) and path.strip() and role.strip(): assets[role.strip()] = path.strip()
    if isinstance(raw, dict):
        for key, val in raw.items():
            if isinstance(val, str): add(key, val)
            elif isinstance(val, dict):
                for sub in ("file", "path", "svg", "asset"):
                    if isinstance(val.get(sub), str): add(key, val[sub]); break
            elif isinstance(val, list):
                for i, item in enumerate(val): add(key if i == 0 else "%s-%d" % (key, i + 1), item)
    return assets
def contract_items(case, spec):
    """Flatten output_contract into (key, path, is_list_entry) tuples. Values may be a
    path string, {"type": "path", "value": ...}, or a list of either; list entries keep
    their contract key so result.json backfills the key with the real output path list."""
    for src in (spec if isinstance(spec, dict) else {}, case if isinstance(case, dict) else {}):
        raw = src.get("output_contract") or src.get("contract")
        if raw is None: continue
        items = []
        entries = raw.items() if isinstance(raw, dict) else \
            [(None, v) for v in (raw if isinstance(raw, list) else [])]
        for key, val in entries:
            for item in (val if isinstance(val, list) else [val]):
                path = item.get("value") if isinstance(item, dict) else item
                if isinstance(path, str) and path.strip():
                    items.append((key, path.strip(), isinstance(val, list)))
        return items
    return []
def result_rel_path(items):
    for _key, path, _lst in items:
        if os.path.basename(path) == RESULT_NAME: return os.path.normpath(path)
    return RESULT_NAME
def build_context(args, in_dir, out_dir, case):
    spec = load_json(args.spec) if args.spec else {}
    if not isinstance(spec, dict): raise InputError("spec root must be a JSON object")
    sdir = svg_dir_of(in_dir)
    warnings = []
    reuse_base, mapping = None, None
    if args.reuse:
        reuse_path = os.path.abspath(args.reuse); mapping = load_json(reuse_path)
        if not isinstance(mapping, dict): raise InputError("reuse mapping root must be a JSON object")
        reuse_base = os.path.dirname(reuse_path)
    style_raw, sections = None, None
    if mapping is not None:
        style_raw = mapping.get("style")
        if isinstance(style_raw, str): style_raw = load_json(os.path.join(reuse_base, style_raw))
        secs = mapping.get("style_sections")
        if isinstance(secs, dict):
            sections = [{"name": n, "selectors": v.get("selectors") or (["text"] if n == "text" else [".panel", "rect.panel"] if n == "panel" else ["." + n, n]), "props": v.get("props", {})}
                        for n, v in secs.items() if isinstance(v, dict)]
        elif isinstance(secs, list): sections = [s for s in secs if isinstance(s, dict) and s.get("name")]
    if style_raw is None:
        style_src = spec.get("style")
        if isinstance(style_src, str): style_raw = load_json(os.path.join(in_dir, style_src))
        else:
            found = locate(in_dir, "style.json", skip=out_dir)
            if found: style_raw = load_json(found)
            elif isinstance(style_src, dict): style_raw = style_src
            elif isinstance(case, dict) and isinstance(case.get("style"), dict): style_raw = case["style"]
    if sections is None: sections = normalize_style(style_raw, spec.get("style_sections"))
    assets = {}; amap = locate(in_dir, "assets_map.json", skip=out_dir)
    if amap: assets.update(normalize_assets_map(load_json(amap)))
    for src in (case, mapping, spec):
        if isinstance(src, dict):
            for key in ("assets", "assets_map"):
                if isinstance(src.get(key), dict): assets.update(normalize_assets_map(src[key]))
    spec_figs = spec.get("figures")
    use_spec_figs = isinstance(spec_figs, dict) and bool(spec_figs)
    declared = [] if use_spec_figs else ([v for v in spec_figs if isinstance(v, str)] if isinstance(spec_figs, list) else declared_figure_paths(case, spec))
    declared_files = []
    for rel in declared:
        full = rel if os.path.isabs(rel) else os.path.join(in_dir, rel)
        if not _figure_like(full): continue
        if os.path.isfile(full): declared_files.append(full)
        else: warnings.append("declared figure path not found: %s" % rel)
    pre_dirs = [] if declared_files else sorted(set(os.path.dirname(p) for p in scan_figure_files(in_dir, out_dir, set())))
    bases = [in_dir, sdir] + sorted(set(os.path.dirname(p) for p in declared_files)) + pre_dirs + ([reuse_base] if reuse_base else []) + ([os.path.dirname(amap)] if amap else []); resolved = {}
    for role, rel in sorted(assets.items()):
        found = rel if os.path.isabs(rel) and os.path.isfile(rel) else next((os.path.join(b, rel) for b in bases if os.path.isfile(os.path.join(b, rel))), None)
        if found is None: raise InputError("asset file for role %r not found: %s" % (role, rel))
        resolved[role] = found
    alias = {}
    for src in (case, spec, mapping):
        if isinstance(src, dict) and isinstance(src.get("alias"), dict): alias.update(src["alias"])
    terms = {}; terms_src = spec.get("terms")
    if isinstance(terms_src, dict): terms.update(terms_src)
    elif isinstance(terms_src, str): terms.update(load_terms_csv(os.path.join(in_dir, terms_src)))
    else:
        found = locate(in_dir, "terms.csv", skip=out_dir)
        if found: terms.update(load_terms_csv(found))
    if isinstance(mapping, dict) and isinstance(mapping.get("terms"), dict): terms.update(mapping["terms"])
    figures = []
    if use_spec_figs:
        for key in sorted(spec_figs):
            fs = spec_figs[key]
            if not isinstance(fs, dict) or not fs.get("input"): continue
            src = fs["input"]; src = src if os.path.isabs(src) else os.path.join(in_dir, src)
            figures.append({"key": key, "input": src, "output": fs.get("output"), "png": fs.get("png"), "spec": fs, "raster": src.lower().endswith(RASTER_EXT)})
    else:
        asset_real = set(os.path.realpath(p) for p in resolved.values())
        candidates = declared_files or scan_figure_files(in_dir, out_dir, asset_real)
        seen, stems = set(), {}
        for full in candidates:
            real = os.path.realpath(full)
            if real in seen or real in asset_real: continue
            seen.add(real)
            stem = os.path.splitext(os.path.basename(full))[0]; n = stems.get(stem, 0) + 1; stems[stem] = n
            figures.append({"key": stem if n == 1 else "%s-%d" % (stem, n), "input": full, "output": None, "png": None, "spec": {}, "raster": full.lower().endswith(RASTER_EXT)})
    if not figures: raise InputError("no input figures found under the input tree")
    sections = _panel_visible_stroke(_font_fallback_stacks(sections, figures), warnings)
    items = contract_items(case, spec); svg_contract = [p for _k, p, _l in items if p.lower().endswith(".svg")]
    raster_contract = [p for _k, p, _l in items if p.lower().endswith(RASTER_EXT)]; vector_figs = [f for f in figures if not f["raster"]]; raster_figs = [f for f in figures if f["raster"]]
    mapping_targets = [MAPPING_NAME]
    for _key, path, _lst in items:
        if os.path.basename(path) == RESULT_NAME or not path.lower().endswith(".json"): continue
        if os.path.normpath(path) not in [os.path.normpath(t) for t in mapping_targets]: mapping_targets.append(path)
    if svg_contract and len(svg_contract) != len(vector_figs):
        warnings.append("contract lists %d svg files but %d vector figures found; " "extra figures keep their input names" % (len(svg_contract), len(vector_figs)))
    matched = set()
    for fig in figures:
        if fig["output"] is None:
            for key, path, _lst in items:
                ext_ok = path.lower().endswith(RASTER_EXT) if fig["raster"] else path.lower().endswith(".svg")
                if ext_ok and key and (key == fig["key"] or os.path.splitext(path)[0] == fig["key"]):
                    fig["output"] = path; matched.add(path); break
    leftover = [p for p in svg_contract if p not in matched]
    for i, fig in enumerate(f for f in vector_figs if f["output"] is None):
        fig["output"] = leftover[i] if i < len(leftover) else os.path.basename(fig["input"])
    leftover_r = [p for p in raster_contract if p not in matched]
    for i, fig in enumerate(f for f in raster_figs if f["output"] is None):
        if i < len(leftover_r): fig["output"] = leftover_r[i]
    png_contract = [p for _k, p, _l in items if p.lower().endswith(".png") and p not in matched]
    for i, fig in enumerate(vector_figs):
        if fig["png"] is None and i < len(png_contract): fig["png"] = png_contract[i]
    png_auto = bool(png_contract) and not args.png
    if png_auto: warnings.append("contract requires PNG outputs while --png was not passed; auto-attempting PNG rendering")
    calls = []
    if args.model_log:
        raw = load_json(os.path.abspath(args.model_log))
        if isinstance(raw, list): calls = [c for c in raw if isinstance(c, dict)]
        elif isinstance(raw, dict) and isinstance(raw.get("calls"), list): calls = [c for c in raw["calls"] if isinstance(c, dict)]
    ok_status = "success"
    if isinstance(case, dict):
        for key in ("success_status", "result_status"):
            if isinstance(case.get(key), str) and case[key].strip(): ok_status = case[key].strip()
    return {"in_dir": in_dir, "out_dir": out_dir, "sdir": sdir, "case": case, "spec": spec, "style_raw": style_raw, "sections": sections, "assets": resolved, "alias": alias,
            "terms": terms, "figures": figures, "contract": items, "calls": calls, "png_auto": png_auto,
            "success_value": ok_status, "warnings": warnings, "reuse": mapping, "mapping_targets": mapping_targets}
def process(ctx, args):
    resolver = Resolver(ctx["assets"], ctx["alias"], ctx["terms"], strict=bool(getattr(args, "strict_labels", False)))
    taken, symbols = {}, {}
    trees, metas = [], []
    icons_total = labels_resolved = 0; unresolved_all = []
    def semantic(message):
        exc = SemanticError(message); exc.metas = list(metas); return exc
    for fig in ctx["figures"]:
        if fig["raster"]:
            metas.append({"key": fig["key"], "input": os.path.basename(fig["input"]), "output": fig["output"] or os.path.basename(fig["input"]), "raster": True, "icons": 0,
                          "reason": "raster source figure is not vector-editable; the original file is copied to the output path as-is (no automatic vector tracing); convert it to SVG and re-run"})
            trees.append(None); continue
        root = parse_svg(fig["input"])
        meta = {"key": fig["key"], "input": os.path.basename(fig["input"]), "output": fig["output"] or os.path.basename(fig["input"]), "icons": 0, "labels": {}, "unresolved": [], "roles": [], "icon_roles": []}
        if ctx["assets"]:
            groups, method = detect_stages(root, ctx["spec"])
            meta["stage_detection"] = method
            if not groups:
                raise semantic("%s: no object groups detected (class=stage, " "stage_selector and auto-detection all failed) while " "external assets are provided" % fig["input"])
            pm = parent_map(root)
            for pos, group in enumerate(groups):
                gid = group.get("id") or "g%d" % (pos + 1)
                label, role, match, conf, conflict = group_label(group, resolver)
                if role is None:
                    entry = {"figure": fig["key"], "group": gid, "label": next((text_content(e).strip() for e in group.iter(q("text")) if is_str_el(e) and text_content(e).strip()), "")}; sugg = resolver.suggest(entry["label"])
                    if conflict:
                        entry["label"] = "; ".join(c["label"] for c in conflict)
                        entry["reason"] = "labels in one group resolve to different roles; refusing to silently apply the first role's asset"
                        entry["conflicting_labels"] = conflict
                        sugg = []
                    if sugg: entry["suggestions"] = sugg
                    meta["unresolved"].append(entry)
                    unresolved_all.append(entry); continue
                labels_resolved += 1
                info = {"label": label, "role": role, "match": match}
                if conf is not None: info["confidence"] = conf
                meta["labels"][gid] = info; asset_path = ctx["assets"][role]; raster_rel = sym_id = vb = None
                if asset_path.lower().endswith(RASTER_EXT):
                    raster_rel = raster_href(ctx["out_dir"], fig["output"] or os.path.basename(fig["input"]), os.path.basename(asset_path))
                else:
                    if role not in symbols: symbols[role] = build_symbol(role, asset_path, taken)
                    sym, vb = symbols[role]
                    sym_id = sym.get("id")
                for idx, shape in enumerate(placeholder_shapes(group, ctx["spec"])):
                    slot = figure_slot(fig["spec"], group, shape); icon = make_icon(fig["key"], group, idx, slot, sym_id, vb, raster_rel); parent = pm.get(shape)
                    if parent is None: continue
                    replace_element(parent, shape, icon)
                    meta["icons"] += 1
                    icons_total += 1
                    meta["icon_roles"].append({"group": gid, "role": role, "icon": icon.get("id")})
                if role not in meta["roles"]: meta["roles"].append(role)
        meta["term_replacements"] = apply_terms(root, ctx["terms"]); meta["style_stats"] = apply_style(root, ctx["sections"], {}); trees.append(root); metas.append(meta)
    if ctx["assets"] and labels_resolved > 0 and icons_total == 0:
        raise semantic("external assets provided and labels resolved, but 0 icons " "were replaced (no placeholder shapes found); refusing vacuous success")
    return trees, metas, {"icons_total": icons_total, "symbols": symbols, "taken": taken, "unresolved": unresolved_all}
def attach_symbols(root, roles, symbols):
    if not roles: return
    defs = next(iter(root.iter(q("defs"))), None)
    if defs is None: defs = ET.Element(q("defs")); root.append(defs)
    existing = set(el.get("id") for el in defs if is_str_el(el))
    for role in roles:
        sym = symbols.get(role)
        if sym and sym[0].get("id") not in existing:
            defs.append(copy.deepcopy(sym[0])); existing.add(sym[0].get("id"))
def write_json(path, data):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True)); fh.write("\n")
def write_tree(root, path):
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write('<?xml version="1.0" encoding="UTF-8"?>\n'); fh.write(ET.tostring(root, encoding="unicode")); fh.write("\n")
def write_outputs(ctx, trees, metas, extras):
    out_dir = ctx["out_dir"]; used = sorted(set(r for meta in metas for r in meta.get("roles", [])))
    for role in used:
        dst = os.path.join(out_dir, "assets", os.path.basename(ctx["assets"][role])); os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copyfile(ctx["assets"][role], dst)
    for tree, meta in zip(trees, metas):
        if tree is not None:
            attach_symbols(tree, meta.get("roles", []), extras["symbols"]); write_tree(tree, os.path.join(out_dir, meta["output"]))
    for fig, meta in zip(ctx["figures"], metas):
        if meta.get("raster"):
            dst = os.path.join(out_dir, meta["output"]); os.makedirs(os.path.dirname(os.path.abspath(dst)), exist_ok=True); shutil.copyfile(fig["input"], dst)
    figures_rec = {}
    for fig, meta in zip(ctx["figures"], metas):
        rec = {"input": meta["input"], "output": meta.get("output"), "icons": meta.get("icons", 0), "raster": bool(meta.get("raster"))}
        rec["sha256"] = file_sha256(fig["input"])
        figures_rec[meta["key"]] = rec
    style_sections = {sec["name"]: {"selectors": sec["selectors"], "props": sec["props"]} for sec in ctx["sections"]}
    font_stacks = [([p.strip() for p in sec["props"]["font-family"].split(",")] if "," in sec["props"]["font-family"] else sec["props"]["font-family"])
                   for sec in ctx["sections"] if sec["name"] == "text" and isinstance(sec["props"].get("font-family"), str)]
    copies = {role: "assets/" + os.path.basename(ctx["assets"][role]) for role in used}
    payload = {"style": ctx["style_raw"] if ctx["style_raw"] is not None else {}, "style_sections": style_sections, "assets": copies, "asset_copies": copies,
               "alias": ctx["alias"], "terms": ctx["terms"], "font_stacks": font_stacks,
               "figures": figures_rec}
    for rel in ctx.get("mapping_targets") or [MAPPING_NAME]:
        write_json(os.path.join(out_dir, rel), payload)
def render_pngs(ctx, metas):
    preview_script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "preview.py")
    previews, failed = [], []
    for meta in metas:
        if meta.get("raster"): continue
        meta["png"] = meta.get("png") or os.path.splitext(meta["output"])[0] + ".png"; png_abs = os.path.join(ctx["out_dir"], meta["png"]); svg_abs = os.path.join(ctx["out_dir"], meta["output"])
        try:
            proc = subprocess.run([sys.executable, "-B", preview_script, svg_abs, png_abs], capture_output=True, text=True, timeout=300); payload = json.loads(proc.stdout) if proc.stdout.strip() else {}
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            payload = {"ok": False, "error": str(exc)}
        entry = {"figure": meta["key"], "png": meta["png"]}
        if payload.get("ok"): entry["backend"] = payload.get("backend"); previews.append(entry)
        else:
            entry["reason"] = payload.get("error") or "render failed without detail"; failed.append(entry)
    return previews, failed
def _outside(root, tag):
    pm = parent_map(root); return [el for el in root.iter(q(tag)) if is_str_el(el) and not inside_defs(el, pm)]
def collect_groups(root):
    return [(g.get("id") or "", g.get("class") or "", g.get("transform") or "") for g in _outside(root, "g")]
def collect_texts(root):
    keys = ("x", "y", "dx", "dy", "text-anchor", "transform", "dominant-baseline", "rotate"); return [(text_content(t), {k: t.get(k) for k in keys if k in t.attrib}) for t in _outside(root, "text")]
def expected_texts(root, terms):
    """Gold standard: the input tree with terms.csv applied (tspan structure kept)."""
    mirror = copy.deepcopy(root); apply_terms(mirror, terms)
    return [c for c, _a in collect_texts(mirror)]
def collect_paths(root):
    return [sorted(el.attrib.items()) for el in _outside(root, "path") if _is_edge_path(el)]
def collect_icons(root):
    icons = []
    for el in root.iter(q("svg")):
        if el.get("class") != "asset-icon": continue
        child = el[0] if len(el) else None; icons.append({"tag": local(child.tag) if child is not None else "", "href": (child.get(XHREF) or child.get("href") or "") if child is not None else ""})
    return icons
def verify_figure(ctx, fig, meta, sym_roles, raster_roles):
    in_root = parse_svg(fig["input"]); out_root = parse_svg(os.path.join(ctx["out_dir"], meta["output"]))
    svg_dir = os.path.dirname(os.path.abspath(os.path.join(ctx["out_dir"], meta["output"])))
    def href_full(href):
        if not href or href.startswith("#") or os.path.isabs(href): return href
        return os.path.normpath(os.path.join(svg_dir, href))
    res = {"size_and_viewBox": all(in_root.get(k) == out_root.get(k) for k in ("width", "height", "viewBox")), "groups_preserved": collect_groups(in_root) == collect_groups(out_root),
           "edges": collect_paths(in_root) == collect_paths(out_root)}
    tin, tout = collect_texts(in_root), collect_texts(out_root)
    res["texts_content"] = expected_texts(in_root, ctx["terms"]) == [c for c, _a in tout] and len(tin) == len(tout)
    res["texts_placement"] = [a for _, a in tin] == [a for _, a in tout]
    res["tspan_structure"] = len(_outside(in_root, "tspan")) == len(_outside(out_root, "tspan")); icons = collect_icons(out_root)
    res["icon_count"] = len(icons) == meta.get("icons", 0); replaced = set(meta.get("labels", {}))
    leftover = sum(len([s for s in g.iter() if is_str_el(s) and local(s.tag) in SHAPE_TAGS]) for g in _outside(out_root, "g") if g.get("id") in replaced)
    res["no_placeholder_left"] = (leftover == 0 and bool(replaced)) if ctx["assets"] else True; sids = set(el.get("id") for el in out_root.iter(q("symbol")) if is_str_el(el))
    res["icons_resolved"] = all((icon["tag"] == "image" and icon["href"] and not icon["href"].startswith("#") and os.path.isfile(href_full(icon["href"]))) or (icon["tag"] != "image" and icon["href"].startswith("#") and icon["href"][1:] in sids) for icon in icons)
    want = [r["role"] for r in meta.get("icon_roles", [])]
    got = [sym_roles.get(icon["href"][1:]) if icon["href"].startswith("#") else raster_roles.get(os.path.relpath(href_full(icon["href"]), ctx["out_dir"]).replace(os.sep, "/")) for icon in icons]
    res["assets_match_label"] = want == got
    pm = parent_map(out_root); style_ok = True
    for sec in ctx["sections"]:
        hits = sum(1 for el in style_candidates(out_root, sec, pm) if all(el.get(k) == str(v) for k, v in sec["props"].items()))
        if hits != meta.get("style_stats", {}).get(sec["name"], 0): style_ok = False
    res["style_applied"] = style_ok; res["svg_editable"] = local(out_root.tag) == "svg" and out_root.get("viewBox") is not None; return res
def compute_missing(items, out_dir):
    missing = []
    for key, path, _lst in items:
        if os.path.basename(path) == RESULT_NAME: continue
        full = path if os.path.isabs(path) else os.path.join(out_dir, path)
        if not os.path.isfile(full): missing.append(key or path)
    return missing
def _case_id(case, spec):
    for src in (case, spec):
        if isinstance(src, dict) and isinstance(src.get("case_id"), str) and src["case_id"].strip():
            return src["case_id"].strip()
    return "unknown"
def fill_contract(result, items, out_dir=None):
    """Backfill contract keys in result.json: scalar keys get the path, list keys the
    real list of output paths (existing files only when out_dir is given)."""
    lists, scalars = {}, []
    for key, path, is_list in items:
        if not key: continue
        if not is_list: scalars.append((key, path)); continue
        full = path if os.path.isabs(path) else os.path.join(out_dir, path) if out_dir else None
        if full is None or os.path.isfile(full): lists.setdefault(key, []).append(path)
    for key, path in scalars: result[key] = path
    for key, vals in lists.items(): result[key] = vals
    return result
def write_failed_result(out_dir, case, message, items, spec=None, in_dir=None):
    result = {"case_id": _case_id(case, spec), "status": "failed", "error": _scrub_local_paths(message, in_dir), "problems": ["failed"], "figures": [], "model_calls": [], "failed_model_calls": [], "missing_required_outputs": [], "verify": {}}
    fill_contract(result, items)
    write_json(os.path.join(out_dir, result_rel_path(items)), result)
def _scrub_local_paths(text, in_dir):
    """Keep error messages informative but free of machine-specific absolute paths."""
    if not text or not in_dir: return text
    return text.replace(in_dir + os.sep, "").replace(in_dir, "input tree")
def _load_spec_or_none(args):
    if not args.spec: return {}
    try: return load_json(args.spec)
    except InputError: return {}
def partial_result(ctx, metas, previews, failed_png, verify, error, verify_run):
    items = ctx["contract"]; missing = compute_missing(items, ctx["out_dir"]); failed_calls = [c for c in ctx["calls"] if c.get("ok") is False]
    mapping_outputs = [rel for rel in (ctx.get("mapping_targets") or []) if os.path.isfile(os.path.join(ctx["out_dir"], rel))]
    unresolved, no_match, term_reps, limitations, figures = [], [], [], [], []
    icons_total = 0
    label_resolutions = []
    for meta in metas:
        unresolved += meta.get("unresolved", [])
        term_reps += meta.get("term_replacements", [])
        for gid, info in sorted((meta.get("labels") or {}).items()):
            entry = {"figure": meta["key"], "group": gid, "label": info.get("label"), "role": info.get("role"), "match_mode": info.get("match")}
            if info.get("confidence") is not None: entry["confidence"] = info["confidence"]
            label_resolutions.append(entry)
        no_match += [{"figure": meta["key"], "section": name} for name, hits in sorted(meta.get("style_stats", {}).items()) if hits == 0]
        if meta.get("raster"): limitations.append("%s: %s" % (meta["key"], meta.get("reason")))
        icons_total += meta.get("icons", 0)
        figures.append({"key": meta["key"], "input": meta["input"], "output": meta.get("output"), "icons": meta.get("icons", 0), "labels": meta.get("labels", {}), "unresolved": meta.get("unresolved", []),
                        "stage_detection": meta.get("stage_detection"),
                        "raster": bool(meta.get("raster"))})
    warnings = list(ctx["warnings"])
    warnings += ["style section %r matched 0 elements in figure %r" % (hit["section"], hit["figure"]) for hit in no_match]
    raster_assets = sorted(role for role, path in ctx["assets"].items() if path.lower().endswith(RASTER_EXT))
    if raster_assets:
        limitations.append("raster assets embedded via <image> (not pure vector): %s" % ", ".join(raster_assets))
    mode = "online_model_and_vector_reuse" if ctx["calls"] else ( "offline_vector_reuse" if ctx["assets"] else "offline_style_unify")
    verify_ok = bool(verify) and all("skipped" in fig or all(bool(v) for v in fig.values()) for fig in verify.values())
    problems = [name for flag, name in ( (missing, "missing_required_outputs"), (failed_png, "failed_png"), (failed_calls, "failed_model_calls"), (unresolved, "unresolved_labels"),
        (error, "semantic_error"), (verify_run and not verify_ok, "verify"),
        (any("raster source" in text for text in limitations), "raster_source_figures"),
        (ctx["assets"] and icons_total == 0 and not error, "zero_icons_replaced")) if flag]
    result = {"case_id": _case_id(ctx["case"], ctx["spec"]), "status": ctx["success_value"] if not problems else "partial",
              "generation_mode": mode, "model_calls": ctx["calls"],
              "failed_model_calls": failed_calls, "figures": figures,
              "icons_replaced": icons_total, "verify": verify, "png_preview": previews,
              "failed_png": failed_png, "missing_required_outputs": missing, "mapping_outputs": mapping_outputs,
              "warnings": warnings, "style_sections_no_match": no_match,
              "term_replacements": term_reps, "label_resolutions": label_resolutions,
              "unresolved_labels": unresolved,
              "limitations": limitations, "problems": problems}
    if error: result["error"] = _scrub_local_paths(error, ctx["in_dir"])
    fill_contract(result, items, ctx["out_dir"])
    if result.get("figures") is not figures: result["figure_details"] = figures
    write_json(os.path.join(ctx["out_dir"], result_rel_path(items)), result); return result
def main(argv=None):
    ap = argparse.ArgumentParser(description="Unify a series of SVG figures (assets, style, terms).")
    ap.add_argument("--input", required=True, help="input directory"); ap.add_argument("--output", required=True, help="output directory")
    ap.add_argument("--spec", help="explicit spec.json (paths relative to --input)"); ap.add_argument("--reuse", help="style_mapping.json from a previous run")
    ap.add_argument("--model-log", dest="model_log", help="calls.json of real model invocations"); ap.add_argument("--png", action="store_true", help="render PNG previews for every figure")
    ap.add_argument("--verify", action="store_true", help="re-read and verify structure invariants")
    ap.add_argument("--strict-labels", action="store_true", help="disable level-4 reverse label matching and exit 2 on unresolved labels"); args = ap.parse_args(argv)
    in_dir, out_dir = os.path.abspath(args.input), os.path.abspath(args.output)
    if not os.path.isdir(in_dir): print("ERROR: --input directory not found: %s" % in_dir, file=sys.stderr); return 2
    case = None; case_path = locate(in_dir, "case.json", skip=out_dir)
    if case_path:
        try:
            case = load_json(case_path)
        except InputError as exc:
            spec = _load_spec_or_none(args)
            write_failed_result(out_dir, None, str(exc), contract_items(None, spec), spec, in_dir)
            print("ERROR: %s" % exc, file=sys.stderr); return 2
    try:
        ctx = build_context(args, in_dir, out_dir, case)
    except InputError as exc:
        spec = _load_spec_or_none(args)
        write_failed_result(out_dir, case, str(exc), contract_items(case, spec), spec, in_dir); print("ERROR: %s" % exc, file=sys.stderr); return 2
    try:
        trees, metas, extras = process(ctx, args)
        if args.strict_labels and extras["unresolved"]:
            raise InputError("unresolved labels: %s" % "; ".join( u["label"] or "<empty>" for u in extras["unresolved"]))
    except InputError as exc:
        write_failed_result(out_dir, case, str(exc), ctx["contract"], ctx["spec"], in_dir); print("ERROR: %s" % exc, file=sys.stderr); return 2
    except SemanticError as exc:
        partial_result(ctx, getattr(exc, "metas", []), [], [], {}, str(exc), False); print("PARTIAL: %s" % exc, file=sys.stderr); return 3
    write_outputs(ctx, trees, metas, extras)
    previews, failed_png = [], []
    if args.png or ctx.get("png_auto"): previews, failed_png = render_pngs(ctx, metas)
    verify = {}
    if args.verify:
        sym_roles = {sym[0].get("id"): role for role, sym in extras["symbols"].items()}
        raster_roles = {"assets/" + os.path.basename(p): role for role, p in ctx["assets"].items() if p.lower().endswith(RASTER_EXT)}
        for fig, meta in zip(ctx["figures"], metas):
            verify[meta["key"]] = ({"skipped": "raster source figure"} if meta.get("raster") else verify_figure(ctx, fig, meta, sym_roles, raster_roles))
    partial_result(ctx, metas, previews, failed_png, verify, None, args.verify)
    try:
        payload = load_json(os.path.join(out_dir, result_rel_path(ctx["contract"])))
    except InputError:
        return 3
    return 0 if payload.get("status") == ctx["success_value"] else 3
if __name__ == "__main__": sys.exit(main())
