---
name: traceable-scientific-figures
description: Build auditable grouped comparisons, grouped scatter/line panels and ordered numeric trends from CSV or read-only SQLite. Save publication-sized PNG, vector PDF, captions, point coordinates, group statistics, QA, independent audit and a runnable replay.
---

# 从数据到可复核图件

先读 `task.md`、`case.json` 和实际表头，把输入列名、单位、误差定义、图型、尺寸与导出要求写进 `plan.json`。**不要修改 Skill 目录内的任何文件**；所有案例差异都通过 `plan.json` 或命令行完成，产物只写到 `--out`。脚本自带头文件探测、字体选择与坐标轴刻度。

## 依赖与前置检查

第一步读取案例自带的 `environment/resources.yaml`，确认实际可用的库与字体，再决定本次运行能达到的状态（不要凭假设跳过这一步）。

| 层级 | 依赖 | 用途 | 缺失时的行为 |
|---|---|---|---|
| **必需** | `matplotlib>=3.5` | 出图与导出 PNG/PDF | 无法出图：`status=failed`，`result.json` 仍写出真实 `case_id` 与 `output_contract_check`，并附安装提示 |
| 可选 | `Pillow` | PNG 宽高与 dpi 核验 | 该项检查降级，`status=partial` 并写入 `limitations` |
| 可选 | `PyMuPDF` | PDF 矢量坐标回读 | 回读跳过，`status=partial`，不伪造回读结果 |
| 可选 | CJK 字体（如 Noto Sans CJK SC） | 中文标签渲染 | ASCII 标签仍可出图；中文标签缺字体时写入 `limitations` |

安装必需依赖：`pip install "matplotlib>=3.5"`（可选：`pip install Pillow PyMuPDF`）。

Harbor 运行时路径示例：脚本位于 `/skills/weekly-skill/scripts/make_figure.py`，案例契约是 `/input/case.json`，产物写入 `/app/output`：

```sh
python -B /skills/weekly-skill/scripts/make_figure.py --input <INPUT_CSV_OR_SQLITE> \
    --plan <WORK>/plan.json --contract /input/case.json --out /app/output
```

## 最短成功路径

```sh
python -B <SKILL_DIR>/scripts/make_figure.py --input <INPUT_CSV_OR_SQLITE> \
    --plan <WORK>/plan.json --contract <INPUT>/case.json --out <OUTPUT>
```

1. 复制下方最小 `plan.json`，只改实际列名、标签、顺序、误差、尺寸与单位换算。
2. 运行一次；读取 `result.json`（`status=ok`，查看 `limitations`、`audit_ok` 与 `output_contract_check`），确认 PNG/PDF 非空且可读。
3. 需要回放时：`python -B <OUTPUT>/plot.py --input <INPUT> --out <FRESH_DIR>`。不要二次修补图件或手改脚本；发现问题改回 `plan.json` 重跑。
4. 需要单独复查时：`python -B <SKILL_DIR>/scripts/audit.py --input <INPUT> --out <OUTPUT> --write`；分组比较与散点/趋势面板均支持，退出码 0 表示全部一致。

## 最小示例（示意）

`example.csv`：

```csv
id,group,value
s1,A,2
s2,A,4
s3,B,6
s4,B,8
```

`plan.json`：

```json
{"group":"group","value":"value","unit":"mg","id":"id","error":"sd","width_mm":150,"height_mm":95,"dpi":300}
```

运行后 A、B 各 2 个观测，均值 3 和 7 mg，样本标准差均为 √2 mg。默认产出 `figure.png`、`figure.pdf`、`caption.md`、`marks.csv`、`cleaned.csv`、`plot.py`、`export.json`、`result.json`、`audit.json`、`recipe.json`、`case-lock.json`、`replay/`、`qa.json`。

## plan.json 字段（工单到参数）

| 工单表述 | plan 字段 / 值 |
|---|---|
| 分组列、数值列、样本编号列 | `"group"`、`"value"`、`"id"`（列名取自真实表头） |
| 组顺序 / 图型 | `"group_order": ["...", "..."]`；`"kind": "group"`（默认）、`"scatter"` 或 `"line"` |
| 误差线含义 | `"error": "sd"`（样本标准差，ddof=1）、`"sem"`（SD/√n）或 `"none"`；n<2 不画误差线 |
| 尺寸、分辨率、标题、轴标签 | `"width_mm"`、`"height_mm"`、`"dpi"`、`"title"`、`"x_label"`、`"y_label"` |
| 全局比例换算 / 目标单位 | `"scale": 1000, "unit": "ms"`（也可写 `"scale_unit"`） |
| 每行按单位列换算（如单位列写 s/ms） | `"unit_column": "<单位列名>", "unit_factors": {"s": 1000, "ms": 1}, "unit": "ms"`；未知单位行不画并记入 limitations |
| 每有效点一行并重复组统计 | `"marks_schema": {"layout":"points","id":"<编号列>","group":"<分组列>","value":"<数值列标题>","stats":["n","mean","sem"]}` |
| 字体与纵轴刻度 | 可选 `"font": "DejaVu Sans"`、`"y_ticks": [0, 10, 20]`；ASCII 标签默认用 DejaVu Sans，仅 CJK 标签才选 CJK 字体 |
| 输出文件名 | 由 `case.json` 的 `output_contract` 自动覆盖；也可在 plan 的 `"outputs"` 覆盖根目录文件名 |

## 清洗与统计口径

