"""文件名称：capture.py
功能说明：串行采集官方原理图和 PCB 页面，记录部分失败并发布统一快照。
主要输入：已验证配置、官方 CLI 适配器与会话 ID。
主要输出：独立快照身份、统计信息和保存路径。
外部依赖：Python 标准库、collect_page.js 和官方 CLI/API。
副作用：创建数据目录和排他锁，调用 EDA、切换并恢复图页、执行 DRC、写快照。
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import uuid
from .cli_adapter import CliError
from .snapshot import netlist_component_count, normalize_page, publish_layers, separate_layers


def now():
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def capture_lock(directory):
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "capture.lock"
    try:
        descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError as error:
        raise ValueError("采集锁已存在，请等待当前采集结束；异常退出后先核对锁内 PID 和 EDA 活动再移除锁。") from error
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            json.dump({"pid": os.getpid(), "started_at": now()}, stream)
        yield
    finally:
        path.unlink(missing_ok=True)


def catalog_documents(catalog):
    return [(kind, document) for kind, key in (("schematic", "pages"), ("pcb", "pcbs"))
            for document in catalog[key]]


def list_sessions(config, adapter):
    sessions = adapter.call(["session", "list"])["value"]
    if not isinstance(sessions, list):
        raise CliError("会话列表格式无效，请检查 CLI 版本。")
    result = []
    for item in sessions:
        path = item.get("path")
        result.append({
            "sessionId": item["sessionId"], "path": path, "origin": item.get("origin"),
            "matches_project": bool(path) and Path(path).resolve() == config.project_path,
        })
    return result


def require_session(config, adapter, session):
    selected = [item for item in list_sessions(config, adapter) if item["sessionId"] == session]
    if not session or len(selected) != 1 or not selected[0]["matches_project"]:
        raise ValueError("会话工程路径不匹配，请使用配置工程对应的会话。")


def read_catalog(config, adapter, session, code):
    args = {"expectedProjectUuid": config.expected_project_uuid, "kind": "catalog"}
    catalog = adapter.invoke(session, code, args)["value"]
    if catalog["project"]["uuid"] != config.expected_project_uuid:
        raise ValueError("工程身份不匹配，请核对配置及会话。")
    return catalog


def project_info(config, adapter, session):
    require_session(config, adapter, session)
    if not config.expected_project_uuid:
        code = """
        const project = await eda.dmt_Project.getCurrentProjectInfo();
        return {uuid: project?.uuid, name: project?.friendlyName || project?.name};
        """
        project = adapter.invoke(session, code, {}).get("value")
        identity = project.get("uuid") if isinstance(project, dict) else None
        if not isinstance(identity, str) or not identity.strip():
            raise CliError("未取得工程 UUID，请核对工程和会话后重试。")
        return {
            "sessionId": session, "project_path": str(config.project_path),
            "project": {"uuid": identity, "name": project.get("name")},
            "binding_required": True,
            "message": "请核对工程路径和名称，将 project.uuid 填入当前配置的 expected_project_uuid 后重试。",
        }
    code = Path(__file__).with_name("collect_page.js").read_text(encoding="utf-8")
    catalog = read_catalog(config, adapter, session, code)
    return {"sessionId": session, "project_path": str(config.project_path), **catalog}


def capture(config, adapter, session):
    with capture_lock(config.data_directory):
        require_session(config, adapter, session)
        code = Path(__file__).with_name("collect_page.js").read_text(encoding="utf-8")
        base_args = {"expectedProjectUuid": config.expected_project_uuid}
        started = now()
        catalog = read_catalog(config, adapter, session, code)
        documents = catalog_documents(catalog)
        expected = [kind + "/" + doc["uuid"] for kind, doc in documents]
        if not expected or len(expected) != len(set(expected)):
            raise ValueError("工程目录为空或存在重复页面，请检查官方目录。")
        snapshot = {"format_version": 1, "snapshot_id": str(uuid.uuid4()),
                    "project": catalog["project"], "project_path": str(config.project_path),
                    "started_at": started, "finished_at": None,
                    "catalog_start": catalog, "catalog_end": None,
                    "expected_pages": expected, "missing_pages": [], "pages": [], "errors": [],
                    "consistency": {"atomic_editor_read": False,
                                    "method": "serial API reads and before/after catalog comparison",
                                    "manual_check": "采集期间停止编辑，核对页面清单和器件/网络数量，必要时重新采集比对。"}}
        captured_pages = []
        for kind, document in documents:
            page_id = kind + "/" + document["uuid"]
            try:
                raw = adapter.invoke(session, code, {**base_args, "kind": kind,
                                                     "document": document})["value"]
                current = raw.get("document") or {}
                if (current.get("uuid") != document["uuid"] or raw.get("kind") != kind
                        or current.get("parentProjectUuid") != config.expected_project_uuid):
                    raise ValueError("采集响应缺少目标页面身份，请核对 EDA 活动页面。")
                captured_pages.append({"id": page_id, "kind": kind, "raw": raw})
                page = normalize_page(kind, document, {**raw, "errors": list(raw.get("errors", []))})
                snapshot["pages"].append(page)
                snapshot["errors"].extend({"page_id": page_id, **e} for e in page["raw"].get("errors", []))
            except (CliError, ValueError, KeyError, TypeError, AttributeError) as error:
                snapshot["missing_pages"].append(page_id)
                snapshot["errors"].append({"page_id": page_id, "operation": "capture_page",
                                           "message": str(error)})
                if isinstance(error, CliError):
                    snapshot["missing_pages"].extend(expected[expected.index(page_id) + 1:])
                    break
        try:
            end = adapter.invoke(session, code, {**base_args, "kind": "catalog"})["value"]
            snapshot["catalog_end"] = end
            if end != catalog:
                snapshot["errors"].append({"operation": "consistency_check",
                                           "message": "采集前后工程目录发生变化，请停止编辑后重新采集。"})
        except (CliError, ValueError, KeyError) as error:
            snapshot["errors"].append({"operation": "catalog_end", "message": str(error)})
        snapshot["finished_at"] = now()
        snapshot["status"] = "partial" if snapshot["errors"] else "complete"
        evidence, analysis = separate_layers(snapshot, captured_pages)
        destination = publish_layers(config.data_directory, evidence, analysis)
        return snapshot_info(analysis, destination)


def snapshot_info(snapshot, path=None):
    return {"snapshot_id": snapshot["snapshot_id"], "status": snapshot["status"],
            "project_uuid": snapshot["project"]["uuid"],
            "started_at": snapshot["started_at"], "finished_at": snapshot["finished_at"],
            "path": str(path) if path else None, "missing_pages": snapshot["missing_pages"],
            "errors": snapshot["errors"],
            "pages": [{"id": p["id"], "status": p["status"],
                       "components": len(p["components"]), "pins": len(p["pins"]),
                       "nets": len(p["nets"]),
                       "standalone_pads": len(p.get("standalone_pads", [])),
                       "netlist_components": netlist_component_count(p),
                       "mapping_issues": len(p["mapping_issues"])} for p in snapshot["pages"]]}
