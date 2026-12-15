# SUBMISSION · scientific-series-unify

## 好任务

面向 **G01 系列图的素材与风格统一**：工单给出一组已有或待增补的科研插图（可编辑 SVG，方向与布局各不相同）、对象说明、定稿矢量素材和参考样式（`style.json`），要求统一对象画法、图标、配色与字体，同时保留每张图原有的科学内容、方向、对象数量和连接关系，并交付可继续复用的素材对应关系、样式配置与 `result.json`。

典型输入：`task.md` + `case.json`（含 `output_contract`）、若干 `.svg` 图稿（`<g class="stage">` 组、占位图形、`class="panel"` 等类化元素、连接 `<path id="edge">` 与箭头）、定稿素材 `.svg`、`style.json`。典型产出：统一后的可编辑 SVG、PNG 预览、`style_mapping.json`、`result.json`。

后续变化：新增或替换一张图时沿用已确认的 `assets`/`alias`/`style` 重跑同一命令；同一对象在图方向、节点顺序、标签别名变化后仍引用同一素材。映射按**对象角色 + 连接关系**建立，不按坐标硬套。

不处理：把光栅参考图描摹成矢量、凭空创造新科学内容或新图标（需要时由在线生图模型先出素材，再并入本流程）、图像超分/风格迁移、非 SVG 源稿的转换。

为什么值得做：系列图的一致性靠“规则”而不是临场重画；固定角色到素材的映射与视觉样式，换图、换方向都不走样；并且用渲染像素核对，避免“XML 看起来对、实际图标压住文字”。

## 好作品

**入口 `SKILL.md`**：最短成功路径、`spec.json` 字段、六条不变量、`--verify` 核对项、渲染校验、模型调用边界、退出码、复用方法与已知限制。

**`scripts/unify.py`**（主脚本，编辑与核对）与 **`scripts/unify_png.py`**（PNG 读写、字形引擎、内置栅格化、预览检查）。主路径只用 Python 3 标准库；PIL(FreeType) 或 matplotlib 的 `ft2font` 若已安装会被用来自动取本机字体的真实字形。

- 把每个定稿素材原样嵌入为 `<symbol id="asset-<slug(角色)>">`（`viewBox` 不变、内部 id 加前缀防冲突）。
- 对每张图保留 `viewBox/width/height`、每组 `transform` 与顺序、连接 `<path>`（含 `d`/描边/箭头）、文字内容与定位；只把各 stage 内 `id` 以 `placeholder` 开头的占位图形换成嵌套 `<svg id="icon-…" class="asset-icon">` + `<use xlink:href="#asset-…">`；按样式节把属性写到对应元素（不改 `<symbol>` 内部与连接路径）。目标元素内联 `style` 中与样式节同名的声明同步更新，避免旧内联值遮蔽统一样式。
- stage 内有编号或说明等额外文字时，从组内文字中匹配能经 `alias`/`assets` 解析的对象标签；省略显式 slot 时，圆、椭圆、矩形、多边形占位图形都按其外接框居中确定图标区域。单图 `style_sections` 覆盖也会写入映射的 `style_sections_override`。
- **slot 的语义**：`slots = {x, y, size}` 是**图标区域**（组内局部坐标）的左上角与边长，图标 `<svg>` 的 `x/y` 即该左上角；旧写法 `cx/cy` 也按左上角读取。不会把占位圆圆心当左上角（此前的缺陷）。
- 角色解析：节点文字 → `alias` → `assets`；同一对象无论别名、顺序、方向都解析到同一 `<symbol>`。
- 所有图先在内存建好再统一写盘；输入不合法退出 2 且不写任何文件。
- `--verify` 回读输入与输出逐图比对：尺寸/`viewBox`、组变换与顺序、边与边属性、文字内容与定位、图标数、占位清零、`<use>` 指向存在 `<symbol>`、各图标角色 = 该组标签经 alias 解析的角色、样式已落实、`svg_editable`；`--png`/`--verify` 下还用 PNG 像素判 `rendered_no_text_icon_overlap`。
- `--png` 依次尝试浏览器、PyMuPDF、内置栅格化；每个后端的输出都**回读像素**验：图标墨色在其图标框内（拒空图标）、文字墨迹框与逐字符列有墨迹且高度与字号相符（拒丢字/大写替代/字号错）、连接路径的描边与箭头有墨迹（PyMuPDF 不画 CSS marker，被拒）、文字与图标不交叠。全失败记 `failed_png` 并 `status=partial`，且不留下不保真的 PNG。
- 内置栅格化：扫描线填充/描边/marker/嵌套 `<svg>`/`<use>`/文字；文字由 FreeType 引擎按 `font-family/weight/style` 选本机字体并取真实字宽（中文、希腊字母、大小写、字号一致），缺字按有序回退；**没有任何字形引擎时**只用 ASCII 5x7 点阵，遇非 ASCII 或小写拉丁直接失败并写 `failed_png`，不静默替代。
- `--model-log` 把调用方记录的真实生图调用原样写入 `result.json.model_calls` 与 `generation_mode`；无调用时为 `[]` 与 `offline_vector_reuse`。`status` 由实际产物计算：全部完成时取工单/case 约定的成功值（默认 `success`），否则为 `partial`。
- 输出的 `assets/` 保存各已审批素材的独立逐字节副本；`style_mapping.json` 以 `asset_copies` 和逐图 `fills[*].material` 指向副本，并记录 `font_stacks` 有序回退。这样替换或新增图稿时无需从 `<symbol>` 反抽素材，主字体缺失时也有明确的复现路径。

