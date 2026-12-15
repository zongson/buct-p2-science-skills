# 学术汇报生成与局部编辑

## 好任务

科研汇报需要把证据、受众与时长连起来；局部改稿还要求保护原稿，尤其是未授权页面的文字、备注、母版和版式。常见失败包括改一页却顺手改坏其他页、备注只有泛泛一句而没有解释配对设计与共享参考、凭空补数字或声称统计显著、导出 PDF 字体未嵌入或与模板外观不一致，以及 `result.json` 缺少逐页来源、秒数、限制和导出核验。

## 好作品

最短路径为单条命令：

```sh
python -B /skills/weekly-skill/scripts/ppt_edit.py run --case /input --out /app/output
```

编辑模式自动读取工单，按对象 id、占位符和旧值精确锚定获准修改的标题，从全部源材料抽取方法、结果和限制原句生成讲稿备注，并自动补齐逐页 claim、秒数、可核验引文和限制；无需手工写完整计划。复杂编辑或模板生成可通过 `--ops` 提供显式计划，缺少的秒数/来源仍由工单补齐。

- **局部编辑保护**：只写目标 slide XML 与对应 notesSlide XML，逐部件比较确认其余 XML 字节不变，模板母版/版式/主题哈希保持一致；备注更新不改变可见页面。
- **多来源证据校验**：`material.json` 支持单来源或 `sources` 列表；可读取 PDF、TXT、CSV、PPTX、XLSX、DOCX（含 PPTX 表格单元格）。每条 source 的 quote 必须在对应文件与页逐字存在，比较时归一化 NFKC、空白/不换行空格与中英文排版；备注与生成页可见文字/表格单元格中的数字、复合单位和中英计数均须有源，生成模式不把计划自身当白名单。
- **双语备注要求**：自动备注与校验同时支持中英文术语（配对、共享参考、次数/数字计数等）；工单要求在 `slide N notes` 说明配对次数或共享参考时会检查覆盖，未否定的显著性断言会被拦截。
- **原生表格与模板生成**：从模板创建时写成原生 `a:tbl`，`None`/空值保留空白，不把整页做成图片；表格内部名与描述属性按 `label` 或题注自动设置（如 `Table 2`）；行高与字号按槽高度估算自动适配，低于 `min_font_pt` 仍放不下则报 `table too dense for slot`；顶层 `limitations` 汇总源限制、逐页计划限制与表格缩放说明。
- **安全渲染与降级**：PDF 导出优先使用隔离 `UserInstallation` 的 LibreOffice，并在确认没有既有 `POWERPNT` 进程时才使用 PowerPoint COM；存在既有 PowerPoint 时绝不退出或干扰，直接回退，`P2_POWERPOINT=0` 可禁用 COM。真实 PDF 核验页数、字体嵌入、逐行文字（含表格单元格）、形状/表格越界与未改动页渲染像素一致。无渲染器时保留可编辑 PPTX，`export_artifact=null`、`status=partial`，另出明确标注的 `ooxml-preview.pdf`/PNG 示意预览（`preview_mode=ooxml-schematic`），不冒充 Office 导出。
- **结构化交付**：`result.json` 提前写入并按阶段更新，包含 `case_id`、`status`（成功时用工单声明值，默认 `success`；否则 `partial`）、`editable_source`、`export_artifact`、`content_map`、`compliance_checks`、`exceptions`、`limitations` 及哈希；每页含来源、秒数、改动、检查、限制、`tables` 和预览。输出目录旧产物会自动清理，避免陈旧 PDF 冒充本次结果。

适用条件为可信、无宏的标准 PPTX。局部备注替换按整文本框保留首段样式，不适用于需保留多种字符样式、超链接或动态域的精改。生成模式需要 `python-pptx`，PDF 核验和源材料抽取使用 PyMuPDF；OOXML 示意预览需要 `lxml` 与 Pillow，仅用于无真实渲染器时的排版/内容检查，不替代 PowerPoint/LibreOffice 导出。真实导出需本机安装 LibreOffice 或在无既有实例时允许使用 PowerPoint COM。

## 好效果

使用变化后的中英混排、原生表格、长文本与多来源合成输入完成端到端自测，而不是只做静态检查：

- **编辑模式（纯正文备注要点）**：`material.txt` 含 “measured in 6 paired runs at 18 °C”、CSV 仅含压力数据、工单要求 “include the paired run count and shared reference in slide 2 notes”。单命令运行后仅授权幻灯片与其 `notesSlide` 改变，slide 2 备注自动含有 “6 paired runs” 与 “shared reference”，真实导出 PDF 且未改页渲染像素一致。
- **锚点与伪造内容防护**：错误 `old_text` 触发 `anchor_mismatch` 拒绝执行并保持 `status=partial`，不产出 PPTX/PDF；备注注入伪造 `15.0 dB` 时脚本判定 `unsupported_content`、`status=partial`，强制 `export_artifact=null` 并在 `blocked_fabrication.offending_strings` 记录 `15.0 dB`，绝不把含伪造数字的 PDF 挂为可交付导出件。
- **中英混排 create 变体**（4 页、PDF+TXT+CSV 三来源、原生表格、空白单元格、`None` 输入）：`presentation.pptx` 可由 `python-pptx` 打开并独立改写标题/表格单元格后保存重开；模板母版/版式/主题哈希不变、无整页位图；表格内部名 `Table 2`、描述属性、空白单元格、行高与自动字号缩放均通过 OOXML 与独立检查；OOXML 预检无越界或拟合问题，并在顶层 `limitations` 汇总逐页计划限制。
- **失败样例**：17×4 过密表格在最低字号仍超出槽高时被明确拒绝且不产出损坏 PPTX。

局限：脚本按环境能力降级——无 LibreOffice 或渲染被禁用时保留可编辑 PPTX，`export_artifact=null`、`status=partial`，并输出明确标注的 OOXML 示意预览（不等于 Office 渲染）。未在平台固定的三个正式案例上运行，也未与基础 Agent 做同输入对照；未验证多母版同名版式、复杂字符级样式编辑、生成模式全部模板变体及跨机器字体替换。自动备注为抽取式，只验证来源、数值、双语要点与明示约束，不替代完整科学解释与逐页人工视觉审阅。
