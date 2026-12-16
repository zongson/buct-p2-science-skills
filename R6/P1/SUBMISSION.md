# paper-to-editable-academic-deck

输入论文 PDF、固定目标 PPTX 模板与工单，输出可编辑学术汇报、真实渲染 PDF/PNG 与逐页证据映射。`skill/` 内仅 UTF-8 文本（`SKILL.md`、`SUBMISSION.md`、`GITHUB_URL.txt`、五个脚本）。

## 好任务

论文是连续叙述，学术汇报是离散页级表达。常见失败不是“没有 PPT”，而是页面看起来像汇报却进不了科研流程：主张无法回溯到具体页和原句、表格配对错位、备注复述页面、数字被改写或显著性被凭空添加、模板被覆盖、导出后字体丢失、交付 JSON 缺契约字段。本题把“论文证据 → 可讲页面 → 模板约束 → 真实导出 → 逐页核验”做成可复用链路。

## 好作品

### 入口

```
python scripts/paper_ppt.py --pdf PAPER.pdf --template T.pptx \
     --workorder W.json --outdir OUT --case-id ID [--workdir WORK] [--plan plan.json]
python scripts/render.py --pptx OUT/presentation.pptx --outdir OUT --png-dir OUT/png
python scripts/deck_to_json.py OUT/presentation.pptx --result OUT/result.json
```

`--template` 可省略（读工单 `target_template`，按工单目录解析）。复杂论文先 `paper_ppt.py inspect --pdf P --out idx.json`（每页文本/表格/行与图片 bbox 坐标），再用 `--plan plan.json` 精准注入逐页 title/bullets/多列表格/`figure_crop`（PyMuPDF 真实裁图）/notes/seconds/sources——两种模式都过同一套核验。依赖 Python 3.10+ 与 pymupdf、python-pptx、Pillow、lxml；渲染需 LibreOffice `soffice`。缺依赖时输出含安装指令的 `result.json`（`status=failed`），不抛裸异常。

### 关键保证

1. **章节先行、单位收紧**：`1 Introduction`/`1. Introduction`/`一、方法`/`Abstract` 等标题先于数值行判定；`VALUE_TOKEN_RE` 的单位改为真实科学单位集合（mg、mL、V、Hz、%、°C、mol/L 等），普通英文长词绝不会被当作单位，无句点编号章节不再丢失。
2. **表格引文逐字闭环**：表格 claim 的 `quote` 就是原页逐字存在的题注原文；每个数据单元格的真实性由 `rows_verified` 逐格复算；紧跟题注的表头行（如 `Run`/`Removal`）识别为列标题，不再误报 `TABLE_PAIR_FAILED`，也不再用“题注+行数据”的合成串自我触发 `QUOTE_NOT_ON_CITED_PAGE`。
3. **重复角色去重分配**：`role_order` 含两个 `result` 时，第 1 个分配结果表，第 2 个优先分配尚未使用的实验图（或下一条结果主张/下一张表）；裁剪超页数时 figure 页最后才被裁；非空内容页秒数下限 10 s，整数总和严格等于 `total_seconds`。
4. **模板部件子集校验**：只比对模板既有 master/layout/theme 部件字节；python-pptx 为备注母版新增的 `theme2.xml` 归入 `template_added_parts`，干净运行不再被降级 `partial`。
5. **回退透明**：PyMuPDF `find_tables()` 后端异常回退 pair_rows 时，stderr 噪音被静默，但回退事件如实记入 `result.json` 的 `notices` 与 `table_pairing_diagnostics`（`TABLE_GRID_BACKEND_FALLBACK`）；`inspect` 输出附带每文本块/图片区域的 bbox 坐标。
6. **`output_contract` / `success_status` 全适配**：契约字段名与文件名（含 `{"type":"path","value":...}` 形态）回填 result.json 顶层键与产物文件名；完成词支持 `success_status`/`completion_status`/`status_on_completion`/`status X on completion`。
7. **双语备注**：`language=zh` 时备注为 `讲解（N 秒）：…｜来源：第 N 页` 中文框架。

### 输出

| 文件 | 内容 |
|-|-|
| `OUT/presentation.pptx`（或契约名） | 模板自有版式/占位符构建，原生 `a:tbl` 表格，逐页讲稿备注 |
| `OUT/presentation.pdf` + `OUT/png/` | LibreOffice 导出，逐页 PNG，字体嵌入回读 |
| `OUT/result.json` | 契约字段 + `content_map`（逐页 sources/quote/rows/checks/preview）、`notices`、`table_pairing_diagnostics`、模板/源 PDF sha256 |

### 条件与限制

文本层 PDF、题注独立成行；双栏/合并表格用 `--plan`；扫描页标记 `PDF_PAGE_EMPTY`；源文未说明不添加显著性/因果；引文页级命中只证明存在于该页。渲染依赖 LibreOffice 与模板字体，嵌入状态如实报告不修复。

## 好效果（本地回归，非平台评分）

Linux 隔离目录全量回归通过：场景 A（英文 ZnO 论文，`1 Introduction`/`2 Methods`/`3 Results`/`4 Limitations` 无句点编号章节全部识别，`Run 1..Run 8` 8/8 逐字命中、表头 `Run / Removal`、题注原文作 quote，第 3 页 Table 1、第 4 页 Figure 1 不再重复，秒数 72/72/64/32/60 总和恰 300 s，LibreOffice 5 页 PDF/PNG、字体全嵌入，`status=success`、`exceptions=[]`、exit 0）；场景 B1（中文论文、`样品 S1..S8` 8/8 命中、别扭版式重命名模板、`language=zh` 中文备注、契约文件名 `汇报幻灯片.pptx/汇报.pdf` 与键名回填、`success_status=done` → `status=done`）；场景 B2（`inspect` 输出行/图 bbox + `--plan` 真实裁图 + 多列表格，全部检查通过）；场景 C（缺依赖/损坏/空/加密 PDF/坏 JSON/缺模板/无 soffice/缺 pptx 共 8 个子场景全部诚实 `failed`/`partial`/`render_unavailable` 且 exit 非零）；独立金标准复算（不经 skill 代码直接用 PyMuPDF 重读源 PDF）8/8 数值与 4 条引文逐字命中；跨次运行 content_map/exceptions/compliance_checks 与全部 XML 部件逐字节一致；只读 `skill/` SHA-256 零变化、零 `__pycache__`。未做平台固定案例正式运行与基础 Agent 对照，不报告平台分数。
