---
name: editable-template-transfer
description: Transfer an existing research PPTX onto a real target PPTX template with inherited master/layout/theme, editable objects, verbatim notes, a real PDF, and page-level result.json. Use for template adaptation or re-templating tasks that provide a starting deck, target template, workorder or paper material. Do not use to draft a new talk from scratch or rewrite scientific claims.
---

# 学术演示稿模板迁移

将已有 `starting-deck.pptx` 整册迁入真实 `target-template.pptx`：使用目标母版、版式、占位符与主题，保留可编辑对象、可见文字、原备注和来源定位，导出真实 PDF 并生成 `result.json`。不负责补写科学结论或把位图反推成数据。

## 最短路径

先读 `/input/case.json`、工单和实际文件，只写输出目录。默认不需要手写 `plan.json`：脚本会自动寻找工单、解析指定版式名、总时长和素材路径，先把 `result.json` 写入输出目录，再保存可编辑 `presentation.pptx`，随后导出并核验 PDF。

```sh
python -B /skills/weekly-skill/scripts/verify.py --case /input/case.json --out /app/output
```

可选参数：`--plan plan.json`（显式逐页版式、秒数、来源）、`--workorder file.json`、`--source deck.pptx`、`--template template.pptx`。工单中的页序、版式名、时长、状态措辞和素材引用优先；缺省时按源稿页数与占位符结构匹配，并在报告中记录。

示例（示意输入与输出，不是正式案例结果）：

```json
{
  "starting_deck": "artifacts/starting-deck.pptx",
  "target_template": "artifacts/target-template.pptx",
  "slide_count": 2,
  "total_seconds": 70,
  "pages": [
    {"layout": "Opening", "seconds": 20, "sources": ["artifacts/paper.pdf#p.1"]},
    {"layout": "Findings", "seconds": 50, "sources": ["artifacts/paper.pdf#p.3 Fig.2"]}
  ]
}
```

```text
/app/output/presentation.pptx   可编辑演示稿（适配后立即写入）
/app/output/presentation.pdf    真实导出（无转换器时不伪造）
/app/output/page-001.png ...    逐页预览
/app/output/plan.json           实际采用的逐页计划
/app/output/result.json         结构化结果（预先写入、分阶段更新）
```

`result.json` 按案例的 `output_contract` 保留字段，含 `case_id`、`status`、`editable_source`、`export_artifact`、`content_map`、`compliance_checks`、`exceptions`，并补充 `limitations`、`hashes`、`plan`、`inputs`。工单要求完成状态为 `success`（或其他明示值）时使用该值；任何检查失败均为 `partial`，仍保留已生成的 PPTX/PDF 与具体原因。`content_map` 每页记录 `sources`、`seconds`、`changes`、`checks` 和 `limitations`。

## 关键规则

1. **模板继承**：以目标模板包为底，逐字节保留母版、版式和主题；保留目标画布尺寸并同步 `presentation.xml` 的 `sldSz type` 与 `docProps/app.xml` 的 `Slides`、`Notes`、`PresentationFormat`。不把目标模板原有示例页带入结果。
2. **占位符**：将源占位符映射到目标版式中匹配的占位符（标题/居中标题、正文/图片/表格/图表/通用内容兼容），保留 `<p:ph>`，删除显式几何与直接字号、粗体、字体、颜色、填充和段落视觉覆盖，使布局/母版样式生效。目标缺槽位时降级为自由对象，按源有效版式几何映射并记录 `demoted`，不静默丢字。
3. **自由对象与媒体**：按 `min(sx,sy)` 等比缩放并在目标画布居中，不新增裁切、拉伸或整页栅格化；递归复制图片、图表、嵌入表等关系并重映射 rId；核对源/目标图片字节和裁切属性一致。源页背景、颜色映射覆盖、动画/切换与模板冲突时移除并写入限制记录。
4. **文字与备注**：逐字保留可见文本和演讲者备注；只清理直接视觉格式，不改写事实、数字、单位或范围。源备注逐页迁入。
5. **版式与失败处理**：显式版式名按工单解析；不存在时回退到结构最匹配版式，但该页检查记为失败、`status=partial`，并在 `exceptions` 指明页码和回退版式。缺工单/文件、坏 PPTX、缺 PDF 转换器等均写入 `exceptions`，已落盘可编辑文件不删除。
6. **来源定位**：每页至少有起始稿页定位；若发现论文/报告 PDF，用页文本与幻灯片文字保守匹配明确页码，不确定时仅标到文档级并写明限制，禁止臆造页码。需要精确页码时用 `--plan` 提供。
7. **导出与复核**：按本机 LibreOffice → Windows PowerPoint COM 顺序导出真实 PDF；PowerPoint 优先 `ExportAsFixedFormat` 嵌入字体，失败回退 `SaveAs`。优先用 PyMuPDF，缺失时回退 `pdfinfo`/`pdftotext`/`pdftoppm` 读取页数、逐页文字并生成 PNG。检查页数、版式、备注、文字、关系完整性、占位符继承、无裁切、媒体字节、PDF 文本/预览/字体嵌入、`app.xml` 元数据与时长之和。`checks` 全真且无异常才为成功。

