# 自检式科研分析流程 1.0

~~~sh
python -B pipeline.py example.csv example.json demo
python -B demo/pipeline.py example.csv demo/plan.json demo --verify
~~~

**教学样例**。code 是文本键，sector 为分区，mass 以 g 为单位。8 条记录含 1 条重复与 1 条空值，分析 6 条。north、south 各 3 条，样本均值分别为 4、3 g，样本 SD 均为 2 g。对应数字应同时出现在 summary.csv、marks.csv 和 report.md。演示用的数据不代表正式测试。

## 如何识别一份过期的报告

pipeline.py 在 intake 阶段输出 clean.csv 和 audit.json，再按源记录号分组。summary.csv 写入各组 n、单位、均值、样本 SD、中位数、范围和源记录。figure.py 单独计算图上点位与区间，脚本回读清洗、摘要和图层表后复核。报告从读回后的摘要表生成。run.json 记录阶段、执行时间和摘要，--verify 检查源数据、计划、已列文件及组别与数值的一致性。摘要可以提示误改，不能验证外部数据真实性。

输入有变或文件被改写时在新目录全量重跑，再比较两次的行数、来源键和变化方向。这套流程保留失败前已完成的中间件，没有断点跳过机制。--verify 检查已登记文件，外部生成的扩展报告和 result.json 应另行验证。不得使用旧的图与新的表拼接交付。

本脚本聚焦单数值指标的描述统计，图件与 report.md 绑定。推断、时序、单独筛选或多个终点在工作目录加适配脚本。若只执行双变量图，另用 python -B figure.py INPUT.csv scatter-plan.json stage，需另建核对逻辑。入口 pipeline.py 不接收 scatter。

## 数据适配与复跑

脚本与教学数据为本作品编写。保持同目录的 cohort.py 随主脚本分发。命令参数依次是源文件路径、计划 JSON、新的暂存目录。运行会一并保存代码和 plan.json。支持标准 CSV、TSV 或 SQLite 表。数据库先用 python -B cohort.py FILE.sqlite 列出表结构，计划内设 table 指明表名。脚本只读查询，audit.json 记录实际 SQL、列、原行、行序、摘要及排除原因。SQLite 记录号是本次查询顺序，追溯需同时使用业务键。快照间比对保留重复次数。

- 可选 encoding 默认 utf-8-sig，delimiter 默认按后缀。保留标识符文本，不替换未声明的字典别名。每个输入数值列须已统一单位。仅在确有依据时用适配脚本转换，并带上代码与原键。
- key 是主键列数组。无真实主键用 []，不把相同测值擅自当成重复。提供键时，整行相同的同键重复保留首次，冲突同键整组隔离。默认排除分析必需列的空白、空值、非有限或非数字测量。missing 可列额外缺失码字符串。缺失与重复原因可重叠，按实际排除行计数。
- group 选分类列，order 是完整有效组的字符串标签顺序，组数应与计划一致。没有 group 则作为整体。clean.csv 的 _record 对应 audit.json 的 record。audit 中重复统计覆盖所有列，不代表都已删除。全空、字段不符、编码错误或连接失败需校对字典并在新目录重跑。
- 可选 join 仅适用同一库的多对一连接，例如 {"table":"design","left":"sample_id","right":"specimen","columns":{"arm":"cohort"}}。右表键必须唯一，左表每行能配对。columns 指定右表原列到新列的映射。复杂过滤、多对多、单位换算需另存实际适配代码。
- contract.py 只初筛常见顶层字段与输出路径。完整 JSON 语义、工单及嵌套约束仍须逐项复核。修改版本后重新执行最小样例，并核对预期数值。

## 图件审查

使用 Matplotlib 的无显示器后端。建议 Python 3.11+、NumPy、Matplotlib 3.6+、Pillow，推荐加 PyMuPDF 读取 PDF，实际版本记录在导出报告。有安装权限时可在隔离环境运行 python -m pip install numpy matplotlib pillow pymupdf，受限环境用已有库。

计划字段 kind 选择 group 或 scatter，y 是测量列，unit 为所用单位，ylabel 与 xlabel 为显示标题。mm 为宽高毫米数组，dpi 为位图分辨率，font 可指定本地已经安装的字体族。首选给出准确物理尺寸。未指定时用 154 × 96 mm、400 dpi，仅为通用起点，不代表符合指定期刊。

- group 显示个体点与均值。左侧横向偏移是确定性的排布，没有数值意义。右侧菱形为均值，interval 可选 sd、se 或 none。样本标准差用 n−1 分母，均值标准误为该标准差除以 √n，解释为标准误时需确认独立性。n=1 不绘误差。marks.csv 列出组名、n、均值、上下端点和源记录号。
- scatter 另设 x、xunit，展示全部有效配对观测。分组同时用颜色和形状编码。重合点可能相互遮挡。marks.csv 是所绘坐标。两种图均提供 points.csv 逐点溯源，脚本检查 Matplotlib 中的真实点位。IQR 提示用于复核，未自动删值。
- PNG 重新解码，要求与目标像素差不超约 1 像素，DPI 允许文件编码舍入。PDF 默认用 TrueType 输出。若有 PyMuPDF，渲染 preview.png 并读取页面、字体流大小、图像和矢量对象数。未提供该库时只检查 PDF 文件头，rendered=false，须另行渲染检查。export.json 记录证据。图注默认用英文，必须按真实分析补上采样单位、来源及局限。
- 最多 6 个系列，只支持线性尺度与数值列。过长标题、标签交叠、字体缺字、类别过多时请逐项复核并改布局或分面。只在术语已核实时换语言。多面板、时间缺口、聚合区间或额外格式按工单扩展代码。自动检查不能证明整图无碰撞或出版合规。
