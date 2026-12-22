"""Newline-delimited MCP over stdio. OAuth listener only on explicit login."""

import json
import sys

from cc98_tools import TOOLS as BASIC_TOOLS, call_tool
from cc98_cache import PageCache
import cc98_search_many
import cc98_read_many
import cc98_find
import cc98_forum as forum


_ADVANCED = {mod.TOOL["name"]: mod for mod in (cc98_search_many, cc98_read_many, cc98_find)}
_CACHE = PageCache()


def _descriptor(module):
    spec = module.TOOL
    schema = spec["inputSchema"]
    fresh = {"type": "boolean", "default": False,
             "description": "跳过本进程最长 120 秒的内存缓存，核查新增回复、删改或重查时开启。"}
    return {**spec, "inputSchema": {**schema, "properties": {**schema["properties"], "fresh": fresh}}}


TOOLS = [*BASIC_TOOLS, *map(_descriptor, _ADVANCED.values()), *forum.TOOLS]


_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")


def _json(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _error(request_id, code, message):
    return {"jsonrpc": "2.0", "id": request_id, "error": {"code": code, "message": message}}


def _content(text, *, error=False):
    return {"content": [{"type": "text", "text": text}], "isError": error}


def _call(name, arguments):
    global _CACHE
    if name in forum.NAMES:
        result = forum.call(name, arguments)
        if name == "cc98_commit":
            _CACHE = PageCache()
        return _content(_json(result), error=not result["ok"])
    # Handshake, discovery and pings do not access the local account.
    from cc98_auth import CC98Error, get_json

    def read(path, params):
        try:
            return get_json(path, params)
        except CC98Error:
            raise
        except Exception:
            # Network and JSON errors can carry headers, URLs or response bodies.
            raise CC98Error("CC98 API 请求失败，请检查网络和授权状态。") from None

    try:
        if name in _ADVANCED:
            from cc98_auth import cache_identity
            params = arguments.copy()
            fresh = params.pop("fresh", False)
            if type(fresh) is not bool:
                raise ValueError("fresh 应为布尔值。")
            fetch, stats = _CACHE.reader(read, cache_identity, fresh=fresh)
            result = _ADVANCED[name].run(params, fetch)
            result["cache"] = stats
        else:
            result = call_tool(name, arguments, read)
    except (CC98Error, ValueError) as exc:
        # Only the auth module's safe errors and tools' fixed validation messages.
        return _content(str(exc), error=True)
    return _content(_json(result))


def dispatch(request):
    if not isinstance(request, dict) or request.get("jsonrpc") != "2.0":
        return _error(None, -32600, "Invalid Request")
    method = request.get("method")
    if not isinstance(method, str):
        return _error(None, -32600, "Invalid Request")
    if "id" not in request:
        # Includes notifications/initialized and notifications/cancelled.
        # A notification must never trigger a tool call.
        return None
    request_id = request["id"]
    if type(request_id) not in (int, str):
        return _error(None, -32600, "Invalid Request")
    params = request.get("params", {})
    if not isinstance(params, dict):
        return _error(request_id, -32602, "Invalid params")

    if method == "initialize":
        version = params.get("protocolVersion")
        if not isinstance(version, str):
            return _error(request_id, -32602, "Missing protocolVersion")
        result = {
            "protocolVersion": version if version in _VERSIONS else _VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "cc98", "version": "3.0.0"},
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        name = params.get("name")
        arguments = params.get("arguments", {})
        if not isinstance(arguments, dict) or not any(name == t["name"] for t in TOOLS):
            return _error(request_id, -32602, "Invalid tool name or arguments")
        result = _call(name, arguments)
    else:
        return _error(request_id, -32601, "Method not found")
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def serve(source, sink):
    """Use binary streams for UTF-8 independent of Windows console settings."""
    for line in source:
        if not line.strip():
            continue
        try:
            request = json.loads(line.decode("utf-8"))
        except (ValueError, RecursionError):
            response = _error(None, -32700, "Parse error")
        else:
            try:
                response = dispatch(request)
            except Exception:
                rid = request.get("id") if isinstance(request, dict) else None
                response = _error(rid, -32603, "Internal error")
        if response is not None:
            sink.write(_json(response).encode("utf-8", errors="backslashreplace") + b"\n")
            sink.flush()


if __name__ == "__main__":
    try:
        serve(sys.stdin.buffer, sys.stdout.buffer)
    except (BrokenPipeError, KeyboardInterrupt):
        pass
