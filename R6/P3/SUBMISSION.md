# 学术演示稿模板迁移

## 好任务

科研汇报更换学院或会议模板时，常见问题是只改外观却没有真正继承目标母版和版式，源稿字号、颜色和位置覆盖模板，媒体或备注在复制中丢失，交付目录缺 `result.json` 或逐页来源，导出 PDF 后才暴露溢出。该任务需要把已有演示稿可靠迁入真实模板，同时保持对象可编辑、证据可追溯、导出可复核。

## 好作品

按 `SKILL.md` 直接运行单条命令：

```sh
python -B /skills/weekly-skill/scripts/verify.py --case /input/case.json --out /app/output
```

无需手工写 `plan.json`；脚本自动读取工单中的起始稿、模板、版式名称、总时长、素材与状态要求（键名与文件名不限中英文），先写 `result.json` 和 `plan.json`，再生成 `presentation.pptx`，随后导出 `presentation.pdf`、逐页 PNG 并完成核验。可选 `--plan` 提供精确的逐页版式、秒数和来源。

- **模板与对象**：以目标模板包为底，保留母版/版式/主题字节；占位符保留 `<p:ph>`、移除显式几何和直接视觉覆盖，继承目标版式；自由对象等比缩放居中且不新增裁切；递归复制图片/图表等关系和嵌入文件；逐字保留文字与备注；同步画布类型和 `app.xml` 元数据。
- **异常与可核验性**：指定版式缺失时回退结构最匹配版式但标记 `partial` 并说明页码；PDF 导出前做 OPC 包体检与自动修复（`[Content_Types].xml` 损坏是 LibreOffice 拒绝加载的根因），LibreOffice 三级参数回退重试，命令/退出码/stdout/stderr 尾部完整写入 `result.json` 的 `export_log`；渲染器不可用时每页 `rendered_text=not_applicable` 而非记失败，全局仅记录一次 `renderer_unavailable:`；导出失败仍保留可编辑 PPTX 和 `result.json`；PowerPoint 优先使用 `ExportAsFixedFormat` 嵌入字体子集（失败回退 `SaveAs`），核验内容含页数、版式、文字、备注、关系、占位符继承、裁切、媒体字节、PDF 文本/预览、字体嵌入、元数据与时长；每页写来源、秒数、改动、检查与限制。
- **适用边界**：适用于按原页序迁移到真实 PPTX 模板。不适用于从零写新演讲、改写科学结论、把位图反推为数据、复杂动画/跨页交互重建。仅依赖 Python 3.10+ 与 `lxml`；PDF 导出需 LibreOffice 或 Windows PowerPoint，PDF 核验使用 PyMuPDF 或 Poppler 工具。

## 好效果

在干净 Linux 沙箱（LibreOffice 24.2.7.2 + Poppler）用合成输入完成了端到端自测，而非只做静态检查：

- 英文标准场景：4 页 4:3 合成稿（显式字号/粗体/红字/占位符几何/带裁切 PNG/逐页备注）迁入 16:9 双版式模板（含示例页）。单命令退出码 0、`status=success`；LibreOffice 真实导出 4 页可检索 PDF + 4 张 PNG；模板母版/版式/主题/备注母版字节一致、示例页未泄漏、12 条必须文本与 4 条备注零丢失、媒体字节与 `srcRect` 一致、直接视觉覆盖清零、`app.xml` 同步；同输入复跑 PPTX 字节 SHA-256 完全一致。
- 中文变体场景：中文键名 `case.json`（案例ID/任务/输入文件/评标）+ 中文文件名（起始演示稿.pptx/目标模板.pptx/工单.json/论文.pdf）+ 中文工单键（页/版式/秒数）+ `成功状态值="completed_ok"`，零手写 `--plan` 单命令跑通：按工单应用 开场/正文/正文/正文/附录 版式（非结构回退），`SnO₂/±/°/σ/η/J–V/表 B1` 逐字保留，LibreOffice 真实导出 5 页 PDF + 5 张 PNG，`status=completed_ok`（退出码 0）。
- 对抗场景：缺 `lxml` → 退出码 2、`status=failed`、结构化 `result.json` 含安装命令、无 traceback；截断损坏 PPTX / 缺必需输入文件 / 空 `case.json` → 退出码 2、`status=failed`、`editable_source=null`、仍写出含 `case_id` 与原因的 `result.json`；不存在的版式名 → 结构回退 + 该页 layout 检查失败 + `status=partial`（退出码 3）并指明页码与回退版式；覆盖 `PATH` 模拟无 `soffice` → 保留可编辑 PPTX、`export_artifact=null`、`export_log` 留痕、每页 `rendered_text=not_applicable`、`status=partial`，不伪造 PDF。

局限：未在正式三个固定案例上运行，未做基础 Agent 同输入对照；多母版同名布局、复杂动画/组合图表、跨机器字体替换及大规模模板压力未覆盖；自动文本匹配仅在证据明确时给出 PDF 页码，否则保守标为文档级并列入限制。
