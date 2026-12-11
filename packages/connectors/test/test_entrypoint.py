import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENTRYPOINT = os.path.join(ROOT, "bin", "connectors")


class Service(BaseHTTPRequestHandler):
    seen = []

    def log_message(self, *args):
        return None

    def answer(self):
        body = self.rfile.read(int(self.headers.get("content-length") or 0)).decode()
        Service.seen.append((self.command, self.path, self.headers.get("authorization"), body))
        status, reply = 200, {"ok": True}
        if self.path == "/api/v1/groups/nope":
            status, reply = 404, {"error": {"kind": "not_found", "message": "no group is called 'nope'"}}
        raw = json.dumps(reply).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = answer


class Entrypoint(unittest.TestCase):
    def setUp(self):
        Service.seen = []
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Service)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.settings = os.path.join(self.folder.name, "connectors.json")
        self.token_file = os.path.join(self.folder.name, "env")
        with open(self.settings, "w", encoding="utf-8") as handle:
            json.dump({"listen": "127.0.0.1:%d" % self.server.server_address[1],
                       "base_url": "https://box.example.ts.net:7480", "publish": "tailnet"}, handle)
        with open(self.token_file, "w", encoding="utf-8") as handle:
            handle.write("# Written by the devmachine CLI.\nCONNECTORS_ADMIN_TOKEN='it'\\''s-a-token'\n")

    def run_it(self, *args, stdin="", env=None):
        base = {key: value for key, value in os.environ.items() if key != "CONNECTORS_ADMIN_TOKEN"}
        base.update(CONNECTORS_SETTINGS=self.settings, CONNECTORS_TOKEN_FILE=self.token_file)
        base.update(env or {})
        return subprocess.run([sys.executable, ENTRYPOINT, *args], input=stdin, env=base, capture_output=True, text=True)

    def test_a_call_carries_the_token_from_its_file_and_the_body_from_its_input(self):
        result = self.run_it("api", "post", "/api/v1/groups", stdin='{"name":"work"}\n')
        self.assertEqual((result.returncode, json.loads(result.stdout)), (0, {"ok": True}))
        self.assertEqual(Service.seen, [("POST", "/api/v1/groups", "Bearer it's-a-token", '{"name":"work"}')])

    def test_the_sourced_token_wins_over_the_file(self):
        self.run_it("api", "GET", "/api/v1/groups", env={"CONNECTORS_ADMIN_TOKEN": "sourced"})
        self.assertEqual(Service.seen[0][2], "Bearer sourced")

    def test_a_refusal_is_printed_and_ends_in_an_error(self):
        result = self.run_it("api", "GET", "/api/v1/groups/nope")
        self.assertEqual(result.returncode, 1)
        self.assertEqual(json.loads(result.stdout)["error"]["kind"], "not_found")

    def test_it_only_calls_the_api(self):
        for args in (("api", "GET", "/etc/passwd"), ("api", "GET", "/g/work/mcp"), ("api", "TRACE", "/api/v1/status"), ("api", "GET")):
            result = self.run_it(*args)
            self.assertEqual((result.returncode, json.loads(result.stdout)["error"]["kind"]), (1, "usage"), args)
        self.assertEqual(Service.seen, [])
        self.assertEqual(self.run_it("shell").returncode, 2)

    def test_an_admin_login_that_is_not_root_reads_the_token_through_sudo(self):
        hidden = os.path.join(self.folder.name, "root-only-env")
        os.rename(self.token_file, hidden)
        tools = os.path.join(self.folder.name, "bin")
        os.mkdir(tools)
        sudo = os.path.join(tools, "sudo")
        with open(sudo, "w", encoding="utf-8") as handle:
            handle.write('#!/bin/sh\n[ "$1" = -n ] && [ "$2" = cat ] && [ "$3" = "%s" ] && exec cat "%s"\nexit 1\n'
                         % (self.token_file, hidden))
        os.chmod(sudo, 0o755)
        result = self.run_it("api", "GET", "/api/v1/groups", env={"PATH": tools + os.pathsep + os.environ["PATH"]})
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(Service.seen[0][2], "Bearer it's-a-token")

    def test_a_sudo_that_asks_for_a_password_is_no_token_not_a_hang(self):
        os.remove(self.token_file)
        tools = os.path.join(self.folder.name, "bin")
        os.mkdir(tools)
        sudo = os.path.join(tools, "sudo")
        with open(sudo, "w", encoding="utf-8") as handle:
            handle.write("#!/bin/sh\necho 'sudo: a password is required' >&2\nexit 1\n")
        os.chmod(sudo, 0o755)
        result = self.run_it("api", "GET", "/api/v1/groups", env={"PATH": tools + os.pathsep + os.environ["PATH"]})
        self.assertEqual((result.returncode, json.loads(result.stdout)["error"]["kind"]), (1, "no_admin_token"))

    def test_no_token_says_how_to_deliver_one(self):
        result = self.run_it("api", "GET", "/api/v1/status", env={"CONNECTORS_TOKEN_FILE": "/nonexistent/env", "PATH": "/nonexistent"})
        self.assertEqual(result.returncode, 1)
        self.assertIn("devmachine secrets set connectors", json.loads(result.stdout)["error"]["message"])

    def test_a_service_that_is_down_is_an_answer_not_a_crash(self):
        self.server.shutdown()
        self.server.server_close()
        result = self.run_it("api", "GET", "/api/v1/status")
        self.assertEqual((result.returncode, json.loads(result.stdout)["error"]["kind"]), (1, "service_down"))
        status = json.loads(self.run_it("status").stdout)
        self.assertEqual((status["installed"], status["running"], status["admin_token"]), (True, False, True))

    def test_status_reports_what_is_there(self):
        status = json.loads(self.run_it("status").stdout)
        self.assertEqual((status["installed"], status["running"], status["base_url"]),
                         (True, True, "https://box.example.ts.net:7480"))
        self.assertEqual(status["service"], {"ok": True})


if __name__ == "__main__":
    unittest.main()
