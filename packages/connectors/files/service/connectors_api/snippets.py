"""Ready-to-paste configuration for the agents that will use a group."""
import json
import re

KEY_PLACEHOLDER = "<KEY>"


def server_name(group_name):
    return re.sub(r"[^a-z0-9-]+", "-", ("connectors-" + group_name).lower()).strip("-")


def env_name(group_name):
    return re.sub(r"[^A-Z0-9]+", "_", ("CONNECTORS_" + group_name + "_KEY").upper())


def build(group_name, url, key=""):
    key = key or KEY_PLACEHOLDER
    name = server_name(group_name)
    env = env_name(group_name)
    generic = {"mcpServers": {name: {"type": "http", "url": url, "headers": {"Authorization": "Bearer " + key}}}}
    return {
        "name": name,
        "url": url,
        "claude_code": f'claude mcp add --transport http {name} {url} --header "Authorization: Bearer {key}"',
        "codex": f'export {env}="{key}"\n\n# ~/.codex/config.toml\n[mcp_servers.{name}]\nurl = "{url}"\n'
        f'bearer_token_env_var = "{env}"\n',
        "json": json.dumps(generic, indent=2),
    }
