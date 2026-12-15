#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""deck_to_json.py - read a generated PPTX (+ its result.json) back and print
the per-slide structure, notes text, shapes and tables as JSON.

Used by the agent as the last read-back before delivery: it proves the file
is editable (text is text, not an image) and lets a human diff the deck
against result.json's content_map.

  python deck_to_json.py presentation.pptx [--result result.json] [--pretty]
"""
import argparse
import json
import sys

from pptx import Presentation


def shape_record(sh):
    rec = {'name': sh.name, 'type': str(sh.shape_type),
           'x': int(sh.left or 0), 'y': int(sh.top or 0),
           'w': int(sh.width or 0), 'h': int(sh.height or 0)}
    if sh.has_text_frame:
        rec['text'] = sh.text_frame.text
        rec['paragraphs'] = [p.text for p in sh.text_frame.paragraphs]
    if sh.has_table:
        rec['table'] = [[c.text for c in row.cells] for row in sh.table.rows]
    if sh.shape_type is not None and 'PICTURE' in str(sh.shape_type):
        rec['picture'] = True
    return rec


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('pptx')
    ap.add_argument('--result', default='')
    ap.add_argument('--pretty', action='store_true')
    a = ap.parse_args()
    prs = Presentation(a.pptx)
    out = {'slides': [], 'slide_count': len(prs.slides)}
    for i, s in enumerate(prs.slides):
        notes = ''
        if s.has_notes_slide:
            notes = s.notes_slide.notes_text_frame.text
        out['slides'].append({
            'index': i + 1,
            'layout': s.slide_layout.name,
            'title': s.shapes.title.text if s.shapes.title is not None else '',
            'shapes': [shape_record(sh) for sh in s.shapes],
            'notes': notes,
        })
    if a.result:
        try:
            with open(a.result, encoding='utf-8') as f:
                r = json.load(f)
            out['result_status'] = r.get('status')
            out['result_slides'] = [(m.get('slide'), m.get('role')) for m in r.get('content_map', [])]
        except Exception as e:
            out['result_error'] = str(e)
    print(json.dumps(out, ensure_ascii=False, indent=2 if a.pretty else None))
    return 0


if __name__ == '__main__':
    sys.exit(main())
