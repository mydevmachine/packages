"""What the Connectors API asks of the engine behind it.

Everything outside this interface speaks in these plain dictionaries, so the
engine can be replaced without touching the API, the CLI or the screen.

connection  {"id", "name", "kind", "status": ok|error|unknown, "message", "created_at"}
tool        {"id", "connection_id", "name", "title", "description", "enabled", "read_only"}
group       {"id", "name", "slug", "description", "created_at"}
key         {"id", "label", "prefix", "created_at"}, plus "key" once, when made
"""


class EngineError(Exception):
    def __init__(self, message, status=502, kind="engine"):
        super().__init__(message)
        self.message = message
        self.status = status
        self.kind = kind


class NotFound(EngineError):
    def __init__(self, what):
        super().__init__(f"{what} not found", status=404, kind="not_found")


class Conflict(EngineError):
    def __init__(self, message):
        super().__init__(message, status=409, kind="conflict")


class Engine:
    name = "engine"

    def health(self):
        raise NotImplementedError

    def connections(self):
        raise NotImplementedError

    def connection(self, connection_id):
        raise NotImplementedError

    def create_connection(self, spec):
        """spec: name, kind (mcp|openapi|http), url, transport, spec_url,
        base_url, endpoints, headers {name: value}, auth {type, client_id,
        client_secret, authorize_url, token_url, scopes, redirect_uri}."""
        raise NotImplementedError

    def rename_connection(self, connection_id, name):
        raise NotImplementedError

    def delete_connection(self, connection_id):
        raise NotImplementedError

    def test_connection(self, connection_id):
        raise NotImplementedError

    def import_tools(self, connection_id):
        raise NotImplementedError

    def tools(self, connection_id=None):
        raise NotImplementedError

    def update_tool(self, tool_id, enabled=None, read_only=None):
        raise NotImplementedError

    def secret_ref(self, name):
        """The text that stands for a connection's secret inside a spec."""
        raise NotImplementedError

    def declare_secret(self, connection_id, name):
        raise NotImplementedError

    def put_secret(self, connection_id, name, value):
        raise NotImplementedError

    def oauth_start(self, connection_id):
        """{"url": the page to sign in on, or None when already signed in}."""
        raise NotImplementedError

    def oauth_callback(self, query):
        """Finishes a sign-in from the provider's redirect: {"ok", "message"}."""
        raise NotImplementedError

    def groups(self):
        raise NotImplementedError

    def group(self, group_id):
        raise NotImplementedError

    def create_group(self, name, description=""):
        raise NotImplementedError

    def update_group(self, group_id, name=None, description=None):
        raise NotImplementedError

    def delete_group(self, group_id):
        raise NotImplementedError

    def group_tools(self, group_id):
        raise NotImplementedError

    def set_group_tools(self, group_id, tool_ids):
        raise NotImplementedError

    def keys(self, group_id):
        raise NotImplementedError

    def create_key(self, group_id, label):
        raise NotImplementedError

    def revoke_key(self, group_id, key_id):
        raise NotImplementedError

    def key_opens(self, group_id, key):
        """Whether this text is a key that opens this group."""
        raise NotImplementedError

    def mcp_target(self, group_ref):
        """Where a group's MCP endpoint really answers: (host, port, path)."""
        raise NotImplementedError
