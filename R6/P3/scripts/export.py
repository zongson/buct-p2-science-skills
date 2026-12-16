# -*- coding: utf-8 -*-
"""Export a pptx to a real PDF using the first available local converter. Engine order: LibreOffice (soffice) -> Microsoft PowerPoint COM (Windows) ->..."""
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
import xml.etree.ElementTree as ET

sys.dont_write_bytecode = True

CT_NS = 'http://schemas.openxmlformats.org/package/2006/content-types'
PDF_CT = ('application/vnd.openxmlformats-officedocument.presentationml.'
          'presentation.main+xml')

# Content types for parts that are rebuilt by a repair pass.
ODX = 'application/vnd.openxmlformats-officedocument.'
KNOWN_CT = {
    'ppt/presentation.xml': PDF_CT,
    'ppt/presProps.xml': ODX + 'presentationml.presProps+xml',
    'ppt/viewProps.xml': ODX + 'presentationml.viewProps+xml',
    'ppt/tableStyles.xml': ODX + 'presentationml.tableStyles+xml',
    'docProps/core.xml': 'application/vnd.openxmlformats-package.core-properties+xml',
    'docProps/app.xml': ODX + 'extended-properties+xml',
    'docProps/custom.xml': ODX + 'custom-properties+xml',
}
KNOWN_CT_PREFIX = (
    ('ppt/slideMasters/', 'presentationml.slideMaster+xml'),
    ('ppt/slideLayouts/', 'presentationml.slideLayout+xml'),
    ('ppt/slides/', 'presentationml.slide+xml'),
    ('ppt/notesSlides/', 'presentationml.notesSlide+xml'),
    ('ppt/notesMasters/', 'presentationml.notesMaster+xml'),
    ('ppt/handoutMasters/', 'presentationml.handoutMaster+xml'),
    ('ppt/theme/', 'officedocument.theme+xml'),
    ('ppt/charts/', 'drawingml.chart+xml'),
)
DEFAULT_EXT_CT = {
    'rels': 'application/vnd.openxmlformats-package.relationships+xml',
    'xml': 'application/xml', 'png': 'image/png', 'jpeg': 'image/jpeg',
    'jpg': 'image/jpeg', 'gif': 'image/gif', 'tif': 'image/tiff',
    'tiff': 'image/tiff', 'emf': 'image/x-emf', 'wmf': 'image/x-wmf',
    'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
    'bin': 'application/vnd.openxmlformats-officedocument.oleObject',
}

def run(args, timeout, env=None):
    try:
        r = subprocess.run(args, capture_output=True, timeout=timeout, env=env)
        return (r.returncode, r.stdout.decode('utf8', 'replace'),
                r.stderr.decode('utf8', 'replace'))
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, '', str(e)

def _tail(s, n=400):
    return (s or '').strip()[-n:]

def which(names):
    return next((shutil.which(x) for x in names if shutil.which(x)), None)

SOFFICE_NAMES = ['soffice', 'soffice.exe', 'libreoffice', 'libreoffice.exe']

def find_soffice():
    '''PATH discovery on POSIX (an overridden PATH means "no renderer"). Windows also probes the usual absolute install locations.'''
    w = which(SOFFICE_NAMES)
    if w:
        return w
    if os.name == 'nt':
        for c in [r'C:\Program Files\LibreOffice\program\soffice.exe',
                  r'C:\Program Files (x86)\LibreOffice\program\soffice.exe']:
            if os.path.isfile(c):
                return c
    return None

# --------------------------------------------------------------- package lint
def package_issues(pptx):
    """Container-level lint for the defects LibreOffice rejects outright. Returns (fatal, warnings): fatal issues mean the load will fail."""
    fatal, warns = [], []
    try:
        with zipfile.ZipFile(pptx) as z:
            names = set(z.namelist())
            ct = z.read('[Content_Types].xml')
    except (zipfile.BadZipFile, KeyError) as e:
        return ['[Content_Types].xml missing or unreadable: %s' % e], []
    except OSError as e:
        return ['package unreadable: %s' % e], []
    try:
        root = ET.fromstring(ct)
    except ET.ParseError as e:
        return ['[Content_Types].xml is not well-formed XML: %s' % e], []
    if root.tag != '{%s}Types' % CT_NS:
        fatal.append('[Content_Types].xml root is %s (expected {%s}Types)'
                     % (root.tag, CT_NS))
    defaults = {c.get('Extension', '').lower() for c in root if c.tag.endswith('}Default')}
    overrides = [c.get('PartName', '') for c in root if c.tag.endswith('}Override')]
    if not defaults and not overrides:
        fatal.append('[Content_Types].xml declares no Default and no Override entries')
    for pn in overrides:
        if pn.lstrip('/') not in names:
            warns.append('Override for missing part %s' % pn)
    if 'ppt/presentation.xml' not in names:
        fatal.append('ppt/presentation.xml missing from package')
    return fatal, warns

