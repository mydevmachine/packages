import base64
import hashlib
import http.client
import json
import os
import re
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .fake_engine import FakeEngine

from connectors_api.catalog import Catalog
from connectors_api.oauth import OAuth
from connectors_api.server import serve_public
from connectors_api.service import Connectors
from connectors_api.store import MemoryStore

HERE = os.path.dirname(os.path.abspath(__file__))
PUBLIC = "https://connectors.example.com"
REDIRECT = "https://client.example.net/callback"
VERIFIER = "v" * 64
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()


class Engine(FakeEngine):
    port = 0
    seen = []

    def mcp_target(self, group_ref):
        for group in self.group_rows.values():
            if group_ref in (group["id"], group["slug"]):
                return "127.0.0.1", self.port, f"/g/{group['id']}/mcp"
        return super().mcp_target("nobody")

    def opens(self, path, header):
        group = path.split("/")[2]
        return any("Bearer " + row["key"] == header for row in self.key_rows.get(group, []))


def upstream_for(engine):
    class Upstream(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):
            return None

        def do_POST(self):
            self.rfile.read(int(self.headers.get("content-length") or 0))
            engine.seen.append(self.headers.get("authorization"))
            ok = engine.opens(self.path, self.headers.get("authorization"))
            body = (b'{"result":{"tools":[{"name":"pets_list"}]}}' if ok else b"no")
            self.send_response(200 if ok else 401)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    return Upstream


