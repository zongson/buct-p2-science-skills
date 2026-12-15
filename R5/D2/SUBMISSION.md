# D2 · 统计分析与结果解读 —— 提交说明

作品目录：`skill/`。入口 `SKILL.md`；四个独立脚本均仅依赖 Python 3.9+ 标准库：`analyze.py`（两组接口，保持未改）、`sqlite_extract.py`、`welch_anova.py`、`regression.py`。无第三方包、无网络、无本机绝对路径、运行期不改写 skill 目录。

## 好任务

题目要求把带缺失、重复录入、配对/分组结构或数据库字段的科研数据整理成可复核的统计结果：样本量、中心位置与离散程度、差值/效应方向与大小、置信区间、自由度、p 值、效应量、假设诊断，并在假设无法确认时收缩结论。现有工具常在这三类高频缺口上失败：

- SQLite 数据需要真正只读、可审计地提取，不能因查询或导出改写数据库；
- 三组及以上独立样本需要 Welch ANOVA 与成对比较的多重校正，而不是重复做两样本 t 检验；
- 连续预测变量回归需要 OLS 系数推断、HC3 稳健敏感性核对以及残差正态性、异方差、序列相关、共线性与影响点诊断。

## 好作品

**调用方式（每个脚本均可独立运行，按设计选择）**

```
# 两组接口（paired wide / independent long）
python analyze.py --input <data.csv> --case <case.json> --out <out> --pair dry:wet --expected-unit MPa
python analyze.py --input <data.csv> --case <case.json> --out <out> --design independent --expected-unit MPa

# SQLite 只读提取（表/视图，或单条只读 SELECT）
python sqlite_extract.py --input trial.sqlite --table obs --columns id,group,score \
  --where '{"batch":"B1"}' --order-by id:asc --out out
python sqlite_extract.py --input trial.sqlite \
  --sql "SELECT group_name, AVG(score) AS mean_score FROM obs WHERE batch = :b GROUP BY group_name" \
  --sql-params '{"b":"B1"}' --out out

# 三组及以上 Welch ANOVA + 成对 Welch t + 多重校正
python welch_anova.py --input three_groups.csv --group group --value outcome \
  --unit specimen --correction holm --out out

# 连续变量 OLS 回归 + 残差诊断
python regression.py --input data.csv --y outcome --x x1,x2 --unit id --order-by run --out out
```

`case.json` 可带 `case_id`、物理测量单位（`measurement_unit`/`value_unit`/`outcome_unit`，兼容旧键 `unit`）、`output_contract`（安全相对路径）；脚本按合同写出主结果、报告、审计、计划与脚本副本，并返回统一 `result.json`（`case_id/status/warnings/limitations/paths/inputs.sha256`）。所有脚本支持 CSV/TSV/分号/管道分隔、UTF-8/BOM、GB18030、Latin-1 与十进制逗号（如 `10,5`）；`analyze.py`、`welch_anova.py`、`regression.py` 直接接受 SQLite 文件并支持 `--table`、`--where`（等值/null/列表），复杂 SQL 先经 `sqlite_extract.py` 只读导出为 CSV。

**单位口径（易混点）**：`--unit` 是实验单位标识列（如 `specimen`），用于去重、冲突判定与单位内聚合；物理测量单位来自 `--expected-unit`、`case.json` 的 `measurement_unit`/`value_unit`/`outcome_unit`（旧键 `unit` 仅在其值不是 `--unit` 列名时才作为物理单位），或从 `task.md`（如 `单位 mg/L`）推导。若 `case.json` 写了 `{"unit": "specimen"}` 且 `--unit specimen`，该值按列名处理，脚本在 `warnings` 记录歧义、报告使用中性表述 `measurement unit not specified`，绝不把列名当作物理单位打印；JSON 中的 `unit_source` 记录最终取值路径。

**主要流程**

