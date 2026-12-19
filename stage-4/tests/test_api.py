"""The API end to end without sockets: callers, check order, every endpoint (spec §4–§12)."""
import unittest

from tests.helpers import FEED, OPS, SCANNER, ServiceCase, advisory, fleet, scan

T1, T2 = "team-t1", "team-t2"
KEYED = (("/releases", FEED, {"package": "libz", "version": "9.0.0", "day": 0}),
         ("/advisories", FEED, advisory("A9")),
         ("/advisories/A1/exploited", FEED, {"day": 0}),
         ("/deployments/d1/scans", SCANNER, scan(0)),
         ("/deployments/d1/changes", OPS, {"day": 0, "criticality": 2}),
         ("/tokens", OPS, {"team_id": "t1", "token": "new-t1", "day": 0}),
         ("/plans", OPS, {"day": 0, "slots": 1}))


class Callers(ServiceCase):
    def test_health_and_unknown_paths(self):
        self.ok(self.client.send("GET", "/health"))
        self.refused(self.client.get("/nothing", OPS), 404, "not_found")
        self.refused(self.client.get("/tokens/", OPS), 404, "not_found")
        self.assertEqual(self.client.send("DELETE", "/summary", OPS).status, 405)

    def test_tokens_are_needed(self):
        c = self.client
        self.refused(c.send("GET", "/summary"), 401, "unauthenticated")
        self.refused(c.get("/summary", "nobody"), 401, "unauthenticated")
        self.refused(c.send("GET", "/summary", headers={"Authorization": f"Basic {OPS}"}),
                     401, "unauthenticated")
        self.refused(c.send("GET", "/summary", headers={"Authorization": "Bearer"}),
                     401, "unauthenticated")

    def test_who_may_call_what(self):
        self.libz()
        c = self.client
        reads = {"/summary": (OPS,), "/advisories/A1": (OPS,), "/exposures": (OPS, T1, T2),
                 "/deployments/d1": (OPS, T1)}
        for path, allowed in reads.items():
            for token in (FEED, SCANNER, OPS, T1, T2):
                got = c.get(path, token)
                if token in allowed:
                    self.assertEqual(got.status, 200, (path, token, got.text))
                elif path == "/deployments/d1" and token == T2:
                    self.refused(got, 404, "not_found")      # spec §5: not 403
                else:
                    self.refused(got, 403, "forbidden")
        allowed = {"/releases": FEED, "/advisories": FEED, "/advisories/A1/exploited": FEED,
                   "/deployments/d1/scans": SCANNER, "/deployments/d1/changes": OPS,
                   "/tokens": OPS, "/plans": OPS}
        for path, _, body in KEYED:
            for token in (FEED, SCANNER, OPS, T1):
                if token != allowed[path]:
                    self.refused(c.post(path, token, body), 403, "forbidden")

    def test_a_team_sees_only_its_own(self):
        self.libz()
        c = self.client
        self.ok(c.post("/deployments/d2/scans", SCANNER, scan(0, libz="1.1.0")))
        self.assertEqual([e["deployment_id"] for e in self.ok(c.get("/exposures", T1))["exposures"]], ["d1"])
        self.assertEqual([e["deployment_id"] for e in self.ok(c.get("/exposures", T2))["exposures"]], ["d2"])
        self.assertEqual(len(self.ok(c.get("/exposures", OPS))["exposures"]), 2)
        self.refused(c.get("/exposures", T2, deployment_id="d1"), 404, "not_found")
        self.refused(c.get("/exposures", OPS, deployment_id="d9"), 404, "not_found")
        self.assertEqual(len(self.ok(c.get("/exposures", T1, deployment_id="d1"))["exposures"]), 1)


