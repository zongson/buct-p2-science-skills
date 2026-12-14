# 自建样例验证记录

## 实际调用方式

在任务根目录以相对路径运行：

```sh
python -B skills/weekly-skill/plot.py input/pellets.csv work/plan.json work/stage
python -B skills/weekly-skill/contract.py input/case.json output/result.json
```

`work/stage` 使用空目录。`plan.json` 指定 `key=["id"]`、`kind="group"`、`group="grade"`、`order=["A","B","C"]`、`y="load"`、`unit="N"`、`interval="sd"`、`mm=[150,95]`、`dpi=400`。

## 输入变化

自建样例为 11 行 CSV（列：`id,grade,load`），并刻意加入两类边界记录：

- 1 条 `load` 为空值（记录 7，B 级）；
- 1 条完全相同的重复录入（记录 11，与记录 10 同为 id 10、C 级、114 N）。

## 已验证的效果

- 空值记录被排除出图但计入原始记录数；完全重复仅保留首次，最终绘制 9 个有效单点。
- 分组统计为 A：n=3、均值 101.0 N、样本 SD 2.0 N；B：n=3、均值 108.0 N、样本 SD 1.0 N；C：n=3、均值 114.0 N、样本 SD 3.0 N；误差端点与 `marks.csv` 一致。
- 输出 PNG 为 2362×1496 px、400 dpi；PDF 为单页 150×95 mm，已嵌入 DejaVuSans，且包含矢量绘图对象、无嵌入图像。
- `export.json` 记录回读与 PDF 渲染检查；独立复算脚本核对点位、均值、误差端点及导出尺寸均通过；`contract.py` 检查通过。

## 仍未验证的限制

- 仅实际运行了 `group` 图与 CSV 输入，未覆盖 `scatter`、SQLite 查询、表连接、多面板、时间缺口、非线性尺度、置信区间及其他统计区间。
- 仅测试了本样例的小规模合成教学数据和一个本地 Python/Matplotlib 环境，未验证大型数据、其他字体、其他 DPI/尺寸、异常编码或复杂缺测码。
- 自动检查与单次预览检查不能证明所有排版、灰度区分和出版规范场景均无问题；真实实验数据的采样与泛化解释仍需另行核对。
