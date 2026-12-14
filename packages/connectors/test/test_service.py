import copy
import os
import unittest

from .fake_engine import FakeEngine

from connectors_api.catalog import Catalog, check
from connectors_api.service import ApiError, Connectors
from connectors_api.store import MemoryStore

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = "https://box.example.ts.net:7480"
SPEC = {"paths": {"/customers": {"get": {"operationId": "listCustomers"}, "post": {"operationId": "createCustomer"}}}}
UPSTREAM = {
    "petstore": [("listCustomers", None), ("createCustomer", None)],
    "billing": [("listCustomers", None), ("createCustomer", None)],
    "tracker": [("list_issues", None), ("save_issue", None)],
    "notes": [("search", None)],
}


def make(upstream=None, clock=None):
    engine = FakeEngine(copy.deepcopy(UPSTREAM) if upstream is None else upstream)
    catalog = Catalog(os.path.join(HERE, "catalog"))
    kwargs = {"clock": clock} if clock else {}
    app = Connectors(engine, catalog, MemoryStore(), BASE, fetch=lambda url: SPEC, **kwargs)
    return app, engine


def petstore(app, **extra):
    body = {"name": "petstore", "spec_url": "https://pets.example.com/openapi.json", "base_url": "https://pets.example.com"}
    body.update(extra)
    return app.add_connection(body)