class CheckOrder(ServiceCase):
    """Spec §4: token, caller, path ids, body, repeated key, stale_time, state."""

    def test_each_step_before_the_next(self):
        c = self.client
        self.libz()
        bad_body = {"day": 0, "packages": "x"}
        self.refused(c.post("/deployments/d9/scans", "nobody", bad_body), 401, "unauthenticated")
        self.refused(c.post("/deployments/d9/scans", FEED, bad_body), 403, "forbidden")
        self.refused(c.post("/deployments/d9/scans", SCANNER, bad_body), 404, "not_found")
        self.refused(c.post("/deployments/d1/scans", SCANNER, bad_body), 422, "validation_failed")
        self.refused(c.post("/deployments/d1/scans", SCANNER, bad_body, key=None), 422, "validation_failed")
        self.refused(c.post("/deployments/d1/scans", SCANNER, scan(0), key=None), 422, "validation_failed")
        self.refused(c.post("/deployments/d1/scans", SCANNER, scan(0), key=""), 422, "validation_failed")
        self.refused(c.post("/deployments/d1/scans", SCANNER, scan(0), key="x" * 201), 422, "validation_failed")
        self.ok(c.post("/deployments/d1/scans", SCANNER, scan(0), key="x" * 200))
        self.ok(c.post("/deployments/d2/scans", SCANNER, scan(20), key="k-twenty"))
        # a repeated key is recognised before stale_time
        self.refused(c.post("/deployments/d1/scans", SCANNER, scan(1), key="k-twenty"), 409,
                     "idempotency_key_reuse")
        self.ok(c.post("/deployments/d2/scans", SCANNER, scan(20), key="k-twenty"))
        # stale_time (a scan more than 14 days back, stage 4) before the state the request
        # needs (an unreleased version)
        self.refused(c.post("/deployments/d1/scans", SCANNER, scan(5, libz="7.7.7")), 409, "stale_time")
        self.refused(c.post("/deployments/d1/scans", SCANNER, scan(6, libz="7.7.7")), 409, "unknown_release")

    def test_every_keyed_post_needs_a_key(self):
        self.libz()
        for path, token, body in KEYED:
            self.refused(self.client.post(path, token, body, key=None), 422, "validation_failed")

    def test_bodies_with_unnamed_fields(self):
        self.libz()
        c = self.client
        for path, token, body in KEYED:
            self.refused(c.post(path, token, {**body, "extra": 1}), 422, "validation_failed")
            self.refused(c.post(path, token, None, raw=b"{"), 422, "validation_failed")
            self.refused(c.post(path, token, None, raw=b"[" * 50000), 422, "validation_failed")
            self.refused(c.post(path, token, []), 422, "validation_failed")
        self.refused(c.post("/advisories", FEED, advisory("A8", ranges=[{"introduced": None, "fixed": None, "x": 1}])),
                     422, "validation_failed")
        self.refused(c.post("/deployments/d1/scans", SCANNER,
                            {"day": 1, "packages": [{"package": "libz", "version": "1.0.0", "x": 1}]}),
                     422, "validation_failed")


class Days(ServiceCase):
    def test_highest_day_rises_only_with_success(self):
        c = self.client
        self.libz()
        self.refused(c.post("/releases", FEED, {"package": "libz", "version": "1.0.0", "day": 9}),
                     409, "already_released")
        self.ok(c.post("/releases", FEED, {"package": "libz", "version": "1.3.0", "day": 2}), 201)
        self.assertEqual(self.ok(c.get("/summary", OPS))["day"], 2)
        self.refused(c.post("/releases", FEED, {"package": "libz", "version": "1.4.0", "day": 1}),
                     409, "stale_time")
        self.ok(c.post("/releases", FEED, {"package": "libz", "version": "1.4.0", "day": 2}), 201)


