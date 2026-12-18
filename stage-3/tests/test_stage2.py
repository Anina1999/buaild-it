"""Stage 2: ecosystems, same-version identity, yanks, freezes, slot sharing, takeover of a
stage-1 export (spec stage-2.md)."""
import json
import random
import tempfile
import unittest

from app import planner
from app.service import App, canon, digest
from app.versions import key
from tests.helpers import FEED, OPS, SCANNER, Client, ServiceCase, fleet

T1, T2 = "team-t1", "team-t2"


def release(c, ecosystem, package, *versions, day=0):
    for v in versions:
        got = c.post("/releases", FEED, {"ecosystem": ecosystem, "package": package, "version": v,
                                          "day": day})
        assert got.status == 201, got.text


def advise(c, advisory_id, ecosystem, package, fixed, introduced=None, day=0, severity=50):
    got = c.post("/advisories", FEED, {
        "advisory_id": advisory_id, "ecosystem": ecosystem, "package": package,
        "ranges": [{"introduced": introduced, "fixed": fixed}], "severity": severity,
        "likelihood": 10, "day": day})
    assert got.status == 201, got.text


def scan(c, deployment_id, *running, day=0):
    return c.post(f"/deployments/{deployment_id}/scans", SCANNER, {"day": day, "packages": [
        {"ecosystem": e, "package": p, "version": v} for e, p, v in running]})


class Ecosystems(ServiceCase):
    def test_a_package_is_its_ecosystem_and_its_name(self):
        c = self.client
        release(c, "wren", "libz", "1.0.0", "1.1.0")
        release(c, "plain", "libz", "1.0.0")
        release(c, "crane", "abc", "1.0-1")
        advise(c, "A1", "wren", "libz", "1.1.0")
        self.ok(scan(c, "d1", ("wren", "libz", "1.0.0"), ("plain", "libz", "1.0.0"),
                     ("crane", "abc", "1.0-1")))
        packages = self.ok(c.get("/deployments/d1", OPS))["deployment"]["packages"]
        self.assertEqual(packages, [{"ecosystem": "crane", "package": "abc", "version": "1.0-1"},
                                    {"ecosystem": "plain", "package": "libz", "version": "1.0.0"},
                                    {"ecosystem": "wren", "package": "libz", "version": "1.0.0"}])
        rows = self.ok(c.get("/exposures", OPS))["exposures"]
        self.assertEqual([(r["advisory_id"], r["ecosystem"], r["package"]) for r in rows],
                         [("A1", "wren", "libz")])
        self.assertEqual(self.ok(c.get("/exposures", OPS, ecosystem="plain"))["exposures"], [])
        self.assertEqual(len(self.ok(c.get("/exposures", OPS, ecosystem="wren"))["exposures"]), 1)
        for bad in ("pip", "", "Wren"):
            self.refused(c.get("/exposures", OPS, ecosystem=bad), 422, "validation_failed")
        self.refused(c.get("/exposures", T2, deployment_id="d1", ecosystem="pip"), 404, "not_found")

    def test_ecosystem_values(self):
        c = self.client
        for value in ("pip", None, 3, "Plain", ""):
            self.refused(c.post("/releases", FEED, {"ecosystem": value, "package": "p",
                                                    "version": "1.0.0", "day": 0}),
                         422, "validation_failed")
        self.refused(c.post("/releases", FEED, {"ecosystem": "heron", "package": "p",
                                                "version": "1.0.0-rc.1", "day": 0}),
                     422, "validation_failed")
        self.refused(c.post("/deployments/d1/scans", SCANNER, {"day": 0, "packages": [
            {"ecosystem": "wren", "package": "p", "version": "1.0.0"},
            {"ecosystem": "wren", "package": "p", "version": "1.1.0"}]}), 422, "validation_failed")

    def test_one_version_written_two_ways(self):
        c = self.client
        release(c, "heron", "libz", "2.0")
        self.refused(c.post("/releases", FEED, {"ecosystem": "heron", "package": "libz",
                                                "version": "2.0.0", "day": 0}), 409, "already_released")
        advise(c, "A1", "heron", "libz", "3.0")
        got = self.ok(scan(c, "d1", ("heron", "libz", "0!2.0.0")))
        self.assertEqual(got["deployment"]["packages"][0]["version"], "0!2.0.0")
        self.assertEqual(self.ok(c.get("/exposures", OPS))["exposures"][0]["version"], "0!2.0.0")
        self.ok(scan(c, "d1", ("heron", "libz", "2.0"), day=1))          # same version: kept open
        row = self.ok(c.get("/exposures", OPS))["exposures"][0]
        self.assertEqual((row["version"], row["opened_day"]), ("2.0", 0))
        self.refused(scan(c, "d1", ("heron", "libz", "2.1"), day=1), 409, "unknown_release")


