"""The commands the app's Connectors screen runs, against the real service
with an engine that lives in memory: what each one prints is the contract."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest

from .fake_engine import FakeEngine

from connectors_api.catalog import Catalog
from connectors_api.server import serve
from connectors_api.service import Connectors
from connectors_api.store import MemoryStore

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
ENTRYPOINT = os.path.join(ROOT, "bin", "connectors")
BASE = "https://box.example.ts.net:7480"
UPSTREAM = {"pets": [("listPets", None), ("addPet", None)], "billing": [("listInvoices", None)],
            "tracker": [("list_issues", None)], "notes": [("search", None)]}
SPEC = {"paths": {"/pets": {"get": {"operationId": "listPets"}, "post": {"operationId": "addPet"}}}}


class Screen(unittest.TestCase):
    def setUp(self):
        self.engine = FakeEngine({name: list(tools) for name, tools in UPSTREAM.items()})
        self.app = Connectors(self.engine, Catalog(os.path.join(HERE, "catalog")), MemoryStore(), BASE, fetch=lambda url: SPEC)
        self.server = serve(self.app, "token", "127.0.0.1", 0)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        settings = os.path.join(self.folder.name, "connectors.json")
        with open(settings, "w", encoding="utf-8") as handle:
            json.dump({"listen": "127.0.0.1:%d" % self.server.server_address[1]}, handle)
        self.env = dict(os.environ, CONNECTORS_SETTINGS=settings, CONNECTORS_ADMIN_TOKEN="token")

    def run_it(self, *args, values=None, item=None, raw=None):
        sent = raw if raw is not None else json.dumps({"values": values or {}, "item": item or {}})
        result = subprocess.run([sys.executable, ENTRYPOINT, *args], input=sent, env=self.env, capture_output=True, text=True)
        lines = result.stdout.strip().splitlines()
        self.assertLessEqual(len(lines), 1, result.stdout)
        return result.returncode, (json.loads(lines[0]) if lines else None), result.stderr

    def source(self, *args):
        code, data, err = self.run_it(*args, raw="")
        self.assertEqual(code, 0, err)
        return data

    def act(self, *args, **values):
        code, data, err = self.run_it(*args, values=values)
        self.assertEqual(code, 0, err)
        self.assertIsInstance(data["ok"], bool)
        self.extra = {key: data.pop(key) for key in ("item", "removed", "refresh") if key in data}
        return data

    def rows(self):
        return {row["id"]: row for row in self.source("connectors")["items"]}

    def add_pets(self):
        return self.act("add-custom", name="pets", kind="openapi", spec_url="https://pets.example.com/o.json",
                        base_url="https://pets.example.com")

    def test_the_list_is_every_connector_with_a_state_a_row_can_be_filtered_and_acted_on_by(self):
        self.add_pets()
        self.app.add_connection({"catalog": "tracker"})
        rows = self.rows()
        self.assertEqual(sorted(rows), ["catalog:billing", "catalog:chat", "connection:pets", "connection:tracker"])
        for row in rows.values():
            self.assertEqual(sorted(row), sorted(["id", "name", "connection", "catalog", "detail", "category", "origin",
                                                  "installed", "state", "status", "setup", "kind", "groups", "tools", "shelf"]))
            self.assertTrue(all(isinstance(value, str) for value in row.values()), row)
        pets, tracker, chat = rows["connection:pets"], rows["connection:tracker"], rows["catalog:chat"]
        self.assertEqual((pets["state"], pets["installed"], pets["origin"], pets["setup"], pets["detail"]),
                         ("connected", "true", "custom", "false", "2 of 2 tools on · in no group"))
        self.assertEqual((tracker["state"], tracker["status"], tracker["origin"]), ("needs_auth", "needs sign-in", "catalog"))
        self.assertEqual((chat["state"], chat["installed"], chat["setup"], chat["name"]), ("available", "false", "true", "Chat"))

    def test_connect_adds_a_catalog_row_and_hands_back_the_page_to_sign_in_on(self):
        answer = self.act("connect", "catalog:tracker")
        self.assertEqual(answer["ok"], True)
        self.assertIn("redirect_uri=" + BASE + "/oauth/callback", answer["url"])
        self.assertEqual(self.source("state", "catalog:tracker"), {"id": "catalog:tracker", "connection": "tracker", "state": "needs_auth", "message": ""})
        self.app.oauth_callback({"code": "c", "state": self.app.connection("tracker")["id"]})
        self.assertEqual(self.source("state", "catalog:tracker")["state"], "connected")
        self.assertEqual(self.act("connect", "connection:tracker"), {"ok": True, "message": "Tracker is connected."})

    def test_a_row_that_is_not_added_is_available_to_the_wait(self):
        self.assertEqual(self.source("state", "catalog:tracker"), {"id": "catalog:tracker", "state": "available"})

    def test_connect_asks_for_the_fields_a_service_needs_and_marks_the_missing_ones(self):
        fields = self.source("setup-fields", "catalog:billing")["fields"]
        self.assertEqual(fields, [{"id": "token", "title": "API key", "type": "secret", "required": True, "help": "Make one under Developers."}])
        answer = self.act("connect", "catalog:billing")
        self.assertEqual((answer["ok"], answer["errors"]), (False, {"token": "This is needed."}))
        self.assertEqual(self.act("connect", "connection:billing", token="sk_x"), {"ok": True, "message": "Billing is connected."})
        self.assertEqual(self.rows()["connection:billing"]["state"], "connected")
        again = self.source("setup-fields", "connection:billing")["fields"][0]
        self.assertEqual((again["required"], again["placeholder"]), (False, "set: type to replace"))
        self.assertNotIn("sk_x", json.dumps([self.rows(), self.source("setup"), again]))

    def test_what_it_needs_first_names_the_steps_and_the_redirect_address(self):
        steps = self.source("setup-steps", "catalog:chat")
        self.assertEqual((steps["name"], steps["redirect_url"], steps["setup"]), ("Chat", BASE + "/oauth/callback", "true"))
        self.assertEqual(steps["steps"], "1. Create an app and add " + BASE + "/oauth/callback as a redirect URL.")
        self.act("connect", "catalog:chat", client_id="A1")
        self.assertEqual(self.source("setup-steps", "connection:chat")["redirect_url"], BASE + "/oauth/callback")
        self.assertEqual(self.source("setup-steps", "catalog:billing")["redirect_url"], "")
        self.assertEqual(steps["note"], steps["steps"] + "\n\nRedirect URL to register: " + BASE + "/oauth/callback")
        self.assertEqual(self.source("setup-steps", "catalog:billing")["note"], "")

    def test_the_setup_list_counts_what_waits_and_configure_saves_it(self):
        self.app.add_connection({"catalog": "billing"})
        row = self.source("setup")[0]
        self.assertEqual((row["id"], row["complete"], row["state"], row["detail"]),
                         ("connection:billing", "false", "needs configuration", "Missing: API key"))
        self.assertEqual(self.act("setup-set", "connection:billing"), {"ok": False, "message": "Nothing was typed."})
        self.assertEqual(self.act("setup-set", "connection:billing", token="sk_x"), {"ok": True, "message": "Saved."})
        self.assertEqual(self.source("setup")[0]["complete"], "true")

    def test_a_custom_connector_is_checked_field_by_field(self):
        self.assertEqual(self.act("add-custom", name="x", kind="mcp")["errors"], {"url": "The address of the MCP server."})
        answer = self.act("add-custom", name="hooks", kind="http", base_url="https://h.example.com", endpoints="ping GET /ping")
        self.assertIn("does not read: ping GET /ping", answer["errors"]["endpoints"])
        self.assertIn("header_value", self.act("add-custom", name="x", kind="mcp", url="https://x.example.com/mcp", header_name="Authorization")["errors"])
        self.assertIn("name", self.act("add-custom", name="Bad Name", kind="mcp", url="https://x.example.com/mcp")["errors"])
        self.assertEqual(self.add_pets(), {"ok": True, "message": "pets is connected, with 2 tools."})
        self.assertIn("name", self.add_pets()["errors"])
        answer = self.act("add-custom", name="notes", kind="mcp", url="https://notes.example.com/mcp", oauth=True,
                          header_name="X-Key", header_value="s3cr3t")
        self.assertEqual(answer, {"ok": True, "message": "notes was added. Press Sign in on its row."})
        self.assertEqual(self.engine.secrets[(self.app.connection("notes")["id"], "HEADER_X_KEY")], "s3cr3t")
        answer = self.act("add-custom", name="hooks", kind="http", base_url="https://h.example.com", endpoints="ping=get /ping\n")
        self.assertEqual(answer["ok"], True)

    def test_row_actions_test_refresh_rename_and_remove(self):
        self.add_pets()
        self.assertEqual(self.act("test", "connection:pets"), {"ok": True, "message": "pets answers: reachable"})
        self.engine.upstream["pets"].append(("getPet", True))
        self.assertEqual(self.act("refresh", "connection:pets"), {"ok": True, "message": "pets has 3 tools: 1 new, 0 gone."})
        self.assertIn("name", self.act("rename", "connection:pets", name="Bad Name")["errors"])
        self.assertEqual(self.act("rename", "connection:pets", name="petstore"), {"ok": True, "message": "Renamed."})
        self.assertEqual(self.act("remove", "connection:petstore"), {"ok": True, "message": "petstore was removed."})
        self.assertEqual(self.act("test", "connection:petstore")["ok"], False)

    def test_tools_are_turned_off_and_on_from_two_lists(self):
        self.add_pets()
        fields = self.source("tools-fields", "connection:pets")["fields"]
        self.assertEqual([(f["id"], f["type"], f["options"]) for f in fields], [("disable", "multi-select", ["addPet", "listPets"])])
        self.assertEqual(self.act("tools-set", "connection:pets", disable=["addPet"]), {"ok": True, "message": "Saved."})
        fields = self.source("tools-fields", "connection:pets")["fields"]
        self.assertEqual([(f["id"], f["options"]) for f in fields], [("disable", ["listPets"]), ("enable", ["addPet"])])
        self.assertEqual(self.act("tools-set", "connection:pets"), {"ok": True, "message": "Nothing was changed."})

    def test_a_group_with_everything_or_one_you_pick(self):
        self.add_pets()
        self.assertIn("holds every connection", self.act("group-new", name="everything", holds="everything")["message"])
        self.assertIn("is empty. Use Add or change a connection", self.act("group-new", name="work", holds="chosen", description="day job")["message"])
        self.assertIn("name", self.act("group-new", name="work")["errors"])
        groups = {row["id"]: row for row in self.source("groups")}
        self.assertEqual((groups["everything"]["holds"], groups["everything"]["all"], groups["everything"]["detail"]),
                         ("everything", "true", "pets (2)"))
        self.assertEqual((groups["work"]["holds"], groups["work"]["detail"], groups["work"]["keys"], groups["work"]["url"]),
                         ("chosen", "day job · no connections yet", "0 keys", BASE + "/g/work/mcp"))

    def test_choosing_the_connections_and_tools_of_a_group(self):
        self.add_pets()
        self.act("add-custom", name="notes", kind="mcp", url="https://notes.example.com/mcp")
        self.act("group-new", name="work", holds="chosen")
        fields = {f["id"]: f for f in self.source("group-fields", "work")["fields"]}
        self.assertEqual(sorted(fields), ["everything", "mode_notes", "mode_pets", "tools_notes", "tools_pets"])
        self.assertEqual((fields["everything"]["type"], fields["everything"]["default"]), ("toggle", "false"))
        self.assertEqual((fields["mode_pets"]["default"], fields["mode_pets"]["when"], fields["tools_pets"]["when"]),
                         ("out", "form.everything == false", "form.mode_pets == chosen"))
        self.assertEqual(fields["tools_pets"]["options"], ["addPet", "listPets"])
        self.assertEqual(self.act("group-set", "work", everything=False, mode_pets="read-only", mode_notes="chosen", tools_notes=["search"]),
                         {"ok": True, "message": "Saved."})
        held = {c["name"]: (c["mode"], c["tool_names"]) for c in self.app.group("work")["connections"]}
        self.assertEqual(held, {"notes": ("specific", ["search"]), "pets": ("read-only", ["listPets"])})
        fields = {f["id"]: f for f in self.source("group-fields", "work")["fields"]}
        self.assertEqual((fields["mode_pets"]["default"], fields["mode_notes"]["default"]), ("read-only", "chosen"))
        self.assertIn("Leave empty to keep", fields["tools_notes"]["help"])
        self.act("group-set", "work", everything=False, mode_pets="out", mode_notes="chosen")
        self.assertEqual([c["name"] for c in self.app.group("work")["connections"]], ["notes"])
        refused = self.act("group-set", "work", everything=False, mode_notes="read-only")
        self.assertIn("mode_notes", refused["errors"])
        self.assertIn("tools_pets", self.act("group-set", "work", everything=False, mode_pets="chosen")["errors"])
        self.assertEqual(self.act("group-set", "work", everything=True), {"ok": True, "message": "work holds every connection."})
        self.assertEqual(self.app.group("work")["all"], True)
        self.act("group-set", "work", everything=False, mode_pets="out")
        self.assertEqual([c["name"] for c in self.app.group("work")["connections"]], ["notes"])
        self.assertEqual(self.act("group-delete", "work"), {"ok": True, "message": "work was deleted, with its keys."})

    def test_one_connection_of_a_group_with_its_tools_checked(self):
        self.add_pets()
        self.act("group-new", name="work", holds="chosen")
        self.assertEqual(self.source("connections"), [{"id": "pets", "name": "pets", "detail": "pets · 2 tools"}])
        self.assertEqual(self.source("member-fields", "work", "pets")["fields"],
                         [{"id": "tools", "title": "Tools of pets", "type": "multi-select", "options": ["addPet", "listPets"], "default": []}])
        self.assertEqual(self.act("member-set", "work", "pets", mode="chosen")["errors"], {"tools": "Choose at least one tool."})
        self.assertEqual(self.act("member-set", "work", "pets", mode="chosen", tools=["addPet"]), {"ok": True, "message": "pets is in work."})
        self.assertEqual(self.source("member-fields", "work", "pets")["fields"][0]["default"], ["addPet"])
        self.assertEqual(self.source("group-members", "work"), [{"id": "pets", "name": "pets", "detail": "1 tools · chosen tools"}])
        self.act("member-set", "work", "pets", mode="read-only")
        self.assertEqual(self.source("group-members", "work")[0]["detail"], "1 tools · read-only tools")
        self.act("member-set", "work", "pets")
        self.assertEqual(self.source("group-members", "work")[0]["detail"], "2 tools · all tools")
        self.assertEqual(self.act("member-set", "work", "pets", mode="out"), {"ok": True, "message": "pets is out of work."})
        self.assertEqual(self.source("group-members", "work"), [])
        self.act("add-custom", name="notes", kind="mcp", url="https://notes.example.com/mcp")
        self.assertIn("mode", self.act("member-set", "work", "notes", mode="read-only")["errors"])

    def test_a_group_is_switched_to_everything_and_back(self):
        self.add_pets()
        self.act("group-new", name="work", holds="chosen")
        self.assertEqual(self.act("group-all", "work", "on"), {"ok": True, "message": "work holds every connection, now and later."})
        self.assertEqual(self.source("groups")[0]["all"], "true")
        self.assertEqual(self.act("member-set", "work", "pets", mode="out")["ok"], False)
        self.assertIn("takes no new connection", self.act("group-all", "work", "off")["message"])
        self.assertEqual(self.source("group-members", "work")[0]["detail"], "2 tools · all tools")
        self.assertEqual(self.act("group-all", "work", "maybe")["ok"], False)

    def test_the_keys_of_one_group(self):
        self.act("group-new", name="work", holds="chosen")
        self.assertEqual(self.source("group-keys", "work"), [])
        self.act("agent", "work", label="laptop")
        row = self.source("group-keys", "work")[0]
        self.assertEqual((row["label"], row["detail"][:20]), ("laptop", "starts with cmd_k"[:17] + row["detail"][17:20]))

    def test_tools_are_one_list_with_the_ones_that_are_on_checked(self):
        self.add_pets()
        field = self.source("tools-list", "connection:pets")["fields"][0]
        self.assertEqual((field["id"], field["type"], field["options"], field["default"]),
                         ("on", "multi-select", ["addPet", "listPets"], ["addPet", "listPets"]))
        self.assertEqual(self.act("tools-save", "connection:pets", on=["listPets"]), {"ok": True, "message": "Saved."})
        self.assertEqual(self.source("tools-list", "connection:pets")["fields"][0]["default"], ["listPets"])
        self.assertEqual(self.act("tools-save", "connection:pets", on=["listPets"]), {"ok": True, "message": "Nothing was changed."})
        self.act("tools-save", "connection:pets", on=[])
        self.assertEqual(self.source("tools-list", "connection:pets")["fields"][0]["default"], [])
        self.assertEqual(self.act("tools-save", "connection:pets"), {"ok": True, "message": "Nothing was changed."})
        self.app.add_connection({"catalog": "tracker"})
        self.assertEqual(self.source("tools-list", "connection:tracker"), {"fields": []})

    def test_the_list_is_paged_searched_and_filtered_on_the_machine(self):
        self.add_pets()
        self.app.add_connection({"catalog": "tracker"})
        everything = self.source("connectors")
        self.assertEqual((len(everything["items"]), everything["total"], everything["more"]), (4, 4, False))
        first = self.source("connectors", "--search=", "--show=", "--page=1", "--limit=3")
        second = self.source("connectors", "--search=", "--show=", "--page=2", "--limit=3")
        self.assertEqual(([r["id"] for r in first["items"]], first["total"], first["more"]),
                         (["connection:pets", "connection:tracker", "catalog:billing"], 4, True))
        self.assertEqual(([r["id"] for r in second["items"]], second["total"], second["more"]), (["catalog:chat"], 4, False))
        self.assertEqual(self.source("connectors", "--page=9", "--limit=3"), {"items": [], "total": 4, "more": False})
        shown = {show: [r["id"] for r in self.source("connectors", "--show=" + show)["items"]]
                 for show in ("installed", "verified", "custom", "registry")}
        self.assertEqual(shown, {"installed": ["connection:pets", "connection:tracker"], "custom": ["connection:pets"], "registry": [],
                                 "verified": ["connection:tracker", "catalog:billing", "catalog:chat"]})
        for words, ids in (("needs auth", ["connection:tracker"]), ("COMMUNICATION", ["catalog:chat"]), ("verified pay", ["catalog:billing"]),
                           ("nothing-like-it", [])):
            found = self.source("connectors", "--search=" + words, "--limit=50", "--page=1")
            self.assertEqual(([r["id"] for r in found["items"]], found["total"]), (ids, len(ids)), words)
        for bad in (["--show=mine"], ["--limit=ten"], ["--order=x"], ["pets"]):
            self.assertEqual(self.run_it("connectors", *bad, raw="")[0], 1, bad)

    def test_an_action_on_a_row_answers_with_that_row_and_reads_nothing_else_again(self):
        self.act("connect", "catalog:tracker")
        self.assertEqual((self.extra["item"]["id"], self.extra["item"]["state"], self.extra["item"]["connection"], self.extra["refresh"]),
                         ("catalog:tracker", "needs_auth", "tracker", ["setup"]))
        self.assertEqual(sorted(self.extra["item"]), sorted(self.rows()["connection:tracker"]))
        self.add_pets()
        self.assertEqual(self.extra, {"refresh": ["connectors", "connections"]})
        self.act("test", "connection:pets")
        self.assertEqual((self.extra["item"]["id"], self.extra["item"]["state"], "refresh" in self.extra), ("connection:pets", "connected", False))
        self.act("tools-save", "connection:pets", on=["listPets"])
        self.assertEqual(self.extra["item"]["tools"], "1 of 2")
        self.engine.upstream["pets"].append(("getPet", True))
        self.act("refresh", "connection:pets")
        self.assertEqual(self.extra["item"]["tools"], "2 of 3")
        self.act("connect", "catalog:billing", token="sk_x")
        self.assertEqual((self.extra["item"]["id"], self.extra["item"]["state"]), ("catalog:billing", "connected"))
        self.act("setup-set", "connection:billing", token="sk_y")
        self.assertEqual((self.extra["item"]["state"], self.extra["refresh"]), ("connected", ["setup"]))
        self.act("rename", "connection:pets", name="petstore")
        self.assertEqual(self.extra, {"refresh": ["connectors", "connections", "setup"]})
        self.act("remove", "connection:petstore")
        self.assertEqual(self.extra, {"removed": "connection:petstore", "refresh": ["setup", "groups", "connections"]})
        self.act("remove", "catalog:billing")
        self.assertEqual((self.extra["item"]["id"], self.extra["item"]["state"], self.extra["item"]["installed"]),
                         ("catalog:billing", "available", "false"))
        self.assertEqual(self.rows()["catalog:billing"], self.extra["item"])

    def test_connect_an_agent_shows_a_key_once_with_the_configuration_that_holds_it(self):
        self.act("group-new", name="work", holds="chosen")
        shown = self.act("agent", "work")["result"]
        self.assertEqual([f["title"] for f in shown["fields"]], ["MCP address, inside your tailnet", "Claude Code", "Codex", "Any MCP client"])
        self.assertIn("<KEY>", shown["fields"][1]["value"])
        made = self.act("agent", "work", label="laptop")["result"]
        key = made["fields"][0]
        self.assertEqual((key["title"], key["copy"], key["secret"]), ("Key", True, True))
        self.assertIn(key["value"], made["fields"][2]["value"])
        self.assertEqual(made["fields"][1], {"title": "MCP address, inside your tailnet", "value": BASE + "/g/work/mcp", "copy": True})
        from connectors_api.oauth import OAuth
        self.assertEqual(self.source("groups")[0]["can_publish"], "false")
        self.assertIn("no public host", self.act("group-publish", "work")["message"])
        self.app.public_url = "https://connectors.example.com"
        self.app.oauth = OAuth(self.app, self.app.public_url)
        self.assertEqual((self.source("groups")[0]["can_publish"], self.source("groups")[0]["public"]), ("true", "false"))
        self.assertIn("now answers on the internet at https://connectors.example.com/g/work/mcp", self.act("group-publish", "work")["message"])
        public = self.act("agent", "work")["result"]["fields"]
        self.assertEqual([f["title"] for f in public[:2]], ["Claude (claude.ai, desktop, mobile)", "Public MCP address"])
        self.assertEqual(public[1], {"title": "Public MCP address", "value": "https://connectors.example.com/g/work/mcp", "copy": True})
        self.assertIn("Add custom connector", public[0]["value"])
        row = self.source("groups")[0]
        self.assertEqual((row["public"], row["public_url"]), ("true", "https://connectors.example.com/g/work/mcp"))
        self.assertIn("no longer answers on the internet", self.act("group-unpublish", "work")["message"])
        self.assertEqual(self.source("groups")[0]["public"], "false")
        self.assertIn("label", self.act("agent", "work", label="laptop")["errors"])
        rows = self.source("keys")
        self.assertEqual([(r["group"], r["label"]) for r in rows], [("work", "laptop")])
        self.assertNotIn(key["value"], json.dumps([rows, self.source("groups")]))
        rotated = self.act("key-rotate", rows[0]["id"])["result"]["fields"][0]["value"]
        self.assertNotEqual(rotated, key["value"])
        self.assertEqual(self.act("key-revoke", self.source("keys")[0]["id"]), {"ok": True, "message": "The key was revoked."})
        self.assertEqual(self.source("keys"), [])

    def test_a_refusal_is_an_answer_for_an_action_and_an_error_for_a_source(self):
        self.assertEqual(self.act("remove", "connection:nope"), {"ok": False, "message": "no connection is called 'nope'"})
        self.assertEqual(self.act("remove", "nope")["ok"], False)
        code, data, err = self.run_it("setup-fields", "connection:nope", raw="")
        self.assertEqual((code, data), (1, None))
        self.assertIn("no connection is called 'nope'", err)
        self.assertEqual(self.run_it("connect")[0], 2)
        self.assertEqual(self.act("group-new", name="x", holds="chosen")["ok"], True)
        self.assertEqual(self.run_it("group-new", raw="not json")[1]["ok"], False)

    def test_without_a_token_the_screen_says_how_to_deliver_one(self):
        self.env = {k: v for k, v in self.env.items() if k != "CONNECTORS_ADMIN_TOKEN"}
        self.env.update(CONNECTORS_TOKEN_FILE="/nonexistent/env", PATH="/nonexistent")
        code, data, err = self.run_it("connectors", raw="")
        self.assertEqual(code, 1)
        self.assertIn("devmachine secrets set connectors", err)
        self.assertIn("devmachine secrets set connectors", self.act("group-new", name="x")["message"])


class Declared(unittest.TestCase):
    def test_every_command_the_screen_runs_is_one_the_package_declares_and_the_entrypoint_has(self):
        with open(os.path.join(ROOT, "package.yml"), encoding="utf-8") as handle:
            manifest = handle.read()
        declared = [line.strip()[2:] for line in manifest.split("commands:")[1].split("\n\n")[0].splitlines() if line.strip().startswith("- ")]
        with open(os.path.join(ROOT, "apps", "connectors", "app.yml"), encoding="utf-8") as handle:
            app = handle.read()
        import re
        used = set(re.findall(r'run: "?([a-z-]+)', app))
        with open(ENTRYPOINT, encoding="utf-8") as handle:
            code = handle.read()
        known = set(re.findall(r'"([a-z-]+)": \((?:src|act)_', code)) | {"api", "status"}
        self.assertEqual(used - set(declared), set())
        self.assertEqual(set(declared), known)


if __name__ == "__main__":
    unittest.main()
