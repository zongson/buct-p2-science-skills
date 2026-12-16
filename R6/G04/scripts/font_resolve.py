#!/usr/bin/env python3
"""Resolve a font name from font_rules.json to a real font file on this machine.

Order: explicit absolute/relative path -> $G04_FONT_DIR -> common system font dirs ->
matplotlib/reportlab bundled fonts.  Raises FontNotFound with a clear message.

Face index: a TrueType collection can hold several regional faces under one file
(NotoSansCJK-Regular.ttc index 0 is the Japanese face, index 2 is Simplified
Chinese).  ``default_index`` therefore returns the Simplified-Chinese face for CJK
text in a collection and 0 elsewhere, unless a rule or single label asks for an
explicit ``font_index``.  fontTools metadata is used only to inspect glyph coverage;
when it is unavailable the caller still validates every codepoint through Pillow's
missing-glyph probe.
"""
import os
import sys


class FontNotFound(Exception):
    pass


SEARCH_DIRS = [
    os.path.join(os.getcwd(), "fonts"),
    os.environ.get("G04_FONT_DIR", ""),
    os.path.join(os.environ.get("WINDIR", r"C:\Windows"), "Fonts"),
    "/usr/share/fonts/opentype",
    "/usr/share/fonts/truetype/dejavu",
    "/usr/share/fonts/truetype",
    "/usr/share/fonts",
    "/usr/local/share/fonts",
    os.path.expanduser("~/.fonts"),
    os.path.expanduser("~/Library/Fonts"),
    "/Library/Fonts",
    "/System/Library/Fonts",
]

# Simplified-Chinese face of the Noto Sans CJK collection used by common Linux images.
CJK_TTC_SC_INDEX = 2
CJK_FACE_TAGS = ("sc", "simplified", "gb", "zh-cn", "zh_cn")


def has_cjk(text):
    """True when the string contains a CJK ideograph."""
    for ch in text or "":
        if "\u3400" <= ch <= "\u9fff" or "\uf900" <= ch <= "\ufaff":
            return True
    return False


def _matplotlib_dirs():
    out = []
    try:
        import matplotlib
        base = os.path.join(os.path.dirname(matplotlib.__file__), "mpl-data", "fonts", "ttf")
        out.append(base)
    except Exception:
        pass
    try:
        import reportlab
        base = os.path.join(os.path.dirname(reportlab.__file__), "fonts")
        out.append(base)
    except Exception:
        pass
    return out


def candidate_dirs():
    seen, out = set(), []
    for d in SEARCH_DIRS + _matplotlib_dirs():
        if d and d not in seen and os.path.isdir(d):
            seen.add(d)
            out.append(d)
    return out


def _walk_dirs(root, depth=3):
    """Font trees nest faces a level or two down (…/fonts/opentype/noto/)."""
    base = root.rstrip("/") or root
    for dirpath, dirnames, _ in os.walk(root):
        if dirpath.count(os.sep) - base.count(os.sep) >= depth:
            dirnames[:] = []
        yield dirpath


def search_dirs():
    """candidate_dirs plus their nested font subdirectories."""
    seen, out = set(), []
    for d in candidate_dirs():
        for sub in _walk_dirs(d):
            if sub not in seen:
                seen.add(sub)
                out.append(sub)
    return out


def file_candidates(name):
    """Return list of candidate filenames for a requested font name."""
    name = (name or "").strip()
    if not name:
        return []
    base = os.path.basename(name)
    cands = [base]
    if not os.path.splitext(base)[1]:
        cands.append(base + ".ttf")
    low = base.lower()
    # Common aliases so a missing exact file still resolves to the same family face.
    if low.startswith("arial"):
        cands.append("arialbd.ttf" if "bold" in low else "arial.ttf")
    if low in ("dejavusans", "dejavu sans"):
        cands.append("DejaVuSans.ttf")
    if low in ("notosanscjksc", "noto sans cjk sc", "notosanscjksc-regular"):
        cands.append("NotoSansCJK-Regular.ttc")
    return cands


