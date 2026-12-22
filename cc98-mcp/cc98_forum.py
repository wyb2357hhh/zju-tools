"""Small MCP facade for the upstream CC98 command tree and local OAuth slots."""
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import threading
import time

import cc98_auth as auth
import cc98_storage as store

ROOT = Path(__file__).resolve().parent
NODE = os.environ.get("ZJU_TOOLS_NODE") or shutil.which("node.exe")
QUERIES = """hot search user board.list board.topics board.tags topic.view floor.rating-reasons
floor.original private-message.list private-message.view account.overview account.topics
account.posts account.history account.favorites account.following account.feed account.notifications
account.signin-month session.login session.status""".split()
WRITES = """board.post topic.reply topic.favorite floor.like floor.rate floor.edit
private-message.send account.signin session.logout""".split()


def _tool(name, description, props, *required):
    return {"name": "cc98_" + name, "description": description, "inputSchema": {
        "type": "object", "properties": props, "required": list(required), "additionalProperties": False}}


_STRING = {"type": "string", "minLength": 1}
_COMMON = {"account": {"description": "本机 OAuth 账号序号或别名，默认 1。", "anyOf": [
    {"type": "integer", "minimum": 1, "maximum": 99}, _STRING]},
    "args": {"type": "object", "description": "操作参数，参见 cc98_help(op)。"}}
TOOLS = [
    _tool("help", "列出 CC98 论坛命令，指定 op 查看参数、默认值和用法。无需登录。", {"op": _STRING}),
    _tool("query", "CC98 热门、版面、主题、用户、个人中心、消息与会话管理。私密信息仅按用户要求查询。",
          {**_COMMON, "op": {"type": "string", "enum": QUERIES}}, "op"),
    _tool("download", "下载 CC98 楼内附件、图片、视频或单个文件。args 传 id 及可选 floor，或 url。",
          _COMMON, "args"),
    _tool("preview", "本地预览 CC98 操作，不发送。展示目标、正文和附件，按用户明确授权提交。",
          {**_COMMON, "op": {"type": "string", "enum": WRITES}}, "op"),
    _tool("commit", "执行已获用户明确授权的 CC98 预览，十分钟内一次有效。结果不明时禁止重复提交。",
          {"previewId": _STRING, "authorized": {"type": "boolean", "enum": [True]}}, "previewId", "authorized"),
    _tool("more", "按 cursor 续读同一进程的长结果，五分钟有效，不重新请求。", {"cursor": _STRING}, "cursor")
]
NAMES = {t["name"] for t in TOOLS}
_previews = {}
_pages = {}
CHUNK = 10000


def _worker(**request):
    # Only the short-lived access credential crosses stdin. No login profile or command-line secrets.
    env = {k: v for k, v in os.environ.items() if k.upper() in
           {"SYSTEMROOT", "WINDIR", "LOCALAPPDATA", "APPDATA", "TEMP", "TMP", "USERPROFILE", "PATH"}}
    raw = json.dumps(request, ensure_ascii=False, allow_nan=False).encode()
    try:
        if not NODE:
            raise OSError("Node.js unavailable")
        proc = subprocess.run([str(NODE), str(ROOT / "forum.mjs")], input=raw, cwd=ROOT, env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              timeout=630 if request["action"] == "download" else 180,
                              creationflags=subprocess.CREATE_NO_WINDOW, check=True)
        return json.loads(proc.stdout)
    except (OSError, subprocess.SubprocessError, ValueError):
        uncertain = request["action"] == "commit"
        return {"ok": False, "message": "提交结果不明，请先核对，勿重复提交。" if uncertain
                else "CC98 扩展运行失败或超时，请检查 Node、原仓库依赖和网络。"}


def _ok(data):
    return {"ok": True, "data": data}


def _require(condition, message="参数不符，请用 cc98_help 查看命令。"):
    if not condition:
        raise auth.CC98Error(message)


def _slot(number):
    with store.account(number), store.locked():
        session = auth._session()
        if not session.get("cache_id"):
            session["cache_id"] = secrets.token_hex(16)
            store.save(session)
        info = {"index": number, "alias": session.get("alias"), "can_refresh": bool(session.get("refresh")),
                "remaining_seconds": max(0, int(session["expires"] - time.time()))}
        return info, session["cache_id"]


def _number(value):
    if isinstance(value, str):
        if value.isdecimal() and len(value) <= 2:
            value = int(value)
        else:
            matches = [i for i in store.accounts() if _slot(i)[0]["alias"] == value]
            _require(len(matches) == 1, "别名不存在或有重名，请指定账号序号。")
            return matches[0]
    _require(type(value) is int and 1 <= value <= 99, "账号序号范围为 1–99。")
    return value


def _login(n, args):
    import login
    _require(set(args) <= {"interactive", "fresh", "alias"})
    interactive, fresh = args.get("interactive", False), args.get("fresh", False)
    _require(type(interactive) is bool and type(fresh) is bool and not (interactive and fresh))
    alias = args.get("alias")
    _require(alias is None or isinstance(alias, str) and 0 < len(alias.strip()) <= 64 and not alias.strip().isdecimal())
    with store.account(n):
        if not interactive and store.session_file().is_file():
            _require(alias is None, "设置别名需在授权时指定。")
            if fresh:
                auth.refresh_test()
            else:
                auth._access("")
            return _ok(_slot(n)[0])
    _require(bool(auth.CLIENT_ID), auth.CLIENT_TIP)
    ready = threading.Event()
    started = threading.Event()

    def report(msg):
        if msg.startswith("请在浏览器打开"):
            started.set()
            ready.set()

    def listen():
        try:
            with store.account(n):
                login.login(alias=alias.strip() if alias else None, report=report)
        except Exception:
            pass
        finally:
            ready.set()

    threading.Thread(target=listen, daemon=True).start()
    ready.wait(3)
    _require(started.is_set(), "本机回调端口不可用，请检查是否已有授权正在进行。")
    return _ok({"index": n, "pending": True, "open": f"http://{login.LOCAL.netloc}/start",
                "instructions": "15 分钟内完成授权，保持 MCP 连接。用 session.status 查看结果。"})


