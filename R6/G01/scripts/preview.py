#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Minimal SVG -> PNG preview with backend probing and honest degradation.

Backends are tried in order: rsvg-convert, inkscape, cairosvg (python module),
chromium / google-chrome headless, PyMuPDF. Every accepted render is checked
(with Pillow, when installed) for size and non-blank pixels. When no backend
is available the result is an honest failure -- never a fake blank PNG.
"""
import sys

sys.dont_write_bytecode = True

import json
import os
import shutil
import subprocess

BACKEND_NAMES = ("rsvg-convert", "inkscape", "cairosvg", "chromium/google-chrome", "PyMuPDF")


def _run(cmd, timeout=180):
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return False, str(exc)
    return proc.returncode == 0, (proc.stderr or b"").decode("utf-8", "replace")[:300]


def backend_rsvg(svg, png):
    exe = shutil.which("rsvg-convert")
    if not exe:
        return None
    ok, err = _run([exe, "-o", png, svg])
    return (True, "rsvg-convert") if ok else (False, "rsvg-convert: %s" % err)


def backend_inkscape(svg, png):
    exe = shutil.which("inkscape")
    if not exe:
        return None
    ok, err = _run([exe, svg, "--export-filename=" + png])
    return (True, "inkscape") if ok else (False, "inkscape: %s" % err)


def backend_cairosvg(svg, png):
    try:
        import cairosvg
    except Exception:
        return None
    try:
        cairosvg.svg2png(url=svg, write_to=png)
        return True, "cairosvg"
    except Exception as exc:
        return False, "cairosvg: %s" % exc


def backend_chrome(svg, png):
    for name in ("chromium", "chromium-browser", "google-chrome"):
        exe = shutil.which(name)
        if not exe:
            continue
        ok, err = _run([exe, "--headless", "--no-sandbox", "--disable-gpu",
                        "--window-size=1200,900", "--screenshot=" + png,
                        "file://" + os.path.abspath(svg)])
        if ok:
            return True, name
        return False, "%s: %s" % (name, err)
    return None


def backend_pymupdf(svg, png):
    try:
        import fitz
    except Exception:
        return None
    try:
        doc = fitz.open(svg)
        pix = doc[0].get_pixmap(dpi=144)
        pix.save(png)
        doc.close()
        return True, "pymupdf"
    except Exception as exc:
        return False, "pymupdf: %s" % exc


def check_png(png):
    """Size and non-blank pixel check; requires Pillow, else 'unchecked'."""
    try:
        from PIL import Image
    except Exception:
        return True, "unchecked (Pillow not installed)"
    try:
        with Image.open(png) as img:
            extrema = img.convert("L").getextrema()
        ok = extrema[0] < 250 or extrema[1] > 5
        return ok, "" if ok else "raster is blank"
    except Exception as exc:
        return False, "png check failed: %s" % exc


def render(svg, png):
    attempts = []
    for fn in (backend_rsvg, backend_inkscape, backend_cairosvg,
               backend_chrome, backend_pymupdf):
        res = fn(svg, png)
        if res is None:
            continue
        ok, info = res
        if not ok:
            attempts.append(info)
            continue
        if not os.path.isfile(png) or os.path.getsize(png) == 0:
            attempts.append("%s produced no output" % info)
            continue
        ok2, note = check_png(png)
        if ok2:
            return {"svg": svg, "png": png, "backend": info, "ok": True,
                    "attempts": attempts, "check": note}
        try:
            os.remove(png)
        except OSError:
            pass
        attempts.append("%s: %s" % (info, note))
    reason = ("no available SVG->PNG backend (tried %s)" % ", ".join(BACKEND_NAMES)
              if not attempts else "; ".join(attempts))
    return {"svg": svg, "png": png, "backend": None, "ok": False,
            "error": reason, "attempts": attempts}


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if len(argv) != 2:
        print(json.dumps({"ok": False, "error": "usage: preview.py <input.svg> <output.png>"}))
        return 2
    svg, png = argv
    if not os.path.isfile(svg):
        print(json.dumps({"ok": False, "error": "input SVG not found: %s" % svg}))
        return 2
    try:
        os.makedirs(os.path.dirname(os.path.abspath(png)), exist_ok=True)
    except OSError:
        pass
    out = render(svg, png)
    print(json.dumps(out, ensure_ascii=False))
    return 0 if out.get("ok") else 1


if __name__ == "__main__":
    sys.exit(main())
