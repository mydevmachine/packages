"""The sign-in a public MCP client goes through: OAuth 2.1 as the MCP
authorization spec asks for it, with dynamic client registration and PKCE.

Only a group that was published has any of it, and each published group has
a sign-in of its own under its own address: nothing here is shared between
groups. A client that cannot send a group key in a header, such as Claude's
own connectors, registers itself, sends the person to the consent page, and
the person approves by pasting a key of the group. Approval mints a key of that
group for that client alone, and the tokens handed out stand for it. Tokens
are kept as hashes; the minted key is kept so the endpoint can use it, in the
state file only this service reads.
"""
import base64
import hashlib
import hmac
import secrets
import threading
import time
import urllib.parse

CODE_SECONDS = 120
ACCESS_SECONDS = 3600
REFRESH_SECONDS = 90 * 24 * 3600
CLIENTS = 300
LIMITS = {"register": (20, 60), "consent": (10, 60), "token": (120, 60)}


class OAuthError(Exception):
    def __init__(self, error, description, status=400):
        super().__init__(description)
        self.error = error
        self.description = description
        self.status = status


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def redirect_ok(uri):
    """A redirect address a client may register: https anywhere, or http on
    this computer, which is where a desktop client listens."""
    if not isinstance(uri, str) or len(uri) > 500 or any(ch.isspace() for ch in uri):
        return False
    try:
        parts = urllib.parse.urlsplit(uri)
    except ValueError:
        return False
    if parts.fragment or parts.username or parts.password or not parts.hostname:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1"))


