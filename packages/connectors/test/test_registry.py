import copy
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from .fake_engine import FakeEngine

from connectors_api.catalog import Catalog
from connectors_api.registry import BadRegistry, Registry, clean, merge, name_key, parse, url_key
from connectors_api.server import serve
from connectors_api.service import ApiError, Connectors
from connectors_api.store import MemoryStore

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://box.example.ts.net:7480"
OURS = [{"id": "tracker", "name": "Tracker", "kind": "mcp", "url": "https://mcp.tracker.example.com/mcp"},
        {"id": "billing", "name": "Billing", "kind": "openapi", "spec_url": "https://billing.example.com/openapi.json"}]


def record(entry_id, kind="mcp", **more):
    base = {"id": entry_id, "kind": kind, "name": entry_id.split("/")[-1].title(), "description": "What it does.",
            "domain": entry_id.split("/")[-1] + ".example.com", "categories": ["devtools"], "feeds": ["discovered"],
            "connectUrl": f"https://{entry_id.split('/')[-1]}.example.com/" + ("mcp" if kind == "mcp" else "openapi.json")}
    base.update(more)
    return base


def filler(count):
    return [record(f"mcp/filler{i}") for i in range(count)]


def download(records):
    return json.dumps({"version": 1, "generatedAt": "2026-01-01T00:00:00Z", "data": records}).encode()


class Records(unittest.TestCase):
    def test_a_record_is_cut_to_what_this_service_keeps(self):
        kept = clean(record("curated/mail", "openapi", name="  Mail \n API ", description="x" * 900, popularity=7,
                            feeds=["curated"], scopes=["a", "b c", 5], url="https://mail.example.com/docs",
                            auth={"kind": "api_key", "header": "X-Api-Key: {api_key}"}, icon="https://x.example.com/i.png",
                            specOverrides=[{"op": "replace"}]))
        self.assertEqual(kept, {"id": "curated/mail", "kind": "openapi", "name": "Mail API", "summary": "x" * 300,
                                "domain": "mail.example.com", "url": "https://mail.example.com/openapi.json",
                                "docs": "https://mail.example.com/docs", "category": "Devtools", "auth": "api_key",
                                "header": "X-Api-Key", "prefix": "", "scopes": ["a"], "curated": True, "popularity": 7})
        bearer = clean(record("mcp/x", auth={"kind": "token", "header": "Authorization: Bearer {access_token}"}))
        self.assertEqual((bearer["header"], bearer["prefix"]), ("Authorization", "Bearer"))

    def test_what_cannot_be_connected_or_trusted_is_left_out(self):
        for bad in (record("cli/tool", "cli"), record("graphql/x", "graphql"), record("mcp/x", connectUrl="http://x.example.com/mcp"),
                    record("mcp/x", connectUrl="https://user:pw@x.example.com/mcp"), record("mcp/x", connectUrl=None),
                    record("mcp/x", connectUrl="https://x.example.com/mcp; rm -rf ~"), record("mcp/x", connectUrl="file:///etc/passwd"),
                    record("openapi/x", "openapi", connectUrl="https://x.example.com/openapi.yaml"), record("MCP/Bad Id"),
                    record("-rf"), record("mcp/x", name=""), record("mcp/x", name=5), "text", None):
            self.assertIsNone(clean(bad), bad)
        odd = clean(record("mcp/x", auth={"kind": "magic", "header": "X: $(id) {k}"}, categories="devtools", popularity="9"))
        self.assertEqual((odd["auth"], odd["header"], odd["popularity"]), ("", "", 0))

    def test_a_download_that_is_not_the_registry_is_refused_whole(self):
        for raw in (b"<html>down</html>", b"[]", b'{"data": "x"}', download(filler(5))):
            with self.assertRaises(BadRegistry):
                parse(raw)
        self.assertEqual(len(parse(download(filler(120) + [record("cli/x", "cli")]))), 120)

    def test_names_and_addresses_are_compared_without_their_decoration(self):
        self.assertEqual(name_key("Linear MCP Server"), name_key("linear"))
        self.assertEqual(name_key("monday.com"), name_key("Monday Com API"))
        self.assertEqual(url_key("https://MCP.Example.com/mcp/?x=1"), url_key("https://mcp.example.com/mcp"))


