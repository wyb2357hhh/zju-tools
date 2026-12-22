"""CC98 OAuth client and transport for the original research tools."""

import json
from pathlib import Path
import re
import secrets
import time
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler

import cc98_storage as store


# A public application ID. No client secret or forum password is used.
_CLIENT_FILE = Path(__file__).with_name("client-id.txt")
CLIENT_ID = _CLIENT_FILE.read_text(encoding="utf-8-sig").strip() if _CLIENT_FILE.is_file() else ""
CLIENT_TIP = "请先按 README 在 cc98-mcp/client-id.txt 中配置 CC98 OAuth Client ID，然后重启 MCP。"
CALLBACK = "http://127.0.0.1:48798/callback"
SCOPES = "openid cc98-api offline_access"
ISSUER = "https://openid.cc98.org"
API = "https://api.cc98.org"
SEARCH = "/topic/search"
LOGIN_TIP = (f"请运行 python -E -s -B \"{Path(__file__).with_name('login.py')}\"，"
             "在内置浏览器打开命令给出的本机网址，完成 CC98 授权后再试。请勿在聊天中粘贴凭据。")


class CC98Error(RuntimeError):
    """Messages from this class must be safe to present to tool users."""


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_client = build_opener(_NoRedirect)


def _request(url, *, form=None, bearer=None):
    headers = {"Accept": "application/json", "User-Agent": "CC98-Local-Search/1.0"}
    if bearer:
        headers["Authorization"] = "Bearer " + bearer
    data = urlencode(form).encode("ascii") if form else None
    req = Request(url, data=data, headers=headers)
    try:
        with _client.open(req, timeout=12) as res:
            raw = res.read(8_388_609)
            if res.status != 200 or len(raw) > 8_388_608:
                raise CC98Error("CC98 响应状态异常或内容过大。")
            return res.status, json.loads(raw), 0
    except HTTPError as e:
        with e:
            raw = e.read(4096)
            retry = e.headers.get("Retry-After", "")
            delay = int(retry) if re.fullmatch("[0-9]{1,6}", retry) else 0
            # Match only known error codes. Never propagate the raw server body.
            codes = ("invalid_grant", "invalid_client", "invalid_scope", "unauthorized_client",
                     "last_search_in_1_seconds", "invalid_from_or_size", "insufficient_scope")
            reason = next((k for k in codes if k.encode() in raw), "")
            return e.code, reason, delay
    except (OSError, URLError, TimeoutError):
        raise CC98Error("无法连接 CC98，请确认当前网络可以访问论坛及登录中心。") from None
    except (ValueError, RecursionError):
        raise CC98Error("CC98 未返回预期 JSON。请确认当前网络可以直接访问论坛。") from None


def _grant(params, previous=None, *, alias=None):
    status, payload, _ = _request(ISSUER + "/connect/token",
                                  form={"client_id": CLIENT_ID, **params})
    if status != 200:
        if payload == "invalid_grant":
            raise CC98Error("授权码或续期凭据已失效。" + LOGIN_TIP)
        raise CC98Error(f"CC98 令牌交换失败，HTTP {status} {payload}。")
    if not isinstance(payload, dict) or str(payload.get("token_type", "")).lower() != "bearer":
        raise CC98Error("CC98 令牌响应格式异常。")
    access = payload.get("access_token")
    refresh = payload.get("refresh_token") or (previous or {}).get("refresh")
    lifetime = payload.get("expires_in")
    if not isinstance(access, str) or not access or type(lifetime) is not int or lifetime <= 0:
        raise CC98Error("CC98 未返回有效访问令牌。")
    if refresh is not None and not isinstance(refresh, str):
        raise CC98Error("CC98 返回的刷新令牌格式异常。")
    granted = payload.get("scope") or (previous or {}).get("scope") or SCOPES
    if not isinstance(granted, str) or set(granted.split()) - set(SCOPES.split()):
        raise CC98Error("服务器返回了申请范围之外的权限，未保存授权。")
    if "cc98-api" not in granted.split():
        raise CC98Error("缺少 CC98 API 权限，未保存授权。" + LOGIN_TIP)
    # Ignore identity claims; this tool only needs delegated access to CC98.
    session = dict(client_id=CLIENT_ID, access=access, refresh=refresh,
                   cache_id=(previous or {}).get("cache_id") or secrets.token_hex(16),
                   expires=time.time() + lifetime, scope=granted)
    if previous and "last_search" in previous:
        session["last_search"] = previous["last_search"]
    label = alias or (previous or {}).get("alias")
    if label:
        session["alias"] = label
    store.save(session)
    return session


