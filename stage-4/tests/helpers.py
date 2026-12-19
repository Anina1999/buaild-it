"""A service in a temporary directory and a client that calls it without sockets."""
from __future__ import annotations

import itertools
import json
import tempfile
import unittest
from urllib.parse import urlencode

from app.service import App

FEED, SCANNER, OPS = "feed-t", "scanner-t", "ops-t"
KEYS = itertools.count(1)


def fleet(deployments: int = 3, teams: int = 2) -> dict:
    """A reset body like the shipped checks' small fleet: d1 windows [0], d2 [0, 3],
    d3 every day; criticality 3, 5, 1; t1 owns odd deployments, t2 even ones."""
    windows = ([0], [0, 3], [0, 1, 2, 3, 4, 5, 6])
    team_ids = [f"t{i + 1}" for i in range(teams)]
    return {"teams": [{"team_id": t, "token": f"team-{t}"} for t in team_ids],
            "deployments": [{"deployment_id": f"d{i + 1}", "team_id": team_ids[i % teams],
                             "criticality": (3, 5, 1)[i % 3], "windows": list(windows[i % 3])}
                            for i in range(deployments)],
            "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}


class Response:  # pylint: disable=too-few-public-methods
    """A status and a body."""

    def __init__(self, status: int, text: str):
        self.status, self.text = status, text
        self.json = json.loads(text) if text else None

    @property
    def code(self) -> str | None:
        """The error code, if this is an error."""
        return (self.json or {}).get("error", {}).get("code")


class Client:
    """Requests to an `App`."""

    def __init__(self, app: App):
        self.app = app

    def send(self, method: str, target: str, token: str | None = None, body=None,
             key: str | None = None, raw: bytes | None = None, headers: dict | None = None
             ) -> Response:  # pylint: disable=too-many-arguments,too-many-positional-arguments
        """One request; `key` "auto" takes a fresh idempotency key."""
        given = {name: [value] for name, value in (headers or {}).items()}
        if token is not None:
            given["Authorization"] = [f"Bearer {token}"]
        if key is not None:
            given["Idempotency-Key"] = [f"k{next(KEYS)}" if key == "auto" else key]
        data = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
        status, text, _ = self.app.handle(method, target, lambda n: given.get(n, []), data)
        return Response(status, text)

    def post(self, path: str, token: str, body, key: str = "auto", **kw) -> Response:
        """POST with a fresh key unless one is given."""
        return self.send("POST", path, token, body, key, **kw)

    def get(self, path: str, token: str, **params) -> Response:
        """GET with query parameters."""
        return self.send("GET", f"{path}?{urlencode(params)}" if params else path, token)


class ServiceCase(unittest.TestCase):
    """A fresh service, reset to the small fleet."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="exposure-test-")
        self.app = App(self.folder.name)
        self.client = Client(self.app)
        self.assertEqual(self.client.send("POST", "/_test/reset", body=fleet()).status, 204)

    def tearDown(self):
        self.app.log.close()
        self.folder.cleanup()

    def restart(self) -> None:
        """A new process's view: a new App over the same directory."""
        self.app.log.close()
        self.app = App(self.folder.name)
        self.client = Client(self.app)

    def ok(self, response: Response, status: int = 200) -> dict:
        """Assert the status; the JSON body."""
        self.assertEqual(response.status, status, response.text)
        return response.json

    def refused(self, response: Response, status: int, code: str) -> None:
        """Assert an error response."""
        self.assertEqual((response.status, response.code), (status, code), response.text)

    def libz(self) -> None:
        """libz 1.0.0, 1.1.0, 1.2.0 released, A1 [1.0.0, 1.2.0) severity 75, d1 runs 1.0.0."""
        c = self.client
        for v in ("1.0.0", "1.1.0", "1.2.0"):
            self.ok(c.post("/releases", FEED, {"package": "libz", "version": v, "day": 0}), 201)
        self.ok(c.post("/advisories", FEED, advisory()), 201)
        self.ok(c.post("/deployments/d1/scans", SCANNER, scan(0, libz="1.0.0")))


def advisory(advisory_id: str = "A1", package: str = "libz", day: int = 0, **changes) -> dict:
    """An advisory body."""
    return {"advisory_id": advisory_id, "package": package,
            "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
            "severity": 75, "likelihood": 100, "day": day, **changes}


def scan(day: int, **running) -> dict:
    """A scan body."""
    return {"day": day, "packages": [{"package": p, "version": v}
                                     for p, v in sorted(running.items())]}