class WrongTypes(ServiceCase):
    def test_every_version_field_of_a_wrong_type_is_422(self):
        c = self.client
        release(c, "plain", "libz", "1.0.0")
        for value in ([], {}, ["1.0.0"], {"x": 1}, 5, True, None, 1.5):
            for path, token, body in (
                    ("/releases", FEED, {"package": "libz", "version": value, "day": 0}),
                    ("/yanks", FEED, {"package": "libz", "version": value, "day": 0}),
                    ("/advisories", FEED, {"advisory_id": "A9", "package": "libz", "severity": 5,
                                           "likelihood": 5, "day": 0,
                                           "ranges": [{"introduced": value, "fixed": "2.0.0"}]}),
                    ("/advisories", FEED, {"advisory_id": "A9", "package": "libz", "severity": 5,
                                           "likelihood": 5, "day": 0,
                                           "ranges": [{"introduced": "1.0.0", "fixed": value}]}),
                    ("/deployments/d1/scans", SCANNER, {"day": 0, "packages": [
                        {"package": "libz", "version": value}]})):
                if value is None and path == "/advisories":
                    continue                                  # a null bound is a valid range
                with self.subTest(path=path, value=value):
                    self.refused(c.post(path, token, body), 422, "validation_failed")
        for kind in ("plain", "wren", "heron", "crane"):
            for value in ([], {}, None, 5, True):
                self.assertIsNone(key(kind, value))


class NoServerErrors(ServiceCase):
    """No body, however wrongly typed at any depth, answers 500."""
    WRONG = ([], {}, None, 1.5, True, -1, "", "x" * 300, ["1.0.0"], {"a": []}, 10 ** 30)

    def test_every_field_at_every_depth(self):
        c = self.client
        release(c, "plain", "libz", "1.0.0")
        bodies = {
            "/releases": (FEED, {"ecosystem": "plain", "package": "libz", "version": "1.0.0", "day": 0}),
            "/yanks": (FEED, {"ecosystem": "plain", "package": "libz", "version": "1.0.0", "day": 0}),
            "/advisories": (FEED, {"advisory_id": "A1", "ecosystem": "plain", "package": "libz",
                                   "ranges": [{"introduced": None, "fixed": "2.0.0"}], "severity": 5,
                                   "likelihood": 5, "day": 0}),
            "/advisories/A1/exploited": (FEED, {"day": 0}),
            "/deployments/d1/scans": (SCANNER, {"day": 0, "packages": [
                {"ecosystem": "plain", "package": "libz", "version": "1.0.0"}]}),
            "/deployments/d1/changes": (OPS, {"day": 0, "criticality": 2, "windows": [1]}),
            "/tokens": (OPS, {"team_id": "t1", "token": "new", "day": 0}),
            "/freezes": (OPS, {"deployment_id": "d1", "from": 0, "until": 1, "day": 0}),
            "/plans": (OPS, {"day": 0, "slots": 1}),
        }
        for path, (token, body) in bodies.items():
            for mutated in mutations(body, self.WRONG):
                got = c.post(path, token, mutated)
                self.assertLess(got.status, 500, (path, mutated, got.text))
        for value in self.WRONG:
            got = c.send("POST", "/_test/import", raw=json.dumps({"format": value, "base": value,
                                                                  "records": value, "digest": value}).encode())
            self.assertEqual(got.status, 422, got.text)


def mutations(body, wrong):
    """`body` with each value, at every depth, replaced by each of `wrong`."""
    if isinstance(body, dict):
        for name, value in body.items():
            for other in wrong:
                yield {**body, name: other}
            for inner in mutations(value, wrong):
                yield {**body, name: inner}
    elif isinstance(body, list):
        for index, value in enumerate(body):
            for other in wrong:
                yield body[:index] + [other] + body[index + 1:]
            for inner in mutations(value, wrong):
                yield body[:index] + [inner] + body[index + 1:]


