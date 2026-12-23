"""文件名称：review.py
功能说明：校验固定快照证据，保存幂等审查记录并生成 Markdown 报告。
主要输入：数据目录、工程身份、快照 ID 和 JSON 审查草稿。
主要输出：不可变审查记录、引用校验结果和报告来源清单。
外部依赖：Python 标准库及本工程 snapshot 模块。
副作用：读取快照与记录，创建目录、排他锁和临时文件，发布记录并替换报告。
"""
from contextlib import contextmanager
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import stat
import tempfile
import uuid

from .snapshot import digest, load_analysis


COLLECTIONS = {"component": "components", "pin": "pins", "net": "nets",
               "standalone_pad": "standalone_pads"}
EXTERNAL_BASIS = {"datasheet", "specification", "design_requirement"}
FINDING_FIELDS = {"snapshot_id", "submission_key", "title", "observations", "basis",
                  "analysis", "electrical_status", "pending_questions"}
RECORD_FIELDS = {"format_version", "record_id", "snapshot_id", "snapshot_sha256",
                 "finding_sha256", "created_at", "reference_validation", "finding", "record_sha256"}


class ReviewError(ValueError):
    """可直接交给 CLI 或协议层显示的审查操作错误。"""


class ProjectMismatch(ReviewError):
    """快照属于其他工程，按工程列举时跳过。"""


def require(condition, message):
    if not condition:
        raise ReviewError(message)


def validate_electrical_status(status):
    require(isinstance(status, str) and status in {"pass", "fail", "pending", "not_applicable"},
            "electrical_status 无效，请使用 pass、fail、pending 或 not_applicable。")


def text_value(value):
    return isinstance(value, str) and bool(value.strip())


def fields(value, expected, label):
    require(isinstance(value, dict) and set(value) == expected,
            f"{label} 字段无效，请按审查格式提供 {sorted(expected)}。")


def json_copy(value):
    """隔离调用方的可变对象，同时拒绝 NaN、Infinity 与非 JSON 值。"""
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, allow_nan=False))
    except (TypeError, ValueError) as error:
        raise ReviewError("审查数据无法编码为合法 JSON，请修正值类型和非有限数值。") from error


def report_text(value):
    """将来源文本作为引用段落显示，避免被解释为代码块或 HTML。"""
    text = str(value).replace("&", "&amp;").replace("<", "&lt;").replace("`", "&#96;")
    return "\n".join("> " + line for line in text.splitlines())


def observation_summary(value):
    """限制复杂观察值的展示体积，保留摘要以便回查源记录。"""
    if isinstance(value, dict):
        keys = "、".join(list(value)[:8])
        return f"对象，共 {len(value)} 个字段（{keys}），SHA-256 {digest(value)}"
    if isinstance(value, list):
        return f"列表，共 {len(value)} 项，SHA-256 {digest(value)}"
    text = str(value) if value is not None else "空值（null）"
    if len(text) > 240:
        return text[:240] + f"…（共 {len(text)} 字符，SHA-256 {digest(value)}）"
    return text