class OAuth:
    def __init__(self, app, public_url, clock=time.time):
        self.app = app
        self.public_url = public_url.rstrip("/")
        self.clock = clock
        self.codes = {}
        self.calls = {name: [] for name in LIMITS}
        self.guard = threading.Lock()

    def limit(self, name):
        most, seconds = LIMITS[name]
        with self.guard:
            now = self.clock()
            recent = [at for at in self.calls[name] if at > now - seconds]
            if len(recent) >= most:
                self.calls[name] = recent
                raise OAuthError("slow_down", "too many requests: wait a minute", 429)
            recent.append(now)
            self.calls[name] = recent

    def published(self, slug):
        """The group published under this name, or None. A group that is not
        published and a group that does not exist are the same answer."""
        listed = self._state().get("published") or []
        for group in self.app.engine.groups():
            if group["slug"] == slug and group["id"] in listed:
                return group
        return None

    def resource(self, slug):
        return f"{self.public_url}/g/{urllib.parse.quote(slug, safe='')}/mcp"

    def issuer(self, slug):
        return f"{self.public_url}/g/{urllib.parse.quote(slug, safe='')}/oauth"

    def resource_metadata(self, slug):
        return {"resource": self.resource(slug), "authorization_servers": [self.issuer(slug)],
                "bearer_methods_supported": ["header"]}

    def server_metadata(self, slug):
        issuer = self.issuer(slug)
        return {
            "issuer": issuer,
            "authorization_endpoint": issuer + "/authorize",
            "token_endpoint": issuer + "/token",
            "registration_endpoint": issuer + "/register",
            "revocation_endpoint": issuer + "/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", "refresh_token"],
            "code_challenge_methods_supported": ["S256"],
            "token_endpoint_auth_methods_supported": ["none"],
        }

    def _state(self):
        return self.app.store.read().get("oauth") or {"clients": {}, "grants": {}, "published": []}

    def _change(self, mutate):
        def change(data):
            state = data.setdefault("oauth", {"clients": {}, "grants": {}})
            state.setdefault("published", [])
            return mutate(state)

        return self.app.store.change(change)

    def register(self, group, body):
        self.limit("register")
        uris = body.get("redirect_uris") if isinstance(body, dict) else None
        if not isinstance(uris, list) or not 1 <= len(uris) <= 5 or not all(redirect_ok(uri) for uri in uris):
            raise OAuthError("invalid_redirect_uri", "redirect_uris is one to five https addresses, or http on localhost")
        name = body.get("client_name")
        name = " ".join(name.split())[:60] if isinstance(name, str) and name.strip() else "an MCP client"
        client_id = "cmc_" + secrets.token_urlsafe(18)
        now = int(self.clock())

        def add(state):
            clients = state["clients"]
            used = {grant["client_id"] for grant in state["grants"].values()}
            for old in sorted(clients, key=lambda key: clients[key]["made"]):
                if len(clients) < CLIENTS:
                    break
                if old not in used:
                    del clients[old]
            if len(clients) >= CLIENTS:
                raise OAuthError("temporarily_unavailable", "too many clients are registered here", 503)
            clients[client_id] = {"name": name, "redirect_uris": uris, "made": now, "group": group["id"]}

        self._change(add)
        return {"client_id": client_id, "client_name": name, "redirect_uris": uris, "client_id_issued_at": now,
                "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"],
                "token_endpoint_auth_method": "none"}

    def request(self, group, query):
        """Checks what a client asks the consent page for. A wrong client or
        redirect address is told to the person, never sent to the address."""
        client = self._state()["clients"].get(query.get("client_id") or "")
        if not client or client.get("group") != group["id"]:
            raise OAuthError("invalid_client", "this client is not registered here")
        redirect = query.get("redirect_uri") or (client["redirect_uris"][0] if len(client["redirect_uris"]) == 1 else "")
        if redirect not in client["redirect_uris"]:
            raise OAuthError("invalid_request", "the redirect address is not one this client registered")
        problem = ""
        if query.get("response_type") != "code":
            problem = "unsupported_response_type"
        elif query.get("code_challenge_method") != "S256" or not 43 <= len(query.get("code_challenge") or "") <= 128:
            problem = "invalid_request"
        return {"client_id": query["client_id"], "client_name": client["name"], "redirect_uri": redirect,
                "state": (query.get("state") or "")[:500], "code_challenge": query.get("code_challenge") or "",
                "resource": (query.get("resource") or "")[:500], "problem": problem}

    def approve(self, group, asked, key):
        """The person pasted a key. It has to open this group."""
        self.limit("consent")
        if not key or not self.app.engine.key_opens(group["id"], key):
            raise OAuthError("access_denied", "That key does not open this address.", 403)
        code = secrets.token_urlsafe(32)
        with self.guard:
            now = self.clock()
            self.codes = {c: v for c, v in self.codes.items() if v["expires"] > now}
            self.codes[code] = dict(asked, group=group["id"], expires=now + CODE_SECONDS)
        return asked["redirect_uri"] + ("&" if "?" in asked["redirect_uri"] else "?") + urllib.parse.urlencode(
            {"code": code, "state": asked["state"]} if asked["state"] else {"code": code})

    def _issue(self, state, grant_id, grant):
        access, refresh = "cma_" + secrets.token_urlsafe(32), "cmr_" + secrets.token_urlsafe(32)
        now = int(self.clock())
        grant.update(access=digest(access), access_expires=now + ACCESS_SECONDS,
                     refresh=digest(refresh), refresh_expires=now + REFRESH_SECONDS)
        state["grants"][grant_id] = grant
        return {"access_token": access, "token_type": "Bearer", "expires_in": ACCESS_SECONDS, "refresh_token": refresh}

    def token(self, group, form):
        self.limit("token")
        kind = form.get("grant_type")
        if kind == "authorization_code":
            with self.guard:
                held = self.codes.pop(form.get("code") or "", None)
            if not held or held["expires"] < self.clock() or held["group"] != group["id"]:
                raise OAuthError("invalid_grant", "the code is wrong or has expired")
            challenge = base64.urlsafe_b64encode(hashlib.sha256((form.get("code_verifier") or "").encode()).digest()).rstrip(b"=").decode()
            if held["client_id"] != form.get("client_id") or not hmac.compare_digest(challenge, held["code_challenge"]):
                raise OAuthError("invalid_grant", "the code does not belong to this client")
            if form.get("redirect_uri") and form["redirect_uri"] != held["redirect_uri"]:
                raise OAuthError("invalid_grant", "the redirect address is not the one the code was made for")
            made = self.app.engine.create_key(held["group"], f"{held['client_name']} ({secrets.token_hex(2)})")
            grant = {"client_id": held["client_id"], "client_name": held["client_name"], "group": held["group"],
                     "key_id": made["id"], "key": made["key"], "made": int(self.clock())}
            return self._change(lambda state: self._issue(state, secrets.token_hex(8), grant))
        if kind == "refresh_token":
            wanted = digest(form.get("refresh_token") or "")

            def rotate(state):
                for grant_id, grant in state["grants"].items():
                    if (hmac.compare_digest(grant["refresh"], wanted) and grant["client_id"] == form.get("client_id")
                            and grant["group"] == group["id"]):
                        if grant["refresh_expires"] < self.clock():
                            break
                        return self._issue(state, grant_id, grant)
                raise OAuthError("invalid_grant", "the refresh token is wrong or has expired")

            return self._change(rotate)
        raise OAuthError("unsupported_grant_type", "grant_type is authorization_code or refresh_token")

    def revoke(self, group, token):
        """Ends the grant a token belongs to and takes its key away."""
        wanted = digest(token or "")

        def drop(state):
            for grant_id, grant in list(state["grants"].items()):
                if wanted in (grant["access"], grant["refresh"]) and grant["group"] == group["id"]:
                    return state["grants"].pop(grant_id)
            return None

        grant = self._change(drop)
        if grant:
            self._revoke_key(grant)

    def _revoke_key(self, grant):
        try:
            self.app.engine.revoke_key(grant["group"], grant["key_id"])
        except Exception:
            return

    def key_for(self, group, token):
        """The key an access token stands for, or None. A token opens the
        group it was approved for and no other."""
        wanted = digest(token)
        for grant in self._state()["grants"].values():
            if hmac.compare_digest(grant["access"], wanted) and grant["access_expires"] > self.clock():
                return grant["key"] if grant["group"] == group["id"] else None
        return None

    def publish(self, group_id, on):
        """Switches a group's public address on or off. Off ends every
        sign-in that was approved for it, and takes their keys away."""
        def change(state):
            listed = [g for g in state["published"] if g != group_id]
            state["published"] = listed + [group_id] if on else listed
            if on:
                return []
            gone = [state["grants"].pop(g) for g, grant in list(state["grants"].items()) if grant["group"] == group_id]
            state["clients"] = {c: v for c, v in state["clients"].items() if v.get("group") != group_id}
            return gone

        for grant in self._change(change):
            self._revoke_key(grant)

    def is_published(self, group_id):
        return group_id in (self._state().get("published") or [])

    def forget_dead(self, token):
        """Called when the engine refused a grant's key: it was revoked from
        the Keys list, so the grant goes too."""
        wanted = digest(token)
        self._change(lambda state: [state["grants"].pop(g) for g, grant in list(state["grants"].items()) if grant["access"] == wanted])
