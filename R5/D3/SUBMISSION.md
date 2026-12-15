# D3 · 可回放科研图件 —— 提交说明

作品目录：`skill/`。入口 `SKILL.md`，脚本入口 `scripts/make_figure.py`，独立审计 `scripts/audit.py`，面板支持 `scripts/panels.py` 与 `scripts/figlib/`（Python 3.9+；**必需依赖**：`matplotlib>=3.5`（`pip install "matplotlib>=3.5"`）；**可选依赖**：`Pillow`（PNG 核验）、`PyMuPDF`（PDF 矢量回读，缺失时诚实降级为 `partial`）；清洗、统计与独立审计核心仅用标准库）。

## 好任务

科研图件需要把源数据到成图的每一步留下可核对依据：每行清洗、单位换算、逐点来源、分组统计量、误差定义、轴标签与单位、尺寸、矢量 PDF 以及陌生目录中的重跑。高频失分集中在：逐点 marks 与单位列/全局缩放叠加时审计口径不一致；多组误差棒没有逐组核对端点与单例处理；SQLite 多表/只读/空值缺少实测；分组散点只做冒烟测试而没有独立坐标核验；以及渲染后临时改脚本或手改图件导致不可复现。

## 好作品

**调用方式（原接口不变）**

```sh
python -B <SKILL_DIR>/scripts/make_figure.py --input <INPUT_CSV_OR_SQLITE> \
    --plan <WORK>/plan.json --contract <INPUT>/case.json --out <OUTPUT>
```

`plan.json` 继续使用原字段：真实列名、`group/value/id`、`error`（`sd`/`sem`/`none`）、尺寸与 `dpi`、`unit`/`scale`/`unit_column`、`group_order`、`marks_schema`；面板沿用 `kind=scatter|line`、`x`、`values`、`series`、`units`。案例差异只走 `plan.json` 或命令行，不修改 Skill 目录。最小 `plan.json`、字段含义与边界见 `SKILL.md`。

**关键流程与修正**

1. **读取与清洗**：CSV 仍按原表头与缺失规则；SQLite 以 `mode=ro` 加 `PRAGMA query_only=ON` 只读打开，多表必须指定 `table`，使用未与声明列冲突的 `rowid/_rowid_/oid` 稳定排序并保留来源定位，视图或无 rowid 的 `WITHOUT ROWID` 表明确失败。分组模式整行去重并统计缺失/非数值/未知单位；散点/趋势面板保留精确重复观测，`excluded`/`missing_response` 分开记录。
2. **统计与误差**：均值、样本 SD（ddof=1）、SEM=SD/√n；单例组不画误差线。`marks_schema.layout=points` 的 `id/group/value/stats` 缺省值会解析并写回 `settings`；逐行核对每个点的换算值与每一行重复的 n/mean/sd/sem/err，`err` 严格按 `error` 定义。`layout=manifest` 的点 x/y、均值、误差上下端、单位与组顺序由独立审计逐行复算；`cleaned.csv` 的 `_source_loc/_raw_value/_display_value/_display_unit` 也核对。
3. **标签、单位与导出**：默认 ASCII 标签用 DejaVu Sans，仅 CJK 标签选择有常规字重的 CJK 字体；纵轴用普通小数刻度。`marks.csv`/`cleaned.csv`/图/`result.json` 共用同一显示单位。caption 写清组顺序、样本量、误差定义、单位、清洗计数与“不做显著性推断”；PNG 默认 300 dpi、PDF 为单页纯矢量并检查字体嵌入、文本可提取、页面尺寸与无机器绝对路径。
4. **面板模式**：`kind=scatter|line` 支持 1–4 个响应面板与 1–7 个系列，轴标签为 `列名 (单位)`；输出保留原 `marks.csv` 表头，并新增 `definitions.axes`、`qa.axes`（轴限与画布几何）、PDF 标记坐标回读、`audit.json`/`audit_ok`、根字段 `duplicates/missing/dropped`；同样执行契约字段与回放脚本。
5. **独立核验与回放**：`audit.py` 不导入绘图模块，独立重算清洗、分组统计、点坐标、面板配对、标签/单位、caption、PNG/PDF 与可移植路径，支持分组与面板两种输出；`plot.py` 可从输出目录复制脚本并回放到全新目录。