def resolve(name):
    """Return absolute path to font file or raise FontNotFound."""
    if not name:
        raise FontNotFound("font name is empty")
    if os.path.isabs(name) and os.path.isfile(name):
        return name
    rel = os.path.join(os.getcwd(), name)
    if os.path.isfile(rel):
        return os.path.abspath(rel)
    cands = file_candidates(name)
    dirs = search_dirs()
    for d in dirs:
        for c in cands:
            p = os.path.join(d, c)
            if os.path.isfile(p):
                return os.path.abspath(p)
        # case-insensitive fallback
        try:
            for entry in os.listdir(d):
                if entry.lower() in {c.lower() for c in cands}:
                    return os.path.abspath(os.path.join(d, entry))
        except OSError:
            pass
    raise FontNotFound("font %r not found; searched %d dirs: %s" % (
        name, len(dirs), ", ".join(dirs[:6])))


def ttc_faces(path):
    """Return {face_index: full_name} for a collection, or {} when unreadable."""
    try:
        from fontTools.ttLib import TTCollection
    except ImportError:
        return {}
    try:
        with TTCollection(path, lazy=True) as collection:
            out = {}
            for i, face in enumerate(collection.fonts):
                try:
                    out[i] = face["name"].getDebugName(4) or ""
                except Exception:
                    out[i] = ""
            return out
    except Exception:
        return {}


def simplified_index(path):
    """Best-effort Simplified-Chinese face index inside a collection, else None."""
    faces = ttc_faces(path)
    for i, full in sorted(faces.items()):
        low = (full or "").lower()
        if any(tag in low for tag in CJK_FACE_TAGS):
            return i
    return None


def default_index(path, text, requested=None):
    """Face index to use: an explicit rule wins, CJK text picks the SC face."""
    if requested is not None:
        return int(requested)
    if not has_cjk(text):
        return 0
    base = os.path.basename(path).lower()
    if base.endswith((".ttc", ".otc")):
        idx = simplified_index(path)
        if idx is not None:
            return idx
        if "notosanscjk" in base:
            return CJK_TTC_SC_INDEX
    return 0


def covers(path, index, text):
    """True/False from the font cmap, or None when coverage cannot be inspected."""
    need = {ord(ch) for ch in text or "" if not ch.isspace()}
    if not need:
        return True
    try:
        from fontTools.ttLib import TTFont
    except ImportError:
        return None
    try:
        with TTFont(path, fontNumber=index, lazy=True) as face:
            cmap = frozenset(face.getBestCmap() or {})
    except Exception:
        return None
    return need <= cmap


def load(path, size, index=0):
    """Open a face at ``size`` pixels with an explicit collection index."""
    from PIL import ImageFont
    return ImageFont.truetype(path, size, index=index)


def resolve_first(candidates, text, requested_index=None):
    """Resolve the first usable candidate: (path, index, coverage_note).

    Raises FontNotFound when the leading candidate cannot be located.  Later
    candidates are not substituted automatically, so an explicitly requested font
    is never silently swapped; the caller reports missing codepoints instead.
    """
    for name in candidates:
        if not name:
            continue
        path = resolve(name)
        index = default_index(path, text, requested_index)
        cov = covers(path, index, text)
        note = "cmap" if cov else ("pillow_probe" if cov is None else "cmap_missing")
        return path, index, note
    raise FontNotFound("no font candidate given")


def try_pil(path, size):
    from PIL import ImageFont
    return ImageFont.truetype(path, size)


if __name__ == "__main__":
    args = sys.argv[1:] or ["DejaVuSans.ttf"]
    try:
        found = resolve(args[0])
        print(found)
        if len(args) > 1:
            print(default_index(found, args[1]))
    except FontNotFound as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(2)