**复用**：`style_mapping.json` 保存 `style`、`style_sections`、`assets`、`asset_copies`、`font_stacks`、`alias`、`slot_semantics` 与逐图 `fills`；新增/替换图时沿用同一 `style.json` 和 `assets/` 独立素材副本重跑。

**可编辑性**：产物是结构化 SVG——素材以 `<symbol>` 保留原始矢量几何（含嵌套 `<svg>` 的图标原样保留），图标是带 `x/y/width/height` 的嵌套 `<svg>`，可单独改图标、面板与文字。

## 好效果

以下是本机实际执行过的离线自测，均在干净的 Linux 临时目录中运行，不是平台评测分数：

自测用的样例是一组 2 张图（横向序列 + 竖排反向），含非 ASCII 角色名（`细胞`/`λ探针`/`样本盒`）、别名（`λ-Probe`、`sensor_a`）、`class="panel"` 类化元素与带 `marker-end` 箭头的连接路径，配套 3 份定稿矢量素材与一份 `style.json`。测试场景、验证项与结果如下：

- **非 ASCII 角色名与结构不变量**：干净目录执行 `unify.py --input … --output … --spec spec.json --browser NONE --png --verify` 退出 0、`status=success`；3 个角色的 `<symbol>` ID 互不碰撞（`cell` 保留可读形式，含非 ASCII 的角色带 SHA-256 短哈希），`assets_match_label` 对两张图均为 `true`，尺寸/`viewBox`、stage 顺序与变换、边与边属性、文字内容与定位、图标数、占位清零、`<use>` 目标存在、样式落实、`svg_editable`、`rendered_no_text_icon_overlap` 全部通过；PNG 非空、可回读且尺寸正确，`failed_png` 为空。
- **字体环境边界**：分别在“装有 Pillow 但**没有** `fontTools`”和“装有 `fontTools`”两种环境下测试，均退出 0；无 `fontTools` 时由 PIL 枚举字体面并用 `.notdef` 比对确认字形覆盖，中文由系统 Noto Sans CJK 承担（实际使用字体文件与回退原因记入 `png_preview[*].font_files`/`font_fallbacks`）。`--font-dir` 传单个字体文件亦通过。
- **栅格化引擎分支**：屏蔽 PIL、仅用 matplotlib `ft2font` 时同样退出 0、`font_engine=ft2font`（旧代码在 matplotlib ≥3.10 因 `Glyph.as_array` 被移除而失败，已改为读字体位图缓冲）。
- **异常与只读边界**：未知角色退出码 2 且输出目录 0 文件；案例契约要求但未生成的必交文件使 `status=partial` 且 `missing_required_outputs` 准确；运行前后技能包全部文件 SHA-256 不变；`python3 -m py_compile` 与 `pyflakes` 均无告警。
- **结果契约字段**：`result.json` 顶层包含 `case_id`、`status` 及 `output_contract` 规定的全部输出键（`a_svg`、`a_png`、`b_svg`、`b_png`、`style_mapping`），且这些路径在输出目录中真实存在。
- **规则复用**：用首轮产出的 `style_mapping.json`（其 `style_sections`、`alias` 与 `assets/` 独立副本）构造一张全新的图再跑同一脚本，退出 0 且核对全通过，说明映射与样式配置可实际复用。
- **默认浏览器查找路径**：不加 `--browser NONE` 时也能正常回退到内置栅格化并产出 PNG（此前 `find_browser` 引用了未定义的 `BROWSERS`，会抛 `NameError` 使 `--png` 完全失败，已修复）。

**真实边界**：预览来自本机字体与内置栅格化，未捆绑 Helvetica 等商业字体；跨环境时按 `font_stacks` 回退，仍须复核字形。**本自测未调用任何在线生图模型**，`model_calls` 为 `[]`；在线“生成新素材再统一”的接入方式仅在 `SKILL.md` 中按约定给出模板与降级规则，未在平台或在线服务上实测。
