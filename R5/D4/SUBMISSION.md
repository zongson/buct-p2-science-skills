# D4 · SQLite 对齐与分组统计 —— 提交说明

作品目录：`skill/`。入口 `SKILL.md`，脚本 `pipeline.py`（Python 3.9+，核心分析仅用标准库，单文件；`matplotlib>=3.5` 仅用于出图且可选）。

## 好任务

科研数据常以 SQLite 交付：一张测量表和一张“样本键 → 炉号/批次”映射表，表名和列名各异，含完全重复行、缺失值、未匹配键，且要求把电流从 A 换算成 mA 后按组给出 n、均值和样本标准差并出图。手工处理常见的失分包括：主键不同名（token/tag）连不上、重复行造成多对多扩行、把缺失当 0、单位没换算或量级猜测、`clean.csv` 混入未匹配行、汇总列名/审计根字段与工单不一致、报告与 CSV 数字对不上、输出绝对路径。本作品把这些口径固定为自动识别模式 + 实际 SQL + 回算自检的一条命令。

## 好作品

**调用方式**

```
python pipeline.py --case <input_dir>/case.json --out <output_dir>
# 也支持 --input <input_dir> 或 --db <file.sqlite>；--config cfg.json 可覆盖表名/列名/单位
```

脚本自动发现同目录 SQLite 库与 `task.md`，自动识别两张表（结合键值重叠、主/查找表名线索、数值列语义消歧，即使查找表在字母序更前且分组列为数字也能选对主表）、值域重叠的键列（如 `readings.token` ↔ `routing.tag`）、数值列、分组列、源单位（列名 `ampere` 或 `current_A`→A）与目标单位（工单“换算为 mA”）；表/列名特殊时可用 `--config` 指定 `main_table/lookup_table/key/lookup_key/value/lot/source_unit/target_unit/conversion_factor/clean_columns/summary_columns`/`lot_order`。

**流程**

1. 只读打开 SQLite 并保存 `input_snapshot.sqlite` 与 sha256；记录表列、原行数。
2. 两表各自用实际 SQL `SELECT DISTINCT *` 去除完全重复行（保留首行，重复组与 rowid 记入 `audit.duplicates`）；在 DISTINCT 结果上按主键/查找键核验唯一性，发现同键不同值则排除歧义键并写入 `limitations`，绝不扩行。
3. 执行真实内连接 CTE SQL：`main_unique INNER JOIN lookup_unique` 按主键对齐；`audit.sql` 保存实际 SQL 文本，`audit.sql_statements` 与 `sqlite_queries.sql` 保存全部执行语句；`readings_raw/routing_raw/readings_unique/routing_unique/joined/missing` 等根字段按实际表名生成。
4. 连接后统计缺失值（不插补，非数值单独记 `type_errors`）；`clean.csv` 仅保留有效匹配值，按工单列名输出（如 `token,oven,mA`），使用 `Decimal` 精确乘以单位因子（A→mA ×1000），值至少 10 位有效数字，UTF-8/逗号/小数点。
5. 按组计算 n、均值、样本标准差（n-1；n<2 时 sd 留空），分组按自然数序排序（如 `1,2,10` 而非字符串序 `1,10,2`），按工单列名输出 `summary.csv`（如 `oven,n,mean,sd`），保存 10 位有效数字。
6. 绘制分组均值 ± 样本 SD 的 PNG（叠加个体点与 n 标注，轴标签含单位 mA 和“sample SD (n-1)”）；`report.md` 写明数据来源与哈希、单位换算、各炉号结果表、排除主键清单（冲突键/未匹配键/缺失/非数值及原因）、`n=1` 组 `sd` 留空的原因、限制与复现命令；`run.json` 记录时间、耗时、版本、事件与输出大小。
7. 自检：从落盘的 `clean.csv` 重算每组 n/均值/样本 SD 与 `summary.csv` 比对，检查图数据与 summary 一致，结果记入 `audit.checks`；全部通过且图非空时 `status=ok`。
8. 输出全部写到 `case.json` 的 `output_contract` 指定相对路径（默认 `report.md, figure.png, clean.csv, summary.csv, audit.json, pipeline.py, run.json`），脚本自身复制到契约 `code` 路径；规范输出不含本机绝对路径。

**适用条件与边界**：单库、单测量表 + 单查找表、1:1 键对齐、分组描述统计（n/均值/样本 SD）；不插补、不加权、不建模，不做多对多展开或推断检验。缺库/缺表/缺列会明确报错并保留 `result.json` 的 failed/errors 记录。缺 `matplotlib` 时仍完成全部表格与审计产物，仅不出图并把 `status` 降级为 `partial`。

## 好效果（面向评审的自测说明）

- **独立真值复算**：用不含本作品代码的复算脚本，从输入库直接重做“两表 `DISTINCT` → 按键内连接 → 剔除缺失/非数值 → 精确单位换算 → 分组 n/均值/样本 SD”，逐项比对 `clean.csv`、`summary.csv` 与 `audit` 计数，数值在 1e-6 相对误差内一致。
- **异常与边界覆盖**：完全重复行去重并记录 rowids、主键冲突键排除且不扩行、未匹配键双侧记录、缺失值不插补、`n=1` 组 `sd` 留空、数字分组自然序（`1,2,3,10`）、自定义 `output_contract` 文件名、`--config` 显式覆盖、复制后的 `pipeline.py` 二次运行字节一致、规范输出无绝对路径、运行前后 `skill/` 树哈希不变；另验证空表、缺数值列、缺库、显式指定不存在列等失败路径均不崩溃且保留 `result.json` 与 `limitations`。
- **诚实降级**：在未预装 `matplotlib` 的环境中，修订版不再以 `ModuleNotFoundError` 中断，而是正常产出 `clean.csv`、`summary.csv`、`audit.json`、`report.md`、`run.json`、`sqlite_queries.sql` 与脚本副本，`figure` 为 `null`、`status="partial"`，并在 `limitations` 给出安装指引；`clean.csv`/`summary.csv` 与有 `matplotlib` 时逐字节相同。以上均为本地自测结论，不代表平台正式分数。

## 依赖与版本

核心分析使用 Python 3.9+ 标准库（`sqlite3`、`csv`、`json`、`decimal`、`math`、`hashlib`、`pathlib`、`shutil`、`argparse`）；`matplotlib>=3.5`（`pip install "matplotlib>=3.5"`）仅用于绘制 `figure.png`，缺失时按上文诚实降级而不中断。运行时不联网、不修改输入、规范输出不含本机绝对路径。当前脚本版本 `2.2.0`。自测脚本不属于 `skill/` 运行文件，随修订说明提供。
