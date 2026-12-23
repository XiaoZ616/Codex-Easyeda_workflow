"""文件名称：mcp_server.py
功能说明：通过官方 MCP stdio 协议暴露 EDA 采集、查询和审查工具。
主要输入：MCP JSON-RPC 请求、项目配置、快照 ID 与审查草稿。
主要输出：结构化 JSON 工具结果和结构化错误。
外部依赖：官方 mcp Python SDK 及本工程模块。
副作用：会话与采集工具调用 EDA，审查工具会写入记录和报告。
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import json
import logging
import sys
import time
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from . import capture as acquisition
from . import listing
from .cli_adapter import CliAdapter, CliError, probe_has_failures
from .config import Config, load_config
from .query import SnapshotQuery
from .review import ReviewStore


LOGGER = logging.getLogger("eda_workflow.mcp")
SERVER = MCPServer(name="eda-workflow", version="0.1.0", log_level="WARNING")


def _json(value: Any) -> dict[str, Any]:
    return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False, default=str))


def _error(error: Exception) -> dict[str, Any]:
    LOGGER.warning("MCP tool failed: %s", error)
    return {
        "ok": False,
        "error": {"type": type(error).__name__, "message": str(error)},
    }


def _config(path: str | None = None, *, allow_unbound: bool = False) -> Config:
    return load_config(Path(path) if path is not None else None, allow_unbound=allow_unbound)


def _query(snapshot_id: str, config_path: str | None = None) -> SnapshotQuery:
    config = _config(config_path)
    query = SnapshotQuery.from_directory(config.data_directory, snapshot_id)
    snapshot = query.snapshot
    if (
        snapshot["project"]["uuid"] != config.expected_project_uuid
        or Path(snapshot["project_path"]) != config.project_path
    ):
        raise ValueError("快照工程身份不匹配，请核对配置。")
    return query


def _store(snapshot_id: str, config_path: str | None = None) -> ReviewStore:
    config = _config(config_path)
    return ReviewStore(
        config.data_directory,
        snapshot_id,
        config.expected_project_uuid,
        config.project_path,
    )


def _call(fn: Callable[[], Any]) -> dict[str, Any]:
    try:
        return {"ok": True, "result": _json(fn())}
    except Exception as error:
        return _error(error)


@SERVER.tool(description="Check the configured EDA bridge. Inspect connected, versionMatch and resultChannel.")
def doctor(config_path: str | None = None):
    def run():
        response = CliAdapter(_config(config_path, allow_unbound=True)).doctor()
        info = response.get("value", response)
        if not isinstance(info, dict) or not isinstance(info.get("connected"), bool):
            raise CliError("诊断结果缺少连接状态，请检查 CLI 版本。")
        fields = ("connected", "bridgeVersion", "versionMatch", "resultChannel", "durationMs")
        return {key: info[key] for key in fields if key in info}

    return _call(run)


@SERVER.tool(description="List EDA sessions. Only use a sessionId with matches_project=true.")
def list_sessions(config_path: str | None = None):
    def run():
        config = _config(config_path, allow_unbound=True)
        return {"sessions": acquisition.list_sessions(config, CliAdapter(config))}

    return _call(run)


def _wait_for_session(config: Config, session: str) -> bool:
    # The editor can return a session ID before its bridge accepts requests.
    deadline = time.monotonic() + min(15.0, config.timeout_seconds)
    while (remaining := deadline - time.monotonic()) > 0:
        try:
            response = CliAdapter(replace(config, timeout_seconds=remaining)).doctor()
            info = response.get("value", response)
            remaining = deadline - time.monotonic()
            if remaining > 0 and isinstance(info, dict) and info.get("connected") is True:
                adapter = CliAdapter(replace(config, timeout_seconds=remaining))
                acquisition.require_session(config, adapter, session)
                return True
        except (CliError, ValueError):
            pass  # Session registration and the bridge can become available separately.
        time.sleep(max(0, min(0.5, deadline - time.monotonic())))
    return False


@SERVER.tool(description="Open the configured project once. Check ready before using sessionId; retry diagnostics if false.")
def open_project(config_path: str | None = None):
    def run():
        config = _config(config_path, allow_unbound=True)
        response = CliAdapter(config).open_project()
        value = response.get("value", response)
        session = value.get("sessionId") if isinstance(value, dict) else value
        if not isinstance(session, str) or not session:
            raise CliError("打开工程未返回会话 ID，请通过 list_sessions 核对会话。")
        result = {"sessionId": session, "project_path": str(config.project_path),
                  "ready": _wait_for_session(config, session)}
        if not result["ready"]:
            result["message"] = "工程已打开，桥接或会话尚未确认。请重试 doctor 和 list_sessions，确认连接及工程路径后复用此会话。"
        return result

    return _call(run)


@SERVER.tool(description="Verify the session path. Discover the UUID for first-time binding, or verify the configured UUID and return the catalog.")
def get_project_info(session: str, config_path: str | None = None):
    def run():
        config = _config(config_path, allow_unbound=True)
        return acquisition.project_info(config, CliAdapter(config), session)

    return _call(run)


@SERVER.tool(description="Probe object access by switching and restoring tabs. Check status before capture.")
def probe_project(session: str, config_path: str | None = None):
    def run():
        config = _config(config_path)
        adapter = CliAdapter(config)
        with acquisition.capture_lock(config.data_directory):
            acquisition.require_session(config, adapter, session)
            value = adapter.probe(session)["value"]
        if value.get("projectUuid") != config.expected_project_uuid:
            raise CliError("探测未确认工程身份，请核对工程 UUID、PCB 和会话。")
        return {**value, "status": "partial" if probe_has_failures(value) else "complete"}

    return _call(run)


@SERVER.tool(description="Capture schematics and PCBs from the configured EDA project into a validated snapshot.")
def capture_schematic(session: str, config_path: str | None = None):
    def run_capture():
        config = _config(config_path)
        return acquisition.capture(config, CliAdapter(config), session)

    return _call(run_capture)


@SERVER.tool(description="List snapshots for the configured project, newest first. Use snapshot_id for queries.")
def list_snapshots(offset: int = 0, limit: int = 100, config_path: str | None = None):
    return _call(lambda: listing.list_snapshots(_config(config_path), offset, limit))


@SERVER.tool(description="Return validated snapshot metadata and page summaries.")
def get_snapshot_info(snapshot_id: str, config_path: str | None = None):
    return _call(lambda: _query(snapshot_id, config_path).info())


@SERVER.tool(description="Query a component by designator.")
def query_component(
    snapshot_id: str,
    designator: str,
    page: str | None = None,
    offset: int = 0,
    limit: int = 100,
    fields: list[str] | None = None,
    config_path: str | None = None,
):
    return _call(
        lambda: _query(snapshot_id, config_path).component(
            designator,
            page,
            offset,
            limit,
            fields,
        )
    )


@SERVER.tool(description="Query a pin by internal ID, component, designator, or name.")
def query_pin(
    snapshot_id: str,
    selector: str,
    page: str | None = None,
    number: str | None = None,
    offset: int = 0,
    limit: int = 100,
    fields: list[str] | None = None,
    config_path: str | None = None,
):
    return _call(
        lambda: _query(snapshot_id, config_path).pin(
            selector,
            page,
            offset,
            limit,
            fields,
            number,
        )
    )


@SERVER.tool(description="Query all members of a named net.")
def query_net(
    snapshot_id: str,
    name: str,
    page: str | None = None,
    offset: int = 0,
    limit: int = 100,
    fields: list[str] | None = None,
    config_path: str | None = None,
):
    return _call(
        lambda: _query(snapshot_id, config_path).net(
            name,
            page,
            offset,
            limit,
            fields,
        )
    )


@SERVER.tool(description="Search components, pins, and nets in a snapshot.")
def search_schematic(
    snapshot_id: str,
    query: str,
    kinds: list[str] | None = None,
    page: str | None = None,
    offset: int = 0,
    limit: int = 100,
    fields: list[str] | None = None,
    config_path: str | None = None,
):
    selected_kinds = (
        tuple(kinds) if kinds is not None else ("component", "pin", "net")
    )
    return _call(
        lambda: _query(snapshot_id, config_path).search(
            query,
            selected_kinds,
            page,
            offset,
            limit,
            fields,
        )
    )


@SERVER.tool(description="Return complete type-specific geometry from the analysis snapshot, paginated by page and primitive type.")
def query_geometry(
    snapshot_id: str,
    geometry_type: str,
    page: str,
    offset: int = 0,
    limit: int = 100,
    config_path: str | None = None,
):
    return _call(
        lambda: _query(snapshot_id, config_path).geometry(
            geometry_type,
            page,
            offset,
            limit,
        )
    )


@SERVER.tool(description="Query captured design rules and DRC data for a page.")
def query_rules(
    snapshot_id: str,
    page: str,
    offset: int = 0,
    limit: int = 100,
    fields: list[str] | None = None,
    config_path: str | None = None,
):
    return _call(
        lambda: _query(snapshot_id, config_path).rules(
            page,
            offset,
            limit,
            fields,
        )
    )


@SERVER.tool(description="Record a validated finding against a snapshot.")
def record_finding(
    snapshot_id: str,
    finding: dict[str, Any],
    config_path: str | None = None,
):
    return _call(lambda: _store(snapshot_id, config_path).save(finding))


@SERVER.tool(description="List project findings, optionally by snapshot and electrical_status (pending, fail, pass, not_applicable).")
def list_findings(
    snapshot_id: str | None = None,
    offset: int = 0,
    limit: int = 100,
    config_path: str | None = None,
    electrical_status: str | None = None,
):
    return _call(lambda: listing.list_findings(_config(config_path), snapshot_id, offset, limit, electrical_status))


@SERVER.tool(description="Export the review report for a snapshot.")
def export_review_report(snapshot_id: str, config_path: str | None = None):
    return _call(lambda: _store(snapshot_id, config_path).export())


@SERVER.tool(description="Export an Excel workbook for a snapshot and its validated review findings.")
def export_excel_report(snapshot_id: str, config_path: str | None = None):
    def run():
        from . import excel_report

        return excel_report.export_excel_report(_config(config_path), snapshot_id)

    return _call(run)


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.WARNING, force=True)
    SERVER.run("stdio")


if __name__ == "__main__":
    main()