def exchange(code, verifier, *, alias=None):
    with store.locked():
        session = _grant({"grant_type": "authorization_code", "code": code,
                          "redirect_uri": CALLBACK, "code_verifier": verifier}, alias=alias)
        return bool(session.get("refresh"))


def _session():
    session = store.load()
    scopes = set((session or {}).get("scope", "").split())
    if (not session or session.get("client_id") != CLIENT_ID or
            "cc98-api" not in scopes or scopes - set(SCOPES.split())):
        raise CC98Error(LOGIN_TIP)
    return session


def _renew(session):
    refresh = session.get("refresh")
    if not refresh:
        raise CC98Error("CC98 未授予离线访问权限。" + LOGIN_TIP)
    return _grant({"grant_type": "refresh_token", "refresh_token": refresh}, session)


def cache_identity():
    """Partition the in-process cache across grants without keeping credentials in it."""
    with store.locked():
        session = _session()
        if session["expires"] <= time.time() + 90:
            return None
        if not session.get("cache_id"):
            session["cache_id"] = secrets.token_hex(16)
            store.save(session)
        return session["cache_id"]


def refresh_test():
    """Exercise real rotation once. Never output the credential."""
    with store.locked():
        session = _session()
        updated = _renew(session)
        return {"refreshed": True, "rotated": updated["refresh"] != session["refresh"]}


def status():
    with store.locked():
        session = _session()
        return {"scopes": session["scope"], "can_refresh": bool(session.get("refresh")),
                "access_remaining_seconds": max(0, int(session["expires"] - time.time()))}


def _access(path, failed=None, *, expected_grant=None):
    with store.locked():
        session = _session()
        if expected_grant is not None and session.get("cache_id") != expected_grant:
            raise CC98Error("账号授权已更换，请重新预览。")
        if session["expires"] <= time.time() + 90 or session["access"] == failed:
            session = _renew(session)
        if path == SEARCH:
            # Shared timestamp also spaces searches made from different Codex chats.
            delay = session.get("last_search", 0) + 1.1 - time.time()
            if delay > 0:
                time.sleep(min(delay, 1.1))
            session["last_search"] = time.time()
            store.save(session)
        return session["access"]


def get_json(path, params):
    if path != SEARCH and not re.fullmatch(r"/(?:topic/[1-9][0-9]*|Topic/[1-9][0-9]*/(?:post|hot-post))", path):
        raise CC98Error("仅允许搜索、读取主题信息、公开帖子和热评。")
    url = API + path + ("?" + urlencode(params, quote_via=quote) if params else "")
    failed = None
    retries = 0
    while True:
        access = _access(path, failed)
        code, data, delay = _request(url, bearer=access)
        if code == 200:
            return data
        if code == 401 and failed is None:
            failed = access
            continue
        if code == 429 or (code == 403 and data == "last_search_in_1_seconds"):
            if retries >= 2 or delay > 10:
                raise CC98Error(f"CC98 正在限流，请至少等待 {delay or 5} 秒再试。")
            time.sleep(max(delay, 1.1 if code == 403 else 5))
            retries += 1
            continue
        if code == 401:
            raise CC98Error("CC98 API 在刷新授权后仍返回 HTTP 401，请核对应用的 API 权限。")
        if code == 403:
            raise CC98Error("CC98 拒绝读取此内容（HTTP 403），请核对授权和版面可见性。")
        raise CC98Error(f"CC98 API 返回 HTTP {code} {data}。")