class Endpoints(ServiceCase):
    def test_release(self):
        c = self.client
        got = self.ok(c.post("/releases", FEED, {"package": "libz", "version": "1.2.0", "day": 0}), 201)
        self.assertEqual(got, {"release": {"ecosystem": "plain", "package": "libz", "version": "1.2.0",
                                           "day": 0, "requires": []}})
        self.refused(c.post("/releases", FEED, {"package": "libz", "version": "1.2.0", "day": 0}),
                     409, "already_released")
        self.refused(c.post("/releases", FEED, {"package": "libz", "version": "1.02.0", "day": 0}),
                     422, "validation_failed")

    def test_advisory(self):
        c = self.client
        got = self.ok(c.post("/advisories", FEED, advisory(package="nothing-yet")), 201)["advisory"]
        self.assertEqual(got, {"advisory_id": "A1", "ecosystem": "plain", "package": "nothing-yet",
                               "ranges": [{"introduced": "1.0.0", "fixed": "1.2.0"}],
                               "severity": 75, "likelihood": 100, "published_day": 0,
                               "exploited_day": None, "amended_day": None, "withdrawn_day": None})
        self.refused(c.post("/advisories", FEED, advisory()), 409, "already_exists")
        self.assertEqual(self.ok(c.get("/advisories/A1", OPS))["advisory"], got)
        self.refused(c.get("/advisories/A2", OPS), 404, "not_found")
        for change in ({"severity": 101}, {"severity": -1}, {"likelihood": 1001}, {"ranges": []},
                       {"severity": 50.0}, {"advisory_id": "a/b"}, {"package": "Libz"}):
            self.refused(c.post("/advisories", FEED, {**advisory("A5"), **change}), 422, "validation_failed")
        flagged = self.ok(c.post("/advisories/A1/exploited", FEED, {"day": 3}))["advisory"]
        self.assertEqual(flagged["exploited_day"], 3)
        self.refused(c.post("/advisories/A1/exploited", FEED, {"day": 4}), 409, "already_exploited")
        self.refused(c.post("/advisories/A2/exploited", FEED, {"day": 4}), 404, "not_found")

    def test_scan_and_deployment(self):
        c = self.client
        self.assertEqual(self.ok(c.get("/deployments/d1", OPS))["deployment"],
                         {"deployment_id": "d1", "team_id": "t1", "criticality": 3, "windows": [0],
                          "packages": [], "last_scan_day": None})
        for name, v in (("libz", "1.0.0"), ("abc", "2.0.0")):
            self.ok(c.post("/releases", FEED, {"package": name, "version": v, "day": 0}), 201)
        got = self.ok(c.post("/deployments/d1/scans", SCANNER, scan(1, libz="1.0.0", abc="2.0.0")))
        self.assertEqual(got["deployment"]["packages"],
                         [{"ecosystem": "plain", "package": "abc", "version": "2.0.0"},
                          {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}])
        self.assertEqual(got["deployment"]["last_scan_day"], 1)
        self.refused(c.post("/deployments/d1/scans", SCANNER, scan(1, libz="1.0.1")), 409, "unknown_release")
        self.refused(c.post("/deployments/d1/scans", SCANNER, scan(1, other="1.0.0")), 409, "unknown_release")
        empty = self.ok(c.post("/deployments/d1/scans", SCANNER, scan(2)))["deployment"]
        self.assertEqual((empty["packages"], empty["last_scan_day"]), ([], 2))

    def test_change(self):
        c = self.client
        got = self.ok(c.post("/deployments/d1/changes", OPS, {"day": 2, "windows": [4, 1]}))["deployment"]
        self.assertEqual((got["criticality"], got["windows"]), (3, [4, 1]))
        self.refused(c.post("/deployments/d1/changes", OPS, {"day": 2}), 422, "validation_failed")
        self.refused(c.post("/deployments/d7/changes", OPS, {"day": 2, "criticality": 1}), 404, "not_found")

    def test_new_tokens(self):
        c = self.client
        self.assertEqual(self.ok(c.post("/tokens", OPS, {"role": "feed", "token": "feed-2", "day": 0})),
                         {"token": {"role": "feed", "day": 0}})
        self.refused(c.get("/summary", FEED), 401, "unauthenticated")
        self.ok(c.post("/releases", "feed-2", {"package": "libz", "version": "1.0.0", "day": 0}), 201)
        self.assertEqual(self.ok(c.post("/tokens", OPS, {"team_id": "t1", "token": "t1-new", "day": 1})),
                         {"token": {"team_id": "t1", "day": 1}})
        self.refused(c.get("/deployments/d1", T1), 401, "unauthenticated")
        self.ok(c.get("/deployments/d1", "t1-new"))
        for taken in (FEED, "feed-2", OPS, T2, T1):           # held now or before
            self.refused(c.post("/tokens", OPS, {"role": "scanner", "token": taken, "day": 1}),
                         409, "token_taken")
        self.refused(c.post("/tokens", OPS, {"team_id": "t9", "token": "fresh", "day": 1}), 404, "not_found")
        self.refused(c.post("/tokens", OPS, {"role": "ops", "token": "fresh", "day": 1}), 422, "validation_failed")

    def test_keys_survive_a_new_token(self):
        c = self.client
        body = {"package": "libz", "version": "1.0.0", "day": 0}
        first = c.post("/releases", FEED, body, key="same")
        self.ok(c.post("/tokens", OPS, {"role": "feed", "token": "feed-2", "day": 0}))
        again = c.post("/releases", "feed-2", body, key="same")
        self.assertEqual((again.status, again.text), (first.status, first.text))
        # keys are the caller's: the scanner's "same" is another key
        self.ok(c.post("/deployments/d1/scans", SCANNER, scan(0, libz="1.0.0"), key="same"))


