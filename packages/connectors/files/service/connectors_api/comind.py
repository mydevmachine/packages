"""The engine interface, answered by comind-mcp over its REST API.

This is the only file that knows comind's routes and shapes.
"""
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from .engine import Conflict, Engine, EngineError, NotFound

GROUP_AGENT_PREFIX = "group:"
GROUPS_SECONDS = 30


class ComindEngine(Engine):
    name = "comind-mcp"

    def __init__(self, base_url, credentials, timeout=90):
        """credentials: a callable returning (email, password) of the admin
        account this service owns in the engine."""
        self.base_url = base_url.rstrip("/")
        self.credentials = credentials
        self.timeout = timeout
        self.token = ""
        self.known = {}
        self.known_at = 0.0

    def _open(self, method, path, body=None, token=None):
        data = None
        headers = {"accept": "application/json"}
        if body is not None:
            data = json.dumps(body).encode()
            headers["content-type"] = "application/json"
        if token:
            headers["authorization"] = "Bearer " + token
        request = urllib.request.Request(self.base_url + path, data=data, method=method, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as err:
            with err:
                return err.code, err.read()
        except (OSError, ValueError) as err:
            raise EngineError(f"the engine does not answer at {self.base_url}: {err}", status=503, kind="engine_down")

    def _sign_in(self):
        email, password = self.credentials()
        account = {"email": email, "password": password}
        status, raw = self._open("POST", "/auth/login", account)
        if status == 401:
            status, raw = self._open("POST", "/auth/register", account)
        if status not in (200, 201):
            raise EngineError(f"the engine refused this service's own account ({status})", status=502)
        self.token = json.loads(raw)["token"]

    def _call(self, method, path, body=None, what="it"):
        if not self.token:
            self._sign_in()
        status, raw = self._open(method, path, body, self.token)
        if status == 401:
            self._sign_in()
            status, raw = self._open(method, path, body, self.token)
        if status == 404:
            raise NotFound(what)
        if status == 409:
            raise Conflict(f"that name is already taken: {what}")
        if status >= 400:
            raise EngineError(f"the engine answered {status}: {_reason(raw)}", status=400 if status < 500 else 502)
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw.decode("utf-8", "replace")

    def health(self):
        try:
            status, _ = self._open("GET", "/healthz")
        except EngineError as err:
            return {"ok": False, "message": err.message}
        return {"ok": status == 200, "message": "" if status == 200 else f"the engine answered {status}"}

    def connections(self):
        return [_connection(row) for row in self._call("GET", "/sources")]

    def connection(self, connection_id):
        return _connection(self._call("GET", "/sources/" + _q(connection_id), what="connection"))

    def create_connection(self, spec):
        body = {"name": spec["name"], "kind": spec["kind"], "config": _config(spec)}
        return _connection(self._call("POST", "/sources", body, what=spec["name"]))

    def rename_connection(self, connection_id, name):
        row = self._call("PATCH", "/sources/" + _q(connection_id), {"name": name}, what=name)
        return _connection(row)

    def delete_connection(self, connection_id):
        for secret in self._call("GET", "/secrets"):
            if secret.get("sourceId") == connection_id:
                self._call("DELETE", "/secrets/" + _q(secret["id"]), what="secret")
        self._call("DELETE", "/sources/" + _q(connection_id), what="connection")

    def test_connection(self, connection_id):
        result = self._call("POST", f"/sources/{_q(connection_id)}/test", {}, what="connection")
        return {"ok": bool(result.get("ok")), "message": result.get("message") or ""}

    def import_tools(self, connection_id):
        result = self._call("POST", f"/sources/{_q(connection_id)}/import", {"force": True}, what="connection")
        return {key: result.get(key, 0) for key in ("total", "created", "updated", "removed")}

    def tools(self, connection_id=None):
        path = "/tools?kind=native"
        if connection_id:
            path += "&sourceId=" + _q(connection_id)
        return [_tool(row) for row in self._call("GET", path)]

    def update_tool(self, tool_id, enabled=None, read_only=None):
        patch = {}
        if enabled is not None:
            patch["visible"] = bool(enabled)
        if read_only is not None:
            patch["readOnly"] = bool(read_only)
        return _tool(self._call("PATCH", "/tools/" + _q(tool_id), patch, what="tool"))

    def secret_ref(self, name):
        return "${secret." + name + "}"

    def _secret(self, connection_id, name):
        for secret in self._call("GET", "/secrets"):
            if secret.get("sourceId") == connection_id and secret.get("name") == name:
                return secret
        return None

    def declare_secret(self, connection_id, name):
        if self._secret(connection_id, name) is None:
            self._call("POST", "/secrets", {"name": name, "pending": True, "sourceId": connection_id})

    def put_secret(self, connection_id, name, value):
        existing = self._secret(connection_id, name)
        if existing is None:
            self._call("POST", "/secrets", {"name": name, "value": value, "sourceId": connection_id})
        else:
            self._call("PATCH", "/secrets/" + _q(existing["id"]), {"value": value}, what="secret")

    def oauth_start(self, connection_id):
        result = self._call("GET", f"/sources/{_q(connection_id)}/oauth/start", what="connection")
        return {"url": result.get("url") or None}

    def oauth_callback(self, query):
        status, raw = self._open("GET", "/oauth/callback?" + urllib.parse.urlencode(query))
        text = raw.decode("utf-8", "replace")
        found = re.search(r"<p>(.*?)</p>", text, re.S)
        message = found.group(1).strip() if found else text.strip()
        ok = status == 200 and "Connected" in message
        return {"ok": ok, "message": "Connected." if ok else message}

    def groups(self):
        return [_group(row) for row in self._call("GET", "/groups")]

    def group(self, group_id):
        return _group(self._call("GET", "/groups/" + _q(group_id), what="group"))

    def create_group(self, name, description=""):
        body = {"name": name, "slug": name, "schedulingEnabled": False}
        if description:
            body["description"] = description
        group = _group(self._call("POST", "/groups", body, what=name))
        self._agent(group["id"], make=True)
        return group

    def update_group(self, group_id, name=None, description=None):
        patch = {}
        if name is not None:
            patch["name"] = name
        if description is not None:
            patch["description"] = description
        return _group(self._call("PATCH", "/groups/" + _q(group_id), patch, what="group"))

    def delete_group(self, group_id):
        agent = self._agent(group_id)
        if agent:
            self._call("DELETE", "/agents/" + _q(agent), what="group")
        self._call("DELETE", "/groups/" + _q(group_id), what="group")

    def group_tools(self, group_id):
        return [row["id"] for row in self._call("GET", f"/groups/{_q(group_id)}/tools", what="group")]

    def set_group_tools(self, group_id, tool_ids):
        self._call("PUT", f"/groups/{_q(group_id)}/tools", {"toolIds": list(tool_ids)}, what="group")

    def _agent(self, group_id, make=False):
        """A group's keys belong to one engine agent that reaches that group
        and no other, so a key never opens a second group."""
        name = GROUP_AGENT_PREFIX + group_id
        for agent in self._call("GET", "/agents"):
            if agent.get("name") == name:
                return agent["id"]
        if not make:
            return None
        agent = self._call("POST", "/agents", {"name": name})
        self._call("POST", f"/agents/{_q(agent['id'])}/groups", {"groupId": group_id})
        for key in self._call("GET", f"/agents/{_q(agent['id'])}/keys"):
            self._call("DELETE", f"/agents/{_q(agent['id'])}/keys/{_q(key['id'])}")
        return agent["id"]

    def keys(self, group_id):
        self.group(group_id)
        agent = self._agent(group_id, make=True)
        return [_key(row) for row in self._call("GET", f"/agents/{_q(agent)}/keys")]

    def create_key(self, group_id, label):
        self.group(group_id)
        agent = self._agent(group_id, make=True)
        row = self._call("POST", f"/agents/{_q(agent)}/keys", {"label": label})
        made = _key(row)
        made["key"] = row["apiKey"]
        return made

    def revoke_key(self, group_id, key_id):
        agent = self._agent(group_id, make=True)
        if not any(key["id"] == key_id for key in self.keys(group_id)):
            raise NotFound("key")
        self._call("DELETE", f"/agents/{_q(agent)}/keys/{_q(key_id)}", what="key")

    def key_opens(self, group_id, key):
        body = {"jsonrpc": "2.0", "id": 1, "method": "ping"}
        data = json.dumps(body).encode()
        headers = {"content-type": "application/json", "accept": "application/json, text/event-stream",
                   "authorization": "Bearer " + key}
        request = urllib.request.Request(f"{self.base_url}/g/{_q(group_id)}/mcp", data=data, method="POST", headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status == 200
        except urllib.error.HTTPError as err:
            with err:
                return False
        except (OSError, ValueError):
            return False

    def mcp_target(self, group_ref):
        """Only a group of this service's own account is reachable. The engine
        lets any local account sign up, and one of those must not get an
        address in the tailnet through here."""
        now = time.monotonic()
        if now - self.known_at > GROUPS_SECONDS or group_ref not in self.known:
            self.known = {}
            for group in self.groups():
                self.known[group["id"]] = self.known[group["slug"]] = group["id"]
            self.known_at = now
        if group_ref not in self.known:
            raise NotFound("group")
        parts = urllib.parse.urlsplit(self.base_url)
        return parts.hostname, parts.port or 80, f"/g/{_q(self.known[group_ref])}/mcp"


def _q(value):
    return urllib.parse.quote(str(value), safe="")


def _reason(raw):
    try:
        body = json.loads(raw)
    except ValueError:
        return raw.decode("utf-8", "replace")[:200]
    if isinstance(body, dict):
        return str(body.get("message") or body.get("error") or body)[:300]
    return str(body)[:300]


def _config(spec):
    kind = spec["kind"]
    config = {}
    if kind == "mcp":
        config["url"] = spec["url"]
        config["transport"] = spec.get("transport") or "http"
    elif kind == "openapi":
        config["specUrl"] = spec["spec_url"]
        if spec.get("base_url"):
            config["baseUrl"] = spec["base_url"]
    elif kind == "http":
        config["baseUrl"] = spec["base_url"]
        config["endpoints"] = spec["endpoints"]
    else:
        raise EngineError(f"kind {kind!r} is not one this engine runs: mcp, openapi or http", status=400)
    if spec.get("headers"):
        config["headers"] = dict(spec["headers"])
    auth = spec.get("auth") or {}
    scope = " ".join(auth.get("scopes") or [])
    if auth.get("type") == "mcp_oauth":
        config["auth"] = {"type": "mcp_oauth"}
        if auth.get("client_id"):
            config["auth"]["clientId"] = auth["client_id"]
        if scope:
            config["auth"]["scope"] = scope
    elif auth.get("type") == "oauth2":
        config["auth"] = {
            "type": "oauth2_authorization_code",
            "authUrl": auth["authorize_url"],
            "tokenUrl": auth["token_url"],
            "clientId": auth["client_id"],
            "redirectUri": auth["redirect_uri"],
        }
        if auth.get("client_secret"):
            config["auth"]["clientSecret"] = auth["client_secret"]
        if scope:
            config["auth"]["scope"] = scope
    return config


def _connection(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "status": row.get("status") or "unknown",
        "message": (row.get("statusMessage") or "").strip(),
        "created_at": row.get("createdAt") or "",
    }


def _tool(row):
    return {
        "id": row["id"],
        "connection_id": row.get("sourceId") or "",
        "name": row.get("upstreamName") or row["name"],
        "title": row.get("displayName") or "",
        "description": row.get("description") or "",
        "enabled": bool(row.get("visible", True)),
        "read_only": row.get("readOnly"),
    }


def _group(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "slug": row.get("slug") or row["id"],
        "description": row.get("description") or "",
        "created_at": row.get("createdAt") or "",
    }


def _key(row):
    return {
        "id": row["id"],
        "label": row.get("label") or "",
        "prefix": row.get("prefix") or "",
        "created_at": row.get("createdAt") or "",
    }
