"""Stage 3: requirements, `via`, rules 3 and 4 over sets, reading the past, takeover of a
stage-2 export (spec stage-3.md)."""
import itertools
import json
import random
import tempfile
import unittest

from app import bundles, planner
from app.service import App, canon, digest
from app.versions import key
from tests.helpers import FEED, OPS, SCANNER, Client, ServiceCase, fleet
from tests.test_stage2 import mutations

T1, T2 = "team-t1", "team-t2"


def release(c, package, version, *requires, ecosystem="wren", day=0, status=201):
    """A release; `requires` are (package, introduced, fixed)."""
    got = c.post("/releases", FEED, {
        "ecosystem": ecosystem, "package": package, "version": version, "day": day,
        "requires": [{"package": p, "range": {"introduced": i, "fixed": f}} for p, i, f in requires]})
    assert got.status == status, got.text
    return got


def scan(c, deployment_id, day, ecosystem="wren", **running):
    got = c.post(f"/deployments/{deployment_id}/scans", SCANNER, {"day": day, "packages": [
        {"ecosystem": ecosystem, "package": p, "version": v} for p, v in sorted(running.items())]})
    assert got.status == 200, got.text
    return got


def advise(c, advisory_id, package, fixed, ecosystem="wren", day=0, severity=80, introduced=None):
    got = c.post("/advisories", FEED, {
        "advisory_id": advisory_id, "ecosystem": ecosystem, "package": package,
        "ranges": [{"introduced": introduced, "fixed": fixed}], "severity": severity,
        "likelihood": 100, "day": day})
    assert got.status == 201, got.text