1. **SQLite 只读提取（`sqlite_extract.py`）**：以 URI `mode=ro` 打开，启用 `PRAGMA query_only=ON`，安装 authorizer 仅允许 `SELECT/READ/FUNCTION/RECURSIVE` 并拒绝写、DDL、PRAGMA、ATTACH 与 `load_extension` 等；记录数据库前后 SHA-256/大小与 sidecar 状态，若内容改变则拒绝报告成功。支持表/视图、列选择、等值/null/IN 过滤、排序、上限，以及带命名参数的单条 SELECT/WITH 查询；输出 `extraction.json`、`data.csv`（NULL 导出为空单元，BLOB 为 base64，并计数）、`report.md`、脚本副本与 `result.json`。无 `--order-by` 时明确提示表行序不保证。
2. **三组及以上 Welch ANOVA（`welch_anova.py`）**：长表清洗逐行审计（`keep/duplicate/incomplete/excluded/conflict`）；提供 `--unit` 时按单位去除完全重复、同单位跨组冲突全部排除、同单位同组不同值取均值并报告；未提供 `--unit` 时不擅自删除可能真实的相同数值行，只计数警告。计算 Welch (1951) `F`、`df1=k-1`、Welch–Satterthwaite `df2` 与 p（不完全 beta 正则化），给出分组描述统计、Shapiro-Wilk、Brown-Forsythe 中位数中心化 Levene、Tukey 异常值保留标记、描述性 eta²/omega²。所有成对双侧 Welch t（方向 `group_b - group_a`）输出原始 p、校正 p、点态 CI、Bonferroni 同时 CI、Cohen d 与 Hedges g；`--correction holm|bh|bonferroni|none`，默认 Holm。小组数/零方差输出 `partial` 与原因，不伪造 p 值；报告末尾注明 Shapiro-Wilk 适用范围 `3 <= n <= 5000`、成对比较不含 Games-Howell studentized-range p 值。
3. **连续变量回归与残差诊断（`regression.py`）**：Householder QR 拟合含截距 OLS（非正规方程求逆），输出 R²、调整 R²、总体 F/p、SST/SSR/SSE、RMSE、残差标准误、系数/经典 SE/t/p/CI、标准化 beta，以及 HC3 稳健 SE/t/p/CI 敏感性核对。残差诊断含 Shapiro-Wilk、Breusch-Pagan LM（卡方 p）、Durbin-Watson（支持 `--order-by`，无 p 值并提示仅在有意义顺序下解释）、VIF、杠杆值、内学生化残差、Cook's D 与筛查阈值标记（保留不删）；输出逐行 `residuals.csv`、两面板有效 SVG（残差-拟合与正态 Q–Q）、报告、审计与计划。共线/常量预测变量、残差自由度不足明确报错；常数结果或完美线性拟合输出 `partial`、零 SE 与 null 检验，不除零；报告末尾同样注明 Shapiro-Wilk 适用范围与 HC3/diagnostic 的口径边界。
4. **清洗与解释口径**：缺失/非数值完整病例排除、不插补，所有行审计从 1 开始；缺失或非数值均计入 `result.json` 的 warnings/limitations。报告至少 10 位有效数字，JSON 保留全精度；区间为均值/均值差/系数区间而非个体范围；显著性与实际重要性分开；诊断只是筛查，不自动切换或“拯救”模型；单位未知时明确说明并省略单位符号。图表选择遵循 `SKILL.md` 的「图表选择与呈现指引」：两组用散点/箱线加均差 CI，三组及以上用分组散点/箱线加均值±SD/误差图，回归使用脚本自带 `residual_plots.svg`，非回归路径不生成假显著性星号图。

**适用条件与边界**