class Yanks(ServiceCase):
    def test_a_yank(self):
        c = self.client
        release(c, "heron", "libz", "2.0")
        got = self.ok(c.post("/yanks", FEED, {"ecosystem": "heron", "package": "libz",
                                              "version": "2.0.0", "day": 9}))
        self.assertEqual(got, {"yank": {"ecosystem": "heron", "package": "libz", "version": "2.0",
                                        "day": 9}})
        self.refused(c.post("/yanks", FEED, {"ecosystem": "heron", "package": "libz",
                                             "version": "2.0", "day": 9}), 409, "already_yanked")
        self.refused(c.post("/yanks", FEED, {"ecosystem": "heron", "package": "libz",
                                             "version": "2.1", "day": 9}), 409, "unknown_release")
        self.refused(c.post("/yanks", FEED, {"package": "libz", "version": "2.0.0", "day": 9}),
                     409, "unknown_release")                          # plain libz is another package
        self.refused(c.post("/yanks", FEED, {"ecosystem": None, "package": "libz",
                                             "version": "2.0", "day": 9}), 422, "validation_failed")
        self.refused(c.post("/yanks", OPS, {"package": "libz", "version": "2.0.0", "day": 9}),
                     403, "forbidden")
        self.refused(c.post("/yanks", FEED, {"package": "libz", "version": "2.0.0", "day": 9},
                            key=None), 422, "validation_failed")
        self.ok(scan(c, "d1", ("heron", "libz", "2.0.0"), day=9))     # still released
        self.refused(c.post("/releases", FEED, {"ecosystem": "heron", "package": "libz",
                                                "version": "2", "day": 9}), 409, "already_released")


class Freezes(ServiceCase):
    def test_a_freeze(self):
        c = self.client
        body = {"deployment_id": "d1", "from": 1, "until": 3, "day": 0}
        self.assertEqual(self.ok(c.post("/freezes", T1, body), 201), {"freeze": body})
        self.ok(c.post("/freezes", OPS, {**body, "deployment_id": "d2"}), 201)
        self.refused(c.post("/freezes", T2, body), 404, "not_found")
        self.refused(c.post("/freezes", OPS, {**body, "deployment_id": "d9"}), 404, "not_found")
        for token in (FEED, SCANNER):
            self.refused(c.post("/freezes", token, body), 403, "forbidden")
        for bad in ({"from": 0, "until": 3, "day": 1}, {"from": 3, "until": 2},
                    {"from": 1.0}, {"until": None}, {"extra": 1}):
            self.refused(c.post("/freezes", OPS, {**body, **bad}), 422, "validation_failed")
        self.ok(c.post("/freezes", OPS, {**body, "from": 0, "until": 0}), 201)   # from = day

    def test_keys_are_each_teams_own(self):
        c = self.client
        first = c.post("/freezes", T1, {"deployment_id": "d1", "from": 1, "until": 3, "day": 0}, key="same")
        other = c.post("/freezes", T2, {"deployment_id": "d2", "from": 1, "until": 3, "day": 0}, key="same")
        self.assertEqual((first.status, other.status), (201, 201))
        again = c.post("/freezes", T1, {"deployment_id": "d1", "from": 1, "until": 3, "day": 0}, key="same")
        self.assertEqual(again.text, first.text)
        self.refused(c.post("/freezes", T1, {"deployment_id": "d1", "from": 2, "until": 3, "day": 0},
                            key="same"), 409, "idempotency_key_reuse")
        self.ok(c.post("/freezes", OPS, {"deployment_id": "d1", "from": 1, "until": 3, "day": 0},
                       key="same"), 201)                                # ops has its own keys
        self.restart()
        self.assertEqual(self.client.post("/freezes", T1, {"deployment_id": "d1", "from": 1, "until": 3,
                                                           "day": 0}, key="same").text, first.text)
        self.assertEqual(self.app.state.deployments["d1"].freezes, [(1, 3), (1, 3)])


