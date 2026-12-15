---
name: academic-slides-editor
description: Create an editable scientific talk from a real PowerPoint template or make tightly scoped edits to an existing deck. Map claims to original source pages, preserve native notes and tables, validate note provenance and export a real searchable PDF with per-page result.json checks. Use for scoped PPTX title/notes editing, template-based slide generation, and source-backed slide deliverables. Do not use to replace slides with images or rewrite unrequested pages.
---

# 学术汇报生成与局部编辑

第一步先读 `/input/task.md`、`/input/case.json` 与 `environment/resources.yaml` 核对可用依赖，再读原论文全文和工单，核对受众、时长、页数、语言、允许改动的对象及输出路径。扫描表格、乱码或特殊单位要查看原页。证据只来自实际材料，不能按印象补数字、单位或显著性。已有起始稿且只授权局部修改时只做局部编辑，不重建整册。

## 依赖与安装

| 依赖 | 最小版本 | 用途 | 安装 | 缺失时的真实降级 |
|-|-|-|-|-|
| `lxml` | `>=5,<7` | 部件级 XML 解析、OOXML 预检与逐字节 diff | `pip install "lxml>=5,<7"` | 无法做部件保护与预检，脚本直接报错退出，不产出结果 |
| `PyMuPDF` | `>=1.24` | 源材料（PDF）抽取、PDF 文字/字体/越界核验、未改页像素比对 | `pip install "PyMuPDF>=1.24"` | PDF 源不可抽取、真实导出无法核验；仅剩 OOXML 示意预览 |
| `Pillow` | `>=10` | 示意预览位图；逐页 PNG 与像素一致比较 | `pip install "Pillow>=10"` | 无逐页 PNG，`preview_present=false`，`status=partial` |
| `python-pptx` | `>=1.0` | **生成（create）模式必需**：写原生占位符与表格 | `pip install "python-pptx>=1.0"` | 仅编辑模式可用；生成模式明确报 `python-pptx required for create mode` |
| LibreOffice (`soffice`) | 任意可运行版本 | 隔离 profile 真实导出 PDF 与逐页 PNG | 系统包安装；`SOFFICE` 可指定路径 | 回退为 `preview_mode=ooxml-schematic`、`export_artifact=null`、`status=partial` |

依赖可装在隔离路径，运行前设置 `PYTHONPATH` 指向该路径即可；脚本本身不写入全局环境。缺包或渲染器不可用时按上表降级，绝不宣称已验证真实导出。

## 最短路径

Python 3.10+、`lxml` 与 PyMuPDF；生成模式下另需 `python-pptx`。真实 PDF 导出优先使用独立 `UserInstallation` 的 LibreOffice（`SOFFICE` 可指定，不共享桌面 profile），并在无已运行 PowerPoint 时安全使用 Windows PowerPoint COM：存在任何既有 `POWERPNT` 进程时脚本直接跳过 COM，绝不退出用户实例；`P2_POWERPOINT=0` 禁用 COM，`=1` 仅在安全前提下优先 COM。环境缺包或渲染器不可用时不要宣称已验证真实导出。

```sh
python -B /skills/weekly-skill/scripts/ppt_edit.py run --case /input --out /app/output
```

该命令会先写入 `result.json`，再自动寻找 `artifacts/slide-workorder.json` 或其他工单 JSON。**编辑模式默认无需手写完整计划**：

1. 解析工单中明确的引号标题修改指令（如 `replace slide N title with “...”`），用对象 id、占位符类型和旧值三重锚定只改目标标题。
2. 从全部源材料抽取方法、结果、限制原句生成讲稿备注，保留原文数字、单位与精度；自动覆盖工单在 `slide N notes` 中要求的配对次数、共享参考等细节（中英混排与数字计数均可匹配），并在要求“不推断显著性”时加入受限提示。
3. 为每页补齐 `claim`、等分/指定 `seconds`、可逐字核验的 `sources`（引用原文 quote + 起始稿页）及 `limitations`，逐条验证引文确实存在于对应源文件/页。

