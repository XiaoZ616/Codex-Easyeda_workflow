# Codex EasyEDA Workflow

面向嘉立创 EDA 专业版的自动化工程采集与审查工作流。通过 MCP 服务与本地 CLI 封装嘉立创官方接口，将原理图、PCB 及网表数据整理为双层快照，供 AI Agent 执行连接性分析、问题记录与报告导出。

## 项目功能

- **工程会话与绑定**：检查 CLI 与桥接状态、列出活动会话、打开指定 `.eprj3` 工程并校验工程 UUID。
- **探测与采集**：采集原理图、PCB 图页目录、完整网表、几何图元与规则数据。
- **语义查询**：按器件、引脚、网络、图元和规则分页查询整理后的语义层数据，保留确定性连接状态与来源引用（`source_refs`）。
- **审查与导出**：记录经过快照引用校验的审查发现，列出历史快照与问题，导出 Markdown 与 Excel 报告。
- **确定性辅助脚本**：提供本地 BOM、位号差异、网络集合、单位换算和分压计算，见 [docs/deterministic.md](docs/deterministic.md)。
- **Skill 驱动多工程**：配合 [skills/easyeda-review/SKILL.md](skills/easyeda-review/SKILL.md)，支持从自然语言工程路径定位 `.eprj3` 并为每个工程生成独立配置。

## 最终输出

工作流内部数据默认保存在项目 `data/` 目录，最终交付文件复制到用户指定的输出目录：

- `data/evidence/<snapshot_id>.json`：原始证据层，保存嘉立创官方采集目录、页面响应及完整网表。
- `data/analysis/<snapshot_id>.json`：语义分析层，保存器件、引脚、网络、独立焊盘、映射问题、几何分组（`geometry_groups`）、规则条目（`rule_items`）及 `source_refs`，通过 `evidence_sha256` 关联原始证据。
- `data/reviews/<snapshot_id>/*.json`：经过快照与引用校验的审查发现源记录。
- `data/reports/<snapshot_id>/review.md`、`review.xlsx`：按快照导出的 Markdown 与 Excel 审查报告。

## 所需人工输入

- **工程路径**：要审查的 `.eprj3` 文件路径（或包含唯一 `.eprj3` 的工程文件夹）。
- **工程身份确认**：首次绑定新工程时，核对 `get_project_info` 返回的工程名称、路径与 `uuid`，并将 `uuid` 写入该工程的独立 TOML 配置。
- **最终交付目录**：导出报告后，由用户指定用于接收最终交付文件的文件夹。
- **设计意图与规范**：涉及电气规范、设计约束或 `pending` 状态的审查结论，需由人工补充或复核。

## 依赖与版本

### 运行环境与服务端依赖

| 组件 | 版本要求 | 说明 |
| :--- | :--- | :--- |
| 操作系统 | Windows (x64) | 依赖 Windows PowerShell 与 `lceda-pro.exe` |
| PowerShell | >= 5.1 | 用于运行 `setup-env.ps1` 等脚本 |
| Python | >= 3.11 | 项目声明于 `pyproject.toml` |
| `eda-workflow` | 0.1.0 | 当前源码版本，提供 `easyeda-mcp` 与 `easyeda-check` 入口 |
| `mcp` | >= 2.4.0, < 3 | MCP stdio 服务端依赖 |
| `openpyxl` | >= 3.1.5, < 4 | Excel 报告导出依赖 |
| `setuptools` | >= 64 | 构建系统依赖 |

环境可以运行项目根目录的'setup-env.ps1'进行安装

### 客户端要求

- **嘉立创 EDA 专业版**：需安装桌面客户端并确保 `lceda-pro.exe` 可调用（位于 `PATH` 中，或在配置文件 `cli_path` 中指定完整路径）。仓库未限定最低客户端版本号，实际兼容情况以本机安装版本为准。
- **MCP 客户端**：支持 stdio 方式启动本地 MCP 服务的客户端（如 Codex）。客户端可直接启动 `.venv\Scripts\easyeda-mcp.exe`，参数留空。

## 项目架构

