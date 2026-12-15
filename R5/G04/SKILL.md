---
name: scientific-label-repair
description: Correct approved text, units and bilingual labels in scientific figures using local image-model edits, font-aware typesetting and pixel checks. Use for targeted edits with supplied wording and language, including approved deletions.
---

# 科研图稿局部文字修正

先读 task.md、case.json、词表、字体规则和 capability_scope.json。只交指定语言的一个版本。找出每处标签对应的对象、箭头和禁改区域，按原图像素定位。在工作目录准备操作表，原图与审批材料保持只读。没有 terms.json 时，从工单逐字提取，记录出处；位置含糊或缺译文时标为未决，不猜。**输出语言严格服从工单：不得仅因为任务提示词是中文，就擅自把要求保持英文的图稿改成中文，也不得替工单增补未要求的语言版本；工单只写英文时全文保持英文，只写中文时保持中文，只有明确要求双语时才同时给出中文与英文。**排版前从原图与干净底板（或纯色底）之差定位旧字墨迹框；单行新字优先沿用原基线，多行块沿用旧字中心，只有放不下或无法可靠定位时才回到框中心；左/右对齐同样按旧墨迹边保留。

## 先选择修补方式

1. 工单要求生图或底纹复杂时，读取 environment/resources.yaml，使用环境提供的局部图像编辑工具，传原图及精确遮罩。遮罩只覆盖旧字，排除边框、刻度、箭头及数据。每次只处理同一底纹的目标。可直接给模型以下指令。

   > 在遮罩内消除旧字，顺接邻近纹理。保留原尺寸、色阶、箭头、数据标记与线条，不加入新字或新物体。输出对齐原图的无字底板。

   回读底板，放大比对框内残字、纹理、刻度和指向。尺寸或内容错位时拒绝套用。只取底板目标框，框外始终从原图复制。脚本通过 `--clean /app/work/clean.png --model 实际模型名` 接入这张底板。记录工具、调用结果及失败原因，模型不可用时如实报告。若工单明确要求模型直接绘字，将审批原文、断行、位置和字号一起交给模型，放大复核结果并逐字转录对照。不要把该图作为无字底板，也不要将脚本的排版验证套用到模型绘字结果。
2. 只有允许离线处理且目标框内除旧字外为已知纯色，才省略上述底板参数。先检查框内是否有跨越的线条、刻度或其他标签。复杂背景不能直接刷白。

## 最短调用

需要 Python 3.9+、Pillow 9.2+ 和覆盖目标字符的字体。命令中的脚本路径相对于 Skill 根目录。工作目录与输出目录须分开。下例为允许离线的纯色底图。

```sh
python scripts/labels.py --input /input --terms /app/work/edits.json --output /app/output
python scripts/labels.py --input /input --terms /app/work/edits.json --output /app/output --verify
```

底板模式两条命令都附同样的 `--clean` 与 `--model`。默认读取 original.png、terms.json 和 font_rules.json。可用 `--rules` 指定工作目录里从工单整理的规则。

操作表为 JSON 数组，每项有唯一 id、可选 from、绝对像素 box（左、上、宽、高）和批准文本 to。双语可用 zh 与 en 逐行排列，也可直接给出带换行的批准 to。空文本须同时给出 allow_empty=true 且原工单明确要求删除。公式优先保留已批准的 Unicode 上下标与负号，不能把 TeX 控制命令直接排成正文。复杂二维公式需独立数学排版工具和视觉核对。

```json
[{"id":"scale","to":"5 µm","box":[16,24,128,42]},
 {"id":"port","lang":"bilingual","zh":"入口","en":"Inlet","box":[190,24,160,80]}]
```

规则示例，font 换为工单允许的本地字体文件。每个标签可用 style 覆盖字号、字体、颜色等。protected 为不可覆盖的矩形列表。

```json
{"font":"msyh.ttc","size":24,"min_size":16,"max_lines":2,"padding":3,"color":"#152E45","background":"#FFFFFF","protected":[[0,0,12,12]]}
```

## 坐标定位、竖排、遮罩与字体索引

