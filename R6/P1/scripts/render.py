#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""render.py - export a PPTX to a real PDF and PNG previews, then read the
PDF back to confirm page count, non-empty pages, fonts and embedding.

Backend: LibreOffice `soffice --headless` with an isolated per-run user
profile.  If no renderer exists the run is reported render_unavailable and
no PDF is fabricated.  The exported PDF filename follows the workorder
output_contract when result.json records one.

  python render.py --pptx presentation.pptx --outdir OUT [--png-dir OUT/png]
                   [--pdf-name NAME]
"""
import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

sys.dont_write_bytecode = True

try:
    import pymupdf as fitz
except Exception:
    try:
        import fitz  # type: ignore
    except Exception:
        fitz = None

SOFFICE_TIMEOUT = 180
SOFFICE_FLAGS = ['--headless', '--norestore', '--nolockcheck', '--nodefault',
                 '--nofirststartwizard']
INSTALL_HINT = ('install python-pptx, PyMuPDF, Pillow and lxml '
                '(python -m pip install "python-pptx>=1.0" "pymupdf>=1.24" '
                '"Pillow>=10" "lxml>=5"); PDF/PNG read-back needs PyMuPDF')

def missing_render_dependencies():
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

def try_soffice(pptx_abs, outdir, pdf_abs):
    exe = shutil.which('soffice') or shutil.which('libreoffice')
    if not exe:
        return None, 'soffice not on PATH'
    try:
        # A per-run user profile keeps concurrent containers and read-only
        # HOME setups from colliding on the shared LibreOffice profile.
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
    if '+' in name:
        name = name.split('+', 1)[1]
    for sep in ('-', ',', ' '):
        if sep in name:
            return name.split(sep)[0]
    return name[:-2] if name.endswith('MT') and len(name) > 2 else name

def pdf_report(pdf_path, png_dir=None, dpi=110):
    if fitz is None or not os.path.exists(pdf_path):
        return {}
    doc = fitz.open(pdf_path)
    rep = {'pages': doc.page_count, 'fonts': [], 'base_fonts': [], 'page_text': [], 'font_details': []}
    fonts, details = set(), {}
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
            page.get_pixmap(dpi=dpi).save(os.path.join(png_dir, 'slide-%02d.png' % (i + 1)))
    rep['nonempty_pages'] = sum(1 for n in rep['page_text'] if n > 0)
    return rep

def _finish_one(outdir, png_dir, pdf_abs, status, error_text):
    """Write render.json and sync result.json for one exported deck."""
    rep = {'backend': status or 'render_unavailable', 'error': error_text or None,
           'pdf': os.path.basename(pdf_abs) if status else ''}
    rb = pdf_report(pdf_abs, png_dir or None) if status else {}
    if not status and fitz is None:
        rep['dependency_hint'] = 'PyMuPDF missing: ' + INSTALL_HINT
    if status:
        rep['readback'] = rb
    with open(os.path.join(outdir, 'render.json'), 'w', encoding='utf-8') as f:
        json.dump(rep, f, ensure_ascii=False, indent=2)
    rj = os.path.join(outdir, 'result.json')
    if os.path.exists(rj):
        try:
            with open(rj, encoding='utf-8') as f:
                r = json.load(f)
            r['export_artifact'] = rep['pdf']
            oc = (r.get('runtime') or {}).get('output_contract') or {}
            for fld in (oc.get('pdf_fields') or []) + (oc.get('pdf_ext_fields') or []):
                r[fld] = rep['pdf']
            r.setdefault('runtime', {})['render'] = {'backend': rep['backend'], 'error': rep['error']}
            r['runtime']['render_readback'] = {'pages': rb.get('pages'), 'fonts': rb.get('fonts'),
                                               'base_fonts': rb.get('base_fonts'),
                                               'fonts_not_embedded': rb.get('fonts_not_embedded', []),
                                               'nonempty_pages': rb.get('nonempty_pages')}
            cc = r.setdefault('compliance_checks', {})
            cc.update({'pdf_pages': rb.get('pages'), 'pdf_nonempty_pages': rb.get('nonempty_pages'),
                       'pdf_fonts': rb.get('fonts', []),
                       'pdf_fonts_not_embedded': rb.get('fonts_not_embedded', [])})
            ex = r.setdefault('exceptions', [])
            render_codes = {'PDF_PAGE_COUNT_MISMATCH', 'PDF_PAGE_EMPTY',
                            'PDF_FONT_NOT_EMBEDDED', 'RENDER_UNAVAILABLE'}
            ex[:] = [e for e in ex if not (isinstance(e, dict) and e.get('code') in render_codes)]
            r['limitations'] = [x for x in (r.get('limitations') or [])
                                if not str(x).startswith('PDF/PNG previews unavailable:')]
            if status and cc.get('slide_count') is not None and rb.get('pages') != cc.get('slide_count'):
                ex.append({'code': 'PDF_PAGE_COUNT_MISMATCH',
                           'detail': 'pdf %s vs slides %s' % (rb.get('pages'), cc.get('slide_count'))})
            if status and (rb.get('nonempty_pages') or 0) < (rb.get('pages') or 0) \
                    and cc.get('slide_count') == rb.get('pages'):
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
            completion = cc.get('status_token') or 'success'
            if ex:
                if r.get('status') in (completion, 'success', 'ok'):
                    r['status'] = 'partial'
            elif status and r.get('status') == 'partial' and cmap and all(m.get('claims') for m in cmap):
                if completion and cc.get('generation_status') in (None, completion):
                    r['status'] = completion
            with open(rj, 'w', encoding='utf-8') as f:
                json.dump(r, f, ensure_ascii=False, indent=2)
        except Exception as e:
            rep['result_update_error'] = str(e)
    return rep

def _expected_pdf_name(outdir, override):
    if override:
        return override
    rj = os.path.join(outdir, 'result.json')
    if os.path.exists(rj):
        try:
            with open(rj, encoding='utf-8') as f:
                cc = (json.load(f).get('compliance_checks') or {})
            if cc.get('export_artifact_name'):
                return os.path.basename(cc['export_artifact_name'])
        except Exception:
            pass
    return 'presentation.pdf'

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--pptx', action='append', required=True,
                    help='deck to render; pass --outdir once per --pptx (same order)')
    ap.add_argument('--outdir', action='append', required=True)
    ap.add_argument('--png-dir', action='append', default=[])
    ap.add_argument('--pdf-name', default='',
                    help='export filename; defaults to the output_contract name in result.json')
    a = ap.parse_args()
    if len(a.pptx) != len(a.outdir):
        ap.error('--pptx and --outdir must be given the same number of times')
    pngs = a.png_dir + [''] * (len(a.pptx) - len(a.png_dir))
    jobs = []
    for pptx, outdir, png in zip(a.pptx, a.outdir, pngs):
        os.makedirs(outdir, exist_ok=True)
        if not os.path.isfile(pptx):
            print(json.dumps({'backend': 'render_unavailable', 'error': 'missing deck: %s' % pptx,
                              'dependency_hint': INSTALL_HINT}, ensure_ascii=False))
            continue
        pdf_abs = os.path.join(os.path.abspath(outdir), _expected_pdf_name(outdir, a.pdf_name))
        if os.path.exists(pdf_abs):
            os.remove(pdf_abs)  # never let a stale export masquerade as current
        jobs.append((os.path.abspath(pptx), os.path.abspath(outdir), png, pdf_abs))
    if not jobs:
        print(json.dumps({'backend': 'render_unavailable', 'error': 'no readable deck given',
                          'dependency_report': {'missing': missing_render_dependencies(),
                                                'install_hint': INSTALL_HINT,
                                                'reported_by': 'render.py'}}, ensure_ascii=False))
        return 1
    reps = []
    for pptx_abs, outdir, png_dir, pdf_abs in jobs:
        st, err = try_soffice(pptx_abs, outdir, pdf_abs)
        reps.append(_finish_one(outdir, png_dir, pdf_abs, st, err or None))
        print(json.dumps(reps[-1], ensure_ascii=False))
    return 0 if all(r.get('backend') != 'render_unavailable' for r in reps) else 1

if __name__ == '__main__':
    sys.exit(main())
