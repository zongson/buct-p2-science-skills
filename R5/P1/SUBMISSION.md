# paper-to-editable-academic-deck

输入论文 PDF、固定目标 PPTX 模板与工单，输出可编辑学术汇报、真实渲染 PDF 与逐页证据映射。`skill/` 内仅 UTF-8 文本（`SKILL.md`、`SUBMISSION.md`、三个脚本）。

## 好任务

论文是连续叙述，学术汇报是离散页级表达。常见失败不是“没有 PPT”，而是页面看起来像汇报却进不了科研流程：主张无法回溯到具体页和原句、表格名与正文题注不一致、表头缺少单位、方法与限制页只有一句空洞正文、备注复述页面、数字被改写或显著性被凭空添加、PDF 更换机器后字体丢失，以及交付 JSON 缺少逐页 `sources` 等契约字段。本题把“论文证据 → 可讲页面 → 模板约束 → 真实导出”做成可复用、可核验的链路。

## 好作品

### 入口（三条命令）

```
python scripts/paper_ppt.py --pdf PAPER.pdf --template TEMPLATE.pptx \
     --workorder WORKORDER.json --outdir OUT --case-id CASE_ID --workdir OUT/work
python scripts/render.py --pptx OUT/presentation.pptx --outdir OUT --png-dir OUT/png
python scripts/deck_to_json.py OUT/presentation.pptx --result OUT/result.json
```

`--template` 可省略，此时读取工单的 `target_template`（相对工单目录解析）。依赖 Python 3.10+ 与 `pymupdf`、`python-pptx`、`Pillow`、`lxml`（安装：`python -m pip install "pymupdf>=1.24" "python-pptx>=1.0" "Pillow>=10" "lxml>=5"`）；渲染需 LibreOffice `soffice`，Windows 上可用 PowerPoint COM（`pywin32`）。运行依赖需由执行环境提供，Skill 包仅含纯文本脚本与说明；缺失核心依赖时脚本会写出含安装指令的 `result.json`（`status=failed`），不抛裸异常。

### 输出

| 文件 | 内容 |
|-|-|
| `OUT/presentation.pptx` | 由真实模板版式/占位符构建，原生 `a:tbl` 表格，逐页讲稿备注 |
| `OUT/presentation.pdf` + `OUT/png/` | PowerPoint COM（优先 `ExportAsFixedFormat` 嵌入字体）或 LibreOffice 导出；逐页 PNG |
| `OUT/result.json` | 契约字段 `case_id/status/editable_source/export_artifact/content_map/compliance_checks/exceptions/limitations`，另有 `dropped_items`、`uncertainty`、`changes`、模板/源 PDF 哈希、`runtime`、耗时 |
| `OUT/render.json` | 渲染后端、错误、页数、字体及嵌入状态、逐页文字长度 |

### 关键流程

1. **逐页读取**：PyMuPDF 抽取每页文本；无文本页标 `PDF_PAGE_EMPTY`，不编造；加密或无法打开时 `status: failed` + `RUN_FAILED`，不写成品。
2. **章节与题注**：短编号标题与常见章节词切分；`Table N.` 永远当题注，`1.25 lux` 不当标题；题注后同页 label/value 行归属该表；补充材料永不进入主证据。
3. **主张与证据**：每条主张带 `page` 与原文逐字 `quote`；表格主张覆盖题注与各行值；补充项列入 `SUPPLEMENTARY_EXCLUDED`。
4. **角色与预算**：`opening → findings(method) → result_table → closing`；方法页把方法句在设计参数前拆成可扫读要点，并把问题页中陈述的实验条件作为同页上下文；秒数按内容权重分配且总和等于工单预算。
5. **模板与表格**：按占位符形状选择版式，不按名字硬编码；文本进入真实占位符，母版/版式/主题逐字节校验不变。原生表格的内部名设为题注标签（如 `Table 1`），描述属性写入题注+标题，表头自动推导行标签前缀与数值单位（如 `Probe / Value (lux)`），单元格保留原值单位。
6. **讲稿与边界**：备注含讲解提示、精确数值、过渡与来源页；限制页逐条解释每条限制的边界含义（限制泛化、未测试条件、无法评估精度），并在工单要求时不作显著性推断，页内明确写“No statistical significance is claimed.”。
7. **结构化交付**：每页 `content_map` 同时提供 `sources[]`（文件、页、逐字引文、类型、标签/表格行）、`seconds`、`changes`、`checks`、`limitations` 与 `preview`；顶层保留 `limitations` 和具体变更记录。`status` 干净时使用工单完成词（默认 `success`）。
8. **渲染与回读**：PowerPoint `ExportAsFixedFormat` 导出嵌入字体子集的 PDF；检查页数、非空页、字体嵌入、逐页文本、PNG 预览；缺失渲染器时 `RENDER_UNAVAILABLE` 且不伪造 PDF。`render.py` 重跑会清理自己负责的旧渲染异常与旧 PDF。

### 输入、条件与限制

- 支持文本层 PDF、带清晰章节标题与 label/value 表格的论文；适合任意基于版式的 PPTX 模板（版式名称可改）。
- 不自动处理：双栏论文中非独立文本行的标题、合并多列表格、扫描页（标记需 OCR）、真实图片裁切（图页只是题注指针）。
- 表头单位依靠行值单位一致或题注中的单位；不保证复杂并列表头。
- 逐字检索只证明引文存在于该页，不证明语义完整；`content_map` 供人工复核。
- 源文未说明时不添加显著性或因果；工单要求的受限声明以明确否定形式呈现。

## 好效果（本地实测，非平台评分）

用一份现写的两页合成论文（Respirometer comparison，8 次配对、23 °C、0.42/0.57 ppm、Table 1、高湿度限制）与 115 秒工单，完整执行三条命令：

- `paper_ppt.py` 退出 0，`status=success`、`exceptions=[]`、4 页、秒数 `[18,29,45,23]` 合计 115；`content_map` 每页均有 `sources/changes/checks/limitations`，表格页有 `table_rows/table_label/table_header=["Chamber","Value (ppm)"]`，PDF 文本检查与预览检查均为 true。
- 方法页 3 条要点（共享标准气体、8 次配对/23 °C、恒定气流条件）；限制页 4 条含不推断显著性声明；备注逐条解释限制边界。
- 渲染退出 0：4 页 PDF，Arial 三个字体子集全部嵌入（`fonts_not_embedded=[]`），4 张 PNG 非空；`deck_to_json.py` 正常回读可编辑结构与表格。
- 视觉检查了方法页、表格页与限制页 PNG：无溢出、表头/单位/表格可见，模板样式保留。

又用另一份两页合成论文（Thermal drift comparison，12 次配对、21 °C、0.35/0.48 °C，限制仅在第 2 页）重跑最终版：`status=success`、`exceptions=[]`、4 页、125 秒（20+33+49+23），首页以论文题名作标题、问题作副标题，方法页 3 条要点、表格内部名 `Table 1` 且表头为 `Logger / Value (°C)`、第 4 页来源正确指向 p2；PDF 4 页且字体全部嵌入，4 张 PNG 非空；独立证据脚本校验通过模板部件一致、无栅格替代、原生表格和逐页契约。

未做平台固定三案例正式运行，未做基础 Agent 同输入公平对照，不报告平台分数；本地未验证 LibreOffice 回退、加密 PDF 与复杂模板变体。自动检查不替代科学审阅与逐页人工检查。
