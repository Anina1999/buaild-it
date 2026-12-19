"""The log, recovery, and state transfer (spec §2 restart, §12 retries, §13)."""
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from unittest import mock

from app import store
from app.service import App, canon, digest
from app.store import NAME
from tests.helpers import FEED, OPS, SCANNER, Client, ServiceCase, advisory, fleet, scan


def busy(case: ServiceCase) -> list:
    """A short history touching every keyed endpoint; the keyed requests sent, with their
    responses, refusals included."""
    c, sent = case.client, []

    def post(path, token, body):
        key = f"busy-{len(sent)}"
        response = c.post(path, token, body, key=key)
        sent.append((path, token, body, key, response.status, response.text))

    case.libz()
    post("/releases", FEED, {"package": "libq", "version": "2.0.0", "day": 1})
    post("/releases", FEED, {"package": "libq", "version": "2.0.0", "day": 1})        # refused
    # fields in another order than the log keeps them: the answer must not depend on it
    post("/advisories", FEED, advisory("A2", "libq", 1, ranges=[{"fixed": None, "introduced": None}]))
    post("/deployments/d2/scans", SCANNER, scan(1, libz="1.1.0", libq="2.0.0"))
    post("/advisories/A1/exploited", FEED, {"day": 2})
    post("/deployments/d3/changes", OPS, {"day": 2, "windows": [2, 5]})
    post("/tokens", OPS, {"role": "scanner", "token": "scanner-2", "day": 2})
    post("/tokens", OPS, {"team_id": "t2", "token": "t2-2", "day": 2})
    post("/plans", OPS, {"day": 2, "slots": 3})
    post("/plans", OPS, {"day": 1, "slots": 3})                                       # stale
    post("/plans", OPS, {"day": 2, "slots": 3})                                       # planned
    return sent


def reads(case: ServiceCase) -> dict:
    """Everything a caller can read."""
    c = case.client
    found = {"summary": c.get("/summary", OPS).text, "exposures": c.get("/exposures", OPS, limit=500).text}
    for d in ("d1", "d2", "d3"):
        found[d] = c.get(f"/deployments/{d}", OPS).text
    for a in ("A1", "A2"):
        found[a] = c.get(f"/advisories/{a}", OPS).text
    return found


class Restart(ServiceCase):
    def test_everything_sent_stays_true(self):
        sent = busy(self)
        before, exported = reads(self), self.client.send("GET", "/_test/export").text
        self.restart()
        self.assertEqual(reads(self), before)
        self.assertEqual(self.client.send("GET", "/_test/export").text, exported)
        tokens = {FEED: FEED, SCANNER: "scanner-2", OPS: OPS}
        for path, token, body, key, status, text in sent:
            again = self.client.post(path, tokens[token], body, key=key)
            self.assertEqual((again.status, again.text), (status, text), path)
        self.refused(self.client.post("/plans", OPS, {"day": 2, "slots": 3}), 409, "already_planned")
        self.refused(self.client.post("/tokens", OPS, {"role": "feed", "token": SCANNER, "day": 2}),
                     409, "token_taken")
        self.refused(self.client.get("/summary", "nobody-else"), 401, "unauthenticated")
        self.refused(self.client.get("/deployments/d2", "team-t2"), 401, "unauthenticated")

    def test_a_reset_survives(self):
        busy(self)
        self.assertEqual(self.client.send("POST", "/_test/reset", body=fleet(2)).status, 204)
        self.restart()
        self.refused(self.client.get("/deployments/d3", OPS), 404, "not_found")
        self.assertEqual(self.ok(self.client.get("/summary", OPS))["day"], 0)

    def test_a_torn_last_record_is_cut_at_every_byte(self):
        busy(self)
        self.app.log.close()
        path = os.path.join(self.folder.name, NAME)
        with open(path, "rb") as file:
            data = file.read()
        before_last = App(self.folder.name)
        records = before_last.records
        before_last.log.close()
        whole = len(data)
        last = len(records[-1].encode()) + 8
        expected = None
        for cut in range(whole - last, whole):
            with tempfile.TemporaryDirectory() as other:
                with open(os.path.join(other, NAME), "wb") as file:
                    file.write(data[:cut])
                app = App(other)
                try:
                    self.assertEqual(app.records, records[:-1], cut)
                    got = app.export()
                    expected = expected or got
                    self.assertEqual(got, expected)
                    self.assertEqual(os.path.getsize(os.path.join(other, NAME)), whole - last)
                finally:
                    app.log.close()
        self.app = App(self.folder.name)


