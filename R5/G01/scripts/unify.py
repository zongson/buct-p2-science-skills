#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unify a series of editable SVG figures (part 1: model, edits, verification).

The rasterizer and preview checks live in unify_png.py (same directory) and
are imported below; the CLI entry point is main() and runs at the end.
"""
import argparse
import copy
import hashlib
import json
import os
import re
import sys
import xml.etree.ElementTree as ET

if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

SVG_NS = "http://www.w3.org/2000/svg"
XLINK_NS = "http://www.w3.org/1999/xlink"
ET.register_namespace("", SVG_NS)
ET.register_namespace("xlink", XLINK_NS)
PLACEHOLDER_TAGS = {"circle", "ellipse", "rect", "polygon"}
BROWSERS = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/chromium", "/usr/bin/chromium-browser", "/usr/bin/google-chrome",
    "/usr/bin/microsoft-edge", "/snap/bin/chromium",
]


class InputError(Exception):
    pass


def q(name):
    return "{%s}%s" % (SVG_NS, name)


def use_href(el):
    """href of a <use>; accepts both namespaced and plain forms."""
    return el.get("{%s}href" % XLINK_NS) or el.get("href") or ""


def local(tag):
    return tag.split("}", 1)[1] if "}" in tag else tag


def load_json(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise InputError("cannot read JSON %s: %s" % (path, e))


def expected_success_status(in_dir):
    """Read an explicit success token from case.json/task.md; the platform
    convention for a completed result is 'success'."""
    case_path = os.path.join(in_dir, "case.json")
    if os.path.isfile(case_path):
        case = load_json(case_path)
        for key in ("success_status", "result_status"):
            if isinstance(case.get(key), str) and case[key].strip():
                return case[key].strip()
        item = (case.get("output_contract") or {}).get("status") if isinstance(case.get("output_contract"), dict) else None
        if isinstance(item, dict) and isinstance(item.get("value"), str) and item["value"].strip():
            return item["value"].strip()
        if isinstance(item, str) and item.strip():
            return item.strip()
    task_path = os.path.join(in_dir, "task.md")
    if os.path.isfile(task_path):
        try:
            with open(task_path, encoding="utf-8-sig") as f:
                text = f.read()
        except OSError:
            text = ""
        patterns = [
            r"status[^\n。；;]{0,80}?(?:设为|设置为|写为|填为|应为|必须为|为)\s*[`\"']?([A-Za-z][A-Za-z0-9_-]*)",
            r"status[^\n.]{0,80}?(?:set to|should be|must be|is)\s*[`\"']?([A-Za-z][A-Za-z0-9_-]*)",
        ]
        for pat in patterns:
            m = re.search(pat, text, re.I)
            if m and m.group(1).lower() not in ("field", "value", "status"):
                return m.group(1)
    return "success"


def parse_svg(path):
    try:
        root = ET.parse(path).getroot()
    except (ET.ParseError, OSError) as e:
        raise InputError("cannot parse SVG %s: %s" % (path, e))
    return check_svg_root(root, path)


def check_svg_root(root, name):
    if local(root.tag) != "svg":
        raise InputError("%s is not an SVG document" % name)
    for el in root.iter():
        if local(el.tag) == "script" or any(k.lower().startswith("on") for k in el.attrib):
            raise InputError("%s contains script/event handlers; refusing active content" % name)
    # drop the default SVG namespace so serialized output has no ns0: prefixes
    for el in root.iter():
        if "}" in el.tag and el.tag.split("}", 1)[0][1:] == SVG_NS:
            el.tag = el.tag.split("}", 1)[1]
        for k in list(el.attrib):
            if "}" in k:
                ns, _, nm = k.partition("}")
                if ns[1:] == SVG_NS:
                    v = el.attrib.pop(k)
                    el.set(nm, v)
    return root


def parse_vb(text):
    return [float(p) for p in re.split(r"[\s,]+", text.strip()) if p != ""]


def viewbox(root):
    vb = root.get("viewBox")
    if vb:
        try:
            parts = parse_vb(vb)
            if len(parts) != 4:
                raise ValueError
            return parts
        except ValueError:
            raise InputError("bad viewBox %r on svg" % vb)
    try:
        return [0.0, 0.0, float(root.get("width")), float(root.get("height"))]
    except (TypeError, ValueError):
        raise InputError("svg lacks viewBox and numeric width/height")


def stages(root):
    return [g for g in root.iter() if local(g.tag) == "g" and "stage" in (g.get("class") or "").split()]


def placeholders(group):
    return [el for el in group.iter()
            if local(el.tag) in PLACEHOLDER_TAGS and (el.get("id") or "").startswith("placeholder")]


def bbox(el):
    t = local(el.tag)
    g = lambda k: float(el.get(k, 0) or 0)
    if t == "circle":
        cx, cy, r = g("cx"), g("cy"), g("r")
        return cx - r, cy - r, 2 * r, 2 * r
    if t == "ellipse":
        cx, cy, rx, ry = g("cx"), g("cy"), g("rx"), g("ry")
        return cx - rx, cy - ry, 2 * rx, 2 * ry
    if t == "polygon":
        nums = [float(x) for x in re.findall(r"[-+]?(?:\d+\.?\d*|\.\d+)", el.get("points") or "")]
        if len(nums) < 6 or len(nums) % 2:
            raise InputError("polygon %r needs at least three points" % el.get("id"))
        xs, ys = nums[0::2], nums[1::2]
        return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
    return g("x"), g("y"), g("width"), g("height")


def edges(root):
    """Connector paths of the figure (asset <symbol> content excluded)."""
    out = []

    def walk(el, inside):
        inside = inside or local(el.tag) == "symbol"
        if not inside and local(el.tag) == "path" and el.get("d") is not None:
            out.append(el.get("d"))
        for ch in el:
            walk(ch, inside)
    walk(root, False)
    return out


def edge_elems(root):
    """Connector <path> elements: paths outside <defs>/<symbol> (asset art)."""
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


def texts(root):
    """Visible <text> elements (not the text inside a referenced <symbol>)."""
    out = []

    def walk(el, inside):
        inside = inside or local(el.tag) == "symbol"
        if not inside and local(el.tag) == "text":
            out.append(el)
        for ch in el:
            walk(ch, inside)
    walk(root, False)
    return out


def text_contents(root):
    return ["".join(el.itertext()).strip() for el in texts(root)]


def stage_labels(group):
    return [" ".join(s.split()) for s in text_contents(group) if s and s.strip()]


def stage_label(group):
    labels = stage_labels(group)
    return labels[0] if labels else ""


def transforms(root):
    return [g.get("transform") for g in stages(root)]


def group_ids(root):
    return [g.get("id") for g in stages(root)]


def fmt(v):
    return ("%.4f" % v).rstrip("0").rstrip(".")


def slug(s):
    return re.sub(r"[^A-Za-z0-9_-]", "-", s)


_ASCII_ID = re.compile(r"^[A-Za-z0-9_-]+$")


def role_symbol_id(role):
    """Deterministic, collision-free XML NCName for an asset role.

    A pure-ASCII role (``cell``, ``sensor_a``) keeps the readable, backward
    compatible ``asset-<role>`` form. A role that contains non-ASCII
    characters, or whose slug would drop characters (collapse to ``-`` or to
    an empty string), appends an 8-hex SHA-256 digest of the role's UTF-8
    bytes, as in ``asset-<ascii-part-or-u>-<sha8>``. Distinct roles therefore
    never share a symbol id even when their ASCII remnants collide, and the
    same role always maps to the same id (deterministic and reproducible)."""
    if not isinstance(role, str) or not role:
        raise InputError("asset role must be a non-empty string")
    digest = hashlib.sha256(role.encode("utf-8")).hexdigest()[:8]
    asc = re.sub(r"[^A-Za-z0-9_-]", "", role)
    if _ASCII_ID.match(role):
        return "asset-" + role
    return "asset-%s-%s" % (asc or "u", digest)


def prefix_ids(el, prefix):
    idmap = {}
    for e in el.iter():
        i = e.get("id")
        if i and not i.startswith(prefix):
            idmap[i] = prefix + i
            e.set("id", idmap[i])
    for e in el.iter():
        for k, v in list(e.attrib.items()):
            if k.endswith("href") and v.startswith("#") and v[1:] in idmap:
                e.set(k, "#" + idmap[v[1:]])
            elif "url(#" in v:
                e.set(k, re.sub(r"url\(#([^)]+)\)",
                                lambda m: "url(#" + idmap.get(m.group(1), m.group(1)) + ")", v))


def prepare_assets(assets_in, in_dir):
    """Parse each approved asset and wrap its content as a <symbol>."""
    out = {}
    for role, rel in assets_in.items():
        if not isinstance(rel, str):
            raise InputError("asset %r must be an SVG path string" % role)
        path = rel if os.path.isabs(rel) else os.path.join(in_dir, rel)
        root = parse_svg(path)
        try:
            with open(path, "rb") as f:
                raw = f.read()
        except OSError as e:
            raise InputError("cannot read asset %s: %s" % (path, e))
        sid = role_symbol_id(role)
        sym = ET.Element(q("symbol"))
        sym.set("id", sid)
        sym.set("viewBox", " ".join(fmt(v) for v in viewbox(root)))
        for child in list(root):
            c = copy.deepcopy(child)
            prefix_ids(c, role_symbol_id(role) + "-")
            sym.append(c)
        out[role] = {"file": os.path.basename(path), "sid": sid, "symbol": sym, "bytes": raw}
    seen = {}
    for role, a in out.items():
        if a["sid"] in seen:
            raise InputError("asset roles %r and %r share symbol id %r; rename one role"
                             % (seen[a["sid"]], role, a["sid"]))
        seen[a["sid"]] = role
    return out


def write_asset_copies(assets, out_dir):
    """Write byte-identical standalone copies of approved materials so the
    mapping remains usable without extracting artwork from <symbol>."""
    used = set()
    copies = {}
    for role, asset in assets.items():
        base = os.path.basename(asset["file"].replace("\\", "/")) or (slug(role) + ".svg")
        stem, ext = os.path.splitext(base)
        candidate = base
        if candidate.lower() in used:
            candidate = (stem + "-" + slug(role) + ext)
        n = 2
        while candidate.lower() in used:
            candidate = "%s-%d%s" % (stem, n, ext)
            n += 1
        used.add(candidate.lower())
        rel = "assets/" + candidate
        dest = os.path.join(out_dir, "assets", candidate)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        with open(dest, "wb") as f:
            f.write(asset["bytes"])
        copies[role] = rel
    return copies


def font_stacks(style):
    """Ordered fallbacks recorded beside the approved primary font. The SVG
    keeps the exact approved font-family value; reuse on another machine can
    use this stack when the primary face is unavailable."""
    out = {}
    for props in style.values():
        if not isinstance(props, dict) or not isinstance(props.get("font-family"), str):
            continue
        raw = props["font-family"]
        names = [p.strip().strip("'\"") for p in raw.split(",") if p.strip().strip("'\"")]
        low = names[0].lower() if names else ""
        if any(k in low for k in ("mono", "courier", "consolas")):
            tail = ["Liberation Mono", "DejaVu Sans Mono", "monospace"]
        elif any(k in low for k in ("serif", "times", "georgia")):
            tail = ["Liberation Serif", "DejaVu Serif", "serif"]
        else:
            tail = ["Arial", "Helvetica", "Liberation Sans", "DejaVu Sans", "sans-serif"]
        stack = []
        for name in names + tail:
            if name.lower() not in [x.lower() for x in stack]:
                stack.append(name)
        out[raw] = stack
    return out


DEFAULT_TAGS = {"panel": ["rect.panel"], "text": ["text"]}


def default_sections(style):
    """'panel' targets rect.panel (a rect with class panel); 'text' targets
    <text> (tspan inherits from it); other sections fall back to a tag or
    class named like the section. spec.style_sections may override."""
    out = {}
    for sec in style:
        if sec in DEFAULT_TAGS:
            out[sec] = list(DEFAULT_TAGS[sec])
        else:
            out[sec] = [sec, sec + "." + sec]
    return out


def resolve_role(label, assets, aliases):
    """Stage label -> asset role, through aliases. Returns (role, error)."""
    if label and label in assets:
        return label, None
    if label and label in aliases:
        r = aliases[label]
        if r in assets:
            return r, None
        return None, "alias %r -> %r is not an asset role" % (label, r)
    if not label and len(assets) == 1:
        return next(iter(assets)), None
    return None, "stage text %r has no asset (roles: %s)" % (label, ", ".join(assets))


def resolve_stage_label(group, assets, aliases):
    """Pick the stage text that resolves to an asset role; extra annotations
    such as numbers/captions in the same group do not hide the object label."""
    labels = stage_labels(group)
    for label in labels:
        role, err = resolve_role(label, assets, aliases)
        if err is None:
            return label, role, None
    label = labels[0] if labels else ""
    role, err = resolve_role(label, assets, aliases)
    return label, role, err


def _spec_match(el, spec):
    """spec: 'rect' (any rect), 'rect.panel' (rect with class panel) or an
    element carrying class==spec."""
    t = local(el.tag)
    cls = (el.get("class") or "").split()
    if "." in spec:
        tag, _, cname = spec.partition(".")
        return t == tag and cname in cls
    return t == spec or spec in cls


def _is_edge(el):
    """Connector elements of the figure skeleton: <path> outside <defs>,
    and paths whose id starts with 'edge'."""
    return local(el.tag) == "path" and (el.get("id") or "").startswith("edge")


def style_hits(root, style, sections):
    """Return {(sec, id(el)): (el, props)} for every element a style section
    targets. Content inside <symbol>/<defs> is asset artwork and is never
    restyled; connector paths (id "edge*") are kept exactly as given."""
    out = {}
    for sec, props in style.items():
        if not isinstance(props, dict):
            raise InputError("style section %r must be an object" % sec)
        specs = sections.get(sec) or [sec]
        if not isinstance(specs, list) or not all(isinstance(s, str) for s in specs):
            raise InputError("style_sections[%r] must be a list of selector strings" % sec)

        def walk(el, skip):
            t = local(el.tag)
            skip = skip or t in ("symbol", "defs") or _is_edge(el)
            if not skip and any(_spec_match(el, s) for s in specs):
                out[(sec, id(el))] = (el, props)
            for ch in el:
                walk(ch, skip)

        walk(root, False)
    return out


def _inline_decls(el):
    decls = []
    for part in (el.get("style") or "").split(";"):
        if ":" in part:
            k, v = part.split(":", 1)
            decls.append([k.strip(), v.strip()])
    return decls


def _set_style_props(el, props):
    decls = _inline_decls(el)
    index = {k.lower(): i for i, (k, _) in enumerate(decls)}
    for k, v in props.items():
        if k.lower() in index:
            decls[index[k.lower()]][1] = str(v)
        el.set(k, str(v))
    if decls:
        el.set("style", "; ".join("%s:%s" % (k, v) for k, v in decls))


def _effective_style(el, key):
    for k, v in _inline_decls(el):
        if k.lower() == key.lower():
            return v
    return el.get(key)


def apply_style(root, style, sections):
    hits = {sec: 0 for sec in style}
    found = style_hits(root, style, sections)
    for sec, props in style.items():
        for (s2, _), (el, pr) in found.items():
            if s2 != sec:
                continue
            _set_style_props(el, pr)
            hits[sec] += 1
    return hits


def slot_values(slot, fig_key):
    """A slot is the icon AREA in the group's own coordinate system: {x, y,
    size} = top-left corner and side of the square box the icon occupies.
    Legacy keys cx/cy are read as the top-left too (never as a centre); a
    missing coordinate defaults to 0."""
    if not isinstance(slot, dict):
        raise InputError("figure %s: slots must be objects {x, y, size}" % fig_key)
    xy = "x" in slot or "y" in slot or ("cx" not in slot and "cy" not in slot)
    try:
        x = float(slot.get("x", 0) if xy else slot.get("cx", 0))
        y = float(slot.get("y", 0) if xy else slot.get("cy", 0))
        size = float(slot["size"])
    except (KeyError, TypeError, ValueError):
        raise InputError("figure %s: slots must give numeric x, y (top-left of the area) and size" % fig_key)
    if size <= 0:
        raise InputError("figure %s: slots.size must be positive" % fig_key)
    return x, y, size


def build_icons(group, fig_key, slots, assets, aliases):
    """Replace this stage's placeholders by nested <svg> icons referencing the
    asset symbol. slots: one slot dict (or None) per placeholder. The icon's
    top-left corner is the slot's (x, y): the slot is the icon AREA. Returns
    fill records."""
    fills = []
    phs = placeholders(group)
    if not phs:
        return fills
    label, role, err = resolve_stage_label(group, assets, aliases)
    if err:
        raise InputError("figure %s: %s" % (fig_key, err))
    for i, ph in enumerate(phs):
        slot = slots[i] if i < len(slots) else None
        if slot is not None:
            ix, iy, sz = slot_values(slot, fig_key)
        else:
            bx, by, bw, bh = bbox(ph)
            sz = min(bw, bh)
            if sz <= 0:
                raise InputError("figure %s: placeholder %r has no size" % (fig_key, ph.get("id")))
            ix, iy = bx + (bw - sz) / 2, by + (bh - sz) / 2
        idx = list(group).index(ph)
        group.remove(ph)
        icon = ET.Element(q("svg"))
        icon.set("id", "icon-%s-%s-%d" % (fig_key, group.get("id", "?"), i))
        icon.set("class", "asset-icon")
        icon.set("x", fmt(ix)); icon.set("y", fmt(iy))
        icon.set("width", fmt(sz)); icon.set("height", fmt(sz))
        icon.set("overflow", "hidden")
        use = ET.SubElement(icon, "use")
        use.set("{%s}href" % XLINK_NS, "#" + assets[role]["sid"])
        icon.tail = "\n    "
        group.insert(idx, icon)
        fills.append({"stage": group.get("id"), "label": label, "role": role,
                      "asset": assets[role]["file"], "x": ix, "y": iy, "size": sz})
    return fills


def figure_slots(fs, src_root, fig_key):
    """slots -> {stage id: [slot dict, ...]}; a stage may share the figure slot,
    override it in figure.slots[<id>], or a figure may give 'stages': {<id>: slot}."""
    decl = fs.get("slots")
    stages_map = fs.get("stages")
    default = None
    per_stage = {}
    if isinstance(decl, dict) and ("size" in decl or "x" in decl or "y" in decl or "cx" in decl or "cy" in decl):
        default = decl
    elif isinstance(decl, dict):
        per_stage = dict(decl)
    elif decl is not None:
        raise InputError("figure %s: slots must be an object" % fig_key)
    if stages_map is not None and not isinstance(stages_map, dict):
        raise InputError("figure %s: stages must be an object" % fig_key)
    if isinstance(stages_map, dict):
        per_stage.update(stages_map)
    out = {}
    for g in stages(src_root):
        sid = g.get("id")
        slot = per_stage.get(sid, default)
        if isinstance(slot, list):
            out[sid] = slot
        elif slot is not None:
            out[sid] = [slot] * len(placeholders(g))
        else:
            out[sid] = [None] * len(placeholders(g))
    return out


def build_figure(fig_key, fs, in_dir, style, sections, assets, aliases):
    root = parse_svg(os.path.join(in_dir, fs["input"]))
    out = copy.deepcopy(root)
    sg = stages(out)
    if not sg:
        raise InputError("figure %s has no <g class='stage'> groups" % fig_key)
    slots = figure_slots(fs, root, fig_key)
    for g in sg:
        if len(slots.get(g.get("id"), [])) < len(placeholders(g)):
            raise InputError("figure %s: not enough slots for stage %r" % (fig_key, g.get("id")))
    hits = apply_style(out, style, sections) if style else {}
    fills = []
    for g in sg:
        fills.extend(build_icons(g, fig_key, slots.get(g.get("id"), []), assets, aliases))
    used = {f["role"] for f in fills}
    if used:
        defs = next((d for d in out if local(d.tag) == "defs"), None)
        if defs is None:
            defs = ET.Element(q("defs"))
            pos = 0
            for i, ch in enumerate(list(out)):
                if local(ch.tag) in ("title", "desc"):
                    pos = i + 1
            out.insert(pos, defs)
            defs.tail = "\n"
        for role, a in assets.items():
            if role in used:
                s = copy.deepcopy(a["symbol"])
                s.tail = "\n"
                defs.append(s)
    return {"root": out, "input_path": os.path.join(in_dir, fs["input"]),
            "fills": fills, "style_hits": hits, "viewbox": viewbox(root)}


def write_figure(fs, built, out_dir):
    out_path = os.path.join(out_dir, fs["output"])
    os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
    ET.ElementTree(built["root"]).write(out_path, encoding="utf-8", xml_declaration=True)
    return {"out_path": out_path, "input_path": built["input_path"], "fills": built["fills"],
            "style_hits": built["style_hits"], "viewbox": built["viewbox"]}


def verify_figure(rec, fs, style, sections, assets, aliases):
    """Re-read input and output SVGs from disk, compare invariants."""
    src = parse_svg(rec["input_path"])
    dst = parse_svg(rec["out_path"])
    c = {
        "size_and_viewBox": (src.get("width"), src.get("height")) == (dst.get("width"), dst.get("height"))
        and src.get("viewBox") == dst.get("viewBox"),
        "stage_transforms": transforms(src) == transforms(dst),
        "stage_order": group_ids(src) == group_ids(dst),
        "stage_count": len(stages(src)) == len(stages(dst)),
        "edges": edges(src) == edges(dst),
        "texts_content": text_contents(src) == text_contents(dst),
    }

    def _anchors(t):
        return [(e.get("x"), e.get("y"), e.get("text-anchor"), e.get("dx"), e.get("dy"),
                 e.get("transform"), e.get("rotate"), e.get("dominant-baseline"))
                for e in texts(t)]
    c["texts_placement"] = _anchors(src) == _anchors(dst)
    c["edges_attrs"] = [dict(e.attrib) for e in edge_elems(src)] == \
        [dict(e.attrib) for e in edge_elems(dst)]
    src_ph = sum(len(placeholders(g)) for g in stages(src))
    dst_icons = [el for el in dst.iter() if local(el.tag) == "svg" and (el.get("id") or "").startswith("icon-")]
    c["icon_count"] = len(dst_icons) == src_ph
    c["no_placeholder_left"] = not any(placeholders(g) for g in stages(dst))
    sym_ids = {s.get("id") for s in dst.iter() if local(s.tag) == "symbol"}
    c["icons_resolved"] = all(use_href(u).lstrip("#") in sym_ids
                              for ic in dst_icons for u in ic.iter() if local(u.tag) == "use")
    role_ids = {a["sid"]: role for role, a in assets.items()}
    roles_ok = True
    for g in stages(dst):
        _, role, err = resolve_stage_label(g, assets, aliases)
        for ic in g:
            if not (ic.get("id") or "").startswith("icon-"):
                continue
            hrefs = [use_href(u).lstrip("#") for u in ic.iter() if local(u.tag) == "use"]
            if err or not hrefs or any(role_ids.get(h) != role for h in hrefs):
                roles_ok = False
    c["assets_match_label"] = roles_ok
    c["style_applied"] = all(_effective_style(el, k) == str(v)
                             for el, props in style_hits(dst, style, sections).values()
                             for k, v in props.items())
    return all(c.values()), c




_png_mod = None


def _pnglib():
    global _png_mod
    if _png_mod is None:
        import sys as _s
        import importlib
        d = os.path.dirname(os.path.abspath(__file__))
        if d not in _s.path:
            _s.path.insert(0, d)
        _png_mod = importlib.import_module("unify_png")
    return _png_mod


def build_contract(spec, in_dir, out_dir):
    """(contract, missing): contract from spec or input case.json; list of
    required outputs (by contract field name) that do not exist. A mandatory
    item without a usable path value is missing too."""
    contract = spec.get("contract")
    if contract is None:
        cj = os.path.join(in_dir, "case.json")
        if os.path.exists(cj):
            contract = load_json(cj).get("output_contract") or {}
    if not isinstance(contract, dict):
        raise InputError("output_contract must be an object")
    missing = []
    non_file_keys = {"status", "case_id", "mode", "limitations", "delivery_status"}
    for key, item in contract.items():
        if key in non_file_keys or not isinstance(item, dict):
            continue
        if item.get("type") not in (None, "path", "file"):
            continue
        required = item.get("required") is True
        if required:
            rel = item.get("value")
            if not isinstance(rel, str) or not rel or not os.path.exists(os.path.join(out_dir, rel)):
                missing.append(key)
    return contract, missing


def _req(item):
    return isinstance(item, dict) and item.get("required") is True


# result.json keys produced by this script; a case output_contract entry with
# the same name never overwrites them (they are already reported truthfully).
RESULT_RESERVED_KEYS = {
    "case_id", "task_id", "status", "generation_mode", "model_calls", "note",
    "style_mapping", "outputs", "output_contract", "missing_required_outputs",
    "failed_png", "png_not_generated_when_required", "failed_model_calls",
    "figures", "png_preview", "rendered_overlap", "verify",
}


def contract_deliverable_fields(contract):
    """Output-contract fields that identify the delivered artifacts, promoted to
    the top level of result.json next to ``outputs`` (kept for backward
    compatibility). Reserved reporting keys are excluded so a contract entry
    cannot mask the script's own status/verify fields."""
    out = {}
    for key, item in contract.items():
        if key in RESULT_RESERVED_KEYS:
            continue
        if isinstance(item, dict):
            out[key] = item.get("value")
        else:
            out[key] = item
    return out