class Connections(unittest.TestCase):
    def test_a_custom_api_with_no_login_is_connected_with_its_tools_at_once(self):
        app, _ = make()
        row = petstore(app)
        self.assertEqual((row["origin"], row["status"], row["kind"]), ("custom", "connected", "openapi"))
        self.assertEqual(row["tools"], {"total": 2, "enabled": 2})

    def test_read_only_comes_from_the_method_of_each_operation(self):
        app, _ = make()
        petstore(app)
        self.assertEqual({t["name"]: t["read_only"] for t in app.tools("petstore")},
                         {"listCustomers": True, "createCustomer": False})

    def test_a_spec_that_cannot_be_read_leaves_read_only_unknown(self):
        app, _ = make()

        def broken(url):
            raise OSError("no route")

        app.fetch = broken
        petstore(app)
        self.assertEqual({t["read_only"] for t in app.tools("petstore")}, {None})

    def test_an_http_connection_reads_it_from_its_endpoints(self):
        app, _ = make({"hooks": [("ping", None), ("send", None)]})
        app.add_connection({"name": "hooks", "kind": "http", "base_url": "https://hooks.example.com", "endpoints": [
            {"name": "ping", "method": "get", "path": "/ping"}, {"name": "send", "method": "post", "path": "/send"}]})
        self.assertEqual({t["name"]: t["read_only"] for t in app.tools("hooks")}, {"ping": True, "send": False})

    def test_a_header_value_becomes_a_secret_and_never_comes_back(self):
        app, engine = make()
        row = petstore(app, headers={"X-Api-Key": "s3cr3t-value"})
        self.assertEqual(engine.specs[row["id"]]["headers"], {"X-Api-Key": "<HEADER_X_API_KEY>"})
        self.assertEqual(engine.secrets[(row["id"], "HEADER_X_API_KEY")], "s3cr3t-value")
        shown = repr([app.connections(), app.setup_list(), app.setup_get("petstore"), app.store.read()])
        self.assertNotIn("s3cr3t-value", shown)
        self.assertEqual(app.setup_get("petstore")["fields"][0]["set"], True)

    def test_a_catalog_entry_that_signs_in_waits_for_it(self):
        app, _ = make()
        row = app.add_connection({"catalog": "tracker"})
        self.assertEqual((row["name"], row["origin"], row["status"], row["title"]),
                         ("tracker", "catalog", "needs_auth", "Tracker"))
        self.assertEqual(row["tools"]["total"], 0)

    def test_signing_in_goes_through_the_published_address_and_brings_the_tools(self):
        app, _ = make()
        row = app.add_connection({"catalog": "tracker"})
        started = app.connect("tracker")
        self.assertEqual(started["redirect_url"], BASE + "/oauth/callback")
        self.assertIn("redirect_uri=" + BASE + "/oauth/callback", started["url"])
        self.assertEqual(app.oauth_callback({"code": "abc", "state": row["id"]}), {"ok": True, "message": "Connected."})
        after = app.connection("tracker")
        self.assertEqual((after["status"], after["tools"]["total"]), ("connected", 2))
        self.assertEqual(app.connect("tracker")["connected"], True)

    def test_a_refused_sign_in_changes_nothing(self):
        app, _ = make()
        app.add_connection({"catalog": "tracker"})
        self.assertEqual(app.oauth_callback({"code": "abc", "state": "nope"})["ok"], False)
        self.assertEqual(app.connection("tracker")["status"], "needs_auth")

    def test_an_entry_that_needs_your_own_app_needs_configuration_first(self):
        app, engine = make({"chat": [("post", None)]})
        row = app.add_connection({"catalog": "chat"})
        self.assertEqual(row["status"], "needs_configuration")
        self.assertEqual(engine.specs[row["id"]]["auth"]["client_id"], "<CLIENT_ID>")
        with self.assertRaises(ApiError) as refused:
            app.connect("chat")
        self.assertEqual(refused.exception.kind, "needs_configuration")
        view = app.setup_set("chat", {"client_id": "A123"})
        self.assertEqual(view["complete"], True)
        self.assertEqual(view["instructions"], ["Create an app and add " + BASE + "/oauth/callback as a redirect URL."])
        self.assertEqual([f.get("value") for f in view["fields"]], ["A123", None])
        self.assertEqual(app.connection("chat")["status"], "needs_auth")

    def test_a_token_entry_is_connected_once_its_token_is_set(self):
        app, engine = make()
        row = app.add_connection({"catalog": "billing"})
        self.assertEqual(row["status"], "needs_configuration")
        self.assertEqual(engine.specs[row["id"]]["headers"], {"Authorization": "Bearer <TOKEN>"})
        app.setup_set("billing", {"token": "sk_live_x"})
        after = app.connection("billing")
        self.assertEqual((after["status"], after["tools"]["total"]), ("connected", 2))
        self.assertNotIn("sk_live_x", repr([app.setup_get("billing"), app.store.read()]))

    def test_setup_refuses_a_field_the_connection_does_not_have(self):
        app, _ = make()
        app.add_connection({"catalog": "billing"})
        with self.assertRaises(ApiError) as refused:
            app.setup_set("billing", {"password": "x"})
        self.assertIn("it has token", refused.exception.message)
        with self.assertRaises(ApiError):
            app.setup_set("billing", {"token": "  "})

    def test_the_same_entry_twice_needs_a_second_name(self):
        app, _ = make()
        app.add_connection({"catalog": "tracker"})
        with self.assertRaises(ApiError) as refused:
            app.add_connection({"catalog": "tracker"})
        self.assertEqual(refused.exception.status, 409)
        self.assertEqual(app.add_connection({"catalog": "tracker", "name": "tracker-personal"})["catalog"], "tracker")
        self.assertEqual(app.catalog_list("tracker")[0]["added"], ["tracker", "tracker-personal"])

    def test_filters_by_origin_status_and_words(self):
        app, _ = make()
        petstore(app)
        app.add_connection({"catalog": "tracker"})
        self.assertEqual([r["name"] for r in app.connections(origin="custom")], ["petstore"])
        self.assertEqual([r["name"] for r in app.connections(status="needs_auth")], ["tracker"])
        self.assertEqual([r["name"] for r in app.connections(text="TRACK")], ["tracker"])
        with self.assertRaises(ApiError):
            app.connections(origin="mine")

    def test_bad_input_is_refused_with_the_reason(self):
        app, _ = make()
        for body in ({"name": "Bad Name", "url": "https://x.example.com/mcp"},
                     {"name": "x", "url": "ftp://x.example.com"},
                     {"name": "x", "kind": "sql", "url": "https://x.example.com"},
                     {"name": "x", "kind": "http", "base_url": "https://x.example.com"},
                     {"name": "x", "spec_url": "https://x.example.com/o.json", "auth": "oauth"},
                     {"catalog": "nope"}):
            with self.assertRaises(ApiError, msg=body):
                app.add_connection(body)

    def test_removing_a_connection_takes_it_out_of_its_groups(self):
        app, engine = make()
        petstore(app)
        app.create_group({"name": "work"})
        app.set_group_connection("work", "petstore", "all")
        app.remove_connection("petstore")
        self.assertEqual(app.group("work")["connections"], [])
        self.assertEqual(engine.secrets, {})
        self.assertEqual(app.store.read()["connections"], {})

    def test_tools_are_turned_off_and_on_by_name(self):
        app, _ = make()
        petstore(app)
        app.set_tools("petstore", disable=["createCustomer"])
        self.assertEqual(app.connection("petstore")["tools"], {"total": 2, "enabled": 1})
        app.set_tools("petstore", enable=["*"])
        self.assertEqual(app.connection("petstore")["tools"]["enabled"], 2)
        with self.assertRaises(ApiError):
            app.set_tools("petstore", disable=["nope"])


