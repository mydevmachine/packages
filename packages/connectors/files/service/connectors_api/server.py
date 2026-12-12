"""The Connectors API over HTTP, the screen's files, and the two doors that
lead to the engine: a group's MCP endpoint and the sign-in callback."""
import hmac
import html
import http.client
import json
import mimetypes
import os
import re
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .engine import EngineError
from .service import ApiError

API = "/api/v1"
COOKIE = "connectors_session"
BODY_LIMIT = 5 * 1024 * 1024
PROXY_BODY_LIMIT = 32 * 1024 * 1024
WEB = os.path.join(os.path.dirname(os.path.abspath(__file__)), "web")
NO_TOKEN = (
    "this machine has no admin token yet: run `devmachine secrets set connectors`, "
    "then `devmachine credentials push`"
)
FORWARDED = ("authorization", "content-type", "accept", "mcp-protocol-version", "mcp-session-id", "last-event-id")
SECURITY = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Content-Security-Policy": "default-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'",
}


def number(text):
    if not text:
        return 0
    if not text.isdigit() or int(text) > 100000:
        raise ApiError("page and limit are whole numbers")
    return int(text)


def routes(app):
    def body_of(request, key=None, default=None):
        body = request.json()
        return body if key is None else body.get(key, default)

    return [
        ("GET", "/status", lambda r: app.status()),
        ("GET", "/browse", lambda r: app.browse(r.arg("filter"), r.arg("q"), number(r.arg("page")), number(r.arg("limit")))),
        ("GET", "/browse/row", lambda r: app.browse_row(r.arg("key"))),
        ("GET", "/registry", lambda r: app.registry_status()),
        ("POST", "/registry/refresh", lambda r: app.registry_refresh()),
        ("GET", "/registry/entry", lambda r: app.registry_preview(r.arg("id"))),
        ("GET", "/catalog", lambda r: {"entries": app.catalog_list(r.arg("q"), r.arg("category"))}),
        ("GET", "/catalog/([^/]+)", lambda r, i: app.catalog_get(i)),
        ("GET", "/connections", lambda r: {"connections": app.connections(r.arg("origin"), r.arg("status"), r.arg("q"))}),
        ("POST", "/connections", lambda r: app.add_connection(body_of(r))),
        ("GET", "/connections/([^/]+)", lambda r, i: app.connection(i)),
        ("PATCH", "/connections/([^/]+)", lambda r, i: app.rename_connection(i, body_of(r, "name"))),
        ("DELETE", "/connections/([^/]+)", lambda r, i: app.remove_connection(i)),
        ("POST", "/connections/([^/]+)/test", lambda r, i: app.test_connection(i)),
        ("POST", "/connections/([^/]+)/refresh", lambda r, i: app.refresh(i)),
        ("POST", "/connections/([^/]+)/connect", lambda r, i: app.connect(i)),
        ("GET", "/connections/([^/]+)/tools", lambda r, i: {"tools": app.tools(i)}),
        ("PATCH", "/connections/([^/]+)/tools",
         lambda r, i: {"tools": app.set_tools(i, body_of(r, "enable", []), body_of(r, "disable", []))}),
        ("GET", "/setup", lambda r: {"setup": app.setup_list()}),
        ("GET", "/setup/([^/]+)", lambda r, i: app.setup_get(i)),
        ("PUT", "/setup/([^/]+)", lambda r, i: app.setup_set(i, body_of(r, "values"))),
        ("GET", "/groups", lambda r: {"groups": app.groups()}),
        ("POST", "/groups", lambda r: app.create_group(body_of(r))),
        ("GET", "/groups/([^/]+)", lambda r, g: app.group(g)),
        ("PATCH", "/groups/([^/]+)", lambda r, g: app.edit_group(g, body_of(r))),
        ("DELETE", "/groups/([^/]+)", lambda r, g: app.delete_group(g)),
        ("PUT", "/groups/([^/]+)/connections/([^/]+)",
         lambda r, g, c: app.set_group_connection(g, c, body_of(r, "tools", "all"))),
        ("DELETE", "/groups/([^/]+)/connections/([^/]+)", lambda r, g, c: app.remove_group_connection(g, c)),
        ("GET", "/groups/([^/]+)/keys", lambda r, g: {"keys": app.keys(g)}),
        ("POST", "/groups/([^/]+)/keys", lambda r, g: app.create_key(g, body_of(r, "label", ""))),
        ("POST", "/groups/([^/]+)/keys/([^/]+)/rotate", lambda r, g, k: app.rotate_key(g, k)),
        ("DELETE", "/groups/([^/]+)/keys/([^/]+)", lambda r, g, k: app.revoke_key(g, k)),
        ("GET", "/groups/([^/]+)/mcp-config", lambda r, g: app.mcp_config(g)),
    ]


