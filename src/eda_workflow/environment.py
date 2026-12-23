"""只读检查服务依赖与本地工程配置，独立于 MCP stdio 通道。"""
import json
from importlib.metadata import version
from pathlib import Path
import re
import sys


def _dependency(installed, minimum, next_major):
    # 对照 pyproject.toml 的稳定版区间；独立检查无需额外安装打包库。
    match = re.fullmatch(r"(\d+)\.(\d+)(?:\.(\d+))?(?:\.post\d+)?(?:\+.+)?", installed)
    supported = False
    if match:
        release = tuple(int(part) for part in match.groups("0"))
        supported = release >= minimum and release[0] < next_major
    required = ".".join(map(str, minimum))
    return {"ok": supported, "version": installed, "requires": f">={required},<{next_major}"}


def _project():
    state = {"project_ready": False}
    try:
        from .config import config_path, load_config

        path = config_path()
        state["config_path"] = str(path)
        config = load_config(path, allow_unbound=True)
        state.update(cli_path=str(config.cli_path), project_path=str(config.project_path),
                     data_directory=str(config.data_directory), bound=bool(config.expected_project_uuid))
        if not config.expected_project_uuid:
            state["message"] = "请使用 get_project_info 核对工程并填写 expected_project_uuid。"
        else:
            state["project_ready"] = True
    except (ImportError, OSError, KeyError, TypeError, ValueError, OverflowError, RuntimeError) as error:
        state["message"] = f"工程配置检查失败，请核对配置路径和 CLI 安装。{error}"
    return state


def main() -> int:
    checks = {"python": {"ok": sys.version_info >= (3, 11), "version": sys.version.split()[0]}}
    try:
        from mcp.server.mcpserver import MCPServer

        checks["mcp"] = _dependency(version("mcp"), (2, 4, 0), 3)
    except Exception as error:
        checks["mcp"] = {"ok": False, "message": str(error)}
    try:
        import openpyxl

        checks["openpyxl"] = _dependency(openpyxl.__version__, (3, 1, 5), 4)
    except Exception as error:
        checks["openpyxl"] = {"ok": False, "message": str(error)}
    for name in ("collect_page.js", "read_probe.js"):
        try:
            checks[name] = {"ok": bool(Path(__file__).with_name(name).read_text(encoding="utf-8").strip())}
        except (OSError, ValueError) as error:
            checks[name] = {"ok": False, "message": str(error)}

    runtime_ok = all(check["ok"] for check in checks.values())
    result = {"runtime_ok": runtime_ok, "checks": checks, **_project()}
    if not sys.stdout.isatty() and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False))
    return 0 if runtime_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
