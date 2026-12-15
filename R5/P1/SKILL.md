---
name: paper-to-editable-academic-deck
description: Turn a scientific paper PDF (plus a fixed target PPTX template and a slide workorder) into an editable academic talk deck - native slides built from the template's own layouts, a native table, speaker notes on every slide, a page-anchored evidence map (claim -> page -> verbatim quote), and a real rendered PDF. Use when asked to convert a paper/report into presentation.pptx / 学术 PPT, with a slide-count and total-seconds budget, audience/language, or a fixed template.
---

# Paper -> editable academic PPT

## Shortest success path (entry screen)

1. Read `environment/resources.yaml` first: it lists the tools, fonts and
   packages the execution environment actually provides. Do not assume a
   library or a renderer is installed before checking. What this skill needs:

   | Need | Requirement | Install |
   |-|-|-|
   | PDF text + figure crop | PyMuPDF | `python -m pip install "pymupdf>=1.24"` |
   | Editable deck, native tables | python-pptx | `python -m pip install "python-pptx>=1.0"` |
   | Image/preview handling | Pillow | `python -m pip install "Pillow>=10"` |
   | Layout/XML read-back | lxml | `python -m pip install "lxml>=5"` |
   | PDF export | LibreOffice `soffice` on PATH, or PowerPoint COM on Windows | environment-provided |

   `paper_ppt.py` and `render.py` check the four Python packages before doing
   any work and, if one is absent, write a `result.json` with
   `status: failed`, `exceptions: [{"code": "MISSING_DEPENDENCY", ...}]` and
   the exact install command instead of a bare traceback.
2. Read the workorder JSON: `slide_count`, `total_seconds`, `audience`,
   `language`, `target_template` (relative paths are resolved against the
   workorder's own directory), and optional `role_order`
   (e.g. `["opening","method","result","limit"]`). Everything else comes from
   the PDF itself.
3. Run the scripts from the skill's own `scripts/` directory (installed at
   `/skills/weekly-skill/`). All paths are arguments; nothing is hard-coded to
   a machine, an example or a value. Under the Harness contract the real input
   is `/input/case.json`, work happens in `/app/work`, and the deliverables
   (editable deck, PDF/PNG previews, `result.json`) belong in `/app/output`:

   ```
   python /skills/weekly-skill/scripts/paper_ppt.py \
        --pdf /input/PAPER.pdf --template /input/TEMPLATE.pptx \
        --workorder /input/case.json --outdir /app/output \
        --case-id CASE_ID --workdir /app/work
   python /skills/weekly-skill/scripts/render.py \
        --pptx /app/output/presentation.pptx --outdir /app/output \
        --png-dir /app/output/png
   ```

   `paper_ppt.py` writes `OUT/presentation.pptx` and `OUT/result.json`.
   `render.py` writes `OUT/presentation.pdf`, `OUT/render.json`, `OUT/png/`
   and fills `result.json`'s `export_artifact`, `runtime.render*`,
   per-page `preview`/PDF text checks and `compliance_checks.pdf_*`. Several
   decks can be exported in one call (`--pptx A --outdir OA --png-dir PA
   --pptx B --outdir OB ...`) which uses one PowerPoint session (cold COM
   starts are slow and occasionally flaky).
4. Read back before delivering:
   `python /skills/weekly-skill/scripts/deck_to_json.py /app/output/presentation.pptx --result /app/output/result.json`
5. Check `OUT/result.json`: `status` is the workorder completion word
   (default `success`) when there are no exceptions, `partial` when warnings
   with per-slide limits are listed in `exceptions`, or `failed` (with an
   error and no deck). Look at the table slide's PNG with `read_image` on
   `OUT/png/slide-NN.png`; do not trust text alone.

That is the minimum. The rest of this file says what the scripts do, when you
must edit by hand, and how to report honestly.

## Minimal call example (illustrative, not a formal case result)

Smallest useful input set - one PDF, one template, one short workorder:

