# D1 · 科研数据清洗与处理 —— 提交说明

作品目录：`skill/`。入口 `SKILL.md`，主脚本 `scripts/clean.py`（Python 3.9+ 标准库，无第三方依赖）。

## 好任务

题目要求依据数据字典和明确工单清洗“脏表”：正确识别缺失、左删失、非法数值与越界值，按单位换算到目标单位并检查闭区间，按真实键处理重复与冲突，保留逐行原始证据、动作计数、规则和可重跑代码。这类任务的高频失分不是算法难，而是数据口径错：把小数逗号当非法、误删不同试件的相同值、冲突组处理与工单相反、清洗表与审计/计数对不上、字段名或状态码与输出契约不一致、绝对路径或未转写的清洗值混入交付物。做成 skill 的价值在于把这些口径固定成字典驱动、逐行可核对的一条命令。

## 好作品

**调用方式**

```
python scripts/clean.py --input <input_dir> --out <output_dir>
```

输入目录含 `case.json`、工单、数据表（默认自动发现 `registry.csv`/单个表格文件）和字典（`units.json`）；`--input` 也可直接给表格文件，`--dictionary` 可指定 JSON。脚本读取 `case.json` 的 `case_id` 与 `output_contract`，按契约文件名输出全部交付物。列名可用 `--station-col/--indicator-col/--value-col/--unit-col` 覆盖；四列无常见列名时按顺序回退映射。

**流程**

1. 输入解析：自动尝试 UTF-8/BOM、UTF-16（BOM）、GB18030、Latin-1；自动识别逗号/分号/制表符/竖线分隔；`station` 去首尾空白（含全角空格、零宽字符）并保留前导零；数值支持小数逗号与小数点，使用 `Decimal` 精确换算，避免浮点丢失精度。
2. 字典读取：`codes` 将记号映射到缺失/左删失/非法（并支持空串默认与常见 `<DL`/`NA` 记号）；标签先做 NFKC、大小写折叠与标点归一化再按词表分类，`not detected`/`未检测`/`未检出` 归为缺失、`<DL`/`BLQ`/`低于检出限` 归为左删失、`true zero`/`真值0` 作为有效零值继续换算；无法归类的标签写入 `unmapped_codes` 并计入 `limitations`。`metrics` 给出每个指标的 `canonical` 目标单位、`scale` 换算系数与 `inclusive` 闭区间。
3. 动作判定顺序：缺失标识 → 字典/默认缺失或左删失码 → 数值解析失败/未知指标/未知单位（invalid）→ 换算到规范单位 → 超出闭区间（range）→ 有效值按 `(station, indicator)` 分组。
4. 重复与冲突：同一键的有效值经单位换算后数值相等则保留首次 `keep`，其余标 `duplicate`（如 0049 delay 的 `4 ms` 与 `0,004 s`）；同键出现多个不同有效规范值，则该键全部有效值标 `conflict`（如 0057 length 的 `21 mm` 与 `2 cm`），非有效行（missing/censored/invalid/range）保持自身动作，不插补、不均值替代。
5. 交付物：`clean.csv`（UTF-8、逗号分隔、小数点、列 `station,indicator,value,unit`，仅 keep 行且数值至少 10 位有效数字）、`audit.json`（根字段 `rows`，每条含从 1 开始的 `row`、原文不改的四字段 `raw` 对象、`action` 及 `reason`/`clean_value`/`clean_unit` 等）、`quality.json`（根字段 `counts` 按七个动作计数并补零）、`rules.json`（规则、`column_mapping` 列映射留痕、输入与字典 sha256、动作定义、`unmapped_codes`）、`result.json`（`case_id` 原样、`status`、`limitations` 数组、契约相对路径字段），并把脚本复制到契约 `code` 路径。另附人可读的 `report.md` 作为证据，规范输出不含本机绝对路径。

**状态与一致性自检**：`result.json`/`report.md`/`quality.json` 的 `status` 同源；正常运行记 `ok`，当全部数据行均为 `invalid`（列映射或字典与表不匹配的典型信号）或存在无法归类的字典码时记 `partial` 并写明疑似原因。脚本在写出后再做一次逐行一致性自检：`clean.csv` 每行的 `value/unit` 必须与 `audit.json` 对应 keep 行的 `clean_value/clean_unit` 逐一相同，否则以退出码 2 报错。

**适用条件与边界**：单表 + 单数据字典的确定性清洗；不插补、不做总体推断或建模；字典未定义的指标/单位记为 `invalid` 并写明原因；表头为空数据仍产出计数为 0 的合法结果，缺文件、坏字典、二进制损坏文件或无法映射列以退出码 2 明确报错。解码顺序为 UTF-16（BOM）→ UTF-8（含 BOM）→ GB18030 → Latin-1；含 NUL 字节或非文本控制字符占比过高的文件视为不可解码，不落入 Latin-1 静默降级。

## 好效果

本地合成回归的实测结果（全部为本地运行，**不代表平台分数**）。两组输入由同一脚本确定性清洗，真值由独立 `Decimal` 复算得到，结构如下：

- **基础回归表**：13 个数据行，分号分隔 + 小数逗号，覆盖等价单位重复、同键多值冲突、缺失/左删失、未知单位与越界值。得到 `keep=5, duplicate=1, conflict=2, missing=2, censored=1, invalid=1, range=1`；`clean.csv` 为 0051 length 50 mm、0050 delay 0 ms、0058 delay 25 ms、0049 length 5 mm、0049 delay 4 ms；`raw` 完整保留 `" 0049 "`、`<DL` 等原文（含首尾空格），`row` 为 1..13，`status=ok`；与工单规则独立复算一致。
- **编码/表头变体表**：UTF-16 BOM 编码、乱序表头、分号 + 小数逗号、22 行、自定义契约文件名。独立 `Decimal` 真值校验 17/17 项通过，得到 `keep=6, duplicate=3, conflict=3, missing=2, censored=1, invalid=4, range=3`；`raw` 保留 `" L01 "` 等原文，6 行 clean 数值与闭区间边界、未知单位、冲突排除全部一致；把脚本复制到契约 `code` 路径后二次运行的产物字节一致，skill 树哈希运行前后不变。

验证要点（均为本地合成测试，不引用包外文件，不含平台官方分）：

- 列名与契约文件名变体、不同单位表与闭区间边界（含边界值本身）。
- 等价单位重复（`4 ms` 与 `0,004 s`）、同键多值冲突，且同键的缺失行仍保持自身动作。
- 未知单位/指标、零宽空格站号、仅表头空表、缺字典与损坏文件退出码 2。
- 复制的脚本二次运行一致、规范输出无绝对路径、运行前后 skill 树哈希不变。

## 依赖与版本

Python 3.9+ 标准库（`argparse`、`csv`、`json`、`decimal`、`unicodedata`、`hashlib`、`re`、`pathlib`、`shutil`、`collections`、`datetime`）；无第三方包、无网络、无绝对路径。当前脚本版本 `2.2.0`。本作品只交付 `SKILL.md`、`SUBMISSION.md` 与 `scripts/clean.py` 三个 UTF-8 文本文件。
