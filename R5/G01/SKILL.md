---
name: scientific-series-unify
description: 统一系列科研图的素材与风格。对一组含占位图形的可编辑 SVG 图稿（任意方向/布局），按「对象角色 → 定稿素材」映射把占位图形换成矢量素材、按样式配置统一配色与字体，逐图保留方向、对象数、连边、箭头与文字；用中文/希腊字母/嵌套图标检验渲染，导出可编辑 SVG、PNG 预览（无法保真时明确降级而非报成功）、可复用映射与 result.json。新增或替换单图时沿用已确认规则。
---

# 系列科研图的素材与风格统一

## 最短成功路径

1. 读工单：`/input/task.md`、`/input/case.json`。`output_contract` 规定结果文件名；正式环境结果写 `/app/output/`，本地用参数传入，**不要写死路径**。task.md 提到的文件未必都存在，以实际清单为准。
2. 查看输入图稿与素材（只读）：每张图由 `<g class="stage">` 组构成，组内是占位图形（`circle/rect/ellipse/polygon` 且 id 以 `placeholder` 开头）、文字标签和 `class="panel"` 等类化元素；组间由 `id="edge…"` 的 `<path>` 连接。**先逐图记录**方向（组 `transform` 的平移方向/顺序）、对象数与标签、连边与箭头，再做映射——不要假设所有图同向、同序或同坐标。stage 内若有编号/说明等额外文字，脚本会从组内文字中选取能经 `alias`/`assets` 解析的对象标签。
3. 在工作目录写一份 `spec.json`（见下）。
4. 运行（主路径只用 Python 3 标准库；PIL/FreeType 或 matplotlib 可选，装了就自动用）：

```bash
python <skill>/scripts/unify.py --input <输入目录> --output <输出目录> --spec <spec.json> --png --verify
# 有真实在线生图调用时追加：--model-log <calls.json>
# 可选：--font-dir <字体目录>；--browser NONE 禁用浏览器后端
```

5. 看输出：带 `--verify` 时退出码 0 表示逐图回读核对全部通过（非 0 见“错误与退出码”）。再从输出目录读 `result.json`，把 `status`（全部完成时为工单/case 约定的成功值，默认 `success`；未完成时为 `partial`）、`model_calls`、`missing_required_outputs`、`failed_png`、`png_preview[*].backend` 与 `rendered_overlap` 如实写进交付说明。

## spec.json

路径均相对于 `--input` 目录的输入文件规格：

```json
{
  "case_id": "<工单 case_id>",
  "style": "style.json",
  "style_sections": {"panel": ["rect.panel"]},
  "assets": {"<规范角色名>": "素材.svg"},
  "alias": {"<别名>": "<规范角色名>"},
  "figures": {
    "<图key>": {
      "input": "原图.svg",
      "output": "结果.svg",
      "png": "结果.png",
      "slots": {"x": 64, "y": 10, "size": 52}
    }
  }
}
```

- `assets`：对象角色 → 定稿素材文件（SVG，相对 `--input`）。素材是**定稿**：原样嵌入为 `<symbol>`（`viewBox` 不变、内部 id 加 `asset-<角色>-` 前缀），不重画、不缩放内容。
- `alias`：别名 → 规范角色。节点文字先查 `alias` 再查 `assets`；**同物同形**——别名、节点顺序、图的方向怎么换，同一对象的图标都引用同一个 `<symbol>`。按**角色 + 连接关系**建映射，不按坐标硬套。
- `style`：样式配置，节名（如 `panel`、`text`）默认作用到同名标签；`panel` 节默认作用于 `rect.panel`（`class` 含 `panel` 的矩形），`text` 节作用于 `<text>`。可在 spec 或单图的 `style_sections: {"<节名>": ["<tag>" 或 "<tag>.<class>", …]}` 覆盖；单图覆盖会记入 `style_mapping.json` 的 `style_sections_override`。节属性（fill、stroke、stroke-width、font-family、font-size、fill-opacity…）会**整体替换**该属性并补写缺省属性，目标元素内联 `style` 中的同名声明也同步更新，避免旧内联值遮蔽统一样式；**素材 `<symbol>` 内部与连接 `<path id="edge…">` 永不被样式改写**。
- `slots`：图标**区域**，在**组内局部坐标系**中，`{x, y, size}` 是区域**左上角**与边长；渲染出的图标 `<svg>` 的 `x`/`y` 就是它——**不要把占位圆圆心当作左上角**（否则全部图标会撞到下方文字）。字面 `slots` 是该图所有组的缺省，按组覆盖用 `"slots": {"<组id>": {…}}`；`stages: {"<组id>": {...}}` 亦可。旧写法 `cx/cy` 也按左上角读取（兼容，不再当圆心）。省略整个 slot 时取原占位图形（圆、椭圆、矩形、多边形均支持）外接框的居中正方形。不同方向的图各自给各自的组变换，切勿按画布绝对坐标统一。
- `contract` 省略时：若 `--input` 有 `case.json`，按其 `output_contract` 生成 `result.json` 并列出缺失的必交文件。
- 输出：每图统一后的 SVG（嵌套 `<svg id="icon-<图>-<组>-<序号>" class="asset-icon">` + `<use>`，可继续用矢量工具编辑）、`style_mapping.json`（`style`、`style_sections`、`assets`、`asset_copies`、`font_stacks`、`alias`、`slot_semantics`、逐图 `fills`）、`assets/` 下与来源逐字节一致的独立素材副本（供后续替换/增补直接取用）、`result.json`、`--png` 时的 PNG 预览。SVG 内仍保留原样 `<symbol>` 路径；`font_stacks` 记录主字体不可用时的有序回退，SVG 的字体属性不改写。