def _remote(action, op, args, target, images=None):
    info, grant = target
    n = info["index"]
    path = auth.SEARCH if op == "search" else ""
    request = dict(action=action, op=op, args=args, number=n, label=info["alias"] or f"账号 {n}", images=images)
    with store.account(n):
        token = auth._access(path, expected_grant=grant)
        result = _worker(**request, access=token)
        if result.get("expired") and action != "commit":
            token = auth._access(path, failed=token, expected_grant=grant)
            result = _worker(**request, access=token)
        return result


def _remember(cache, item, seconds, limit):
    while len(cache) >= limit:
        cache.pop(next(iter(cache)))
    key = secrets.token_urlsafe(20)
    cache[key] = (time.monotonic() + seconds, item)
    return key


def _preview(op, args, account):
    _require(op in WRITES)
    all_slots = args.pop("all", False) if op in ("account.signin", "session.logout") else False
    _require(type(all_slots) is bool and not (all_slots and account is not None))
    if op == "session.logout":
        _require(not args)
        prepared = {"args": {}, "images": []}
    else:
        response = _worker(action="preview", op=op, args=args)
        if not response["ok"]:
            return response
        prepared = response["data"]
    numbers = list(store.accounts()) if all_slots else [_number(1 if account is None else account)]
    _require(numbers, "没有本机授权。")
    targets = [_slot(n) for n in numbers]
    key = _remember(_previews, (op, prepared, targets), 600, 20)
    return _ok({"previewId": key, "expiresIn": 600, "op": op, "accounts": [
        {"index": t["index"], "alias": t["alias"]} for t, _ in targets], **prepared})


def _execute(op, prepared, target):
    info, grant = target
    if op == "session.logout":
        with store.account(info["index"]), store.locked():
            _require(auth._session().get("cache_id") == grant, "账号授权已更换，请重新预览。")
            store.clear()
        return _ok({"localAuthorizationRemoved": True})
    return _remote("commit", op, prepared["args"], target, prepared["images"])


def _commit(key):
    _require(key in _previews, "预览不存在、已过期或已提交。")
    _, (op, prepared, targets) = _previews.pop(key)
    _pages.clear()
    results = []
    for target in targets:
        try:
            outcome = _execute(op, prepared, target)
        except auth.CC98Error as exc:
            outcome = {"ok": False, "message": str(exc)}
        except Exception:
            outcome = {"ok": False, "message": "执行状态不明，请先核对。"}
        results.append({"index": target[0]["index"], **outcome})
        if not outcome["ok"]:
            break
    return {"ok": all(r["ok"] for r in results), "op": op, "results": results,
            "skipped": [info["index"] for info, _ in targets[len(results):]]}


def _page(text, target, offset=0):
    part = text[offset:offset + CHUNK]
    data = {"jsonFragment": part, "offset": offset, "length": len(text)}
    if offset + len(part) < len(text):
        data["cursor"] = _remember(_pages, (text, target, offset + len(part)), 300, 4)
    return _ok(data)


def _call(name, params):
    for cache in (_previews, _pages):
        for key, (deadline, _) in list(cache.items()):
            if time.monotonic() >= deadline:
                del cache[key]
    spec = next(t["inputSchema"] for t in TOOLS if t["name"] == name)
    _require(set(spec["required"]) <= params.keys() <= spec["properties"].keys())
    _require(all(isinstance(params[k], str) and params[k] for k in ("op", "previewId", "cursor") if k in params))
    _require("account" not in params or params["account"] is not None)
    op = params.get("op")
    if name == "cc98_help":
        return _worker(action="help", op=op)
    if name == "cc98_commit":
        _require(params["authorized"] is True, "需要明确授权。")
        return _commit(params["previewId"])
    if name == "cc98_more":
        key = params["cursor"]
        _require(key in _pages, "续读已过期或已使用。")
        _, (text, target, offset) = _pages.pop(key)
        _require(_slot(target[0]["index"])[1] == target[1], "账号已更换。")
        return _page(text, target, offset)
    args = params.get("args", {})
    _require(isinstance(args, dict) and not {"account", "confirm", "access", "__proto__", "constructor", "prototype"} & args.keys())
    _require(all(type(v) in (str, int, bool, float) for v in args.values()))
    if name == "cc98_preview":
        return _preview(op, args.copy(), params.get("account"))
    n = _number(params.get("account", 1))
    if name == "cc98_download":
        op, action = "topic.download", "download"
    else:
        _require(op in QUERIES, "查询仅支持只读命令和 OAuth 登录，请检查 op。")
        if op == "session.status":
            _require(not args)
            slots = [n] if "account" in params else list(store.accounts())
            return _ok({"accounts": [_slot(i)[0] for i in slots]})
        if op == "session.login":
            return _login(n, args)
        action = "query"
    target = _slot(n)
    result = _remote(action, op, args, target)
    if result["ok"]:
        text = json.dumps(result["data"], ensure_ascii=False, separators=(",", ":"))
        if len(text) > CHUNK:
            return _page(text, target)
    return result


def call(name, params):
    try:
        return _call(name, params)
    except auth.CC98Error as exc:
        return {"ok": False, "message": str(exc)}
    except Exception:
        return {"ok": False, "message": "CC98 操作失败，请检查本机配置及授权。若为提交请先核对结果。"}