class Retries(ServiceCase):
    def test_same_key_same_body_answers_the_first_response(self):
        c = self.client
        body = {"package": "libz", "version": "1.0.0", "day": 0}
        first = c.post("/releases", FEED, body, key="r1")
        again = c.post("/releases", FEED, body, key="r1")
        self.assertEqual((first.status, first.text), (again.status, again.text))
        self.assertEqual(first.status, 201)
        # a refusal is stored too, and kept although the state has changed since
        refused = c.post("/deployments/d1/scans", SCANNER, scan(0, libz="1.1.0"), key="r2")
        self.refused(refused, 409, "unknown_release")
        self.ok(c.post("/releases", FEED, {"package": "libz", "version": "1.1.0", "day": 0}), 201)
        self.refused(c.post("/deployments/d1/scans", SCANNER, scan(0, libz="1.1.0"), key="r2"),
                     409, "unknown_release")
        self.ok(c.post("/deployments/d1/scans", SCANNER, scan(0, libz="1.1.0"), key="r3"))

    def test_reuse(self):
        c = self.client
        self.ok(c.post("/releases", FEED, {"package": "libz", "version": "1.0.0", "day": 0}, key="u"), 201)
        self.refused(c.post("/releases", FEED, {"package": "libz", "version": "1.0.1", "day": 0}, key="u"),
                     409, "idempotency_key_reuse")
        self.refused(c.post("/advisories", FEED, advisory(), key="u"), 409, "idempotency_key_reuse")
        self.refused(c.get("/advisories/A1", OPS), 404, "not_found")      # nothing changed

    def test_a_repeated_plan_is_not_planned_twice(self):
        self.libz()
        c = self.client
        first = c.post("/plans", OPS, {"day": 0, "slots": 1}, key="p")
        self.assertEqual(c.post("/plans", OPS, {"day": 0, "slots": 1}, key="p").text, first.text)
        self.refused(c.post("/plans", OPS, {"day": 0, "slots": 1}), 409, "already_planned")


