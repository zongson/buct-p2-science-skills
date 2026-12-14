---
name: scientific-label-repair
description: Correct scientific figure labels, formulas, units and bilingual layouts with a supplied image model and verified replacement text. Preserve the original image outside approved regions, produce the requested PNG and a per-label audit.
---

# 科研图标签定点修正

按任务完成实际图片、逐项核对报告和结果索引。不得只给改图建议。限定在确认过的文字和区域内，优先保留原像素与原始科学逻辑。

## 确认目标与坐标

1. 先读 `/input/case.json`、task.md、capability_scope.json、font_rules.json、术语表及资源清单，按实际存在的文件处理。记录要求的目标语言、替换或删除项、同词出现次数、目标对象、不可改标签与输出字段。中文提示不等于中文图。仅制作指定版本。必须使用给定译文和科学限定语。保留大小写、希腊字母、单位、上下标、负号和空格；不得为塞入框内而自行缩写。
2. `S` 代表安装目录，通常为 `/skills/weekly-skill`。正式输入和输出通常在 `/input`、`/app/output`，中间物放 `/app/work`。本机验证改用提供的实际目录。运行探测，读取原图尺寸、坐标网格和 probe.json。优先用工单坐标；无坐标时，结合实际图像、对应对象、文字识别和网格定位。必要时对局部放大验证，缩放后坐标必须反算回原图。

```sh
python -B "$S/labels.py" probe /input/original.png /app/work --lang eng --psm 11
```

Python 3.9+ 和 Pillow 9.2+。推荐 fontTools 验证字体字符集。若有 Tesseract，可先用 `tesseract --list-langs` 核对语言包。英文原图选 eng，混排按已装语言选择 chi_sim+eng。版面密集时另试 psm 6，单行裁剪试 7。OCR 仅用于定位与交叉核实，绝不能代替给定正确文本。没有 OCR 则用允许的图像工具查看，结合已知位置和坐标网格。重复标签须按对象和邻近关系逐处匹配，未定位时不可猜测。

## 按要求调用图像模型

检查案例允许的工具与能力边界。按真实接口调用平台提供的生图或局部编辑模型，提供原图、目标框、保护区和对应文字，保留实际调用与选用结果记录。不得把源图外传到未经许可的服务，不得虚构工具调用。示例提示如下。

> 只编辑白色蒙版内【目标名称】的标签，严格保持图中其他文字、连接线、箭头、框线和底纹。按【指定语言】将“【原文】”替换为“【准确目标】”。画布尺寸、几何位置、图形颜色不变，禁止新增符号或删减限定语。对于需独立排字的区域，请仅清除旧字并恢复相邻背景，输出等尺寸无字底图。

优先用模型修复复杂底纹或生成局部候选。不要直接接受整幅重绘。对齐原像素后只合成获准区域。逐字核验模型产物，若模型错字，使用真实修复的无字底图加精确排字。原图给出的关系线不可重画成另一含义。工单允许离线排字且无生图工具时，可直接处理已确认的纯色区域，写明实际方法。缺少必需能力时标记部分完成。

## 精确排字与核验

把实际修改项写入工作目录的 plan.json，示例如下。名称、文字、尺寸和坐标全部换成本次案例值。保留每条的来源或术语表键。一次性从原图生成所有标签，不要多轮压缩或覆盖原图。

```json
{
  "source":"original.png",
  "language":"en",
  "figure":"figure.png",
  "labels_check":"labels_check.json",
  "defaults":{"size":28,"min_size":19,"max_lines":2,"padding":3,"color":"#18354D","background":"auto"},
  "edits":[
    {"id":"axis-1","from":"Distance (mm)","to":"Distance (nm)","source":"approved terms row 1","box":[24,210,230,50]}
  ]
}
```

```sh
python -B "$S/labels.py" edit /input /app/output /app/work/plan.json
```

- `box` 是原图左上角起算的整数像素 [x,y,宽,高]。若给的是左右端点，用差值换算。框应含完整旧字及抗锯齿边缘，同时避开装饰、连接线、相邻文字和数字。先在单个代表区域试排。重复项使用不同 id。需要删除时才允许 `"to":""`。框不能重叠，协同排版时把同一目标合并为已确认的多行。
- 逐条设置可覆盖 defaults。`size`、`min_size`、`padding`、`spacing` 均用像素。指定字体时用 `font` 填实际字体文件名、输入目录相对路径或已确认的系统字体绝对路径，TTC 可加 `font_index`。没有指定字体才让程序自动选择。核对实际 font_face 与字体规则。英文长词、单位和公式不可拆散，优先按空格或中文短语换行，双语按给定顺序用 JSON 的 `\n` 显式分行。可选 `align` 为 left、center、right，`rotation` 为逆时针 0、90、-90、180。画不下先在允许范围内调整换行、字号和位置，不能强行裁字或覆盖图形。
- 复杂公式若非 Unicode 可直接表达，应按原公式用可用的数学排版工具渲染成透明层，只合成到核准区域，逐项核查上下标、分式、变量及括号。脚本按普通文字绘制，不能把 TeX 源码直接写入图内。
- 只有核实为纯色区域才用 `background` 色值或 auto。自动检测仅核对边缘均匀度。复杂区用同尺寸的已核准无字底图 `patch`，必要时加黑白 `mask`，白色允许修改、黑色保留。两者路径相对 plan.json，大小均为框的宽高。前景色用 `color` 明确指定或从清晰原字推断。蒙版覆盖旧字与新字，保护非目标元素。程序按框内字号试排、检查缺字与边缘，再重读 PNG 逐像素核对框外变化。

## 最后交付

1. 打开原图及最终图的对应裁剪，逐一核对原文、确认稿、最终可见文本、单位和公式。确认旧字无残影、待删项已清除、标签与对象匹配、无重叠遮挡，语言版本正确。混排上下两行不漏词。核对画布和框外差异为零，框内部仍须独立检查。如果重做任何像素，重新测量差异和摘要。
2. 按案例契约整理 `labels_check.json`。脚本写出来源、原始/目标文字、位置、行分配、字体、区域和框外差异等证据。根据真实检查补上每项观察、语言、准确性及不确定项。`manual_review: pending` 仅在实际复核之后修改。仅有文本输入或像素差异无法证明 OCR 或人工复核通过。
3. 补齐 `result.json` 中真实 `case_id` 和所有 `output_contract` 根字段。按工单核对路径和模型使用记录，默认 partial，内容确已完成并核验后方可改成功。任务另有字段或结构时，优先按工单。仅交规定文件，不交网格、调试图和额外语言版本。找不到原图、工具或准确文本时，保留已完成部分并具体说明缺项，严禁补造。