## 规则（每图独立适用）

1. **方向与布局不可变**：`viewBox`、`width/height`、每个 `<g>` 的 `transform` 与顺序原样保留（含反向/竖排布局）。
2. **对象数不可变**：只替换各 `<g class="stage">` 内的占位图形，一个占位图形换一个图标；不增删组，不移动组。
3. **边不可变**：连接 `<path id="edge…">` 的 `d`、描边、箭头（`marker-end` 等）原样保留。
4. **文字不可变**：文字内容、`x/y`、`text-anchor` 保留；只按样式配置改字体族、字号、颜色。
5. **样式统一**：按 `style` 改写类化元素的属性；`<symbol>` 内部与连接路径不被改写。
6. **先建后写、失败即中止**：所有图先在内存中构建并校验；任何输入错误退出 2，且不写出半成品；`--verify` 失败退出 3。

## 校验（`--verify` 与 `--png`）

`--verify` 回读输入与输出 SVG 逐图比对并写入 `result.json.verify.<图>`：`size_and_viewBox`、`stage_transforms`、`stage_order`、`stage_count`、`edges`、`edges_attrs`、`texts_content`、`texts_placement`（含 `x/y/dx/dy/text-anchor/transform/rotate/dominant-baseline`）、`icon_count`、`no_placeholder_left`、`icons_resolved`（链接到存在的 `<symbol>`）、`assets_match_label`（每个图标引用的角色 = 该组标签经 alias 解析的角色）、`style_applied`（按有效样式核对，含内联 `style` 覆盖）、`svg_editable`，以及 **`rendered_no_text_icon_overlap`（用渲染出的 PNG 像素判定：文字墨迹框与图标框不交叠，且文字框内没有图标墨色）**——必须看实际渲染，不只靠 XML。

PNG 由 `--png` 按 `browser → PyMuPDF → 内置栅格化` 顺序尝试，**每个后端的输出回读 PNG 像素**做三项检查后才接受：图标颜料（素材 `fill/stroke` 色）出现在其图标框内（不是空白）；每个可见文字在其框内有墨迹、高度与 `font-size` 相符、每个非空格字符的预期列有墨迹（防止丢字/整段大写字形/字号错）；连接 `<path>` 有描边墨色、带 `marker-end` 的箭头有墨迹。PyMuPDF 不渲染 CSS `marker`（被拒），对某些嵌套 `<svg>` 缩放会出错（像素检查失败被拒）。也正因如此，**不能用 XML 自检代替渲染检查**。

**内置栅格化与字体**：自带扫描线填充/描边/marker/嵌套 `<svg>`/`<use>`；文字由 **FreeType 引擎**（PIL `ImageFont` 或 matplotlib `ft2font`）按 CSS `font-family`、`font-weight`、`font-style` 从**本机已装字体**（及 `--font-dir`）选面并取真实字宽——中文、希腊字母、大小写、字号都与 SVG 一致；同家族缺字时按有序回退列表逐字回退（拉丁 → 中文 → serif 等）。**无任何字形引擎时**只剩内置 ASCII 5x7 点阵：非 ASCII 文字或小写拉丁会**直接失败**（退出 3、`failed_png` 列出、不留下 PNG），绝不输出“静默换字形”的假成功。所有后端失败时 `result.json.failed_png` 列出、`status` 为 `partial`。