def repair_package(pptx, log):
    """Rebuild [Content_Types].xml (and drop stale Overrides) in place. Only used when the lint found fatal issues; keeps every other byte."""
    with zipfile.ZipFile(pptx) as z:
        files = {n: z.read(n) for n in z.namelist()}
    defaults, overrides = {}, {}
    for name in files:
        if name == '[Content_Types].xml':
            continue
        if name in KNOWN_CT:
            overrides[name] = KNOWN_CT[name]
            continue
        for prefix, suffix in KNOWN_CT_PREFIX:
            if name.startswith(prefix) and name.endswith('.xml'):
                overrides[name] = ('application/vnd.openxmlformats-officedocument.'
                                   + suffix)
                break
        else:
            ext = name.rsplit('.', 1)[-1].lower() if '.' in name else ''
            if ext in DEFAULT_EXT_CT:
                defaults[ext] = DEFAULT_EXT_CT[ext]
            elif ext:
                defaults[ext] = 'application/octet-stream'
    parts = ['<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
             '<Types xmlns="%s">' % CT_NS]
    for ext in sorted(defaults):
        parts.append('<Default Extension="%s" ContentType="%s"/>' % (ext, defaults[ext]))
    for name in sorted(overrides):
        parts.append('<Override PartName="/%s" ContentType="%s"/>' % (name, overrides[name]))
    parts.append('</Types>')
    files['[Content_Types].xml'] = ''.join(parts).encode('utf-8')
    tmp = pptx + '.repaired'
    with zipfile.ZipFile(tmp, 'w', zipfile.ZIP_DEFLATED) as z:
        for n, d in files.items():
            z.writestr(n, d)
    os.replace(tmp, pptx)
    log.append('repaired [Content_Types].xml: %d Default + %d Override entries rebuilt'
               % (len(defaults), len(overrides)))

# --------------------------------------------------------------- soffice export
def export_soffice(pptx, pdf, soffice=None, log=None):
    """Try LibreOffice with an escalating strategy ladder; log every attempt. Returns (ok, detail)."""
    log = log if log is not None else []
    exe = soffice or find_soffice()
    if not exe:
        log.append('soffice: not found in PATH (renderer unavailable, not a '
                   'package problem)')
        return False, 'soffice not found'
    if os.path.isfile(pdf):
        os.remove(pdf)
    src = os.path.abspath(pptx)
    workdir = tempfile.mkdtemp(prefix='pptx-export-')
    profile = os.path.join(workdir, 'profile')
    out1 = os.path.join(workdir, 'out1')
    home = os.path.join(workdir, 'home')
    out2 = os.path.join(workdir, 'out2')
    env2 = dict(os.environ)
    env2['HOME'] = home
    ascii_copy = os.path.join(workdir, 'deck-export.pptx')
    out3 = os.path.join(workdir, 'out3')
    profile3 = os.path.join(workdir, 'profile3')
    strategies = [
        ('isolated-profile', 150, None,
         [exe, '--headless', '--norestore', '--nolockcheck',
          '-env:UserInstallation=file://' + profile.replace(os.sep, '/'),
          '--convert-to', 'pdf:impress_pdf_Export', '--outdir', out1, src]),
        ('home-fallback', 150, env2,
         [exe, '--headless', '--norestore', '--convert-to', 'pdf',
          '--outdir', out2, src]),
        ('ascii-copy-profile', 150, None,
         [exe, '--headless', '--norestore', '--nolockcheck',
          '-env:UserInstallation=file://' + profile3.replace(os.sep, '/'),
          '--convert-to', 'pdf', '--outdir', out3, ascii_copy]),
    ]
    last = ''
    for name, timeout, env, cmd in strategies:
        if name == 'ascii-copy-profile':
            try:
                shutil.copyfile(src, ascii_copy)
            except OSError as e:
                log.append('soffice[%s]: copy failed: %s' % (name, e))
                continue
        code, out, err = run(cmd, timeout, env=env)
        outdir = cmd[cmd.index('--outdir') + 1]
        cand = os.path.join(outdir, os.path.splitext(os.path.basename(cmd[-1]))[0] + '.pdf')
        produced = os.path.isfile(cand) and os.path.getsize(cand) > 0
        log.append('soffice[%s]: cmd=%s --convert-to pdf (src=%s, outdir=*) exit=%s pdf=%s'
                   % (name, os.path.basename(exe), os.path.basename(cmd[-1]), code,
                      'yes' if produced else 'no'))
        if _tail(out):
            log.append('soffice[%s]: stdout tail: %s' % (name, _tail(out)))
        if _tail(err):
            log.append('soffice[%s]: stderr tail: %s' % (name, _tail(err)))
        if produced:
            os.makedirs(os.path.dirname(os.path.abspath(pdf)) or '.', exist_ok=True)
            shutil.copyfile(cand, pdf)
            shutil.rmtree(workdir, ignore_errors=True)
            return True, name
        last = name
    shutil.rmtree(workdir, ignore_errors=True)
    return False, ('soffice is installed but every export strategy failed '
                   '(last=%s); see export_log' % last)