def main(argv=None):
    ap = argparse.ArgumentParser(description="Unify a series of SVG figures.")
    ap.add_argument("--input", required=True, help="input directory")
    ap.add_argument("--output", required=True, help="output directory")
    ap.add_argument("--spec", required=True, help="spec.json path")
    ap.add_argument("--png", action="store_true", help="export PNG previews")
    ap.add_argument("--verify", action="store_true", help="re-read outputs, check invariants")
    ap.add_argument("--browser", default=None,
                    help="browser executable for --png ('NONE' disables the browser backend)")
    ap.add_argument("--font-dir", default=None,
                    help="extra directory with TTF/OTF fonts for the built-in rasterizer")
    ap.add_argument("--model-log", default=None,
                    help="JSON list of real image-model calls (tool, purpose, input, output, ok); "
                         "recorded verbatim in result.json.model_calls")
    args = ap.parse_args(argv)
    try:
        spec = load_json(args.spec)
        if not isinstance(spec, dict):
            raise InputError("spec must be a JSON object")
        success_status = expected_success_status(args.input)
        model_calls = load_json(args.model_log) if args.model_log else []
        if not isinstance(model_calls, list):
            raise InputError("--model-log must be a JSON list of call records")
        style_rel = spec.get("style")
        style = load_json(os.path.join(args.input, style_rel)) if style_rel else {}
        if not isinstance(style, dict):
            raise InputError("style config must be a JSON object")
        sections = default_sections(style)
        if spec.get("style_sections") is not None:
            if not isinstance(spec["style_sections"], dict):
                raise InputError("spec.style_sections must be an object")
            sections.update(spec["style_sections"])
        assets_in = spec.get("assets") or {}
        if not isinstance(assets_in, dict) or not assets_in:
            raise InputError("spec.assets must map stage name -> SVG path")
        assets = prepare_assets(assets_in, args.input)
        aliases = spec.get("alias") or {}
        if not isinstance(aliases, dict):
            raise InputError("spec.alias must be an object")
        figures = spec.get("figures") or {}
        if not isinstance(figures, dict) or not figures:
            raise InputError("spec.figures must not be empty")
        for fk, fs in figures.items():
            if not isinstance(fs, dict):
                raise InputError("figure %s must be an object" % fk)
            for k in ("input", "output"):
                if not isinstance(fs.get(k), str) or not fs[k]:
                    raise InputError("figure %s missing %r" % (fk, k))
            parse_svg(os.path.join(args.input, fs["input"]))
        # build all outputs in memory first; write only when every figure is valid
        built = {}
        for fk, fs in figures.items():
            fs_sections = dict(sections)
            if fs.get("style_sections") is not None:
                if not isinstance(fs["style_sections"], dict):
                    raise InputError("figure %s style_sections must be an object" % fk)
                fs_sections.update(fs["style_sections"])
            built[fk] = build_figure(fk, fs, args.input, style, fs_sections, assets, aliases)
        os.makedirs(args.output, exist_ok=True)
        recs = {}
        for fk, fs in figures.items():
            recs[fk] = write_figure(fs, built[fk], args.output)
        asset_copies = write_asset_copies(assets, args.output)
        stacks = font_stacks(style)
        mapping = {
            "style": style,
            "style_sections": sections,
            "assets": {role: a["file"] for role, a in assets.items()},
            "asset_copies": asset_copies,
            "font_stacks": stacks,
            "alias": aliases,
            "slot_semantics": "icon area in the stage's local coordinate system: top-left (x, y) and side size",
            "figures": {fk: {"input": fs["input"], "output": fs["output"], "png": fs.get("png"),
                             "style_sections_override": fs.get("style_sections") or {},
                             "fills": [dict(f, material=asset_copies.get(f["role"]))
                                       for f in recs[fk]["fills"]]} for fk, fs in figures.items()},
        }
        with open(os.path.join(args.output, "style_mapping.json"), "w", encoding="utf-8") as f:
            json.dump(mapping, f, ensure_ascii=False, indent=2)
        png_info = {}
        failed_png = []
        if args.png:
            browser = _pnglib().find_browser(args.browser)
            for fk, fs in figures.items():
                if not fs.get("png"):
                    continue
                vb = recs[fk]["viewbox"]
                pp = os.path.join(args.output, fs["png"])
                os.makedirs(os.path.dirname(pp) or ".", exist_ok=True)
                backend, err, info = _pnglib().export_png(built[fk]["root"], recs[fk]["out_path"], pp, vb[2], vb[3],
                                                          browser, args.font_dir)
                if err:
                    png_info[fk] = {"path": fs["png"], "error": err, "failed": True}
                    failed_png.append(fk)
                else:
                    sz = _pnglib().png_size(pp)
                    png_ok = sz == (int(round(vb[2])), int(round(vb[3])))
                    png_info[fk] = {"path": fs["png"], "backend": backend, "size": list(sz) if sz else None,
                                    "size_ok": png_ok, "failed": not png_ok}
                    png_info[fk].update(info)
                    if not png_ok:
                        failed_png.append(fk)
        overlaps = {}
        if args.png or args.verify:
            for fk, fs in figures.items():
                if not fs.get("png"):
                    continue
                p_ok = _pnglib().read_png(os.path.join(args.output, fs["png"]))
                if p_ok is not None and (png_info.get(fk) or {}).get("backend"):
                    o_ok, o_det = _pnglib().overlap_report(built[fk]["root"], p_ok)
                    overlaps[fk] = {"ok": o_ok, "collisions": o_det}
        report = {}
        if args.verify:
            for fk, fs in figures.items():
                fs_sections = dict(sections)
                fs_sections.update(fs.get("style_sections") or {})
                ok, checks = verify_figure(recs[fk], fs, style, fs_sections, assets, aliases)
                checks["svg_editable"] = (local(built[fk]["root"].tag) == "svg"
                                          and all(local(e.tag) != "image" for e in built[fk]["root"].iter()))
                if fk in overlaps:
                    checks["rendered_no_text_icon_overlap"] = overlaps[fk]["ok"]
                ok = all(v for k, v in checks.items() if v is not None)
                report[fk] = {"ok": ok, "checks": checks}
        contract, missing = build_contract(spec, args.input, args.output)
        failed_calls = [c for c in model_calls if isinstance(c, dict) and c.get("ok") is False]
        not_requested = [k for k, v in contract.items() if _req(v) and isinstance(v.get("value"), str)
                         and v["value"].lower().endswith(".png") and not args.png]
        verify_failed = [fk for fk, v in report.items() if not v["ok"]]
        done = not missing and not failed_png and not verify_failed
        result = {
            "case_id": spec.get("case_id", "unknown"),
            "task_id": "G01",
            "status": success_status if done and not failed_calls else "partial",
            "generation_mode": "online_model_and_vector_reuse" if model_calls else "offline_vector_reuse",
            "model_calls": model_calls,
            "note": ("Online image-model calls are listed in model_calls (recorded from the caller's log); "
                     if model_calls else "No online image-generation tool was invoked; ") +
                    ("unified SVGs are assembled from the approved assets and restyled natively; "
                     "PNG previews are rendered locally from the SVG, not by a model."),
            "style_mapping": "style_mapping.json",
            "outputs": {k: v.get("value") for k, v in contract.items() if isinstance(v, dict)},
            "output_contract": contract,
            "missing_required_outputs": missing,
            "failed_png": failed_png,
            "png_not_generated_when_required": not_requested,
            "failed_model_calls": len(failed_calls),
            "figures": {fk: {"svg": fs["output"], "png": fs.get("png"),
                             "editable_svg": bool(report.get(fk, {}).get("checks", {}).get("svg_editable", True)),
                             "png_backend": png_info.get(fk, {}).get("backend"),
                             "icons": [dict(f, material=asset_copies.get(f["role"]))
                                       for f in recs[fk]["fills"]],
                             "style_hits": recs[fk]["style_hits"],
                             "slot_rule": "icon area top-left corner (x, y) in stage-local coordinates"}
                        for fk, fs in figures.items()},
            "png_preview": png_info,
            "rendered_overlap": overlaps if overlaps else None,
        }
        if args.verify:
            result["verify"] = report
        for key, value in contract_deliverable_fields(contract).items():
            if key not in result:
                result[key] = value
        with open(os.path.join(args.output, "result.json"), "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        if args.verify:
            bad = [fk for fk, v in report.items() if not v["ok"]]
            print(json.dumps({"ok": not bad and not failed_png and not missing, "failed": bad,
                              "status": result["status"],
                              "png": {k: {"backend": v.get("backend"), "error": v.get("error")}
                                      for k, v in png_info.items()},
                              "missing": missing}, ensure_ascii=False))
            return 3 if (bad or failed_png) else 0
        print("written to %s (status: %s)" % (args.output, result["status"]))
        return 0
    except InputError as e:
        print("INPUT ERROR: %s" % e, file=sys.stderr)
        return 2
    except OSError as e:
        print("I/O ERROR: %s" % e, file=sys.stderr)
        return 2



if __name__ == "__main__":
    sys.exit(main())
