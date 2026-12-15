# -*- coding: utf-8 -*-
"""Export a pptx to a real PDF using the first available local converter.

Order: LibreOffice (soffice) -> Microsoft PowerPoint COM (Windows) -> fail with
an honest error (never fabricate a PDF).
"""
import os
import shutil
import subprocess
import sys
import tempfile
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
def run(args,timeout):
    try:
        r=subprocess.run(args,capture_output=True,timeout=timeout)
        return r.returncode,r.stdout.decode('utf8','replace'),r.stderr.decode('utf8','replace')
    except (OSError,subprocess.TimeoutExpired) as e:
        return 1,'',str(e)
def which(names):
    return next((shutil.which(x) for x in names if shutil.which(x)),None)

SOFFICE_CANDIDATES = [
    'soffice', 'soffice.exe', 'libreoffice', 'libreoffice.exe',
    r'C:\Program Files\LibreOffice\program\soffice.exe',
    r'C:\Program Files (x86)\LibreOffice\program\soffice.exe',
    '/usr/bin/soffice', '/usr/bin/libreoffice', '/opt/libreoffice/program/soffice',
    '/Applications/LibreOffice.app/Contents/MacOS/soffice',
]

POWERPNT_CANDIDATES = [
    r'C:\Program Files\Microsoft Office\root\Office16\POWERPNT.EXE',
    r'C:\Program Files (x86)\Microsoft Office\root\Office16\POWERPNT.EXE',
    r'C:\Program Files\Microsoft Office\Office16\POWERPNT.EXE',
    r'C:\Program Files (x86)\Microsoft Office\Office16\POWERPNT.EXE',
]


def find_soffice():
    for c in SOFFICE_CANDIDATES:
        if os.path.sep in c or '/' in c or '\\' in c:
            if os.path.isfile(c):
                return c
        else:
            w = which([c])
            if w:
                return w
    return None


def find_powerpnt():
    for c in POWERPNT_CANDIDATES:
        if os.path.isfile(c):
            return c
    return None


def export_soffice(pptx, pdf, soffice=None):
    exe = soffice or find_soffice()
    if not exe:
        return False, 'soffice not found'
    if os.path.isfile(pdf):
        os.remove(pdf)
    outdir = tempfile.mkdtemp(prefix='pptx-export-')
    profile = os.path.join(outdir, 'profile')
    cmd = [exe, '--headless', '--norestore', '--nolockcheck',
           '-env:UserInstallation=' + __import__('pathlib').Path(profile).resolve().as_uri(),
           '--convert-to', 'pdf:impress_pdf_Export', '--outdir', outdir, os.path.abspath(pptx)]
    code, out, err = run(cmd, timeout=180)
    cand = os.path.join(outdir, os.path.splitext(os.path.basename(pptx))[0] + '.pdf')
    if code == 0 and os.path.isfile(cand):
        os.makedirs(os.path.dirname(os.path.abspath(pdf)) or '.', exist_ok=True)
        shutil.copyfile(cand, pdf)
        shutil.rmtree(outdir, ignore_errors=True)
        return True, 'libreoffice'
    shutil.rmtree(outdir, ignore_errors=True)
    return False, 'soffice failed (%s): %s %s' % (code, out[-300:], err[-300:])


def export_powerpoint(pptx, pdf):
    """PowerPoint COM automation (Windows, needs an interactive desktop)."""
    # COM is Windows-only.  A Linux container can still ship pwsh/powershell,
    # which would otherwise launch a pointless (and slow) automation attempt;
    # refuse it up front and let the caller fall through to the next engine.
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
    """Return (ok, engine, log)."""
    order = ['soffice', 'powerpoint'] if prefer != 'powerpoint' else ['powerpoint', 'soffice']
    logs = []
    for eng in order:
        if eng == 'soffice':
            ok, msg = export_soffice(pptx, pdf)
        else:
            ok, msg = export_powerpoint(pptx, pdf)
        logs.append('%s: %s' % (eng, 'ok' if ok else msg))
        if ok:
            return True, eng, logs
    return False, None, logs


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
    sys.exit(0 if ok else 2)


if __name__ == '__main__':
    main()
