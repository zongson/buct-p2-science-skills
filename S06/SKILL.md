---
name: artwork-preflight
description: Export a supplied Matplotlib make_figure() as specified TIFF, PDF or EPS and audit the actual saved file. Use for scientific publication dimensions, colors, compression, line weights, embedded fonts and clipping checks.
---

# 期刊图稿导出与文件预检

直接执行任务并交付文件。不要仅给建议、提交源代码代替图件，或把配置值当实测值。工作区用 `/app/work`，安装目录通常为 `/skills/weekly-skill`。本地复跑时以实际提供的目录替代。不要修改原件或技能安装目录。

## 第一次运行

1. 读取 `/input/case.json`、任务文本、资源清单和实际输入，辨认技术要求 JSON、提供 `make_figure()` 的脚本及相对依赖。先检查脚本的文件读写和外部操作，只运行本题可信的作图代码。记录 `file_name`、尺寸单位、容差、准确字段名、输出路径和必须保留的标签。数据和绘图代码均来自案例，禁止自造缺失内容。
2. 优先使用已装的 Python 3.9+、Matplotlib、NumPy、Pillow。PDF 需要 PyMuPDF，EPS 渲染需要 Ghostscript。程序从自身所在目录导入其余两个模块。执行以下命令，替换路径而不改变三参数接口。

```sh
python -B /skills/weekly-skill/export_artwork.py /input/requirements.json /input/plot.py /app/output
```

3. 打开实际图稿、`preflight.json` 和 `result.json`。脚本可在要求文件旁或 `/input` 发现 case.json 时按常用约定写结果。**由你最终逐字段核对**。本次任务另有文件名、结构、值类型或状态枚举时，按其约定补齐根字段、原始 `case_id`、规定的实际路径和可核查状态。输出目录仅保留要求的文件。不得把缺件登记为成功。

## 怎样读预检并修复

- `contract.py` 的 `parse` 处理常用字段及嵌套要求。`checks` 逐项保留 required、measured 和 pass。别名或单位转换同时标注标准指标及标准要求。默认绝对容差为 0.1 mm 和 0.1 dpi，文件大小默认十进制。实际工单优先。检查所有约束，特别是文本指令和嵌套对象。遇到未识别键、范围、复合单位或特殊压缩名称，复制三个脚本到工作目录，增补映射或测量，再执行相同命令。若需预处理，单独保存解释后的要求，最终报告恢复原键、原要求并列换算依据。不可通过删除不合格项获得通过。
- `export_artwork.py` 从 Figure 重绘，保持指定画布，避免 tight 裁纸改变尺寸。若标签重叠、图例溢出、公式截断或缺字，检查实际字体字符覆盖，在工作副本调整字号、留白、图例位置和轴间距后重跑。保留原数据、坐标语义、单位、线型、图例和特殊符号，不改变科研结论。不可用截图冒充矢量。只在允许时做有说明的近似处理。
- `inspect_artwork.py` 读回成品。TIFF 核查像素、压缩标签、双轴 DPI、模式和字节数。物理尺寸由像素和标注 DPI 反算。若过大，优先按约定检查压缩和颜色通道，不能降低规定分辨率。CMYK 默认是 Pillow 转换，如要求特定 ICC 则须按确切配置转换并读取保存后的 profile 验证。栅格图不保留字体对象或原生线宽，不能仅凭设置声称已测得。必要时对最终像素作已校准的截线测量，标注估计方法及误差，无法可靠测量则留空并判未通过。
- PDF 核对实际页面尺寸、字体程序与类型、文本、矢量路径、描边宽、位图有效 DPI 和透明度，渲染复核。无位图的纯矢量页没有固有 DPI，报告说明不适用。若缺 PyMuPDF，按可用工具用 pdfinfo、pdffonts、pdfimages、pdftoppm、pypdf 或 Ghostscript 分项核查并写回证据。EPS 检查 HiResBoundingBox、字体和绘图操作并由 Ghostscript 实际渲染。含透明元素的 EPS 需要合成，关注是否整图被栅格化。必要时只对允许的局部对象栅格化，保留文字和曲线。Ghostscript 转换产生的 EPS 用实际回读的中间 PDF 辅助分析，不能由此推断原文件字体均嵌入。
- 逐一检查渲染图边缘、长刻度、引线、符号及文字间距，对比源 Figure 与最终文件。Agg 边框、缺字警告与渲染边缘检测仅作辅助，不能代替视觉检查。若工具无法查看，写明已做的几何和像素检测及限制。检查尺寸、颜色或字体等额外条件后，用实际读数更新报告，`all_pass` 必须等于全部单项 pass 的逻辑与。程序返回零仅代表执行结束。最终文件替换后要重测并更新摘要。
- 若有错误，先读报错定位工具、别名或缺失输入。严禁伪造图、补造统计值、冒充外部软件验证或宣称放大位图恢复原生细节。确实受阻时保留已有结果，标明失败项、原因和复核方法，`all_pass` 为 false，状态按工单写 partial 或 failed。

## 最小示例

将下列两个自建示例保存为 req.json 和 draw.py，运行 `python -B export_artwork.py req.json draw.py out`。示例未提供 case.json 时只写图件和预检报告。

```json
{"file_name":"example.tif","format":"TIFF","width_mm":101.6,"height_mm":63.5,"dpi":300,"color_mode":"RGB","compression":"LZW"}
```

```python
def make_figure():
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots()
    ax.plot([0, 1, 2], [1, 3, 2])
    ax.set(xlabel="Time (s)", ylabel="Signal (V)")
    return fig
```

示例理论尺寸为 1200 × 750 px。是否合格须看实际图稿和报告。
