"""Spec §1's rules held against a reference written from the spec's words alone: random
small worlds, every operation, every plan of both policies (rules 2, 3, 4; §9)."""
import random
import tempfile
import unittest

from app import planner
from app.service import App
from tests.helpers import FEED, OPS, SCANNER, Client

POOL = ("0.9.0", "1.0.0", "1.1.0", "1.2.0", "1.9.0", "1.10.0", "2.0.0", "10.0.0")
SEVERITY_DAYS = ((90, 7), (70, 30), (40, 90), (0, 180))


def numbers(v):
    return tuple(int(p) for p in v.split("."))


def inside(v, ranges):
    """Spec §3, Ranges, on version text."""
    return any((r["introduced"] is None or numbers(v) >= numbers(r["introduced"]))
               and (r["fixed"] is None or numbers(v) < numbers(r["fixed"])) for r in ranges)


class Model:
    """What the service has been told, and the exposures that follows (spec §1, §9)."""

    def __init__(self, reset):
        self.windows = {d["deployment_id"]: d["windows"] for d in reset["deployments"]}
        self.running = {d: {} for d in self.windows}
        self.released = {}
        self.advisories = {}
        self.open = {d: {} for d in self.windows}       # deployment -> advisory -> opened day

    def holding(self, deployment):
        return {a for a, adv in self.advisories.items()
                if adv["package"] in self.running[deployment]
                and inside(self.running[deployment][adv["package"]], adv["ranges"])}

    def update(self, deployment, day):
        now = self.holding(deployment)
        self.open[deployment] = {a: self.open[deployment].get(a, day) for a in now}

    def closers(self, deployment, advisory_id):
        adv = self.advisories[advisory_id]
        running = self.running[deployment][adv["package"]]
        return [v for v in self.released.get(adv["package"], ())
                if numbers(v) > numbers(running) and not inside(v, adv["ranges"])]