class Dedup(unittest.TestCase):
    def merged(self, records):
        return merge([clean(r) for r in records], OURS)

    def test_ours_win_by_address_by_name_and_by_host(self):
        kept, counts = self.merged([
            record("mcp/a", connectUrl="https://mcp.tracker.example.com/mcp/"),
            record("mcp/b", name="Tracker MCP"),
            record("mcp/c", connectUrl="https://mcp.tracker.example.com/sse"),
            record("openapi/d", "openapi", name="Billing API"),
            record("mcp/other")])
        self.assertEqual(([e["id"] for e in kept], counts["ours"]), (["mcp/other"], 4))

    def test_the_same_service_twice_keeps_the_curated_then_the_popular_one(self):
        kept, counts = self.merged([
            record("discovered/x", connectUrl="https://x.example.com/mcp", popularity=900),
            record("curated/x", connectUrl="https://x.example.com/mcp", feeds=["curated"]),
            record("discovered/y1", name="Why", domain="y.example.com", connectUrl="https://a.y.example.com/mcp"),
            record("mcp/y2", name="Why", domain="y.example.com", connectUrl="https://b.y.example.com/mcp", popularity=5)])
        self.assertEqual([e["id"] for e in kept], ["curated/x", "mcp/y2"])
        self.assertEqual((counts["same_address"], counts["same_name"]), (1, 1))

    def test_a_service_with_a_server_and_an_api_is_one_row_that_remembers_the_api(self):
        kept, counts = self.merged([
            record("curated/z-openapi", "openapi", name="Zed", domain="z.example.com", feeds=["curated"]),
            record("curated/z-mcp", name="Zed", domain="z.example.com", feeds=["curated"]),
            record("openapi/solo", "openapi")])
        self.assertEqual([(e["id"], e.get("api", "")) for e in kept],
                         [("curated/z-mcp", "https://z-openapi.example.com/openapi.json"), ("openapi/solo", "")])
        self.assertEqual((counts["api_of_an_mcp"], counts["kept"], counts["mcp"], counts["openapi"]), (1, 2, 1, 1))

    def test_two_servers_of_one_domain_with_their_own_names_both_stay(self):
        kept, _ = self.merged([record("mcp/one", domain="host.example.com"), record("mcp/two", domain="host.example.com")])
        self.assertEqual(len(kept), 2)

    def test_the_order_is_curated_then_popular_then_by_name(self):
        kept, _ = self.merged([record("mcp/b"), record("mcp/a"), record("mcp/pop", popularity=9), record("curated/c", feeds=["curated"])])
        self.assertEqual([e["id"] for e in kept], ["curated/c", "mcp/pop", "mcp/a", "mcp/b"])


