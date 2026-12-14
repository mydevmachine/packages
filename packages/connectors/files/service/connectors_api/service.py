"""What the Connectors API does, apart from HTTP: the CLI and the screen
both end up here."""
import hashlib
import json
import re
import secrets
import threading
import time
import urllib.request

from . import VERSION, snippets
from .engine import EngineError
from .registry import web_address

NAME = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
INTERACTIVE = ("mcp_oauth", "oauth2")
STATUSES = ("connected", "needs_auth", "needs_configuration", "error")
MODES = ("all", "read-only")
BROWSE = ("installed", "catalog", "custom", "registry")
READ_METHODS = ("GET", "HEAD", "OPTIONS")
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_SECONDS = 300
SESSION_SECONDS = 30 * 24 * 3600
SPEC_BYTES = 40 * 1024 * 1024


class ApiError(Exception):
    def __init__(self, message, status=400, kind="invalid"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.kind = kind


def fetch_json(url):
    request = urllib.request.Request(url, headers={"accept": "application/json", "user-agent": "devmachine-connectors"})
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.loads(response.read(SPEC_BYTES))


def secret_name(field):
    return re.sub(r"[^A-Z0-9]+", "_", field.upper()).strip("_")


def header_field(header):
    return "header_" + re.sub(r"[^a-z0-9]+", "_", header.lower()).strip("_")


class Connectors:
    def __init__(self, engine, catalog, store, base_url, fetch=fetch_json, clock=time.time, registry=None):
        self.engine = engine
        self.catalog = catalog
        self.store = store
        self.base_url = base_url.rstrip("/")
        self.fetch = fetch
        self.clock = clock
        self.registry = registry
        self.public_url = ""
        self.oauth = None
        self.codes = {}
        self.failed_codes = []
        self.guard = threading.Lock()

    @property
    def redirect_url(self):
        return self.base_url + "/oauth/callback"

    def status(self):
        engine = dict(self.engine.health(), name=self.engine.name)
        report = {"version": VERSION, "base_url": self.base_url, "public_url": self.public_url, "engine": engine}
        if not engine["ok"]:
            return report
        rows = self.connections()
        report["connections"] = len(rows)
        groups = self.engine.groups()
        report["groups"] = len(groups)
        report["all_groups"] = sorted(group["name"] for group in groups if self._is_all(group["id"]))
        for status in STATUSES:
            report[status] = sum(1 for row in rows if row["status"] == status)
        return report

    def registry_status(self):
        if not self.registry:
            return {"entries": 0, "fetched_at": 0, "counts": {}, "problem": "this service runs without the registry"}
        return self.registry.status()

    def registry_refresh(self):
        if not self.registry:
            return self.registry_status()
        return self.registry.refresh()

    def catalog_list(self, text="", category=""):
        added = {}
        for row in self.connections():
            if row["catalog"]:
                added.setdefault(row["catalog"], []).append(row["name"])
        return [dict(self._entry(entry), added=added.get(entry["id"], [])) for entry in self.catalog.search(text, category)]

    def catalog_get(self, entry_id):
        entry = self.catalog.get(entry_id)
        if not entry:
            raise ApiError(f"the catalog has no {entry_id!r}", 404, "not_found")
        return self._entry(entry)

    def _entry(self, entry):
        shown = {key: entry[key] for key in ("id", "name", "category", "summary", "kind", "docs")}
        shown["icon"] = entry.get("icon") or {}
        for key in ("url", "spec_url", "base_url"):
            if entry.get(key):
                shown[key] = entry[key]
        auth = entry.get("auth") or {}
        shown["auth"] = {"type": auth.get("type", "none"), "scopes": auth.get("scopes") or []}
        shown["setup"] = [self._field(field) for field in entry.get("setup") or []]
        shown["instructions"] = self._instructions(entry)
        return shown

    def _instructions(self, entry):
        return [line.replace("{redirect_url}", self.redirect_url) for line in entry.get("instructions") or []]

    @staticmethod
    def _field(field):
        return {
            "name": field["name"],
            "label": field["label"],
            "secret": bool(field.get("secret")),
            "required": field.get("required", True),
            "help": field.get("help", ""),
        }

    def _meta(self, connection_id):
        meta = self.store.read()["connections"].get(connection_id) or {}
        meta.setdefault("catalog", None)
        meta.setdefault("auth", "none")
        meta.setdefault("fields", [])
        meta.setdefault("set", [])
        meta.setdefault("values", {})
        meta.setdefault("connected", False)
        meta.setdefault("spec", {})
        meta.setdefault("registry", None)
        meta.setdefault("instructions", [])
        return meta

    def _change_meta(self, connection_id, mutate):
        def change(data):
            meta = data["connections"].setdefault(connection_id, {})
            mutate(meta)

        self.store.change(change)

    def _fields(self, meta):
        entry = self.catalog.get(meta["catalog"]) if meta["catalog"] else None
        if entry:
            return [self._field(field) for field in entry.get("setup") or []]
        return [self._field(field) for field in meta["fields"]]

    def _missing(self, meta):
        return [f["name"] for f in self._fields(meta) if f["required"] and f["name"] not in meta["set"]]

    def _status(self, connection, meta):
        if self._missing(meta):
            return "needs_configuration"
        if meta["auth"] in INTERACTIVE and not meta["connected"]:
            return "needs_auth"
        if connection["status"] == "error":
            return "error"
        return "connected"

    def connections(self, origin="", status="", text=""):
        if origin and origin not in ("catalog", "custom"):
            raise ApiError("origin is catalog or custom")
        if status and status not in STATUSES:
            raise ApiError("status is one of " + ", ".join(STATUSES))
        tools = self.engine.tools()
        owner = {tool["id"]: tool["connection_id"] for tool in tools}
        used_by = {}
        for group in self.engine.groups():
            for connection_id in {owner.get(tool_id) for tool_id in self.engine.group_tools(group["id"])}:
                used_by.setdefault(connection_id, []).append(group["name"])
        rows = []
        for connection in self.engine.connections():
            row = self._row(connection, tools, used_by.get(connection["id"], []))
            hay = " ".join([row["name"], row["title"], row["catalog"] or ""]).lower()
            if origin and row["origin"] != origin:
                continue
            if status and row["status"] != status:
                continue
            if text and not all(word in hay for word in text.lower().split()):
                continue
            rows.append(row)
        return sorted(rows, key=lambda row: row["name"])

    def _row(self, connection, tools, groups):
        meta = self._meta(connection["id"])
        entry = self.catalog.get(meta["catalog"]) if meta["catalog"] else None
        mine = [tool for tool in tools if tool["connection_id"] == connection["id"]]
        status = self._status(connection, meta)
        return {
            "id": connection["id"],
            "name": connection["name"],
            "title": entry["name"] if entry else meta.get("title") or connection["name"],
            "icon": (entry or {}).get("icon") or {},
            "kind": connection["kind"],
            "origin": "catalog" if entry else "registry" if meta["registry"] else "custom",
            "catalog": entry["id"] if entry else None,
            "registry": meta["registry"],
            "auth": meta["auth"],
            "status": status,
            "message": connection["message"] if status in ("error", "connected") else "",
            "tools": {"total": len(mine), "enabled": sum(1 for tool in mine if tool["enabled"])},
            "groups": sorted(groups),
            "created_at": connection["created_at"],
        }

    def _browse_rows(self):
        """Every row there is, in the one order every page keeps: what is
        added, then the verified catalog, then the registry, most used first."""
        rows, taken = [], set()
        for row in self.connections():
            taken.add(row["catalog"])
            entry = self.catalog.get(row["catalog"]) if row["catalog"] else None
            state = {"needs_configuration": "needs_setup"}.get(row["status"], row["status"])
            action = {"needs_setup": "configure", "needs_auth": "sign_in", "connected": "none"}.get(state)
            if action is None:
                fields = self._fields(self._meta(row["id"]))
                action = "sign_in" if row["auth"] in INTERACTIVE else "configure" if fields else "test"
            rows.append({
                "key": "connection:" + row["name"], "connection": row["name"], "id": row["id"], "catalog": row["catalog"],
                "title": row["title"], "summary": entry["summary"] if entry else "", "category": entry["category"] if entry else "",
                "icon": row["icon"], "kind": row["kind"], "origin": row["origin"], "installed": True,
                "state": state, "action": action, "message": row["message"], "tools": row["tools"], "groups": row["groups"],
                "registry": row["registry"],
            })
        for entry in self.catalog.search():
            if entry["id"] in taken:
                continue
            rows.append({
                "key": "catalog:" + entry["id"], "connection": None, "id": None, "catalog": entry["id"],
                "title": entry["name"], "summary": entry["summary"], "category": entry["category"],
                "icon": entry.get("icon") or {}, "kind": entry["kind"], "origin": "catalog", "installed": False,
                "state": "available", "action": "add", "message": "", "tools": {"total": 0, "enabled": 0}, "groups": [],
                "needs_setup": bool(entry.get("setup")), "registry": None,
            })
        listed = {row.get("registry") for row in rows}
        for entry in (self.registry.entries if self.registry else []):
            if entry["id"] in listed:
                continue
            rows.append({
                "key": "registry:" + entry["id"], "connection": None, "id": None, "catalog": None, "registry": entry["id"],
                "title": entry["name"], "summary": entry["summary"], "category": entry["category"], "icon": {},
                "kind": entry["kind"], "origin": "registry", "installed": False, "state": "available", "action": "add",
                "message": "", "tools": {"total": 0, "enabled": 0}, "groups": [],
                "needs_setup": entry["kind"] == "openapi" or entry["auth"] in ("api_key", "token"),
            })
        def first(pair):
            place, row = pair
            if row["origin"] == "registry" and not row["installed"]:
                return (2, place, "", "")
            return (0 if row["installed"] else 1, 0, row["title"].lower(), row["connection"] or "")

        return [row for _, row in sorted(enumerate(rows), key=first)]

    def browse(self, show="", text="", page=0, limit=0):
        """Everything there is to connect, in one list. Each row says its
        state and the one thing to do next, so a screen joins nothing. The
        narrowing and the paging happen here: a page is all that travels."""
        if show and show not in BROWSE:
            raise ApiError("filter is one of " + ", ".join(BROWSE))
        words = text.lower().split()
        shown = []
        for row in self._browse_rows():
            if show == "installed" and not row["installed"]:
                continue
            if show in ("catalog", "custom", "registry") and row["origin"] != show:
                continue
            if words:
                hay = " ".join([row["connection"] or "", row["title"], row["catalog"] or "", row["category"], row["summary"],
                                row["state"].replace("_", " "), "verified" if row["origin"] == "catalog" else row["origin"],
                                " ".join(row["groups"])]).lower()
                if not all(word in hay for word in words):
                    continue
            shown.append(row)
        total = len(shown)
        if limit > 0:
            start = (max(page, 1) - 1) * limit
            shown = shown[start:start + limit]
            return {"rows": shown, "total": total, "more": start + len(shown) < total}
        return {"rows": shown, "total": total, "more": False}

    def browse_row(self, key):
        """One row of the list, as it is now. A row keeps answering to the
        key it had before it was added, so a screen can replace it in place."""
        rows = self._browse_rows()
        kind, _, name = str(key).partition(":")
        for row in rows:
            if row["key"] == key:
                return row
        for row in rows:
            if row["installed"] and ((kind == "catalog" and row["catalog"] == name and row["connection"] == name)
                                     or (kind == "registry" and row.get("registry") == name)):
                return row
        raise ApiError(f"the list has no row {key!r}", 404, "not_found")

    def _connection(self, ref):
        for connection in self.engine.connections():
            if ref in (connection["id"], connection["name"]):
                return connection
        raise ApiError(f"no connection is called {ref!r}", 404, "not_found")

    def connection(self, ref):
        wanted = self._connection(ref)
        return next(row for row in self.connections() if row["id"] == wanted["id"])

    def add_connection(self, body):
        if not isinstance(body, dict):
            raise ApiError("send a JSON object")
        if body.get("catalog"):
            spec, meta = self._from_catalog(body)
        elif body.get("registry"):
            spec, meta = self._from_registry(body)
        else:
            spec, meta = self._custom(body)
        if not NAME.match(spec["name"]):
            raise ApiError("a name is lower case letters, digits, dashes and underscores, starting with a letter, at most 32")
        if any(c["name"] == spec["name"] for c in self.engine.connections()):
            raise ApiError(f"a connection called {spec['name']!r} already exists: pass another name", 409, "conflict")
        secret_values = meta.pop("secret_values", {})
        connection = self.engine.create_connection(spec)
        try:
            for field in self._fields(dict(self._meta(""), **meta)):
                self.engine.declare_secret(connection["id"], secret_name(field["name"]))
            for field, value in secret_values.items():
                self.engine.put_secret(connection["id"], secret_name(field), value)
            self._change_meta(connection["id"], lambda stored: stored.update(meta))
        except Exception:
            self.engine.delete_connection(connection["id"])
            raise
        self._settle(connection["id"])
        return self.connection(spec["name"])

    def _from_catalog(self, body):
        entry = self.catalog.get(body["catalog"])
        if not entry:
            raise ApiError(f"the catalog has no {body['catalog']!r}: see the catalog list", 404, "not_found")
        names = [field["name"] for field in entry.get("setup") or []]
        ref = {name: self.engine.secret_ref(secret_name(name)) for name in names}
        auth = dict(entry.get("auth") or {"type": "none"})
        spec = {"name": body.get("name") or entry["id"], "kind": entry["kind"]}
        for key in ("url", "transport", "spec_url", "base_url", "endpoints"):
            if entry.get(key):
                spec[key] = entry[key]
        headers = {}
        for header, value in (entry.get("headers") or {}).items():
            headers[header] = re.sub(r"\{([a-z0-9_]+)\}", lambda found: ref[found.group(1)], value)
        spec["headers"] = headers
        if auth["type"] in INTERACTIVE:
            spec["auth"] = {"type": auth["type"], "scopes": auth.get("scopes") or []}
            for key in ("authorize_url", "token_url"):
                if auth.get(key):
                    spec["auth"][key] = auth[key]
            for name in ("client_id", "client_secret"):
                if name in ref:
                    spec["auth"][name] = ref[name]
            spec["auth"]["redirect_uri"] = self.redirect_url
        meta = {"catalog": entry["id"], "auth": auth["type"], "spec": self._spec_facts(spec)}
        return spec, meta

    def _registry_entry(self, entry_id):
        entry = self.registry.get(entry_id) if self.registry else None
        if not entry:
            raise ApiError(f"the registry has no {entry_id!r}: see `devmachine connectors browse --filter registry`", 404, "not_found")
        return entry

    def _spec_plan(self, entry):
        """What an API's own description says about where it answers and how
        it signs in. The description is somebody else's text: only https
        addresses and plain names are taken from it."""
        plan = {"base_url": "", "scheme": None}
        try:
            document = self.fetch(entry["url"])
        except (OSError, ValueError):
            return plan
        if not isinstance(document, dict):
            return plan
        servers = document.get("servers")
        if isinstance(servers, list) and servers and isinstance(servers[0], dict) and web_address(servers[0].get("url")):
            plan["base_url"] = servers[0]["url"]
        elif isinstance(document.get("host"), str) and re.match(r"^[A-Za-z0-9.-]+(:\d+)?$", document["host"]):
            path = document.get("basePath") if isinstance(document.get("basePath"), str) else ""
            plan["base_url"] = web_address("https://" + document["host"] + path)
        components = document.get("components") if isinstance(document.get("components"), dict) else {}
        schemes = components.get("securitySchemes") or document.get("securityDefinitions") or {}
        found = {}
        for scheme in (schemes.values() if isinstance(schemes, dict) else []):
            if not isinstance(scheme, dict):
                continue
            kind = scheme.get("type")
            if kind == "oauth2":
                flows = scheme.get("flows") if isinstance(scheme.get("flows"), dict) else {}
                flow = flows.get("authorizationCode") if isinstance(flows.get("authorizationCode"), dict) else scheme
                authorize, token = web_address(flow.get("authorizationUrl")), web_address(flow.get("tokenUrl"))
                if authorize and token:
                    scopes = [x for x in (flow.get("scopes") or {}) if isinstance(x, str) and not any(c.isspace() for c in x)]
                    found.setdefault("oauth2", {"authorize_url": authorize, "token_url": token, "scopes": scopes[:30]})
            elif kind == "apiKey" and scheme.get("in") == "header" and re.match(r"^[A-Za-z][A-Za-z0-9-]{0,63}$", str(scheme.get("name"))):
                found.setdefault("header", {"header": scheme["name"], "prefix": ""})
            elif kind == "http" and str(scheme.get("scheme")).lower() == "bearer":
                found.setdefault("header", {"header": "Authorization", "prefix": "Bearer"})
        for kind in ("oauth2", "header"):
            if kind in found:
                plan["scheme"] = dict(found[kind], type=kind)
                break
        return plan

    def _registry_plan(self, entry):
        """How a registry entry connects: the fields to ask for, the steps to
        show, and the connection to make."""
        spec = {"kind": entry["kind"], "headers": {}}
        fields, steps, auth = [], [], "none"
        key = {"name": "api_key", "label": "API key or token", "secret": True, "required": True,
               "help": "Made in the service's own settings. It is kept as a secret on the machine."}
        if entry["kind"] == "mcp":
            spec["url"] = entry["url"]
            if entry["auth"] in ("api_key", "token"):
                auth, fields = "bearer", [key]
                spec["headers"][entry["header"] or "Authorization"] = (
                    ((entry["prefix"] or ("" if entry["header"] else "Bearer")) + " ").lstrip() + self.engine.secret_ref("API_KEY"))
            elif entry["auth"] == "oauth":
                auth = "mcp_oauth"
            elif entry["auth"] != "none":
                auth = "probe"
        else:
            plan = self._spec_plan(entry)
            spec["spec_url"] = entry["url"]
            if plan["base_url"]:
                spec["base_url"] = plan["base_url"]
            scheme = plan["scheme"] or ({"type": "header", "header": entry["header"] or "Authorization",
                                         "prefix": entry["prefix"] or ("" if entry["header"] else "Bearer")}
                                        if entry["auth"] in ("api_key", "token") else None)
            if scheme and scheme["type"] == "oauth2":
                auth = "oauth2"
                fields = [{"name": "client_id", "label": "Client ID", "secret": False, "required": True},
                          {"name": "client_secret", "label": "Client secret", "secret": True, "required": True}]
                spec["auth"] = {"type": "oauth2", "authorize_url": scheme["authorize_url"], "token_url": scheme["token_url"],
                                "scopes": entry["scopes"] or scheme["scopes"], "redirect_uri": self.redirect_url,
                                "client_id": self.engine.secret_ref("CLIENT_ID"), "client_secret": self.engine.secret_ref("CLIENT_SECRET")}
                steps = [f"{entry['name']} signs in with an OAuth client of your own. Create one in its developer settings.",
                         "Register this redirect URL on that client: {redirect_url}",
                         "Store the Client ID and the Client secret as this connection's client_id and client_secret."]
            elif scheme:
                auth, fields = "bearer", [key]
                spec["headers"][scheme["header"]] = (scheme["prefix"] + " ").lstrip() + self.engine.secret_ref("API_KEY")
        if auth == "mcp_oauth":
            spec["auth"] = {"type": "mcp_oauth", "scopes": [], "redirect_uri": self.redirect_url}
        return spec, fields, steps, auth

    def registry_preview(self, entry_id):
        entry = self._registry_entry(entry_id)
        _, fields, steps, auth = self._registry_plan(entry)
        return {"id": entry["id"], "title": entry["name"], "kind": entry["kind"], "docs": entry["docs"], "url": entry["url"],
                "auth": auth, "api": entry.get("api", ""), "fields": [dict(self._field(f), set=False) for f in fields],
                "instructions": [line.replace("{redirect_url}", self.redirect_url) for line in steps],
                "redirect_url": self.redirect_url if auth == "oauth2" else ""}

    def _from_registry(self, body):
        entry = self._registry_entry(body["registry"])
        spec, fields, steps, auth = self._registry_plan(entry)
        short = re.sub(r"[^a-z0-9]+", "-", entry["id"].split("/")[-1].lower()).strip("-")
        short = re.sub(r"-(mcp|openapi)$", "", short)[:32].strip("-")
        spec["name"] = body.get("name") or (short if NAME.match(short) else "r-" + short[:30])
        meta = {"catalog": None, "registry": entry["id"], "title": entry["name"], "docs": entry["docs"],
                "auth": "none" if auth == "probe" else auth, "probe": auth == "probe", "fields": fields,
                "instructions": steps, "spec": self._spec_facts(spec), "build": spec}
        return spec, meta

    def _rebuild(self, connection, change):
        """Makes a connection again with another way to sign in. The engine
        fixes that when a connection is made, so the old one is replaced."""
        meta = self._meta(connection["id"])
        spec = dict(meta["build"], name=connection["name"])
        change(spec, meta)
        meta["build"] = spec
        self.engine.delete_connection(connection["id"])
        made = self.engine.create_connection(spec)
        for field in meta["fields"]:
            self.engine.declare_secret(made["id"], secret_name(field["name"]))

        def move(data):
            data["connections"].pop(connection["id"], None)
            data["connections"][made["id"]] = dict(meta, set=[], values={}, connected=False)

        self.store.change(move)
        return made

    def _ask_for_a_client(self, connection):
        def change(spec, meta):
            spec["auth"] = {"type": "mcp_oauth", "scopes": [], "redirect_uri": self.redirect_url,
                            "client_id": self.engine.secret_ref("CLIENT_ID")}
            meta["auth"] = "mcp_oauth"
            meta["fields"] = [{"name": "client_id", "label": "Client ID", "secret": False, "required": True}]
            meta["instructions"] = [
                f"{meta.get('title') or connection['name']} does not take a sign-in from a client it does not know.",
                "Create an OAuth client in its developer settings, as a public client with PKCE where it asks.",
                "Register this redirect URL on that client: {redirect_url}",
                "Store its Client ID as this connection's client_id, then sign in again."]

        return self._rebuild(connection, change)

    def _custom(self, body):
        kind = body.get("kind")
        if not kind:
            kind = "mcp" if body.get("url") else "openapi" if body.get("spec_url") else "http"
        spec = {"name": body.get("name") or "", "kind": kind}
        if kind == "mcp":
            self._need_url(body, "url")
            spec["url"] = body["url"]
            spec["transport"] = body.get("transport") or "http"
            if spec["transport"] not in ("http", "sse"):
                raise ApiError("transport is http or sse")
        elif kind == "openapi":
            self._need_url(body, "spec_url")
            spec["spec_url"] = body["spec_url"]
            if body.get("base_url"):
                self._need_url(body, "base_url")
                spec["base_url"] = body["base_url"]
        elif kind == "http":
            self._need_url(body, "base_url")
            spec["base_url"] = body["base_url"]
            spec["endpoints"] = self._endpoints(body.get("endpoints"))
        else:
            raise ApiError("kind is mcp, openapi or http")
        auth = body.get("auth") or "none"
        if auth not in ("none", "oauth"):
            raise ApiError("auth is none or oauth; a token goes in a header")
        if auth == "oauth" and kind != "mcp":
            raise ApiError("auth oauth signs in to an mcp server; for an API, put its token in a header")
        headers = body.get("headers") or {}
        if not isinstance(headers, dict) or not all(isinstance(v, str) and v for v in headers.values()):
            raise ApiError("headers is an object of header name to value")
        fields, values, spec["headers"] = [], {}, {}
        for header, value in headers.items():
            field = header_field(header)
            fields.append({"name": field, "label": header, "secret": True, "required": True})
            values[field] = value
            spec["headers"][header] = self.engine.secret_ref(secret_name(field))
        meta = {"catalog": None, "auth": "mcp_oauth" if auth == "oauth" else "none", "fields": fields}
        if auth == "oauth":
            spec["auth"] = {"type": "mcp_oauth", "scopes": body.get("scopes") or []}
        meta["set"] = sorted(values)
        meta["secret_values"] = values
        meta["spec"] = self._spec_facts(spec)
        return spec, meta

    @staticmethod
    def _spec_facts(spec):
        return {key: spec[key] for key in ("kind", "url", "spec_url", "base_url", "endpoints") if spec.get(key)}

    @staticmethod
    def _need_url(body, key):
        value = body.get(key)
        if not isinstance(value, str) or not re.match(r"^https?://[^\s/]+", value):
            raise ApiError(f"{key} is a web address starting with https:// or http://")

    @staticmethod
    def _endpoints(endpoints):
        if not isinstance(endpoints, list) or not endpoints:
            raise ApiError("an http connection lists its endpoints: [{name, method, path}]")
        clean = []
        for endpoint in endpoints:
            if not isinstance(endpoint, dict) or not all(endpoint.get(k) for k in ("name", "method", "path")):
                raise ApiError("each endpoint has a name, a method and a path")
            item = {"name": endpoint["name"], "method": endpoint["method"].upper(), "path": endpoint["path"]}
            if endpoint.get("description"):
                item["description"] = endpoint["description"]
            clean.append(item)
        return clean

    def rename_connection(self, ref, name):
        if not NAME.match(name or ""):
            raise ApiError("a name is lower case letters, digits, dashes and underscores, starting with a letter, at most 32")
        connection = self._connection(ref)
        self.engine.rename_connection(connection["id"], name)
        return self.connection(connection["id"])

    def remove_connection(self, ref):
        connection = self._connection(ref)
        self.engine.delete_connection(connection["id"])

        def forget(data):
            data["connections"].pop(connection["id"], None)
            for group in data["groups"].values():
                group.get("connections", {}).pop(connection["id"], None)

        self.store.change(forget)
        self._fill_all_groups()
        return {"removed": connection["name"]}

    def _settle(self, connection_id):
        """Checks a connection that needs nothing more from a person, and
        brings its tools in. One that still waits says so through its status."""
        meta = self._meta(connection_id)
        if self._missing(meta) or (meta["auth"] in INTERACTIVE and not meta["connected"]):
            return None
        try:
            result = self.engine.test_connection(connection_id)
            if result["ok"]:
                self._bring_tools(connection_id)
            elif meta.get("probe"):
                def change(spec, kept):
                    spec["auth"] = {"type": "mcp_oauth", "scopes": [], "redirect_uri": self.redirect_url}
                    kept["auth"], kept["probe"] = "mcp_oauth", False

                self._rebuild(self.engine.connection(connection_id), change)
            return result
        except EngineError as err:
            return {"ok": False, "message": err.message}

    def test_connection(self, ref):
        connection = self._connection(ref)
        meta = self._meta(connection["id"])
        if self._missing(meta):
            raise ApiError(f"{connection['name']} still needs configuration: " + ", ".join(self._missing(meta)), 409, "needs_configuration")
        if meta["auth"] in INTERACTIVE and not meta["connected"]:
            raise ApiError(f"{connection['name']} is not signed in yet: connect it first", 409, "needs_auth")
        return self.engine.test_connection(connection["id"])

    def refresh(self, ref):
        connection = self._connection(ref)
        status = self._status(connection, self._meta(connection["id"]))
        if status in ("needs_configuration", "needs_auth"):
            raise ApiError(f"{connection['name']} has no tools to read yet: it is {status.replace('_', ' ')}", 409, status)
        return self._bring_tools(connection["id"])

    def _bring_tools(self, connection_id):
        result = self.engine.import_tools(connection_id)
        self._derive_read_only(connection_id)
        self._reapply(connection_id)
        return result

    def _derive_read_only(self, connection_id):
        """Says which tools only read, where the connection itself tells: an
        OpenAPI operation or an HTTP endpoint has a method. An MCP server's
        tools are left unknown."""
        spec = self._meta(connection_id)["spec"]
        methods = {}
        if spec.get("kind") == "http":
            methods = {e["name"]: e["method"].upper() for e in spec.get("endpoints") or []}
        elif spec.get("kind") == "openapi" and spec.get("spec_url"):
            try:
                document = self.fetch(spec["spec_url"])
            except (OSError, ValueError):
                return
            for operations in (document.get("paths") or {}).values():
                if not isinstance(operations, dict):
                    continue
                for method, operation in operations.items():
                    if isinstance(operation, dict) and operation.get("operationId"):
                        methods[operation["operationId"]] = method.upper()
        for tool in self.engine.tools(connection_id):
            if tool["read_only"] is None and tool["name"] in methods:
                self.engine.update_tool(tool["id"], read_only=methods[tool["name"]] in READ_METHODS)

    def connect(self, ref):
        connection = self._connection(ref)
        meta = self._meta(connection["id"])
        if meta["auth"] not in INTERACTIVE:
            raise ApiError(f"{connection['name']} does not sign in through a browser: give it its values with setup", 409, "not_interactive")
        if self._missing(meta):
            raise ApiError(f"{connection['name']} needs configuration first: " + ", ".join(self._missing(meta)), 409, "needs_configuration")
        try:
            url = self.engine.oauth_start(connection["id"])["url"]
        except EngineError as err:
            if not meta["registry"] or meta["auth"] != "mcp_oauth" or meta["fields"]:
                raise
            self._ask_for_a_client(connection)
            raise ApiError(f"{connection['name']} did not accept a sign-in from here ({err.message}). It needs an OAuth "
                           "client of your own: its setup says what to create", 409, "needs_configuration")
        if not url:
            self._connected(connection["id"])
            return {"connected": True, "url": None, "redirect_url": self.redirect_url}
        return {"connected": False, "url": url, "redirect_url": self.redirect_url}

    def _connected(self, connection_id):
        self._change_meta(connection_id, lambda meta: meta.update(connected=True))
        try:
            self._bring_tools(connection_id)
        except EngineError:
            pass

    def oauth_callback(self, query):
        result = self.engine.oauth_callback(query)
        if result["ok"]:
            for connection in self.engine.connections():
                meta = self._meta(connection["id"])
                signed_in = connection["status"] == "ok" or query.get("state") == connection["id"]
                if meta["auth"] in INTERACTIVE and signed_in and not self._missing(meta):
                    if not meta["connected"] or query.get("state") == connection["id"]:
                        self._connected(connection["id"])
        return result

    def tools(self, ref):
        connection = self._connection(ref)
        return sorted(self.engine.tools(connection["id"]), key=lambda tool: tool["name"])

    def set_tools(self, ref, enable=(), disable=()):
        connection = self._connection(ref)
        tools = self.engine.tools(connection["id"])
        by_name = {tool["name"]: tool for tool in tools}
        wanted = {}
        for names, enabled in ((enable, True), (disable, False)):
            for name in [tool["name"] for tool in tools] if list(names) == ["*"] else names:
                if name not in by_name:
                    raise ApiError(f"{connection['name']} has no tool called {name!r}", 404, "not_found")
                wanted[name] = enabled
        for name, enabled in wanted.items():
            if by_name[name]["enabled"] != enabled:
                self.engine.update_tool(by_name[name]["id"], enabled=enabled)
        self._fill_all_groups()
        return self.tools(connection["id"])

    def setup_list(self):
        views = []
        for connection in self.engine.connections():
            view = self._setup(connection)
            if view["fields"]:
                views.append(view)
        return sorted(views, key=lambda view: (view["complete"], view["connection"]))

    def setup_get(self, ref):
        return self._setup(self._connection(ref))

    def _setup(self, connection):
        meta = self._meta(connection["id"])
        entry = self.catalog.get(meta["catalog"]) if meta["catalog"] else None
        fields = []
        for field in self._fields(meta):
            shown = dict(field, set=field["name"] in meta["set"])
            if not field["secret"]:
                shown["value"] = meta["values"].get(field["name"], "")
            fields.append(shown)
        return {
            "connection": connection["name"],
            "id": connection["id"],
            "title": entry["name"] if entry else meta.get("title") or connection["name"],
            "icon": (entry or {}).get("icon") or {},
            "catalog": entry["id"] if entry else None,
            "docs": (entry or {}).get("docs", "") or meta.get("docs", ""),
            "instructions": self._instructions(entry) if entry else self._instructions({"instructions": meta["instructions"]}),
            "redirect_url": self.redirect_url if meta["auth"] in INTERACTIVE else "",
            "fields": fields,
            "complete": not self._missing(meta),
        }

    def setup_set(self, ref, values):
        connection = self._connection(ref)
        fields = {field["name"]: field for field in self._fields(self._meta(connection["id"]))}
        if not isinstance(values, dict) or not values:
            raise ApiError("send the values to set: {values: {field: value}}")
        for name, value in values.items():
            if name not in fields:
                raise ApiError(f"{connection['name']} has no field called {name!r}: it has " + (", ".join(fields) or "none"), 404, "not_found")
            if not isinstance(value, str) or not value.strip():
                raise ApiError(f"{name} is empty")
        for name, value in values.items():
            self.engine.put_secret(connection["id"], secret_name(name), value.strip())

        def remember(meta):
            meta["set"] = sorted(set(meta.get("set", [])) | set(values))
            shown = meta.setdefault("values", {})
            for name, value in values.items():
                if not fields[name]["secret"]:
                    shown[name] = value.strip()

        self._change_meta(connection["id"], remember)
        self._settle(connection["id"])
        return self._setup(self._connection(connection["id"]))

    def _group(self, ref):
        for group in self.engine.groups():
            if ref in (group["id"], group["name"], group["slug"]):
                return group
        raise ApiError(f"no group is called {ref!r}", 404, "not_found")

    def mcp_url(self, group):
        return f"{self.base_url}/g/{group['slug']}/mcp"

    def public_mcp_url(self, group):
        if not self.oauth or not self.oauth.is_published(group["id"]):
            return ""
        return f"{self.public_url}/g/{group['slug']}/mcp"

    def publish_group(self, ref, on):
        """Switches one group's public address on or off. Off takes effect
        at once and ends every sign-in approved for it; its tailnet address
        and its own keys go on working."""
        group = self._group(ref)
        if not self.oauth:
            raise ApiError("this machine has no public host: set connectors.public_host on the machine and sync, "
                           "then publish the group", 409, "no_public_host")
        self.oauth.publish(group["id"], on)
        return self.group(group["id"])

    def _config(self, group, key=""):
        """The configuration of a group, with the public address and how
        Claude's own connectors use it when the group is published."""
        config = snippets.build(group["name"], self.mcp_url(group), key)
        public = self.public_mcp_url(group)
        config["public_url"] = public
        config["claude"] = ""
        if public:
            config["claude"] = (f"In Claude, open Settings > Connectors > Add custom connector and paste {public} as the address. "
                                "Claude then opens a page that asks for a key of this group: paste one and approve.")
            config["public"] = snippets.build(group["name"], public, key)
        return config

    def groups(self):
        return [self._group_view(group) for group in sorted(self.engine.groups(), key=lambda g: g["name"])]

    def group(self, ref):
        group = self._group(ref)
        view = self._group_view(group, detail=True)
        view["keys"] = self.engine.keys(group["id"])
        view["mcp_config"] = self._config(group)
        return view

    def _group_view(self, group, detail=False):
        in_group = set(self.engine.group_tools(group["id"]))
        kept = self.store.read()["groups"].get(group["id"]) or {}
        everything = bool(kept.get("all"))
        modes = kept.get("connections", {})
        names = {c["id"]: c["name"] for c in self.engine.connections()}
        per_connection = {}
        for tool in self.engine.tools():
            if tool["id"] in in_group:
                per_connection.setdefault(tool["connection_id"], []).append(tool["name"])
        connections = []
        for connection_id, tools in per_connection.items():
            item = {"id": connection_id, "name": names.get(connection_id, connection_id),
                    "mode": "all" if everything else modes.get(connection_id, "specific"), "tools": len(tools)}
            if detail:
                item["tool_names"] = sorted(tools)
            connections.append(item)
        view = dict(group, url=self.mcp_url(group), public_url=self.public_mcp_url(group),
                    can_publish=bool(self.oauth), all=everything,
                    connections=sorted(connections, key=lambda c: c["name"]))
        if not detail:
            view["keys"] = len(self.engine.keys(group["id"]))
        return view

    def create_group(self, body):
        name = (body or {}).get("name") or ""
        if not NAME.match(name):
            raise ApiError("a group name is lower case letters, digits, dashes and underscores, starting with a letter, at most 32")
        if any(name in (g["name"], g["slug"]) for g in self.engine.groups()):
            raise ApiError(f"a group called {name!r} already exists", 409, "conflict")
        everything = (body or {}).get("all", False)
        if not isinstance(everything, bool):
            raise ApiError("all is true or false")
        group = self.engine.create_group(name, (body or {}).get("description") or "")
        if everything:
            self._set_all(group["id"], True)
        return self.group(group["id"])

    def edit_group(self, ref, body):
        group = self._group(ref)
        name = (body or {}).get("name")
        if name is not None:
            if not NAME.match(name):
                raise ApiError("a group name is lower case letters, digits, dashes and underscores, starting with a letter, at most 32")
            if any(name in (g["name"], g["slug"]) and g["id"] != group["id"] for g in self.engine.groups()):
                raise ApiError(f"a group called {name!r} already exists", 409, "conflict")
        everything = (body or {}).get("all")
        if everything is not None and not isinstance(everything, bool):
            raise ApiError("all is true or false")
        if name is not None or (body or {}).get("description") is not None:
            self.engine.update_group(group["id"], name=name, description=(body or {}).get("description"))
        if everything is not None and everything != self._is_all(group["id"]):
            self._set_all(group["id"], everything)
        return self.group(group["id"])

    def delete_group(self, ref):
        group = self._group(ref)
        if self.oauth:
            self.oauth.publish(group["id"], False)
        self.engine.delete_group(group["id"])
        self.store.change(lambda data: data["groups"].pop(group["id"], None))
        return {"removed": group["name"]}

    def set_group_connection(self, group_ref, connection_ref, tools):
        group = self._group(group_ref)
        self._refuse_all(group)
        connection = self._connection(connection_ref)
        chosen, mode = self._choose(connection, tools)
        others = self._others(group["id"], connection["id"])
        self.engine.set_group_tools(group["id"], others + chosen)

        def remember(data):
            data["groups"].setdefault(group["id"], {}).setdefault("connections", {})[connection["id"]] = mode

        self.store.change(remember)
        return self.group(group["id"])

    def _choose(self, connection, tools):
        available = self.engine.tools(connection["id"])
        if tools in (None, "all"):
            return [tool["id"] for tool in available], "all"
        if tools == "read-only":
            chosen = [tool["id"] for tool in available if tool["read_only"] is True]
            unknown = sum(1 for tool in available if tool["read_only"] is None)
            if not chosen:
                raise ApiError(
                    f"{connection['name']} does not say which of its tools only read"
                    + (f" ({unknown} unknown)" if unknown else "") + ": pick them by name", 409, "not_derivable")
            return chosen, "read-only"
        if not isinstance(tools, list) or not tools:
            raise ApiError("tools is all, read-only or a list of tool names")
        by_name = {tool["name"]: tool["id"] for tool in available}
        for name in tools:
            if name not in by_name:
                raise ApiError(f"{connection['name']} has no tool called {name!r}", 404, "not_found")
        return [by_name[name] for name in tools], "specific"

    def _others(self, group_id, connection_id):
        mine = {tool["id"] for tool in self.engine.tools(connection_id)}
        return [tool_id for tool_id in self.engine.group_tools(group_id) if tool_id not in mine]

    def remove_group_connection(self, group_ref, connection_ref):
        group = self._group(group_ref)
        self._refuse_all(group)
        connection = self._connection(connection_ref)
        self.engine.set_group_tools(group["id"], self._others(group["id"], connection["id"]))

        def forget(data):
            data["groups"].get(group["id"], {}).get("connections", {}).pop(connection["id"], None)

        self.store.change(forget)
        return self.group(group["id"])

    def _reapply(self, connection_id):
        """A group that took all of a connection's tools, or its read-only
        ones, takes the ones a refresh brought in too."""
        self._fill_all_groups()
        connection = {"id": connection_id, "name": connection_id}
        for group_id, group in self.store.read()["groups"].items():
            mode = group.get("connections", {}).get(connection_id)
            if mode not in MODES or group.get("all"):
                continue
            try:
                chosen, _ = self._choose(connection, mode)
                self.engine.set_group_tools(group_id, self._others(group_id, connection_id) + chosen)
            except (ApiError, EngineError):
                continue

    def _is_all(self, group_id):
        return bool((self.store.read()["groups"].get(group_id) or {}).get("all"))

    def _fill_all_groups(self):
        """A group that holds everything is given every tool that is turned
        on, of every connection, again: after a connection comes or goes, a
        refresh, or a tool is turned on or off."""
        wanted = None
        live = {group["id"] for group in self.engine.groups()}
        for group_id, group in self.store.read()["groups"].items():
            if not group.get("all") or group_id not in live:
                continue
            if wanted is None:
                wanted = sorted(tool["id"] for tool in self.engine.tools() if tool["enabled"])
            if sorted(self.engine.group_tools(group_id)) != wanted:
                self.engine.set_group_tools(group_id, wanted)

    def _set_all(self, group_id, everything):
        connections = {}
        if not everything:
            owner = {tool["id"]: tool["connection_id"] for tool in self.engine.tools()}
            connections = {owner[t]: "all" for t in self.engine.group_tools(group_id) if t in owner}

        def remember(data):
            group = data["groups"].setdefault(group_id, {})
            group["all"] = everything
            group["connections"] = connections

        self.store.change(remember)
        self._fill_all_groups()

    def _refuse_all(self, group):
        if self._is_all(group["id"]):
            raise ApiError(
                f"{group['name']} holds every connection, so there is nothing to add or take out by hand: "
                f"turn that off first with `devmachine connectors groups edit {group['name']} --no-all`", 409, "holds_all")

    def keys(self, group_ref):
        return self.engine.keys(self._group(group_ref)["id"])

    def _key(self, group, ref):
        matches = [key for key in self.engine.keys(group["id"]) if ref in (key["id"], key["label"], key["prefix"])]
        if not matches:
            raise ApiError(f"group {group['name']} has no key called {ref!r}", 404, "not_found")
        if len(matches) > 1:
            raise ApiError(f"several keys of {group['name']} are called {ref!r}: name one by its id", 409, "conflict")
        return matches[0]

    def create_key(self, group_ref, label=""):
        group = self._group(group_ref)
        label = (label or "default").strip()
        if len(label) > 64:
            raise ApiError("a key label is at most 64 characters")
        if any(key["label"] == label for key in self.engine.keys(group["id"])):
            raise ApiError(f"group {group['name']} already has a key labelled {label!r}: rotate it or pick another label", 409, "conflict")
        return self._made(group, self.engine.create_key(group["id"], label))

    def rotate_key(self, group_ref, key_ref):
        group = self._group(group_ref)
        old = self._key(group, key_ref)
        made = self.engine.create_key(group["id"], old["label"])
        self.engine.revoke_key(group["id"], old["id"])
        return self._made(group, made)

    def _made(self, group, made):
        url = self.mcp_url(group)
        return dict(made, group=group["name"], url=url, public_url=self.public_mcp_url(group),
                    mcp_config=self._config(group, made["key"]))

    def revoke_key(self, group_ref, key_ref):
        group = self._group(group_ref)
        key = self._key(group, key_ref)
        self.engine.revoke_key(group["id"], key["id"])
        return {"revoked": key["label"] or key["id"], "group": group["name"]}

    def mcp_config(self, group_ref):
        return self._config(self._group(group_ref))

    def new_code(self):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        with self.guard:
            now = self.clock()
            self.codes = {c: t for c, t in self.codes.items() if t > now}
            self.codes[code] = now + CODE_SECONDS
        return {"code": code, "expires_in": CODE_SECONDS, "url": f"{self.base_url}/#code={code}"}

    def redeem_code(self, code):
        code = re.sub(r"[^A-Z0-9]", "", str(code or "").upper())
        with self.guard:
            now = self.clock()
            self.failed_codes = [t for t in self.failed_codes if t > now - 60]
            expires = self.codes.pop(code, 0)
            if expires <= now:
                self.failed_codes = (self.failed_codes + [now])[-10:]
                if len(self.failed_codes) > 5:
                    raise ApiError("too many wrong codes: wait a minute", 429, "locked")
                raise ApiError("that code is wrong or has expired: make a new one with `devmachine connectors open`", 401, "unauthorized")
        token = secrets.token_urlsafe(32)

        def remember(data):
            live = {k: v for k, v in data["sessions"].items() if v > now}
            live[_digest(token)] = now + SESSION_SECONDS
            data["sessions"] = live

        self.store.change(remember)
        return token

    def session_valid(self, token):
        if not token:
            return False
        return self.store.read()["sessions"].get(_digest(token), 0) > self.clock()

    def end_session(self, token):
        self.store.change(lambda data: data["sessions"].pop(_digest(token or ""), None))


def _digest(token):
    return hashlib.sha256(token.encode()).hexdigest()
