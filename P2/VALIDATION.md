# 自建样例验证记录（VALIDATION）

本记录仅对应技能目录内的本地自建样例；`$S` 为技能目录，`$I` 为输入目录，`$W` 为工作目录，`$O` 为输出目录，均为相对工作区的占位符。

## 实际调用方式

```powershell
python -B -X utf8 "$S/deck.py" scan "$I" "$W/inventory.json"
python -B -X utf8 "$S/deck.py" build "$I" "$W/plan.json" "$O" --renderer powerpoint
python -B -X utf8 "$S/deck.py" finish "$O" "实际复核说明"
```

计划文件 `plan.json` 使用 `mode: "edit"`，共 4 页，总时长 120 秒，受众为 lab peers，语言为 English。

## 输入与变化

- 输入来自自建合成样例：`case.json`、`task.md`、`material.json`、`artifacts/bench.pdf`、`artifacts/starting-deck.pptx`、`artifacts/target-template.pptx`、`artifacts/slide-workorder.json`；未修改输入文件。
- `bench.pdf` 的提取文本包含稳定光照下的双探头比较、6 次配对运行、24 °C、单实验台，以及表 1 的中位绝对偏差：Probe A 为 1.25 lux、Probe B 为 0.80 lux；明确未报告不确定度区间。
- 仅修改第 3 页标题为 `Probe B had lower median absolute deviation`，并重写该页演讲备注以解释配对比较；第 3 页其他可见字符串、单位与顺序保留。
- 第 1、2、4 页保留原可见文本与备注；各页继续使用目标模板的布局、母版和主题。

## 已验证的效果

- `scan` 成功读取 PDF 文本、原始 PPTX 的 4 页内容、备注和布局清单。
- `build` 返回退出码 0、`blockers=[]`；由本机 Microsoft PowerPoint 16.0 实际导出 PDF，`result.json` 记录 `renderer=PowerPoint 16.0`。
- `finish` 后 `status=success`、`review_pending=false`、`unresolved=[]`；PPTX 包可正常打开，含 4 份备注页。
- 校验显示第 1、2、4 页幻灯片 XML 与原始演示文稿字节一致，备注未变；第 3 页仅标题与备注发生预期变化，受保护字符串仍存在。
- 所有页面所用布局、母版和主题与目标模板一致；PDF 共 4 页且可提取文本，字体为 ArialMT，未报告边缘溢出或布局警告。
- 已逐页查看 4 张渲染图：第 3 页较长标题在标题占位符内换行，未与正文重叠。

## 仍未验证的限制

- 仅在本机 Windows + Microsoft PowerPoint 16.0 路径验证，未验证 LibreOffice、macOS 或其他 Office 版本。
- 仅覆盖一个 4 页合成样例，未覆盖复杂图表/嵌入对象、合并表格、动画、公式富文本、多栏排版或大规模编辑。
- 未验证多份输入之间的冲突消解、OCR 识别、图片证据或非英语内容。
- PDF 复核基于文本提取、字体/边界检测与 4 页渲染图目视检查；未进行人工投影放映或逐帧动画检查。
- 未对任何平台自动评分或正式题目结果作推断。
