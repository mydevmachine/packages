"""The second catalog: the public registry at integrations.sh.

It is fetched onto the machine, never shipped. Everything in it is text
somebody else wrote: it is checked, cut to size and kept as data, and no
part of it is ever run. A fetch that fails keeps the last good copy, and
with no copy at all the list is the package's own catalog and nothing more.
"""
import json
import os
import re
import time
import urllib.parse
import urllib.request

SOURCE = "https://integrations.sh/api.json"
BYTES = 16 * 1024 * 1024
FEWEST = 100
DAY = 24 * 3600
KINDS = ("mcp", "openapi")
AUTH = ("oauth", "api_key", "token", "none", "mixed")
HEADER = re.compile(r"^([A-Za-z][A-Za-z0-9-]{0,63}):\s*([A-Za-z]{0,16}\s?)\{[A-Za-z_]{1,32}\}$")
ID = re.compile(r"^[a-z0-9][a-z0-9._/-]{0,127}$")
SUFFIXES = (" mcp", " api", " apis", " server", " rest", " openapi", " inc", " app")


class BadRegistry(Exception):
    pass


def download(url=SOURCE):
    request = urllib.request.Request(url, headers={"accept": "application/json", "user-agent": "devmachine-connectors"})
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read(BYTES + 1)
    if len(raw) > BYTES:
        raise BadRegistry("the registry is larger than this service reads")
    return raw


def web_address(value):
    """An https address with a host and no login in it, or ""."""
    if not isinstance(value, str) or len(value) > 500 or any(ch.isspace() for ch in value):
        return ""
    try:
        parts = urllib.parse.urlsplit(value)
    except ValueError:
        return ""
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        return ""
    return value


def url_key(value):
    parts = urllib.parse.urlsplit(value)
    return (parts.hostname or "").lower() + parts.path.rstrip("/").lower()


def name_key(value):
    text = re.sub(r"[^a-z0-9 ]+", " ", str(value).lower())
    text = " ".join(text.split())
    changed = True
    while changed:
        changed = False
        for suffix in SUFFIXES:
            if text.endswith(suffix) and len(text) > len(suffix):
                text, changed = text[: -len(suffix)].strip(), True
    return text.replace(" ", "")


def text(value, limit):
    if not isinstance(value, str):
        return ""
    return " ".join(value.split())[:limit]


def clean(record):
    """One record of the registry as this service keeps it, or None when it
    is not something the engine can connect to."""
    if not isinstance(record, dict) or record.get("kind") not in KINDS:
        return None
    address = web_address(record.get("connectUrl"))
    entry_id, name = record.get("id"), text(record.get("name"), 80)
    if not address or not name or not isinstance(entry_id, str) or not ID.match(entry_id):
        return None
    if record["kind"] == "openapi" and urllib.parse.urlsplit(address).path.lower().endswith((".yaml", ".yml", ".html")):
        return None
    auth = record.get("auth") if isinstance(record.get("auth"), dict) else {}
    kind = auth.get("kind") if auth.get("kind") in AUTH else ""
    header = HEADER.match(auth.get("header")) if isinstance(auth.get("header"), str) else None
    feeds = [feed for feed in record.get("feeds") or [] if isinstance(feed, str)]
    popularity = record.get("popularity")
    scopes = [s for s in record.get("scopes") or [] if isinstance(s, str) and len(s) <= 200 and not any(c.isspace() for c in s)]
    categories = [text(c, 30) for c in record.get("categories") or [] if isinstance(c, str)]
    return {
        "id": entry_id, "kind": record["kind"], "name": name, "summary": text(record.get("description"), 300),
        "domain": text(record.get("domain"), 100).lower(), "url": address, "docs": web_address(record.get("url")),
        "category": (categories[0] if categories and categories[0] else "other").capitalize(),
        "auth": kind, "header": header.group(1) if header else "", "prefix": header.group(2).strip() if header else "",
        "scopes": scopes[:30], "curated": "curated" in feeds,
        "popularity": popularity if isinstance(popularity, int) and popularity > 0 else 0,
    }


