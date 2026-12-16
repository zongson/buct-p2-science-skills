---
name: paper-to-editable-academic-deck
description: Turn a scientific paper PDF (plus a fixed target PPTX template and a slide workorder) into an editable academic talk deck - native slides built from the template's own layouts, native tables, real PDF figure crops, speaker notes in the workorder language, a page-anchored evidence map (claim -> page -> verbatim quote), and a real rendered PDF. Use when asked to convert a paper/report into presentation.pptx / 学术 PPT, with a slide-count and total-seconds budget, audience/language, or a fixed template.
---

# Paper -> editable academic PPT

## Shortest success path (3 commands)

0. Read `environment/resources.yaml` first. Needs: PyMuPDF, python-pptx,
   Pillow, lxml (`python -m pip install "pymupdf>=1.24" "python-pptx>=1.0"
   "Pillow>=10" "lxml>=5"`) and LibreOffice `soffice` for rendering. A missing
   package yields `status=failed`, `MISSING_DEPENDENCY` and the exact install
   command - never a bare traceback.
1. Build: `python scripts/paper_ppt.py --pdf /input/PAPER.pdf
   --template /input/TEMPLATE.pptx --workorder /input/case.json
   --outdir /app/output --case-id CASE_ID --workdir /app/work`
   (`--template` optional: `workorder.target_template` is resolved against the
   workorder directory; `--case` reads a Harness case.json for the case_id).
2. Render: `python scripts/render.py --pptx /app/output/presentation.pptx
   --outdir /app/output --png-dir /app/output/png`
3. Read back: `python scripts/deck_to_json.py /app/output/presentation.pptx
   --result /app/output/result.json`, then check `result.json`: `status` is
   the workorder completion word (default `success`) when there are no
   exceptions, `partial` for warnings, `failed` with no deck. Look at
   `OUT/png/slide-NN.png`; do not trust text alone.

Auto mode needs nothing else. For hard papers (two-column, merged tables,
figures you really want embedded) use the agent co-authoring path:

```
python scripts/paper_ppt.py inspect --pdf PAPER.pdf --out pdf_index.json
# author plan.json (below), then add --plan plan.json to step 1
```

## Modes

| Mode | When | What it does |
|-|-|-|
| auto (default) | text-layer PDF, own-line captions, label/value or grid tables | extracts claims/tables/figures, plans slides, builds the deck |
| `inspect` | before planning any complex paper | per-page text, PyMuPDF table grids, line bboxes and image bboxes with coordinates |
| `--plan plan.json` | complex papers, real figure crops, multi-column tables | the agent authors slides; the SAME checks still apply (quote on cited page, table cells on cited page, no added significance, template identity) |

`plan.json` (minimal, illustrative): `{"slides": [{"title": "...",
"bullets": ["..."], "table": {"label": "Table 1", "header": ["Run",
"Removal"], "rows": [["Run 1", "71.6 %"]], "page": 1}, "figure_crop":
{"page": 2, "bbox": [60, 300, 260, 420], "caption": "Figure 1. ...",
"kind": "experimental"}, "notes": "cue text", "seconds": 45,
"sources": [{"quote": "verbatim quote from that page", "page": 1}]}]}`.
Every slide needs `sources[].quote` + `page`; missing ones raise
`NO_SOURCE_CLAIM`. `kind` "experimental" / "schematic" marks the crop.

## Workorder / contract

Read from the workorder: `slide_count`, `total_seconds`, `audience`,
`language` (zh -> Chinese notes/disclaimers, en -> English), `role_order`,
`target_template`, `request` (e.g. "Do not infer significance.").
`output_contract` (list / dict / str / `{"type":"path","value":...}`) sets the
deck/PDF filenames (e.g. `deck_file` -> `汇报幻灯片.pptx`) and fills
result.json's top-level keys with the contract's own field names.
Completion status: `success_status` / `completion_status` /
`status_on_completion` key, or the phrase `status X on completion`
(default `success`).

## Guarantees (both modes)

