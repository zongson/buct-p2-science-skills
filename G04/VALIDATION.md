# VALIDATION

## 本次自建样例

- 输入：一张 960×322 的三节点光谱仪示意图，包含三个纯白底矩形标签区；另有 `terms.json`（3 条替换项）和 `font_rules.json`（字体、字号、颜色、背景、边距与换行限制）。
- 输入变化：仅替换工单指定矩形内的文字：`Lazer`→`Laser`、`λ = 405 mm`→`λ = 405 nm`、`Sensor`→`Optical detector`；保持英文，不改图、箭头、编号及其他区域。
- 实际调用方式（离线，仅用本机 Python/Pillow 与指定字体）：
  1. `python -B skills/weekly-skill/labels.py probe input/original.png work --lang eng --psm 11`
  2. 按工单坐标编写 `work/plan.json`，设置字体 `DejaVuSans.ttf`、字号 30、最小字号 22、最多 2 行、内边距 4、文字色 `#18354D`、背景 `#FFFFFF`。
  3. `python -B skills/weekly-skill/labels.py edit input output work/plan.json`

## 已验证的效果

- 输出 `output/figure.png` 与原图同为 960×322；三个标签均按术语表正确显示，`Optical detector` 在限制内自动排为两行，字号保持 30。
- 经重读最终 PNG 与独立数组比较，三个核准矩形外改变像素数为 **0**；总改变像素数 5889，全部位于核准区域内。
- 三条编辑均记录字体、字号、行分配、字形覆盖检查（fontTools cmap）、背景色和像素变化；预览检查原图、结果图及放大裁剪，确认旧字无可见残影、无重叠遮挡。
- 生成 `labels_check.json` 与 `result.json`，并补齐逐项观察、语言、准确性和复核状态。

## 仍未验证的限制

- 本机无 Tesseract，未做 OCR 交叉验证；文字准确性依赖脚本检查与人工视觉复核。
- 仅验证了纯白底矩形上的本地精确排字；未验证复杂底纹、局部底图修复、保护蒙版、旋转标签或数学公式排版。
- 未调用任何在线或本地生图模型，也未验证模型修复路径、坐标未知时的定位流程及双语/删除等扩展场景。
- 未对其他字体缺字、选区重叠、坐标越界、极小字号等反例做系统性实测。