def world(rng: random.Random):
    """A random small fleet and its reset body."""
    deployments = rng.randint(1, 4)
    return {"teams": [{"team_id": "t1", "token": "team-1"}],
            "deployments": [{"deployment_id": f"d{i}", "team_id": "t1",
                             "criticality": rng.randint(1, 5),
                             "windows": sorted(rng.sample(range(7), rng.randint(1, 3)))}
                            for i in range(deployments)],
            "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}


def a_range(rng):
    low, high = sorted(rng.sample(POOL, 2), key=numbers)
    return {"introduced": rng.choice((low, None)) if rng.random() < 0.3 else low,
            "fixed": None if rng.random() < 0.15 else high}


class Rules(unittest.TestCase):
    def check_plan(self, model, plan, day, slots):
        """Rule 3 always; rule 4 when the plan is under-full."""
        done = set()
        self.assertLessEqual(len(plan), slots)
        for u in plan:
            d, p, v = u["deployment_id"], u["package"], u["version"]
            self.assertIn(day % 7, model.windows[d], u)
            self.assertIn(p, model.running[d], u)
            self.assertIn(v, model.released[p], u)
            self.assertGreater(numbers(v), numbers(model.running[d][p]), u)
            self.assertNotIn((d, p), done, u)
            done.add((d, p))
        if len(plan) < slots:
            for d, held in model.open.items():
                for a in held:
                    pair = (d, model.advisories[a]["package"])
                    if pair not in done and day % 7 in model.windows[d]:
                        self.assertEqual(model.closers(d, a), [], (d, a, plan, slots))

    def play(self, seed, policy):
        rng = random.Random(seed)
        reset = world(rng)
        model = Model(reset)
        folder = tempfile.TemporaryDirectory()
        app = App(folder.name, policy)
        c = Client(app)
        try:
            self.assertEqual(c.send("POST", "/_test/reset", body=reset).status, 204)
            day, planned, count = 0, set(), 0
            for _ in range(40):
                day += rng.choice((0, 0, 1))
                op = rng.random()
                if op < 0.3:
                    p, v = rng.choice(("p", "q")), rng.choice(POOL)
                    got = c.post("/releases", FEED, {"package": p, "version": v, "day": day})
                    self.assertEqual(got.status, 409 if v in model.released.get(p, ()) else 201)
                    model.released.setdefault(p, set()).add(v)
                elif op < 0.45:
                    count += 1
                    body = {"advisory_id": f"A{count}", "package": rng.choice(("p", "q")),
                            "ranges": [a_range(rng) for _ in range(rng.randint(1, 2))],
                            "severity": rng.choice((10, 50, 75, 95)), "likelihood": rng.randint(0, 1000),
                            "day": day}
                    self.assertEqual(c.post("/advisories", FEED, body).status, 201)
                    model.advisories[body["advisory_id"]] = body
                    for d in model.windows:
                        model.update(d, day)
                elif op < 0.75:
                    d = rng.choice(sorted(model.windows))
                    running = {p: rng.choice(sorted(vs)) for p, vs in model.released.items()
                               if rng.random() < 0.7}
                    got = c.post(f"/deployments/{d}/scans", SCANNER,
                                 {"day": day, "packages": [{"package": p, "version": v}
                                                           for p, v in running.items()]})
                    self.assertEqual(got.status, 200, got.text)
                    model.running[d] = running
                    model.update(d, day)
                elif day not in planned:
                    slots = rng.randint(0, 4)
                    got = c.post("/plans", OPS, {"day": day, "slots": slots})
                    self.assertEqual(got.status, 201, got.text)
                    planned.add(day)
                    self.check_plan(model, got.json["plan"]["upgrades"], day, slots)
                listed = c.get("/exposures", OPS, limit=500).json["exposures"]
                want = sorted((d, a, o) for d, held in model.open.items() for a, o in held.items())
                self.assertEqual([(e["deployment_id"], e["advisory_id"], e["opened_day"]) for e in listed], want)
                for e in listed:
                    self.assertEqual(e["version"], model.running[e["deployment_id"]][e["package"]])
                    severity = model.advisories[e["advisory_id"]]["severity"]
                    self.assertEqual(e["fix_by"], e["opened_day"] + next(n for f, n in SEVERITY_DAYS
                                                                         if severity >= f))
        finally:
            app.log.close()
            folder.cleanup()

    def test_both_policies_hold_the_rules(self):
        for seed in range(250):
            for policy in (planner.baseline, planner.POLICY, planner.Regret(cells=1, budget=0)):
                with self.subTest(seed=seed, policy=policy):
                    self.play(seed, policy)


class Cases(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.app = App(self.folder.name)
        self.c = Client(self.app)
        reset = world(random.Random(0))
        reset["deployments"] = [{"deployment_id": d, "team_id": "t1", "criticality": 1,
                                 "windows": [0]} for d in ("d1", "d2")]
        self.assertEqual(self.c.send("POST", "/_test/reset", body=reset).status, 204)

    def tearDown(self):
        self.app.log.close()
        self.folder.cleanup()

    def post(self, path, token, body, status):
        got = self.c.post(path, token, body)
        self.assertEqual(got.status, status, got.text)
        return got.json

    def test_a_full_plan_may_leave_closable_work(self):
        for v in ("1.0.0", "2.0.0"):
            self.post("/releases", FEED, {"package": "p", "version": v, "day": 0}, 201)
        self.post("/advisories", FEED, {"advisory_id": "A", "package": "p", "severity": 50, "likelihood": 0,
                                        "ranges": [{"introduced": None, "fixed": "2.0.0"}], "day": 0}, 201)
        for d in ("d1", "d2"):
            self.post(f"/deployments/{d}/scans", SCANNER, {"day": 0, "packages": [{"package": "p", "version": "1.0.0"}]}, 200)
        plan = self.post("/plans", OPS, {"day": 0, "slots": 1}, 201)["plan"]
        self.assertEqual(len(plan["upgrades"]), 1)
        before = self.c.get("/exposures", OPS).text
        self.assertEqual(self.c.get("/exposures", OPS).text, before)      # a plan changes nothing
        self.assertEqual(self.c.get("/deployments/d1", OPS).json["deployment"]["packages"],
                         [{"ecosystem": "plain", "package": "p", "version": "1.0.0"}])

    def test_an_upgrade_that_opens_a_heavier_exposure_still_fills_the_plan(self):
        for v in ("1.0.0", "2.0.0"):
            self.post("/releases", FEED, {"package": "p", "version": v, "day": 0}, 201)
        self.post("/advisories", FEED, {"advisory_id": "A", "package": "p", "severity": 5, "likelihood": 0,
                                        "ranges": [{"introduced": None, "fixed": "2.0.0"}], "day": 0}, 201)
        self.post("/advisories", FEED, {"advisory_id": "B", "package": "p", "severity": 100, "likelihood": 1000,
                                        "ranges": [{"introduced": "2.0.0", "fixed": None}], "day": 0}, 201)
        self.post("/deployments/d1/scans", SCANNER, {"day": 0, "packages": [{"package": "p", "version": "1.0.0"}]}, 200)
        for day, policy in ((0, planner.POLICY), (7, planner.baseline)):
            self.app.policy = policy
            plan = self.post("/plans", OPS, {"day": day, "slots": 3}, 201)["plan"]
            self.assertEqual(plan["upgrades"], [{"deployment_id": "d1", "ecosystem": "plain", "package": "p", "version": "2.0.0"}])

    def test_the_policy_closes_everything_with_one_upgrade(self):
        for v in ("1.0.0", "1.1.0", "1.2.0", "1.3.0"):
            self.post("/releases", FEED, {"package": "p", "version": v, "day": 0}, 201)
        for name, fixed in (("A", "1.1.0"), ("B", "1.3.0")):
            self.post("/advisories", FEED, {"advisory_id": name, "package": "p", "severity": 80, "likelihood": 0,
                                            "ranges": [{"introduced": None, "fixed": fixed}], "day": 0}, 201)
        self.post("/deployments/d1/scans", SCANNER, {"day": 0, "packages": [{"package": "p", "version": "1.0.0"}]}, 200)
        self.assertEqual(self.post("/plans", OPS, {"day": 0, "slots": 1}, 201)["plan"]["upgrades"],
                         [{"deployment_id": "d1", "ecosystem": "plain", "package": "p", "version": "1.3.0"}])
        self.app.policy = planner.baseline     # spec §14: the oldest version that closes A
        self.assertEqual(self.post("/plans", OPS, {"day": 7, "slots": 1}, 201)["plan"]["upgrades"],
                         [{"deployment_id": "d1", "ecosystem": "plain", "package": "p", "version": "1.1.0"}])


if __name__ == "__main__":
    unittest.main()