| Guarantee | How |
|-|-|-|
| Sections | numbered headings with or without a dot (`1 Introduction`, `1. Introduction`, `一、方法`), Chinese headings, `Abstract` (also a fallback opening claim) - always checked BEFORE value lines, so `1 Introduction` is never eaten as a number |
| Evidence map | every slide records claim -> page -> verbatim quote; `QUOTE_NOT_ON_CITED_PAGE` (with `found_on_page`) if the quote is not on the cited page; a table claim's quote is the caption sentence exactly as printed (never a synthesized caption+rows string) |
| Tables | PyMuPDF `find_tables()` grids, else value-first pairing that accepts numeric row labels (`Run 1`, `样品 S1`, `Trial 2`), ranges (`68.2–74.1`), `±`, tab/multi-space/single-space columns; a header-like line right under the caption (e.g. `Run Removal`) becomes the column header instead of a pairing failure; `TABLE_VALUE_NOT_ON_CITED_PAGE` / `TABLE_PAIR_FAILED` + `table_pairing_diagnostics`; a `find_tables()` backend exception is recorded as a `TABLE_GRID_BACKEND_FALLBACK` notice, never silent |
| Numbers | copied verbatim with units; a trailing unit must be a real scientific unit (mg, mL, V, Hz, %, °C, mol/L ...), so heading words are never treated as units; no rounding, conversion, p-values; `significant`/`cause`/`prove` never added (`SIGNIFICANCE_NOT_IN_SOURCE`) |
| Pages | a repeated `result` role gets the next unused item (first result table, then the experimental figure, then the next sentence) - no table is pasted twice and figures are dropped last; every non-empty content page keeps at least 10 s (when the budget allows) and the integer sum equals `total_seconds` exactly |
| Supplementary | `Supplementary`/`Appendix`/`Table S1`/`补充材料` items never become main evidence (`SUPPLEMENTARY_EXCLUDED` notice) |
| Template fidelity | slides come from the template's OWN layouts picked by placeholder shape (renamed layouts work); master/layout/theme parts stay byte-identical; parts python-pptx adds (e.g. `theme2.xml` for the notes master) are reported as `template_added_parts` and NEVER downgrade a clean run |
| Figures | `figure_crop` embeds a real PyMuPDF page crop with its caption and an experimental/schematic marker; auto-mode figure slides are honest caption pointers |
| Render | LibreOffice PDF + per-page PNG; page count, non-empty pages, font embedding read back (`PDF_FONT_NOT_EMBEDDED`); no renderer -> `RENDER_UNAVAILABLE`, no fabricated PDF |
| Notes | zh `讲解（N 秒）：要点…｜精确保留数值…｜过渡…｜来源：第 N 页`; en `Talk (N s): Cue: ... Keep exactly: ... Next: ... Source: pN` - never a copy of the slide text |
| Timing | integer seconds split by content weight with a per-page minimum, total exactly `total_seconds` |

## result.json (contract fields always present)

`case_id`, `status`, `editable_source`, `export_artifact`, `content_map`,
`compliance_checks`, `exceptions`, `limitations`; plus `notices`
(`SUPPLEMENTARY_EXCLUDED`, `CAPTION_INLINE_UNPARSED`,
`TABLE_GRID_BACKEND_FALLBACK`), `dropped_items`, `uncertainty`, `changes`,
`table_pairing_diagnostics` (incl. backend fallback rows), `template`/
`source_pdf` (sha256), `runtime`, `elapsed_seconds`. `content_map[]` per
slide: `slide`, `role`, `seconds`, `title`, `layout`, `claims[]`/`sources[]`
(`page`, `quote`, `quote_on_cited_page`, rows), `table_*`/`figure_*`,
`checks` (`quote_on_cited_page`, `table_cells_verified`, `notes_present`,
`seconds_match_notes`, `pdf_page_text`, `preview_present`), `changes`,
`limitations`.

## Input requirements & failure table

- Captions must stand on their own line; an inline `Table N.` inside a
  sentence is reported as `CAPTION_INLINE_UNPARSED`, not extracted.
- Scanned pages have no text layer (`PDF_PAGE_EMPTY`) - OCR is needed.

| Situation | Result |
|-|-|-|
| missing package | `failed` + `MISSING_DEPENDENCY` + install command, exit 1 |
| corrupt / 0-byte / encrypted PDF, broken workorder, missing template | `failed` + `RUN_FAILED`, exit 1, case_id kept, no deck |
| no soffice | render exit 1 + `RENDER_UNAVAILABLE`, status `partial`, no PDF |
| quote / table cell not on cited page | exception + `partial` (fix inputs, re-run) |
| table not parseable | text claim kept, `TABLE_PAIR_FAILED` diagnostics |
| two tables, one slot | `TABLE_DROPPED` + `dropped_items` (first in page order shown) |
| PDF font not embedded / page count mismatch | `PDF_FONT_NOT_EMBEDDED` / `PDF_PAGE_COUNT_MISMATCH`, `partial` |

## Limits

- Text-layer PDFs with own-line captions are the supported case; layout-heavy
  two-column papers and merged tables need `--plan` (that is what it is for).
- A page-local string match proves the quote is on the page, not that the
  claim is semantically complete; `content_map` is for human review.
- Rendering depends on installed LibreOffice and the template's fonts;
  embedding is reported, not repaired.
- No numeric significance, causality or comparison is inferred when the
  source does not state it.