class Exposures(ServiceCase):
    def test_lifecycle(self):
        self.libz()
        c = self.client
        rows = self.ok(c.get("/exposures", OPS))
        self.assertEqual(rows, {"has_more": False, "exposures": [{
            "deployment_id": "d1", "advisory_id": "A1", "ecosystem": "plain", "package": "libz",
            "version": "1.0.0", "via": ["libz"],
            "opened_day": 0, "fix_by": 30, "exploited": False, "overdue": False,
        "accepted_until": None}]})
        # a new version inside the same range keeps the exposure and its days
        self.ok(c.post("/deployments/d1/scans", SCANNER, scan(3, libz="1.1.0")))
        row = self.ok(c.get("/exposures", OPS))["exposures"][0]
        self.assertEqual((row["version"], row["opened_day"], row["fix_by"]), ("1.1.0", 0, 30))
        # a change does not move fix_by
        self.ok(c.post("/deployments/d1/changes", OPS, {"day": 4, "criticality": 5}))
        self.assertEqual(self.ok(c.get("/exposures", OPS))["exposures"][0]["fix_by"], 30)
        # closed, then open again: a new exposure
        self.ok(c.post("/deployments/d1/scans", SCANNER, scan(5, libz="1.2.0")))
        self.assertEqual(self.ok(c.get("/exposures", OPS))["exposures"], [])
        self.ok(c.post("/deployments/d1/scans", SCANNER, scan(40, libz="1.0.0")))
        row = self.ok(c.get("/exposures", OPS))["exposures"][0]
        self.assertEqual((row["opened_day"], row["fix_by"], row["overdue"]), (40, 70, False))
        # overdue once the highest accepted day passes fix_by
        self.ok(c.post("/releases", FEED, {"package": "other", "version": "1.0.0", "day": 71}), 201)
        self.assertTrue(self.ok(c.get("/exposures", OPS))["exposures"][0]["overdue"])

    def test_publication_opens_on_running_deployments(self):
        c = self.client
        for v in ("1.0.0", "1.5.0", "2.0.0"):
            self.ok(c.post("/releases", FEED, {"package": "libz", "version": v, "day": 0}), 201)
        self.ok(c.post("/deployments/d1/scans", SCANNER, scan(0, libz="1.0.0")))
        self.ok(c.post("/deployments/d2/scans", SCANNER, scan(0, libz="1.5.0")))
        self.ok(c.post("/deployments/d3/scans", SCANNER, scan(0, libz="2.0.0")))
        self.ok(c.post("/advisories", FEED, advisory(day=6, ranges=[{"introduced": None, "fixed": "2.0.0"}],
                                                     severity=95)), 201)
        rows = self.ok(c.get("/exposures", OPS))["exposures"]
        self.assertEqual([(r["deployment_id"], r["opened_day"], r["fix_by"]) for r in rows],
                         [("d1", 6, 13), ("d2", 6, 13)])

    def test_fix_by_bands(self):
        c = self.client
        self.ok(c.post("/releases", FEED, {"package": "libz", "version": "1.0.0", "day": 0}), 201)
        self.ok(c.post("/deployments/d1/scans", SCANNER, scan(0, libz="1.0.0")))
        for i, (severity, days) in enumerate(((100, 7), (90, 7), (89, 30), (70, 30), (69, 90),
                                              (40, 90), (39, 180), (0, 180))):
            self.ok(c.post("/advisories", FEED, advisory(f"B{i}", severity=severity, day=2)), 201)
            self.assertEqual(self.ok(c.get("/exposures", OPS, limit=1, after=f"d1/B{i - 1}" if i else "d1/A"))[
                "exposures"][0]["fix_by"], 2 + days)

    def test_pages(self):
        c = self.client
        self.ok(c.post("/releases", FEED, {"package": "libz", "version": "1.0.0", "day": 0}), 201)
        for d in ("d1", "d2", "d3"):
            self.ok(c.post(f"/deployments/{d}/scans", SCANNER, scan(0, libz="1.0.0")))
        for name in ("A2", "A10", "A1"):
            self.ok(c.post("/advisories", FEED, advisory(name)), 201)
        want = [(d, a) for d in ("d1", "d2", "d3") for a in ("A1", "A10", "A2")]
        listed, after = [], None
        while True:
            page = self.ok(c.get("/exposures", OPS, limit=2, **({"after": after} if after else {})))
            listed += [(r["deployment_id"], r["advisory_id"]) for r in page["exposures"]]
            if not page["has_more"]:
                break
            after = "/".join(listed[-1])
        self.assertEqual(listed, want)
        everything = self.ok(c.get("/exposures", OPS, limit=9))
        self.assertEqual((len(everything["exposures"]), everything["has_more"]), (9, False))
        rest = self.ok(c.get("/exposures", OPS, after="d1/A5"))["exposures"]   # not an exposure
        self.assertEqual([(r["deployment_id"], r["advisory_id"]) for r in rest], want[3:])
        self.assertEqual(self.ok(c.get("/exposures", OPS, after="d3/A2"))["exposures"], [])
        self.refused(c.get("/exposures", OPS, limit=501), 422, "validation_failed")
        self.refused(c.get("/exposures", OPS, after="d1"), 422, "validation_failed")


class Summary(ServiceCase):
    def test_weights(self):
        self.libz()
        c = self.client
        self.assertEqual(self.ok(c.get("/summary", OPS)),
                         {"day": 0, "open_exposures": 1, "overdue": 0, "exploited_open": 0, "risk": 225})
        self.ok(c.post("/advisories/A1/exploited", FEED, {"day": 1}))
        self.assertEqual(self.ok(c.get("/summary", OPS))["risk"], 2250)
        self.ok(c.post("/deployments/d1/changes", OPS, {"day": 31, "criticality": 1}))
        self.assertEqual(self.ok(c.get("/summary", OPS)),
                         {"day": 31, "open_exposures": 1, "overdue": 1, "exploited_open": 1,
                          "risk": 1 * 75 * 10 * 5})


class Reset(ServiceCase):
    def test_reset_replaces_everything(self):
        self.libz()
        c = self.client
        self.ok(c.post("/tokens", OPS, {"role": "feed", "token": "feed-2", "day": 3}))
        self.refused(c.send("POST", "/_test/reset", body={"teams": []}), 422, "validation_failed")
        self.ok(c.get("/advisories/A1", OPS))                    # an invalid reset changed nothing
        self.assertEqual(c.send("POST", "/_test/reset", body=fleet()).status, 204)
        self.assertEqual(self.ok(c.get("/summary", OPS))["day"], 0)
        self.refused(c.get("/advisories/A1", OPS), 404, "not_found")
        self.ok(c.post("/releases", FEED, {"package": "libz", "version": "1.0.0", "day": 0}), 201)
        self.ok(c.post("/tokens", OPS, {"role": "feed", "token": "feed-2", "day": 0}))


if __name__ == "__main__":
    unittest.main()
