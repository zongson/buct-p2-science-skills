# D1 · 科研数据清洗与处理 —— 提交说明

作品目录：`skill/`。入口 `SKILL.md`，主脚本 `scripts/clean.py`（Python 3.9+ 标准库，无第三方依赖，脚本头部设置 `sys.dont_write_bytecode = True`，运行绝不污染 skill 目录）。当前版本 `3.2.0`。

## 好任务

题目要求依据数据字典和明确工单清洗"脏表"：正确识别缺失、左删失、非法数值与越界值，按单位换算到目标单位并检查闭区间，按真实键处理重复与冲突，保留逐行原始证据、动作计数、规则和可重跑代码。这类任务的高频失分不是算法难，而是数据口径错：把小数逗号当非法、误删不同试件的相同值、冲突组处理与工单相反、清洗表与审计/计数对不上、字段名或状态码与输出契约不一致、绝对路径或未转写的清洗值混入交付物、多表/多文件来源无法对齐主键。做成 skill 的价值在于把这些口径固定成字典驱动、逐行可核对的一条命令。

## 好作品

**调用方式**

```
python scripts/clean.py --input <input_dir> --out <output_dir>
```

输入目录含 `case.json`、工单、数据表和字典；`--input` 也可直接给表格文件或 SQLite `.sqlite`/`.db` 文件（`--table` 可选，单表自动发现，只读打开；`--table t1,t2` 合并多表）。**`--input` 可重复传入或逗号分隔多个文件（`--input a.csv --input b.csv`），全部行进入同一条 Decimal 清洗管线，跨文件按 `(站号归一键, indicator)` 统一去重与冲突检测**。列名可用 `--station-col` 等参数覆盖；四列无常见列名时按位置回退映射；**列数 > 4 且别名未全命中时，按前 200 行数据形态（metric/value/unit/id/非空占比）回退绑定四角色，逐列分数完整记录在 `rules.json` 的 `column_shape_scores`；`value` 列仅在其 `value_frac` ≥ 0.65 且领先次高列 ≥ 0.15 时绑定，出现两个高数值列的真歧义时诚实失败（exit 2 + 合法 `result.json` + 逐列分数与 `--value-col` 建议），绝不静默猜绑**；`--keep-extra-cols` 原样透传附加元数据列；`--success-status` 覆盖成功状态值；`--exact-station-case` 关闭站号键归一。

**流程**

1. 输入解析：自动尝试 UTF-16（BOM）、UTF-8/BOM、GB18030、Latin-1；自动识别逗号/分号/制表符/竖线分隔；`station` 去首尾空白（含全角空格、零宽字符）并保留前导零；数值支持小数逗号与科学计数法，使用 `Decimal` 精确换算。SQLite 输入以 `mode=ro` + `PRAGMA query_only=ON` 只读读取，读取前后文件 sha256 必须一致并记录在 `rules.json`。
2. 字典读取：`codes`（兼容 `value_codes`/`missing_codes`）将记号映射到缺失/左删失/非法/有效零，**字典显式声明优先于默认码表**；`metrics`（兼容 `indicators`/`metrics_rules`/`fields`）给出 `canonical`、`scale`、`inclusive`，**`scale` 条目可为纯倍数或 `{"factor": f, "offset": o}`（或指标级 `offset`），按 `raw * factor + offset` 精确换算，支持 K→°C 类带偏移换算，完整公式写入 `rules.json`**。标签先做 NFKC、大小写折叠与标点归一化再按词表分类；无法归类的标签写入 `unmapped_codes` 并计入 `limitations`，状态降级 `partial`。默认码口径：`not detected`/`undetected`/`nd`/`n.d.`/`未检出` 为**左删失 censored**（低于检出限，不插补）；`not measured`/`not tested`/`NA`/`缺失`/`未录入` 等为 **missing**（未测/录入缺失），两类均不进入 clean.csv 但分别计数并写明原因。
3. 动作判定顺序：缺失标识 → 字典/默认码 → 数值解析失败/未知指标/未知单位（invalid）→ 换算到规范单位 → 超出闭区间（range）→ 有效值按 `(站号归一键, indicator)` 分组。
4. 重复与冲突：**站号分组键默认 = 去首尾空白（含全角/零宽）+ NFKC + 大小写折叠，`'AB-1'`/`'ab-1'`/`'ａｂ－１'`/`' 0049 '` 与 `'0049'` 归入同一主键（`--exact-station-case` 可切换为精确拼写分组）**；同一键的有效值换算后数值相等则保留首次 `keep`、其余 `duplicate`；多个不同有效规范值则整键有效行标 `conflict`；非有效行保持自身动作，不插补。**多文件/多表合并时全部行共用一个全局主键空间，跨文件等值重复与冲突的判定与单表完全一致**，每行在 `audit.json` 记录 `source_file`（SQLite 行加记 `source_table`）。
5. 交付物：`clean.csv`（仅 keep 行，数值至少 10 位有效数字，可选附加列）、`audit.json`（全局 1-based `row` + 原文不改的 `raw` + `action`/`reason` + 来源字段，及冲突组/重复组/近重复键对照）、`quality.json`（七个动作计数补零）、`rules.json`（规则、换算公式、键归一、列映射与绑定方式、**逐列形态分数 `column_shape_scores`**、每个来源文件的 sha256、`input_format`）、`report.md`（汇总表、keep 表、非 keep 行明细与近重复站号对照）、`result.json`（`case_id`、状态、`warnings`、`limitations`、契约路径字段）以及按契约路径复制的可运行脚本副本。

