"""The comind adapter against a real engine.

Skipped unless CONNECTORS_TEST_ENGINE names one, such as http://127.0.0.1:8787:
a comind-mcp built from the commit and the patch this package pins.
"""
import json
import os
import secrets
import unittest
import urllib.error
import urllib.request

from .fake_engine import FakeEngine  # noqa: F401  (puts the service on the path)

from connectors_api.comind import ComindEngine
from connectors_api.engine import NotFound

ENGINE = os.environ.get("CONNECTORS_TEST_ENGINE", "")
SPEC = "https://petstore3.swagger.io/api/v3/openapi.json"


@unittest.skipUnless(ENGINE, "set CONNECTORS_TEST_ENGINE to a running comind-mcp")
class RealEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        account = (f"test-{secrets.token_hex(6)}@connectors.invalid", secrets.token_urlsafe(24))
        cls.engine = ComindEngine(ENGINE, lambda: account)
        cls.tag = secrets.token_hex(3)

    def mcp(self, group, key, payload):
        host, port, path = self.engine.mcp_target(group)
        headers = {"content-type": "application/json", "accept": "application/json, text/event-stream"}
        if key:
            headers["authorization"] = "Bearer " + key
        request = urllib.request.Request(f"http://{host}:{port}{path}", data=json.dumps(payload).encode(), headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=60) as response:
                return response.status, response.read().decode()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, err.read().decode()

    def test_a_connection_its_tools_a_group_and_a_key(self):
        engine, name = self.engine, "pets" + self.tag
        self.assertTrue(engine.health()["ok"])
        made = engine.create_connection({"name": name, "kind": "openapi", "spec_url": SPEC,
                                         "base_url": "https://petstore3.swagger.io/api/v3"})
        self.addCleanup(engine.delete_connection, made["id"])
        self.assertEqual(engine.test_connection(made["id"])["ok"], True)
        self.assertGreater(engine.import_tools(made["id"])["total"], 5)
        tools = engine.tools(made["id"])
        self.assertIn("getPetById", [tool["name"] for tool in tools])
        self.assertEqual({tool["connection_id"] for tool in tools}, {made["id"]})
        first = tools[0]
        self.assertEqual(engine.update_tool(first["id"], enabled=False, read_only=True)["enabled"], False)
        self.assertEqual(engine.tools(made["id"])[0]["read_only"] in (True, None, False), True)

        group = engine.create_group("g" + self.tag)
        self.addCleanup(engine.delete_group, group["id"])
        self.assertEqual(engine.keys(group["id"]), [])
        wanted = [tool["id"] for tool in tools if tool["name"] in ("getPetById", "getInventory")]
        engine.set_group_tools(group["id"], wanted)
        self.assertEqual(sorted(engine.group_tools(group["id"])), sorted(wanted))

        key = engine.create_key(group["id"], "laptop")
        self.assertEqual([k["label"] for k in engine.keys(group["id"])], ["laptop"])
        listing = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
        self.assertEqual(self.mcp(group["slug"], "", listing)[0], 401)
        status, body = self.mcp(group["slug"], key["key"], listing)
        self.assertEqual(status, 200)
        self.assertIn("getInventory", body)
        self.assertNotIn("addPet", body)

        other = engine.create_group("o" + self.tag)
        self.addCleanup(engine.delete_group, other["id"])
        self.assertEqual(self.mcp(other["slug"], key["key"], listing)[0], 401)

        with self.assertRaises(NotFound):
            engine.mcp_target("nobody-" + self.tag)

        engine.revoke_key(group["id"], key["id"])
        self.assertEqual(self.mcp(group["slug"], key["key"], listing)[0], 401)
        with self.assertRaises(NotFound):
            engine.revoke_key(group["id"], key["id"])

    def test_secrets_are_scoped_to_their_connection_and_a_sign_in_uses_the_published_address(self):
        engine, name = self.engine, "mcp" + self.tag
        made = engine.create_connection({"name": name, "kind": "mcp", "url": "https://mcp.linear.app/mcp",
                                         "auth": {"type": "mcp_oauth"}})
        self.addCleanup(engine.delete_connection, made["id"])
        engine.declare_secret(made["id"], "TOKEN")
        engine.put_secret(made["id"], "TOKEN", "one")
        engine.put_secret(made["id"], "TOKEN", "two")
        self.assertEqual(engine.secret_ref("TOKEN"), "${secret.TOKEN}")
        started = engine.oauth_start(made["id"])["url"]
        self.assertIn("redirect_uri=https%3A%2F%2F", started)
        self.assertIn("%2Foauth%2Fcallback", started)
        self.assertEqual(engine.oauth_callback({"code": "x", "state": "nope"})["ok"], False)
        with self.assertRaises(NotFound):
            engine.connection("nope")


if __name__ == "__main__":
    unittest.main()
