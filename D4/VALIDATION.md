# 自建样例验证记录

## 实际调用方式

在样例工作区中使用相对路径运行：

```sh
python -B skills/weekly-skill/pipeline.py input/lab.sqlite work/plan.json work/skill_stage
python -B work/skill_stage/pipeline.py input/lab.sqlite work/skill_stage/plan.json work/skill_stage --verify
```

扩展流程保留技能模块 `cohort.py`、`figure.py`，并增加显式连接审计与中文报告：

```sh
python -B work/repro/pipeline.py input/lab.sqlite work/repro/plan.json work/final_stage2
python -B work/final_stage2/pipeline.py input/lab.sqlite work/final_stage2/plan.json work/final_stage2 --verify
python -B skills/weekly-skill/contract.py input/case.json output/result.json
```

每次运行均使用新的空输出目录。

## 输入变化

- 自建 SQLite 样例含 `measurements` 与唯一键表 `batches`，以 `specimen` 做多对一连接。
- 原始测量 8 行：1 条同键且全字段相同的重复记录，1 条 `power_w` 缺失记录。
- 按计划键 `specimen` 处理后：重复记录仅保留首条，缺失记录不纳入统计且不插补，最终 8 行变为 6 行。
- 分组列为 `lot`，测量列为 `power_w`，单位为 `W`。

## 已验证的效果

- 基础流程和扩展流程的 `--verify` 均通过：文件哈希、源行归属、分组均值、样本标准差、图中点位与 PNG 元数据一致。
- `--verify` 同时核对图上均值、样本标准差端点及源记录号；连接审计核对右表键唯一、左右行数、未匹配/未使用行和是否扩行。
- 显式 SQL JOIN 的行数与左表原始测量行数一致，未出现多对多扩行。
- `contract.py` 通过样例 `case_id` 与输出合同顶层字段、路径检查。
- 中文报告列出源文件哈希、实际 SQL、重复与缺失处理、分组统计表、图件说明和局限。

## 仍未验证的限制

- 目前只覆盖一个小规模合成教学样例；未验证大型数据、多指标、多表复杂连接、冲突同键、缺失字典或异常单位换算。
- 未覆盖大量分组、字体缺失、长标签交叠、多面板和极端数值下的版面与性能测试。
- 未在其他操作系统、Python/Matplotlib 版本或受限环境中复跑，跨环境可移植性仍待验证。
- `contract.py` 只做顶层字段与路径初筛；更深层语义和实际科研推断仍需人工审查，不能把脚本通过等同于全面验证。
