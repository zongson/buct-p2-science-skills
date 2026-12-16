---
name: academic-slides-editor
description: Create an editable scientific talk from a real PowerPoint template or make tightly scoped edits to an existing deck. Map claims to original source pages, preserve native notes and tables, validate number and unit provenance for notes, slide text and table cells, and export a real searchable PDF with per-page result.json checks. Use for scoped PPTX title/notes editing, template-based slide generation, and source-backed slide deliverables. Do not use to replace slides with images or rewrite unrequested pages.
---

# 学术汇报生成与局部编辑

第一步先读 `/input/task.md`、`/input/case.json` 与 `environment/resources.yaml` 核对可用依赖，再读原论文全文和工单，核对受众、时长、页数、语言、允许改动的对象及输出路径。证据只来自实际材料，不能按印象补数字、单位或显著性。已有起始稿且只授权局部修改时只做局部编辑，不重建整册。

## 依赖与安装

| 依赖 | 最小版本 | 用途 | 安装 | 缺失时的真实降级 |
|-|-|-|-|-|
| `lxml` | `>=5,<7` | 部件级 XML 解析、OOXML 预检与逐字节 diff | `pip install "lxml>=5,<7"` | 退出码 2，写出 `status="failed"` 与 `missing_dependency:` 异常的 `result.json`，绝不抛裸 `AttributeError` |
| `PyMuPDF` | `>=1.24` | 源材料（PDF）抽取、PDF 文字/字体/越界核验、未改页像素比对 | `pip install "PyMuPDF>=1.24"` | PDF 源不可抽取、真实导出无法核验；仅剩 OOXML 示意预览 |
| `Pillow` | `>=10` | 示意预览位图与像素比较 | `pip install "Pillow>=10"` | 无逐页 PNG，`preview_present=false`，`status=partial` |
| `python-pptx` | `>=1.0` | 生成（create）模式必需：写原生占位符与表格 | `pip install "python-pptx>=1.0"` | 仅编辑模式可用；生成模式报 `python-pptx required for create mode` |
| LibreOffice (`soffice`) | 任意可运行版本 | 隔离 profile 真实导出 PDF 与逐页 PNG | 系统包安装；`SOFFICE` 可指定路径 | 回退 `preview_mode=ooxml-schematic`、`export_artifact=null`、`status=partial` |

依赖可装在隔离路径，运行前设置 `PYTHONPATH` 指向该路径即可；脚本不写入全局环境。`SOFFICE` 指向不存在路径时回退系统 PATH 查找，并在 `compliance_checks.renderer_fallback` 如实记录回退原因。缺包或渲染器不可用时按上表降级，绝不宣称已验证真实导出。

## 最短路径

```sh
python -B /skills/weekly-skill/scripts/ppt_edit.py run --case /input --out /app/output
```

该命令先写 `result.json`，再自动寻找 `artifacts/slide-workorder.json` 或其他工单 JSON（`--workorder` 可显式指定）。编辑模式默认无需手写完整计划：

1. 解析工单中带引号的标题修改指令（如 `replace slide N title with "..."`），用对象 id、占位符类型和旧值三重锚定只改目标标题。
2. 从全部源材料抽取方法、结果、限制原句生成讲稿备注，保留原文数字、单位与精度；工单要求 `slide N notes` 覆盖的配对次数、共享参考等要点逐条核对，未满足时从原文补入对应句子。
3. 为每页补齐 `claim`、等分/指定 `seconds`、可逐字核验的 `sources` 与 `limitations`，逐条验证引文确实存在于对应源文件/页。

需要自定义改写、从零生成或精确逐页计划时再提供 `--ops plan.json`（可只写 `mode`、`edits` 或 `pages`）。生成模式必须提供 `--ops`，每页写明取自真实模板的 `layout`、`title`、`slots`/`table`、`notes`、`claim`、`seconds`、`sources`（`file`,`page`,`quote`）和 `limitations`。其他子命令：`inspect`（列出每页对象/表格/备注）、`layouts`（列出模板版式与槽位）、`edit`（单次应用 ops 并写盘）、`render`（导出 PDF/PNG，失败时出示意预览）、`check`（对既有 PPTX+PDF 复检）。

局部编辑示例（示意，非正式答案）：

```json
{"mode": "edit", "edits": [
  {"op": "set_text", "slide": 3, "target": {"id": "2"}, "old_text": "Old title", "new_text": "Scoped new title"},
  {"op": "set_notes", "slide": 3, "mode": "replace", "old_notes": "Old note", "new_notes": "Evidence-backed note with exact source values."}],
 "pages": [{"claim": "Scoped new title", "seconds": 30,
            "sources": [{"file": "artifacts/report.pdf", "page": 2, "quote": "exact source words"}], "limitations": []}]}
```

实际运行时 `pages` 需覆盖所有页；若省略，脚本按原稿标题与工单生成并校验。生成模式示例字段按下方模板约束编写，文字和路径必须替换为真实值。

## 多来源与数值溯源