**输出契约与状态**：`output_contract` 值同时接受纯字符串与 `{"type": "path", "value": ...}` / `{"path": ...}` 对象；键名支持语义别名（清洗表 `clean_data/cleaned/cleaned_table/clean_csv/data/output_table`，行审计 `audit/row_audit/row_evidence/provenance/changes`，质量 `qc/quality/quality_report/summary/counts`，代码 `code/script/clean_script/pipeline`，规则 `rules/rules_json/config`，报告 `report/report_md/markdown_report`）。`result.json` 优先按契约原键名回填实际写入的路径；无法识别或无法物化的契约键记入 `warnings` 与 `limitations`、字段置 `null` 并降级 `partial`，绝不静默忽略。**契约值含 URL（如 `{"type": "url", "value": "https://example.com"}`）时按数据处理：字段置 `null`、写入 `warnings`/`limitations`、状态诚实降级 `partial` 且 exit 0；绝对路径自检剥离全部 `scheme://...` 片段后再做盘符/`/Users/`/`/home/` 判定，绝不把 `https://` 中的 `s:/` 误报为 Windows 盘符泄漏。**成功状态值可由 `case.json` 的 `success_status`/`completion_status`、`output_contract.status`（字符串或 `{"allowed": [...]}`）、`task.md` 的 `success_status:` 声明或 `--success-status` 指定，默认 `ok`；`result.json`、`quality.json`、`report.md` 三处状态完全同源。

**硬失败也交付结构化结果**：缺字典、二进制损坏（NUL/控制字节超标）、空文件、空目录、无法映射列、启发式列绑定歧义等硬失败，脚本先在 `--out` 目录写出合法 `result.json`（含 `case_id`、`status: "failed"`、具体 `error`（含逐列形态分数与 `--value-col` 建议）、`limitations`、已计算的输入指纹，未落盘的契约路径键一律 `null`，仅实际写盘的文件才有非空路径），再向 stderr 打印 `ERROR: ...` 并以退出码 2 结束。字典 JSON 语法损坏时保留原始 `invalid JSON` 诊断。**若已完成（含 partial）的运行之后自检失败，绝不重写/覆盖已写好的诚实 `result.json`：错误追加到 `verify_error` 字段、stderr 报错、exit 2。**

**状态与一致性自检**：正常运行输出成功状态值；全部数据行 invalid、存在无法归类的字典码或无法物化的契约键（含 URL 值）时记 `partial` 并写明疑似原因（退出码 0，完整审计留痕）。脚本写出后自检：所有计划文件存在、`clean.csv` 每行与 `audit.json` 对应 keep 行逐一相同、计数求和、**对整份 JSON 文本剥离 URL 后再做绝对路径泄漏检查**、`result.json` 契约字段指向真实存在的相对路径文件、三处状态同源，任一失败以退出码 2 报错且不覆盖诚实状态。