```
/input/paper.pdf              # any text-layer paper PDF, 1+ pages
/input/target-template.pptx   # the fixed master/layout template
/input/case.json              # the workorder
```

`case.json` (abridged):

```json
{
  "case_id": "minimal-demo",
  "slide_count": 4,
  "total_seconds": 120,
  "audience": "lab group",
  "language": "en",
  "target_template": "target-template.pptx",
  "request": "Do not infer significance."
}
```

Call:

```
python /skills/weekly-skill/scripts/paper_ppt.py \
     --pdf /input/paper.pdf --template /input/target-template.pptx \
     --workorder /input/case.json --outdir /app/output \
     --case-id minimal-demo --workdir /app/work
python /skills/weekly-skill/scripts/render.py \
     --pptx /app/output/presentation.pptx --outdir /app/output --png-dir /app/output/png
```

Abridged `result.json` - **illustrative output, not a formal case result**:

```json
{
  "case_id": "minimal-demo",
  "status": "success",
  "editable_source": "presentation.pptx",
  "export_artifact": "presentation.pdf",
  "content_map": [{"slide": 3, "role": "result_table", "seconds": 46,
                   "source_page": 2,
                   "sources": [{"file": "paper.pdf", "page": 2,
                                "quote": "Table 1. ...", "kind": "table"}],
                   "table_header": ["Probe", "Value (lux)"]}],
  "compliance_checks": {"slide_count": 4, "native_tables": 1,
                        "pdf_pages": 4, "pdf_fonts_not_embedded": []},
  "exceptions": [],
  "limitations": ["..."]
}
```

The excerpt shows the field shape only; a real run fills every contracted field
from the actual PDF.

## What the scripts do (and why)

