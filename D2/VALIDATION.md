# VALIDATION

## 本次自建样例与调用方式

- 样例为合成教学数据：`batch` 为试件唯一键，`arm` 为 A/B 两组，`strength` 单位 MPa。
- 计划使用 `key: ["batch"]`、`group: "arm"`、`order: ["B", "A"]`、`y: "strength"`、`method: "welch"`、`independent: true`、`confidence: 0.95`，预设方向为 B 减 A。
- 实际调用（输出目录须为新空目录，并与 `cohort.py` 同目录运行）：

```sh
python -B inference.py <输入.csv> <plan.json> <新空输出目录>
```

## 输入变化

- 原始 12 行中，`a5, A, 11` 出现两次：按唯一键保留首次，后一条记录为重复录入并排除。
- `a6, A` 的 `strength` 为空：按分析变量完整病例排除。
- 未因数值相同删除不同试件；最终 A、B 两组各纳入 5 个独立试件。
- 逐行审计记录原始行、排除原因与重复指向，共排除 2 行。

## 已验证的效果

- 命令退出码为 0，生成 `analysis.json`、`report.md`、`audit.json`、`clean.csv`，并保存 `plan.json` 与脚本副本。
- 描述统计与推断结果一致：A 组均值 10.00 MPa、样本标准差 1.581 MPa；B 组均值 12.00 MPa、样本标准差 1.581 MPa。
- Welch 检验（B 减 A）：差值 2.00 MPa，标准误 1.00 MPa，df=8.0，t=2.00，双侧 p=0.0805，95% CI [-0.306, 4.306] MPa；区间包含 0。
- 独立复算的均值差、标准误、df、t、p 与 95% CI 均与 `analysis.json` 一致；1.5 IQR 规则未标记异常值，Shapiro–Wilk 与中位数中心 Levene 诊断正常产出。
- 在另一新空目录重跑后，`analysis.json`、`audit.json`、`clean.csv`、`plan.json`、`inference.py` 与 `cohort.py` 的文件哈希与首次运行一致。
- 结果文件的契约字段、路径和严格 JSON 格式检查通过。

## 仍未验证的限制

- 仅验证了该小型合成 CSV 的独立两组 Welch 对比，未验证 `describe`、`welch-anova`、`paired`、`pearson` 等方法。
- 未验证 SQLite 输入、`join`、TSV、非 UTF-8 编码、额外缺失码、键冲突与更复杂过滤场景。
- 未验证大样本、严重偏态、异常值敏感性、不同置信水平及其他 α 水平下的表现。
- 独立复算由同次会话内的脚本完成，不构成跨环境或第三方实现的验证；样例量小，诊断与结论不能外推到真实工艺。
