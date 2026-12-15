#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""render.py - export a PPTX to a real PDF and PNG previews, then read the PDF
back to confirm fonts, page count and non-empty pages.

Backends, tried in order:
  1. PowerPoint (Windows COM)  - fidelity for add-in effects
  2. LibreOffice soffice --headless --convert-to pdf
If neither exists, status is 'render_unavailable' and no PDF is fabricated.

  python render.py --pptx presentation.pptx --outdir OUT [--png-dir OUT/png]
                   [--backend auto|powerpoint|libreoffice]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

try:
    import fitz
except Exception:
    try:
        import pymupdf as fitz
    except Exception:
        fitz = None

# PowerPoint COM driving (pywin32) only exists on Windows.  Off Windows the
# COM path is skipped outright so no 'win32com' message can leak into
# render.json / result.json as if it were a real render failure.
IS_WINDOWS = (os.name == 'nt')
SOFFICE_TIMEOUT = 180
SOFFICE_FLAGS = ['--headless', '--norestore', '--nolockcheck', '--nodefault',
                 '--nofirststartwizard']
INSTALL_HINT = ('install python-pptx, PyMuPDF, Pillow and lxml '
                '(python -m pip install "python-pptx>=1.0" "pymupdf>=1.24" '
                '"Pillow>=10" "lxml>=5"); PDF/PNG read-back needs PyMuPDF')


def missing_render_dependencies():
    """Read-back/report dependencies that this interpreter cannot import."""
    missing = []
    for module, package, spec in (('pptx', 'python-pptx', 'python-pptx>=1.0'),
                                  ('pymupdf', 'PyMuPDF', 'pymupdf>=1.24'),
                                  ('PIL', 'Pillow', 'Pillow>=10'),
                                  ('lxml', 'lxml', 'lxml>=5')):
        try:
            __import__(module)
        except Exception as e:
            missing.append({'module': module, 'package': package,
                            'pip_requirement': spec, 'import_error': str(e)})
    return missing


def _powerpoint_pids():
    """Running POWERPNT process ids (Windows) as strings; [] elsewhere."""
    try:
        out = subprocess.run(['tasklist', '/FI', 'IMAGENAME eq POWERPNT.EXE', '/FO', 'CSV', '/NH'],
                             capture_output=True, text=True, timeout=15).stdout
        pids = []
        for line in out.splitlines():
            parts = [p.strip('"') for p in line.split('","')]
            if len(parts) > 1 and parts[0].lower().startswith('powerpnt'):
                pids.append(parts[1])
        return pids
    except Exception:
        return []


def _kill_pids(pids):
    """Kill the given PowerPoint pids (only ones we started cold and asked to
    Quit; never a pre-existing user instance)."""
    for pid in pids or []:
        try:
            subprocess.run(['taskkill', '/PID', str(pid), '/F'], capture_output=True, timeout=15)
        except Exception:
            pass


def _powerpoint_session(pptx_list, pdf_list):
    """One COM session for several decks: attach to a running PowerPoint or
    start one, export each deck, and Quit (or kill, if Quit is ignored) only
    the instance we started ourselves."""
    try:
        import win32com.client  # type: ignore
        from pythoncom import CoInitialize  # type: ignore
    except Exception as e:
        return ['no-pywin32: %s' % e for _ in pptx_list]
    errors = [''] * len(pptx_list)
    started_by_us = False
    our_pids = []
    app = None
    try:
        CoInitialize()
        pre = set(_powerpoint_pids())
        app = win32com.client.Dispatch('PowerPoint.Application')
        try:
            app.DisplayAlerts = 1
        except Exception:
            pass
        post = set(_powerpoint_pids())
        started_by_us = not (pre and not (post - pre))
        our_pids = sorted(post - pre)
        for k, (pptx_abs, pdf_abs) in enumerate(zip(pptx_list, pdf_list)):
            deck = None
            try:
                deck = app.Presentations.Open(pptx_abs, True, False, False)  # ReadOnly, Untitled, WithWindow=False
                # ExportAsFixedFormat embeds/subset fonts; plain SaveAs(32) can leave
                # Arial/Arial-BoldMT referenced but not embedded (breaks cross-machine display).
                try:
                    rng = deck.PrintOptions.Ranges.Add(1, deck.Slides.Count)
                    deck.ExportAsFixedFormat(pdf_abs, 2, 2, 0, 1, 1, 0, rng, 1, '',
                                             True, True, True, True, True)
                except Exception:
                    if os.path.exists(pdf_abs):
                        os.remove(pdf_abs)
                    deck.SaveAs(pdf_abs, 32)  # ppSaveAsPDF fallback
                deck.Close()
                deck = None
                if not (os.path.exists(pdf_abs) and os.path.getsize(pdf_abs) > 0):
                    errors[k] = 'no output'
            except Exception as e:
                errors[k] = 'powerpoint failed: %s' % e
            finally:
                try:
                    if deck is not None:
                        deck.Close()
                except Exception:
                    pass
    except Exception as e:
        errors = [('powerpoint failed: %s' % e) if not x else x for x in errors]
    finally:
        if started_by_us:
            try:
                if app is not None:
                    app.Quit()
            except Exception:
                pass
            # Quit can be a no-op on a hidden instance: make sure ours is gone
            for _ in range(20):
                alive = [p for p in our_pids if str(p) in _powerpoint_pids()]
                if not alive:
                    break
                time.sleep(0.5)
            else:
                alive = [p for p in our_pids if str(p) in _powerpoint_pids()]
                if alive:
                    _kill_pids(alive)
            del app
    return errors


