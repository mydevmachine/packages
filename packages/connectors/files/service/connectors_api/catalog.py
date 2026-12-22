"""The main list: one JSON file per service this package knows how to add."""
import json
import os
import re

KINDS = ("mcp", "openapi", "http")
AUTH_TYPES = ("none", "mcp_oauth", "oauth2", "bearer")
ID = re.compile(r"^[a-z][a-z0-9-]{0,31}$")
FIELD = re.compile(r"^[a-z][a-z0-9_]{0,31}$")


class CatalogError(Exception):
    pass


def check(entry, name):
    """Every problem with one entry, as a list of sentences."""
    problems = []

    def need(key, kind=str):
        if not isinstance(entry.get(key), kind) or not entry.get(key):
            problems.append(f"{name}: {key} is missing")
            return False
        return True

    if need("id") and (not ID.match(entry["id"]) or entry["id"] != name):
        problems.append(f"{name}: id must be the file name, in lower case letters, digits and dashes")
    for key in ("name", "category", "summary", "docs"):
        need(key)
    if entry.get("kind") not in KINDS:
        problems.append(f"{name}: kind is one of {', '.join(KINDS)}")
    elif entry["kind"] == "mcp":
        need("url")
    elif entry["kind"] == "openapi":
        need("spec_url")
        need("base_url")
    else:
        need("base_url")
        need("endpoints", list)
    auth = entry.get("auth") or {}
    if auth.get("type") not in AUTH_TYPES:
        problems.append(f"{name}: auth.type is one of {', '.join(AUTH_TYPES)}")
    if auth.get("type") == "mcp_oauth" and entry.get("kind") != "mcp":
        problems.append(f"{name}: mcp_oauth only signs in to an mcp server")
    fields = entry.get("setup") or []
    names = [field.get("name") for field in fields]
    for field in fields:
        if not FIELD.match(str(field.get("name") or "")) or not field.get("label"):
            problems.append(f"{name}: each setup field has a name and a label")
    if auth.get("type") == "oauth2":
        for key in ("authorize_url", "token_url"):
            if not auth.get(key):
                problems.append(f"{name}: auth.{key} is missing")
        if "client_id" not in names:
            problems.append(f"{name}: an oauth2 entry asks for a client_id in setup")
    for value in (entry.get("headers") or {}).values():
        for used in re.findall(r"\{([a-z0-9_]+)\}", value):
            if used not in names:
                problems.append(f"{name}: a header uses {{{used}}}, which setup does not ask for")
    for key in ("url", "spec_url", "base_url", "docs"):
        if entry.get(key) and not str(entry[key]).startswith("https://"):
            problems.append(f"{name}: {key} must start with https://")
    return problems


class Catalog:
    def __init__(self, folder):
        self.entries = {}
        problems = []
        for file in sorted(os.listdir(folder)):
            if not file.endswith(".json"):
                continue
            with open(os.path.join(folder, file), encoding="utf-8") as handle:
                entry = json.load(handle)
            problems += check(entry, file[: -len(".json")])
            self.entries[entry.get("id")] = entry
        if problems:
            raise CatalogError("; ".join(problems))

    def get(self, entry_id):
        return self.entries.get(entry_id)

    def search(self, text="", category=""):
        words = text.lower().split()
        found = []
        for entry in self.entries.values():
            hay = " ".join([entry["id"], entry["name"], entry["category"], entry["summary"]]).lower()
            if category and entry["category"].lower() != category.lower():
                continue
            if all(word in hay for word in words):
                found.append(entry)
        return sorted(found, key=lambda entry: entry["name"].lower())
