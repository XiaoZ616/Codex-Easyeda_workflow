"""文件名称：cli_adapter.py
功能说明：结构化执行官方 CLI，区分传输失败、API 失败与成功空值。
主要输入：Config 和 CLI 参数列表。
主要输出：官方 JSON envelope。
外部依赖：嘉立创官方 CLI、Python 标准库。
副作用：启动 CLI 子进程，CLI 可写自身日志；超时或中断终止并回收直接子进程。
"""
import json
from pathlib import Path
import re
import subprocess
from .config import Config


class CliError(RuntimeError):
    """可处理的配置、进程、协议或官方接口错误。"""


class CliAdapter:
    def __init__(self, config: Config):
        self.config = config

    def call(self, arguments: list[str]) -> dict:
        operation = arguments[0]
        try:
            process = subprocess.Popen(
                [str(self.config.cli_path), *arguments],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                shell=False,
            )
        except OSError as error:
            raise CliError(f"启动 CLI {operation} 失败，请核对安装路径和权限。") from error
        try:
            stdout, stderr = process.communicate(timeout=self.config.timeout_seconds)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as error:
            process.kill()
            process.communicate()
            raise CliError(
                f"CLI {operation} 超时或取消，直接子进程已回收；"
                "请检查桌面端会话，远端 API 可能仍在运行。"
            ) from error
        if process.returncode:
            raise CliError(
                f"CLI {operation} 退出码 {process.returncode}，stderr={len(stderr)} 字节。"
                "请检查连接与 CLI 帮助；原始输出不写入日志以保护凭据。"
            )
        try:
            envelope = json.loads(stdout.decode("utf-8-sig").strip())
        except (ValueError, UnicodeError) as error:
            raise CliError(f"CLI {operation} 未返回 UTF-8 JSON，请检查版本与调用方式。") from error
        if not isinstance(envelope, dict) or not isinstance(envelope.get("ok"), bool):
            raise CliError(f"CLI {operation} 响应缺少布尔 ok，请核对官方协议。")
        if not envelope["ok"]:
            error = envelope.get("error", {})
            code = error.get("code", "UNKNOWN") if isinstance(error, dict) else "UNKNOWN"
            safe_code = code if isinstance(code, str) and re.fullmatch(r"[A-Z0-9_]{1,64}", code) else "UNKNOWN"
            raise CliError(
                f"CLI {operation} 接口失败，错误码 {safe_code}。"
                "请在受控终端复核官方错误，检查会话与 API。"
            )
        return envelope

    def invoke(self, session: str, code: str, args: dict) -> dict:
        return self.call([
            "invoke", "--session", session, "--code", code,
            "--args", json.dumps(args),
            "--timeout", str(self.config.invoke_timeout_ms),
        ])

    def doctor(self) -> dict:
        return self.call(["doctor"])

    def open_project(self) -> dict:
        return self.call(["open", "--path", str(self.config.project_path)])

    def probe(self, session: str) -> dict:
        code = Path(__file__).with_name("read_probe.js").read_text(encoding="utf-8")
        return self.invoke(session, code, {"expectedProjectUuid": self.config.expected_project_uuid})


def probe_has_failures(value: dict) -> bool:
    """独立评估对象读取与恢复状态，避免部分失败被进程退出码掩盖。"""
    if value.get("error") or not value.get("pages"):
        return True
    if value.get("restoreError") or value.get("restored") is False:
        return True
    if any(item.get("closed") is not True for item in value.get("cleanup", [])):
        return True
    for page in value["pages"]:
        if page.get("status") != "success":
            return True
        geometry = page.get("geometry", {})
        if geometry.get("layerError"):
            return True
        if any(geometry.get(name, {}).get("status") == "failed" for name in ("lines", "vias")):
            return True
    return False