| Step | Behaviour |
|-|-|
| Read PDF | PyMuPDF text per page. A page with no text layer (scan) is flagged (`PDF_PAGE_EMPTY`), never invented. An encrypted PDF that cannot be opened fails cleanly: `status: failed`, `RUN_FAILED`, no deck, exit code 1. |
| Split | Numbered short headings (`1. Question`, `3. Methods` - <= 6 words, title case or a known section word) and known headings (Question, Methods, Results, Limits...) start sections. A line starting `Table N.` / `Figure N.` is a caption, never a heading; `1.25 lux` is not heading 1.25. |
| Captions | Captions are collected in page order with the lines that follow on the same page (label/value pairs such as `Probe A` / `1.25 lux`). The caption order on the page is kept (Figure 1 before Table 1 stays that way). A `Supplementary`/`Appendix` prefix, `Table S1`, `Fig. S2` marks the item supplementary. |
| Claims | One claim per section, anchored to `page` with an exact verbatim `quote`. The table claim's quote is caption + every row value. Section prose excludes caption lines and the data lines of every table (table rows belong to the table claim only). |
| Supplementary | Supplementary captions/sections are never used as main evidence: they are excluded and listed in `exceptions` as `SUPPLEMENTARY_EXCLUDED` with the excluded values, so similar numbers on a later page cannot silently migrate into a main slide. A paragraph after a supplementary pointer is not main text. |
| Roles | `opening` (question) -> `findings` (method) -> results page -> optional figure/table pages -> `closing` (limits). `role_order` in the workorder sets the order. With one results slot the first table in page order becomes the results page (`result_table`: result sentence + native table when the source has a results sentence); remaining tables/figures get their own slides if the budget allows; items that do not fit are listed in `dropped_items` and `exceptions` (`TABLE_DROPPED` / `FIGURE_DROPPED`). Slides with no source claim are gap pages (0 s) marked `NO_SOURCE_CLAIM`. |
| Numbers | Values are copied verbatim with units. Nothing is rounded, converted, averaged or given a p-value. `significant`/`significantly`/`cause`/`prove` is never added unless the PDF says it (checked against slide text); a clearly negated workorder-required disclaimer such as "No statistical significance is claimed." is allowed. |
| Slide build | New slides come from the template's own layouts chosen by placeholder shape: opening needs title+subtitle, findings/closing need title+body, a table/figure page needs a title at the top with no body (never an opening layout). The template's sample slides are removed; master, layout and theme parts stay byte-identical (checked in `compliance_checks.template_parts_identical`). Text goes into real placeholders (master styles inherited: font, colour, bullets); tables are `a:tbl` native tables with the template accent colour; nothing is pasted as an image. |
| Method / closing content | Methods sentences are split before their numeric design clause so run count and temperature appear as concise bullets; the question's stated condition (for example "stable bench lighting") is added as context from the same source page. Limits stay verbatim; when the workorder says not to infer significance, the closing page states "No statistical significance is claimed." The opening page uses the paper's title line as its title and the question text as subtitle when both are available. |
| Table identity | The editable table graphicFrame's shape name is set to its printed caption label (`Table 1`), its description carries caption + title, the first header is derived from the common row-label prefix (`Probe`, `Chamber`, else `Item`), and the value header carries the unit inferred from row values or caption (`Value (lux)` / `Value (ppm)`). |
| Notes | Each slide gets `Talk (N s): Cue: ...` with what to say, the exact values to keep, context from the question on methods pages, per-limit explanation on closing pages ("restricts generalization", "leaves ... untested", "cannot be assessed"), `Next: ...` transition and `Source: pN.`; the title slide's speaker notes never repeat the slide sentence. |
| Timing | `total_seconds` is split by content weight into integers summing exactly to the budget; gap pages get 0 s and their time is redistributed. |
| Checks | The deck is re-opened: slide count, notes on every slide (with the planned seconds), native table count, shapes beyond the slide, estimated text taller than its box (`TEXT_OVERFLOW`), overlapping text boxes/tables (`SHAPE_OVERLAP`), leftover template sample text, quote contains on the cited page (`QUOTE_NOT_ON_CITED_PAGE`), every table cell on the cited page (`TABLE_VALUE_NOT_ON_CITED_PAGE`), significance absent from the source, supplementary use, template master/layout/theme byte identity. |
| Render | PowerPoint COM (Windows; one session for several decks, kills only the instance it started) uses `ExportAsFixedFormat` so fonts are embedded, then LibreOffice `soffice --headless` fallback. The PDF is read back for page count, fonts (normalised + raw), embedding flags, non-empty pages and per-page PNG previews. If neither backend exists: `RENDER_UNAVAILABLE`, `status: partial`, no fabricated PDF. |

### result.json shape (contract fields always present)

`case_id`, `status`, `editable_source`, `export_artifact`, `content_map`,
`compliance_checks`, `exceptions`, `limitations`; plus `dropped_items`,
`uncertainty` (scanned pages, evidence scope, title line), `changes` (what was
transformed), `template` / `source_pdf` (path + sha256), `runtime` (python,
package versions, render backend, read-back) and `elapsed_seconds`.

`content_map` is per slide: `slide`, `role`, `seconds`, `title`, `layout`,
`source_page`, `sources[]` (`file`, `page`, `quote`, `kind`, `label`,
`quote_on_cited_page`, table rows when present), `changes[]`, `checks`
(`quote_on_cited_page`, `sources_present`, `notes_present`,
`seconds_match_notes`, `native_table`/`table_cells_verified`, `pdf_page_text`,
`preview_present`), `limitations[]`, `preview`, `claims[]` (`claim`,
`source_page`, `quote`, `quote_on_cited_page`, `supplementary`), plus
`table_rows` / `table_label` / `table_title` / `table_header` where a table
is on the slide and `figure_label` on a figure slide.

## When to edit by hand (agent workflow)

- **Read the whole PDF first** (the printed extracts or a `pymupdf` page
  loop). Check every page, not only the first: main text, captions, tables,
  limits, supplementary material.
- **Claim first.** For each slide write one claim + the exact page + the
  verbatim supporting quote. If the quote is not on the cited page, fix the
  page; a quote found on another page is a conflict to report, not a match.