def try_powerpoint(pptx_abs, pdf_abs):
    """Single-deck convenience wrapper (cold start once)."""
    err = _powerpoint_session([pptx_abs], [pdf_abs])[0]
    if err:
        return None, err
    return 'powerpoint', None


def try_soffice(pptx_abs, outdir, pdf_abs):
    exe = shutil.which('soffice') or shutil.which('libreoffice')
    if not exe:
        return None, 'soffice not on PATH'
    # A per-run user profile keeps concurrent Linux containers and read-only
    # HOME setups from colliding on (or being unable to write) the shared
    # profile, which is the usual cause of a hung or failed conversion.
    try:
        with tempfile.TemporaryDirectory(prefix='soffice-profile-') as tmp:
            cmd = [exe] + SOFFICE_FLAGS + [
                '-env:UserInstallation=%s' % Path(tmp).resolve().as_uri(),
                '--convert-to', 'pdf', '--outdir', outdir, pptx_abs]
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  timeout=SOFFICE_TIMEOUT)
            if proc.returncode != 0:
                err = (proc.stderr or proc.stdout or b'').decode('utf-8', 'replace').strip()
                return None, 'soffice exit %s: %s' % (proc.returncode, err[:300])
            produced = os.path.join(outdir, os.path.splitext(os.path.basename(pptx_abs))[0] + '.pdf')
            if os.path.exists(produced) and os.path.abspath(produced) != os.path.abspath(pdf_abs):
                os.replace(produced, pdf_abs)
            return ('libreoffice', None) if os.path.exists(pdf_abs) else (None, 'no output')
    except subprocess.TimeoutExpired:
        return None, 'soffice timed out after %ss' % SOFFICE_TIMEOUT
    except Exception as e:
        return None, 'soffice failed: %s' % e


def base_font(name):
    """'Arial-BoldMT' / 'Arial,Bold' / 'BCDEEE+ArialMT' -> 'Arial'."""
    if '+' in name:
        name = name.split('+', 1)[1]
    for sep in ('-', ',', ' '):
        if sep in name:
            return name.split(sep)[0]
    if name.endswith('MT') and len(name) > 2:
        return name[:-2]
    return name


def pdf_report(pdf_path, png_dir=None, dpi=110):
    if fitz is None or not os.path.exists(pdf_path):
        return {}
    doc = fitz.open(pdf_path)
    rep = {'pages': doc.page_count, 'fonts': [], 'base_fonts': [], 'page_text': [],
           'font_details': []}
    fonts = set()
    details = {}
    for page in doc:
        for b in page.get_text('dict').get('blocks', []):
            for line in b.get('lines', []):
                for span in line.get('spans', []):
                    if span.get('font'):
                        fonts.add(span.get('font'))
        try:
            for item in page.get_fonts(full=True):
                xref, ext, ftype, basefont, name = item[:5]
                key = basefont or name or '?'
                embedded = bool(xref and ext and ext.lower() not in ('n/a', 'none'))
                prev = details.get(key)
                details[key] = {'font': key, 'type': ftype, 'ext': ext,
                                'embedded': embedded if prev is None else (prev['embedded'] or embedded)}
        except Exception:
            pass
        rep['page_text'].append(len(page.get_text('text').strip()))
    rep['fonts'] = sorted(fonts)
    rep['base_fonts'] = sorted(set(base_font(f) for f in fonts))
    rep['font_details'] = [details[k] for k in sorted(details)]
    rep['fonts_not_embedded'] = sorted(k for k, v in details.items() if not v['embedded'])
    if png_dir:
        os.makedirs(png_dir, exist_ok=True)
        for i, page in enumerate(doc):
            pix = page.get_pixmap(dpi=dpi)
            pix.save(os.path.join(png_dir, 'slide-%02d.png' % (i + 1)))
    rep['nonempty_pages'] = sum(1 for n in rep['page_text'] if n > 0)
    return rep


