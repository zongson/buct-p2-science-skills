# D3 · 可回放科研图件 —— 提交说明

作品目录：`skill/`。入口 `SKILL.md`，脚本入口 `scripts/make_figure.py`，独立审计
`scripts/audit.py`，面板支持 `scripts/panels.py` 与 `scripts/figlib/`（Python 3.9+；
**必需依赖** `matplotlib>=3.5`；**可选依赖** `Pillow`、`PyMuPDF`，缺失时对应检查诚实降级）。
清洗、统计与独立审计核心仅用标准库；所有脚本顶部 `sys.dont_write_bytecode = True`，
运行不污染只读 Skill 目录。

## 好任务

科研图件需要把源数据到成图的每一步留下可核对依据：逐行清洗、单位换算、逐点来源、
分组统计量、误差定义、轴标签与单位、300 dpi 导出以及陌生目录中的逐字节重跑。高频失分
集中在：契约要求的输出名与工具自身固定产物名冲突导致整跑失败；非路径契约字段永远无法
满足；部分覆盖输出名即报错；图表选型与数据结构不匹配；散点/分布/相关性图只有冒烟测试
而无独立坐标核验。

## 好作品

```sh
python -B <SKILL_DIR>/scripts/make_figure.py --input <INPUT_CSV_OR_SQLITE> \
    --plan <WORK>/plan.json --contract <INPUT>/case.json --out <OUTPUT>
```

`plan.json` 写真实列名、`kind`（`group`/`box`/`hist`/`heatmap`/`scatter`/`line`，选型表见
`SKILL.md`）、`error`、尺寸 `dpi`、单位/换算、`outputs`（允许部分覆盖）与
`contract_values`（回填非路径契约字段）。案例差异只走 `plan.json` 或命令行。

关键流程：CSV/只读 SQLite 读取（`mode=ro` + `query_only`，rowid 稳定定位）→ 清洗（整行
去重、缺失/非数值/未知单位逐行留痕）→ 统计（均值、ddof=1 SD、SEM、type-7 分位数、分箱
计数、逐对 Pearson r）→ 渲染（300 dpi PNG + 纯矢量 PDF，字体嵌入，CJK 字体自动选择）→
`marks.csv` 逐点/逐组/逐格落盘 → `caption.md`（组序、n、误差或分箱定义、单位、清洗计数、
无显著性声明）→ QA 读回核验 → `audit.py` 不导入绘图模块、仅标准库从原始输入独立复算全部
数字 → `plot.py` 回放至全新目录逐字节一致。

**契约能力（本轮修复）**：`qa=qa.json` 等命名直接命中即满足（内部元数据移入 `_meta/`）；
非路径契约字段按固定值/allowed 集合/运行状态自动回填，`contract_values` 可显式覆写；
`plan.outputs` 部分覆盖与默认名合并后才校验；`needs_input` 路径同样写出
`output_contract_check` 与 `plan.template.json`。

**适用条件与边界**：单图/多面板、分组比较、分布、相关性与散点/趋势图件及需要来源追溯
与可重放交付的场景。不负责统计显著性推断、色觉模拟、期刊自动认证或图像美化；
`unit_column`/`scale` 不作用于 heatmap（相关系数对线性缩放不变，如实记录）。

## 好效果（本地离线实测，非平台分数）

本地 Linux 隔离目录全量回归通过：标准 CSV 分组（独立 `statistics` 模块复算 n/mean/sd/sem
误差 <1e-14，口径等式成立）、SQLite 多表中文列名 + s/ms 逐行换算 + 中文契约键 + 字符串
`ok_state` + `qa=qa.json` 全部 `status=ok` 且库 SHA-256 不变；`plan.outputs` 单键部分覆盖
成功；`box`/`hist`/`heatmap`（独立 numpy 金标准复算分位数/分箱/相关系数）+ `audit.py`
复算全部通过；空文件/缺文件/坏 JSON/缺列/单例组/缺 matplotlib 全部诚实降级并保留
`case_id` 与 `output_contract_check`；同目录复跑与 `plot.py` 全新目录回放 PNG/marks/cleaned
逐字节一致；`skill/` 树 SHA-256 零变化、无 `__pycache__`。示意输出非正式案例结果；
未做平台提交、未声称平台分数或相对基础 Agent 的实测增益。

## 依赖与复核

- 必需：`pip install "matplotlib>=3.5"`；可选：`pip install Pillow PyMuPDF`。
- 关键增强：TSV/分号/竖线分隔文本自动探测（兼容 BOM/GB18030）；图例三阶自适应
  退避（长中文组名在默认 150×95 mm 画布绝不失败）；`needs_input` 独立退出码 `3`
  （0=ok/partial，2=failed）；PDF 导出固定元数据后与 PNG/marks/cleaned/caption
  同为跨次逐字节一致；`qa.png_report` 对缺失 Pillow 诚实降级 partial；
  热图 >6×6 仅标 r、完整 (r,n) 留 marks.csv；新增 `--dry-run` plan 预检。
- 独立复核：`python -B <SKILL_DIR>/scripts/audit.py --input <INPUT> --out <OUTPUT> --write`
  （退出码 0 表示独立复算全部一致，六种图型均支持）。
- 回放：`python -B <OUTPUT>/plot.py --input <INPUT> --out <FRESH_DIR>`。
- 失败路径：缺 `matplotlib` 时 `result.json` 仍写出真实 `case_id` 与
  `output_contract_check` 及安装提示，退出码非零且不产出图件。