class PublicDoor(unittest.TestCase):
    def setUp(self):
        self.engine = Engine()
        self.engine.seen = []
        self.upstream = ThreadingHTTPServer(("127.0.0.1", 0), upstream_for(self.engine))
        self.engine.port = self.upstream.server_address[1]
        self.app = Connectors(self.engine, Catalog(os.path.join(HERE, "catalog")), MemoryStore(), "https://box.example.ts.net:7480")
        self.app.public_url = PUBLIC
        self.now = [1000.0]
        self.oauth = OAuth(self.app, PUBLIC, clock=lambda: self.now[0])
        self.app.oauth = self.oauth
        self.server = serve_public(self.app, self.oauth, "127.0.0.1", 0)
        for server in (self.upstream, self.server):
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
        self.app.create_group({"name": "work"})
        self.app.create_group({"name": "personal"})
        self.key = self.app.create_key("work", "laptop")["key"]
        self.other = self.app.create_key("personal", "phone")["key"]
        self.app.publish_group("work", True)

    def call(self, method, path, body=None, headers=None, form=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.server.server_address[1], timeout=10)
        headers = dict(headers or {})
        data = None
        if form is not None:
            data, headers["Content-Type"] = urllib.parse.urlencode(form), "application/x-www-form-urlencoded"
        elif body is not None:
            data, headers["Content-Type"] = json.dumps(body), "application/json"
        connection.request(method, path, body=data, headers=headers)
        response = connection.getresponse()
        raw = response.read().decode()
        connection.close()
        try:
            return response, json.loads(raw)
        except ValueError:
            return response, raw

    def register(self, **more):
        return self.call("POST", f"/g/{more.pop('group', 'work')}/oauth/register", dict({"client_name": "Claude", "redirect_uris": [REDIRECT]}, **more))

    def asked(self, client_id, **more):
        return dict({"client_id": client_id, "redirect_uri": REDIRECT, "response_type": "code", "state": "s-1",
                     "code_challenge": CHALLENGE, "code_challenge_method": "S256", "resource": PUBLIC + "/g/work/mcp"}, **more)

    def approve(self, client_id, key, **more):
        response, page = self.call("POST", f"/g/{more.pop('group', 'work')}/oauth/authorize", form=dict(self.asked(client_id, **more), key=key))
        return response, page

    def tokens(self, group_key=None, **more):
        client_id = self.register()[1]["client_id"]
        response, _ = self.approve(client_id, group_key or self.key, **more)
        code = urllib.parse.parse_qs(urllib.parse.urlsplit(response.getheader("Location")).query)["code"][0]
        _, tokens = self.call("POST", "/g/work/oauth/token", form={"grant_type": "authorization_code", "code": code,
                                                             "code_verifier": VERIFIER, "client_id": client_id, "redirect_uri": REDIRECT})
        return client_id, tokens

    def tools(self, token, group="work"):
        headers = {"Authorization": "Bearer " + token} if token else {}
        return self.call("POST", f"/g/{group}/mcp", {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers)

    def test_nothing_of_the_admin_side_or_of_the_engine_is_there(self):
        paths = ["/", "/index.html", "/app.js", "/app.css", "/healthz", "/api/v1/status", "/api/v1/connections", "/api/v1/groups",
                 "/api/v1/session", "/api/v1/session/codes", "/api/v1/browse", "/api/v1/registry/refresh", "/oauth/callback",
                 "/auth/register", "/auth/login", "/auth/me", "/sources", "/sources/x/oauth/start", "/secrets", "/agents",
                 "/groups", "/tools", "/projects", "/a/mcp", "/g/work", "/g/work/mcp/x", "/g/work/other", "/g//mcp",
                 "/.well-known/other", "/.well-known/oauth-protected-resource/x", "/oauth", "/oauth/tokens", "/%2e%2e/api/v1/status",
                 "/oauth/register", "/oauth/authorize", "/oauth/token", "/oauth/revoke", "/.well-known/oauth-protected-resource",
                 "/.well-known/oauth-authorization-server", "/.well-known/openid-configuration",
                 "/g/personal/mcp", "/g/personal/oauth/register", "/g/personal/oauth/authorize", "/g/personal/oauth/token",
                 "/.well-known/oauth-protected-resource/g/personal/mcp", "/.well-known/oauth-authorization-server/g/personal/oauth",
                 "/g/nobody/mcp", "/g/nobody/oauth/register", "/.well-known/oauth-protected-resource/g/nobody/mcp",
                 "/g/work/oauth", "/g/work/oauth/keys", "/g/WORK/mcp", "/g/work%2F..%2Fpersonal/mcp"]
        for path in paths:
            for method in ("GET", "POST", "PUT", "PATCH", "DELETE"):
                response, body = self.call(method, path, {} if method != "GET" else None)
                self.assertEqual((response.status, body), (404, {"error": "not_found"}), f"{method} {path}")
        self.assertEqual(self.call("PUT", "/g/work/mcp", {})[0].status, 404)
        self.assertEqual(self.call("GET", "/g/work/oauth/token")[0].status, 404)
        self.assertEqual(self.call("GET", "/g/work/oauth/register")[0].status, 404)
        unpublished, missing = self.call("POST", "/g/personal/mcp", {}), self.call("POST", "/g/nobody/mcp", {})
        self.assertEqual((unpublished[0].status, unpublished[1], sorted(unpublished[0].getheaders())[1:]),
                         (missing[0].status, missing[1], sorted(missing[0].getheaders())[1:]))
        self.assertEqual(self.call("POST", "/g/personal/mcp", {}, {"Authorization": "Bearer " + self.other})[0].status, 404)

    def test_the_two_documents_say_where_to_sign_in(self):
        _, resource = self.call("GET", "/.well-known/oauth-protected-resource/g/work/mcp")
        self.assertEqual(resource, {"resource": PUBLIC + "/g/work/mcp", "authorization_servers": [PUBLIC + "/g/work/oauth"], "bearer_methods_supported": ["header"]})
        for path in ("/.well-known/oauth-authorization-server/g/work/oauth", "/g/work/oauth/.well-known/oauth-authorization-server",
                     "/.well-known/openid-configuration/g/work/oauth", "/g/work/oauth/.well-known/openid-configuration"):
            _, server = self.call("GET", path)
            self.assertEqual((server["issuer"], server["registration_endpoint"], server["authorization_endpoint"], server["token_endpoint"],
                              server["code_challenge_methods_supported"], server["token_endpoint_auth_methods_supported"]),
                             (PUBLIC + "/g/work/oauth", PUBLIC + "/g/work/oauth/register", PUBLIC + "/g/work/oauth/authorize",
                              PUBLIC + "/g/work/oauth/token", ["S256"], ["none"]), path)
        response, body = self.tools("")
        self.assertEqual((response.status, response.getheader("WWW-Authenticate")),
                         (401, f'Bearer resource_metadata="{PUBLIC}/.well-known/oauth-protected-resource/g/work/mcp"'))

    def test_a_client_registers_itself_with_a_redirect_address_that_is_safe(self):
        response, client = self.register()
        self.assertEqual((response.status, client["client_name"], client["token_endpoint_auth_method"]), (201, "Claude", "none"))
        self.assertTrue(client["client_id"].startswith("cmc_"))
        self.assertEqual(self.register(redirect_uris=["http://127.0.0.1:8123/cb"])[0].status, 201)
        for bad in (["http://client.example.net/cb"], ["javascript:alert(1)"], [], "x", ["https://a.example.net/#f"], ["https://x"] * 6):
            self.assertEqual(self.register(redirect_uris=bad)[0].status, 400, bad)

    def test_the_consent_page_names_the_client_and_no_group(self):
        client_id = self.register(client_name="<b>Claude</b>")[1]["client_id"]
        response, page = self.call("GET", "/g/work/oauth/authorize?" + urllib.parse.urlencode(self.asked(client_id)))
        self.assertEqual(response.status, 200)
        self.assertIn("&lt;b&gt;Claude&lt;/b&gt;", page)
        self.assertIn("client.example.net", page)
        visible = re.sub(r'<input type="hidden"[^>]*>', "", page)
        for secret in ("personal", "laptop", "everything", self.key):
            self.assertNotIn(secret, visible)
        self.assertEqual(visible.count("work"), 1)
        self.assertIn('action="/g/work/oauth/authorize"', visible)
        self.assertIn("frame-ancestors 'none'", response.getheader("Content-Security-Policy"))
        response, page = self.call("GET", "/g/work/oauth/authorize?" + urllib.parse.urlencode(self.asked("cmc_nobody")))
        self.assertEqual((response.status, response.getheader("Location")), (400, None))
        response, _ = self.call("GET", "/g/work/oauth/authorize?" + urllib.parse.urlencode(self.asked(client_id, redirect_uri="https://evil.example.org/cb")))
        self.assertEqual((response.status, response.getheader("Location")), (400, None))
        response, _ = self.call("GET", "/g/work/oauth/authorize?" + urllib.parse.urlencode(self.asked(client_id, code_challenge_method="plain")))
        self.assertEqual(response.status, 302)
        self.assertIn("error=invalid_request", response.getheader("Location"))

    def test_a_wrong_key_or_another_groups_key_is_just_a_wrong_key(self):
        client_id = self.register()[1]["client_id"]
        for key in ("cmd_wrong", self.other, ""):
            response, page = self.approve(client_id, key)
            self.assertEqual((response.status, response.getheader("Location")), (403, None))
            self.assertIn("That key does not open this address.", page)
            self.assertNotIn("personal", re.sub(r'<input type="hidden"[^>]*>', "", page))

    def test_the_whole_sign_in_ends_in_a_token_that_lists_the_groups_tools(self):
        client_id, tokens = self.tokens()
        self.assertEqual((tokens["token_type"], tokens["expires_in"]), ("Bearer", 3600))
        response, body = self.tools(tokens["access_token"])
        self.assertEqual((response.status, body), (200, {"result": {"tools": [{"name": "pets_list"}]}}))
        self.assertNotIn("Bearer " + tokens["access_token"], self.engine.seen)
        labels = [key["label"] for key in self.app.keys("work")]
        self.assertEqual((labels[0], labels[1][:8]), ("laptop", "Claude ("))
        stored = json.dumps(self.app.store.read())
        for token in (tokens["access_token"], tokens["refresh_token"], self.key):
            self.assertNotIn(token, stored)

    def test_a_token_and_a_client_belong_to_one_group(self):
        client_id, tokens = self.tokens()
        self.app.publish_group("personal", True)
        self.assertEqual(self.tools(tokens["access_token"], "personal")[0].status, 401)
        self.assertEqual(self.tools("cma_made-up")[0].status, 401)
        response, _ = self.call("GET", "/g/personal/oauth/authorize?" + urllib.parse.urlencode(self.asked(client_id)))
        self.assertEqual(response.status, 400)
        refresh = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id}
        self.assertEqual(self.call("POST", "/g/personal/oauth/token", form=refresh)[1]["error"], "invalid_grant")
        self.call("POST", "/g/personal/oauth/revoke", form={"token": tokens["access_token"]})
        self.assertEqual(self.tools(tokens["access_token"])[0].status, 200)

    def test_publishing_and_unpublishing_take_effect_at_once(self):
        self.assertEqual(self.tools(self.other, "personal")[0].status, 404)
        view = self.app.publish_group("personal", True)
        self.assertEqual((view["public_url"], view["can_publish"]), (PUBLIC + "/g/personal/mcp", True))
        self.assertEqual(self.tools(self.other, "personal")[0].status, 200)
        _, tokens = self.tokens()
        self.assertEqual(self.tools(tokens["access_token"])[0].status, 200)
        view = self.app.publish_group("work", False)
        self.assertEqual(view["public_url"], "")
        for path in ("/g/work/mcp", "/g/work/oauth/register", "/g/work/oauth/token"):
            self.assertEqual(self.call("POST", path, {})[0].status, 404, path)
        self.assertEqual(self.call("GET", "/.well-known/oauth-protected-resource/g/work/mcp")[0].status, 404)
        self.assertEqual([key["label"] for key in self.app.keys("work")], ["laptop"])
        self.assertEqual(self.app.store.read()["oauth"]["grants"], {})
        self.assertTrue(self.engine.key_opens(self.app.group("work")["id"], self.key))
        self.app.publish_group("work", True)
        self.assertEqual(self.tools(tokens["access_token"])[0].status, 401)
        self.assertEqual(self.tools(self.key)[0].status, 200)
        self.app.delete_group("personal")
        self.assertEqual(self.tools(self.other, "personal")[0].status, 404)

    def test_a_machine_with_no_public_host_publishes_nothing(self):
        self.app.oauth = None
        with self.assertRaises(Exception) as refused:
            self.app.publish_group("work", True)
        self.assertEqual(refused.exception.kind, "no_public_host")
        self.assertEqual((self.app.group("work")["public_url"], self.app.group("work")["can_publish"]), ("", False))

    def test_a_group_key_still_works_as_a_bearer(self):
        self.assertEqual(self.tools(self.key)[0].status, 200)
        self.assertEqual(self.tools(self.other)[0].status, 401)
        self.assertEqual(self.tools("")[0].status, 401)
        self.assertEqual(self.tools("cmd_wrong")[0].status, 401)

    def test_a_code_works_once_with_its_verifier_and_its_client(self):
        client_id = self.register()[1]["client_id"]
        location = self.approve(client_id, self.key)[0].getheader("Location")
        query = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)
        self.assertEqual((location.split("?")[0], query["state"]), (REDIRECT, ["s-1"]))
        form = {"grant_type": "authorization_code", "code": query["code"][0], "client_id": client_id, "code_verifier": "w" * 64}
        self.assertEqual(self.call("POST", "/g/work/oauth/token", form=form)[1]["error"], "invalid_grant")
        self.assertEqual(self.call("POST", "/g/work/oauth/token", form=dict(form, code_verifier=VERIFIER))[1]["error"], "invalid_grant")
        location = self.approve(client_id, self.key)[0].getheader("Location")
        code = urllib.parse.parse_qs(urllib.parse.urlsplit(location).query)["code"][0]
        self.now[0] += 121
        self.assertEqual(self.call("POST", "/g/work/oauth/token", form=dict(form, code=code, code_verifier=VERIFIER))[1]["error"], "invalid_grant")
        self.assertEqual(self.call("POST", "/g/work/oauth/token", form={"grant_type": "password"})[1]["error"], "unsupported_grant_type")

    def test_an_access_token_expires_and_a_refresh_makes_a_new_pair(self):
        client_id, tokens = self.tokens()
        self.now[0] += 3601
        self.assertEqual(self.tools(tokens["access_token"])[0].status, 401)
        form = {"grant_type": "refresh_token", "refresh_token": tokens["refresh_token"], "client_id": client_id}
        _, fresh = self.call("POST", "/g/work/oauth/token", form=form)
        self.assertEqual(self.tools(fresh["access_token"])[0].status, 200)
        self.assertEqual(self.call("POST", "/g/work/oauth/token", form=form)[1]["error"], "invalid_grant")
        self.assertEqual(self.call("POST", "/g/work/oauth/token", form=dict(form, refresh_token=fresh["refresh_token"], client_id="cmc_other"))[1]["error"],
                         "invalid_grant")
        self.assertEqual(len(self.app.keys("work")), 2)

    def test_revoking_ends_the_grant_and_takes_its_key_away(self):
        _, tokens = self.tokens()
        self.assertEqual(self.call("POST", "/g/work/oauth/revoke", form={"token": tokens["refresh_token"]})[0].status, 200)
        self.assertEqual(self.tools(tokens["access_token"])[0].status, 401)
        self.assertEqual([key["label"] for key in self.app.keys("work")], ["laptop"])
        self.assertEqual(self.app.store.read()["oauth"]["grants"], {})

    def test_revoking_the_key_in_the_keys_list_ends_the_grant_too(self):
        _, tokens = self.tokens()
        minted = [key for key in self.app.keys("work") if key["label"].startswith("Claude")][0]
        self.app.revoke_key("work", minted["id"])
        self.assertEqual(self.tools(tokens["access_token"])[0].status, 401)
        self.assertEqual(self.app.store.read()["oauth"]["grants"], {})

    def test_guessing_keys_on_the_consent_page_is_slowed(self):
        client_id = self.register()[1]["client_id"]
        answers = [self.approve(client_id, "cmd_guess")[0].status for _ in range(12)]
        self.assertEqual((answers[:10], answers[10:]), ([403] * 10, [429, 429]))
        self.now[0] += 61
        self.assertEqual(self.approve(client_id, self.key)[0].status, 302)

    def test_the_group_and_its_configuration_carry_the_public_address(self):
        group = self.app.group("work")
        self.assertEqual((group["public_url"], group["mcp_config"]["public_url"]), (PUBLIC + "/g/work/mcp", PUBLIC + "/g/work/mcp"))
        self.assertIn("Add custom connector", group["mcp_config"]["claude"])
        self.assertIn(PUBLIC + "/g/work/mcp", group["mcp_config"]["public"]["claude_code"])
        self.assertEqual(self.app.status()["public_url"], PUBLIC)
        quiet = self.app.group("personal")
        self.assertEqual((quiet["public_url"], quiet["mcp_config"]["claude"], "public" in quiet["mcp_config"]), ("", "", False))


if __name__ == "__main__":
    unittest.main()