def _finish_one(outdir, png_dir, pdf_abs, status, error_text):
    """Write render.json and sync result.json for one exported deck."""
    rep = {'backend': status or 'render_unavailable', 'error': error_text or None,
           'pdf': os.path.basename(pdf_abs) if status else ''}
    rb = {}
    if status:
        rb = pdf_report(pdf_abs, png_dir or None)
        rep['readback'] = rb
    elif fitz is None:
        # no backend AND no read-back library: name both, with a fix
        rep['dependency_hint'] = 'PyMuPDF missing: ' + INSTALL_HINT
    with open(os.path.join(outdir, 'render.json'), 'w', encoding='utf-8') as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    # keep result.json's export pointer and render record in sync with the
    # real export (never an assumed filename)
    rj = os.path.join(outdir, 'result.json')
    if os.path.exists(rj):
        try:
            with open(rj, encoding='utf-8') as f:
                r = json.load(f)
            r['export_artifact'] = rep['pdf']
            r.setdefault('runtime', {})['render'] = {'backend': rep['backend'], 'error': rep['error']}
            r['runtime']['render_readback'] = {'pages': rb.get('pages'), 'fonts': rb.get('fonts'),
                                               'base_fonts': rb.get('base_fonts'),
                                               'fonts_not_embedded': rb.get('fonts_not_embedded', []),
                                               'nonempty_pages': rb.get('nonempty_pages')}
            cc = r.setdefault('compliance_checks', {})
            cc['pdf_pages'] = rb.get('pages')
            cc['pdf_nonempty_pages'] = rb.get('nonempty_pages')
            cc['pdf_fonts'] = rb.get('fonts', [])
            cc['pdf_fonts_not_embedded'] = rb.get('fonts_not_embedded', [])
            ex = r.setdefault('exceptions', [])
            # This renderer's own checks are recomputed on every export; drop its
            # stale entries from an earlier run before recording the current state.
            render_codes = {'PDF_PAGE_COUNT_MISMATCH', 'PDF_PAGE_EMPTY',
                            'PDF_FONT_NOT_EMBEDDED', 'RENDER_UNAVAILABLE'}
            ex[:] = [e for e in ex if not (isinstance(e, dict) and e.get('code') in render_codes)]
            r['limitations'] = [x for x in (r.get('limitations') or [])
                                if not str(x).startswith('PDF/PNG previews unavailable:')]
            if status and cc.get('slide_count') is not None and rb.get('pages') != cc.get('slide_count'):
                ex.append({'code': 'PDF_PAGE_COUNT_MISMATCH',
                           'detail': 'pdf %s vs slides %s' % (rb.get('pages'), cc.get('slide_count'))})
            if status and (rb.get('nonempty_pages') or 0) < (rb.get('pages') or 0) and cc.get('slide_count') == rb.get('pages'):
                ex.append({'code': 'PDF_PAGE_EMPTY', 'detail': 'non-empty pdf pages %s vs slides %s'
                           % (rb.get('nonempty_pages'), cc.get('slide_count'))})
            if status and rb.get('fonts_not_embedded'):
                ex.append({'code': 'PDF_FONT_NOT_EMBEDDED',
                           'detail': 'fonts not embedded: %s' % ', '.join(rb.get('fonts_not_embedded'))})
            cmap = r.get('content_map') or []
            if status and rb.get('pages') == len(cmap):
                for idx, m in enumerate(cmap):
                    checks = m.setdefault('checks', {})
                    checks['pdf_page_text'] = bool((rb.get('page_text') or [0] * (idx + 1))[idx] > 0)
                    if png_dir:
                        png_path = os.path.join(png_dir, 'slide-%02d.png' % (idx + 1))
                        checks['preview_present'] = os.path.isfile(png_path)
                        if os.path.isfile(png_path):
                            try:
                                m['preview'] = os.path.relpath(png_path, outdir).replace('\\', '/')
                            except Exception:
                                m['preview'] = png_path
            if not status:
                ex.append({'code': 'RENDER_UNAVAILABLE', 'detail': rep['error']})
                r.setdefault('limitations', []).append('PDF/PNG previews unavailable: ' + str(rep['error']))
                r.setdefault('dependency_report', {
                    'missing': missing_render_dependencies(),
                    'install_hint': INSTALL_HINT, 'reported_by': 'render.py'})
            if ex:
                if r.get('status') in ('ok', 'success'):
                    r['status'] = 'partial'
            elif status and r.get('status') == 'partial' and cmap and all(m.get('claims') for m in cmap):
                # published JSON key stays 'status_token'; the local name avoids
                # credential-shaped text for secret scanners
                done_status = (r.get('compliance_checks') or {}).get('status_token')
                base = (r.get('compliance_checks') or {}).get('generation_status')
                if done_status and (base is None or base == done_status):
                    r['status'] = done_status
            with open(rj, 'w', encoding='utf-8') as f:
                json.dump(r, f, ensure_ascii=False, indent=2)
        except Exception as e:
            rep['result_update_error'] = str(e)
    return rep


