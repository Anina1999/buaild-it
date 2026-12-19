"""The service in this process, with the methods `world_1.World` calls on its service
(those of `world_1.Http`): requests go to `App.handle` directly, without sockets."""
from __future__ import annotations

import json
import pathlib
import sys
import tempfile
import time
from urllib.parse import urlencode

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app import planner  # noqa: E402  pylint: disable=wrong-import-position
from app.service import App  # noqa: E402  pylint: disable=wrong-import-position


class WorldError(Exception):
    """Raised like `world_1.WorldError`; the lab passes the real class in."""


class InProcess:
    """A fresh service in a temporary data directory, planning with `policy`."""

    def __init__(self, policy=planner.POLICY, error=WorldError, limit: float = 1.0):
        self.folder = tempfile.TemporaryDirectory(prefix="exposure-lab-")
        self.app = App(self.folder.name, policy)
        self.error, self.limit = error, limit
        self.calls, self.slowest = 0, 0.0

    def close(self) -> None:
        """Remove the data directory."""
        self.app.log.close()
        self.folder.cleanup()

    def request(self, method: str, target: str, token: str | None = None,
                body: dict | None = None, key: str | None = None) -> tuple[int, str]:
        """One request; (status, body text)."""
        headers = {}
        if token is not None:
            headers["Authorization"] = [f"Bearer {token}"]
        if key is not None:
            headers["Idempotency-Key"] = [key]
        raw = json.dumps(body).encode() if body is not None else b""
        started = time.monotonic()
        status, text, _ = self.app.handle(method, target, lambda n: headers.get(n, []), raw)
        took = time.monotonic() - started
        self.calls += 1
        self.slowest = max(self.slowest, took)
        return status, text

    def reset(self, body: dict) -> None:
        """POST /_test/reset."""
        status, text = self.request("POST", "/_test/reset", body=body)
        if status != 204:
            raise self.error(f"reset answered {status}: {text[:200]}")

    def get(self, path: str, token: str, **params) -> dict:
        """GET `path` as `token`; the JSON of a 200 response."""
        target = f"{path}?{urlencode(params)}" if params else path
        status, text = self.request("GET", target, token)
        if status != 200:
            raise self.error(f"GET {path} answered {status}: {text[:200]}")
        return json.loads(text)

    def post(self, path: str, token: str, body: dict, key: str) -> tuple[int, dict]:
        """POST `path` as `token` with an idempotency key."""
        status, text = self.request("POST", path, token, body, key)
        return status, json.loads(text)
