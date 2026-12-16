---
name: scientific-series-unify
description: 系列科研图的素材与风格统一。自动发现 case.json、task.md、style.json、assets_map.json、terms.csv 与源 SVG，把组内占位图形替换为定稿素材（矢量符号或光栅 image 嵌入）、按样式配置统一配色与字体、按术语表统一标签；四级标签解析含受控反向唯一匹配并留痕；逐图保留方向、对象数、连边、箭头与文字（含 tspan 富文本结构）；产出可编辑 SVG、PNG 预览（无渲染后端时诚实降级）、可复用 style_mapping.json 与满足 output_contract（字符串/对象/列表三种形态）的 result.json；新增或替换单图用 --reuse 沿用已确认规则，光栅源图按契约原样回传。
---

# 系列科研图的素材与风格统一

## 1. 第一步：读工单与资源

1. 读 `/input/case.json` 与 `/input/task.md`：`output_contract` 规定必交文件名与字段；结果写 `/app/output/`，本地用参数传目录，不要写死路径。工单提到的文件未必存在，以实际清单为准。
2. 读运行环境 `environment/resources.yaml`，列出其中声明的生图工具、模型名与调用方式（命令、HTTP 端点或函数名）；以文件实际声明为准，不假设任何工具存在。
3. 判断工单是否要求新画图标：若给定素材已覆盖全部指定对象，直接复用，不调用模型，不凭空创造科学内容。

## 2. 生图模型发现与调用

- 需要新图标时才调用；每次真实调用按 `tool`/`purpose`/`input`/`output`/`ok` 记入 `calls.json`，生成结果先落盘为独立 SVG 文件再加入素材映射，随后用 `--model-log calls.json` 传入本脚本统一风格与命名。脚本本身不调用模型，只消费已落盘素材；方向、对象数、连边、文字与样式由脚本统一与核对。
- 可复用提示词模板（同一对象只生成一份定稿素材，跨图复用；不要在提示词里要求模型“统一整张图”）：

```
[对象]：<对象科学名称与角色>；形态：<几何形状/朝向>；关键部件：<数量与相对位置>
背景：纯白或透明；不要画布边框、阴影、水印
限制：画面中不出现文字、数字、箭头或图例；单一对象居中；线宽与其它素材一致
输出：矢量优先（SVG）
```

- `calls.json` 示意（合法 JSON，非真实结果）：

```json
[{"tool": "resources.yaml 中声明的工具", "purpose": "生成 λ探针 定稿素材", "input": "prompt: 三角探针，朝上，纯白背景，无文字", "output": "assets/probe_gen.svg", "ok": true}]
```

- 降级边界（如实记录）：模型只能输出光栅素材时，可由脚本以 `<image>` 嵌入占位槽位并在 `limitations` 留痕；无法保真矢量化时不要把光栅图冒充矢量素材。无在线工具走离线复用（`model_calls` 为 `[]`）；调用失败（`ok: false`）计入 `failed_model_calls` 并使 `status` 为 `partial`。不得把离线合成冒充在线生图，不得虚构未发生的调用。

## 3. 一行命令（主路径只用 Python 3 标准库）

```bash
# 自动发现（推荐）：输入目录含 case.json / style.json / assets_map.json / terms.csv / 源图
python -B /skills/weekly-skill/scripts/unify.py --input /input --output /app/output --verify
# 显式规格：手写 spec.json（assets/alias/figures/slots/stage_selector 等，路径相对 --input）
python -B /skills/weekly-skill/scripts/unify.py --input /input --output /app/output --spec spec.json --png --verify
# 复用已确认规则处理新增/替换单图
python -B /skills/weekly-skill/scripts/unify.py --input /input --output /app/output --reuse style_mapping.json --verify
# 有真实在线生图调用时追加 --model-log calls.json
```

自动发现与图稿定位：

