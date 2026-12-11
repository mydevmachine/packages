import os
import secrets
import sys

from .catalog import Catalog
from .comind import ComindEngine
from .server import serve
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
    app = Connectors(engine, catalog, store, base_url)
    server = serve(app, env.get("CONNECTORS_ADMIN_TOKEN", ""), host, int(port))
    print(f"connectors: listening on {host}:{port}, published as {base_url}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