```text
Codex-Easyeda_workflow/
├── config/                  # 默认配置模板与工程配置
├── data/                    # 工作流内部数据（新采集自动生成）
│   ├── evidence/            # 原始证据层快照
│   ├── analysis/            # 语义分析层快照（MCP 查询入口）
│   ├── snapshots/           # 兼容只读的历史 v1 快照
│   ├── reviews/             # 审查发现 JSON 记录
│   └── reports/             # 导出的 Markdown / Excel 报告
├── docs/                    # 补充说明（如确定性脚本用法）
├── scripts/                 # 运行时入口脚本
├── server/                  # 预留的独立版打包目录
├── skills/easyeda-review/   # 配套 Codex Skill、参考文档与配置模板
├── src/eda_workflow/        # 核心源码（MCP 服务、CLI 适配、采集、查询、审查、导出）
│   ├── collect_page.js      # 页面数据采集脚本
│   └── read_probe.js        # 工程探测脚本
├── pyproject.toml           # 项目元数据与依赖声明
├── setup-env.ps1            # 源码环境安装与校验脚本
└── build-runtime.ps1        # 独立版构建脚本
```

**数据流**：

1. MCP 服务通过 `cli_adapter.py` 调用 `lceda-pro.exe`，运行探测与采集脚本。
2. 采集完成后先写入 `data/evidence/<snapshot_id>.json`，再生成并发布 `data/analysis/<snapshot_id>.json`。
3. 所有 MCP 查询、审查校验与报告导出统一读取语义分析层，避免 Agent 直接猜测原始字段。

## 安装步骤

### 1. 创建虚拟环境并安装依赖

在仓库根目录打开 PowerShell：

```powershell
.\setup-env.ps1
```

如需指定 Python 解释器路径：

```powershell
.\setup-env.ps1 -Python "C:\Path\To\python.exe"
```

校验环境与依赖是否就绪：

```powershell
.\setup-env.ps1 -CheckOnly
& .\.venv\Scripts\easyeda-check.exe
```

### 2. 配置 MCP 客户端

在 MCP 客户端中以 stdio 模式注册服务：

- **Command**：`<仓库绝对路径>\.venv\Scripts\easyeda-mcp.exe`
- **Args**：留空
- **环境变量（可选）**：`EDA_WORKFLOW_CONFIG`（未指定时默认使用 `config/settings.toml`）

修改源码或环境变量后，重启 MCP 服务即可生效。

### 3. 绑定工程

配置按以下优先级加载：

1. MCP 参数 `config_path` 或 CLI 参数 `--config`
2. 环境变量 `EDA_WORKFLOW_CONFIG`
3. 仓库根目录下的 `config/settings.toml`

推荐使用独立 TOML 管理每个工程（可参考 `skills/easyeda-review/assets/project-config.toml.template`）：

1. 复制模板为工程专属配置文件，将 `expected_project_uuid` 留空 `''`。
2. 设置 `cli_path`（默认 `'lceda-pro.exe'`）、`allowed_root`、`project_path`（`.eprj3` 文件路径）以及 `data_root`、`data_directory`。相对路径以 TOML 文件所在目录为基准。
3. 依次调用 `doctor`、`list_sessions`、`open_project` 和 `get_project_info`。
4. 核对返回的工程名称、路径与 `uuid`，将 `uuid` 填入 `expected_project_uuid` 后再次调用 `get_project_info` 完成绑定。
5. 绑定完成后执行 `probe_project`（确认状态为 `complete`），再执行 `capture_schematic`。

## 注意事项

- **沙箱环境下的 `\LCEDA-Pro\logs` 写入权限问题**：嘉立创 EDA 专业版运行时会向当前 Windows 用户的文档目录（通常为 `%USERPROFILE%\Documents\LCEDA-Pro\logs`）写入日志文件。在受限沙箱环境下调用 `lceda-pro.exe` 时，可能会因无写入权限报错（`EPERM: operation not permitted`）。使用前请确保已为当前用户的 `\LCEDA-Pro\logs` 目录授予写入权限，或在提示提权时批准相关操作。
- **采集期间请勿编辑工程**：采集流程会切换图页并刷新 DRC，编辑操作可能导致快照状态不一致。
- **正确处理 `partial` 状态**：探测或采集返回 `partial` 时，请检查 `errors` 与 `missing_pages`，不要将其作为完整审查结果。
- **区分数据与结论**：`connected` 等状态仅表示网表与连接证据，不能替代完整的电气规范与物理布线复核。
- **环境迁移**：Windows 虚拟环境入口脚本包含绝对路径，移动仓库目录后请重新运行 `.\setup-env.ps1` 重建 `.venv`。
- **打包说明**：Windows x64 独立版暂未默认发布，当前通过 `.venv` 源码环境运行，`server/` 目录与 `build-runtime.ps1` 保留供后续构建使用。
