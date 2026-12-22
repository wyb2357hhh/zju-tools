"""Direct fallback for existing Codex sessions without MCP discovery. Accept one JSON object on stdin."""
import json
import sys

from server import TOOLS, dispatch


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    if sys.argv[1:] == ["--list"]:
        print(json.dumps(TOOLS, ensure_ascii=False))
        return 0
    if len(sys.argv) != 2 or sys.argv[1] not in {item["name"] for item in TOOLS}:
        print("用法：python query.py <工具名>，通过标准输入传入 UTF-8 JSON。用 --list 查看参数。")
        return 2
    try:
        data = sys.stdin.buffer.read(65_537)
        if len(data) > 65_536:
            raise ValueError
        args = json.loads(data.decode("utf-8-sig"))
        if not isinstance(args, dict):
            raise ValueError
    except (ValueError, RecursionError):
        print("请提供有效的 UTF-8 JSON 参数对象。")
        return 2
    try:
        response = dispatch({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": sys.argv[1], "arguments": args}})
        result = response["result"]
        print(result["content"][0]["text"])
        return 1 if result["isError"] else 0
    except Exception:
        print("CC98 工具调用失败，请检查网络和本机配置。")
        return 1


if __name__ == "__main__":
    sys.exit(main())