**适用条件与边界**：适用于单图/多面板、分组比较、带误差线的科学图件及需要来源追溯与可重放交付的场景。不负责统计显著性推断、任意嵌套契约、色盲模拟、主观排版美化或期刊自动认证；图层遮挡、科学解释与跨机器字体/PDF 后端差异仍需人工确认。`--out` 内规范文本产物只使用相对路径；不联网、不安装依赖、不修改原始输入。

## 好效果（本地离线实测，非平台分数）

- 本地回归覆盖以下断言，全部通过（每项均由独立脚本重算真值，不读取绘图过程的中间状态）：
  - **真实 SQLite**：多表/视图库、`where` 过滤、逐行 `s/ms` 换算、`rowid` 来源定位、重复/缺失/非数值/未知单位、`marks_schema` 逐点统计；数据库在只读属性下运行前后 SHA-256、大小、mtime 不变且无 journal/WAL/SHM；另测全局 `scale` 与逐点 marks 叠加，覆盖“已换算值被再次缩放”和 `err` 误按 SEM 复算两类失败。
  - **多组误差棒**：4 组（n=3/1/7/3）、自定义组顺序与缺失组 limitation；SD 与 SEM 两种定义均逐点核对 manifest 的 x/y、均值、误差上下端与单位；从 PDF 刻度反推 y 变换，核对所有点标记、均值菱形、误差竖线坐标，单例组无误差棒。
  - **分组散点图**：2 面板 × 3 系列、同 x 多观测、缺失 y 与无效 x；逐行核对 `raw_x/raw_y/x/y/unit/source_loc`，PDF 轴框与 `qa.axes` 一致且标记位于期望坐标；标签/单位/caption/契约字段/回放 PNG 与 marks 逐字节一致；折线面板缺 y 断线回归通过。
  - **只读与回放**：所有运行前后 `skill/` 树哈希一致；逐点组、多组误差棒组与分组散点组的 `plot.py` 均能从全新目录回放至 `status=ok`、`audit_ok=true`，PNG/marks/cleaned 逐字节一致。
  - **口径一致性**：`cleaning.n_plotted == cleaned.csv 数据行数 == marks.csv 逐点行数 == 各组 n 之和`（含未知单位行剔除场景），由 `audit.py` 独立复算校验。
  - **异常路径**：屏蔽 `matplotlib` 导入时 `result.json` 的 `case_id` 精确取自 `case.json`、含 `output_contract_check` 与安装提示，退出码非零且不产出图件。
  - **保留能力**：自带中文标签回归（CJK 常规字体、PDF/审计通过）与缺列 `needs_input` 模板回归通过。
- **未做平台提交、未联网、未声称平台得分或相对基础 Agent 的实测增益**；以上仅为本地离线功能验证，示意输出非正式案例结果。
- 与基础方案的差异（功能层面）：独立审计复算闭环、逐点来源定位、`n_plotted` 口径一致性与失败路径契约字段完整，均可在本地由上述回归复现。

## 依赖与复核

- **必需依赖**：`pip install "matplotlib>=3.5"`。**可选依赖**：`pip install Pillow PyMuPDF`（分别用于 PNG 核验与 PDF 矢量回读；缺失时对应检查降级并把 `status` 记为 `partial`，不会伪造结果）。
- 运行前先读 `environment/resources.yaml`，确认可用的库与字体，再决定本次能达到的状态。
- 单独复核（包内相对路径，退出码 0 表示全部一致）：

```sh
python -B <SKILL_DIR>/scripts/audit.py --input <INPUT> --out <OUTPUT> --write
```

- `audit.py` 自带实现、不导入绘图模块，独立复算清洗计数、`n_plotted`、分组统计与误差、点坐标、面板配对、标签/单位、caption、PNG/PDF 与可移植路径；分组比较与散点/趋势面板均支持。
- 回放：`python -B <OUTPUT>/plot.py --input <INPUT> --out <FRESH_DIR>`，从全新目录重跑到 `status=ok`、`audit_ok=true`，PNG/marks/cleaned 与原运行逐字节一致。
- 失败路径：缺 `matplotlib` 时 `result.json` 仍写出真实 `case_id`（取自 `case.json`）与 `output_contract_check`，并给出安装提示，退出码非零且不产出图件。