def export_powerpoint(pptx, pdf):
    """PowerPoint COM automation (Windows, needs an interactive desktop)."""
    if os.name != 'nt':
        return False, 'PowerPoint COM only available on Windows'
    if os.path.isfile(pdf):
        os.remove(pdf)
    ps = (
        "$ErrorActionPreference='Stop';"
        "$app=$null;$pres=$null;"
        "try{"
        "$app=New-Object -ComObject PowerPoint.Application;"
        "try{$app.DisplayAlerts=1}catch{};"
        "$pres=$app.Presentations.Open('%s',$true,$false,$false);"
        "try{"
        "$rng=$pres.PrintOptions.Ranges.Add(1,$pres.Slides.Count);"
        "$pres.ExportAsFixedFormat('%s',2,2,0,1,1,0,$rng,1,'',$true,$true,$true,$true,$true);"
        "}catch{"
        "if(Test-Path '%s'){Remove-Item '%s' -ErrorAction SilentlyContinue};"
        "$pres.SaveAs('%s',32);"
        "};"
        "$pres.Close();$pres=$null;"
        "Write-Output 'EXPORT_OK'"
        "}catch{Write-Output ('EXPORT_ERR '+$_.Exception.Message)}"
        "finally{if($pres){try{$pres.Close()}catch{}};if($app){try{$app.Quit()}catch{}}}"
        % (os.path.abspath(pptx).replace("'", "''"),
           os.path.abspath(pdf).replace("'", "''"),
           os.path.abspath(pdf).replace("'", "''"),
           os.path.abspath(pdf).replace("'", "''"),
           os.path.abspath(pdf).replace("'", "''"))
    )
    exe = which(['pwsh.exe', 'pwsh', 'powershell.exe', 'powershell'])
    if not exe:
        return False, 'no powershell to drive PowerPoint COM'
    code, out, err = run([exe, '-NoProfile', '-Command', ps], timeout=180)
    if 'EXPORT_OK' in out and os.path.isfile(pdf) and os.path.getsize(pdf) > 1000:
        return True, 'powerpoint-com'
    return False, 'powerpoint com failed: %s %s' % (out[-300:], err[-200:])

def export_pdf(pptx, pdf, prefer=None):
    """Return (ok, engine, log_lines). Never fabricates a PDF."""
    log = []
    order = ['soffice', 'powerpoint'] if prefer != 'powerpoint' else ['powerpoint', 'soffice']
    for eng in order:
        if eng == 'soffice':
            if not find_soffice():
                log.append('soffice: not found in PATH; skipping LibreOffice engine')
                continue
            fatal, warns = package_issues(pptx)
            for w in warns:
                log.append('package warning: ' + w)
            if fatal:
                for f in fatal:
                    log.append('package fatal: ' + f)
                try:
                    repair_package(pptx, log)
                except Exception as e:
                    log.append('package repair failed: %s' % e)
            ok, detail = export_soffice(pptx, pdf, log=log)
            if ok:
                return True, 'libreoffice-soffice', log
            log.append('soffice: %s' % detail)
        else:
            ok, detail = export_powerpoint(pptx, pdf)
            log.append('powerpoint: %s' % ('ok' if ok else detail))
            if ok:
                return True, 'powerpoint-com', log
    return False, None, log

def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument('--pptx', required=True)
    ap.add_argument('--pdf', required=True)
    ap.add_argument('--prefer', default=None, choices=['soffice', 'powerpoint'])
    a = ap.parse_args(argv)
    ok, eng, logs = export_pdf(a.pptx, a.pdf, prefer=a.prefer)
    print('PDF export: %s (%s)' % ('OK' if ok else 'FAILED', eng))
    for l in logs:
        print('  ' + l)
    return 0 if ok else 2

if __name__ == '__main__':
    sys.exit(main())
