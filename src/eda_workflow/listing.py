"""按工程身份只读列举快照和已校验的审查记录。"""
from datetime import datetime
from pathlib import Path

from .query import SnapshotQuery
from .review import ProjectMismatch, ReviewStore, validate_electrical_status
from .snapshot import load_snapshot


def _entries(directory):
    if directory.resolve() != directory.absolute():
        raise ValueError("列表目录被链接重定向，请检查数据目录。")
    try:
        return sorted(directory.iterdir())
    except FileNotFoundError:
        return []


def _page(config, items, errors, offset, limit):
    selected = items[offset:offset + limit]
    return {
        "project_uuid": config.expected_project_uuid,
        "project_path": str(config.project_path),
        "status": "partial" if errors else "ok",
        "errors": errors,
        "matched_count": len(items),
        "returned_count": len(selected),
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(selected) < len(items),
        "items": selected,
    }


def list_snapshots(config, offset=0, limit=100):
    SnapshotQuery._validate_page_args(offset, limit)
    directory = config.data_directory / "analysis"
    legacy_directory = config.data_directory / "snapshots"
    items = []
    errors = []
    paths = {path.stem: path for root in (legacy_directory, directory)
             for path in _entries(root) if path.suffix.lower() == ".json"}
    for path in paths.values():
        try:
            snapshot = load_snapshot(path.parent, path.stem)
            if (snapshot["project"]["uuid"] != config.expected_project_uuid
                    or Path(snapshot["project_path"]) != config.project_path):
                continue
            finished = datetime.fromisoformat(snapshot["finished_at"])
            if finished.utcoffset() is None:
                raise ValueError("缺少采集时区。")
            items.append({
                "snapshot_id": snapshot["snapshot_id"], "path": str(path),
                "started_at": snapshot["started_at"], "finished_at": snapshot["finished_at"],
                "status": snapshot["status"], "page_count": len(snapshot["pages"]),
                "missing_pages": snapshot["missing_pages"], "error_count": len(snapshot["errors"]),
            })
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            errors.append({"file": path.name, "message": f"快照读取或校验失败 ({type(error).__name__})。"})
    items.sort(key=lambda row: (datetime.fromisoformat(row["finished_at"]), row["snapshot_id"]), reverse=True)
    return {"directory": str(directory), **_page(config, items, errors, offset, limit)}


def list_findings(config, snapshot_id=None, offset=0, limit=100, electrical_status=None):
    SnapshotQuery._validate_page_args(offset, limit)
    if electrical_status is not None:
        validate_electrical_status(electrical_status)
    # 仅遍历有审查目录的快照，避免加载未审查的大型采集文件。
    if snapshot_id is None:
        ids = [path.name for path in _entries(config.data_directory / "reviews") if path.is_dir()]
    else:
        ids = [snapshot_id]
    items = []
    errors = []
    for identity in ids:
        try:
            store = ReviewStore(config.data_directory, identity, config.expected_project_uuid, config.project_path)
            records = store.records()
        except ProjectMismatch:
            if snapshot_id is not None:
                raise
            continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            if snapshot_id is not None:
                raise
            errors.append({"snapshot_id": identity, "message": f"快照或审查记录校验失败 ({type(error).__name__})。"})
            continue
        for record in records:
            finding = record["finding"]
            if electrical_status is not None and finding["electrical_status"] != electrical_status:
                continue
            items.append({
                "snapshot_id": identity, "snapshot_status": store.snapshot["status"],
                "record_id": record["record_id"], "created_at": record["created_at"],
                "title": finding["title"], "electrical_status": finding["electrical_status"],
                "analysis": finding["analysis"], "pending_questions": finding["pending_questions"],
                "reference_validation": record["reference_validation"],
            })
    items.sort(key=lambda row: (datetime.fromisoformat(row["created_at"]), row["record_id"]), reverse=True)
    return {"snapshot_id": snapshot_id, "electrical_status": electrical_status,
            **_page(config, items, errors, offset, limit)}