class Plans(ServiceCase):
    def plan(self, day, slots):
        return self.ok(self.client.post("/plans", OPS, {"day": day, "slots": slots}), 201)["plan"]["upgrades"]

    def test_upgrades_to_one_version_share_a_slot(self):
        c = self.client
        release(c, "crane", "libq", "1.0-1", "1.0-2")
        advise(c, "A1", "crane", "libq", "1.0-2")
        for d in ("d1", "d2", "d3"):
            self.ok(scan(c, d, ("crane", "libq", "0:1.0-1")))
        self.assertEqual([(u["deployment_id"], u["version"]) for u in self.plan(0, 1)],
                         [("d1", "1.0-2"), ("d2", "1.0-2"), ("d3", "1.0-2")])

    def test_the_same_name_in_two_ecosystems_takes_two_slots(self):
        c = self.client
        for kind in ("heron", "crane"):
            release(c, kind, "libz", "1.0", "2.0")
            advise(c, f"A-{kind}", kind, "libz", "2.0")
        self.ok(scan(c, "d1", ("heron", "libz", "1.0"), ("crane", "libz", "1.0")))
        self.assertEqual(len(self.plan(0, 1)), 1)
        self.assertEqual(len(self.plan(7, 2)), 2)

    def test_a_yanked_version_is_never_planned_however_written(self):
        c = self.client
        release(c, "wren", "libz", "1.0.0", "1.1.0", "1.2.0")
        advise(c, "A1", "wren", "libz", "1.1.0")
        self.ok(scan(c, "d3", ("wren", "libz", "1.0.0")))
        self.ok(c.post("/yanks", FEED, {"ecosystem": "wren", "package": "libz",
                                        "version": "1.1.0+b7", "day": 0}))
        for policy in (planner.POLICY, planner.baseline):
            self.app.policy = policy
            day = 0 if policy is planner.POLICY else 1
            self.assertEqual([(u["deployment_id"], u["version"]) for u in self.plan(day, 2)],
                             [("d3", "1.2.0")])
        self.ok(c.post("/yanks", FEED, {"ecosystem": "wren", "package": "libz", "version": "1.2.0",
                                        "day": 2}))
        self.assertEqual(self.plan(2, 2), [])          # nothing live closes it: rule 4 owes nothing

    def test_a_frozen_deployment_is_not_upgraded(self):
        c = self.client
        release(c, "plain", "p", "1.0.0", "2.0.0")
        advise(c, "A1", "plain", "p", "2.0.0")
        self.ok(scan(c, "d3", ("plain", "p", "1.0.0")))
        self.ok(c.post("/freezes", OPS, {"deployment_id": "d3", "from": 0, "until": 1, "day": 0}), 201)
        self.assertEqual(self.plan(0, 5), [])
        self.assertEqual(self.plan(1, 5), [])
        self.assertEqual([u["deployment_id"] for u in self.plan(2, 5)], ["d3"])

    def test_an_upgrade_names_the_release_as_released(self):
        c = self.client
        release(c, "heron", "libz", "1.0", "2.0")
        advise(c, "A1", "heron", "libz", "2.0.0")
        self.ok(scan(c, "d3", ("heron", "libz", "1.0.0")))
        self.assertEqual(self.plan(0, 1), [{"deployment_id": "d3", "ecosystem": "heron",
                                            "package": "libz", "version": "2.0"}])


ECOS = ("plain", "wren", "heron", "crane")
SPELLINGS = {                  # versions, oldest first, each with spellings of the same version
    "plain": [["1.0.0"], ["1.1.0"], ["1.10.0"], ["2.0.0"]],
    "wren": [["1.0.0-rc.1"], ["1.0.0", "1.0.0+b1"], ["1.1.0-alpha"], ["1.1.0", "1.1.0+x.2"]],
    "heron": [["1.0a1"], ["1.0", "1.0.0", "0!1.0"], ["1.0.post1"], ["9.0"], ["1!0.1"]],
    "crane": [["1.0~rc1-1"], ["1.0-1", "0:1.0-1"], ["1.0+dfsg1-1"], ["1:0.1-1", "1:0.1-01"]],
}