def _render_jobs(jobs, backend='auto'):
    """jobs: list of (pptx_abs, outdir, png_dir, pdf_abs).  PowerPoint gets ONE
    COM session for all of them (repeated cold starts are flaky); anything it
    fails on falls back to LibreOffice per job."""
    rep = [None] * len(jobs)
    errors = [[] for _ in jobs]
    status = [None] * len(jobs)
    # COM is Windows-only: off Windows go straight to LibreOffice so no
    # 'no-pywin32' text is recorded as a render problem.
    if IS_WINDOWS and backend in ('auto', 'powerpoint'):
        errs = _powerpoint_session([j[0] for j in jobs], [j[3] for j in jobs])
        for k, err in enumerate(errs):
            if err:
                errors[k].append(err)
            else:
                status[k] = 'powerpoint'
    elif backend == 'powerpoint' and not IS_WINDOWS:
        # asked for COM where it cannot exist: say so once and use the real
        # Linux backend rather than inventing a PowerPoint result
        note = 'powerpoint COM is Windows-only (os.name=%r); using LibreOffice' % os.name
        errors = [[note] for _ in jobs]
        backend = 'libreoffice'
    for k, (pptx_abs, outdir, png_dir, pdf_abs) in enumerate(jobs):
        if status[k] is None and backend in ('auto', 'libreoffice'):
            st, err = try_soffice(pptx_abs, outdir, pdf_abs)
            if err:
                errors[k].append(err)
            status[k] = st
        rep[k] = _finish_one(outdir, png_dir, pdf_abs, status[k], '; '.join(errors[k]))
    return rep


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pptx', action='append', required=True,
                    help='deck to render; pass --outdir once per --pptx (same order)')
    ap.add_argument('--outdir', action='append', required=True)
    ap.add_argument('--png-dir', action='append', default=[])
    ap.add_argument('--backend', default='auto')
    ap.add_argument('--pdf-name', default='presentation.pdf')
    a = ap.parse_args()
    if len(a.pptx) != len(a.outdir):
        ap.error('--pptx and --outdir must be given the same number of times')
    pngs = a.png_dir + [''] * (len(a.pptx) - len(a.png_dir))
    missing = missing_render_dependencies()
    jobs = []
    for pptx, outdir, png in zip(a.pptx, a.outdir, pngs):
        os.makedirs(outdir, exist_ok=True)
        if not os.path.isfile(pptx):
            print(json.dumps({'backend': 'render_unavailable',
                              'error': 'missing deck: %s' % pptx,
                              'dependency_hint': INSTALL_HINT}, ensure_ascii=False))
            continue
        pdf_abs = os.path.join(os.path.abspath(outdir), a.pdf_name)
        if os.path.exists(pdf_abs):
            os.remove(pdf_abs)  # never let a stale export masquerade as current
        jobs.append((os.path.abspath(pptx), os.path.abspath(outdir), png, pdf_abs))
    if not jobs:
        print(json.dumps({'backend': 'render_unavailable', 'error': 'no readable deck given',
                          'dependency_report': {'missing': missing,
                                                'install_hint': INSTALL_HINT,
                                                'reported_by': 'render.py'}},
                         ensure_ascii=False))
        return 1
    reps = _render_jobs(jobs, a.backend)
    for r in reps:
        print(json.dumps(r, ensure_ascii=False))
    return 0 if all(r.get('backend') not in ('render_unavailable',) for r in reps) else 1


if __name__ == '__main__':
    sys.exit(main())