- `analyze.py`：仅两组（配对宽表或独立长表）。`welch_anova.py`：仅三组及以上独立样本单因素设计；重复测量、析因、加权不在范围；post-hoc 为成对 Welch t + 显式多重校正，不含 Games-Howell。`regression.py`：连续预测变量的线性 OLS；不自动生成交互/变换，不含加权/GLS/混合模型；重复单位仅警告、仍假定行独立；HC3 是敏感性核对。`sqlite_extract.py`：只读提取，复杂连接/聚合由 `--sql` 完成；NULL 文本化为空单元、BLOB 为 base64。
- 极小样本诊断功效低；Shapiro-Wilk 仅支持 3≤n≤5000；Durbin-Watson 不提供 p 值。下列本地验证结果只代表本机离线核对，**不代表平台官方评测分数**，本作品未做平台提交或发布、未联网。

## 好效果

本地离线验证使用仅标准库的独立复算（数值真值用 Simpson 数值积分独立计算 p 值，用 Gauss-Jordan 独立求 OLS，不调用本 Skill 的实现），产出的验证脚本与日志不属于运行时 `skill/` 目录：

- **SQLite 只读提取**：合成数据库（表 `obs`/`lookup` 与视图）导出 `--where batch=1` 共 8 行、9 个 NULL、1 个 BLOB（base64 `AAEC`），数据库 SHA-256/大小/mtime 前后一致；参数化聚合 SQL 精确返回 A=3/B=2/C=3（C 中 1 个 NULL）；DELETE、CTE DELETE、PRAGMA、`load_extension`、多语句及坏列/坏表均以退出码 2 被拒绝，数据库内容与行数保持 10 行不变。
- **Welch ANOVA 与多重校正**：28 行合成变体（分号+十进制逗号，1 重复、1 缺失、1 非数值、2 冲突、1 单位聚合）清洗后 22 个观测；`F(2, 12.49739355)=83.0079951`、`p=6.07692928e-08`，与独立数值积分真值一致；3 个成对比较的均值差、Welch df/t、原始 p、Holm/BH/Bonferroni 校正 p、CI 与 Cohen d/Hedges g 均与独立计算一致。零方差组和仅两组输入正确返回 `partial` 与原因。
- **连续变量回归与残差诊断**：36 行合成变体（分号+十进制逗号、3 连续预测变量、重复/缺失/非数值/重复单位、异方差与高杠杆点）清洗 n=32；`R²=0.55231386`、`F(3,28)=11.51460566`、`p=4.294512508e-05`，斜率/SE/t/p/CI、HC3、Shapiro-Wilk、Breusch-Pagan（LM=15.40289263, p=0.001502797578）、Durbin-Watson=0.5808353996、VIF、杠杆/Cook/标准化残差标记均与独立实现一致；残差 CSV 与 SVG（有效 XML，两面板 2n 点）通过检查；共线、残差 df 不足、完美拟合、常数结果分别正确报错/返回 `partial`。
- **单位口径回归**：传入 `--unit specimen` 且 `case.json` 含 `{"unit": "specimen"}` 时，两份报告都不再出现 `differences specimen` / `Outcome unit: specimen`，改用中性表述并把歧义写入 `warnings`；改传 `{"measurement_unit": "MPa"}` 时正确渲染 `MPa`。
- **原接口兼容**：`analyze.py` 保持字节不变（SHA-256 `2c46bc59cb05fc8b90c15fb54e626944f85adc98389bedcb74a68b69921ef520`），配对宽表、独立 TSV、SQLite WHERE、零方差退化与合同别名回归检查全部通过；运行前后 skill 树哈希不变，无 `__pycache__`，无绝对路径。

## 依赖与版本

Python 3.9+ 标准库（`argparse`、`csv`、`io`、`json`、`math`、`re`、`sqlite3`、`hashlib`、`base64`、`html`、`xml.etree.ElementTree` 等）；无第三方包、无网络、无绝对路径。脚本各自独立、无本地模块互相导入，便于单独使用。`analyze.py` 保持原版本；`sqlite_extract.py` 为 v1.0.0；`welch_anova.py`、`regression.py` 在同一版本线上完成单位口径修复。
