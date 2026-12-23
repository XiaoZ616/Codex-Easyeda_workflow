"""将指定快照和经校验的审查记录导出至 reports/<snapshot_id>/review.xlsx。"""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import tempfile

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .config import Config
from .review import ReviewError, ReviewStore
from .snapshot import digest


STATUS = {"pass": "通过", "fail": "未通过", "pending": "待确认", "not_applicable": "不适用",
          "complete": "完整", "partial": "采集不完整"}


def _utc(timestamp):
    return datetime.fromisoformat(timestamp).astimezone(timezone.utc).replace(tzinfo=None)


def _sheet(workbook, name, headers, widths, rows):
    sheet = workbook.create_sheet(name)
    sheet.freeze_panes = "B2"
    for column, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.append(headers)
    sheet.row_dimensions[1].height = 23
    for cell in sheet[1]:
        cell.font = Font(name="Microsoft YaHei", size=10, bold=True, color="163A53")
        cell.fill = PatternFill("solid", fgColor="DBEAF1")
        cell.alignment = Alignment(horizontal="center", vertical="center")
    for row, values in enumerate(rows, 2):
        for column, value in enumerate(values, 1):
            cell = sheet.cell(row, column)
            if isinstance(value, str):
                value = ILLEGAL_CHARACTERS_RE.sub(lambda m: f"\\u{ord(m[0]):04x}", value)
                if len(value.encode("utf-16-le")) > 65534:
                    raise ReviewError(f"{name} {cell.coordinate} 超出 Excel 单元格长度上限，请使用 Markdown 报告。")
                cell.value = value
                # 位号、网络名和审查文本均为原始数据，包含等号时也按文本存储。
                cell.data_type = "s"
            else:
                cell.value = value
            cell.font = Font(name="Microsoft YaHei", size=10, color="203040")
            cell.alignment = Alignment(wrap_text=True, vertical="center")
            if isinstance(value, datetime):
                cell.number_format = "yyyy-mm-dd hh:mm:ss"
    if sheet.max_row > 1:
        sheet.auto_filter.ref = sheet.dimensions


def _build(snapshot, records, source):
    workbook = Workbook()
    workbook.remove(workbook.active)
    project = snapshot["project"]
    summary = [
        ("工程名称", project.get("friendlyName") or project.get("name") or project["uuid"]),
        ("采集状态", STATUS[snapshot["status"]]),
        ("审查记录数", len(records)),
        ("采集完成时间（UTC）", _utc(snapshot["finished_at"])),
        ("报告生成时间（UTC）", _utc(source["generated_at"])),
        ("工程 UUID", project["uuid"]),
        ("快照 ID", source["snapshot_id"]),
        ("快照 SHA-256", source["snapshot_sha256"]),
        ("审查记录 SHA-256", source["source_sha256"]),
    ]
    summary.extend(("缺失页面", page) for page in snapshot["missing_pages"])
    summary.extend(("采集异常", json.dumps(error, ensure_ascii=False)) for error in snapshot["errors"])
    _sheet(workbook, "工程概览", ["项目", "内容"], [26, 84], summary)
    pages = ((page["document"].get("name"), page["kind"], STATUS[page["status"]],
              len(page["components"]), len(page["pins"]), len(page["nets"]),
              len(page["mapping_issues"]), page["id"]) for page in snapshot["pages"])
    _sheet(workbook, "页面清单", ["页面", "类型", "采集状态", "器件数", "引脚数", "网络数", "映射异常数", "页面 ID"],
           [24, 16, 18, 12, 12, 12, 16, 40], pages)
    findings, observations, basis = [], [], []
    for record in records:
        finding = record["finding"]
        record_id = record["record_id"]
        findings.append((finding["title"], STATUS[finding["electrical_status"]], finding["analysis"],
                         "\n".join(finding["pending_questions"]), _utc(record["created_at"]), record_id))
        for obj in finding["observations"]:
            for field in obj["values"]:
                observations.append((record_id, obj["page_id"], obj["kind"], obj["id"],
                                     json.dumps(field["path"], ensure_ascii=False),
                                     json.dumps(field["value"], ensure_ascii=False)))
        for entry in finding["basis"]:
            basis.append((record_id, entry["kind"], entry["source"], entry["locator"], entry["statement"]))
    _sheet(workbook, "审查记录", ["审查事项", "电气结论", "分析", "待确认问题", "记录时间（UTC）", "记录 ID"],
           [32, 14, 52, 40, 24, 44], findings)
    _sheet(workbook, "快照证据", ["记录 ID", "页面 ID", "对象类型", "对象 ID", "字段路径", "观察值（JSON）"],
           [44, 34, 16, 42, 28, 36], observations)
    _sheet(workbook, "判断依据", ["记录 ID", "类型", "来源", "位置", "条款内容"], [44, 24, 32, 26, 56], basis)
    return workbook


def export_excel_report(config: Config, snapshot_id: str) -> dict:
    store = ReviewStore(config.data_directory, snapshot_id, config.expected_project_uuid, config.project_path)
    try:
        with store._lock():
            records = store.records()
            source = {"snapshot_id": snapshot_id, "snapshot_sha256": store.snapshot_sha256,
                      "record_ids": [record["record_id"] for record in records], "record_count": len(records),
                      "source_sha256": digest(records), "generated_at": datetime.now(timezone.utc).isoformat()}
            workbook = _build(store.snapshot, records, source)
            directory = store._directory(store.report_directory)
            destination = store._safe(directory / "review.xlsx")
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=directory, prefix=".pending-", delete=False) as stream:
                    temporary = Path(stream.name)
                    workbook.save(stream)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temporary, store._safe(destination))
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            return {**source, "path": str(destination), "snapshot_status": store.snapshot["status"]}
    except OSError as error:
        raise ReviewError(f"导出 Excel 失败，请关闭已打开的报告并检查目录权限。系统错误 {error}") from error
