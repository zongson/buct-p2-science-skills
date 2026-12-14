---
name: consistent-scientific-series
description: Unify a series of related scientific figures using the provided image model, object assets, style and terminology. Keep each figure's layout, nodes, meaning and editable SVG, generate previews and reusable style and asset mappings.
---

# 系列图统一与素材复用

目标是交付本次案例的全部图件和下一张图还能沿用的配置。保留每幅图自身的科学事实、节点数量、箭头方向、连接关系、画布方向和尺寸。统一对象画法与样式，不要为了看起来相同而改成同一种布局。

## 先确定约束，再开始改图

1. 读取 `/input/case.json`、task.md、能力边界和 `environment/resources.yaml`，逐一读取实际素材、各图源文件、样式、参考图、映射与术语表。整理每幅图的原始文件、规定输出、节点和边、指定对象数量及不可变项。确认哪些图是参考，哪些要改、追加或替换。不得把参考图误当输出，也不得仅交计划。
2. 在 `/app/work` 建立临时文件。设 `S` 指向技能目录，正式环境通常为 `/skills/weekly-skill`。将输入文件和生成素材按需暂存为一个独立目录，保持相对路径，带上 case.json。输出到单独的 `/app/output`。本机验证可替换目录。先用下列命令查看源 SVG 的 id、class、标签、坐标、变换和样式。

```sh
python -B "$S/series.py" inventory /input/series_a.svg /input/series_b.svg > /app/work/inventory.json
```

3. 从实际资料编一张“语义对象 → 允许素材及版本 → 各图阶段和坐标 → 样式角色”的表，同名异物按上下文区分，同物异名按确认词表合并。不得只根据文件名猜对象。样式优先级为工单明文、指定配置和素材、其余参考图。编码科学类别或状态的颜色不能随意覆盖。有冲突时记录影响范围，只改确定部分。

## 调用案例允许的生图模型

按资源清单的真实工具名、输入要求和权限调用图像生成或局部编辑模型，保留调用、输入版本、输出和验收记录。仅用平台授权工具，不寻找密钥，不向外部服务上传输入。选择最小允许范围，绑定原图、指定对象素材和样式参考。一种对象先生成一份核准资产，后续各图复用，避免每张独立采样造成漂移。指定原样复用的 SVG 或图标直接使用，模型只处理工单允许的部分。可用提示如下。

> 将参考图中的【对象及形态】按【指定画法、线宽、描边色、填充色】绘成一个独立图标或仅修改选区。保持【朝向、部件、数量、尺寸与留白】，不得增加文字、图例、连线或其他科学元素。保留选区外原样，按【要求格式】返回。

对照素材检查形态、数量和朝向，错误时缩小选区后重试。若仅有位图且要求可编辑图，按允许范围转为独立矢量对象并逐项比对。禁止整页截图套 SVG。模型不可用或工单仅允许离线时，记录实际限制，执行可核验的素材复用和样式统一。**不能把脚本渲染称为模型调用**。若缺少必需工具，状态标为部分完成。

## 执行可复用的 SVG 计划

把整理后的数据写成 plan.json。以下为自建格式示例，**只用当前案例的实际名称、路径、尺寸、映射和选择器**。每张要求输出的图都写一条 figures 记录，路径相对各自输入根、输出根。若无素材替换，省略 placements 和 assets。已有对象需要改色时直接命中其可见路径。无预览要求时可先生成预览到工作区复核，再只交指定文件。

```json
{
  "config":"series_style.json",
  "tokens":{"outline":"#16535c","paper":"#f1f8f7"},
  "rules":[
    {"selector":".panel","set":{"fill":"$paper","stroke":"$outline","stroke-width":2}},
    {"selector":"text","set":{"font-family":"Helvetica","font-size":16,"fill":"$outline"}}
  ],
  "assets":{"balance":"refs/balance.svg"},
  "figures":[
    {"source":"fig_a.svg","svg":"fig_a_final.svg","png":"fig_a_final.png",
     "rules":[{"selector":"#lead","set":{"stroke":"$outline"}}],
     "counts":[{"selector":".stage","expected":2}],
     "placements":[{"parent":"#step1","stage":"weigh","asset":"balance","box":[4,4,40,40],"replace":"#oldIcon"}]}
  ]
}
```

```sh
python -B "$S/series.py" build /input /app/output /app/work/plan.json
```

- Python 3.9+。预览需 Pillow，优先 CairoSVG、rsvg-convert、Inkscape，最后用 PyMuPDF。复杂 CSS、滤镜、字体代换和裁剪需人工复核。没有可用渲染器时用清单所列的其他图像工具真实渲染，不得输出假预览。
- `selector` 只接受单个 `#id`、`.class`、标签名、`data-role=值` 等属性等值，或清点命令的 `@序号`。不要用 CSS 复合选择器。无 id 时在清点结果中定位；跨图用语义映射，不能假设每张图序号相同。规则可填 `count` 约束匹配数、`optional:true` 允许不匹配。公共规则后运行单图规则。只有确认的词表更正才写 `terms:[{"selector":"#t","from":"原文","to":"确认稿"}]`，多段文字按 tspan 分项。若仅统一样式，原文一字不改。
- `box` 为父组局部 [x,y,w,h]，保持等比。父节点需为 g 或 svg，`replace` 仅可指向该父节点直接下属的旧图标，未指定则新增，切勿重复叠放。源素材样式表先在工作副本内联。程序为新素材引用加前缀，避免图标内部 id 冲突。替换时要检查外部引用是否依赖旧 id，必要时保留其容器。
- 保持节点变换、方向、顺序、折线和箭头。脚本拒绝越界路径、重复输出、缺失目标和不符的计数。出现问题先读报错与 inventory，修订计划重跑。复杂嵌入、原生位图或其他格式按真实契约使用平台工具，保持原件与修改层分离。不得让辅助程序的限制缩减工单要求。

## 交付前必须完成

1. 打开每幅成图和 PNG 预览，逐幅对照节点数、方向、箭头起终点、术语、素材种类及数量；查看字体替换、截字、遮挡、比例和位图化。新图、替换图也逐项对照。脚本只检查能读取和非空、结构一致性及计划中的计数，不保证模型语义或字体实际一致。
2. 生成的配置包含可复用规则、按图的资产到阶段映射、素材摘要、渲染信息和标签清单。对要求分开交付的样式、映射、术语等文件按工单拆分。若规定配置结构，按其字段重排并保证引用可解析。下一幅图沿用确认的资产和规则，仅添加或替换 figures 条目。必要时将生成的资产按许可交付，并修正相对路径。
3. `result.json` 初稿故意为 `partial`。复核后写真实的 `case_id`、状态和每一个 `output_contract` 根字段，按原值类型填写路径、数组或对象，核对大小写和文件存在性。实际执行且核验完毕时才将状态改为工单规定的完成值。按契约记录工具来源、例外、变更及无法确认的事项。仅交所需文件，工作中间件留在工作目录。
