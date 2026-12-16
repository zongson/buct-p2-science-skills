---
name: traceable-scientific-figures
description: Build auditable scientific figures from CSV or read-only SQLite - grouped mean with SD/SEM and raw points, box plots, histograms, Pearson correlation heatmaps and scatter/line panels. Publishes 300 dpi PNG, vector PDF, captions, per-point marks, group statistics, QA, an independent audit and a byte-identical replay.
---

# 从数据到可复核图件

先读 `task.md`、`case.json` 与实际表头，把图型、列名、单位、误差定义、尺寸写进 `plan.json`；
**不要修改 Skill 目录内任何文件**，案例差异只通过 `plan.json`/命令行完成，产物只写 `--out`。
先读 `environment/resources.yaml` 确认可用库与字体。安装：`pip install "matplotlib>=3.5"`
（可选 `Pillow`/`PyMuPDF`，缺失时对应检查诚实降级为 partial）。

依赖：`matplotlib>=3.5` 必需（缺失时 `status=failed`，`result.json` 仍写真实 `case_id`、
`output_contract_check` 与安装提示）；`Pillow`/`PyMuPDF`/CJK 字体可选（对应检查降级为
`partial` 并写入 `limitations`，ASCII 标签不受影响）。

## 图表选型决策表

| 分析目的 | 推荐 `kind` | 说明 |
|---|---|---|
| 分组均值比较 + 误差线 + 原始点 | `group` | 均值菱形、SD/SEM 误差棒、逐点散点与逐点 marks |
| 分组分布（中位数/IQR/全距） | `box` | 箱线 + 原始散点，marks 记每组 n/min/q1/median/q3/max/iqr |
| 单变量分布 | `hist` | 分箱边界与计数全部落盘，无 KDE/密度臆造 |
| 多变量线性相关 | `heatmap` | 逐格标注 Pearson r 与有效 n，色标固定 [-1, 1] |
| 连续 x–y 关系 | `scatter` / `line` | 面板式；`line` 系列内 x 不可重复，缺 y 断线 |

不提供饼图（无序分类比较）与并列柱（时间序列）等不匹配图型；工单要求时写入 limitations。

## 调用

```sh
python -B <SKILL_DIR>/scripts/make_figure.py --input <INPUT_CSV_OR_SQLITE> \
    --plan <WORK>/plan.json --contract /input/case.json --out /app/output
```

1. 复制最小 `plan.json`，改实际列名、图型、标签、误差、尺寸与单位换算后运行，
   读 `result.json`（`status`、`limitations`、`audit_ok`、`output_contract_check`）。
2. 可选预检：加 `--dry-run` 只做数据加载、清洗、统计与契约字段名校验（不出图、
   不产出图件，`result.json` 标 `dry_run: true`），确认 plan 正确后去掉该参数正式出图。
3. 回放：`python -B <OUTPUT>/plot.py --input <INPUT> --out <FRESH_DIR>`，PNG/PDF/marks/
   cleaned/caption 逐字节一致（导出固定 PDF 元数据，无时间戳差异）；不要二次修补图件。
   单独复查：`python -B <SKILL_DIR>/scripts/audit.py --input <INPUT> --out <OUTPUT> --write`。

退出码：`0` = `ok`/`partial`；`2` = `failed`；`3` = `needs_input`（已写
`plan.template.json`，补齐列名后重跑）。自动化调用方按退出码即可区分三种结局。

## 最小示例（示意）

`example.csv`：`id,group,value` + 4 行（s1,A,2 / s2,A,4 / s3,B,6 / s4,B，8）。示意输出非正式案例结果。

```json
{"kind":"group","group":"group","value":"value","unit":"mg","id":"id","error":"sd",
 "width_mm":150,"height_mm":95,"dpi":300}
```

运行后 A、B 各 2 个观测，均值 3 和 7 mg。默认产出 `figure.png`/`.pdf`、`caption.md`、`marks.csv`、`cleaned.csv`、`plot.py`、`export.json`、`result.json`、`audit.json` 与 `_meta/`。

## plan.json 字段（工单到参数）

