# 自建样例验证说明

## 实际调用方式

在独立工作目录中，以本地模拟目录替代正式路径，执行：

```sh
python -B skills/weekly-skill/series.py inventory input/east.svg input/south.svg > work/inventory.json
python -B skills/weekly-skill/series.py build input output work/plan.json
```

`work/plan.json` 使用 `style.json` 的配色与字体参数，引用 `scale.svg`、`gauge.svg` 两类定稿矢量素材，并为每幅图登记两处组内替换：`Weigh` 放 `scale`，`Read` 放 `gauge`，区域均为 `[64,10,52,52]`，替换 `#placeholder0`、`#placeholder1`。

## 输入变化

自建样例包含一横一纵两幅 SVG，画布分别为 464×180 与 260×310，均含 `.stage` 两阶段、`.panel` 面板、占位圆和英文标签 `Weigh`、`Read`。本次通过计划文件统一了面板填色/描边、文字字号/字体/颜色，并将占位圆替换为指定矢量图标，未改动流程顺序、节点数量和箭头表达。

## 已验证效果

- 两幅成图及对应 PNG 均成功生成，PNG 尺寸与源图画布一致，内容非空。
- 两图均保留原方向、画布尺寸、两个阶段、阶段变换与箭头路径，标签仍为 `Weigh`、`Read`。
- 每幅图的两个占位圆均被移除，图标各出现一次，并位于正确阶段的组内坐标。
- `.panel` 与文字的最终样式值符合 `style.json`。
- `style_mapping.json` 包含可复用规则、素材摘要与校验值、按图素材到阶段映射、标签清单和 PyMuPDF 渲染记录。
- `result.json` 的 `case_id` 与 `output_contract` 字段均与 `case.json` 一致，文件实际存在。

## 仍未验证的限制

- 本样例为离线自建样例，未提供在线生图模型；本次只复用现成矢量素材，未验证模型生图、局部编辑或模型生成质量。
- 仅验证了两幅图与单一计划；新增图稿、术语修订、错误计数、错误父节点、输出重名、越界路径等反例分支尚未在本轮实际执行。
- 预览由 PyMuPDF 渲染，Helvetica 等字体可能依赖本机字体替换；复杂 CSS、滤镜、裁剪及跨环境字体一致性未验证。
- 以上结果仅说明本自建样例的本地执行情况，不代表正式案例、其他环境或任何平台评分。
