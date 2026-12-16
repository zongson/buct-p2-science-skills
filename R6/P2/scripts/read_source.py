#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Extract citable text from a PDF (or pass through .txt/.md/.json/.csv).

Usage: read_source.py <file> [--out text.txt] [--json]
Prints page-tagged text; --json prints {file, sha256, pages:[{page,text}]}.
Facts for slides/notes must be copied from this output, never from memory.
"""
import argparse, hashlib, json, os, sys

sys.dont_write_bytecode = True
def extract(path):
    ext = os.path.splitext(path)[1].lower()
    if ext == '.pdf':
        try:
            import pymupdf
            fitz = pymupdf
        except ImportError:
            import fitz
        d = fitz.open(path)
        return [{'page': i + 1, 'text': pg.get_text()} for i, pg in enumerate(d)]
    with open(path, encoding='utf-8', errors='replace') as f:
        return [{'page': 1, 'text': f.read()}]
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('file')
    ap.add_argument('--out')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args()
    pages = extract(a.file)
    h = hashlib.sha256(open(a.file, 'rb').read()).hexdigest()
    if a.out:
        with open(a.out, 'w', encoding='utf-8') as f:
            for p in pages:
                f.write('[page %d]\n%s\n' % (p['page'], p['text']))
    res = {'file': a.file, 'sha256': h, 'pages': pages}
    print(json.dumps(res, ensure_ascii=False, indent=1) if a.json else
          '\n'.join('[page %d]\n%s' % (p['page'], p['text']) for p in pages))

if __name__ == '__main__':
    main()