## 生图模型发现与调用

### 1. 先发现可用的生图工具（第一步，不要先写提示词）

1. 读运行环境的 `environment/resources.yaml`，列出其中声明的可用工具、模型名与调用方式（命令、HTTP 端点或函数名）以及是否需要凭证。**以该文件实际声明为准**，不要假设存在某个模型或某个调用签名。
2. 同时读 `/input/task.md` 与 `/input/case.json` 判断本工单**是否真的要求新画图标**：若给定素材已覆盖全部指定对象，直接复用、不调用模型、不凭空创造科学内容。
3. 需要新图标时才进入下面的调用流程；每次调用都记入 `calls.json`。

### 2. 可复用的生图提示词模板

对“同类对象”**先生成一份核准定稿素材，再跨图复用**，不要每张图各画一版：

```
[对象]：<对象科学名称与角色>；形态：<几何形状/朝向>；关键部件：<部件数量与相对位置>
背景：纯白或透明（不要画布边框、不要阴影、不要水印）
限制：画面中不要出现任何文字、数字、箭头或图例；单一对象居中；线宽与其它素材一致
输出：矢量优先（SVG）；若只能输出 PNG，见下方“降级边界”
```

- 同一对象在多张图中复用**同一份**已核准素材文件，样式由本脚本统一改写，不由模型逐图重画。
- 生成结果先落盘为独立文件再进 `assets`；不要在提示词里要求模型“统一整张图”的布局——方向、数量、连边与文字由本脚本按结构不变量保证。

### 3. 最小调用示例

把每次真实调用按 `tool`、`purpose`、`input`、`output`、`ok` 记到 `calls.json`，用 `--model-log calls.json` 传入：

```json
[
  {"tool": "<resources.yaml 中声明的工具>", "purpose": "生成 λ探针 定稿素材",
   "input": "prompt: 三角探针，朝上，纯白背景，无文字", "output": "assets/probe_gen.svg", "ok": true}
]
```

调用后把落盘素材加入 `spec.json` 的 `assets`（如 `"λ探针": "assets/probe_gen.svg"`），再运行本脚本统一命名与风格：

```bash
python <skill>/scripts/unify.py --input <输入目录> --output <输出目录> --spec <spec.json> \
  --model-log <calls.json> --png --verify
```

调用方记录的 `calls.json` 会被原样写入 `result.json.model_calls`，`generation_mode` 相应变为 `online_model_and_vector_reuse`。

### 4. 示意输出（非正式案例结果）

以下片段**仅为字段形状示意，不是任何真实案例的运行结果**：

```json
// result.json（示意，非正式结果）
{"case_id": "<工单 case_id>", "status": "success",
 "generation_mode": "online_model_and_vector_reuse",
 "model_calls": [{"tool": "<工具>", "purpose": "生成素材", "input": "prompt",
                  "output": "assets/probe_gen.svg", "ok": true}],
 "model_calls": "见 calls.json 原样记录"}
```
```json
// calls.json（示意，非正式结果）
[{"tool": "<工具>", "purpose": "生成素材", "input": "prompt",
  "output": "assets/probe_gen.svg", "ok": true}]
```

### 5. 降级边界（必须如实记录）

- **模型输出 PNG/光栅图**：先在矢量工具中描摹为 SVG 再入 `assets`；若本流程无法保真矢量化，则**不要**把光栅图当作矢量素材塞进 `assets`，`status` 记为 `partial`，在 `model_calls` 与原样调用记录中写明该步未完成。
- **输入非 SVG**：本 Skill 只处理 SVG 骨架 + 占位图形 + 定稿矢量素材；非 SVG 源稿需先转换，做不到时 `status = partial` 并说明缺哪部分。
- **无在线生图工具或调用失败**：走离线复用，`model_calls` 为 `[]`、`generation_mode` 为 `offline_vector_reuse`；调用失败（`ok: false`）会记入 `failed_model_calls` 并使 `status = partial`。**不得把离线合成冒充在线生图**，也不得虚构未发生的调用。
- 脚本本身**不调用模型**，只消费已落盘的素材；方向、对象数、连边、文字与样式始终由脚本按规则统一与核对。

