# VALIDATION

## 实际调用方式

在本地 Windows 模拟环境工作区根目录执行（`input`、`work`、`output`、`skills/weekly-skill` 对应题面路径）：

```powershell
python -B -X utf8 skills/weekly-skill/deck.py scan input work/inventory.json
python -B -X utf8 skills/weekly-skill/deck.py build input work/plan.json output --renderer powerpoint
python -B -X utf8 skills/weekly-skill/deck.py finish output "<实际检查记录>"
```

`work/plan.json` 采用 `mode: adapt`，指定 `template`、`start`、四页的 `from`/`role`/`layout`/`sec`/`sources`，并通过 `consistency_groups` 约束第 2–4 页版式一致。`build` 使用本机 PowerPoint COM 导出真实 PDF。

## 输入变化

未修改 `input/`、`skills/weekly-skill/` 及源文件。`scan` 读取 `input/case.json`、`task.md`、`material.json`、`artifacts/slide-workorder.json`、`artifacts/starting-deck.pptx`、`artifacts/target-template.pptx`、`artifacts/bench.pdf`；构建仅在 `work/` 与 `output/` 写入计划、清单、交付物及预览 PNG。

## 已验证效果

- 4 页宽屏 PPTX；第 1 页使用 `Laboratory / Opening`，第 2–4 页使用 `Laboratory / Findings`，均继承目标版式、母版与主题。
- 原稿全部可见字符串、阅读顺序和 4 条原始备注逐字保留；共 8 个原生可编辑文本形状，无图片、图表或原生表格被裁剪或扁平化。
- 四页时长 24/32/34/30 秒，合计 120 秒；英文、面向实验室同行的定位与 `slide-workorder.json` 一致。
- `bench.pdf` 引文均通过扫描校验；`result.json` 状态为 `success`，无未解决项或异常，输出契约 7 个字段齐全。
- PowerPoint 真实导出 4 页 PDF；PDF 文本逐页匹配，页面预览检查未见溢出、裁切、边缘文字或字体替换。
- 最终 PPTX/PDF 的 SHA-256 与 `result.json` 记录一致。

## 仍未验证的限制

- 仅验证本自建合成样例，未覆盖动画、复杂图表、嵌入对象、合并表格或任意母版覆盖场景。
- 字体度量依赖本机 PowerPoint 渲染；其他 Office/PDF 渲染器下的换行与字体可能不同。
- 未填充页脚与页码字段（与源稿及目标模板示例页一致）；如后续模板强制要求，需另行验证。
- 未对 `bench.pdf` 未给出的不确定度区间或统计显著性作推断；副标题措辞仅来源于起始稿。
- 未进行跨版本 PowerPoint 兼容性、可访问性或平台评分验证。