class ReviewStore:
    """一个实例绑定一个已校验快照。保存与导出共享该快照的排他锁。"""

    def __init__(self, data_directory, snapshot_id, expected_project_uuid, expected_project_path):
        self.root = Path(data_directory).absolute()
        self._safe(self.root)
        self.snapshot = load_analysis(self.root, snapshot_id)
        if (self.snapshot["project"]["uuid"] != expected_project_uuid
                or Path(self.snapshot["project_path"]) != Path(expected_project_path)):
            raise ProjectMismatch("审查快照工程身份不匹配，请核对配置 UUID、工程路径和快照 ID。")
        self.snapshot_id = snapshot_id
        self.snapshot_sha256 = digest(self.snapshot)
        self.records_directory = self.root / "reviews" / snapshot_id
        self.report_directory = self.root / "reports" / snapshot_id
        self.objects = {}
        for page in self.snapshot["pages"]:
            self.objects[(page["id"], "page", page["id"])] = page
            for kind, collection in COLLECTIONS.items():
                for item in page.get(collection, []):
                    self.objects[(page["id"], kind, item["id"])] = item

    def _safe(self, path):
        """拒绝链接重定向，检查发生在创建目录和打开文件之前。"""
        path = Path(os.path.abspath(path))
        message = f"审查路径越界或被链接重定向 {path}，请使用配置数据目录内的普通路径。"
        require(path.is_relative_to(self.root), message)
        # 逐级检查已有路径，避免 Windows 对并发创建中的不存在路径解析产生不稳定结果。
        for candidate in (path, *path.parents):
            try:
                metadata = candidate.lstat()
            except FileNotFoundError:
                continue
            require(not stat.S_ISLNK(metadata.st_mode)
                    and not getattr(metadata, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT,
                    message)
        return path

    def _directory(self, path):
        self._safe(path)
        path.mkdir(parents=True, exist_ok=True)
        self._safe(path)
        return path

    @contextmanager
    def _lock(self):
        directory = self._directory(self.records_directory)
        path = self._safe(directory / ".review.lock")
        try:
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as error:
            raise ReviewError(f"审查锁已存在 {path}，请等待后使用原 submission_key 重试。"
                              "异常退出后核对锁内 PID 已结束，再人工移除锁。") from error
        try:
            with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
                json.dump({"pid": os.getpid(), "started_at": datetime.now(timezone.utc).isoformat()}, stream)
            yield
        finally:
            path.unlink(missing_ok=True)

    def validate_finding(self, finding):
        fields(finding, FINDING_FIELDS, "审查草稿")
        require(finding["snapshot_id"] == self.snapshot_id,
                "草稿 snapshot_id 与当前快照不一致，请针对指定快照重新核对观察值。")
        for name in ("submission_key", "title", "analysis"):
            require(text_value(finding[name]), f"审查 {name} 为空或类型无效，请填写非空文本。")
        observations = finding["observations"]
        require(isinstance(observations, list) and bool(observations), "审查 observations 需要至少一个快照观察对象。")
        for observation in observations:
            fields(observation, {"page_id", "kind", "id", "values"}, "观察对象")
            require(all(text_value(observation[name]) for name in ("page_id", "kind", "id")),
                    "观察对象的 page_id、kind、id 需要非空文本，请使用查询返回的完整内部 ID。")
            key = (observation["page_id"], observation["kind"], observation["id"])
            require(key in self.objects, f"快照引用失效 {key}，请查询指定快照并选择存在的页面与内部 ID。")
            values = observation["values"]
            require(isinstance(values, list) and bool(values), f"观察对象 {key} 缺少 values，请列出观察字段。")
            for observed in values:
                fields(observed, {"path", "value"}, "观察字段")
                path = observed["path"]
                require(isinstance(path, list) and all(isinstance(part, str) for part in path),
                        f"观察对象 {key} 的 path 需要字符串数组，空数组表示完整对象。")
                actual = self.objects[key]
                for part in path:
                    require(isinstance(actual, dict) and part in actual,
                            f"观察字段不存在 {key} / {path}，请按快照字段重新查询。")
                    actual = actual[part]
                require(digest(actual) == digest(observed["value"]),
                        f"观察值不匹配 {key} / {path}，请复制指定快照中的实际值并保留 JSON 类型。")
        basis = finding["basis"]
        require(isinstance(basis, list), "审查 basis 需要数组，请列出依据及来源。")
        for entry in basis:
            fields(entry, {"kind", "source", "locator", "statement"}, "判断依据")
            require(all(text_value(value) for value in entry.values()), "判断依据字段需要非空文本，请补充来源、定位及条款。")
            require(entry["kind"] in EXTERNAL_BASIS | {"snapshot"}, "判断依据 kind 无效，请使用文档约定的依据类型。")
        status = finding["electrical_status"]
        validate_electrical_status(status)
        questions = finding["pending_questions"]
        require(isinstance(questions, list) and all(text_value(item) for item in questions),
                "pending_questions 需要非空文本组成的数组。")
        require(status != "pending" or bool(questions), "待确认审查需要填写 pending_questions。")
        require(status not in {"pass", "fail"} or any(entry["kind"] in EXTERNAL_BASIS for entry in basis),
                "电气通过或失败结论缺少手册、规范或设计要求依据，请补充依据或保存为 pending。")

    def _validate_record(self, record, path):
        fields(record, RECORD_FIELDS, f"记录 {path.name}")
        require(type(record["format_version"]) is int and record["format_version"] == 1,
                f"记录版本无效 {path}，请保留文件并核对格式。")
        try:
            identity = str(uuid.UUID(record["record_id"]))
            created = datetime.fromisoformat(record["created_at"])
        except (ValueError, TypeError, AttributeError) as error:
            raise ReviewError(f"记录 ID 或时间无效 {path}，请保留文件并核对来源。") from error
        require(identity == path.stem and created.utcoffset() is not None,
                f"记录身份或时区无效 {path}，请保留文件并核对来源。")
        require(record["snapshot_id"] == self.snapshot_id and record["snapshot_sha256"] == self.snapshot_sha256,
                f"记录快照身份或摘要不匹配 {path}，请使用对应快照。")
        require(record["record_sha256"] == digest({k: v for k, v in record.items() if k != "record_sha256"})
                and record["finding_sha256"] == digest(record["finding"]),
                f"审查记录摘要不匹配 {path}，请保留文件并检查写入或外部修改。")
        self.validate_finding(record["finding"])
        require(digest(record["reference_validation"]) == digest(
                    {"status": "valid", "observation_count": len(record["finding"]["observations"])}),
                f"记录引用校验结果不一致 {path}，请核对记录来源。")

    def records(self):
        """只读列举原子发布的记录，无需创建目录或写锁。"""
        self._safe(self.records_directory)
        return self._records()

    def _records(self):
        try:
            paths = sorted(path for path in self.records_directory.iterdir() if path.suffix.lower() == ".json")
        except FileNotFoundError:
            return []
        records = []
        keys = set()
        for path in paths:
            self._safe(path)
            try:
                record = json_copy(json.loads(path.read_text(encoding="utf-8")))
            except ValueError as error:
                raise ReviewError(f"读取审查记录失败 {path}，请保留文件并检查 JSON 格式。") from error
            self._validate_record(record, path)
            key = record["finding"]["submission_key"]
            require(key not in keys, f"审查 submission_key 重复 {path}，请检查外部写入记录。")
            keys.add(key)
            records.append(record)
        return sorted(records, key=lambda record: (record["created_at"], record["record_id"]))

    def _publish(self, destination, content, replace=False):
        self._safe(destination)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                             dir=destination.parent, prefix=".pending-", suffix=".tmp", delete=False) as stream:
                temporary = Path(stream.name)
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            require(temporary.read_text(encoding="utf-8") == content,
                    f"临时审查文件校验失败 {destination}，请检查磁盘后重试。")
            self._safe(destination)
            if replace:
                os.replace(temporary, destination)
            elif os.name == "nt":
                # Windows 同目录重命名拒绝覆盖已有记录，且无需沙箱的硬链接权限。
                os.rename(temporary, destination)
            else:
                os.link(temporary, destination)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    def save(self, draft):
        finding = json_copy(draft)
        self.validate_finding(finding)
        try:
            with self._lock():
                for record in self._records():
                    if record["finding"]["submission_key"] == finding["submission_key"]:
                        require(record["finding_sha256"] == digest(finding),
                                "submission_key 已用于不同内容，请恢复原内容重试或为新的审查使用新的提交键。")
                        return self._saved_result(record, True)
                record = {"format_version": 1, "record_id": str(uuid.uuid4()), "snapshot_id": self.snapshot_id,
                          "snapshot_sha256": self.snapshot_sha256, "finding_sha256": digest(finding),
                          "created_at": datetime.now(timezone.utc).isoformat(), "finding": finding,
                          "reference_validation": {"status": "valid", "observation_count": len(finding["observations"])}}
                record["record_sha256"] = digest(record)
                path = self.records_directory / (record["record_id"] + ".json")
                self._validate_record(record, path)
                self._publish(path, json.dumps(record, ensure_ascii=False, indent=2) + "\n")
                return self._saved_result(record, False)
        except OSError as error:
            raise ReviewError(f"保存审查失败 {self.records_directory}，请检查权限、磁盘和文件锁后使用原提交键重试。系统错误 {error}") from error

    def _saved_result(self, record, duplicate):
        return {"record_id": record["record_id"], "snapshot_id": self.snapshot_id, "duplicate": duplicate,
                "created_at": record["created_at"], "reference_validation": record["reference_validation"],
                "electrical_status": record["finding"]["electrical_status"],
                "path": str(self.records_directory / (record["record_id"] + ".json")),
                "report_action": "export-review-report"}

    def export(self):
        try:
            with self._lock():
                records = self._records()
                generated_at = datetime.now(timezone.utc).isoformat()
                source = {"snapshot_id": self.snapshot_id, "snapshot_sha256": self.snapshot_sha256,
                          "record_ids": [record["record_id"] for record in records],
                          "record_count": len(records), "source_sha256": digest(records), "generated_at": generated_at}
                project = self.snapshot["project"]
                sections = ["# 原理图与 PCB 审查报告", "## 报告元信息"]
                metadata = [
                    ("工程", project.get("friendlyName") or project.get("name") or project["uuid"]),
                    ("工程 UUID", project["uuid"]), ("工程路径", self.snapshot["project_path"]),
                    ("快照 ID", self.snapshot_id), ("快照 SHA-256", self.snapshot_sha256),
                    ("采集开始时间", self.snapshot["started_at"]),
                    ("采集完成时间", self.snapshot["finished_at"]),
                    ("采集状态", self.snapshot["status"]), ("报告生成时间", generated_at),
                    ("审查记录数", len(records)), ("来源记录 SHA-256", source["source_sha256"]),
                ]
                sections.extend(report_text(f"{label} 为 {value}") for label, value in metadata)
                sections.append("## 采集范围与限制")
                sections.append(report_text(
                    f"预计 {len(self.snapshot['expected_pages'])} 页，已采集 {len(self.snapshot['pages'])} 页。"))
                sections.extend(report_text(f"缺失页面 {page}") for page in self.snapshot["missing_pages"])
                for error in self.snapshot["errors"]:
                    sections.append(report_text("采集异常 " + "，".join(
                        f"{key} 为 {observation_summary(value)}" for key, value in error.items())))
                sections.append("引用校验 valid 表示观察对象及观察值与快照一致。"
                                "电气结论来自审查者分析，依据真实性与适用性需要核对。")
                if not records:
                    sections.append("暂无已记录的审查结论。")
                for index, record in enumerate(records, 1):
                    finding = record["finding"]
                    sections.extend([f"## 审查记录 {index}", report_text(finding["title"]),
                                     "### 结论", report_text(finding["electrical_status"]),
                                     "### 分析", report_text(finding["analysis"]),
                                     "### 待确认事项"])
                    sections.extend(report_text(question) for question in finding["pending_questions"])
                    if not finding["pending_questions"]:
                        sections.append("无待确认事项。")
                    sections.append("### 观察对象摘要")
                    for obj in finding["observations"]:
                        sections.append(report_text(f"{obj['kind']} 对象 {obj['id']}，页面 {obj['page_id']}"))
                        for observed in obj["values"]:
                            path = " / ".join(observed["path"]) or "完整对象"
                            sections.append(report_text(f"{path} 为 {observation_summary(observed['value'])}"))
                    sections.append("### 依据摘要")
                    for entry in finding["basis"]:
                        sections.append(report_text(
                            f"{entry['kind']}，来源 {entry['source']}，位置 {entry['locator']}\n{entry['statement']}"))
                    if not finding["basis"]:
                        sections.append("尚未提供判断依据。")
                    sections.append("### 记录元信息")
                    record_metadata = [("记录 ID", record["record_id"]), ("记录时间", record["created_at"]),
                                       ("快照 ID", record["snapshot_id"]),
                                       ("引用校验状态", record["reference_validation"]["status"]),
                                       ("观察对象数", record["reference_validation"]["observation_count"]),
                                       ("快照 SHA-256", record["snapshot_sha256"]),
                                       ("分析 SHA-256", record["finding_sha256"]),
                                       ("记录 SHA-256", record["record_sha256"])]
                    sections.extend(report_text(f"{label} 为 {value}") for label, value in record_metadata)
                directory = self._directory(self.report_directory)
                destination = directory / "review.md"
                self._publish(destination, "\n\n".join(sections) + "\n", replace=True)
                return {**source, "path": str(destination)}
        except OSError as error:
            raise ReviewError(f"导出审查报告失败 {self.report_directory}，请检查权限、磁盘和文件锁后重新导出。系统错误 {error}") from error
