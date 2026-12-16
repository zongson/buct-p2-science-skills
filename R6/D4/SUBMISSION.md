# D4 双模多步骤科研数据分析 —— 提交说明

作品目录：`skill/`。入口 `SKILL.md`，脚本 `pipeline.py`（Python 3.9+ 单文件；核心分析仅标准库，`matplotlib>=3.5` 仅出图且可选），随包自测脚本 `selftest.py`（纯标准库回归）。版本 3.2.0。

## 好任务

科研交付常是"一批原始表格 + 一句需求"：两表键对齐后分组统计，或单表完成剖析—清洗—统计—出图—报告的连贯链条。手工处理的典型失分点：表方向/角色认错、任务文本明确指定的分组列被启发式误选、重复测量整组丢弃、单位换算量级乱猜、缺失值混入清洗表、失败时既不写 result.json 又声明不存在的产物路径。本作品把这些问题变成一条命令 + 硬不变量。

## 好作品

**调用**：`python pipeline.py --case <case.json> --out <out>`；`--input/--db/--table/--group/--value/--target/--config/--task/--repeat-policy` 可选。

**双模自动识别**：SQLite 恰有两表 → 模式 A（两表对齐）；单表 SQLite / CSV/TSV → 模式 B（单表多步分析）。

- 模式解析优先级：`--config` > **任务文本**（表名/列名/单位；`按/以/根据 X 分组`、`group by X`、`by X`、`summary.csv` 列清单首列、`统计/分析/目标列 X`、`outcome X` 显式指名的分组列与数值列为**最高优先级**，且仅当列真实存在时生效，中英文皆可）> 结构打分（SI 单位后缀强加分）。方向仍有歧义时**拒绝猜测**：`status=needs_config`（退出码 2），写出含真实表名/列名/样例值的 `config_template.json`，未落盘契约路径一律 `null`。
- 列级同样拒绝猜测：候选分组列/数值列**得分平分或差值 < 0.25** 且无任何显式指名时，绝不按遍历顺序静默挑第一个，统一 `needs_config`（退出码 2）+ `config_template.json`（含并列列与真实样例值）；高基数疑似 ID 列（唯一值数 ≈ 行数）**绝不被自动选为分组列**（在 limitations 说明排除原因；任务要求分组却无合格列时升为 `needs_config`），小表不再产出逐行 n=1 的无意义汇总。
- 重复测量透明处理（模式 A）：默认 `--repeat-policy exclude` 保持 1:1 严格排除并记录 `excluded_ratio`（>30% 时在 limitations 显著提示）；`--repeat-policy average` 对每键求精确均值并在 audit 记录重复次数与键内 SD；`measurement_repeats` 与 `lookup_key_conflicts` 在审计中分别记录。
- 单位硬不变量：目标单位存在而源单位不可推断或量纲不匹配 → `needs_config`，绝不静默 `factor=1`；可换算时用精确 `Decimal`。
- 清洗硬不变量：`clean.csv` 写后重读校验无空值/非数值单元；失败即 `failed`。缺失/非数值绝不插补。
- 统计内核：分组 `n/mean/sd/median/min/max/IQR`（空数值组输出空单元格，绝不崩溃）；Welch t 与 k≥3 Welch ANOVA 采用与 R `stats::oneway.test` 完全一致的精确公式（经独立实现交叉校验至 <1e-10）；Pearson 相关矩阵；`--target` 时 Householder QR OLS；从落盘 `clean.csv` 独立回算，不一致即 `failed`。
- 契约全覆盖：`output_contract` 支持全部规范键名与常见别名（clean/clean_table/summary_table/stats/report_md/report_doc/figure/plot/audit_json/evidence/script/run_log 等），原始键名镜像写入 `result.json` 顶层；无法映射的未知键**绝不静默忽略**（置 `null` 并写入 `warnings`/`limitations`）。
- 诚实路径：任何未预料异常都被兜底捕获并写出合法 `result.json`（含 `case_id`、错误信息、未落盘路径 `null`）；绘图段整体 try/except，matplotlib 导入/渲染/保存任一失败均降级 `partial`、`chart=null`；空表（CSV 无数据行或 SQLite 0 行表）为硬 `failed`（退出码 1）。
- **非法 JSON 的 `case.json`（或 `--config`）同样安全**：解析失败降级为空 case 并记录 `invalid case.json: ...` 错误，Run 脚手架照常建立，仍写出合法 `result.json`（`status=failed`、退出码 1、未落盘契约路径 `null`），绝不裸 traceback 崩溃；`--group/--value` 指向不存在列时报 `configured group/value column not found: X (available: ...)` 而非裸 `ValueError`。
- 证据链：实际 SQL、输入快照 + sha256、重复 rowid、双侧未匹配键、排除键及原因、`audit.checks`、脚本自复制、报告头部一行环境摘要（Python 版本 + matplotlib 状态）、`audit.clean_csv_format` 说明非分析列保留原值文本口径、跨次复跑字节一致（时间戳仅入 `run.json`）。

**适用边界**：单库两表 1:1 对齐或单表分析；描述统计 + 报告性检验（不臆造因果、不插补、不加权、不做多对多）；歧义即需配置而非猜测。

## 好效果（面向评审的自测说明，非正式分数）

随包 `selftest.py` 在临时目录一键复跑全量回归（纯标准库）：标准两表场景（任务文本指定 `group_name` 分组、`V→mV`、精确重复/重复测量/键冲突/缺失/非数值/双侧未匹配键）默认运行即正确命中分组列；`exclude` 与 `average` 两种策略均与独立金标准一致（10 位有效数字口径）；GB18030+分号+十进制逗号+Unicode 列名+k=3 Welch ANOVA（独立公式复算）+自定义契约键+未知键不静默忽略；5 行小表含高基数 ID 列 `样本` 不再被误选为分组列（改走列级描述统计并在 limitations 说明）；对抗场景（非法截断 `case.json` → 退出码 1 + 合法 `result.json`、并列候选分组列 → 退出码 2 + `config_template.json`、`--group nonexistent` → 清晰报错、空 CSV、损坏库、无数据文件、桩 matplotlib 抛 AttributeError → 诚实降级 partial）全部通过；OLS 与独立正态方程解一致；核心产物复跑字节一致；`skill/` 只读 SHA-256 零变化、零 `__pycache__`。

## 依赖与版本

Python 3.9+ 标准库（`sqlite3/csv/json/decimal/math/hashlib/pathlib/argparse` 等）；`matplotlib>=3.5` 可选（缺失或渲染失败时诚实降级，不中断）。运行不联网、不改输入、规范输出不含绝对路径；所有脚本以 `sys.dont_write_bytecode = True` 开头，运行全程零 `__pycache__`。`selftest.py` 为随包交付的可选自测资源（自建夹具、纯临时目录运行，不含正式测试产物）。