class GroupCommit(ServiceCase):
    def test_a_burst_of_writes_shares_fsyncs_and_survives_a_restart(self):
        calls, real = [], os.fsync

        def slow(fd):
            calls.append(fd)
            time.sleep(0.02)
            real(fd)

        def write(i):
            barrier.wait()
            response = self.client.post("/releases", FEED, {"package": "burst", "version": f"1.{i}.0",
                                                            "day": 0}, key=f"b{i}")
            answers[i] = (response.status, response.text)

        barrier, answers = threading.Barrier(50), [None] * 50
        with mock.patch.object(store.os, "fsync", slow):
            started = time.monotonic()
            threads = [threading.Thread(target=write, args=(i,)) for i in range(50)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            took = time.monotonic() - started
        self.assertEqual({a[0] for a in answers}, {201})
        self.assertLess(len(calls), 25, "fsyncs were not shared")
        self.assertLess(took, 50 * 0.02)
        self.assertEqual(self.app.log.durable, self.app.log.written)
        self.restart()
        for i in range(50):
            again = self.client.post("/releases", FEED, {"package": "burst", "version": f"1.{i}.0",
                                                         "day": 0}, key=f"b{i}")
            self.assertEqual((again.status, again.text), answers[i])


class Transfer(ServiceCase):
    def test_export_import_behaves_as_the_exporter(self):
        sent = busy(self)
        before, document = reads(self), self.client.send("GET", "/_test/export").text
        with tempfile.TemporaryDirectory() as other:
            target = App(other)
            try:
                client = Client(target)
                self.assertEqual(client.send("POST", "/_test/import", raw=document.encode()).status, 204)
                self.assertEqual(client.send("GET", "/_test/export").text, document)
                self.client, mine = client, self.client
                self.assertEqual(reads(self), before)
                tokens = {FEED: FEED, SCANNER: "scanner-2", OPS: OPS}
                for path, token, body, key, status, text in sent:
                    again = client.post(path, tokens[token], body, key=key)
                    self.assertEqual((again.status, again.text), (status, text), path)
                for c in (client, mine):
                    self.refused(c.post("/releases", FEED, {"package": "x", "version": "1.0.0", "day": 1}),
                                 409, "stale_time")
                    self.refused(c.post("/plans", OPS, {"day": 2, "slots": 0}), 409, "already_planned")
                self.assertEqual(client.post("/plans", OPS, {"day": 3, "slots": 2}, key="next").text,
                                 mine.post("/plans", OPS, {"day": 3, "slots": 2}, key="next").text)
            finally:
                target.log.close()

    def test_documents_it_did_not_produce(self):
        busy(self)
        c = self.client
        document = json.loads(c.send("GET", "/_test/export").text)
        before = c.send("GET", "/_test/export").text
        records = [json.loads(r) for r in document["records"]]      # each is a record's text
        first = {**records[0], "body": {**records[0]["body"], "version": "1.9.9"}}
        changed = dict(document, records=[canon(first), *document["records"][1:]])
        flipped = dict(document, digest="0" * 64)
        unknown = dict(document, records=[*document["records"], canon(
            {**records[-1], "path": "/nothing", "key": "zz"})])
        texts = dict(document, records=records)                    # records, not their text
        broken = dict(document, state={**document["state"], "spans": "x"})
        for raw in (b"{}", b"[]", b"null", json.dumps(flipped).encode(), json.dumps(changed).encode(),
                    json.dumps(unknown).encode(), before.encode()[:-5], b"[" * 100000,
                    json.dumps({**document, "extra": 1}).encode(),
                    json.dumps({**document, "format": "x"}).encode(), json.dumps(texts).encode(),
                    json.dumps(broken).encode(), json.dumps({**document, "state": []}).encode()):
            self.refused(c.send("POST", "/_test/import", raw=raw), 422, "validation_failed")
            self.assertEqual(c.send("GET", "/_test/export").text, before)
        self.restart()
        self.assertEqual(self.client.send("GET", "/_test/export").text, before)

    def test_a_document_written_out_again_still_imports(self):
        """A /4 document's state is read with its text as written; one parsed and written
        out again (other spacing) imports the same."""
        busy(self)
        c = self.client
        before = c.send("GET", "/_test/export").text
        again = json.dumps(json.loads(before), indent=1)
        self.assertNotEqual(again, before)
        self.assertEqual(c.send("POST", "/_test/import", raw=again.encode()).status, 204)
        self.assertEqual(c.send("GET", "/_test/export").text, before)

    def test_this_services_own_format_is_checked_by_its_digest_not_authenticated(self):
        """A document in this service's own format is replayed on trust once its digest
        matches: its records are not answered again. A digest is a checksum, not a
        signature, so a changed record under a digest recomputed over it is accepted (plan
        D11's one weakening, lab/RESULTS.md); the same change under the old digest is not."""
        busy(self)
        c = self.client
        own = json.loads(c.send("GET", "/_test/export").text)
        before = c.send("GET", "/_test/export").text
        records = [json.loads(r) for r in own["records"]]
        at = next(i for i, r in enumerate(records) if '"version":"' in r["response"])
        records[at]["response"] = records[at]["response"].replace('"version":"', '"version":"9', 1)
        texts = [*own["records"][:at], canon(records[at]), *own["records"][at + 1:]]
        stale = dict(own, records=texts)
        self.refused(c.send("POST", "/_test/import", raw=json.dumps(stale).encode()), 422,
                     "validation_failed")
        self.assertEqual(c.send("GET", "/_test/export").text, before)
        recomputed = dict(stale, digest=digest(canon(own["base"]), texts, own["floor"],
                                               canon(own["state"])))
        self.assertEqual(c.send("POST", "/_test/import", raw=json.dumps(recomputed).encode()).status, 204)
        self.assertIn(texts[at], json.loads(c.send("GET", "/_test/export").text)["records"])
        # without its state, under a digest over the rest, it is replayed on trust: the same
        stateless = {k: v for k, v in own.items() if k != "state"}
        stateless["digest"] = digest(canon(own["base"]), own["records"], own["floor"])
        self.assertEqual(c.send("POST", "/_test/import", raw=json.dumps(stateless).encode()).status, 204)
        # a state that is not the one its records made is refused, even under a new digest
        other = json.loads(json.dumps(own["state"]))
        other["n"] += 1
        forged = dict(own, state=other, digest=digest(canon(own["base"]), own["records"],
                                                      own["floor"], canon(other)))
        self.refused(c.send("POST", "/_test/import", raw=json.dumps(forged).encode()), 422,
                     "validation_failed")

    def test_a_recomputed_digest_does_not_pass_a_changed_record_of_an_earlier_stage(self):
        """An earlier stage's document is replayed and every answer compared, so a changed
        answer is refused even when the digest is recomputed (unlike this service's own
        format, above)."""
        busy(self)
        c = self.client
        own = json.loads(c.send("GET", "/_test/export").text)
        before = c.send("GET", "/_test/export").text
        records = [json.loads(r) for r in own["records"]]
        changed = next(r for r in records if '"version":"' in r["response"])
        changed["response"] = changed["response"].replace('"version":"', '"version":"9', 1)
        document = {"format": "exposure-state/2", "base": own["base"], "records": records}
        document["digest"] = digest(canon(document["base"]), [canon(r) for r in records])
        self.refused(c.send("POST", "/_test/import", raw=json.dumps(document).encode()), 422,
                     "validation_failed")
        self.assertEqual(c.send("GET", "/_test/export").text, before)

    def test_empty_import_and_before_any_reset(self):
        with tempfile.TemporaryDirectory() as other:
            fresh = App(other)
            try:
                document = Client(fresh).send("GET", "/_test/export").text
                self.assertEqual(json.loads(document)["base"], None)
                self.assertEqual(self.client.send("POST", "/_test/import", raw=document.encode()).status, 204)
                self.refused(self.client.get("/summary", OPS), 401, "unauthenticated")
            finally:
                fresh.log.close()


class Directory(unittest.TestCase):
    def test_the_data_directory_is_made(self):
        root = tempfile.mkdtemp()
        try:
            app = App(os.path.join(root, "a", "b"))
            app.log.close()
            self.assertTrue(os.path.isfile(os.path.join(root, "a", "b", NAME)))
        finally:
            shutil.rmtree(root)


if __name__ == "__main__":
    unittest.main()
