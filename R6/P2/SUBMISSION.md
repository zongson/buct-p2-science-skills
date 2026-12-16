# 学术汇报生成与局部编辑

## 好任务

科研汇报需要把证据、受众与时长连起来；局部改稿还要求保护原稿，尤其是未授权页面的文字、备注、母版和版式。常见失败包括改一页却顺手改坏其他页、备注只有一句泛话而没有配对设计与共享参考、凭空补数字或声称统计显著、CSV 数据表被误判成伪造而无法导出、导出 PDF 字体未嵌入，以及 `result.json` 缺少逐页来源、秒数、限制和导出核验。

## 好作品

最短路径为单条命令（子命令另有 `inspect`/`layouts`/`edit`/`render`/`check`）：

```sh
python -B /skills/weekly-skill/scripts/ppt_edit.py run --case /input --out /app/output
```

编辑模式自动读取工单，按对象 id、占位符和旧值精确锚定获准修改的标题，从全部源材料抽取方法、结果和限制原句生成讲稿备注，并自动补齐逐页 claim、秒数、可核验引文和限制。复杂编辑或模板生成通过 `--ops` 提供显式计划。

- **局部编辑保护**：只写目标 slide XML 与对应 notesSlide XML，逐部件比较确认其余 XML 字节不变；未授权页原本空备注如实记入非阻断 `limitations` 而非阻断 `exceptions`，且绝不擅自补写。
- **数值溯源红线**：CSV 行按逗号拆分独立数值 token；无单位数值与源中同值 token 等价匹配；表头声明的单位被单元格继承参与冲突检查；单位冲突与伪造数值 100% 拦截并强制 `export_artifact=null`，`blocked_fabrication.offending_strings` 记录明细。
- **模板一致性**：原模板 master/layout/theme 部件要求逐字节一致；python-pptx 写备注派生的新部件（如 `theme2.xml`）记入 `template_added_parts` 说明来源，不误判失败。
- **多来源与双语**：`material.json` 支持单来源或 `sources`/`materials` 列表；PDF/TXT/CSV/TSV/PPTX/DOCX 均可；引文匹配做 NFKC 与中文排版归一化；中英术语、配对次数、共享参考等工单要点逐条核对；完成词支持 `status_on_completion` 等键与文本短语。
- **安全渲染与确定性**：LibreOffice 隔离 profile 导出 PDF+逐页 PNG，核验页数、嵌入字体、越界与逐行文字，未改页 72dpi 像素一致；`SOFFICE` 失效回退如实留痕；无渲染器时降级为明确标注的 OOXML 示意预览；`pptx_content_sha256` 提供跨次运行的内容级确定性比对；缺 lxml 时输出 `missing_dependency:` 的 `status="failed"`、退出码 2，绝不抛裸 `AttributeError`。
- **结构化交付**：`result.json` 提前写入并按阶段更新，异常路径也保留 `output_contract` 全部字段与 `case_id`；含 `blocked_fabrication`、分类前缀异常与退出码表（0 成功 / 2 拒绝或校验失败 / 3 渲染不可用）。

适用条件为可信、无宏的标准 PPTX。局部备注替换按整文本框保留首段样式，不适用于需保留多种字符样式、超链接或动态域的精改。生成模式需要 `python-pptx`；PDF 核验和源抽取使用 PyMuPDF。

## 好效果

在干净 Linux 沙箱完成端到端自测（场景 A/B/C 与逐项断言记录见提交方 `revision_report.json`）：标准中文局部编辑场景（4 页、未授权第 4 页预存空备注）单命令达成工单成功词、仅授权页 XML 变更、未改页字节与渲染像素一致、真实 PDF 导出核验通过；create 变体（中文标题、`mJ/cm²`/`°C`/`μ-PL`/`N₂`、CSV+TXT 多来源、原生表格 `表 2`、`status_on_completion="completed"`）CSV 行正确拆分、表格数值全部溯源通过、`template_parts_match=true`、`status="completed"` 且 `exceptions=[]`；五组对抗场景（空输入、伪造数字 `15.0 dB`、错误锚点、渲染器不可用、缺 lxml）全部诚实降级并保留契约字段。复跑两次内容级完全一致（`pptx_content_sha256` 与全部 XML 部件字节相同）。以上为提交方自测，未在平台固定正式案例上运行，也未与基础 Agent 做同输入对照；自动检查不替代逐页人工视觉审阅，多母版同名版式与复杂字符级样式编辑未验证。
