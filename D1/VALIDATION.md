# 本地样例验证记录

## 实际调用方式

以调用者提供的输入、工作、输出目录为准，本次使用相对目录 `input/`、`work/`、`output/` 和技能目录 `skills/weekly-skill/`，未改动输入与技能脚本。核心命令为：

```sh
python -B skills/weekly-skill/clean.py input/raw.csv work/rules.json work/stage
python -B work/stage/clean.py input/raw.csv work/stage/rules.json work/stage --verify
python -B skills/weekly-skill/contract.py input/case.json output/result.json
```

其中 `work/rules.json` 由 `skills/weekly-skill/example.json` 按本次字典改成：键为 `site + metric`，指标列为 `metric`，读数与单位列为 `reading/unit`，仅对 `site` 去首尾空白；`codes` 沿用 `ND`、`<LOD`、空值；`load` 规范单位 `mg`、`g=1000`、闭区间 `[0,8]`；`heat` 规范单位 `J`、`kJ=1000`、闭区间 `[0,3500]`。随后将技能生成的 `clean.csv`、`audit.json`、`quality.json`、`rules.json`、`clean.py` 复制到 `output/`，并另写 `result.json` 与独立校验记录。

## 输入变化

- 原始 12 行合成汇总记录保持只读，未被改写。
- 规则仅做字典声明允许的规范化：`site` 去空白、按指标将 `g` 换算为 `mg`、`kJ` 换算为 `J`；未增加别名、未推断新指标、未填补缺失。
- 前后对照示例：`001,load,0.003,g` 换算为 `3.000 mg`；带空白的 ` 001 ,load,3.00,mg` 去空白后与前者同键等价；`004,load,0.3,g` 换算为 `300.0 mg` 后判为超范围；`008,heat,2.4E-1,kJ` 换算为 `240.00 J`。

## 已验证的效果

- 行数收支为输入 12 = 保留 4 + 等价重复 1 + 待核 7；待核中包含 1 个同键冲突组（2 行）。
- 干净表严格为 `site,metric,reading,unit` 四列，保留 4 条：`001 load 3.000 mg`、`002 load 0 mg`、`008 heat 240.00 J`、`010 load 8 mg`。
- 真实零值 `0 mg` 与闭区间上边界 `8 mg` 均保留；前导零 `001`、`010` 等按文本保留。
- `ND`、`<LOD`、空值、不可解析的 `*` 以及超范围记录均只在审计中标记为待核，未改为合法数字；冲突组整组隔离。
- `--verify` 重放通过；独立读回校验 23 项全部通过，覆盖行数平衡、原始单元格一致、键、单位、换算、边界、无效值、冲突隔离与文件哈希。
- `contract.py` 初筛通过（仅确认 `case_id`、顶层字段类型与路径文件存在）。

## 仍未验证的限制

- 本次仅验证一组合成的 12 行长表样例，未验证其他案例规模、业务键或指标规则。
- 未在本样例中测试 GB18030、分号分隔、TSV、中文单位别名、小数逗号、非法编码、异常列宽或宽表适配。
- 字典未提供检出限数值、测量不确定度、来源优先级或阈值删失规则，故这些情形只能隔离待核，不能自动裁决。
- `contract.py` 只做顶层初筛，不验证嵌套语义、统计正确性或规则本身是否合理；最终结论仍需人工复核 `audit.json` 与原始材料。
- 本次验证仅说明该本地样例的执行结果，不构成对平台评分或其他环境的推断。