def make_handler(app, admin_token):
    table = [(method, re.compile("^" + API + pattern + "$"), run) for method, pattern, run in routes(app)]
    secure = app.base_url.startswith("https://")

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "connectors"
        sys_version = ""

        def log_message(self, format, *args):
            return None

        def arg(self, name):
            return (self.query.get(name) or [""])[0]

        def read_body(self, limit):
            if "chunked" in (self.headers.get("transfer-encoding") or "").lower():
                return self.read_chunks(limit)
            try:
                length = int(self.headers.get("content-length") or 0)
            except ValueError:
                length = -1
            if length < 0:
                self.close_connection = True
                raise ApiError("the request has no readable length", 400)
            if length > limit:
                self.close_connection = True
                raise ApiError("the request is too large", 413, "too_large")
            return self.rfile.read(length) if length else b""

        def read_chunks(self, limit):
            body = b""
            self.close_connection = True
            while True:
                try:
                    size = int(self.rfile.readline(64).split(b";")[0].strip() or b"x", 16)
                except ValueError:
                    raise ApiError("the request body is not readable", 400)
                if size == 0:
                    break
                if size < 0 or len(body) + size > limit:
                    raise ApiError("the request is too large", 413, "too_large")
                body += self.rfile.read(size)
                self.rfile.readline(8)
            while self.rfile.readline(8192) not in (b"\r\n", b"\n", b""):
                pass
            self.close_connection = False
            return body

        def json(self):
            raw = self.raw
            if not raw.strip():
                return {}
            try:
                body = json.loads(raw)
            except ValueError:
                raise ApiError("the request body is not JSON")
            if not isinstance(body, dict):
                raise ApiError("send a JSON object")
            return body

        def send_body(self, status, body, content_type, headers=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for name, value in dict(SECURITY, **(headers or {})).items():
                self.send_header(name, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def send_json(self, status, value, headers=None):
            self.send_body(status, json.dumps(value).encode(), "application/json", headers)

        def fail(self, status, kind, message):
            self.send_json(status, {"error": {"kind": kind, "message": message}})

        def session(self):
            for part in (self.headers.get("cookie") or "").split(";"):
                name, _, value = part.strip().partition("=")
                if name == COOKIE:
                    return value
            return ""

        def bearer(self):
            scheme, _, value = (self.headers.get("authorization") or "").partition(" ")
            return value.strip() if scheme.lower() == "bearer" else ""

        def holds_token(self):
            given = self.bearer()
            return bool(admin_token and given) and hmac.compare_digest(given.encode(), admin_token.encode())

        def allowed(self):
            if self.holds_token():
                return True
            if not app.session_valid(self.session()):
                return False
            return self.command in ("GET", "HEAD") or self.headers.get("x-connectors") == "1"

        def handle_one(self):
            parts = urllib.parse.urlsplit(self.path)
            self.query = urllib.parse.parse_qs(parts.query)
            path = parts.path
            if path.startswith("/g/"):
                return self.proxy_mcp(path)
            self.raw = self.read_body(BODY_LIMIT)
            if path == "/oauth/callback" and self.command == "GET":
                return self.callback()
            if path == "/healthz":
                return self.send_json(200, {"ok": True})
            if path == API + "/session":
                return self.sessions()
            if path.startswith(API + "/"):
                return self.api(path)
            if self.command in ("GET", "HEAD"):
                return self.static(path)
            return self.fail(404, "not_found", "nothing answers here")

        def respond(self):
            try:
                self.handle_one()
            except ApiError as err:
                self.fail(err.status, err.kind, err.message)
            except EngineError as err:
                self.fail(err.status, err.kind, err.message)
            except (BrokenPipeError, ConnectionResetError):
                self.close_connection = True
            except (TypeError, AttributeError):
                self.fail(400, "invalid", "the request holds a value of the wrong type")
            except Exception as err:
                print(f"connectors: {self.command} {self.path.split('?')[0]} failed: {err!r}", flush=True)
                self.fail(500, "internal", "the service failed on this request: its log on the machine says why")

        do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = respond

        def api(self, path):
            if path == API + "/session/codes" and self.command == "POST":
                if not admin_token:
                    return self.fail(503, "no_admin_token", NO_TOKEN)
                if not self.holds_token():
                    return self.fail(401, "unauthorized", "a sign-in code is made with the admin token")
                return self.send_json(201, app.new_code())
            if not self.allowed():
                if not admin_token and not self.session():
                    return self.fail(503, "no_admin_token", NO_TOKEN)
                return self.fail(401, "unauthorized", "sign in, or send the admin token as a bearer token")
            known = False
            for method, pattern, run in table:
                found = pattern.match(path)
                if not found:
                    continue
                known = True
                if method == self.command:
                    result = run(self, *[urllib.parse.unquote(group) for group in found.groups()])
                    return self.send_json(201 if method == "POST" and "id" in (result or {}) else 200, result)
            if known:
                return self.fail(405, "method_not_allowed", f"{self.command} is not something this path takes")
            return self.fail(404, "not_found", "nothing answers here")

        def sessions(self):
            flags = "; Path=/; HttpOnly; SameSite=Strict" + ("; Secure" if secure else "")
            if self.command == "POST":
                token = app.redeem_code(self.json().get("code"))
                cookie = f"{COOKIE}={token}; Max-Age={30 * 24 * 3600}{flags}"
                return self.send_json(200, {"signed_in": True}, {"Set-Cookie": cookie})
            if self.command == "DELETE":
                app.end_session(self.session())
                return self.send_json(200, {"signed_in": False}, {"Set-Cookie": f"{COOKIE}=; Max-Age=0{flags}"})
            if self.command == "GET":
                return self.send_json(200, {"signed_in": app.session_valid(self.session()) or self.holds_token()})
            return self.fail(405, "method_not_allowed", "a session is made, read or ended")

        def static(self, path):
            name = "index.html" if path in ("", "/") else path.lstrip("/")
            full = os.path.realpath(os.path.join(WEB, name))
            if not full.startswith(os.path.realpath(WEB) + os.sep) or not os.path.isfile(full):
                return self.fail(404, "not_found", "nothing answers here")
            with open(full, "rb") as handle:
                body = handle.read()
            kind = mimetypes.guess_type(full)[0] or "application/octet-stream"
            if kind.startswith("text/") or kind.endswith("javascript"):
                kind += "; charset=utf-8"
            self.send_body(200, body, kind)

        def callback(self):
            query = {name: values[0] for name, values in self.query.items()}
            try:
                result = app.oauth_callback(query)
            except (ApiError, EngineError) as err:
                result = {"ok": False, "message": err.message}
            title = "Connected" if result["ok"] else "Not connected"
            note = "You can close this tab and go back to Connectors." if result["ok"] else result["message"]
            page = CALLBACK_PAGE.format(title=html.escape(title), note=html.escape(note),
                                        tone="ok" if result["ok"] else "bad")
            self.send_body(200 if result["ok"] else 400, page.encode(), "text/html; charset=utf-8")

        def proxy_mcp(self, path):
            found = re.match(r"^/g/([^/]+)/mcp$", path)
            if not found:
                return self.fail(404, "not_found", "a group's endpoint is /g/<group>/mcp")
            body = self.read_body(PROXY_BODY_LIMIT) or None
            try:
                host, port, target = app.engine.mcp_target(urllib.parse.unquote(found.group(1)))
            except EngineError as err:
                if err.status != 404:
                    raise
                return self.fail(404, "not_found", "no group answers at this address")
            headers = {name: self.headers[name] for name in FORWARDED if self.headers.get(name)}
            upstream = http.client.HTTPConnection(host, port, timeout=600)
            try:
                upstream.request(self.command, target, body=body, headers=headers)
                response = upstream.getresponse()
            except OSError:
                upstream.close()
                return self.fail(503, "engine_down", "the engine behind this endpoint does not answer")
            try:
                self.relay(response)
            finally:
                upstream.close()

        def relay(self, response):
            self.send_response(response.status)
            for name, value in response.getheaders():
                if name.lower() in ("content-type", "cache-control", "mcp-session-id"):
                    self.send_header(name, value)
            if response.status == 401:
                self.send_header("WWW-Authenticate", 'Bearer realm="connectors"')
            self.send_header("X-Content-Type-Options", "nosniff")
            sized = response.getheader("content-length")
            if sized is not None:
                self.send_header("Content-Length", sized)
            else:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            while True:
                piece = response.read1(65536)
                if not piece:
                    break
                if sized is None:
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
                else:
                    self.wfile.write(piece)
                self.wfile.flush()
            if sized is None:
                self.wfile.write(b"0\r\n\r\n")

    return Handler


CALLBACK_PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} · Connectors</title><link rel="stylesheet" href="/app.css"></head>
<body class="callback"><main class="callback-card"><span class="dot {tone}"></span>
<h1>{title}</h1><p>{note}</p></main></body></html>
"""


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    request_queue_size = 128

    def handle_error(self, request, client_address):
        return None


def serve(app, admin_token, host, port):
    return Server((host, port), make_handler(app, admin_token))
