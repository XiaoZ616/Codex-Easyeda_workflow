"""文件名称：__main__.py
功能说明：提供连接、采集、固定快照查询及审查记录和报告入口。
主要输入：配置路径、子命令、会话或快照 ID、查询参数及审查草稿路径。
主要输出：JSON 结果；失败时标准错误和非零退出码。
外部依赖：Python 标准库、官方 CLI。
副作用：按子命令启动 CLI、打开工程、切换并恢复图页、刷新 DRC，或写入快照、审查记录与报告。
"""
import argparse
import json
from pathlib import Path
import sys
from .cli_adapter import CliAdapter, CliError, probe_has_failures
from .config import load_config
from .capture import capture, project_info
from .snapshot import load_analysis
from .query import SnapshotQuery
from .review import ReviewStore


def main() -> int:
    parser = argparse.ArgumentParser(description="嘉立创数据采集、固定快照查询及审查工具")
    parser.add_argument("--config", type=Path, help="配置路径，默认使用 EDA_WORKFLOW_CONFIG 或 config/settings.toml")
    parser.add_argument("operation", choices=["doctor", "open", "project-info", "probe", "capture", "snapshot-info",
                                               "query-component", "query-pin", "query-net",
                                               "search", "query-geometry", "query-rules", "query-cross-board",
                                               "record-finding", "export-review-report"])
    parser.add_argument("--session")
    parser.add_argument("--snapshot")
    parser.add_argument("--finding-file", type=Path)
    parser.add_argument("--page")
    parser.add_argument("--designator")
    parser.add_argument("--selector")
    parser.add_argument("--number")
    parser.add_argument("--net")
    parser.add_argument("--query")
    parser.add_argument("--kind", action="append")
    parser.add_argument("--geometry-type")
    parser.add_argument("--offset", type=int, default=0)
    parser.add_argument("--limit", type=int, default=100)
    parser.add_argument("--field", action="append")
    arguments = parser.parse_args()
    try:
        config = load_config(arguments.config, allow_unbound=arguments.operation in {"doctor", "open", "project-info"})
        adapter = CliAdapter(config)
        if arguments.operation in {"record-finding", "export-review-report"}:
            if not arguments.snapshot:
                parser.error("审查操作需要 --snapshot UUID。")
            store = ReviewStore(config.data_directory, arguments.snapshot,
                                config.expected_project_uuid, config.project_path)
            if arguments.operation == "record-finding":
                if not arguments.finding_file:
                    parser.error("record-finding 需要 --finding-file JSON草稿路径。")
                try:
                    draft = json.loads(arguments.finding_file.read_text(encoding="utf-8-sig"))
                except (OSError, ValueError) as error:
                    raise ValueError(f"读取审查草稿失败 {arguments.finding_file}，请核对文件权限及 JSON 格式。错误 {error}") from error
                result = store.save(draft)
            else:
                result = store.export()
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0
        if arguments.operation == "capture":
            if not arguments.session:
                parser.error("capture 需要 --session。")
            result = capture(config, adapter, arguments.session)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 2 if result["status"] == "partial" else 0
        query_operations = {"snapshot-info", "query-component", "query-pin", "query-net", "search",
                            "query-geometry", "query-rules", "query-cross-board"}
        if arguments.operation in query_operations:
            if not arguments.snapshot:
                parser.error("快照查询需要 --snapshot UUID。")
            snapshot = load_analysis(config.data_directory, arguments.snapshot)
            if snapshot["project"]["uuid"] != config.expected_project_uuid or Path(snapshot["project_path"]) != config.project_path:
                raise ValueError("快照工程身份不匹配，请核对配置。")
            if arguments.operation == "snapshot-info":
                result = SnapshotQuery(snapshot).info()
            else:
                query = SnapshotQuery(snapshot)
                if arguments.operation == "query-component":
                    result = query.component(arguments.designator, arguments.page, arguments.offset, arguments.limit, arguments.field)
                elif arguments.operation == "query-pin":
                    result = query.pin(arguments.selector, arguments.page, arguments.offset, arguments.limit,
                                       arguments.field, arguments.number)
                elif arguments.operation == "query-net":
                    result = query.net(arguments.net, arguments.page, arguments.offset, arguments.limit, arguments.field)
                elif arguments.operation == "search":
                    result = query.search(arguments.query, arguments.kind or ("component", "pin", "net"),
                                          arguments.page, arguments.offset, arguments.limit, arguments.field)
                elif arguments.operation == "query-geometry":
                    if not arguments.geometry_type:
                        parser.error("query-geometry 需要 --geometry-type。")
                    if arguments.field:
                        parser.error("query-geometry 返回完整图元，不接受 --field。")
                    result = query.geometry(arguments.geometry_type, arguments.page, arguments.offset,
                                            arguments.limit)
                elif arguments.operation == "query-rules":
                    result = query.rules(arguments.page, arguments.offset, arguments.limit, arguments.field)
                else:
                    result = query.cross_board(arguments.designator, arguments.net, arguments.offset,
                                               arguments.limit, arguments.field)
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 2 if result.get("status") == "partial" else 0
        if arguments.operation == "project-info":
            if not arguments.session:
                parser.error("project-info 需要 --session，请先运行 open 获取会话 ID。")
            response = project_info(config, adapter, arguments.session)
        elif arguments.operation == "probe":
            if not arguments.session:
                parser.error("probe 需要 --session，请先运行 open 获取会话 ID。")
            response = adapter.probe(arguments.session)
        elif arguments.operation == "open":
            response = adapter.open_project()
        else:
            response = adapter.doctor()
        print(json.dumps(response, ensure_ascii=False, indent=2))
        if arguments.operation == "probe":
            value = response.get("value", {})
            if probe_has_failures(value):
                return 2
        return 0
    except (OSError, ValueError, KeyError, CliError) as error:
        print(str(error), file=sys.stderr)
        return 1


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure") and not sys.stdout.isatty():
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