- `material.json` 可用 `source`/`path`/`file`，也可用 `sources`/`materials`/`files` 列表提供多来源；支持 PDF、TXT、CSV、TSV、PPTX、DOCX 文本（PPTX 连同原生表格单元格抽取）。每页 `sources` 可分别指向不同文件与页码。
- 引文匹配做 NFKC、空白与中文排版归一化；`mJ/cm²`、`mg/mL`、`次/例/组` 等中英单位按整体 token 比较。
- **数字/单位溯源规则**：逗号链仅当匹配千分位模式（`\\d{1,3}(,\\d{3})+`）才视为单一数值，CSV/列表行（如 `200,1,0.25,8.1`）按逗号拆分为独立数值；无单位数值与源中同值 token（含带单位形态）等价匹配；带单位数值要求值与单位同时匹配，单位冲突（`8.4 dB` vs 源 `8.4 mJ/cm²`）与伪造数值（`15.0 dB`）坚决拦截并强制 `export_artifact=null`。表格表头声明单位（如 `Fluence (mJ/cm²)`）时，纯数值单元格继承表头单位参与冲突检查。
- 生成模式只允许源材料作为数值依据，不把计划自身文本当白名单；幻灯片可见文字、备注与原生表格单元格中的数字/单位逐项核对（表格按单元格 token 化）。编辑模式允许“源材料 + 起始稿既有文字”作为依据。
- 自动备注验证数字/单位有源、多词大写术语有依据、工单要点已覆盖、未被否定的显著性断言被拦截。自动备注是抽取式初稿，不替代完整科学解释。

## 输出与复核

输出位于 `/app/output`：`presentation.pptx`、`presentation.pdf`（真实导出，无渲染器或发现伪造内容时为 `null`）、`page-01.png ...`、`result.json`（及 `work/plan.json` 供复跑）。真实渲染器不可用时仍生成原生可编辑 PPTX，并输出明确标注“OOXML 示意预览、并非 Office 渲染”的 `ooxml-preview.pdf` 与 PNG；此时 `preview_mode=ooxml-schematic`、`export_artifact=null`、`status=partial`。`result.json` 按案例 `output_contract` 保留全部字段：

- `status`：全部通过时用工单完成词（支持 `status_on_completion`/`completion_status`/`success_status` 键与英文 `status X on completion` 短语，默认 `success`），否则 `partial`。
- `content_map`：每页含 `title`、`claim`、`notes`、`seconds`、`sources`、`changes`、`checks`（引文匹配、版式解析、备注存在/支持、生成模式幻灯片文字与表格单元格溯源、PDF 该页文字、预览存在）、`layout`、`limitations`、`tables`、`preview`/`preview_kind`。
- `compliance_checks`：部件级 diff、只改授权部件、模板一致性、幻灯片数与版式名、总时长、OOXML 预检（XML 合法、关系完整、越界、文本拟合、整页位图、中文字体回退）、渲染器（含回退留痕）、PDF 页数/嵌入字体/越界/逐行文字/未改页渲染像素一致。
- `pptx_content_sha256`：对 PPTX 内按文件名排序的部件字节取规范哈希，消除 ZIP 时间戳抖动，支撑跨次运行确定性比对（`pdf_sha256`/`pptx_sha256` 文件级哈希允许 zip 时间戳与 PDF 元数据噪声）。
- `limitations`：源文献限制原句、逐页计划限制、未授权空备注说明、表格缩放说明、渲染/字体边界与人工复核边界。

局部编辑仅重写指定对象文本与对应 notesSlide，逐部件比较确保其余 XML 字节不变。模板一致性检查要求原模板既有的 master/layout/theme 部件逐字节一致；由 python-pptx 写备注派生的新部件（如 `ppt/theme/theme2.xml`）记入 `template_added_parts`（附来源说明），不判失败。自动检查不能替代对预览的视觉审阅。

## 模板生成与降级

从模板创建时在内存副本中移除示例页，选择唯一同名版式并写入原生占位符、标题、备注和原生 `a:tbl` 表格，不把整页做成图片。表格规格示例（示意）：

```json
{"idx": 1, "rows": [["Metric", "Unit"], ["Time", "s"]], "font_pt": 16, "min_font_pt": 12, "label": "Table 2"}
```

`rows` 首行即表头，表格独占非标题槽；`None`/空值保留空白单元格；数值逐格核对来源；内部形状名与描述属性按 `label` 或标题题注（如 `Table 2`/`表 2`）设置。行高按内容估算并受槽高约束，字号从 `font_pt` 以 0.5 pt 步长缩小到不低于 `min_font_pt`，仍放不下时报 `table too dense for slot`，不生成溢出表格。模板缺少 `normAutofit` 时按需补充。长表只选支撑主张的原始行并记录筛选条件。

输出目录已有旧产物时只清理本管线拥有的文件，避免过期结果冒充。一旦发现伪造内容（未支持数字/单位、不可核验引文、未否定显著性断言），强制 `export_artifact=null` 并在 `blocked_fabrication.offending_strings` 记录明细。

## 局部编辑边界

- 编辑模式严格遵守“仅改授权页”：未授权页（含原本空备注的页）XML 逐字节不变、绝不擅自补写备注。**未授权页原本无备注记入非阻断 `limitations`**（该页 `checks.notes_present=false`、`notes_untouched_preexisting=true`），不写入阻断 `exceptions`，整稿仍可达成功状态；仅授权编辑页缺备注或 create 模式任一页缺备注才报 `missing_notes:`。
- `exceptions` 分类前缀：`anchor_mismatch:`（旧值/锚点不匹配）、`unsupported_content:`（未支持数字/单位或引文）、`missing_notes:`（授权页备注缺失或漏要点）、`renderer_unavailable:`（无真实渲染器）、`missing_dependency:`（缺 lxml）。退出码：0 成功，2 拒绝/校验失败，3 渲染不可用。
