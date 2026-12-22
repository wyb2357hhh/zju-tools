"""Interactive, loopback-only OAuth with S256 PKCE. No credentials in logs."""

import base64
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import secrets
import socket
import sys
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import cc98_auth as auth
import cc98_storage as store


LOCAL = urlsplit(auth.CALLBACK)


def challenge(verifier):
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


class Listener(HTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def get_request(self):
        conn, addr = super().get_request()
        conn.settimeout(4)
        return conn, addr

    def handle_error(self, *args):
        # Default traceback logging could include the authorization response.
        pass


class Callback(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, code, message="", location=None):
        body = message.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Length", str(len(body)))
        if location:
            self.send_header("Location", location)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        s = self.server
        if self.headers.get("Host") != LOCAL.netloc:
            return self.reply(400)
        if self.path == "/start" and not s.result:
            return self.reply(302, location=s.authorize)
        if self.path == "/done" and s.result:
            s.finished = True
            return self.reply(200, s.result)
        path = urlsplit(self.path)
        if path.path != LOCAL.path or s.result:
            return self.reply(404)
        try:
            p = parse_qs(path.query, max_num_fields=16)
        except ValueError:
            return self.reply(400)
        if (len(p.get("state", [])) != 1 or
                not secrets.compare_digest(p["state"][0].encode(), s.state.encode()) or
                p.get("iss", [auth.ISSUER]) != [auth.ISSUER]):
            return self.reply(400, "回调校验未通过，未保存任何信息。")
        if "error" in p or len(p.get("code", [])) != 1:
            s.result = "CC98 未完成授权。"
        else:
            try:
                durable = auth.exchange(p["code"][0], s.verifier, alias=s.alias)
                s.result = ("CC98 授权完成。已加密保存，支持离线续期。" if durable else
                            "CC98 已授予临时访问，但没有返回刷新令牌。")
                s.success = True
            except auth.CC98Error as e:
                s.result = str(e)
            except Exception:
                s.result = "本机处理 CC98 授权失败。请确认可写入当前用户的应用数据目录。"
        s.report(s.result)
        s.deadline = time.monotonic() + 15
        self.reply(303, location="/done")


def login(alias=None, report=None):
    if report is None:
        report = lambda text: print(text, flush=True)
    if not auth.CLIENT_ID:
        report(auth.CLIENT_TIP)
        return 1
    with Listener((LOCAL.hostname, LOCAL.port), Callback) as s:
        s.report, s.alias = report, alias
        s.timeout = 1
        s.verifier = secrets.token_urlsafe(48)
        s.state = secrets.token_urlsafe(32)
        s.authorize = auth.ISSUER + "/connect/authorize?" + urlencode({
            "client_id": auth.CLIENT_ID, "response_type": "code", "redirect_uri": auth.CALLBACK,
            "scope": auth.SCOPES, "code_challenge": challenge(s.verifier),
            "code_challenge_method": "S256", "state": s.state, "prompt": "consent",
        })
        s.finished = s.success = False
        s.result = ""
        s.deadline = time.monotonic() + 900
        report(f"请在浏览器打开 http://{LOCAL.netloc}/start ，15 分钟内有效。")
        while not s.finished and time.monotonic() < s.deadline:
            s.handle_request()
        if not s.result:
            report("授权等待超时。")
        return 0 if s.success else 1


def main():
    sys.stdout.reconfigure(encoding="utf-8")
    cmd = sys.argv[1:]
    if len(cmd) == 2 and cmd[0] == "--account":
        with store.account(int(cmd[1])):
            return login()
    if cmd == ["status"]:
        print(json.dumps(auth.status(), ensure_ascii=False))
    elif cmd == ["refresh-test"]:
        print(json.dumps(auth.refresh_test()))
    elif cmd == ["forget"]:
        with store.locked():
            store.clear()
        print("已清除本机授权缓存。可在 CC98 登录中心的授权管理中撤销授权。")
    elif not cmd:
        return login()
    else:
        print("usage: python login.py [status|refresh-test|forget|--account N]")
        return 2
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except auth.CC98Error as exc:
        print(str(exc))
        sys.exit(1)
    except (OSError, ValueError):
        print("无法启动本机回调或访问加密缓存。请检查端口占用和 Windows 用户。")
        sys.exit(1)
