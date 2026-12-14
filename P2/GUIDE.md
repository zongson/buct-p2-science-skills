# Running and checking the Skill · version 1.0

This package uses the Python standard library for ZIP, XML, source fingerprints and edit records. No API keys, remote services, fonts from the author or private data files are required. Inspect and use the resources already provided. Do not install software into a restricted evaluation run. For independent installation use CPython 3.10+, LibreOffice Impress on PATH and PyMuPDF (for example `python -m pip install PyMuPDF`). Poppler pdftotext or pypdf can extract text if PyMuPDF is absent. Poppler pdftoppm can rasterize exported pages. Windows users with trusted local data can install pywin32 and use installed PowerPoint via `--renderer powerpoint`. Do not enable macros, external content or embedded code. For untrusted material use an isolated evaluator.

## Minimal synthetic example

The records and outputs below are illustrative. Never substitute them for evaluation material. Create a local folder `in` with a genuine blank or sample `target-template.pptx` containing ordinary title and content placeholders. Make `case.json` contain `{"case_id":"tutorial","output_contract":["case_id","status","editable_source","export_artifact","content_map","compliance_checks","exceptions"]}`. Make `paper.txt` contain the line `Under a fixed load, A measured 12.0 ms and B measured 9.5 ms. No interval reported.`

Save a copy of the template as `starting-deck.pptx` with just one content slide. Give it the title “Delay” and a body line “A 12.0 ms, B 9.5 ms”. Keep the master unchanged. For `task.md` request a specific title edit with new notes. Save this `plan.json` outside `in`.

```json
{"mode":"edit","audience":"lab","seconds":30,"slides":[{"role":"results","title":"Delay at fixed load","protected":["9.5 ms"],"change":"Specify load and clarify the inference boundary.","notes":"Both measures came from the same load condition. No interval was reported.","sec":30,"sources":[{"file":"paper.txt","where":"line 1","quote":"B measured 9.5 ms"}]}]}
```

In edit mode, omission retains original notes, and replacements operate on a unique literal span in a single paragraph or table cell. A run-spanning replacement inherits the first run's formatting. Inspect superscripts and emphasis. Existing chart references and media stay in the package. Use a native chart editor for embedded chart data if requested. Do not claim the values changed just because a caption changed.

Run these commands from the directory containing the scripts. For Windows trusted inputs add `--renderer powerpoint` to the build command. Keep the output directory separate from the inputs. The second argument of finish is a factual review record written by the reviewer after inspecting the actual output.

```sh
python -B -X utf8 deck.py scan in inventory.json
python -B -X utf8 deck.py build in plan.json out
```

Expected example output after successful rendering includes `out/presentation.pptx`, `out/presentation.pdf`, `out/result.json`, `out/plan.json`, `out/content-map.json` and `out/changes.json`. A first build is intentionally marked partial. Check source precision, original layout links, notes, sheet count, slide text and PDF legibility. With no outstanding issues, run `python -B -X utf8 deck.py finish out "describe your actual checks here"` using a real account of the checks. The tutorial status then becomes success. No numerical score is inferred.

## Interfaces and decisions

- `deck.py` orchestrates the commands. `native.py` reads OPC relationships in presentation order and writes DrawingML. `build.py` fills layout placeholders and measures template-part identity on reopen. `topic.py` holds task-specific rules. `render.py` invokes a real Office exporter, extracts PDF text, records available font identities and creates previews when possible. All scripts here are original for this submission. No third-party implementation is bundled.
- File paths in a plan are relative to the input tree. If names differ, supply `template` and where applicable `start`. `layout` is an exact name, zero-based scan index or part path. Prefer a part path for duplicate names. `scan` reports geometry in EMU, 12,700 per point. Use `title_pt`, `body_pt` or `table_pt` for size preferences and `share` for text fraction beside visuals (for example 0.40). These hints concern newly generated slides only. Narrow text or change layout before reducing size. The template controls fonts, theme and canvas. Check mandatory footer and page-number fields explicitly. Where the layout lacks them add native fields following the actual template specification and render again.
- Keep sources short, specific and auditable. `sources` supports objects with file, numerical page or where, and optional verbatim quote. A text locator string denotes a manual check. Exact quote matching ignores whitespace and normalizes Unicode. It cannot establish support, direction, unit fidelity or statistical meaning. Include calculation and original operands for derived results. Never treat a manual locator as automatically verified.
- Output reports contain the original case ID, paths relative to output, page content, checks, uncertainty and changes. A case may require different path conventions, additional fields, exact enums or separate named records. Convert explicitly and validate types and existence. Use `extra` for additional keys only. Do not overwrite claims about state without verification.
- Build exits with 0 for no blocking automated findings (review still required), 1 for post-render findings or 2 for invalid input or a failed stage. Read the error, correct the cause and use a fresh output directory. Retain earlier draft and hash records for rollback. Missing or unreadable files, an unrenderable figure and a failed Office export are separate exceptions. `--renderer none` allows an honest partial source when export is unavailable. If another real renderer is provided, use it and rerun checks on its outputs. Do not print slides by drawing a second PDF from the plan.
- Supported input is conventional transitional .pptx with p/a/r namespace prefixes. Do not claim lossless reconstruction of animations, custom embedded objects, mixed rich-text formulae, vector charts, complex merged tables or arbitrary master overrides. Use a specialized native editor when required and compare the saved deck. No image-only slides. Font metrics are estimates until checked on the actual renderer. PDF extraction may split text or ligatures. Investigate mismatches visually and record any justified exceptions.
- Regression procedure after changes: try the tiny example, a longer title or alternate layout, and a deliberately wrong quote. The wrong quote should stop before export. For a fair agent comparison hold input files, model, permissions, wall-time and rubric fixed. Compare factual errors, source recall, unintended edits, rendering defects, elapsed time and manual repair count. Record exceptions separately.