- **Similar numbers**: the same value may appear in main text and in a
  supplementary table on a later page, or in two tables under different
  groups/units. Cite the page and label of the item you mean; keep the
  supplementary label off main slides. The script reports the exclusion.
- **Figures**: the script puts the caption on the slide and never pretends
  the figure was shown. For a real figure, crop it from the PDF page with
  PyMuPDF (`page.get_pixmap(clip=...)`) and insert with python-pptx
  `add_picture`, keeping caption + number. A schematic must be labelled as a
  schematic, not as measured data.
- **Overflow / long text**: the script sizes text to its box; for extra
  bullets shorten by dropping the least necessary one, never by shrinking a
  number's unit or changing a value. Look at the rendered PNG of the affected
  page.
- **Missing roles** (no methods page in the source): the page stays a gap
  page with no invented content (`NO_SOURCE_CLAIM`, 0 s).
- **Different template**: layouts are picked by placeholder shape, not by
  name; a template whose layouts are all renamed still works. The
  master and theme are never re-authored.

## Failure handling (report, do not hide)

| Situation | Detection | Action |
|-|-|-|
| PDF password-protected / cannot open | exception in `paper_ppt.py` | `status: failed`, `RUN_FAILED`, no deck, exit 1; ask for an unlocked copy |
| Scanned page (no text layer) | `PDF_PAGE_EMPTY` warning | do not guess text; OCR is needed |
| Table not parseable | no table claim / `native_tables` 0 | keep the text claim; mark limitation |
| Two tables, one slot | `TABLE_DROPPED` + `dropped_items` | shown table is the first in page order, named with its own label; the other is reported |
| Template has no suitable layout | placeholder-shape fallback / text boxes | note the layout used (`layouts_used`) |
| Template parts drift | `TEMPLATE_PARTS_MODIFIED` | keep the comparison and fix before delivery |
| No PowerPoint / LibreOffice | `render.py` exit 1, `RENDER_UNAVAILABLE` | `status: partial`, no fabricated PDF |
| PDF font not embedded | `PDF_FONT_NOT_EMBEDDED` | `status: partial`; inspect export backend/fonts |
| Slide count / seconds mismatch | `SLIDE_COUNT` / `SECONDS_TOTAL` / `NOTES_SECONDS_MISMATCH` | fix inputs or re-plan, re-run |
| Supplementary drift | `SUPPLEMENTARY_EXCLUDED` (kept off) / `SUPPLEMENTARY_USED` (a slide cites it) | keep the exclusion note in result.json |
| Quote not on cited page | `QUOTE_NOT_ON_CITED_PAGE` (+ `found_on_page` when found elsewhere) | keep the conflict, fix the page or the quote |

## Limits (say these in the handoff)

- Text-layer PDFs with clean section headings are the supported case;
  layout-heavy two-column papers and tables without label/value line pairs
  may need manual section/table annotation.
- The table reader handles caption + label/value line pairs; merged
  multi-column tables need manual mapping. Header unit inference relies on
  consistent row units or an explicit unit in the caption.
- Claims are section-level; a page-local string match proves the quote is on
  the page, not that the claim is semantically complete.
- Rendering depends on installed PowerPoint/LibreOffice and the template's
  fonts; font embedding is reported by the render read-back, not repaired.
- PowerPoint COM on Windows can fail right after a previous instance was
  killed; the script retries once and falls back to LibreOffice.
- `compliance_checks` are structural, not a scientific review; the evidence
  map is the place to verify claims.
- No numeric significance, causality or comparison is inferred when the
  source does not state it. Figure slides are caption pointers until a human
  crops the figure.

## Files

- `scripts/paper_ppt.py` - PDF + template + workorder -> claims -> deck + result.json
- `scripts/render.py` - PPTX -> PDF + PNG + read-back, syncs result.json
  (`--pptx/--outdir` repeatable for several decks in one session)
- `scripts/deck_to_json.py` - read-back of the delivered deck for the agent
- `SUBMISSION.md` - task / work / effect write-up (no benchmark claims)
