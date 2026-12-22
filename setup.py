"""Prepare a local Windows checkout for the ChatGPT desktop plugin."""
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent
CAMPUS = ROOT / "zju-course"
UPSTREAM = CAMPUS / "upstream"
REPOSITORY = "https://github.com/Anchorite-no/zju-skill-public.git"
REVISION = "d100c3169bac5cf61e5f1b46eb0b1b776703cea4"
PATCH = CAMPUS / "windows-and-selection.patch"


def executable(name):
    path = shutil.which(name)
    if not path:
        raise SystemExit(f"找不到 {name}，请先安装并加入 PATH。")
    return path


def prepare_library(npm):
    if not UPSTREAM.exists():
        with tempfile.TemporaryDirectory(prefix=".install-", dir=CAMPUS) as temp:
            checkout = Path(temp) / "source"
            subprocess.run(["git", "init", "--quiet", checkout], check=True)
            subprocess.run(["git", "fetch", "--depth=1", REPOSITORY, REVISION],
                           cwd=checkout, check=True)
            subprocess.run(["git", "checkout", "--quiet", "--detach", REVISION],
                           cwd=checkout, check=True)
            subprocess.run(["git", "apply", PATCH], cwd=checkout, check=True)
            checkout.rename(UPSTREAM)
    else:
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=UPSTREAM, text=True)
        if head.strip() != REVISION:
            raise SystemExit("上游版本不匹配。请先将已有的 zju-course/upstream 移到仓库外再重试。")
        subprocess.run(["git", "apply", "--reverse", "--check", PATCH], cwd=UPSTREAM, check=True)
    subprocess.run([npm, "ci", "--omit=dev", "--ignore-scripts", "--no-audit", "--no-fund"],
                   cwd=UPSTREAM, check=True)


def main():
    if sys.platform != "win32" or sys.version_info < (3, 11):
        raise SystemExit("请使用 Windows 和 Python 3.11 或更高版本。")
    executable("git")
    node = executable("node.exe")
    version = subprocess.check_output([node, "-p", "process.versions.node"], text=True)
    if tuple(map(int, version.strip().split("."))) < (24, 5, 0):
        raise SystemExit("请安装 Node.js 24.5 或更高版本。")
    prepare_library(executable("npm.cmd"))
    servers = {
        "cc98": {
            "command": sys.executable,
            "args": ["-E", "-s", "-B", str(ROOT / "cc98-mcp" / "server.py")],
            "env": {"ZJU_TOOLS_NODE": node},
            "tool_timeout_sec": 700,
        },
        "zju": {
            "command": node,
            "args": [str(CAMPUS / "server.mjs")],
            "tool_timeout_sec": 1800,
        },
    }
    config = ROOT / "plugins" / "zju-tools" / ".mcp.json"
    temporary = config.with_suffix(".json.tmp")
    temporary.write_text(json.dumps({"mcpServers": servers}, ensure_ascii=False, indent=2),
                         encoding="utf-8")
    temporary.replace(config)
    print("MCP 配置已生成。请按 README 完成账号授权和插件安装。")


if __name__ == "__main__":
    main()