需要自定义改写、从零生成或精确逐页计划时再提供 `--ops plan.json`（可只写 `mode`、`edits` 或 `pages`，未写的页元数据、秒数与来源由工单补齐）。生成模式必须提供 `--ops`，其中每页写明取自真实模板的 `layout`、`title`、`slots`/`table`、`notes`、`claim`、`seconds`、`sources`（`file`,`page`,`quote`）和 `limitations`。`--workorder` 可显式指定非默认工单文件。

局部编辑示例（示意，非正式答案）：

```json
{
  "mode": "edit",
  "edits": [
    {"op": "set_text", "slide": 3, "target": {"id": "2"}, "old_text": "Old title", "new_text": "Scoped new title"},
    {"op": "set_notes", "slide": 3, "mode": "replace", "old_notes": "Old note text", "new_notes": "Evidence-backed explanation using exact source values."}
  ],
  "pages": [
    {"claim": "Scoped new title", "seconds": 30, "sources": [{"file": "artifacts/report.pdf", "page": 2, "quote": "exact source words"}], "limitations": []}
  ]
}
```

实际运行时 `pages` 需覆盖所有页；若省略，脚本会按原稿标题和工单生成并校验。生成模式示例字段仍按 `SKILL.md` 下方的模板占位符约束编写，文字和路径必须替换为真实值。

**示意输出（非正式案例结果）**：下面是 `result.json` 的字段结构摘要，数值与文件名仅用于说明接口，不代表任何正式案例的评测结果。

```json
{
  "case_id": "<案例标识>",
  "status": "success",
  "editable_source": "presentation.pptx",
  "export_artifact": "presentation.pdf",
  "preview_mode": "rendered-pdf",
  "content_map": [{"slide": 2, "title": "<标题>", "claim": "<本页主张>",
                   "seconds": 30, "sources": [{"file": "<源文件>", "page": 1, "quote": "<原文引用>"}],
                   "checks": {"quote_matched": true, "notes_present": true}}],
  "compliance_checks": {"changed_parts": ["ppt/slides/slide2.xml"],
                        "template_parts_match": true, "untouched_pages_render_identical": true},
  "exceptions": [],
  "limitations": ["<源限制或人工复核边界>"],
  "exception_categories": []
}
```

示意摘要在 `status=partial` 时会包含分类前缀异常（如 `anchor_mismatch:`、`unsupported_content:`、`missing_notes:`、`renderer_unavailable:`）以及 `blocked_fabrication.offending_strings`。

## 多来源与校验

- `material.json` 可用 `source`/`path`/`file`，也可用 `sources`/`files` 列表一次提供多个来源；支持 PDF、TXT、CSV、PPTX、XLSX 与 DOCX 文本（PPTX 会连同原生表格单元格抽取）。每页 `sources` 可分别指向不同文件与页码。
- 引文匹配与数字/单位比较会做 NFKC、空白/不换行空格与中文排版归一化；`mJ/cm²`、`mg/mL`、`次/例/组` 等中英单位按整体 token 比较，保留精度与有效数字。生成模式只允许源材料作为数值依据，不把计划自身文本当作白名单；幻灯片可见文字和原生表格单元格中的数字/单位也必须逐项有源。
- 自动备注会验证：数字/单位精确有源、英文/中文术语有依据、工单明示的备注要点已覆盖、未被否定的显著性断言会被拦截。自动备注是抽取式初稿，不替代完整科学解释。

## 输出与复核

输出位于 `/app/output`：`presentation.pptx`（可编辑原件）、`presentation.pdf`（真实导出，无渲染器时为 `null`）、`page-01.png ...`（逐页预览）、`result.json`（及 `work/plan.json` 供复跑）。真实渲染器不可用时仍会生成原生可编辑 PPTX，并在 `ooxml-preview.pdf` 与 `page-*.png` 中输出**明确标注为 OOXML 示意预览、并非 Office 渲染**的替代预览；此时 `preview_mode=ooxml-schematic`、`export_artifact=null`、`status=partial` 并在 `exceptions` 说明原因，不伪造真实 PDF。`result.json` 按案例 `output_contract` 保留全部字段：