class Groups(unittest.TestCase):
    def setUp(self):
        self.app, self.engine = make()
        petstore(self.app)
        self.app.create_group({"name": "work", "description": "the day job"})

    def test_a_group_has_its_own_address(self):
        group = self.app.group("work")
        self.assertEqual(group["url"], BASE + "/g/work/mcp")
        self.assertEqual((group["keys"], group["connections"], group["all"]), ([], [], False))

    def test_all_read_only_or_named_tools(self):
        self.assertEqual(self.app.set_group_connection("work", "petstore", "all")["connections"][0]["tools"], 2)
        only = self.app.set_group_connection("work", "petstore", "read-only")["connections"][0]
        self.assertEqual((only["mode"], only["tool_names"]), ("read-only", ["listCustomers"]))
        named = self.app.set_group_connection("work", "petstore", ["createCustomer"])["connections"][0]
        self.assertEqual((named["mode"], named["tool_names"]), ("specific", ["createCustomer"]))
        with self.assertRaises(ApiError):
            self.app.set_group_connection("work", "petstore", ["nope"])

    def test_read_only_is_refused_where_nothing_says_which_tools_read(self):
        self.app.add_connection({"name": "notes", "url": "https://notes.example.com/mcp"})
        with self.assertRaises(ApiError) as refused:
            self.app.set_group_connection("work", "notes", "read-only")
        self.assertEqual(refused.exception.kind, "not_derivable")

    def test_one_connection_does_not_disturb_another_in_the_group(self):
        self.app.add_connection({"name": "notes", "url": "https://notes.example.com/mcp"})
        self.app.set_group_connection("work", "notes", "all")
        self.app.set_group_connection("work", "petstore", "read-only")
        self.app.remove_group_connection("work", "petstore")
        self.assertEqual([c["name"] for c in self.app.group("work")["connections"]], ["notes"])

    def test_a_refresh_gives_new_tools_to_a_group_that_took_all(self):
        self.app.set_group_connection("work", "petstore", "all")
        self.engine.upstream["petstore"].append(("getCustomer", True))
        self.app.refresh("petstore")
        self.assertEqual(self.app.group("work")["connections"][0]["tools"], 3)

    def test_a_refresh_leaves_named_tools_alone(self):
        self.app.set_group_connection("work", "petstore", ["listCustomers"])
        self.engine.upstream["petstore"].append(("getCustomer", True))
        self.app.refresh("petstore")
        self.assertEqual(self.app.group("work")["connections"][0]["tool_names"], ["listCustomers"])

    def test_the_connection_row_names_the_groups_that_use_it(self):
        self.app.set_group_connection("work", "petstore", "all")
        self.assertEqual(self.app.connection("petstore")["groups"], ["work"])

    def test_a_key_is_shown_once_with_the_config_to_paste(self):
        made = self.app.create_key("work", "laptop")
        self.assertTrue(made["key"].startswith("key_"))
        self.assertIn(made["key"], made["mcp_config"]["claude_code"])
        self.assertIn(BASE + "/g/work/mcp", made["mcp_config"]["json"])
        listed = repr([self.app.keys("work"), self.app.group("work"), self.app.groups(), self.app.mcp_config("work")])
        self.assertNotIn(made["key"], listed)
        self.assertIn("<KEY>", self.app.mcp_config("work")["claude_code"])

    def test_rotating_replaces_the_key_and_keeps_its_label(self):
        first = self.app.create_key("work", "laptop")
        second = self.app.rotate_key("work", "laptop")
        self.assertNotEqual(first["key"], second["key"])
        self.assertEqual([(k["id"], k["label"]) for k in self.app.keys("work")], [(second["id"], "laptop")])

    def test_a_label_is_used_once_and_a_revoked_key_is_gone(self):
        self.app.create_key("work", "laptop")
        with self.assertRaises(ApiError):
            self.app.create_key("work", "laptop")
        self.app.revoke_key("work", "laptop")
        self.assertEqual(self.app.keys("work"), [])
        with self.assertRaises(ApiError):
            self.app.revoke_key("work", "laptop")

    def test_names_are_checked_and_unique(self):
        with self.assertRaises(ApiError):
            self.app.create_group({"name": "Work Stuff"})
        with self.assertRaises(ApiError):
            self.app.create_group({"name": "work"})
        self.assertEqual(self.app.edit_group("work", {"description": "new"})["description"], "new")
        self.app.delete_group("work")
        self.assertEqual(self.app.groups(), [])