| 工单表述 | plan 字段 / 值 |
|---|---|
| 图型 | `"kind"`：`group`（默认）/`box`/`hist`/`heatmap`/`scatter`/`line` |
| 分组/数值/编号列 | `"group"`、`"value"`、`"id"`（取自真实表头） |
| 组顺序 / 误差线 | `"group_order": [...]`；`"error": "sd"`（ddof=1）/`"sem"`/`"none"`；n<2 不画 |
| 直方图分箱 | `"bins": 10`（默认）或显式 `"bin_edges": [lo,...,hi]`（严格递增） |
| 热图变量 | `"columns": ["a","b"]`（≥2 列；缺省自动选全数值列） |
| 尺寸、分辨率、标题、轴标签 | `"width_mm"`、`"height_mm"`、`"dpi"`、`"title"`、`"x_label"`、`"y_label"` |
| 全局换算 / 目标单位 | `"scale": 1000, "unit": "ms"`（也可 `"scale_unit"`） |
| 每行按单位列换算 | `"unit_column": "<列>", "unit_factors": {"s":1000,"ms":1}, "unit":"ms"`；未知单位行不画并记 limitations |
| 逐点 marks（仅 group） | `"marks_schema": {"layout":"points","id":"<列>","stats":["n","mean","sem"]}` |
| 输出文件名 | `"outputs": {"figure":"fig1.png"}`——**允许部分覆盖**，未写的键沿用默认名，合并后才校验 |
| 契约非路径字段回填 | `"contract_values": {"<契约键>": "<值>"}`，显式覆写任意非 path 契约字段 |

## output_contract 规则

- 六个输出角色 `figure/vector/caption/marks/script/qa` 的文件名可由契约 path 值或
  `plan.outputs` 覆盖；`qa=qa.json`、`marks=cleaned.csv` 等**完全允许**：内部元数据自动
  移入 `_meta/`，不再报 `unsafe output name`。仍禁止 `result.json`、`plan.json`、
  `plan.template.json`、`_meta`、路径分隔符、`..`、绝对路径与错误扩展名。
- 非路径字段（`string/number/boolean/integer/array/object` 或 `ok_state`/`success_status`/
  `completion_status`）：有固定 `value` 或 `allowed`/`enum` 时按规则回填（运行状态在集合内
  时优先），状态键缺省回填运行状态；`plan.contract_values` 可显式覆写。
- 未知键名（含中文契约键）的 path 字段：同名根文件已产出则直接别名，否则按扩展名镜像复制后别名。

## 清洗与统计口径

- 输入文本表自动探测分隔符（TSV `\\t`、分号 `;`、逗号 `,`、竖线 `|`，按首行频次与
  优先级判定），兼容 UTF-8/UTF-16/UTF-32 BOM 与 GB18030 编码；十进制逗号数值照常解析。
  SQLite 输入按后缀 `.db/.sqlite/.sqlite3` 识别并以只读模式打开。

- `group`/`box`/`hist` 整行去重（空白/数值归一/大小写规范化后相同只留首行）；`heatmap`
  不去行，缺失只降低逐对 n。缺失/非数值（`NA`/`NaN`/`null`/`.` 等）不绘图并逐行计数留痕。
- 统计：均值、样本 SD（ddof=1）、SEM=SD/√n；分位数线性插值（type 7）；直方图按
  `[left, right)` 计数（末箱含右端点）；Pearson r 逐对完整行计算。
- 口径等式 `n_plotted == cleaned.csv 行数 == marks 逐点行数 == 各组 n 之和`（heatmap 例外）。
- `audit.py` 用独立代码从原始输入复算全部数字与坐标。

## 状态、失败与边界

- 状态：`ok`；`partial` 缺可选检查或契约字段未满足；`failed` 运行/审计失败；`needs_input` 缺列。
- `needs_input`：退出码 `3`；`result.json` 含 `case_id`、`limitations`、
  `output_contract_check`、`plan_file`，六产物字段全 `null` 不伪造；同时写
  `plan.template.json`（含真实表头）。失败路径（缺 `matplotlib`、空/损坏文件、
  坏 JSON）：`case_id` 按
  `--case-id` > `case.json` > `plan.json` > 输入文件名解析，退出码 2，含契约检查与提示。
- SQLite：`mode=ro` + `query_only`；多表必填 `table`；rowid 稳定排序保留来源定位；视图/
  WITHOUT ROWID 明确失败；`"where"` 仅等值字典；CSV 列名不可重复。
- 未实现显著性推断、色觉模拟、期刊自动认证；`unit_column`/`scale` 不作用于 heatmap、
  `unit_column` 不作用于 hist，均如实写入 limitations，不伪造星号或结论。
- 图例为紧凑语义图例（`observation / mean / ±1 SD|SEM`），每组 `n` 标在 x 轴组标签下方
  与 `caption.md`；图例三阶自适应（右侧 8.5pt → 7pt → 坐标轴下方水平排列并预留边距），
  长中文组名在默认 `150×95 mm` 画布上绝不失败，退避记入 `qa.json` 与 `limitations`。
- 热图变量超过 6×6 时逐格仅标注 `r`（6pt），完整 `(r, n)` 保留在 `marks.csv`，
  并记入 limitations。

## 多面板（scatter / line）

`"x": "<横轴列>"`，`"values": ["<响应列>", ...]`（1–4 个），可选 `"series"`/`"units"`/
`"title"`；每面板 ≥55 mm、`width_mm >= 85`。`marks.csv` 按源行记录
`panel,series,source_loc,raw_x,raw_y,x,y,unit`；同 x 多观测仅 scatter 允许；系列上限 7。