- 两类真实输入：含外部素材（`assets_map.json` + 素材 SVG）时执行占位替换 + 风格统一；只有 `style.json` 与可选 `terms.csv` 时进入纯风格统一，绝不因此报错。
- 图稿发现优先消费 `case.json`/`spec.json` 声明的 `figures`/`figure`/`figure_paths`/`files`/`inputs` 路径列表（缺失项记 warning）；未声明时递归扫描 `--input` 整树（排除 `assets/`、`icons/`、输出目录与素材文件），`figures/`、`svg/`、`diagrams/` 等任意子目录均可发现。

组与占位探测：

- 优先 `<g class="stage">`；否则自动探测含 `<text>` 与简单几何（circle/ellipse/rect/polygon，不要求 id 前缀）的分组。
- 自动探测取最内层对象组：外层包装组（如 `<g id="row">` 包住多个对象子组）绝不并成单一 stage，而是逐个下钻，防止多对象共用首个标签的素材。
- 一个已探测组内多个标签解析到不同角色时绝不取第一个：冲突标签记入 `unresolved_labels`（含 `conflicting_labels`）并降级 `partial`，绝不静默错配素材。
- `spec.json` 可用 `stage_selector` / `placeholder_selector` 显式覆盖；`slots`（`{x, y, size}` 为组内局部坐标的图标区域左上角与边长）可按图或按组覆盖；占位区域缺省取占位图形外接框的居中正方形。

标签解析四级匹配（自动，无需逐串手写别名）：

- 精确 → 归一化（NFKC、去空白、大小写/全半角）→ 分词/子串包含 → 受控反向唯一匹配（默认开启；缩略标签如“探针”唯一命中“λ探针”时按 `reverse_unique` 命中，并在 `label_resolutions` 记录 `match_mode` 与 `confidence`）。
- 多 `<tspan>` 跨行标签按「空格拼接整句 + 各独立 tspan 片段」双形态尝试（精确级优先于模糊级）；多候选歧义或无映射的跨语言标签绝不乱猜，保持 `unresolved_labels` + `suggestions` + `partial`。
- `alias` 仍可用于同物多名；跨语言或歧义缩写建议在 `case.json` 的 `alias` 或 `terms.csv` 中显式映射。`--strict-labels` 关闭第 4 级并把未解析标签升级为退出 2。

## 4. 结构不变量与校验（--verify）

1. `viewBox/width/height`、每个 `<g>` 的 `transform`/顺序/数量原样保留（含反向/竖排布局）。
2. 对象数不可变：一个占位图形换一个图标（嵌套 `<svg class="asset-icon">` + `<use>`）；不增删组。
3. 连接 `<path>` 与箭头原样保全：受保护的是 `id` 以 `edge` 开头、含 `marker-start/mid/end` 或 `class` 含 `edge/connector/arrow` 的路径；普通内容 `<path>` 可正常应用样式规则。
4. 文字内容与定位原样保留；存在 `terms.csv`（`raw/canonical`、`alias/term`、`source/target` 或前两列）时按术语表逐文本节点（`text` 与各 `tspan` 的 `text`/`tail`）原地替换并留痕 `term_replacements`，`<tspan>` 多行与局部样式结构不被展平；整句命中术语时仅在单个非空文本槽内原地替换。
5. 素材为定稿：原样嵌入 `<symbol>`（`viewBox` 不变、内部 id 加前缀防冲突），同物同形——同一对象引用同一 `<symbol>`，id 确定性生成、跨轮次一致。光栅素材以 `<image>` 嵌入，`xlink:href` 与 `href` 同值且按相对每张输出 SVG 所在目录计算（图稿写入子目录时引用 `../assets/<name>`），与真实渲染器的解析口径一致。
6. 防空真假成功：提供了外部素材且存在可解析标签而替换图标数为 0 时，如实失败（`status=partial`）；未知标签默认记录明细并降级（`--strict-labels` 可改为整包拒收）；含 `<script>`/`on*` 主动内容、坏 JSON、缺素材文件时原子拒收（退出 2、不写半成品图稿，`result.json` 失败路径同样含 `problems` 字段）。
7. 样式统一按节整体替换属性并同步内联 `style` 防遮蔽；某节命中 0 元素时记入 `warnings` 与 `style_sections_no_match`；素材 `<symbol>` 内部与连接路径永不被改写。`panel` 节给了 `stroke-width` 而未给 `stroke` 时自动补默认可见描边色 `#334155`（记 warning）；单一拉丁 `font-family` 且图内含 CJK 字符时自动升级为显式回退栈（如 `Helvetica, Noto Sans CJK SC, sans-serif`）并在 `font_stacks` 记录完整链条。