- 分组模式整行去重：按空白、数值（归一至 1e-12）和大小写规范化后完全相同的行只保留首次，记 `duplicates_removed`；`export.json`/`result.json` 根字段 `duplicates` 为去掉数量。
- 缺失/非数值：空白、`NA`、`N/A`、`NaN`、`null`、`none`、`missing`、`.` 不绘图，去重后计数写入 `export.json` 根字段 `missing`。不做插补。
- 单位：`unit_column` 的每一行按 `unit_factors` 乘到目标单位；`scale` 再作全局倍数。`marks.csv`、`cleaned.csv`、图与 `result.json` 都使用同一换算结果。
- `cleaning.n_plotted` 严格等于最终落图有效行数：`n_plotted == cleaned.csv 数据行数 == marks.csv 逐点行数 == 各组 n 之和`（已扣除整行重复、缺失/非数值与未知单位行）；`audit.py` 用独立复算校验这一等式。
- 统计：均值、样本 SD（n-1）、SEM=SD/√n；单例组不给误差线。`marks_schema.layout=points` 时逐点核对每行数值与每一行重复的 n/mean/sd/sem/err（`err` 按 `error` 定义，不固定为 SEM），未写的 id/group/value/stats 由 plan 解析并写回 `settings`；`layout=manifest` 时写图上元素清单（`group,kind,x,y,unit`），独立审计逐行核对点 x/y、均值与误差端点。
- 散点 / 趋势面板（`kind=scatter|line`）：无效 x 或空系列行记入 `cleaning.excluded` 并写入 `dropped`；缺失或非数值响应记入 `cleaning.missing_response` 并写入 `missing`；**精确重复观测保留**，因此 `duplicates`（移除数）为 0。图上数据点 x/y 直接取源值，轴标签为 `列名 (单位)`；面板输出同样写 `audit.json`、`qa.axes`（轴限与画布几何）和 PDF 标记坐标回读。

## 验证与边界

- `export.json`（即 `qa`）包含 `duplicates`、`missing`、`n_plotted`、PNG 宽高/dpi、PDF 尺寸/字体嵌入/纯矢量/文本、marks 复算、标记是否在坐标轴内、PDF 向量回读、灰度亮度、几何与脚本哈希；`audit.json` 由独立脚本从原表重算（数据/统计复算纯标准库，PNG 核验使用 Pillow，PDF 回读可选 PyMuPDF）并核对 clean/marks/PNG/PDF/标签/单位与可移植路径。
- 点坐标约定：第 i 组中心为 `i+1`，组内第 j 个点横坐标为 `i+1 + (-1 if j 为偶数 else +1) * (0.145 + 0.17*(j//2)/max(1,(n-1)//2))`，纵坐标就是换算后的观测值（无纵向抖动）；均值菱形与误差棒位于组中心。
- 状态：`ok` 完成；`partial` 缺 PDF 后端/字体回读或契约字段未满足；`failed` 运行或独立审计失败；`needs_input` 列名缺失并写出模板。`limitations` 始终为数组，记录清洗、单位、字体或检查限制。
- `needs_input`（缺列）：`result.json` 写出 `case_id`、`status="needs_input"`、`limitations`（说明缺哪些列并指出模板路径）、`plan_file`、`sources`，以及 `figure/vector/caption/marks/script/qa` 全为 `null`（不伪造图件）；同时写出 `plan.template.json`，其字段为 `_comment`、`case_id`、`input`、`group`、`value`、`id`、`unit`、`error`、`x_label`、`y_label`、`include_significance`、`width_mm`、`height_mm`、`dpi`、`_headers`（真实表头）。填好列名后重跑即可。
- 失败路径（异常，如缺 `matplotlib`）：`case_id` 按 `--case-id` > `case.json["case_id"]` > `plan.json["case_id"]` > 输入文件名的优先级解析，绝不退化为输入文件名；`result.json` 同时写出 `output_contract_check`（`ok: false` 与缺失字段）与清晰的安装提示，退出码为 2。
- SQLite：以 `mode=ro` 加 `PRAGMA query_only=ON` 打开，不修改输入；多表时 `"table"` 必填；优先使用未与声明列冲突的 `rowid/_rowid_/oid` 并按它稳定排序。视图或无 rowid 的 `WITHOUT ROWID` 表会返回清晰失败记录，不伪造行定位。`"where"` 仅接受等值条件字典。CSV 首行为表头；列名不可重复。
- 未实现统计显著性推断、任意嵌套契约、色盲模拟或期刊自动认证。若工单要求，写入 limitations，不伪造星号或结论。图层遮挡、排版与科学解释仍需人工查看成品；精确重复的散点会重叠在同一位置，需在正文/图注说明或在后续版本中分面展示。

## 多面板 / 趋势

`"kind": "scatter"|"line"`，`"x": "<横轴列>"`，`"values": ["<响应列>", ...]`（1–4 个），可选 `"series"`、`"units": {"<列>": "<单位>"}`、`"title"`、`"font"`；每面板至少 55 mm 高，`width_mm >= 85`。`line` 遇同系列重复 x、缺 x 或缺系列值会拒绝；`scatter` 允许同 x 多观测。`marks.csv` 按源行记录 `panel,series,source_loc,raw_x,raw_y,x,y,unit`（保留原表头）；`definitions.axes` 与 `qa.axes` 记录每面板轴标签、单位、轴限及画布几何。缺 y 断线，不推断趋势或因果；系列上限为 7，超过时要求分面。