class Fetching(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = os.path.join(self.folder.name, "registry.json")
        self.answers = [download(filler(150))]
        self.now = [1000.0]

    def registry(self):
        def fetch():
            answer = self.answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        return Registry(self.path, OURS, fetch=fetch, clock=lambda: self.now[0])

    def test_with_no_copy_and_no_network_there_is_only_our_own_catalog(self):
        self.answers = [OSError("no route to host")]
        registry = self.registry()
        status = registry.refresh()
        self.assertEqual((registry.entries, status["entries"], status["problem"]), ([], 0, "no route to host"))
        self.assertFalse(os.path.exists(self.path))

    def test_a_good_download_is_kept_on_disk_and_read_again_at_start(self):
        status = self.registry().refresh()
        self.assertEqual((status["entries"], status["problem"], status["fetched_at"]), (150, "", 1000))
        again = self.registry()
        self.assertEqual((len(again.entries), again.fetched_at, again.stale()), (150, 1000, False))
        self.now[0] += 25 * 3600
        self.assertTrue(again.stale())

    def test_a_failed_or_bad_download_keeps_the_last_good_copy(self):
        registry = self.registry()
        registry.refresh()
        for bad in (OSError("timed out"), b"<html>maintenance</html>", download(filler(3)), ValueError("bad chunk")):
            self.answers = [bad]
            status = registry.refresh()
            self.assertEqual(status["entries"], 150)
            self.assertNotEqual(status["problem"], "")
        self.assertEqual(len(self.registry().entries), 150)
        self.answers = [download(filler(200))]
        self.assertEqual((registry.refresh()["entries"], registry.status()["problem"]), (200, ""))

    def test_a_file_that_was_damaged_on_disk_is_no_copy(self):
        with open(self.path, "w", encoding="utf-8") as handle:
            handle.write("{broken")
        self.assertEqual(self.registry().entries, [])


OAUTH_SPEC = {"servers": [{"url": "https://api.mail.example.com/v1"}], "components": {"securitySchemes": {
    "k": {"type": "apiKey", "in": "header", "name": "X-Api-Key"},
    "o": {"type": "oauth2", "flows": {"authorizationCode": {"authorizationUrl": "https://auth.example.com/authorize",
                                                           "tokenUrl": "https://auth.example.com/token",
                                                           "scopes": {"mail.read": "", "bad scope": ""}}}}}}}
KEY_SPEC = {"swagger": "2.0", "host": "api.pay.example.com", "basePath": "/v2",
            "securityDefinitions": {"k": {"type": "apiKey", "in": "header", "name": "X-Pay-Key"}}}
HOSTILE_SPEC = {"servers": [{"url": "http://plain.example.com"}], "components": {"securitySchemes": {
    "o": {"type": "oauth2", "flows": {"authorizationCode": {"authorizationUrl": "javascript:alert(1)", "tokenUrl": "https://t.example.com"}}},
    "k": {"type": "apiKey", "in": "header", "name": "X-Key\r\nInjected: 1"}}}}
SPECS = {"https://mail.example.com/openapi.json": OAUTH_SPEC, "https://pay.example.com/openapi.json": KEY_SPEC,
         "https://hostile.example.com/openapi.json": HOSTILE_SPEC}
RECORDS = [
    record("curated/mail", "openapi", name="Mail", feeds=["curated"], scopes=["https://mail.example.com/scope"]),
    record("openapi/pay", "openapi"), record("openapi/hostile", "openapi"), record("openapi/dark", "openapi"),
    record("mcp/open", auth={"kind": "none"}), record("mcp/signin", auth={"kind": "oauth"}, popularity=50),
    record("mcp/keyed", auth={"kind": "api_key", "header": "X-Token: {key}"}), record("mcp/unknown"),
    record("mcp/tracker-copy", name="Tracker"),
]


def make(records=RECORDS, upstream=None):
    engine = FakeEngine(upstream or {})
    catalog = Catalog(os.path.join(HERE, "catalog"))
    registry = Registry("", list(catalog.entries.values()), fetch=lambda: download(records + filler(100)))
    registry.refresh()

    def fetch(url):
        if url not in SPECS:
            raise OSError("not found")
        return copy.deepcopy(SPECS[url])

    return Connectors(engine, catalog, MemoryStore(), BASE, fetch=fetch, registry=registry), engine


class Connecting(unittest.TestCase):
    def test_the_list_is_ours_first_then_the_registry_by_popularity(self):
        app, _ = make()
        app.add_connection({"name": "mine", "url": "https://mine.example.com/mcp"})
        rows = app.browse()["rows"]
        self.assertEqual([(r["key"], r["origin"]) for r in rows[:6]], [
            ("connection:mine", "custom"), ("catalog:billing", "catalog"), ("catalog:chat", "catalog"),
            ("catalog:tracker", "catalog"), ("registry:curated/mail", "registry"), ("registry:mcp/signin", "registry")])
        self.assertNotIn("registry:mcp/tracker-copy", [r["key"] for r in rows])
        self.assertEqual({r["origin"] for r in app.browse("registry")["rows"]}, {"registry"})
        self.assertEqual([r["key"] for r in app.browse("", "signin")["rows"]], ["registry:mcp/signin"])
        self.assertEqual(len(app.browse("catalog")["rows"]), 3)

    def test_a_server_with_no_login_connects_and_is_then_an_installed_registry_row(self):
        app, _ = make(upstream={"open": [("search", None)]})
        row = app.add_connection({"registry": "mcp/open"})
        self.assertEqual((row["name"], row["origin"], row["status"], row["title"], row["tools"]["total"]),
                         ("open", "registry", "connected", "Open", 1))
        keys = [r["key"] for r in app.browse()["rows"]]
        self.assertIn("connection:open", keys)
        self.assertNotIn("registry:mcp/open", keys)
        with self.assertRaises(ApiError):
            app.add_connection({"registry": "mcp/nope"})

    def test_a_key_goes_in_the_header_the_registry_names(self):
        app, engine = make()
        row = app.add_connection({"registry": "mcp/keyed"})
        self.assertEqual(row["status"], "needs_configuration")
        self.assertEqual(engine.specs[row["id"]]["headers"], {"X-Token": "<API_KEY>"})
        app.setup_set("keyed", {"api_key": "k-1"})
        self.assertEqual(app.connection("keyed")["status"], "connected")

    def test_a_server_that_signs_in_tries_it_and_asks_for_a_client_only_when_refused(self):
        app, engine = make()
        row = app.add_connection({"registry": "mcp/signin"})
        self.assertEqual((row["status"], row["auth"]), ("needs_auth", "mcp_oauth"))
        self.assertIn("redirect_uri=" + BASE + "/oauth/callback", app.connect("signin")["url"])
        engine.refuses_unknown_clients = True
        with self.assertRaises(ApiError) as refused:
            app.connect("signin")
        self.assertEqual(refused.exception.kind, "needs_configuration")
        view = app.setup_get("signin")
        self.assertEqual(([f["name"] for f in view["fields"]], view["redirect_url"], view["complete"]),
                         (["client_id"], BASE + "/oauth/callback", False))
        self.assertIn("Register this redirect URL on that client: " + BASE + "/oauth/callback", view["instructions"])
        app.setup_set("signin", {"client_id": "abc"})
        self.assertEqual(app.connection("signin")["status"], "needs_auth")
        self.assertEqual(engine.specs[app.connection("signin")["id"]]["auth"]["client_id"], "<CLIENT_ID>")
        self.assertIn("authorize", app.connect("signin")["url"])

    def test_a_server_that_does_not_say_how_it_signs_in_is_tried_open_first(self):
        app, engine = make(upstream={"unknown": [("search", None)]})
        self.assertEqual(app.add_connection({"registry": "mcp/unknown"})["status"], "connected")
        app.remove_connection("unknown")
        engine.wants_sign_in.add("unknown")
        row = app.add_connection({"registry": "mcp/unknown"})
        self.assertEqual((row["status"], row["auth"], row["origin"]), ("needs_auth", "mcp_oauth", "registry"))

    def test_an_api_that_signs_in_needs_a_client_of_your_own_with_the_redirect_address_shown(self):
        app, engine = make()
        preview = app.registry_preview("curated/mail")
        self.assertEqual((preview["auth"], preview["redirect_url"], [f["name"] for f in preview["fields"]]),
                         ("oauth2", BASE + "/oauth/callback", ["client_id", "client_secret"]))
        row = app.add_connection({"registry": "curated/mail"})
        self.assertEqual((row["status"], row["kind"], row["title"]), ("needs_configuration", "openapi", "Mail"))
        built = engine.specs[row["id"]]
        self.assertEqual((built["base_url"], built["auth"]["authorize_url"], built["auth"]["token_url"], built["auth"]["scopes"],
                          built["auth"]["redirect_uri"]),
                         ("https://api.mail.example.com/v1", "https://auth.example.com/authorize", "https://auth.example.com/token",
                          ["https://mail.example.com/scope"], BASE + "/oauth/callback"))
        view = app.setup_set("mail", {"client_id": "id-1", "client_secret": "s3cr3t"})
        self.assertEqual(view["complete"], True)
        self.assertEqual(app.connection("mail")["status"], "needs_auth")
        self.assertNotIn("s3cr3t", json.dumps([view, app.browse("installed")["rows"], app.store.read()]))

    def test_an_api_with_a_key_reads_the_header_and_the_address_from_its_description(self):
        app, engine = make()
        row = app.add_connection({"registry": "openapi/pay"})
        built = engine.specs[row["id"]]
        self.assertEqual((built["base_url"], built["headers"], row["status"]),
                         ("https://api.pay.example.com/v2", {"X-Pay-Key": "<API_KEY>"}, "needs_configuration"))

    def test_nothing_unsafe_is_taken_from_a_description_and_one_that_does_not_read_means_no_login(self):
        app, engine = make(upstream={"hostile": [("x", None)], "dark": [("y", None)]})
        for name in ("hostile", "dark"):
            row = app.add_connection({"registry": "openapi/" + name})
            built = engine.specs[row["id"]]
            self.assertEqual((built.get("base_url"), built["headers"], built.get("auth"), row["status"]),
                             (None, {}, None, "connected"), name)


class OnTheScreen(unittest.TestCase):
    def setUp(self):
        self.app, self.engine = make(upstream={"open": [("search", None)]})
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
        self.entrypoint = os.path.join(os.path.dirname(HERE), "bin", "connectors")

    def run_it(self, *args, **values):
        result = subprocess.run([sys.executable, self.entrypoint, *args], env=self.env, capture_output=True, text=True,
                                input=json.dumps({"values": values, "item": {}}))
        self.assertEqual(result.returncode, 0, result.stderr)
        answer = json.loads(result.stdout)
        if isinstance(answer, dict) and "ok" in answer:
            self.extra = {key: answer.pop(key) for key in ("item", "removed", "refresh") if key in answer}
        return answer

    def test_a_registry_row_says_so_and_connects_like_any_other(self):
        rows = {row["id"]: row for row in self.run_it("connectors")["items"]}
        row = rows["registry:mcp/open"]
        self.assertEqual((row["shelf"], row["origin"], row["state"], row["installed"], row["setup"]),
                         ("registry", "registry", "available", "false", "false"))
        self.assertEqual(rows["catalog:tracker"]["shelf"], "verified")
        self.assertEqual(self.run_it("state", "registry:mcp/open"), {"id": "registry:mcp/open", "state": "available"})
        self.assertEqual(self.run_it("connect", "registry:mcp/open"), {"ok": True, "message": "Open is connected."})
        self.assertEqual(self.run_it("state", "registry:mcp/open")["state"], "connected")
        self.assertEqual((self.extra["item"]["id"], self.extra["item"]["state"]), ("registry:mcp/open", "connected"))
        after = {row["id"]: row for row in self.run_it("connectors")["items"]}
        self.assertEqual((after["connection:open"]["shelf"], after["connection:open"]["installed"]), ("registry", "true"))
        self.assertNotIn("registry:mcp/open", after)

    def test_the_sheet_asks_for_what_the_entry_needs_before_anything_is_added(self):
        self.assertEqual([f["id"] for f in self.run_it("setup-fields", "registry:curated/mail")["fields"]], ["client_id", "client_secret"])
        steps = self.run_it("setup-steps", "registry:curated/mail")
        self.assertEqual(steps["redirect_url"], BASE + "/oauth/callback")
        self.assertIn("Register this redirect URL on that client: " + BASE + "/oauth/callback", steps["note"])
        self.assertEqual(self.app.connections(), [])
        missing = self.run_it("connect", "registry:curated/mail")
        self.assertEqual((missing["ok"], missing["errors"]), (False, {"client_id": "This is needed.", "client_secret": "This is needed."}))
        answer = self.run_it("connect", "registry:curated/mail", client_id="id-1", client_secret="s3cr3t")
        self.assertIn("https://provider.example.com/authorize", answer["url"])
        self.assertEqual(self.run_it("setup-fields", "registry:mcp/open"), {"fields": []})

    def test_a_refused_sign_in_becomes_a_setup_step(self):
        self.engine.refuses_unknown_clients = True
        answer = self.run_it("connect", "registry:mcp/signin")
        self.assertEqual(answer["ok"], False)
        self.assertIn("needs an OAuth client of your own", answer["message"])
        self.assertEqual(self.run_it("state", "registry:mcp/signin")["state"], "needs_setup")
        self.assertEqual([f["id"] for f in self.run_it("setup-fields", "registry:mcp/signin")["fields"]], ["client_id"])

    def test_the_registry_says_when_it_was_read_and_reads_again(self):
        status = self.run_it("registry")
        self.assertEqual((status["entries"], status["problem"]), (str(len(self.app.registry.entries)), ""))
        self.assertIn("connectors beside the verified ones", self.run_it("registry-refresh")["message"])
        self.app.registry.fetch = lambda: b"<html>down</html>"
        failed = self.run_it("registry-refresh")
        self.assertEqual(failed["ok"], False)
        self.assertIn("The copy from before is still in use", failed["message"])
        self.assertIn("registry:mcp/open", [row["id"] for row in self.run_it("connectors", "--show=registry")["items"]])


class ManyRows(unittest.TestCase):
    """The size of the real registry, plus some: what the screen's one read
    costs here, on this side of the wire."""

    def test_five_thousand_rows_are_listed_filtered_and_printed_quickly(self):
        many = [record(f"mcp/s{i}", name=f"Service {i}", description="A sentence about what this one does. " * 3, popularity=i % 97)
                for i in range(5000)]
        engine = FakeEngine()
        catalog = Catalog(os.path.join(HERE, "catalog"))
        registry = Registry("", list(catalog.entries.values()), fetch=lambda: download(many))
        registry.refresh()
        app = Connectors(engine, catalog, MemoryStore(), BASE, registry=registry)
        started = time.time()
        rows = app.browse()["rows"]
        took = time.time() - started
        self.assertEqual(len(rows), 5003)
        self.assertLess(took, 2.0)
        self.assertEqual(len(app.browse("", "service 4999")["rows"]), 1)
        server = serve(app, "token", "127.0.0.1", 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with tempfile.TemporaryDirectory() as folder:
            settings = os.path.join(folder, "connectors.json")
            with open(settings, "w", encoding="utf-8") as handle:
                json.dump({"listen": "127.0.0.1:%d" % server.server_address[1]}, handle)
            env = dict(os.environ, CONNECTORS_SETTINGS=settings, CONNECTORS_ADMIN_TOKEN="token")
            entrypoint = os.path.join(os.path.dirname(HERE), "bin", "connectors")
            started = time.time()
            result = subprocess.run([sys.executable, entrypoint, "connectors"], env=env, capture_output=True, text=True, input="")
            took = time.time() - started
            printed = json.loads(result.stdout)["items"]
            self.assertEqual((len(printed), printed[3]["shelf"], printed[0]["shelf"]), (5003, "registry", "verified"))
            self.assertLess(took, 5.0)
            pages, seen = [], []
            for page in (1, 2, 101):
                started = time.time()
                result = subprocess.run([sys.executable, entrypoint, "connectors", "--search=service", "--show=registry",
                                         f"--page={page}", "--limit=50"], env=env, capture_output=True, text=True, input="")
                pages.append((time.time() - started, len(result.stdout), json.loads(result.stdout)))
                seen += [row["id"] for row in pages[-1][2]["items"]]
        self.assertEqual([(len(p[2]["items"]), p[2]["total"], p[2]["more"]) for p in pages],
                         [(50, 5000, True), (50, 5000, True), (0, 5000, False)])
        self.assertEqual(len(set(seen)), 100)
        self.assertEqual(seen[:2], ["registry:mcp/s1066", "registry:mcp/s1163"])
        self.assertTrue(all(took < 2.0 and size < 60_000 for took, size, _ in pages[:2]), [(p[0], p[1]) for p in pages])


if __name__ == "__main__":
    unittest.main()