class Rules(unittest.TestCase):
    """Rules 3 and 4 with slots counted per stage 2, against a reference written from the
    spec, on random small worlds with ecosystems, spellings, yanks and freezes."""

    def test_every_plan_of_both_policies(self):
        for seed in range(150):
            for policy in (planner.POLICY, planner.baseline, planner.Regret(cells=1, budget=0)):
                with self.subTest(seed=seed, policy=policy):
                    self.play(seed, policy)

    def play(self, seed, policy):  # pylint: disable=too-many-locals
        rng = random.Random(seed)
        reset = fleet(rng.randint(2, 5))
        for row in reset["deployments"]:
            row["windows"] = sorted(rng.sample(range(7), rng.randint(1, 3)))
        folder = tempfile.TemporaryDirectory()
        app = App(folder.name, policy)
        c = Client(app)
        try:
            self.assertEqual(c.send("POST", "/_test/reset", body=reset).status, 204)
            names = [(e, n) for e in rng.sample(ECOS, 2) for n in ("p", "q")]
            released, yanked, advisories = {}, {}, {}
            for e, n in names:
                chosen = sorted(rng.sample(range(len(SPELLINGS[e])), rng.randint(2, len(SPELLINGS[e]))))
                released[e, n] = [SPELLINGS[e][i] for i in chosen]
                for spellings in released[e, n]:
                    release(c, e, n, rng.choice(spellings))
                yanked[e, n] = set()
                if rng.random() < 0.4:
                    victim = rng.choice(released[e, n])
                    self.assertEqual(c.post("/yanks", FEED, {"ecosystem": e, "package": n,
                                                             "version": rng.choice(victim), "day": 0}).status, 200)
                    yanked[e, n].add(key(e, victim[0]))
            for i in range(rng.randint(1, 4)):
                e, n = rng.choice(names)
                versions = [s[0] for s in released[e, n]]
                fixed = rng.choice(versions[1:]) if len(versions) > 1 else None
                advise(c, f"A{i}", e, n, fixed, severity=rng.choice((20, 60, 95)))
                advisories[f"A{i}"] = (e, n, None, fixed)
            running = {}
            for row in reset["deployments"]:
                d = row["deployment_id"]
                picked = {}
                for e, n in rng.sample(names, rng.randint(1, len(names))):
                    picked[e, n] = rng.choice(rng.choice(released[e, n]))
                running[d] = picked
                self.assertEqual(scan(c, d, *((e, n, v) for (e, n), v in picked.items())).status, 200)
                if rng.random() < 0.3:
                    start = rng.randint(0, 6)
                    c.post("/freezes", OPS, {"deployment_id": d, "from": start,
                                             "until": start + rng.randint(0, 3), "day": 0})
            frozen = {d.deployment_id: list(d.freezes) for d in app.state.deployments.values()}
            windows = {row["deployment_id"]: row["windows"] for row in reset["deployments"]}
            for day in sorted(rng.sample(range(10), 3)):
                slots = rng.randint(0, 3)
                got = c.post("/plans", OPS, {"day": day, "slots": slots})
                self.assertEqual(got.status, 201, got.text)
                plan = got.json["plan"]["upgrades"]
                self.check(plan, day, slots, running, released, yanked, advisories, windows, frozen)
        finally:
            app.log.close()
            folder.cleanup()

    def check(self, plan, day, slots, running, released, yanked, advisories, windows, frozen):  # pylint: disable=too-many-arguments,too-many-positional-arguments,too-many-locals
        def usable(d):
            return day % 7 in windows[d] and not any(a <= day <= b for a, b in frozen[d])

        def inside(e, v, fixed):
            return fixed is None or key(e, v) < key(e, fixed)

        done, shared, plain = set(), set(), 0
        for u in plan:
            d, e, n, v = u["deployment_id"], u["ecosystem"], u["package"], u["version"]
            self.assertTrue(usable(d), u)
            self.assertIn((e, n), running[d], u)
            self.assertIn(key(e, v), {key(e, s[0]) for s in released[e, n]}, u)
            self.assertNotIn(key(e, v), yanked[e, n], u)
            self.assertGreater(key(e, v), key(e, running[d][e, n]), u)
            self.assertNotIn((d, e, n), done, u)
            done.add((d, e, n))
            if e == "plain":
                plain += 1
            else:
                shared.add((e, n, key(e, v)))
        cost = plain + len(shared)
        self.assertLessEqual(cost, slots, plan)
        if cost < slots:
            for d, packages in running.items():
                if not usable(d):
                    continue
                for (e, n), v in packages.items():
                    if (d, e, n) in done:
                        continue
                    for advisory_id, (ae, an, _, fixed) in advisories.items():
                        if (ae, an) != (e, n) or not inside(e, v, fixed):
                            continue
                        closers = [s[0] for s in released[e, n]
                                   if key(e, s[0]) > key(e, v) and key(e, s[0]) not in yanked[e, n]
                                   and not inside(e, s[0], fixed)]
                        self.assertEqual(closers, [], (d, e, n, advisory_id, plan, slots))