## 推荐执行顺序

1. 先只核对结构不变量：`unify.py --input <输入目录> --output <输出目录> --spec <spec.json> --verify`
2. 再核验栅格预览：`unify.py ... --png --verify`（每个 PNG 后端的输出会回读像素检查后才接受）

正式环境路径约定保持不变：Skill 挂载于 `/skills/weekly-skill`（入口 `/skills/weekly-skill/scripts/unify.py`），输入为 `/input/case.json` 与 `/input/task.md`，结果写 `/app/output/`；本地用参数传目录，不要写死路径。

## 模型调用旧边界（保留）
## 模型调用与边界

- **先判断本工单是否要求新画图标**（读 task.md）。若提供的素材对指定对象已足够，直接复用，不调用模型，不凭空创造科学内容。
- 需要新图标且有在线生图工具时：调用模型生成**未统一风格**的素材文件，记录每次调用（`tool`、`purpose`、`input`、`output`、`ok`）到 `calls.json`，把新素材放进 `assets` 再跑本脚本统一风格与命名。脚本不调用模型，只消费已落盘的素材；模型输出只作为素材，方向、数量、边、文字与样式仍由脚本按规则统一与核对。
- **无在线生图工具**：走离线复用，`model_calls` 为 `[]`、`generation_mode` 为 `offline_vector_reuse`；若工单要求新画而做不到，`status` 如实为 `partial` 并在交付说明中写明缺哪部分。**不得把离线测试冒充在线验证**。
- `status` 由实际产物计算：全部必交文件齐全、`--verify` 全部通过、无失败 PNG、无失败的模型调用时为 `success`（若 case/task 明确写了其他成功状态值则取其值），否则为 `partial`（原因见 `missing_required_outputs` / `failed_png` / `failed_model_calls` / `verify`）。

## 错误与退出码

| 退出码 | 含义 |
|---|---|
| 0 | 成功（`--verify` 时全部核对通过） |
| 2 | 输入不合法：JSON 坏、SVG 不可解析、缺素材、未知阶段文字、无 stage 组、样式节不是对象等；**不写出任何文件** |
| 3 | `--verify` 核对失败或 PNG 生成失败（产物已写出，`result.json.verify`/`failed_png` 标明原因） |

脚本拒绝含 `<script>` 或 `on*` 事件属性的输入 SVG。

## 复用：新增或替换一张图

沿用同一 `style.json` 与 `assets`/`alias`，在 `figures` 里加入新图（或替换旧图 key），重跑同一命令。已确认的映射与样式保存在输出的 `style_mapping.json`（`style`、`style_sections`、`assets`、`asset_copies`、`font_stacks`、`alias`、`slot_semantics`、逐图 `style_sections_override`/`fills`）；下次可直接把其中的 `style` 存为新的 style 文件，素材从输出的 `assets/` 独立副本取用，继续沿用 `assets`/`alias`，新图即沿用同一规则。字符或字体环境变化时按 `font_stacks` 的有序回退选面；反向/竖排布局的新图用自己组内的 `slots`，不改其他图。

## 已知限制

- 只处理 SVG 骨架 + 占位图形 + 定稿矢量素材；**不做**光栅参考图到矢量的描摹、不新创科学内容、不做图像超分/风格迁移。
- 占位图形定义为 stage 组内 id 以 `placeholder` 开头的 `circle/ellipse/rect/polygon`；其他形状或标记不会被替换。
- 样式按属性整体替换，不生成 CSS 规则表；目标元素内联 `style` 中与样式节同名的声明会同步更新，未被样式节覆盖的内联声明原样保留。
- 内置栅格化不含混合模式、滤镜、渐变；这些 SVG 仍可正常输出为可编辑 SVG，PNG 需依赖浏览器或 PyMuPDF。浏览器 headless 在沙箱里常无法启动（被拒后自动回退并在 `png_preview[*].error` 留痕）。
- 字体引擎依赖本机已装字体（PIL/matplotlib 为可选依赖，主路径仍只用标准库）；安装字体少的环境里中文/希腊字母可能缺字，此时如实失败，请安装字体或给出 `--font-dir`。
