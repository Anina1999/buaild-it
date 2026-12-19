"""Stage 4 "Upgrades": a document exported by the repository's stage-3 service, driven in its
own process, is imported here (plan U5)."""
from __future__ import annotations

import json
import pathlib
import subprocess
import sys
import tempfile
import unittest

from app.service import App, canon, digest
from tests.helpers import FEED, OPS, SCANNER, Client, fleet

STAGE3 = pathlib.Path(__file__).resolve().parents[2] / "stage-3"
TOKENS = {"feed": FEED, "scanner": SCANNER, "ops": OPS, "team:t1": "team-t1", "team:t2": "team-t2"}

DRIVER = r'''
import json, sys, tempfile
from app.service import App
reset, requests = json.loads(sys.stdin.read())
folder = tempfile.mkdtemp()
app = App(folder)
def send(method, target, token=None, body=None, key=None):
    headers = {}
    if token: headers["Authorization"] = ["Bearer " + token]
    if key: headers["Idempotency-Key"] = [key]
    raw = b"" if body is None else json.dumps(body).encode()
    status, text, _ = app.handle(method, target, lambda n: headers.get(n, []), raw)
    return status, text
assert send("POST", "/_test/reset", body=reset)[0] == 204
sent = [send("POST", path, token, body, key) for path, token, body, key in requests]
reads = {target: send("GET", target, token)[1] for target, token in [
    ("/exposures?limit=500", "ops-t"), ("/summary", "ops-t"), ("/deployments/d1", "ops-t"),
    ("/deployments/d2", "ops-t"), ("/advisories/A1", "ops-t"), ("/advisories/A2", "ops-t")]}
print(json.dumps({"sent": sent, "reads": reads, "document": send("GET", "/_test/export")[1]}))
'''


def requests() -> list:
    """A stage-3 quarter's worth of requests, ending in refusals at a higher and a lower
    day (the floor is the highest day accepted, S3-U4(f))."""
    sent = []

    def post(path, token, body):
        sent.append((path, token, body, f"s3-{len(sent)}"))

    for v in ("1.0.0", "1.1.0", "1.2.0"):
        post("/releases", FEED, {"ecosystem": "wren", "package": "libz", "version": v, "day": 0})
    post("/releases", FEED, {"ecosystem": "wren", "package": "api", "version": "1.0.0", "day": 0,
                             "requires": [{"package": "libz", "range": {"introduced": None, "fixed": None}}]})
    post("/releases", FEED, {"package": "plainy", "version": "1.0.0", "day": 0})
    post("/advisories", FEED, {"advisory_id": "A1", "ecosystem": "wren", "package": "libz",
                               "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 80,
                               "likelihood": 5, "day": 1})
    post("/advisories", FEED, {"advisory_id": "A2", "package": "plainy",
                               "ranges": [{"introduced": None, "fixed": None}], "severity": 20,
                               "likelihood": 5, "day": 1})
    post("/deployments/d1/scans", SCANNER, {"day": 2, "packages": [
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
        {"ecosystem": "wren", "package": "api", "version": "1.0.0"},
        {"package": "plainy", "version": "1.0.0"}]})
    post("/deployments/d2/scans", SCANNER, {"day": 3, "packages": [
        {"ecosystem": "wren", "package": "libz", "version": "1.0.0+b7"}]})
    post("/advisories/A1/exploited", FEED, {"day": 4})
    post("/freezes", "team-t1", {"deployment_id": "d1", "from": 4, "until": 5, "day": 4})
    post("/plans", OPS, {"day": 7, "slots": 2})
    post("/releases", FEED, {"package": "plainy", "version": "9.9.9", "day": 9})
    post("/deployments/d1/scans", SCANNER, {"day": 12, "packages": [
        {"package": "nothing", "version": "1.0.0"}]})          # refused: unknown release
    post("/releases", FEED, {"package": "plainy", "version": "2.0.0", "day": 8})   # stale
    return sent