- `status`：全部检查通过时使用工单声明的完成词（默认 `success`），否则 `partial`；`exceptions` 去重后记录具体失败原因。
- `content_map`：每页含 `title`、`claim`、`notes`、`seconds`、`sources`、`changes`、`checks`、`layout`、`limitations`、`tables`、`preview`/`preview_kind`；`checks` 覆盖引文匹配与逐项来源、版式解析、备注存在/来源支持、生成模式幻灯片文字溯源、原生表格匹配、PDF 该页文字匹配（或 OOXML 示意预览标记）和预览存在。
- `compliance_checks`：部件级 diff、只改授权部件、模板母版/版式/主题一致、幻灯片数与版式名、总时长、原生表格数量与行高、文字/表格自适应、OOXML 预检（XML 合法、关系完整、越界、文本拟合、整页位图与中文字体回退）、渲染器、PDF 页数/嵌入字体/越界/表格单元格文字/未改动页渲染逐像素一致与改动页范围。
- `limitations`：源文献报告的限制原句、各页计划限制、表格自动缩放说明、不得推断显著性的提示、渲染/字体边界和人工复核边界。

局部编辑仅更换指定对象文本/备注，逐部件比较确保其他 XML 字节不变；备注修改不得改变可见页面。自动检查不能替代对预览的视觉审阅；仍需逐页检查换行、溢出、符号、表格、遮挡、图注归属和讲解时长。

## 模板生成与降级

从模板创建时，在内存副本中移除模板示例页，选择唯一同名版式并写入原生占位符、标题、备注和原生表格；不把整页做成图片。正文槽可放表格：

```json
{"idx": 1, "rows": [["Metric","Unit"],["Time","s"]], "font_pt": 16, "min_font_pt": 12, "label": "Table 2"}
```

`rows` 首行即表头，表格独占非标题槽；`None` 或空值保留为空白单元格，不写成 `"None"`；数值逐格核对来源。表格内部形状名与描述属性按 `label` 或页面标题中的题注标签自动设置（如 `Table 2` / `表 2`），顶层 `limitations` 自动汇总源限制与逐页限制。行高按内容估算并受槽高度约束，字号从 `font_pt` 以 0.5 pt 步长自动缩小到不低于 `min_font_pt`；仍放不下时明确报 `table too dense for slot`，不生成溢出或不可读表格。模板缺少显式 `normAutofit` 时，脚本会为需要的占位符补充局部 `normAutofit`。长表只选支撑主张的原始行并记录筛选条件；中文字体依赖模板 `Hans` 脚本/主题回退时在局限中提示人工核验字形。

输出目录已有旧产物时脚本只清理本管线拥有的 `presentation.pptx`、`presentation.pdf`、`ooxml-preview.pdf`、旧预览、`work/before.pdf`/`work/pages.pdf` 与 `work/before-preview*`，避免过期文件冒充当前结果。旧值不匹配、备注含未支持数字、漏工单要求、显著性强断言、PDF 缺失或越界时，`status=partial` 并给出 `exceptions`；不删除已经生成的可编辑 PPTX。一旦检测到事实或溯源缺陷（未支持数字/单位、无法核验的引文、未否定的显著性断言），脚本强制 `export_artifact=null` 并拒绝把该稿导出为 PDF，同时在各页 `content_map[].checks.offending_strings`、`content_map[].offending_strings` 与顶层 `blocked_fabrication` 记录阻断明细，消费者读取 `export_artifact` 绝不可能是含伪造内容的 PDF。

## 局部编辑边界

- 编辑模式严格遵守“仅改授权页”：只重写工单/计划明确指定的目标对象文本与对应 `notesSlide`，其余幻灯片与备注 XML 逐字节保持不变，包括未授权页原本为空白的备注。
- 未经授权的未改页若原本缺备注，脚本不会擅自补写，而是在 `exceptions` 中如实提示（如 `missing notes on slide N (page is not authorized for edits ...)`），并保留字节一致性。
- `exceptions` 使用稳定可读的分类前缀：`anchor_mismatch:`（旧值/锚点不匹配）、`unsupported_content:`（未支持数字/单位或引文）、`missing_notes:`（备注缺失或漏工单要点）、`renderer_unavailable:`（无真实渲染器），前缀后保留原始错误关键词以便兼容检查。
