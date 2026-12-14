# VALIDATION

## 本次自建样例

- 输入：本地构造的 `case.json`（`case_id=local-optics-generate`）、单页 `artifacts/bench.pdf`、`artifacts/target-template.pptx`、`artifacts/slide-workorder.json` 与 `task.md`。
- 原始记录：仅 1 页，含研究问题、方法、Table 1（Probe A `1.25 lux`、Probe B `0.80 lux`）及限制；无不确定度区间。
- 目标：英语、4 页、总计 120 秒、面向实验室同行；第 1 页开场、第 2 页方法、第 3 页结果（原生可编辑 Table 1）、第 4 页限制。

## 实际调用方式

```sh
python -B -X utf8 skills/weekly-skill/deck.py scan input work/inventory.json
python -B -X utf8 skills/weekly-skill/deck.py build input work/plan.json output --renderer powerpoint
python -B -X utf8 skills/weekly-skill/deck.py finish output "<实际复核记录>"
```

- `work/plan.json` 按模板部件路径选用 `ppt/slideLayouts/slideLayout1.xml`（开场）与 `slideLayout2.xml`（其余页），并写入逐页 `sources`、`notes`、`sec`、`uncertainty` 和表格/题注。
- 构建前清空 `output/`，保证 PowerPoint 导出基于本次新生成的 PPTX。

## 输入变化

- 使用实际目标模板而非默认示例模板；4 页与 120 秒由 `slide-workorder.json` 约束并在构建时校验。
- 结果页使用原生 `table` 数组生成 DrawingML 表格，不是图片或文本模拟；表格单位放在表头，题注保留原文 `Table 1. Absolute deviation, median in lux.`。
- 所有源引用均指向 `artifacts/bench.pdf` 第 1 页并附可匹配的原文短句；`1.25`、`0.80` 的尾随零、`24 °C` 和 `6 paired runs` 均按原文保留。

## 已验证的效果

- `scan` 成功提取 PDF 文本与模板布局；构建通过页数、总秒数、逐页来源引用、题目、正文、表格单元格和备注检查，`result.json` 最终状态为 `success`，输出契约字段齐全。
- 实际 PowerPoint 16.0 COM 导出 4 页 PDF；PDF 文本可提取，4 页幻灯片文字均未丢失，无边缘文字，渲染字体为 Arial，最小字号 16 pt。
- 逐页 PNG 预览检查：四页均无文本溢出或截断；第 3 页表格与题注可读。
- 演示文稿含 4 个备注页和 1 个原生表格；模板布局、母版与主题继承检查通过；输入文件 SHA-256 未变。
- 来源引用精确匹配且 `numbers_for_review` 为空（移除了无来源的派生差值后重新构建）。

## 仍未验证的限制

- 仅验证了一个极简单页合成来源和一种 4 页结构；未覆盖多页论文、图片裁剪、复杂表格、多栏布局或长时演讲。
- 仅在 Windows + PowerPoint 16.0 环境验证；未实际测试 LibreOffice、无 Office 时的 `--renderer none` 路径，也未测试 pdftotext/pypdf 回退分支。
- 未执行故意错误引用的负向回归测试，也未测试模板页脚、日期、页码等必填字段或自定义母版覆盖场景。
- 视觉检查基于本机渲染预览与文本边界；未做对比度、色盲可访问性或跨平台字体替换的独立验证；数值语义、比较方向与统计含义仍依赖人工复核。