def parse(raw):
    """The usable records of a download. A file that does not read as the
    registry is refused whole, so a bad download never replaces a good copy."""
    try:
        body = json.loads(raw)
    except ValueError:
        raise BadRegistry("the registry is not JSON")
    records = body.get("data") if isinstance(body, dict) else None
    if not isinstance(records, list):
        raise BadRegistry("the registry holds no list of records")
    kept = [entry for entry in (clean(record) for record in records) if entry]
    if len(kept) < FEWEST:
        raise BadRegistry(f"the registry holds {len(kept)} usable records, too few to be the real one")
    return kept


def rank(entry):
    return (not entry["curated"], -entry["popularity"], entry["name"].lower(), entry["id"])


def merge(entries, ours):
    """One row per service. Ours win, then a curated record, then the more
    popular. A service with an MCP server and an API keeps the MCP server and
    remembers the API as a variant."""
    our_urls, our_names, our_hosts = set(), set(), set()
    for entry in ours:
        address = entry.get("url") or entry.get("spec_url") or ""
        our_urls.add(url_key(address))
        our_hosts.add(((urllib.parse.urlsplit(address).hostname or "").lower(), entry["kind"]))
        our_names.add(name_key(entry["name"]))
        our_names.add(name_key(entry["id"]))
    counts = {"records": len(entries), "ours": 0, "same_address": 0, "same_name": 0, "api_of_an_mcp": 0}
    by_url, by_name = {}, {}
    for entry in sorted(entries, key=rank):
        host = (urllib.parse.urlsplit(entry["url"]).hostname or "").lower()
        if url_key(entry["url"]) in our_urls or name_key(entry["name"]) in our_names or (host, entry["kind"]) in our_hosts:
            counts["ours"] += 1
            continue
        if url_key(entry["url"]) in by_url:
            counts["same_address"] += 1
            continue
        by_url[url_key(entry["url"])] = entry
        same = by_name.setdefault((entry["domain"], name_key(entry["name"])), {})
        if entry["kind"] in same:
            counts["same_name"] += 1
            del by_url[url_key(entry["url"])]
            continue
        same[entry["kind"]] = entry
    kept = []
    for same in by_name.values():
        if "mcp" in same and "openapi" in same:
            same["mcp"] = dict(same["mcp"], api=same["openapi"]["url"])
            counts["api_of_an_mcp"] += 1
            kept.append(same["mcp"])
        else:
            kept.extend(same.values())
    kept.sort(key=rank)
    counts["kept"] = len(kept)
    counts["mcp"] = sum(1 for entry in kept if entry["kind"] == "mcp")
    counts["openapi"] = counts["kept"] - counts["mcp"]
    return kept, counts


class Registry:
    def __init__(self, path, ours, fetch=download, clock=time.time):
        self.path = path
        self.ours = ours
        self.fetch = fetch
        self.clock = clock
        self.entries, self.by_id = [], {}
        self.counts, self.fetched_at, self.problem = {}, 0, ""
        self.load()

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as handle:
                kept = json.load(handle)
            self._use(kept["entries"], kept.get("fetched_at", 0))
        except (OSError, ValueError, KeyError, TypeError):
            return

    def _use(self, entries, fetched_at):
        self.entries, self.counts = merge(entries, self.ours)
        self.by_id = {entry["id"]: entry for entry in self.entries}
        self.fetched_at = fetched_at

    def stale(self):
        return self.clock() - self.fetched_at > DAY

    def refresh(self):
        """Fetches the registry again. On any failure the copy in use stays."""
        try:
            entries = parse(self.fetch())
        except (OSError, ValueError, BadRegistry) as err:
            self.problem = str(err)
            return self.status()
        self.problem = ""
        now = int(self.clock())
        self._use(entries, now)
        if self.path:
            scratch = self.path + ".new"
            with open(scratch, "w", encoding="utf-8") as handle:
                json.dump({"fetched_at": now, "entries": entries}, handle)
            os.replace(scratch, self.path)
        return self.status()

    def status(self):
        return {"source": SOURCE, "fetched_at": self.fetched_at, "entries": len(self.entries),
                "counts": self.counts, "problem": self.problem}

    def get(self, entry_id):
        return self.by_id.get(entry_id)