class Browse(unittest.TestCase):
    def setUp(self):
        self.app, self.engine = make()
        petstore(self.app)
        self.app.add_connection({"catalog": "tracker"})
        self.app.add_connection({"catalog": "tracker", "name": "tracker-personal"})
        self.app.add_connection({"catalog": "billing"})

    def rows(self, *args):
        return [(r["key"], r["state"], r["action"], r["origin"]) for r in self.app.browse(*args)["rows"]]

    def test_one_list_holds_what_is_added_then_what_the_catalog_offers(self):
        self.assertEqual(self.rows(), [
            ("connection:billing", "needs_setup", "configure", "catalog"),
            ("connection:petstore", "connected", "none", "custom"),
            ("connection:tracker", "needs_auth", "sign_in", "catalog"),
            ("connection:tracker-personal", "needs_auth", "sign_in", "catalog"),
            ("catalog:chat", "available", "add", "catalog"),
        ])

    def test_a_row_carries_what_a_screen_draws_and_what_it_does_next(self):
        rows = {row["key"]: row for row in self.app.browse()["rows"]}
        chat = rows["catalog:chat"]
        self.assertEqual((chat["title"], chat["category"], chat["installed"], chat["needs_setup"], chat["connection"]),
                         ("Chat", "Communication", False, True, None))
        pets = rows["connection:petstore"]
        self.assertEqual((pets["connection"], pets["installed"], pets["tools"], pets["catalog"]),
                         ("petstore", True, {"total": 2, "enabled": 2}, None))

    def test_filters_and_words(self):
        self.assertEqual([r[0] for r in self.rows("installed")],
                         ["connection:billing", "connection:petstore", "connection:tracker", "connection:tracker-personal"])
        self.assertEqual([r[0] for r in self.rows("custom")], ["connection:petstore"])
        self.assertEqual(len(self.rows("catalog")), 4)
        self.assertEqual([r[0] for r in self.rows("", "communication")], ["catalog:chat"])
        with self.assertRaises(ApiError):
            self.app.browse("mine")["rows"]

    def test_an_error_names_the_way_to_fix_it(self):
        for name in ("petstore", "billing"):
            self.engine.sources[self.app.connection(name)["id"]]["status"] = "error"
        self.app.setup_set("billing", {"token": "x"})
        self.engine.sources[self.app.connection("billing")["id"]]["status"] = "error"
        row = self.app.add_connection({"catalog": "chat"})
        self.app.setup_set("chat", {"client_id": "A1"})
        self.app.oauth_callback({"code": "c", "state": row["id"]})
        self.engine.sources[row["id"]]["status"] = "error"
        found = {r[0]: r[1:3] for r in self.rows()}
        self.assertEqual(found["connection:petstore"], ("error", "test"))
        self.assertEqual(found["connection:billing"], ("error", "configure"))
        self.assertEqual(found["connection:chat"], ("error", "sign_in"))


