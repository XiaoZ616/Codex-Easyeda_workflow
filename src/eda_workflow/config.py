"""文件名称：config.py
功能说明：读取 TOML 配置并校验本机路径与调用预算。
主要输入：配置文件路径。
主要输出：不可变 Config 对象。
外部依赖：Python 标准库。
副作用：读取配置和文件元数据，不创建目录。
"""
from dataclasses import dataclass
import math
import os
from pathlib import Path
import sys
import tomllib


@dataclass(frozen=True)
class Config:
    cli_path: Path
    project_path: Path
    data_directory: Path
    expected_project_uuid: str
    timeout_seconds: float
    invoke_timeout_ms: int


if getattr(sys, "frozen", False):
    WORKFLOW_ROOT = Path(sys.executable).resolve().parent.parent
else:
    WORKFLOW_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = WORKFLOW_ROOT / "config" / "settings.toml"


def _local_path(base: Path, value: str, key: str) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"配置 {key} 需要非空路径。")
    candidate = Path(value)
    if candidate.drive.startswith("\\\\") or (candidate.anchor and not candidate.is_absolute()):
        raise ValueError(f"配置 {key} 需要本机完整路径或相对路径。")
    resolved = (base / candidate).resolve()
    if resolved.drive.startswith("\\\\"):
        raise ValueError(f"配置 {key} 不能指向网络路径。")
    return resolved


def _cli_path(base: Path, value: str) -> Path:
    if value != "lceda-pro.exe":
        return _local_path(base, value, "cli_path")
    # Windows 的默认可执行文件搜索可能隐式包含当前目录，仅遍历 PATH 中的绝对目录。
    for entry in os.get_exec_path():
        directory = Path(entry.strip('"'))
        if directory.is_absolute() and not directory.drive.startswith("\\\\"):
            candidate = directory / value
            if candidate.is_file():
                return _local_path(base, str(candidate), "cli_path")
    raise ValueError("在 PATH 中找不到 lceda-pro.exe，请在 cli_path 指定本机安装路径。")


def config_path(path: Path | str | None = None) -> Path:
    if path is None:
        path = os.environ.get("EDA_WORKFLOW_CONFIG") or DEFAULT_CONFIG
    return _local_path(Path.cwd(), os.fspath(path), "config_path")


def load_config(path: Path | str | None = None, *, allow_unbound: bool = False) -> Config:
    selected = config_path(path)
    base = selected.parent
    with selected.open("rb") as stream:
        data = tomllib.load(stream)
    if "extends" in data:
        if data.pop("extends") != "settings.toml" or selected.name.lower() == "settings.toml":
            raise ValueError("配置仅支持引用同目录的 settings.toml。")
        with _local_path(base, "settings.toml", "extends").open("rb") as stream:
            shared = tomllib.load(stream)
        if "extends" in shared:
            raise ValueError("settings.toml 不能再引用其他配置。")
        data = shared | data

    root = _local_path(base, data["allowed_root"], "allowed_root")
    data_root = _local_path(base, data.get("data_root", data["allowed_root"]), "data_root")
    project = _local_path(base, data["project_path"], "project_path")
    cli = _cli_path(base, data["cli_path"])
    directory = _local_path(base, data["data_directory"], "data_directory")
    if not root.is_dir() or not data_root.is_dir():
        raise ValueError("allowed_root 和 data_root 必须指向已有目录。")
    if not project.is_relative_to(root) or not directory.is_relative_to(data_root):
        raise ValueError("配置路径越界：工程应位于 allowed_root 内，数据目录应位于 data_root（默认 allowed_root）内。")
    if directory.exists() and not directory.is_dir():
        raise ValueError("data_directory 应指向目录。")
    if not cli.is_file() or not project.is_file() or project.suffix.lower() != ".eprj3":
        raise ValueError("CLI 或 .eprj3 工程文件无效，请核对配置路径。")
    timeout = float(data["timeout_seconds"])
    budget = int(data["invoke_timeout_ms"])
    if not math.isfinite(timeout) or not 1 <= budget <= 1800000 or timeout < budget / 1000 + 5:
        raise ValueError("等待预算无效：子进程超时应比 API 预算至少多 5 秒。")
    identity = data.get("expected_project_uuid", "")
    if not isinstance(identity, str) or identity != identity.strip():
        raise ValueError("expected_project_uuid 应为不含首尾空白的字符串。")
    if not identity and not allow_unbound:
        raise ValueError("请先调用 get_project_info 或 project-info 核对工程，再填写 expected_project_uuid。")
    return Config(cli, project, directory, identity, timeout, budget)
