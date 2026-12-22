"""Offline tests for MCP framing, handshake, methods and error handling."""

import io
import json
import subprocess
import sys
import unittest
from pathlib import Path
from types import ModuleType
from unittest.mock import Mock, patch

import server


class FakeCC98Error(RuntimeError):
    pass


def request(method, params=None, rid=0):
    message = {"jsonrpc": "2.0", "method": method}
    if rid is not None:
        message["id"] = rid
    if params is not None:
        message["params"] = params
    return message


def search(rid=1):
    return request("tools/call", {"name": "cc98_search", "arguments": {"keyword": "工高 实践"}}, rid)


def stream(*messages):
    return b"".join(json.dumps(msg, ensure_ascii=False).encode("utf-8") + b"\r\n" for msg in messages)


class MCPServerTests(unittest.TestCase):
    def setUp(self):
        self.auth = ModuleType("cc98_auth")
        self.auth.CC98Error = FakeCC98Error
        self.auth.get_json = Mock()
        self.auth.cache_identity = Mock(return_value="test-grant")
        self.enterContext(patch.dict(sys.modules, {"cc98_auth": self.auth}))

    def test_absolute_script_launch_and_handshake_from_other_directory(self):
        # No tools/call here. Discovery must work even on an unauthenticated host.
        path = Path(server.__file__).resolve()
        data = stream(
            request("initialize", {"protocolVersion": "2025-06-18"}),
            request("notifications/initialized", rid=None),
            request("ping", rid="hi"),
            request("tools/list", rid=2),
        )
        completed = subprocess.run(
            [sys.executable, "-E", "-s", "-B", str(path)], input=data,
            cwd=path.parent.parent, capture_output=True, check=True, timeout=10,
        )
        self.assertEqual(completed.stderr, b"")
        init, ping, listing = [json.loads(line) for line in completed.stdout.splitlines()]
        self.assertEqual(init["id"], 0)
        self.assertEqual(init["result"]["protocolVersion"], "2025-06-18")
        self.assertEqual(init["result"]["capabilities"], {"tools": {"listChanged": False}})
        self.assertEqual(ping, {"jsonrpc": "2.0", "id": "hi", "result": {}})
        self.assertEqual([t["name"] for t in listing["result"]["tools"]],
                         ["cc98_search", "cc98_topic", "cc98_search_many", "cc98_read_many", "cc98_find",
                          "cc98_help", "cc98_query", "cc98_download", "cc98_preview", "cc98_commit", "cc98_more"])

    def test_version_negotiation(self):
        result = server.dispatch(request("initialize", {"protocolVersion": "unknown"}))["result"]
        self.assertIn(result["protocolVersion"], server._VERSIONS)

    def test_utf8_framing_and_notifications(self):
        title = "工高\n实践面 📝"
        self.auth.get_json.return_value = [{"id": 6, "title": title}]
        source = io.BytesIO(stream(
            request("notifications/initialized", rid=None), search(rid=None), search(),
            request("notifications/cancelled", rid=None),
        ))
        sink = io.BytesIO()
        server.serve(source, sink)
        self.auth.get_json.assert_called_once_with("/topic/search", {"keyword": "工高 实践", "from": 0, "size": 10})
        line, = sink.getvalue().splitlines()
        self.assertIn("工高".encode(), line)
        result = json.loads(line)["result"]
        self.assertFalse(result["isError"])
        self.assertEqual(json.loads(result["content"][0]["text"])["topics"][0]["title"], title)

    def test_post_calls_only_known_path(self):
        self.auth.get_json.return_value = [{"floor": 1, "content": "原始文本"}]
        result = server.dispatch(request("tools/call", {
            "name": "cc98_topic", "arguments": {"topic_id": 123},
        }))["result"]
        self.assertFalse(result["isError"])
        self.auth.get_json.assert_called_once_with("/Topic/123/post", {"from": 0, "size": 10})

    def test_protocol_errors_and_recovery(self):
        source = io.BytesIO(b"\xff\n{\n\n" + stream(
            [], request("initialize", {}), request("unknown"),
            request("tools/call", {"name": "post_message"}),
            request("tools/call", {"name": "cc98_search", "arguments": []}),
            request("ping", rid=False), request("ping", rid=9),
        ))
        sink = io.BytesIO()
        server.serve(source, sink)
        *errors, last = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual([item["error"]["code"] for item in errors],
                         [-32700, -32700, -32600, -32602, -32601, -32602, -32602, -32600])
        self.assertEqual(last["id"], 9)
        self.auth.get_json.assert_not_called()

    def test_safe_errors_only(self):
        self.auth.get_json.side_effect = [
            FakeCC98Error("需要重新授权"), RuntimeError("private-token"), ValueError("private-token"),
        ]
        for message in ("需要重新授权", "API 请求失败", "API 请求失败"):
            result = server.dispatch(search())["result"]
            self.assertTrue(result["isError"])
            self.assertIn(message, result["content"][0]["text"])
            self.assertNotIn("private-token", str(result))

    def test_internal_error_does_not_log_or_abort(self):
        sink = io.BytesIO()
        with patch.object(server, "call_tool", side_effect=RuntimeError("private-token")):
            server.serve(io.BytesIO(stream(search(), request("ping", rid=9))), sink)
        first, last = [json.loads(line) for line in sink.getvalue().splitlines()]
        self.assertEqual(first["error"]["code"], -32603)
        self.assertEqual(first["id"], 1)
        self.assertNotIn(b"private-token", sink.getvalue())
        self.assertEqual(last["result"], {})


if __name__ == "__main__":
    unittest.main()
