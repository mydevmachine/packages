import itertools
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "files", "service"))

from connectors_api.engine import Engine, EngineError, NotFound  # noqa: E402


class FakeEngine(Engine):
    """An engine that lives in memory. upstream says which tools a connection
    brings in: {connection name: [(tool name, read_only or None)]}."""

    name = "fake"

    def __init__(self, upstream=None):
        self.upstream = upstream or {}
        self.ids = itertools.count(1)
        self.sources = {}
        self.specs = {}
        self.tool_rows = {}
        self.secrets = {}
        self.group_rows = {}
        self.members = {}
        self.key_rows = {}
        self.healthy = True
        self.signed_in = set()
        self.wants_sign_in = set()
        self.refuses_unknown_clients = False

    def _id(self, prefix):
        return f"{prefix}{next(self.ids)}"

    def health(self):
        return {"ok": self.healthy, "message": "" if self.healthy else "down"}

    def connections(self):
        return [dict(row) for row in self.sources.values()]

    def connection(self, connection_id):
        if connection_id not in self.sources:
            raise NotFound("connection")
        return dict(self.sources[connection_id])

    def create_connection(self, spec):
        row = {"id": self._id("c"), "name": spec["name"], "kind": spec["kind"], "status": "unknown",
               "message": "", "created_at": "2026-01-01T00:00:00Z"}
        self.sources[row["id"]] = row
        self.specs[row["id"]] = spec
        return dict(row)

    def rename_connection(self, connection_id, name):
        self.connection(connection_id)
        self.sources[connection_id]["name"] = name
        return dict(self.sources[connection_id])

    def delete_connection(self, connection_id):
        self.connection(connection_id)
        del self.sources[connection_id]
        gone = {tool_id for tool_id, tool in self.tool_rows.items() if tool["connection_id"] == connection_id}
        for tool_id in gone:
            del self.tool_rows[tool_id]
        for group_id in self.members:
            self.members[group_id] = [t for t in self.members[group_id] if t not in gone]
        self.secrets = {key: value for key, value in self.secrets.items() if key[0] != connection_id}

    def _pending(self, connection_id):
        return [name for (owner, name), value in self.secrets.items() if owner == connection_id and value is None]

    def test_connection(self, connection_id):
        row = self.sources[connection_id]
        pending = self._pending(connection_id)
        locked = row["name"] in self.wants_sign_in and connection_id not in self.signed_in
        ok = not pending and not locked
        row["status"] = "ok" if ok else "error"
        row["message"] = "reachable" if ok else "401 unauthorized" if locked else f"secret {pending[0]} is pending"
        return {"ok": ok, "message": row["message"]}

    def import_tools(self, connection_id):
        row = self.connection(connection_id)
        known = {tool["name"] for tool in self.tool_rows.values() if tool["connection_id"] == connection_id}
        created = 0
        for name, read_only in self.upstream.get(row["name"], []):
            if name in known:
                continue
            tool_id = self._id("t")
            self.tool_rows[tool_id] = {"id": tool_id, "connection_id": connection_id, "name": name, "title": name,
                                       "description": "", "enabled": True, "read_only": read_only}
            created += 1
        self.sources[connection_id]["status"] = "ok"
        return {"total": len(known) + created, "created": created, "updated": 0, "removed": 0}

    def tools(self, connection_id=None):
        return [dict(t) for t in self.tool_rows.values() if connection_id in (None, t["connection_id"])]

    def update_tool(self, tool_id, enabled=None, read_only=None):
        if enabled is not None:
            self.tool_rows[tool_id]["enabled"] = enabled
        if read_only is not None:
            self.tool_rows[tool_id]["read_only"] = read_only
        return dict(self.tool_rows[tool_id])

    def secret_ref(self, name):
        return "<" + name + ">"

    def declare_secret(self, connection_id, name):
        self.secrets.setdefault((connection_id, name), None)

    def put_secret(self, connection_id, name, value):
        self.secrets[(connection_id, name)] = value

    def oauth_start(self, connection_id):
        self.connection(connection_id)
        if connection_id in self.signed_in:
            return {"url": None}
        if self.refuses_unknown_clients and not self.specs[connection_id]["auth"].get("client_id"):
            raise EngineError("the provider does not register clients by itself")
        redirect = self.specs[connection_id]["auth"].get("redirect_uri", "")
        return {"url": f"https://provider.example.com/authorize?state={connection_id}&redirect_uri={redirect}"}

    def oauth_callback(self, query):
        connection_id = query.get("state")
        if connection_id not in self.sources or not query.get("code"):
            return {"ok": False, "message": "Unknown or expired state."}
        self.signed_in.add(connection_id)
        self.sources[connection_id]["status"] = "ok"
        return {"ok": True, "message": "Connected."}

    def groups(self):
        return [dict(row) for row in self.group_rows.values()]

    def group(self, group_id):
        if group_id not in self.group_rows:
            raise NotFound("group")
        return dict(self.group_rows[group_id])

    def create_group(self, name, description=""):
        row = {"id": self._id("g"), "name": name, "slug": name, "description": description,
               "created_at": "2026-01-01T00:00:00Z"}
        self.group_rows[row["id"]] = row
        self.members[row["id"]] = []
        self.key_rows[row["id"]] = []
        return dict(row)

    def update_group(self, group_id, name=None, description=None):
        self.group(group_id)
        if name is not None:
            self.group_rows[group_id]["name"] = name
        if description is not None:
            self.group_rows[group_id]["description"] = description
        return dict(self.group_rows[group_id])

    def delete_group(self, group_id):
        self.group(group_id)
        for store in (self.group_rows, self.members, self.key_rows):
            del store[group_id]

    def group_tools(self, group_id):
        self.group(group_id)
        return list(self.members[group_id])

    def set_group_tools(self, group_id, tool_ids):
        self.group(group_id)
        self.members[group_id] = list(tool_ids)

    def keys(self, group_id):
        self.group(group_id)
        return [{k: v for k, v in key.items() if k != "key"} for key in self.key_rows[group_id]]

    def create_key(self, group_id, label):
        self.group(group_id)
        key_id = self._id("k")
        row = {"id": key_id, "label": label, "prefix": key_id, "created_at": "2026-01-01T00:00:00Z",
               "key": "key_" + key_id + "_secret"}
        self.key_rows[group_id].append(row)
        return dict(row)

    def revoke_key(self, group_id, key_id):
        before = len(self.key_rows[group_id])
        self.key_rows[group_id] = [key for key in self.key_rows[group_id] if key["id"] != key_id]
        if len(self.key_rows[group_id]) == before:
            raise NotFound("key")

    def key_opens(self, group_id, key):
        return any(row["key"] == key for row in self.key_rows.get(group_id, []))

    def mcp_target(self, group_ref):
        return "127.0.0.1", 9, f"/g/{group_ref}/mcp"
