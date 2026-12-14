"""Real office export, PDF checks, and source extraction. No simulated exports."""
from pathlib import Path
import subprocess, uuid, shutil, unicodedata, re, os

def office(source, renderer):
    """Use a fresh directory, so a stale PDF can never serve as evidence."""
    if renderer=='none':raise RuntimeError('Office export skipped')
    parent=source.parent.resolve()
    tmp=parent/("office-export-"+uuid.uuid4().hex)
    tmp.mkdir()
    try:
        target=tmp/(source.stem+'.pdf')
        if renderer=='powerpoint':
            if os.name!='nt':raise RuntimeError('PowerPoint COM requires trusted Windows input')
            import win32com.client
            app=win32com.client.Dispatch('PowerPoint.Application')
            doc=app.Presentations.Open(str(source.resolve()),-1,0,0)
            try:
                doc.SaveAs(str(target),32)
                engine='PowerPoint '+str(app.Version)
            finally:doc.Close()
        else:
            exe=shutil.which('soffice') or shutil.which('libreoffice')
            if not exe:raise RuntimeError('No LibreOffice executable found. Use documented renderer or --renderer powerpoint only for trusted Windows inputs.')
            cmd=[exe,'-env:UserInstallation='+(tmp/'profile').as_uri(),'--headless','--nologo','--nodefault',
                 '--norestore','--convert-to','pdf:impress_pdf_Export','--outdir',str(tmp),str(source.resolve())]
            done=subprocess.run(cmd,capture_output=True,timeout=100)
            if done.returncode or not target.is_file():
                raise RuntimeError((done.stdout+done.stderr).decode('utf8','replace')[-800:] or 'Office export failed')
            engine=subprocess.run([exe,'--version'],capture_output=True,timeout=15).stdout.decode('utf8','replace').strip() or exe
        if not target.is_file() or target.read_bytes()[:5]!=b'%PDF-':raise RuntimeError('No fresh PDF')
        target.replace(source.with_suffix('.pdf'))
    finally:
        if tmp.parent==parent and not tmp.is_symlink() and tmp.resolve()==tmp:
            shutil.rmtree(tmp,ignore_errors=True)
    return engine

def extract(path):
    try:
        import pymupdf as fitz
    except ImportError:
        try: import fitz
        except ImportError:fitz=None
    if fitz and hasattr(fitz,'open'):
        with fitz.open(str(path)) as doc:
            if doc.needs_pass:raise ValueError('PDF needs a password')
            return [page.get_text() for page in doc]
    if shutil.which('pdftotext'):
        data=subprocess.check_output(['pdftotext','-layout',str(path),'-'],timeout=45).decode('utf8','replace').split('\f')
        if data and not data[-1].strip():data.pop()
        return data
    from pypdf import PdfReader
    return [s.extract_text() or '' for s in PdfReader(str(path)).pages]

def compact(t):
    return re.sub(r'\s+','',unicodedata.normalize('NFKC',str(t))).replace('\u00ad','')

def review(pdf,actual,events):
    text=extract(pdf)
    failed=[]
    if len(text)!=len(actual):failed.append(f'PDF page count {len(text)} vs {len(actual)}')
    for i,(page,original,ev) in enumerate(zip(text,actual,events),1):
        lost=[t for t in original['text'] if compact(t) and compact(t) not in compact(page)]
        ev['pdf_text_not_found']=lost
        if lost:failed.append(f'Page {i}: {len(lost)} text items need visual verification')
    try:
        try:import pymupdf as fitz
        except ImportError:import fitz
        with fitz.open(str(pdf)) as doc:
            for i,(p,ev) in enumerate(zip(doc,events),1):
                pix=p.get_pixmap(matrix=fitz.Matrix(1.1,1.1),alpha=False)
                pix.save(str(pdf.parent/f'page-{i:02}.png'))
                ev['rendered_fonts']=sorted({s[3] for s in p.get_fonts()})
                spans=[s for block in p.get_text('dict',flags=0)['blocks'] for line in block.get('lines',[]) for s in line['spans'] if s['text'].strip()]
                ev['font_min_pt']=round(min((s['size'] for s in spans),default=0),1)
                ev['edge_text']=[s['text'][:60] for s in spans if not (p.rect+(-1,-1,1,1)).contains(fitz.Rect(s['bbox']))]
                if ev['edge_text']:failed.append(f'Page {i}: inspect PDF edge text')
    except (ImportError,AttributeError):
        if shutil.which('pdftoppm'):
            subprocess.run(['pdftoppm','-scale-to','1100','-png',str(pdf),str(pdf.parent/'page')],timeout=75,check=True)
    return failed