@unittest.skipUnless((STAGE3 / "app" / "service.py").exists(), "the repository's stage-3 service")
class StageThreeTakeover(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        given = json.dumps([fleet(3), requests()])
        done = subprocess.run([sys.executable, "-c", DRIVER], cwd=STAGE3, input=given,
                              capture_output=True, text=True, timeout=120, check=True)
        cls.played = json.loads(done.stdout)

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory(prefix="exposure-test-")
        self.app = App(self.folder.name)
        self.client = Client(self.app)

    def tearDown(self):
        self.app.log.close()
        self.folder.cleanup()

    def imported(self) -> Client:
        got = self.client.send("POST", "/_test/import", raw=self.played["document"].encode())
        self.assertEqual(got.status, 204, got.text)
        return self.client

    def test_reads_continue_and_repeats_answer_as_stage_three_did(self):
        c = self.imported()
        reads = self.played["reads"]
        for target, text in reads.items():
            got = c.send("GET", target, OPS).json
            want = json.loads(text)
            if target.startswith("/exposures"):
                for row in got["exposures"]:
                    self.assertIsNone(row.pop("accepted_until"))
            if target.startswith("/advisories"):
                self.assertEqual((got["advisory"].pop("amended_day"),
                                  got["advisory"].pop("withdrawn_day")), (None, None))
            self.assertEqual(got, want, target)
        for (path, token, body, key), (status, text) in zip(requests(), self.played["sent"]):
            again = c.post(path, token, body, key=key)
            self.assertEqual((again.status, again.text), (status, text), path)

    def test_the_floor_is_the_highest_day_the_document_records(self):
        c = self.imported()
        self.assertEqual(c.get("/summary", OPS).json["day"], 9)
        self.assertEqual(c.get("/summary", OPS, as_of=8).status, 422)
        self.assertEqual(c.get("/summary", OPS, as_of=9).status, 200)
        self.assertEqual(c.get("/exposures", OPS, as_of=9, known=9).status, 200)
        late = c.post("/deployments/d2/scans", SCANNER, {"day": 8, "packages": []})
        self.assertEqual((late.status, late.json["error"]["code"]), (409, "stale_time"))
        self.assertEqual(c.post("/deployments/d2/scans", SCANNER, {"day": 9, "packages": []}).status, 200)
        self.assertEqual(c.post("/releases", FEED, {"package": "plainy", "version": "3.0.0",
                                                    "day": 20}).status, 201)
        self.assertEqual(c.post("/deployments/d3/scans", SCANNER, {"day": 9, "packages": []}).status, 200)
        self.assertEqual(c.post("/deployments/d3/scans", SCANNER, {"day": 8, "packages": []}).status, 409)
        self.assertEqual(c.get("/exposures", OPS, as_of=9, known=8).status, 422)
        # the stage-4 requests work on the imported state, and its own export keeps the floor
        self.assertEqual(c.post("/advisories/A2/amendments", FEED, {"day": 20, "severity": 95}).status, 200)
        self.assertEqual(c.post("/acceptances", OPS, {"deployment_id": "d1", "advisory_id": "A2",
                                                      "until": 30, "day": 20}).status, 201)
        mine = c.send("GET", "/_test/export").text
        self.assertEqual(json.loads(mine)["floor"], 9)
        with tempfile.TemporaryDirectory() as other:
            again = App(other)
            try:
                d = Client(again)
                self.assertEqual(d.send("POST", "/_test/import", raw=mine.encode()).status, 204)
                self.assertEqual(d.get("/summary", OPS, as_of=8).status, 422)
                self.assertEqual(d.send("GET", "/_test/export").text, mine)
            finally:
                again.log.close()
        self.app.log.close()
        self.app = App(self.folder.name)                     # and across a restart
        self.assertEqual(Client(self.app).get("/summary", OPS, as_of=8).status, 422)

    def test_a_stage_three_document_altered_under_a_new_digest_is_refused(self):
        document = json.loads(self.played["document"])
        before = self.client.send("GET", "/_test/export").text
        texts = list(document["records"])
        for at, record in enumerate(map(json.loads, texts)):
            if record["status"] == 201 and "advisory" in record["response"]:
                record["response"] = record["response"].replace('"severity":80', '"severity":81')
                texts[at] = canon(record)
                break
        changed = dict(document, records=texts,
                       digest=digest(canon(document["base"]), texts, document["floor"]))
        got = self.client.send("POST", "/_test/import", raw=json.dumps(changed).encode())
        self.assertEqual((got.status, got.json["error"]["code"]), (422, "validation_failed"))
        self.assertEqual(self.client.send("GET", "/_test/export").text, before)
        for broken in (dict(document, digest="0" * 64), dict(document, format="exposure-state/9"),
                       dict(document, floor=5), {k: v for k, v in document.items() if k != "digest"}):
            got = self.client.send("POST", "/_test/import", raw=json.dumps(broken).encode())
            self.assertEqual(got.status, 422, broken.get("format"))
        self.assertEqual(self.client.send("GET", "/_test/export").text, before)


if __name__ == "__main__":
    unittest.main()
