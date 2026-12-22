import http.client
import json
import os
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .fake_engine import FakeEngine

from connectors_api.catalog import Catalog
from connectors_api.server import serve
from connectors_api.service import Connectors
from connectors_api.store import MemoryStore

HERE = os.path.dirname(os.path.abspath(__file__))
TOKEN = "admin-token-for-tests"


class Upstream(BaseHTTPRequestHandler):
    """Stands in for the engine's MCP endpoint: it wants one key and answers
    as a stream with no length, the way the real one does."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        return None

    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("content-length") or 0))
        if self.headers.get("authorization") != "Bearer group-key":
            self.send_response(401)
            self.send_header("WWW-Authenticate", 'Bearer resource_metadata="http://engine.invalid/.well-known/x"')
            self.send_header("Content-Length", "6")
            self.end_headers()
            self.wfile.write(b"denied")
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for piece in (b"event: message\n", b"data: " + self.path.encode() + b" " + body + b"\n\n"):
            self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
        self.wfile.write(b"0\r\n\r\n")


class Engine(FakeEngine):
    port = 0

    def mcp_target(self, group_ref):
        return "127.0.0.1", self.port, f"/g/{group_ref}/mcp"


class Api(unittest.TestCase):
    def setUp(self):
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        self.engine = Engine({"pets": [("listPets", True)]})
        self.engine.port = self.upstream.server_address[1]
        self.app = Connectors(self.engine, Catalog(os.path.join(HERE, "catalog")), MemoryStore(),
                              "https://box.example.ts.net:7480", fetch=lambda url: {})
        self.server = serve(self.app, self.token(), "127.0.0.1", 0)
        for server in (self.upstream, self.server):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)

    def token(self):
        return TOKEN

    def call(self, method, path, body=None, headers=None, token=TOKEN):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        headers = dict(headers or {})
        if token:
            headers["Authorization"] = "Bearer " + token
        connection.request(method, path, body=json.dumps(body) if body is not None else None, headers=headers)
        response = connection.getresponse()
        raw = response.read()
        connection.close()
        try:
            return response, json.loads(raw)
        except ValueError:
            return response, raw.decode()

    def test_the_tailnet_alone_is_not_enough(self):
        for token in ("", "wrong"):
            response, body = self.call("GET", "/api/v1/connections", token=token)
            self.assertEqual((response.status, body["error"]["kind"]), (401, "unauthorized"))
        self.assertEqual(self.call("GET", "/healthz", token="")[0].status, 200)

    def test_the_admin_token_opens_the_api(self):
        response, body = self.call("POST", "/api/v1/connections", {"name": "pets", "url": "https://pets.example.com/mcp"})
        self.assertEqual((response.status, body["status"], body["tools"]["total"]), (201, "connected", 1))
        response, body = self.call("GET", "/api/v1/connections?origin=custom")
        self.assertEqual([row["name"] for row in body["connections"]], ["pets"])
        response, body = self.call("GET", "/api/v1/browse?filter=installed&q=pets")
        self.assertEqual([(row["key"], row["state"], row["action"]) for row in body["rows"]],
                         [("connection:pets", "connected", "none")])
        self.assertEqual(self.call("GET", "/api/v1/browse?filter=mine")[0].status, 400)
        response, body = self.call("POST", "/api/v1/groups", {"name": "everything", "all": True})
        self.assertEqual((response.status, body["all"], body["connections"][0]["name"]), (201, True, "pets"))
        response, body = self.call("PUT", "/api/v1/groups/everything/connections/pets", {"tools": "all"})
        self.assertEqual((response.status, body["error"]["kind"]), (409, "holds_all"))
        self.assertEqual(self.call("DELETE", "/api/v1/connections/pets")[0].status, 200)

    def test_refusals_carry_their_kind_and_status(self):
        cases = [("GET", "/api/v1/connections/nope", None, 404, "not_found"),
                 ("POST", "/api/v1/connections", {"name": "Bad Name", "url": "https://x.example.com"}, 400, "invalid"),
                 ("PUT", "/api/v1/status", None, 405, "method_not_allowed"),
                 ("GET", "/api/v1/nope", None, 404, "not_found")]
        for method, path, body, status, kind in cases:
            response, answer = self.call(method, path, body)
            self.assertEqual((response.status, answer["error"]["kind"]), (status, kind), path)
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        connection.request("POST", "/api/v1/groups", body="{not json", headers={"Authorization": "Bearer " + TOKEN})
        self.assertEqual(connection.getresponse().status, 400)
        connection.close()

    def test_a_code_signs_the_screen_in_and_a_write_needs_its_own_header(self):
        self.assertEqual(self.call("POST", "/api/v1/session/codes", token="")[0].status, 401)
        code = self.call("POST", "/api/v1/session/codes")[1]["code"]
        response, _ = self.call("POST", "/api/v1/session", {"code": code}, token="")
        cookie = response.getheader("Set-Cookie")
        for flag in ("HttpOnly", "SameSite=Strict", "Secure"):
            self.assertIn(flag, cookie)
        session = {"Cookie": cookie.split(";")[0]}
        self.assertEqual(self.call("GET", "/api/v1/groups", headers=session, token="")[0].status, 200)
        self.assertEqual(self.call("POST", "/api/v1/groups", {"name": "work"}, headers=session, token="")[0].status, 401)
        marked = dict(session, **{"X-Connectors": "1"})
        self.assertEqual(self.call("POST", "/api/v1/groups", {"name": "work"}, headers=marked, token="")[0].status, 201)
        self.assertEqual(self.call("POST", "/api/v1/session", {"code": code}, token="")[0].status, 401)
        self.call("DELETE", "/api/v1/session", headers=marked, token="")
        self.assertEqual(self.call("GET", "/api/v1/groups", headers=session, token="")[0].status, 401)

    def test_a_body_sent_in_chunks_is_read_whole(self):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        connection.putrequest("POST", "/api/v1/groups")
        connection.putheader("Authorization", "Bearer " + TOKEN)
        connection.putheader("Transfer-Encoding", "chunked")
        connection.endheaders()
        connection.send(b'8\r\n{"name":\r\n7\r\n"work"}\r\n0\r\n\r\n')
        self.assertEqual(connection.getresponse().status, 201)
        connection.close()
        self.assertEqual(self.call("GET", "/api/v1/groups/work")[0].status, 200)

    def test_a_length_that_does_not_read_and_a_value_of_the_wrong_type_are_refused(self):
        for length in ("abc", "-1"):
            connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
            connection.putrequest("POST", "/api/v1/groups")
            connection.putheader("Authorization", "Bearer " + TOKEN)
            connection.putheader("Content-Length", length)
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 400, length)
            connection.close()
        response, body = self.call("POST", "/api/v1/groups", {"name": 5})
        self.assertEqual((response.status, body["error"]["kind"]), (400, "invalid"))

    def test_a_group_endpoint_passes_the_key_and_the_stream_through(self):
        response, body = self.call("POST", "/g/work/mcp", {"jsonrpc": "2.0"}, token="group-key")
        self.assertEqual((response.status, response.getheader("Content-Type")), (200, "text/event-stream"))
        self.assertEqual(body, 'event: message\ndata: /g/work/mcp {"jsonrpc": "2.0"}\n\n')

    def test_a_group_endpoint_refuses_the_admin_token_and_hides_the_engine(self):
        response, body = self.call("POST", "/g/work/mcp", {})
        self.assertEqual((response.status, body), (401, "denied"))
        self.assertEqual(response.getheader("WWW-Authenticate"), 'Bearer realm="connectors"')
        self.assertEqual(self.call("POST", "/g/work/other", {})[0].status, 404)
        self.assertEqual(self.call("GET", "/auth/register")[0].status, 404)

    def test_the_callback_finishes_a_sign_in_and_says_so_in_a_page(self):
        row = self.call("POST", "/api/v1/connections", {"catalog": "tracker"})[1]
        response, page = self.call("GET", f"/oauth/callback?code=abc&state={row['id']}", token="")
        self.assertEqual(response.status, 200)
        self.assertIn("Connected", page)
        self.assertEqual(self.call("GET", "/api/v1/connections/tracker")[1]["status"], "connected")
        response, page = self.call("GET", "/oauth/callback?code=abc&state=<script>", token="")
        self.assertEqual(response.status, 400)
        self.assertNotIn("<script>", page)

    def test_the_screen_is_served_and_nothing_outside_its_folder(self):
        response, page = self.call("GET", "/", token="")
        self.assertEqual(response.status, 200)
        self.assertIn("/app.js", page)
        self.assertIn("default-src 'self'", response.getheader("Content-Security-Policy"))
        self.assertEqual(self.call("GET", "/app.css", token="")[0].status, 200)
        for path in ("/../server.py", "/%2e%2e/server.py", "/nope.js"):
            self.assertEqual(self.call("GET", path, token="")[0].status, 404, path)


class NoToken(Api):
    def token(self):
        return ""

    def test_the_api_says_how_to_deliver_a_token(self):
        for method, path in (("GET", "/api/v1/status"), ("POST", "/api/v1/session/codes")):
            response, body = self.call(method, path, token="anything")
            self.assertEqual((response.status, body["error"]["kind"]), (503, "no_admin_token"))
            self.assertIn("devmachine secrets set connectors", body["error"]["message"])


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    suite.addTests(loader.loadTestsFromTestCase(Api))
    suite.addTest(NoToken("test_the_api_says_how_to_deliver_a_token"))
    return suite


if __name__ == "__main__":
    unittest.main()