class Everything(unittest.TestCase):
    def setUp(self):
        self.app, self.engine = make()
        petstore(self.app)
        self.group = self.app.create_group({"name": "everything", "all": True})

    def names(self):
        return {c["name"]: c["tools"] for c in self.app.group("everything")["connections"]}

    def test_it_starts_with_every_connection_and_says_so(self):
        self.assertEqual((self.group["all"], self.group["url"]), (True, BASE + "/g/everything/mcp"))
        self.assertEqual(self.names(), {"petstore": 2})
        self.assertEqual(self.group["connections"][0]["mode"], "all")
        self.assertEqual([(g["name"], g["all"]) for g in self.app.groups()], [("everything", True)])
        self.assertEqual(self.app.status()["all_groups"], ["everything"])

    def test_a_new_connection_joins_by_itself_and_a_removed_one_leaves(self):
        self.app.add_connection({"name": "notes", "url": "https://notes.example.com/mcp"})
        self.assertEqual(self.names(), {"notes": 1, "petstore": 2})
        self.app.remove_connection("petstore")
        self.assertEqual(self.names(), {"notes": 1})

    def test_a_connection_joins_once_it_is_signed_in(self):
        row = self.app.add_connection({"catalog": "tracker"})
        self.assertEqual(self.names(), {"petstore": 2})
        self.app.oauth_callback({"code": "abc", "state": row["id"]})
        self.assertEqual(self.names(), {"petstore": 2, "tracker": 2})

    def test_a_refresh_and_a_tool_turned_off_or_on_keep_it_in_step(self):
        self.engine.upstream["petstore"].append(("getCustomer", True))
        self.app.refresh("petstore")
        self.assertEqual(self.names(), {"petstore": 3})
        self.app.set_tools("petstore", disable=["createCustomer"])
        self.assertEqual(self.app.group("everything")["connections"][0]["tool_names"], ["getCustomer", "listCustomers"])
        self.app.set_tools("petstore", enable=["*"])
        self.assertEqual(self.names(), {"petstore": 3})

    def test_adding_or_removing_by_hand_is_refused_with_the_way_out(self):
        for change in (lambda: self.app.set_group_connection("everything", "petstore", "read-only"),
                       lambda: self.app.remove_group_connection("everything", "petstore")):
            with self.assertRaises(ApiError) as refused:
                change()
            self.assertEqual(refused.exception.kind, "holds_all")
            self.assertIn("groups edit everything --no-all", refused.exception.message)
        self.assertEqual(self.names(), {"petstore": 2})

    def test_turning_it_off_keeps_what_it_holds_and_stops_following(self):
        after = self.app.edit_group("everything", {"all": False})
        self.assertEqual((after["all"], after["connections"][0]["mode"]), (False, "all"))
        self.app.add_connection({"name": "notes", "url": "https://notes.example.com/mcp"})
        self.assertEqual(self.names(), {"petstore": 2})
        self.app.remove_group_connection("everything", "petstore")
        self.assertEqual(self.names(), {})

    def test_an_ordinary_group_can_be_made_to_hold_everything(self):
        self.app.create_group({"name": "work"})
        self.app.set_group_connection("work", "petstore", ["listCustomers"])
        self.app.add_connection({"name": "notes", "url": "https://notes.example.com/mcp"})
        after = self.app.edit_group("work", {"all": True})
        self.assertEqual({c["name"]: c["tools"] for c in after["connections"]}, {"notes": 1, "petstore": 2})

    def test_keys_and_config_are_those_of_any_group(self):
        made = self.app.create_key("everything", "laptop")
        self.assertIn(BASE + "/g/everything/mcp", made["mcp_config"]["claude_code"])
        self.assertEqual([k["label"] for k in self.app.keys("everything")], ["laptop"])

    def test_all_is_true_or_false(self):
        with self.assertRaises(ApiError):
            self.app.create_group({"name": "x", "all": "yes"})
        with self.assertRaises(ApiError):
            self.app.edit_group("everything", {"all": 1})

    def test_deleting_it_forgets_it(self):
        self.app.delete_group("everything")
        self.app.add_connection({"name": "notes", "url": "https://notes.example.com/mcp"})
        self.assertEqual(self.app.store.read()["groups"], {})


