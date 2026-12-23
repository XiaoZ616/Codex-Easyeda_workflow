# 本地确定性脚本

源码环境安装后，在工作流目录调用以下命令。请求是 UTF-8 JSON 对象，字段对应 Python 函数关键字参数。成功向 stdout 输出 JSON，退出码为 0，输入或文件错误向 stderr 输出信息，退出码为 1。文件路径相对于当前工作目录。

```powershell
& .\.venv\Scripts\python.exe -B -m eda_workflow.deterministic <operation> <request.json>
& .\.venv\Scripts\python.exe -B -m unittest discover -s tests -v
```

| operation | Python 接口及请求字段 |
| --- | --- |
| `bom-csv` | `parse_bom_csv(path, encoding=None)` |
| `designator-diff` | `designator_diff(left, right)`，两边均为位号字符串数组 |
| `net-member-diff` | `net_member_diff(left, right)`，两边均为 `[器件身份, 引脚身份]` 数组 |
| `convert-unit` | `convert_unit(value, target_unit)` |
| `voltage-divider` | `voltage_divider(vin, r1, r2)` |
| `normalize-page` | `normalize_local_page(kind, document, raw)` |

以上函数与 `read_json(path)` 均可从 `eda_workflow.deterministic` 导入。例如将以下内容写入 `request.json`，执行 `voltage-divider request.json`。返回的 `value` 是十进制字符串，`unit` 为 `V`，此例电压数值为 2。

```json
{"vin":"12 V","r1":"10 kΩ","r2":"2 kΩ"}
```

## 输入与算法边界

- JSON 复用 Python 标准库解析，拒绝重复键、NaN、Infinity 和浮点溢出，保留常规整数及浮点 JSON 类型。
- CSV 的 UTF-8、UTF-16、UTF-32 BOM 优先于显式编码，带 BOM 内容严格解码。无 BOM 且指定 `encoding` 时只采用指定编码。其余情况同时严格尝试 UTF-8、CP932、GB18030，成功候选解码为不同文本即报歧义，需要调用者显式选择编码。ASCII 等候选文本相同时返回候选列表及第一项编码。显式编码支持 Python codec 名称与别名。
- CSV 使用逗号、双引号和标准双引号转义，支持引号内逗号与换行，保留字段原文。要求非空且唯一的列名，各记录字段数与表头一致，拒绝 NUL 和不完整引号。返回 `encoding`、`encoding_candidates`、`columns`、`rows`。位号列由调用者选取，组合位号如 `R1,R2` 需先按实际 BOM 约定展开。
- 位号使用 Counter 多重集合相减，返回 `equal`、`left_only`、`right_only`，后两者为位号到缺失数量的字典。比较保留大小写、空格及重复项，字符串数组中的空白项会报错。
- 网络成员按二元组集合比较，忽略重复成员，返回两边独有成员的排序数组。调用者须提供同一比较范围内的稳定器件身份和物理引脚身份，跨页身份可使用完整页面路径。网名选择、跨板映射与独立焊盘身份由调用者确定。
- 单位支持 `V`、`A`、`Ω`、`ohm`、`F`、`H`、`Hz`、`s`、`W`，以及 `p`、`n`、`u`、`µ`、`μ`、`m`、`k`、`M`、`G` 前缀。前缀大小写敏感。数值须带单位，可有符号、小数和科学计数法，要求量纲一致。数值文本最多 128 字符，十进制指数绝对值最多 1000。`4k7` 等器件简写需先转换为 `4.7kΩ`。单位换算接受有限负数。
- 计算使用 50 位有效数字的 Decimal 局部上下文。分压按 `Vout = Vin * R2 / (R1 + R2)` 计算理想空载输出，R1 连接输入与输出，R2 连接输出与地。Vin 必须为电压，R1、R2 必须为正电阻，可接受负输入电压。负载、容差和功耗分析需另行计算。
- `normalize_local_page` 深拷贝输入后复用 `snapshot.normalize_page()`，输入结构沿用采集原始 `kind`、`document`、`raw`。同一 uniqueId 的多个子符号在子部件名非空且互异、位号相同时可映射同一网表器件。输出保留各图元和引脚证据，物理器件分组可用 `netlist_component_key`，歧义映射需先处理。

## Excel 与现有工作流

Excel 沿用 `eda_workflow.excel_report.export_excel_report(config, snapshot_id)` 和现有 MCP `export_excel_report`，从现有快照及审查记录生成报告。原 CLI 的 `export-review-report` 导出 Markdown。语义快照通过 `snapshot.load_analysis()` 读取并校验，历史版本 1 文件也可读取。新增本地模块在源码环境运行，独立版待确认后再打包并验收。