class Takeover(ServiceCase):
    """A stage-1 document: this service's own export with every plain ecosystem taken out of
    bodies and responses, format exposure-state/1, as the stage-1 service writes it."""

    def stage1_document(self):
        c = self.client
        for v in ("1.0.0", "1.1.0", "1.2.0"):
            c.post("/releases", FEED, {"package": "libz", "version": v, "day": 0})
        c.post("/releases", FEED, {"package": "libz", "version": "1.0.0", "day": 0})      # refused
        c.post("/advisories", FEED, {"advisory_id": "A1", "package": "libz", "severity": 80,
                                     "ranges": [{"introduced": None, "fixed": "1.2.0"}],
                                     "likelihood": 5, "day": 0})
        c.post("/deployments/d1/scans", SCANNER, {"day": 0, "packages": [{"package": "libz", "version": "1.0.0"}]})
        c.post("/deployments/d3/scans", SCANNER, {"day": 1, "packages": [{"package": "libz", "version": "1.1.0"}]})
        c.post("/plans", OPS, {"day": 1, "slots": 2})
        c.post("/tokens", OPS, {"role": "feed", "token": "feed-2", "day": 1})
        document = json.loads(c.send("GET", "/_test/export").text)
        records = []
        for record in map(json.loads, document["records"]):
            response = json.loads(record["response"])
            records.append(json.loads(canon({**record, "response": json.dumps(strip(response), separators=(",", ":"))})))
        records = [canon(r) for r in records]
        base = canon(document["base"])
        return {"format": "exposure-state/1", "base": document["base"],
                "records": [json.loads(r) for r in records], "digest": digest(base, records)}, records

    def test_a_stage1_export_continues_here(self):
        document, records = self.stage1_document()
        with tempfile.TemporaryDirectory() as other:
            app = App(other)
            try:
                c = Client(app)
                self.assertEqual(c.send("POST", "/_test/import", raw=json.dumps(document).encode()).status, 204)
                for text in records:          # every completed response comes back as it was
                    record = json.loads(text)
                    token = {"feed": "feed-2", "scanner": SCANNER, "ops": OPS}[record["caller"]]
                    again = c.post(record["path"], token, record["body"], key=record["key"])
                    self.assertEqual((again.status, again.text), (record["status"], record["response"]))
                    self.assertNotIn('"ecosystem"', again.text)
                self.assertEqual(c.get("/exposures", OPS).text, self.client.get("/exposures", OPS).text)
                self.assertEqual(c.get("/summary", OPS).text, self.client.get("/summary", OPS).text)
                self.refused(c.post("/plans", OPS, {"day": 1, "slots": 0}), 409, "already_planned")
                self.refused(c.get("/summary", FEED), 401, "unauthenticated")
                app.log.close()
                app = App(other)                                   # and after a restart
                c = Client(app)
                record = json.loads(records[-1])
                again = c.post(record["path"], OPS, record["body"], key=record["key"])
                self.assertEqual(again.text, record["response"])
                self.assertTrue(json.loads(c.send("GET", "/_test/export").text)["format"].endswith("/3"))
            finally:
                app.log.close()

    def test_a_changed_stage1_document_is_refused(self):
        document, records = self.stage1_document()
        before = self.client.send("GET", "/_test/export").text
        for change in ("response", "status", "format"):
            forged = json.loads(json.dumps(document))
            if change == "response":
                forged["records"][0]["response"] = forged["records"][0]["response"].replace("1.0.0", "1.0.1")
            elif change == "status":
                forged["records"][0]["status"] = 200
            else:
                forged["format"] = "exposure-state/9"
            forged["digest"] = digest(canon(forged["base"]), [canon(r) for r in forged["records"]])
            self.refused(self.client.send("POST", "/_test/import", raw=json.dumps(forged).encode()),
                         422, "validation_failed")
            self.assertEqual(self.client.send("GET", "/_test/export").text, before)
        del records


def strip(value):
    """`value` without `"ecosystem": "plain"` members."""
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if not (k == "ecosystem" and v == "plain")}
    if isinstance(value, list):
        return [strip(v) for v in value]
    return value


if __name__ == "__main__":
    unittest.main()