`output_contract` 三形态与回填：

- 值支持路径字符串、`{"type": "path", "value": ...}` 对象与列表；列表中的图稿路径按序映射到输入图稿的输出命名，纳入缺失追踪，并在 `result.json` 顶层以真实输出路径列表回填该契约键（与内部同名字段冲突时明细移至 `figure_details`）。
- JSON 配置类交付键（如 `mapping_config`、`style_mapping`、`mapping`、`config`、`reuse_config` 或任意 `.json` 路径值）：映射/样式配置按契约相对路径写出（含子目录，如 `outputs/reuse_config.json`），同时保留输出根 `style_mapping.json` 副本兼容 `--reuse`，`result.json` 顶层以契约原键名回填实际相对路径并在 `mapping_outputs` 留痕。
- `result.json` 在全部产物写出后终算：契约里指向本脚本自身产物的路径先预占、写出后再复核非空且 JSON 合法，不误报 `missing_required_outputs`；其余必交文件缺失如实列入。
- `status`：全部完成取工单约定的成功值（默认 `success`），否则 `partial`，原因见 `problems` 及 `missing_required_outputs` / `failed_png` / `failed_model_calls` / `verify` / `unresolved_labels`；失败路径 `status=failed` 且 `problems` 为 `["failed"]`。示意片段（合法 JSON，非真实结果）：

```json
{"case_id": "示例", "status": "success", "generation_mode": "offline_vector_reuse", "model_calls": [], "icons_replaced": 6, "missing_required_outputs": [], "failed_png": [], "failed_model_calls": []}
```

## 5. PNG 预览与诚实降级

传 `--png` 时对每张输出 SVG 自动派生同目录 `<stem>.png`（或按 `output_contract`/spec 指定路径），绝不静默跳过；契约含 `.png` 而未传 `--png` 时自动尝试渲染并在 `warnings` 留痕。后端按序探测：`rsvg-convert` → `inkscape` → `cairosvg` → `chromium`/`google-chrome`（headless）→ PyMuPDF；任一后端成功且（装有 Pillow 时）像素非空白才接受。沙箱无任何可用后端时诚实降级：`failed_png` 列出原因、`status=partial`，绝不伪造空白或假 PNG。

## 6. 退出码与已知限制

| 退出码 | 含义 |
|---|---|
| 0 | 成功（`status` 为工单约定的成功值） |
| 2 | 输入不合法（坏 JSON、SVG 不可解析、含主动内容、缺素材文件、`--strict-labels` 下未知标签）；不写出任何图稿 |
| 3 | 诚实降级或核对失败（`status=partial`：契约缺失、PNG 失败、模型调用失败、未知标签、零替换） |

已知限制：光栅源稿（PNG/JPG）不做矢量描摹，但当契约或 spec 指定输出路径时会把原文件原样复制交付（如实记 `raster_source_figures` 与 `limitations`，状态保持 `partial`）；不做图像超分/风格迁移；PyMuPDF 后端不渲染 CSS marker，像素校验不通过即弃用该后端；`<image>` 嵌入的光栅素材保留原分辨率。运行不向 skill 目录写入任何文件（脚本已禁写字节码，建议配合 `python -B`，且勿以 import 方式加载脚本）。