**适用条件与边界**：字典驱动的确定性清洗（不插补、不做总体推断或建模）；单文件/多文件、单表/多表合并均支持，但合并来源的表头必须一致（或列集合相同仅顺序不同，自动按首输入重排）；字典未定义的指标/单位记 `invalid` 并写明原因；表头为空数据仍产出计数为 0 的合法结果；缺文件、坏字典、二进制损坏文件、空目录、无法映射列或列绑定歧义以退出码 2 明确报错并留下失败版 `result.json`；站号键归一仅合并空白/全半角/大小写差异（不合并真实不同的站号），需要区分大小写时用 `--exact-station-case`。

## 好效果

本地合成回归的实测结果（全部为本地运行，**不代表平台分数**）。真值由独立 `Decimal` 复算脚本（不引用 `clean.py` 逻辑）逐行核对。

- **标准场景（18 行）**：分号 + 小数逗号，覆盖等价单位重复（`4 ms` 与 `0,004 s`）、同键冲突、`'AB-1'`(12.3 µg/L) 与 `'ab-1'`(12300 ng/L) 大小写近重复合并、全角站号 `ａｂ－１` 同键去重、`'???'` → invalid、`'Z'` → 有效零并参与冲突、`98760 µg/L` 越界、`<5`/`未检出` → 左删失、`N/M` → 缺失、`K→°C` 偏移换算（284.15 K = 11.00 °C）、`2.7 mS/cm = 2700 µS/cm`、`12500 µg/L = 12.5 mg/L`、前导零站号。独立 oracle 复算 18/18 行动作与数值全部正确：`keep=7, duplicate=2, conflict=2, missing=1, censored=1, invalid=5, range=0`，`status=ok`。
- **变体场景**：中文 SQLite 表（`水质监测点`，6 列）在零覆盖参数下数据形态启发式一次跑通，站号全半角/大小写近重复合并（`Ｍ-07`/`m-07`），`--keep-extra-cols` 原样透传中文附加列，库文件 sha256 前后不变；**多表 `--table t1,t2` 跨表主键对齐：等值跨表重复合并为 keep+duplicate，异值冲突整组剔除，`audit.json` 每行记录 `source_table`**；**多文件 `--input a.csv --input b.csv` 跨文件去重与冲突检测，每行记录 `source_file`**；契约别名键按原键名回填；`K→°C` 偏移换算精确复算。
- **对抗边界（含 URL 契约修复验证）**：契约含 `{"type": "url", "value": "https://example.com"}` 的未知键 → **诚实 `partial`、exit 0，`result.json` 不再被误报的 `s:/` 盘符检查覆盖为 `failed`**（同时验证带 `https://...` 的 `warnings`/`limitations` 文本不再触发绝对路径自检）；两个均 ≥ 0.8 数值占比的未知列歧义表 → 诚实 exit 2 + `result.json` 含逐列 `(metric_frac, value_frac, unit_frac, id_frac)` 分数与 `--value-col` 建议；其余缺字典/坏 JSON/二进制/空表/全 invalid/表头空表全部按声明的状态机通过。
- **确定性与卫生（实测核验）**：同一输入间隔 2 秒复跑两次，全部产出文件（clean.csv、audit.json、quality.json、rules.json、report.md、result.json、代码副本）SHA-256 100% 逐字节一致——输出不含任何时间戳字段；skill 树运行前后 SHA-256 零变化，无 `__pycache__`/`.pyc`；规范输出无本机绝对路径。上代版本仅"核心结果字节一致（rules/result 内嵌秒级时间戳）"，本版通过移除时间戳实现全量字节级可复现。

## 依赖与版本

Python 3.9+ 标准库（`argparse`、`csv`、`hashlib`、`io`、`json`、`os`、`re`、`shutil`、`sqlite3`、`sys`、`unicodedata`、`urllib.parse`、`collections`、`decimal`、`pathlib`）；无第三方包、无网络、无绝对路径。本作品只交付 `SKILL.md`、`SUBMISSION.md`、`GITHUB_URL.txt` 与 `scripts/clean.py` 四个 UTF-8 文本文件。