class Requirements(ServiceCase):
    def test_the_release_shows_what_it_requires(self):
        c = self.client
        got = release(c, "api", "1.0.0", ("libz", "1.0.0", "2.0.0")).json["release"]
        self.assertEqual(got, {"ecosystem": "wren", "package": "api", "version": "1.0.0", "day": 0,
                               "requires": [{"package": "libz",
                                             "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]})
        self.assertEqual(release(c, "libz", "1.0.0").json["release"]["requires"], [])
        plain = self.ok(c.post("/releases", FEED, {"package": "p", "version": "1.0.0", "day": 0}), 201)
        self.assertEqual(plain["release"]["requires"], [])
        release(c, "libz", "1.0.0+b1", ("api", None, None), status=409)        # same version
        ten = [(f"d{i}", None, None) for i in range(10)]
        release(c, "big", "1.0.0", *ten)

    def test_what_a_requirement_may_not_be(self):
        c = self.client
        good = {"ecosystem": "wren", "package": "api", "version": "1.0.0", "day": 0,
                "requires": [{"package": "libz", "range": {"introduced": "1.0.0", "fixed": "2.0.0"}}]}
        bad = [None, {}, "libz", [None], [[]], [{}],
               [{"package": "libz"}], [{"range": {"introduced": None, "fixed": None}}],
               [{"package": "libz", "range": {"introduced": None}}],
               [{"package": "libz", "range": {"introduced": None, "fixed": None, "x": 1}}],
               [{"package": "libz", "range": {"introduced": None, "fixed": None}, "ecosystem": "wren"}],
               [{"package": "api", "range": {"introduced": None, "fixed": None}}],           # own
               [{"package": "libz", "range": {"introduced": None, "fixed": None}}] * 2,      # twice
               [{"package": f"p{i}", "range": {"introduced": None, "fixed": None}} for i in range(11)],
               [{"package": "Libz", "range": {"introduced": None, "fixed": None}}],
               [{"package": "libz", "range": {"introduced": "2.0.0", "fixed": "1.0.0"}}],
               [{"package": "libz", "range": {"introduced": "1.0.0", "fixed": "1.0.0+b"}}],  # same
               [{"package": "libz", "range": {"introduced": "1.0", "fixed": None}}],         # heron
               [{"package": "libz", "range": None}], [{"package": "libz", "range": []}],
               [{"package": 5, "range": {"introduced": None, "fixed": None}}]]
        for value in bad:
            self.refused(c.post("/releases", FEED, {**good, "requires": value}), 422, "validation_failed")
        self.refused(c.get("/advisories/x", OPS), 404, "not_found")
        self.ok(c.post("/releases", FEED, good), 201)                  # nothing was stored before


class Via(ServiceCase):
    def via(self):
        return {(e["deployment_id"], e["advisory_id"]): e["via"]
                for e in self.ok(self.client.get("/exposures", OPS, limit=500))["exposures"]}

    def test_top_level_packages(self):
        c = self.client
        release(c, "libz", "1.0.0")
        release(c, "mid", "1.0.0", ("libz", None, None))
        release(c, "api", "1.0.0", ("mid", None, None))
        release(c, "worker", "1.0.0", ("libz", "2.0.0", None))     # does not hold: still an edge
        release(c, "lone", "1.0.0", ("ghost", None, None))         # requires what is not run
        release(c, "x", "1.0.0", ("y", None, None))
        release(c, "y", "1.0.0", ("x", None, None))                 # a cycle, nothing above it
        for name in ("libz", "mid", "api", "worker", "lone", "x", "y"):
            advise(c, f"A-{name}", name, "9.0.0")
        scan(c, "d3", 0, libz="1.0.0", mid="1.0.0", api="1.0.0", worker="1.0.0", lone="1.0.0",
             x="1.0.0", y="1.0.0")
        self.assertEqual(self.via(), {("d3", "A-libz"): ["api", "worker"], ("d3", "A-mid"): ["api"],
                                      ("d3", "A-api"): ["api"], ("d3", "A-worker"): ["worker"],
                                      ("d3", "A-lone"): ["lone"], ("d3", "A-x"): [], ("d3", "A-y"): []})
        scan(c, "d3", 1, libz="1.0.0", mid="1.0.0")                 # api and worker gone
        self.assertEqual(self.via(), {("d3", "A-libz"): ["mid"], ("d3", "A-mid"): ["mid"]})
        release(c, "mid", "2.0.0", day=1)                           # a release changes nothing run
        self.assertEqual(self.via(), {("d3", "A-libz"): ["mid"], ("d3", "A-mid"): ["mid"]})

    def test_the_same_name_in_two_ecosystems_is_never_mixed(self):
        c = self.client
        release(c, "libz", "1.0.0", ecosystem="plain")
        release(c, "libz", "1.0.0")
        release(c, "api", "1.0.0", ("libz", None, None))
        advise(c, "P", "libz", "9.0.0", ecosystem="plain")
        advise(c, "W", "libz", "9.0.0")
        c.post("/deployments/d3/scans", SCANNER, {"day": 0, "packages": [
            {"ecosystem": "plain", "package": "libz", "version": "1.0.0"},
            {"ecosystem": "wren", "package": "libz", "version": "1.0.0"},
            {"ecosystem": "wren", "package": "api", "version": "1.0.0"}]})
        self.assertEqual(self.via(), {("d3", "P"): ["libz"], ("d3", "W"): ["api"]})


class Past(ServiceCase):
    def history(self):
        c = self.client
        release(c, "libz", "1.0.0")
        release(c, "libz", "1.1.0")
        release(c, "api", "1.0.0", ("libz", None, None))
        advise(c, "A1", "libz", "1.1.0", severity=95)                           # fix_by = open + 7
        scan(c, "d1", 0, libz="1.0.0")
        scan(c, "d3", 1, libz="1.0.0+b1", api="1.0.0")
        self.ok(c.post("/advisories/A1/exploited", FEED, {"day": 3}))
        self.ok(c.post("/deployments/d3/changes", OPS, {"day": 4, "criticality": 5}))
        scan(c, "d1", 5, libz="1.1.0")                                          # closes d1's
        scan(c, "d1", 5, libz="1.0.0")                                          # and reopens, same day
        scan(c, "d3", 6, libz="1.1.0")                                          # closes d3's
        self.ok(c.post("/releases", FEED, {"package": "x", "version": "1.0.0", "day": 13}), 201)

    def rows(self, day, token=OPS, **params):
        return [(e["deployment_id"], e["version"], e["via"], e["opened_day"], e["exploited"], e["overdue"])
                for e in self.ok(self.client.get("/exposures", token, as_of=day, **params))["exposures"]]

    def test_exposures_summary_and_deployments_as_they_stood(self):
        self.history()
        c = self.client
        self.assertEqual(self.rows(0), [("d1", "1.0.0", ["libz"], 0, False, False)])
        self.assertEqual(self.rows(2), [("d1", "1.0.0", ["libz"], 0, False, False),
                                        ("d3", "1.0.0+b1", ["api"], 1, False, False)])
        self.assertEqual(self.rows(3)[0][4], True)                              # flagged on day 3
        self.assertEqual(self.rows(5), [("d1", "1.0.0", ["libz"], 5, True, False),
                                        ("d3", "1.0.0+b1", ["api"], 1, True, False)])
        self.assertEqual(self.rows(6), [("d1", "1.0.0", ["libz"], 5, True, False)])
        self.assertEqual(self.rows(9), [("d1", "1.0.0", ["libz"], 5, True, False)])
        self.assertEqual(self.rows(12), [("d1", "1.0.0", ["libz"], 5, True, False)])   # fix_by 12
        self.assertEqual(self.rows(13), [("d1", "1.0.0", ["libz"], 5, True, True)])
        self.assertEqual(self.rows(5, token=T2), [])                            # d1, d3 are t1's
        self.assertEqual(self.rows(5, token=T1, deployment_id="d3"), [("d3", "1.0.0+b1", ["api"], 1, True, False)])
        self.assertEqual(self.rows(2, limit=1), self.rows(2)[:1])
        self.assertEqual(self.rows(2, after="d1/A1"), self.rows(2)[1:])
        self.assertEqual(self.ok(c.get("/summary", OPS, as_of=2)),
                         {"day": 2, "open_exposures": 2, "overdue": 0, "exploited_open": 0,
                          "risk": 3 * 95 + 1 * 95})
        self.assertEqual(self.ok(c.get("/summary", OPS, as_of=4)),
                         {"day": 4, "open_exposures": 2, "overdue": 0, "exploited_open": 2,
                          "risk": 3 * 95 * 10 + 5 * 95 * 10})
        self.assertEqual(self.ok(c.get("/summary", OPS, as_of=12))["risk"], 3 * 95 * 10)
        self.assertEqual(self.ok(c.get("/summary", OPS, as_of=13))["risk"], 3 * 95 * 10 * 5)
        d3 = lambda day: self.ok(c.get("/deployments/d3", OPS, as_of=day))["deployment"]  # noqa: E731
        self.assertEqual((d3(0)["packages"], d3(0)["last_scan_day"], d3(0)["criticality"]), ([], None, 1))
        self.assertEqual((d3(3)["last_scan_day"], d3(3)["criticality"], len(d3(3)["packages"])), (1, 1, 2))
        self.assertEqual((d3(4)["criticality"], d3(6)["packages"]),
                         (5, [{"ecosystem": "wren", "package": "libz", "version": "1.1.0"}]))

    def test_the_highest_day_is_now_and_the_past_stays(self):
        self.history()
        c = self.client
        now = self.ok(c.get("/exposures", OPS))
        self.assertEqual(self.ok(c.get("/exposures", OPS, as_of=13)), now)
        self.assertEqual({k: v for k, v in self.ok(c.get("/summary", OPS, as_of=13)).items()},
                         self.ok(c.get("/summary", OPS)))
        self.assertEqual(self.ok(c.get("/deployments/d3", OPS, as_of=13)), self.ok(c.get("/deployments/d3", OPS)))
        before = [c.get("/exposures", OPS, as_of=d).text for d in range(14)] + \
            [c.get("/summary", OPS, as_of=d).text for d in range(14)]
        scan(self.client, "d1", 14, libz="1.1.0")
        self.restart()
        c = self.client
        after = [c.get("/exposures", OPS, as_of=d).text for d in range(14)] + \
            [c.get("/summary", OPS, as_of=d).text for d in range(14)]
        self.assertEqual(after, before)

    def test_what_as_of_may_be(self):
        self.history()
        c = self.client
        for bad in ("-1", "1.5", "1e1", "", "abc", "14", "+1", " 1", "1234567890", "١"):
            for path in ("/exposures", "/summary", "/deployments/d1"):
                self.refused(c.get(path, OPS, as_of=bad), 422, "validation_failed")
        self.refused(c.send("GET", "/summary?as_of=1&as_of=2", OPS), 422, "validation_failed")
        self.refused(c.get("/exposures", OPS, as_of=99, limit=0), 422, "validation_failed")
        self.refused(c.get("/exposures", T2, as_of=99, deployment_id="d1"), 404, "not_found")
        self.refused(c.get("/deployments/d1", T2, as_of=99), 404, "not_found")
        self.ok(c.get("/exposures", OPS, as_of="00"))


ECOS = ("wren", "plain")
VERSIONS = ("1.0.0", "1.1.0", "2.0.0", "3.0.0")


def tiny_world(rng):
    """Packages p0..p3 of one ecosystem, releases with random requirements, one deployment
    running some of them, some yanks, one advisory per run package."""
    kind = rng.choice(ECOS)
    names = ["p0", "p1", "p2", "p3"]
    releases = {}
    for name in names:
        for v in rng.sample(VERSIONS, rng.randint(1, 4)):
            needs = []
            for dep in rng.sample([n for n in names if n != name], rng.randint(0, 2)):
                low, high = sorted(rng.sample([None, *VERSIONS], 2), key=lambda x: (x is not None, x or ""))
                if low is not None and high is not None and key(kind, low) >= key(kind, high):
                    low, high = high, low
                needs.append((dep, low if rng.random() < 0.6 else None, high if rng.random() < 0.7 else None))
            releases[name, v] = needs
    yanked = {r for r in releases if rng.random() < 0.15}
    running = {}
    for name in rng.sample(names, rng.randint(1, 4)):
        options = [v for (n, v) in releases if n == name]
        if options:
            running[name] = rng.choice(options)
    return kind, names, releases, yanked, running


def oracle_valid(kind, releases, running, moves):
    """Spec stage 3 rule 3, from its words: after the moves, every requirement of a moved
    package holds, and every requirement on a moved package holds."""
    now = {**running, **moves}
    for holder, version in now.items():
        for dep, low, high in releases[holder, version]:
            if holder in moves or dep in moves:
                there = now.get(dep)
                if there is None:
                    return False
                if (low is not None and key(kind, there) < key(kind, low)) or \
                        (high is not None and key(kind, there) >= key(kind, high)):
                    return False
    return True


def oracle_sets(kind, releases, yanked, running, fixed):
    """Every set of new moves (each run package not already moved: unchanged, or a live newer
    release) that is valid together with `fixed`."""
    free = [n for n in running if n not in fixed]
    choices = []
    for name in free:
        newer = [v for (n, v) in releases if n == name and (n, v) not in yanked
                 and key(kind, v) > key(kind, running[name])]
        choices.append([None, *newer])
    for combo in itertools.product(*choices):
        moves = {n: v for n, v in zip(free, combo) if v is not None}
        if moves and oracle_valid(kind, releases, running, {**fixed, **moves}):
            yield moves


class Oracle(unittest.TestCase):
    """`bundles.broken` and `bundles.complete` against the brute force, on random tiny
    worlds built through the API."""

    def test_rule3_and_rule4_sets(self):  # pylint: disable=too-many-locals
        for seed in range(300):
            rng = random.Random(seed)
            kind, names, releases, yanked, running = tiny_world(rng)
            folder = tempfile.TemporaryDirectory()
            app = App(folder.name)
            c = Client(app)
            try:
                self.assertEqual(c.send("POST", "/_test/reset", body=fleet()).status, 204)
                for (name, v), needs in sorted(releases.items()):
                    release(c, name, v, *needs, ecosystem=kind)
                for name, v in sorted(yanked):
                    self.assertEqual(c.post("/yanks", FEED, {"ecosystem": kind, "package": name,
                                                             "version": v, "day": 0}).status, 200)
                scan(c, "d1", 0, ecosystem=kind, **running)
                state, deployment = app.state, app.state.deployments["d1"]
                as_moves = lambda m: {(kind, n): (key(kind, v), v) for n, v in m.items()}  # noqa: E731
                fixed_names = dict(rng.sample(sorted(running.items()), 0))
                everything = list(oracle_sets(kind, releases, yanked, running, fixed_names))
                for moves in everything[:50]:
                    self.assertIsNone(bundles.broken(state, deployment, as_moves(moves)), (seed, moves))
                for fixed in [{}, *everything[:20]]:          # one move added to an allowed set
                    for name in running:
                        if name in fixed:
                            continue
                        for v in [v for (n, v) in releases if n == name]:
                            single = as_moves({name: v})
                            whole = bundles.broken(state, deployment, {**as_moves(fixed), **single})
                            alone = bundles.broken_by(state, deployment, as_moves(fixed), (kind, name),
                                                      single[kind, name])
                            self.assertEqual(alone is None, whole is None, (seed, fixed, name, v))
                for name in running:
                    for v in [v for (n, v) in releases if n == name]:
                        if key(kind, v) <= key(kind, running[name]) or (name, v) in yanked:
                            continue
                        for budget in (1, 2, 4):
                            plan = planner.Plan(budget)
                            want = any(m.get(name) == v and plan.fits(as_moves(m)) for m in everything)
                            got = bundles.complete(state, deployment, {}, as_moves({name: v}), plan.fits)
                            self.assertEqual(got is not None, want, (seed, name, v, budget, running))
                            if got is not None:
                                named = {k[1]: t for k, (_, t) in got.items()}
                                self.assertTrue(oracle_valid(kind, releases, running, named), (seed, named))
                                self.assertTrue(plan.fits(got))
                                self.assertEqual(named[name], v)
                bad_moves = [m for m in self.all_moves(kind, releases, running)
                             if not oracle_valid(kind, releases, running, m)]
                for moves in bad_moves[:50]:
                    self.assertIsNotNone(bundles.broken(state, deployment, as_moves(moves)), (seed, moves))
            finally:
                app.log.close()
                folder.cleanup()

    @staticmethod
    def all_moves(kind, releases, running):
        names = list(running)
        choices = [[None, *[v for (n, v) in releases if n == name and key(kind, v) > key(kind, running[name])]]
                   for name in names]
        for combo in itertools.product(*choices):
            moves = {n: v for n, v in zip(names, combo) if v is not None}
            if moves:
                yield moves


class SpecExample(ServiceCase):
    """Stage 3 "Plans": libz, api and worker at 1.0.0 and the three-slot set."""

    def build(self):
        c = self.client
        release(c, "libz", "1.0.0")
        release(c, "libz", "1.1.0")
        release(c, "libz", "2.0.0")
        release(c, "api", "1.0.0", ("libz", None, "1.1.0"))
        release(c, "worker", "1.0.0", ("libz", None, "1.1.0"))
        release(c, "api", "2.0.0", ("libz", "1.1.0", None))
        release(c, "worker", "2.0.0", ("libz", "1.1.0", "2.0.0"))
        advise(c, "A1", "libz", "1.1.0")
        scan(c, "d3", 0, libz="1.0.0", api="1.0.0", worker="1.0.0")

    def test_three_slots_close_it(self):
        self.build()
        for day, policy in ((0, planner.POLICY), (1, planner.baseline)):
            self.app.policy = policy
            got = self.ok(self.client.post("/plans", OPS, {"day": day, "slots": 3}), 201)["plan"]["upgrades"]
            self.assertEqual([(u["package"], u["version"]) for u in got],
                             [("api", "2.0.0"), ("libz", "1.1.0"), ("worker", "2.0.0")], policy)

    def test_two_slots_do_not(self):
        self.build()
        for day, policy in ((0, planner.POLICY), (1, planner.baseline)):
            self.app.policy = policy
            self.assertEqual(self.ok(self.client.post("/plans", OPS, {"day": day, "slots": 2}),
                                     201)["plan"]["upgrades"], [])


class Plans(unittest.TestCase):
    """Every plan of both policies against the oracle: each deployment's moves valid
    together, slots within `slots`, and an under-full plan leaving no closable set."""

    def test_random_worlds(self):
        for seed in range(120):
            for policy in (planner.POLICY, planner.baseline):
                with self.subTest(seed=seed, policy=policy):
                    self.play(seed, policy)

    def test_single_moves_are_never_left_out_for_lack_of_time(self):
        """Rule 4's single moves are swept to the end whatever the clock: with every deadline
        already passed, an under-full plan still leaves no allowed single move that closes
        an exposure (only searches for sets of several moves stop at a deadline)."""
        late = planner.Regret(glimpse=0, stop=0, limit=0)
        for seed in range(120):
            with self.subTest(seed=seed):
                self.play(seed, late, largest=1)

    def play(self, seed, policy, largest=None):  # pylint: disable=too-many-locals
        """`largest`: check only sets of at most that many moves for rule 4."""
        rng = random.Random(seed)
        kind, _, releases, yanked, _ = tiny_world(rng)
        folder = tempfile.TemporaryDirectory()
        app = App(folder.name, policy)
        c = Client(app)
        try:
            reset = fleet(3)
            for row in reset["deployments"]:
                row["windows"] = [0, 1, 2, 3, 4, 5, 6]
            self.assertEqual(c.send("POST", "/_test/reset", body=reset).status, 204)
            for (name, v), needs in sorted(releases.items()):
                release(c, name, v, *needs, ecosystem=kind)
            for name, v in sorted(yanked):
                c.post("/yanks", FEED, {"ecosystem": kind, "package": name, "version": v, "day": 0})
            runs = {}
            for d in ("d1", "d2", "d3"):
                running = {}
                for name in rng.sample(["p0", "p1", "p2", "p3"], rng.randint(1, 4)):
                    options = [v for (n, v) in releases if n == name]
                    running[name] = rng.choice(options)
                runs[d] = running
                scan(c, d, 0, ecosystem=kind, **running)
            advisories = {}
            for i, name in enumerate(sorted({n for r in runs.values() for n in r})):
                fixed = rng.choice(VERSIONS[1:])
                advise(c, f"A{i}", name, fixed, ecosystem=kind)
                advisories[f"A{i}"] = (name, fixed)
            slots = rng.randint(0, 4)
            got = c.post("/plans", OPS, {"day": 0, "slots": slots})
            self.assertEqual(got.status, 201, got.text)
            plan = got.json["plan"]["upgrades"]
            moves = {d: {u["package"]: u["version"] for u in plan if u["deployment_id"] == d} for d in runs}
            shared, plain = set(), 0
            for u in plan:
                if u["ecosystem"] == "plain":
                    plain += 1
                else:
                    shared.add((u["package"], key(kind, u["version"])))
            used = plain + len(shared)
            self.assertLessEqual(used, slots, plan)
            for d, mine in moves.items():
                if mine:
                    self.assertTrue(oracle_valid(kind, releases, runs[d], mine), (d, mine))
                    for name, v in mine.items():
                        self.assertNotIn((name, v), yanked)
                        self.assertGreater(key(kind, v), key(kind, runs[d][name]))
            if used >= slots:
                return
            for d, running in runs.items():
                for advisory_id, (name, fixed) in advisories.items():
                    if name not in running or name in moves[d] or key(kind, running[name]) >= key(kind, fixed):
                        continue
                    for extra in oracle_sets(kind, releases, yanked, running, moves[d]):
                        if name not in extra or key(kind, extra[name]) < key(kind, fixed)                                 or (largest is not None and len(extra) > largest):
                            continue
                        cost = sum(1 for n in extra if kind == "plain") + len(
                            {(n, key(kind, v)) for n, v in extra.items()} - shared) * (kind != "plain")
                        self.assertGreater(used + cost, slots, (d, advisory_id, extra, plan, slots))
        finally:
            app.log.close()
            folder.cleanup()


class Takeover(ServiceCase):
    """A stage-2 document: this service's export without `requires: []` and `via`, format
    exposure-state/2, no floor."""

    def stage2_document(self):
        c = self.client
        for v in ("1.0.0", "1.1.0"):
            c.post("/releases", FEED, {"ecosystem": "heron", "package": "libz", "version": v, "day": 0})
        c.post("/advisories", FEED, {"advisory_id": "A1", "ecosystem": "heron", "package": "libz",
                                     "ranges": [{"introduced": None, "fixed": "1.1.0"}], "severity": 80,
                                     "likelihood": 5, "day": 1})
        c.post("/deployments/d1/scans", SCANNER, {"day": 2, "packages": [
            {"ecosystem": "heron", "package": "libz", "version": "1.0"}]})
        c.post("/freezes", T1, {"deployment_id": "d1", "from": 3, "until": 4, "day": 3})
        c.post("/releases", FEED, {"ecosystem": "heron", "package": "libz", "version": "1.0.0", "day": 9})
        document = json.loads(c.send("GET", "/_test/export").text)
        records = []
        for record in map(json.loads, document["records"]):
            response = json.dumps(strip(json.loads(record["response"])), separators=(",", ":"))
            records.append(canon({**record, "response": response}))
        base = canon(document["base"])
        return {"format": "exposure-state/2", "base": document["base"],
                "records": [json.loads(r) for r in records], "digest": digest(base, records)}, records

    def test_a_stage2_export_continues_here_with_a_floor(self):
        document, records = self.stage2_document()
        with tempfile.TemporaryDirectory() as other:
            app = App(other)
            try:
                c = Client(app)
                self.assertEqual(c.send("POST", "/_test/import", raw=json.dumps(document).encode()).status, 204)
                for text in records:
                    record = json.loads(text)
                    token = {"feed": FEED, "scanner": SCANNER, "ops": OPS, "team:t1": T1}[record["caller"]]
                    again = c.post(record["path"], token, record["body"], key=record["key"])
                    self.assertEqual((again.status, again.text), (record["status"], record["response"]))
                self.refused(c.get("/summary", OPS, as_of=2), 422, "validation_failed")   # floor 3
                self.ok(c.get("/summary", OPS, as_of=3))
                self.refused(c.get("/deployments/d1", OPS, as_of=1), 422, "validation_failed")
                app.log.close()
                app = App(other)                                     # the floor survives a kill
                c = Client(app)
                self.refused(c.get("/exposures", OPS, as_of=2), 422, "validation_failed")
                mine = c.send("GET", "/_test/export").text
                self.assertEqual(json.loads(mine)["floor"], 3)
                self.assertEqual(c.send("POST", "/_test/import", raw=mine.encode()).status, 204)
                self.refused(c.get("/summary", OPS, as_of=2), 422, "validation_failed")
                forged = json.loads(mine)
                forged["floor"] = 0
                self.refused(c.send("POST", "/_test/import", raw=json.dumps(forged).encode()),
                             422, "validation_failed")
            finally:
                app.log.close()


def strip(value):
    """`value` without `"requires": []` and `via` members (stage 2 never wrote them)."""
    if isinstance(value, dict):
        return {k: strip(v) for k, v in value.items() if not (k == "requires" and v == []) and k != "via"}
    if isinstance(value, list):
        return [strip(v) for v in value]
    return value


class NoServerErrors(ServiceCase):
    WRONG = ([], {}, None, 1.5, True, -1, "", "x" * 300, ["1.0.0"], {"a": []}, 10 ** 30)

    def test_requires_and_as_of_of_every_type(self):
        c = self.client
        body = {"ecosystem": "wren", "package": "api", "version": "1.0.0", "day": 0,
                "requires": [{"package": "libz", "range": {"introduced": "1.0.0", "fixed": None}}]}
        for mutated in mutations(body, self.WRONG):
            got = c.post("/releases", FEED, mutated)
            self.assertLess(got.status, 500, (mutated, got.text))
        for value in ("[]", "{}", "null", "1.5", "-1", "", "x" * 300, "%00", "1" * 50, "true"):
            for path in ("/exposures", "/summary", "/deployments/d1"):
                got = c.send("GET", f"{path}?as_of={value}", OPS)
                self.assertEqual(got.status, 422, (path, value, got.text))


if __name__ == "__main__":
    unittest.main()
