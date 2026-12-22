import os
import secrets
import sys
import threading
import time

from .catalog import Catalog
from .comind import ComindEngine
from .registry import Registry
from .oauth import OAuth
from .server import serve, serve_public
from .service import Connectors
from .store import Store


def engine_account(store):
    def account():
        def make(data):
            if not data["engine"].get("password"):
                data["engine"] = {"email": "connectors@devmachine.invalid", "password": secrets.token_urlsafe(32)}
            return data["engine"]["email"], data["engine"]["password"]

        return store.change(make)

    return account


def keep_fresh(registry):
    """Fetches the registry when the copy here is older than a day, at start
    and then daily. A machine that is offline keeps what it has."""
    while True:
        if registry.stale():
            status = registry.refresh()
            if status["problem"]:
                print(f"connectors: the registry was not refreshed: {status['problem']}", flush=True)
        time.sleep(3600)


def main():
    env = os.environ
    host, _, port = env.get("CONNECTORS_LISTEN", "127.0.0.1:7480").rpartition(":")
    if host not in ("127.0.0.1", "localhost", "::1"):
        print("connectors: CONNECTORS_LISTEN must be a loopback address", file=sys.stderr)
        return 2
    store = Store(os.path.join(env.get("CONNECTORS_STATE", "."), "state.json"))
    engine = ComindEngine(env.get("CONNECTORS_ENGINE_URL", "http://127.0.0.1:7481"), engine_account(store))
    here = os.path.dirname(os.path.abspath(__file__))
    catalog = Catalog(env.get("CONNECTORS_CATALOG", os.path.join(here, "..", "catalog")))
    base_url = env.get("CONNECTORS_BASE_URL") or f"http://{host}:{port}"
    registry = None
    if env.get("CONNECTORS_REGISTRY", "on") != "off":
        registry = Registry(os.path.join(env.get("CONNECTORS_STATE", "."), "registry.json"), list(catalog.entries.values()))
        threading.Thread(target=keep_fresh, args=(registry,), daemon=True).start()
    app = Connectors(engine, catalog, store, base_url, registry=registry)
    public_url = env.get("CONNECTORS_PUBLIC_URL", "").rstrip("/")
    if public_url:
        if not public_url.startswith("https://"):
            print("connectors: CONNECTORS_PUBLIC_URL must start with https://", file=sys.stderr)
            return 2
        public_host, _, public_port = env.get("CONNECTORS_PUBLIC_LISTEN", "127.0.0.1:7482").rpartition(":")
        if public_host not in ("127.0.0.1", "localhost", "::1"):
            print("connectors: CONNECTORS_PUBLIC_LISTEN must be a loopback address", file=sys.stderr)
            return 2
        app.public_url = public_url
        app.oauth = OAuth(app, public_url)
        public = serve_public(app, app.oauth, public_host, int(public_port))
        threading.Thread(target=public.serve_forever, daemon=True).start()
        print(f"connectors: the public door listens on {public_host}:{public_port}, published as {public_url}", flush=True)
    server = serve(app, env.get("CONNECTORS_ADMIN_TOKEN", ""), host, int(port))
    print(f"connectors: listening on {host}:{port}, published as {base_url}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