class Status(unittest.TestCase):
    def test_it_counts_what_waits_for_a_person(self):
        app, _ = make()
        petstore(app)
        app.add_connection({"catalog": "tracker"})
        app.add_connection({"catalog": "billing"})
        status = app.status()
        self.assertEqual((status["connections"], status["connected"], status["needs_auth"], status["needs_configuration"]),
                         (3, 1, 1, 1))
        self.assertEqual(status["engine"], {"ok": True, "message": "", "name": "fake"})

    def test_an_engine_that_is_down_is_reported_and_not_asked(self):
        app, engine = make()
        engine.healthy = False
        self.assertEqual(app.status()["engine"]["ok"], False)
        self.assertNotIn("connections", app.status())


class SignIn(unittest.TestCase):
    def test_a_code_works_once(self):
        app, _ = make()
        code = app.new_code()["code"]
        token = app.redeem_code(code.lower())
        self.assertTrue(app.session_valid(token))
        with self.assertRaises(ApiError):
            app.redeem_code(code)
        app.end_session(token)
        self.assertFalse(app.session_valid(token))

    def test_a_code_expires(self):
        now = [1000.0]
        app, _ = make(clock=lambda: now[0])
        code = app.new_code()["code"]
        now[0] += 301
        with self.assertRaises(ApiError):
            app.redeem_code(code)

    def test_guessing_is_slowed_and_cannot_lock_the_owner_out(self):
        app, _ = make()
        code = app.new_code()["code"]
        for _ in range(5):
            with self.assertRaises(ApiError) as wrong:
                app.redeem_code("WRONG")
            self.assertEqual(wrong.exception.status, 401)
        with self.assertRaises(ApiError) as locked:
            app.redeem_code("WRONG")
        self.assertEqual(locked.exception.status, 429)
        self.assertTrue(app.session_valid(app.redeem_code(code)))

    def test_a_connection_that_could_not_be_finished_is_not_left_behind(self):
        app, engine = make()

        def broken(connection_id, name):
            raise OSError("disk full")

        engine.declare_secret = broken
        with self.assertRaises(OSError):
            app.add_connection({"catalog": "billing"})
        self.assertEqual(engine.connections(), [])


class CatalogRules(unittest.TestCase):
    def test_the_shipped_catalog_is_sound(self):
        shipped = os.path.join(os.path.dirname(HERE), "files", "service", "catalog")
        self.assertGreater(len(Catalog(shipped).entries), 0)

    def test_an_entry_says_what_is_wrong_with_it(self):
        problems = check({"id": "x", "name": "X", "kind": "openapi", "auth": {"type": "mcp_oauth"},
                          "headers": {"A": "{token}"}, "docs": "http://x.example.com"}, "y")
        text = " ".join(problems)
        for expected in ("id must be the file name", "category is missing", "spec_url is missing",
                         "mcp_oauth only signs in to an mcp server", "{token}", "docs must start with https://"):
            self.assertIn(expected, text)

    def test_search_reads_names_and_categories(self):
        catalog = Catalog(os.path.join(HERE, "catalog"))
        self.assertEqual([e["id"] for e in catalog.search("pay")], ["billing"])
        self.assertEqual([e["id"] for e in catalog.search(category="communication")], ["chat"])


if __name__ == "__main__":
    unittest.main()
