"""Stage 4: amendments and withdrawals, exploits found late, late scans, reading what was
known, accepted risk; against the spec's examples and the slow reference."""
from __future__ import annotations

import json
import random
import tempfile
import unittest

from app import planner
from app.catalog import Package
from app.service import App
from tests.helpers import FEED, OPS, SCANNER, Client, ServiceCase, fleet
from tests.reference import Reference
from tests.test_stage2 import mutations

TEAM1 = "team-t1"


def libz(case: ServiceCase) -> None:
    """The shipped sample's fixture: libz 1.0.0-1.2.0, A1 (severity 50) below 1.1.0, d3
    running 1.0.0 from day 0."""
    c = case.client
    for v in ("1.0.0", "1.1.0", "1.2.0"):
        case.ok(c.post("/releases", FEED, {"package": "libz", "version": v, "day": 0}), 201)
    case.ok(c.post("/advisories", FEED, {
        "advisory_id": "A1", "package": "libz", "ranges": [{"introduced": None, "fixed": "1.1.0"}],
        "severity": 50, "likelihood": 10, "day": 0}), 201)
    case.ok(c.post("/deployments/d3/scans", SCANNER, {
        "day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]}))


def listed(case: ServiceCase, **params) -> list[dict]:
    return case.ok(case.client.get("/exposures", OPS, **params))["exposures"]


class SpecExamples(ServiceCase):
    """The spec's and the shipped sample's cases."""

    def test_an_amendment_changes_what_an_advisory_covers(self):
        libz(self)
        c = self.client
        self.ok(c.post("/deployments/d1/scans", SCANNER, {
            "day": 2, "packages": [{"package": "libz", "version": "1.1.0"}]}))
        amended = self.ok(c.post("/advisories/A1/amendments", FEED, {
            "day": 3, "ranges": [{"introduced": None, "fixed": "1.2.0"}]}))["advisory"]
        self.assertEqual((amended["amended_day"], amended["withdrawn_day"]), (3, None))
        self.assertEqual(amended["ranges"], [{"introduced": None, "fixed": "1.2.0"}])
        self.assertEqual([(e["deployment_id"], e["opened_day"]) for e in listed(self)],
                         [("d1", 3), ("d3", 0)])
        self.assertEqual([e["deployment_id"] for e in listed(self, as_of=2)], ["d3"])

    def test_a_severity_amendment_moves_fix_by_on_the_days_after_it(self):
        libz(self)
        c = self.client
        self.ok(c.post("/advisories/A1/amendments", FEED, {"day": 5, "severity": 95}))
        self.assertEqual(listed(self)[0]["fix_by"], 7)
        self.assertEqual(listed(self, as_of=4)[0]["fix_by"], 90)
        self.assertEqual(self.ok(c.get("/advisories/A1", OPS))["advisory"]["severity"], 95)

    def test_a_withdrawal_closes_its_exposures(self):
        libz(self)
        c = self.client
        withdrawn = self.ok(c.post("/advisories/A1/withdrawal", FEED, {"day": 4}))["advisory"]
        self.assertEqual(withdrawn["withdrawn_day"], 4)
        self.assertEqual(listed(self), [])
        self.assertEqual(len(listed(self, as_of=3)), 1)
        for path, body in (("/advisories/A1/exploited", {"day": 4}),
                           ("/advisories/A1/amendments", {"day": 4, "severity": 1}),
                           ("/advisories/A1/withdrawal", {"day": 4})):
            self.refused(c.post(path, FEED, body), 409, "withdrawn")
        # a deployment that runs the version later is not exposed
        self.ok(c.post("/deployments/d1/scans", SCANNER, {
            "day": 5, "packages": [{"package": "libz", "version": "1.0.0"}]}))
        self.assertEqual(listed(self), [])

    def test_a_late_scan_rewrites_the_days_it_covers(self):
        libz(self)
        c = self.client
        self.ok(c.post("/releases", FEED, {"package": "libq", "version": "1.0.0", "day": 20}), 201)
        self.ok(c.post("/deployments/d1/scans", SCANNER, {
            "day": 6, "packages": [{"package": "libz", "version": "1.0.0"}]}))
        got = listed(self, deployment_id="d1")
        self.assertEqual([(e["deployment_id"], e["opened_day"], e["fix_by"]) for e in got],
                         [("d1", 6, 96)])
        self.assertEqual([e["deployment_id"] for e in listed(self, as_of=6)], ["d1", "d3"])
        self.assertEqual([e["deployment_id"] for e in listed(self, as_of=5)], ["d3"])
        self.refused(c.post("/deployments/d2/scans", SCANNER, {"day": 5, "packages": []}),
                     409, "stale_time")
        # what was known at the end of day 19: no scan of d1 yet
        self.assertEqual([e["deployment_id"] for e in listed(self, as_of=6, known=19)], ["d3"])
        self.assertEqual(self.ok(c.get("/deployments/d1", OPS))["deployment"]["last_scan_day"], 6)

    def test_an_accepted_exposure_weighs_nothing(self):
        libz(self)
        c = self.client
        got = self.ok(c.post("/acceptances", TEAM1, {
            "deployment_id": "d3", "advisory_id": "A1", "until": 20, "day": 5}), 201)
        self.assertEqual(got, {"acceptance": {"deployment_id": "d3", "advisory_id": "A1",
                                              "from": 5, "until": 20}})
        self.assertEqual(listed(self)[0]["accepted_until"], 20)
        self.assertEqual(self.ok(c.get("/summary", OPS))["risk"], 0)
        self.assertEqual(self.ok(c.get("/summary", OPS, as_of=4))["risk"], 50)
        self.assertEqual(listed(self, as_of=4)[0]["accepted_until"], None)

    def test_an_exploit_flag_can_say_since_when(self):
        libz(self)
        c = self.client
        self.ok(c.post("/releases", FEED, {"package": "libq", "version": "1.0.0", "day": 5}), 201)
        got = self.ok(c.post("/advisories/A1/exploited", FEED, {"day": 5, "since": 2}))["advisory"]
        self.assertEqual(got["exploited_day"], 2)
        self.assertEqual([e["exploited"] for e in listed(self, as_of=1)], [False])
        self.assertEqual([e["exploited"] for e in listed(self, as_of=2)], [True])
        self.assertEqual([e["exploited"] for e in listed(self, as_of=2, known=4)], [False])


class Refusals(ServiceCase):
    """Bodies, callers and the order of refusals of the new requests."""

    def test_amendment_bodies(self):
        libz(self)
        c = self.client
        good = {"day": 1, "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 10}
        for bad in ({"day": 1}, {"ranges": good["ranges"]}, {**good, "x": 1},
                    {"day": 1, "ranges": []}, {"day": 1, "ranges": [good["ranges"][0]] * 11},
                    {"day": 1, "ranges": [{"introduced": "1.1.0", "fixed": "1.0.0"}]},
                    {"day": 1, "ranges": [{"introduced": "1.0", "fixed": None}]},
                    {"day": 1, "severity": 101}, {"day": 1, "severity": -1},
                    {"day": 1, "severity": True}, {"day": 1, "severity": 5.0},
                    {"day": -1, "severity": 5}, {"day": True, "severity": 5}):
            self.refused(c.post("/advisories/A1/amendments", FEED, bad), 422, "validation_failed")
        self.refused(c.post("/advisories/A9/amendments", FEED, good), 404, "not_found")
        self.refused(c.post("/advisories/A1/amendments", OPS, good), 403, "forbidden")
        self.ok(c.post("/advisories/A1/amendments", FEED, {"day": 1, "severity": 10}))
        self.ok(c.post("/advisories/A1/amendments", FEED, {
            "day": 1, "ranges": [{"introduced": "1.0.0", "fixed": None}]}))
        self.refused(c.post("/advisories/A1/withdrawal", FEED, {"day": 1, "x": 1}), 422,
                     "validation_failed")
        self.refused(c.post("/advisories/A1/withdrawal", FEED, {"day": 0}), 409, "stale_time")

    def test_an_amendment_reads_ranges_in_the_advisory_ecosystem(self):
        c = self.client
        self.ok(c.post("/releases", FEED, {"ecosystem": "heron", "package": "h", "version": "1.0.0",
                                           "day": 0}), 201)
        self.ok(c.post("/advisories", FEED, {
            "advisory_id": "H1", "ecosystem": "heron", "package": "h", "severity": 5,
            "ranges": [{"introduced": None, "fixed": "1.0.0"}], "likelihood": 1, "day": 0}), 201)
        got = self.ok(c.post("/advisories/H1/amendments", FEED, {
            "day": 0, "ranges": [{"introduced": "1.0", "fixed": "2"}]}))["advisory"]
        self.assertEqual(got["ranges"], [{"introduced": "1.0", "fixed": "2"}])

    def test_flags_with_since(self):
        c = self.client
        self.ok(c.post("/releases", FEED, {"package": "libz", "version": "1.0.0", "day": 0}), 201)
        self.ok(c.post("/advisories", FEED, {
            "advisory_id": "A1", "package": "libz", "ranges": [{"introduced": None, "fixed": None}],
            "severity": 50, "likelihood": 10, "day": 3}), 201)
        for since in (-1, 9, True, 1.0, "2", None, [], {}):
            self.refused(c.post("/advisories/A1/exploited", FEED, {"day": 8, "since": since}),
                         422, "validation_failed")
        self.refused(c.post("/advisories/A1/exploited", FEED, {"day": 8, "since": 2}), 409,
                     "before_publication")
        self.assertEqual(self.ok(c.post("/advisories/A1/exploited", FEED,
                                        {"day": 8, "since": 3}))["advisory"]["exploited_day"], 3)
        self.refused(c.post("/advisories/A1/exploited", FEED, {"day": 8, "since": 2}), 409,
                     "already_exploited")
        self.ok(c.post("/advisories", FEED, {
            "advisory_id": "A2", "package": "libz", "ranges": [{"introduced": None, "fixed": None}],
            "severity": 50, "likelihood": 10, "day": 8}), 201)
        self.assertEqual(self.ok(c.post("/advisories/A2/exploited", FEED,
                                        {"day": 9}))["advisory"]["exploited_day"], 9)

    def test_acceptances(self):
        libz(self)
        c = self.client
        good = {"deployment_id": "d3", "advisory_id": "A1", "until": 9, "day": 2}
        for bad in ({**good, "until": 1}, {**good, "x": 1}, {**good, "until": True},
                    {k: v for k, v in good.items() if k != "until"}, {**good, "advisory_id": ""}):
            self.refused(c.post("/acceptances", OPS, bad), 422, "validation_failed")
        self.refused(c.post("/acceptances", FEED, good), 403, "forbidden")
        self.refused(c.post("/acceptances", SCANNER, good), 403, "forbidden")
        self.refused(c.post("/acceptances", "team-t2", {**good, "deployment_id": "d3"}), 404,
                     "not_found")     # d3 is t1's
        self.refused(c.post("/acceptances", OPS, {**good, "deployment_id": "d9"}), 404, "not_found")
        self.refused(c.post("/acceptances", OPS, {**good, "deployment_id": "d1"}), 409, "not_exposed")
        self.refused(c.post("/acceptances", OPS, {**good, "advisory_id": "A9"}), 409, "not_exposed")
        first = c.post("/acceptances", OPS, good, key="accept-1")
        self.ok(first, 201)
        again = c.post("/acceptances", OPS, good, key="accept-1")
        self.assertEqual((again.status, again.text), (first.status, first.text))
        self.refused(c.post("/acceptances", OPS, {**good, "until": 10}, key="accept-1"), 409,
                     "idempotency_key_reuse")
        self.ok(c.post("/advisories/A1/withdrawal", FEED, {"day": 3}))
        self.refused(c.post("/acceptances", OPS, {**good, "day": 3}), 409, "not_exposed")

    def test_known(self):
        libz(self)
        c = self.client
        self.ok(c.post("/releases", FEED, {"package": "libq", "version": "1.0.0", "day": 6}), 201)
        for params in ({"known": 3}, {"as_of": 3, "known": 2}, {"as_of": 3, "known": 7},
                       {"as_of": 3, "known": "x"}, {"as_of": 3, "known": "-1"},
                       {"as_of": 3, "known": "1" * 10}, {"as_of": 3, "known": ""}):
            for path in ("/exposures", "/summary"):
                self.refused(c.get(path, OPS, **params), 422, "validation_failed")
        self.refused(c.send("GET", "/exposures?as_of=3&known=3&known=4", OPS), 422,
                     "validation_failed")
        self.refused(c.get("/exposures", OPS, deployment_id="d9", known=1), 404, "not_found")
        self.assertEqual(listed(self, as_of=3, known=6), listed(self, as_of=3))
        self.ok(c.get("/deployments/d1", OPS, known=99))           # not a parameter there


class NoServerErrors(ServiceCase):
    WRONG = ([], {}, None, 1.5, True, -1, "", "x" * 300, ["1.0.0"], {"a": []}, 10 ** 30)

    def test_every_new_field_of_every_type(self):
        libz(self)
        c = self.client
        bodies = (
            ("/advisories/A1/amendments", FEED, {"day": 0, "severity": 5,
                                                 "ranges": [{"introduced": None, "fixed": "1.1.0"}]}),
            ("/advisories/A1/exploited", FEED, {"day": 0, "since": 0}),
            ("/advisories/A1/withdrawal", FEED, {"day": 0}),
            ("/acceptances", OPS, {"deployment_id": "d3", "advisory_id": "A1", "until": 3, "day": 0}),
        )
        for path, token, body in bodies:
            for mutated in mutations(body, self.WRONG):
                got = c.post(path, token, mutated)
                self.assertLess(got.status, 500, (path, mutated, got.text))
        for value in ("[]", "{}", "null", "1.5", "-1", "", "x" * 300, "%00", "1" * 50, "true", "0"):
            for path in ("/exposures", "/summary"):
                got = c.send("GET", f"{path}?as_of=0&known={value}", OPS)
                self.assertLess(got.status, 500, (path, value, got.text))
                got = c.send("GET", f"{path}?known={value}", OPS)
                self.assertEqual(got.status, 422, (path, value, got.text))


# ---- against the reference ------------------------------------------------------------------

VERSIONS = ("1.0.0", "1.1.0", "1.2.0", "1.3.0", "1.4.0")
PACKAGES = ("pa", "pb", "pc")


class Timeline(unittest.TestCase):
    """Random request sequences (publications, amendments, withdrawals, flags with `since`,
    scans in order and up to 14 days late, changes, acceptances, plans), and every read of
    every past day as known at the end of every day, against the slow reference."""

    def test_random_sequences(self):
        for seed in range(60):
            with self.subTest(seed=seed):
                self.play(seed)

    def play(self, seed: int) -> None:  # pylint: disable=too-many-locals,too-many-branches,too-many-statements
        rng = random.Random(seed)
        folder = tempfile.TemporaryDirectory()
        app = App(folder.name)
        c = Client(app)
        reset = fleet(3)
        ref = Reference(reset)
        try:
            self.assertEqual(c.send("POST", "/_test/reset", body=reset).status, 204)

            def send(path, token, body, name, ids=()):
                got = c.post(path, token, body)
                self.assertLess(got.status, 500, got.text)
                if got.status < 300:
                    ref.add(name, list(ids), body)
                return got

            for p in PACKAGES:
                for v in VERSIONS:
                    send("/releases", FEED, {"package": p, "version": v, "day": 0}, "release")
            day, published = 0, []
            for _ in range(rng.randint(20, 60)):
                if rng.random() < 0.3:
                    day += rng.randint(1, 3)
                roll = rng.random()
                if roll < 0.15 or not published:
                    advisory_id = f"A{len(published)}"
                    low, high = sorted(rng.sample(range(len(VERSIONS) + 1), 2))
                    body = {"advisory_id": advisory_id, "package": rng.choice(PACKAGES),
                            "ranges": [{"introduced": None if low == 0 else VERSIONS[low - 1],
                                        "fixed": VERSIONS[high - 1] if high <= len(VERSIONS) and
                                        high > low and rng.random() < 0.8 else None}],
                            "severity": rng.randint(0, 100), "likelihood": 1, "day": day}
                    if send("/advisories", FEED, body, "advise").status == 201:
                        published.append(advisory_id)
                elif roll < 0.25:
                    advisory_id = rng.choice(published)
                    body = {"day": day}
                    if rng.random() < 0.6:
                        low, high = sorted(rng.sample(range(len(VERSIONS)), 2))
                        body["ranges"] = [{"introduced": VERSIONS[low], "fixed": VERSIONS[high]}]
                    if "ranges" not in body or rng.random() < 0.4:
                        body["severity"] = rng.randint(0, 100)
                    send(f"/advisories/{advisory_id}/amendments", FEED, body, "amend", [advisory_id])
                elif roll < 0.29:
                    advisory_id = rng.choice(published)
                    send(f"/advisories/{advisory_id}/withdrawal", FEED, {"day": day}, "withdraw",
                         [advisory_id])
                elif roll < 0.35:
                    advisory_id = rng.choice(published)
                    body = {"day": day}
                    if rng.random() < 0.6:
                        body["since"] = rng.randint(max(0, day - 8), day)
                    send(f"/advisories/{advisory_id}/exploited", FEED, body, "exploit", [advisory_id])
                elif roll < 0.75:
                    deployment_id = rng.choice(("d1", "d2", "d3"))
                    when = day if rng.random() < 0.7 else max(0, day - rng.randint(1, 16))
                    running = {p: rng.choice(VERSIONS) for p in rng.sample(PACKAGES, rng.randint(0, 3))}
                    send(f"/deployments/{deployment_id}/scans", SCANNER,
                         {"day": when, "packages": [{"package": p, "version": v}
                                                    for p, v in sorted(running.items())]},
                         "scan", [deployment_id])
                elif roll < 0.82:
                    deployment_id = rng.choice(("d1", "d2", "d3"))
                    send(f"/deployments/{deployment_id}/changes", OPS,
                         {"day": day, "criticality": rng.randint(1, 5)}, "change", [deployment_id])
                elif roll < 0.95:
                    deployment_id = rng.choice(("d1", "d2", "d3"))
                    body = {"deployment_id": deployment_id, "advisory_id": rng.choice(published),
                            "until": day + rng.randint(0, 6), "day": day}
                    send("/acceptances", OPS, body, "accept")
                else:
                    send("/plans", OPS, {"day": day, "slots": rng.randint(0, 3)}, "plan")
                if rng.random() < 0.3:          # reads now fill the caches that later requests change
                    top = ref.highest()
                    as_of = rng.randint(0, top)
                    known = rng.choice((None, rng.randint(as_of, top)))
                    params = {"as_of": as_of, **({} if known is None else {"known": known})}
                    self.assertEqual(c.get("/summary", OPS, **params).json,
                                     ref.summary(as_of, known), (seed, "midway", params))
                    self.assertEqual(c.get("/exposures", OPS, limit=500, **params).json["exposures"],
                                     ref.exposures(as_of, known), (seed, "midway", params))
            self.compare(c, ref, seed)
            # the same after a restart (the log replayed) and after export and import
            app.log.close()
            app = App(folder.name)
            c = Client(app)
            self.compare(c, ref, seed, everything=False)
            document = c.send("GET", "/_test/export").text
            other = tempfile.TemporaryDirectory()
            moved = App(other.name)
            try:
                taken = Client(moved)
                self.assertEqual(taken.send("POST", "/_test/import", raw=document.encode()).status, 204)
                self.compare(taken, ref, seed, everything=False)
                # the state restored is the state replayed: the same document, the same plan
                self.assertEqual(taken.send("GET", "/_test/export").text, document)
                plan = {"day": ref.highest() + 1, "slots": 4}
                self.assertEqual(taken.post("/plans", OPS, plan, key="same").text,
                                 c.post("/plans", OPS, plan, key="same").text, seed)
            finally:
                moved.log.close()
                other.cleanup()
        finally:
            app.log.close()
            folder.cleanup()

    def compare(self, c: Client, ref: Reference, seed: int, everything: bool = True) -> None:
        top = ref.highest()
        rows = c.get("/exposures", OPS, limit=500).json["exposures"]
        self.assertEqual(rows, ref.exposures(top), (seed, "now"))
        self.assertEqual(c.get("/summary", OPS).json, ref.summary(top), (seed, "now"))
        for as_of in range(top + 1):
            knowns = range(as_of, top + 1) if everything else (top,)
            for known in knowns:
                got = c.get("/exposures", OPS, limit=500, as_of=as_of, known=known).json
                self.assertEqual(got["exposures"], ref.exposures(as_of, known), (seed, as_of, known))
                self.assertEqual(c.get("/summary", OPS, as_of=as_of, known=known).json,
                                 ref.summary(as_of, known), (seed, as_of, known))
            for deployment_id in ("d1", "d2", "d3"):
                got = c.get(f"/deployments/{deployment_id}", OPS, as_of=as_of).json["deployment"]
                self.assertEqual(got, ref.deployment(deployment_id, as_of), (seed, deployment_id, as_of))
        if everything:
            one = []
            after = None
            while True:
                params = {"limit": 1, "as_of": max(0, top - 3)}
                if after:
                    params["after"] = after
                page = c.get("/exposures", OPS, **params).json
                one += page["exposures"]
                if not page["has_more"]:
                    break
                after = f"{one[-1]['deployment_id']}/{one[-1]['advisory_id']}"
            self.assertEqual(one, ref.exposures(max(0, top - 3)), (seed, "paged"))


class Cells(unittest.TestCase):
    """A package's cells changed in place by advisories added, amended and withdrawn say
    the same as cells built whole from the final ranges."""

    def test_changed_in_place_as_built_whole(self):
        for seed in range(200):
            rng = random.Random(seed)
            points = [(i,) for i in range(12)]
            package, ranges = Package("plain", "p"), []
            for _ in range(rng.randint(1, 25)):
                if ranges and rng.random() < 0.4:
                    bit = 1 << rng.randrange(len(ranges))
                    new = [] if rng.random() < 0.2 else spans(rng, points)
                    package.change_ranges(bit, new)
                    ranges[bit.bit_length() - 1] = new
                else:
                    new = spans(rng, points)
                    package.add_advisory(f"A{len(ranges)}", new)
                    ranges.append(new)
                if rng.random() < 0.5:
                    package.mask(rng.choice(points))         # the cells exist from here on
            whole = Package("plain", "p")
            for index, found in enumerate(ranges):
                whole.add_advisory(f"A{index}", found)
            for point in [(-1,), *points, (99,), (3, 5)]:
                self.assertEqual(package.mask(point), whole.mask(point), (seed, point))


def spans(rng, points) -> list[tuple]:
    """1-3 random ranges over `points`, open at either end sometimes."""
    found = []
    for _ in range(rng.randint(1, 3)):
        low, high = sorted(rng.sample(range(len(points) + 1), 2))
        found.append((None if low == 0 and rng.random() < 0.5 else points[low],
                      None if high == len(points) else points[high]))
    return found


class Plans(unittest.TestCase):
    """Rule 4 does not count an exposure accepted on the plan's day."""

    def test_an_accepted_exposure_is_not_owed(self):
        folder = tempfile.TemporaryDirectory()
        app = App(folder.name)
        c = Client(app)
        try:
            reset = fleet(3)
            for row in reset["deployments"]:
                row["windows"] = list(range(7))
            self.assertEqual(c.send("POST", "/_test/reset", body=reset).status, 204)
            for v in ("1.0.0", "1.1.0"):
                c.post("/releases", FEED, {"package": "libz", "version": v, "day": 0})
            c.post("/advisories", FEED, {"advisory_id": "A1", "package": "libz", "severity": 50,
                                         "ranges": [{"introduced": None, "fixed": "1.1.0"}],
                                         "likelihood": 1, "day": 0})
            c.post("/deployments/d1/scans", SCANNER, {"day": 0, "packages": [
                {"package": "libz", "version": "1.0.0"}]})
            self.assertEqual(c.post("/acceptances", OPS, {"deployment_id": "d1", "advisory_id": "A1",
                                                          "until": 2, "day": 0}).status, 201)
            for day, policy, want in ((0, planner.POLICY, []), (2, planner.baseline, []),
                                      (3, planner.POLICY, ["1.1.0"]),
                                      (4, planner.baseline, ["1.1.0"])):
                app.policy = policy
                got = c.post("/plans", OPS, {"day": day, "slots": 3}).json["plan"]["upgrades"]
                self.assertEqual([u["version"] for u in got], want, (policy, day))
        finally:
            app.log.close()
            folder.cleanup()


if __name__ == "__main__":
    unittest.main()
