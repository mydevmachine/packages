"""What this service remembers on its own, in one file only it can read."""
import copy
import json
import os
import threading


class Store:
    def __init__(self, path):
        self.path = path
        self.lock = threading.RLock()
        self.data = {"engine": {}, "connections": {}, "groups": {}, "sessions": {}, "oauth": {"clients": {}, "grants": {}}}
        if os.path.exists(path):
            with open(path, encoding="utf-8") as handle:
                self.data.update(json.load(handle))

    def read(self):
        with self.lock:
            return copy.deepcopy(self.data)

    def change(self, mutate):
        with self.lock:
            result = mutate(self.data)
            self._write()
            return result

    def _write(self):
        folder = os.path.dirname(self.path)
        if folder:
            os.makedirs(folder, mode=0o700, exist_ok=True)
        scratch = self.path + ".new"
        handle = os.open(scratch, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            json.dump(self.data, out, indent=1, sort_keys=True)
        os.replace(scratch, self.path)


class MemoryStore(Store):
    def __init__(self):
        self.path = ""
        self.lock = threading.RLock()
        self.data = {"engine": {}, "connections": {}, "groups": {}, "sessions": {}, "oauth": {"clients": {}, "grants": {}}}

    def _write(self):
        return None