## 依赖与运行环境

运行前先读取 `environment/resources.yaml`，确认本机实际可用的转换器、PDF 工具与字体；不要按假设调用不存在的程序。

| 依赖 | 要求 | 缺失时的行为 |
|-|-|-|
| Python | 3.10+ | 无法运行，属致命输入/环境错误（退出码 2）。 |
| `lxml` | 必需，`pip install "lxml>=5,<7"` | 入口预检生效：不吐 raw traceback，先写出结构化 `result.json`（`status="failed"`，`exceptions` 给出该安装命令），再以非零码退出。 |
| PDF 导出 | 优先隔离 profile 的 LibreOffice (`soffice`)；Windows 上可用 PowerPoint (`ExportAsFixedFormat`，失败回退 `SaveAs`) | 两者皆无时保留可编辑 PPTX，`export_artifact=null`，`status=partial`，绝不伪造 PDF。 |
| PDF 核验 | 优先 PyMuPDF；缺失自动回退 Poppler (`pdfinfo`/`pdftotext`/`pdftoppm`) | 两者全缺时跳过渲染核验、保留可编辑 PPTX 并诚实标 `partial`。 |

Linux/macOS 上即使存在 `pwsh`/`powershell`，也不会尝试 PowerPoint COM（仅 Windows 可用）。

## 退出码语义

| 退出码 | `status` | 含义 |
|-|-|-|
| `0` | `success`（或工单明示值） | 全部合规检查通过。 |
| `3` | `partial` | 已产出可编辑中间件，但存在明确异常或缺失项，例如目标版式不存在、无 PDF 渲染器、字体未嵌入；可编辑文件保留。 |
| `2` | `failed` | 致命输入或环境错误，例如缺 `lxml`、坏 PPTX、缺少必要输入文件。 |

## 示意输出（非正式案例结果）

以下片段仅用于说明 `result.json` 的字段形状，**不是**任何正式案例的结果：

```json
{
  "case_id": "example-not-a-real-case",
  "status": "partial",
  "editable_source": "presentation.pptx",
  "export_artifact": "presentation.pdf",
  "required_status": "success",
  "required_status_source": "workorder.completion_status",
  "dependency_check": {"lxml": "6.2.1", "required": "lxml>=5,<7", "libxml2": "2.13.4"},
  "content_map": [
    {"page": 1, "layout": "Opening", "sources": ["artifacts/starting-deck.pptx#slide=1"],
     "seconds": 20, "checks": {"layout": true, "notes": true},
     "limitations": ["示意数据，非真实案例。"]}
  ],
  "compliance_checks": {"page_count": true, "canvas": true, "template_parts": true},
  "exceptions": ["示例：第 2 页请求版式缺失，已回退并标 partial。"],
  "limitations": ["示意输出，用于说明字段结构。"]
}
```

仅处理可信、无宏标准 PPTX。逐页查看 PNG 与 PDF，人工复核长标题、溢出、图例与字体的最终可读性；自动检查不能替代科学内容审阅。