- **`--probe`（无 terms.json 的隐藏案例）**：先跑 `python scripts/labels.py --input /input --output /app/work --probe`，它会读取 `--input/original.png`（也可 `--probe 图路径`）并在 `--output` 写出带 25 px 倍数坐标网格的 `grid.png` 与 `probe.json`（含尺寸、模式、SHA-256、网格步长与比例）。系统有 `tesseract` 时顺带列出候选文本框；没有时 `probe.json` 如实记录 `ocr_error`，不伪造识别结果。用网格读出的坐标写回操作表。`--probe` 会先写诊断文件再继续正常编辑；单独使用时不要在输入缺少 case.json 时省略 `--probe`，否则退出码 2。
- **`rotation`（0 / 90 / -90 / 180）**：纵轴或旋转变换后的标签在规则或单标签 `style` 里设 `rotation`。脚本在旋转后的可用区域内断行与缩字号，再旋回框尺寸合成，因此仍按原 box 对齐，`--verify` 与框外零像素检查照常适用。
- **`mask`（非矩形可改区）**：紧邻箭头、曲线或边框的框，给单标签加 `mask`（框同尺寸灰度图路径，相对 `--input` 或绝对路径，`>=128` 为可改写区）。脚本只在 mask 内写像素，其余保留原图；若批准文本会被 mask 裁切则直接报错而不出图。掩膜外像素与框外像素均校验为 0 变化。
- **`font_index` 与 TTC**：可选 `font_index` 可写在规则或单标签 `style` 中。字体为 `NotoSansCJK-Regular.ttc` 且文本含汉字、又未显式指定时，自动使用简体中文字面（`index=2`，避免默认 `0` 落到日文字形），其余字体默认 `0`。缺字校验仍按逐字码位执行。
- **`background: "auto"`**：规则或单标签设 `background="auto"` 时自动取框边缘中位色。边缘不均匀时拒绝纯色覆盖并提示改用 `--clean` 底板或细化框。使用显式纯色覆盖且未传 `--clean` 时，若框边缘明显非均匀，`labels_check.json` 的 `limitations` 会写入警告（除非显式设 `allow_nonuniform_bg: true`）提示人工核查底纹。

## 交付检查

- 以实际 output_contract 确定 figure、labels_check 路径，默认输出 figure.png、labels_check.json 和 result.json。遇其他必填键时先按题面补充映射及证据。不可填占位值冒充完成。
- 遇 `figure` / `labels_check` / `result.json` 之外的必填契约键，且该键需要独立文件时，用 `--extra-outputs` 显式映射：`--extra-outputs '{"notes":{"path":"notes.json","value":"..."}}'`（或指向含同样结构的 JSON 文件）。脚本会写出该文件、在 result.json 里回填路径，并在 `--verify` 时校验一致；契约里标了 `required: false` 的键可省略，缺映射的必填键会以退出码 2 报错，绝不静默填充。键本身是 result.json 元数据时直接写入 result.json，不要另建文件。
- 底板模式建议附 `--model-meta '{"tool":"...","request_id":"..."}'` 记录生图工具回执。只传 `--clean --model` 而无回执时仍可运行，但 labels_check.json 会记 `provenance_verified: false` 并在 `limitations` 提示补充工具调用记录；不得把未核实的来源写成已核实。
- 检查 result.json 的 case_id、status（全部完成时为工单/case 约定的成功值，默认 `success`）和文件可读性。核对 labels 中的原文、目标、码位、断行、字号、`operation`（`delete`/`replace`）、墨迹边界、`alignment`（基线/中心来源）以及 outside_changed_pixels。检查原尺寸的整图和局部放大图，逐字对照语言、科学限定语和指向关系，特别区分 µ 与 μ、− 与 -、′ 与 '。
- verify 从审批表重排、解码实际 PNG 并比较框内图样和框外 RGBA。它能查出导出后篡改，不能代替 OCR、专业内容审阅或底纹复核。若无法辨认、遮挡、缺字或越界，记录局限和未完成条目；只在有明确授权时调整框，不要自动缩至下限以下。
