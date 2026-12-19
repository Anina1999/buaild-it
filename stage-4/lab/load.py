"""Spec §2's limits at full size, over HTTP (plan U8). Standard library only.

    python lab/load.py --base http://127.0.0.1:8080 --shape spread [--container NAME]

Builds the full data volume (20 teams, 300 deployments of 30 packages, 100 packages in the
four ecosystems, 3,000 releases, 600 advisories of up to 10 ranges, 180 days of traffic,
versions scanned in other spellings, yanks and freezes) in one of two shapes, then
measures: 50-request bursts, the slow reads and the plan, export and import, and, given
`--container`, a `docker restart --signal KILL` with reads compared after it and the
container's memory. Prints one line per measurement and exits 1 if a limit is missed.

`spread` spreads releases and advisories over the packages; `skewed` puts nearly all of
them on one `heron` package that every deployment runs and every other heron package
requires, so its slot groups and its sets are large; `wide` is `spread` with every
deployment's window open every day, every advisory open from the first release to one of
the last ten and every deployment running one of the first twenty, so nearly every one of
the 9,000 deployment-package pairs is a group with an exposure to close (`lab/rule4.py`). Releases carry requirements (some all
10), and the history is played day by day: advisories, scans, a yank and a freeze every few
days, and a plan every day, each timed; then reads of the past are measured.
"""
from __future__ import annotations

import argparse
import http.client
import json
import random
import subprocess
import sys
import threading
import time
from urllib.parse import urlsplit

FEED, SCANNER, OPS = "load-feed", "load-scanner", "load-ops"
ECOSYSTEMS = ("plain", "wren", "heron", "crane")
FAILED: list[str] = []
IDLE_WRITE = 0.05          # seconds: one write's latency at idle (plan U8 e)
MEMORY = 1024              # MiB: resident memory at full size (plan U8 d)
UNITS = {"B": 1 / 2 ** 20, "KiB": 1 / 1024, "MiB": 1, "GiB": 1024}


def mebibytes(text: str) -> float:
    """`docker stats` memory, such as `47.5MiB`, in MiB."""
    text = text.strip()
    unit = next(u for u in ("KiB", "MiB", "GiB", "B") if text.endswith(u))
    return float(text[:-len(unit)]) * UNITS[unit]


class Http:
    """One keep-alive connection per thread."""

    def __init__(self, base: str):
        parts = urlsplit(base)
        self.host, self.port = parts.hostname, parts.port or 80
        self.local = threading.local()
        self.keys = iter(range(10 ** 9))
        self.slowest = 0.0

    def conn(self) -> http.client.HTTPConnection:
        if getattr(self.local, "conn", None) is None:
            self.local.conn = http.client.HTTPConnection(self.host, self.port, timeout=60)
        return self.local.conn

    def call(self, method, path, token=None, body=None, key=None, timeout_ok=1.0):
        """(status, json or None, seconds)."""
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if key == "auto":
            key = f"load-{next(self.keys)}"
        if key:
            headers["Idempotency-Key"] = key
        data = None if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        for attempt in (0, 1):
            started = time.monotonic()
            try:
                conn = self.conn()
                conn.request(method, path, body=data, headers=headers)
                response = conn.getresponse()
                text = response.read()
                took = time.monotonic() - started
                break
            except (OSError, http.client.HTTPException):
                self.local.conn = None
                if attempt:
                    raise
        if took > timeout_ok:
            FAILED.append(f"{method} {path} took {took:.3f} s")
        self.slowest = max(self.slowest, took)
        return response.status, (json.loads(text) if text[:1] in (b"{", b"[") else text), took


def report(name: str, ok: bool, detail: str) -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}: {detail}", flush=True)
    if not ok:
        FAILED.append(name)


def burst(fn, n=50):
    """Call fn(i) for i < n from n threads released together."""
    barrier, results = threading.Barrier(n), [None] * n

    def run(i):
        barrier.wait()
        try:
            results[i] = fn(i)
        except Exception as error:  # pylint: disable=broad-exception-caught  # counted below
            results[i] = error
    threads = [threading.Thread(target=run, args=(i,)) for i in range(n)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return results


def version(i: int, ecosystem: str = "plain") -> str:
    text = f"{1 + i // 100}.{(i // 10) % 10}.{i % 10}"
    return f"{text}-1" if ecosystem == "crane" else text


def spelled(ecosystem: str, text: str) -> str:
    """The same version written another way."""
    return {"plain": text, "wren": f"{text}+b1", "heron": f"{text}.0",
            "crane": f"0:{text}"}[ecosystem]


def build(api: Http, shape: str, rng: random.Random, revisions: bool = False) -> dict:  # pylint: disable=too-many-locals,too-many-statements,too-many-branches
    """Reset and load the full volume; returns what the measurements need. `revisions`
    (stage 4): every advisory amended (ranges or severity) or withdrawn after it is
    published, some exploit flags dated back (`since`), 8 % of scans arriving 1-14 days
    late, and acceptances of open exposures; drawn from their own random stream, so the
    rest of the history is the same as without them."""
    later = random.Random(f"{shape} revisions")
    pending: dict[int, list] = {}                 # day -> (path, body) of stage-4 requests
    teams = [{"team_id": f"t{i:02}", "token": f"load-team-{i}"} for i in range(20)]
    deployments = [{"deployment_id": f"d{i:03}", "team_id": f"t{i % 20:02}",
                    "criticality": rng.randint(1, 5),
                    "windows": sorted(rng.sample(range(7), rng.choice((1, 2, 7))))}
                   for i in range(300)]
    if shape == "wide":
        for row in deployments:
            row["windows"] = list(range(7))      # every deployment may move every day
    status, _, took = api.call("POST", "/_test/reset", body={
        "teams": teams, "deployments": deployments, "feed_token": FEED,
        "scanner_token": SCANNER, "ops_token": OPS}, timeout_ok=10)
    assert status == 204, status
    packages = [(ECOSYSTEMS[(i + 2) % 4], f"pkg{i:03}") for i in range(100)]    # pkg000 in heron
    if shape in ("spread", "wide"):
        releases = {p: [version(i, p[0]) for i in range(30)] for p in packages}
    else:
        releases = {p: [version(0, p[0])] for p in packages[1:]}
        releases[packages[0]] = [version(i, packages[0][0]) for i in range(2901)]
    hot = packages[0]
    needs = {}                                   # what each package's releases require
    for i, (e, p) in enumerate(packages):
        peers = [q for q in packages[:i] if q[0] == e]
        if shape == "skewed" and e == hot[0] and (e, p) != hot:
            chosen = [hot] + rng.sample([q for q in peers if q != hot], min(2, len(peers) - 1))
        else:
            chosen = rng.sample(peers, min(len(peers), 10 if rng.random() < 0.1 else rng.randint(0, 3)))
        needs[e, p] = [{"package": q, "range": {
            "introduced": None,
            "fixed": None if rng.random() < 0.6 else version(len(releases[d, q]) * 3 // 4, d)}}
            for d, q in chosen]
    for (e, p), versions in releases.items():
        for v in versions:
            assert api.call("POST", "/releases", FEED, {"ecosystem": e, "package": p, "version": v,
                                                        "day": 0, "requires": needs[e, p]},
                            "auto")[0] == 201
    advisories: dict[int, list] = {}
    for i in range(600):
        e, p = hot if shape == "skewed" else packages[i % 100]
        ranges = []
        if shape == "wide":
            ranges.append({"introduced": None, "fixed": version(rng.randint(20, 29), e)})
        for _ in range(0 if shape == "wide" else rng.randint(1, 10) if shape == "spread" else 10):
            low, high = sorted(rng.sample(range(len(releases[e, p]) + 1), 2))
            ranges.append({"introduced": version(low, e), "fixed": version(high, e)})
        advisories.setdefault(i * 180 // 600, []).append(
            {"advisory_id": f"ADV-{i:04}", "ecosystem": e, "package": p, "ranges": ranges,
             "severity": rng.randint(0, 100), "likelihood": rng.randint(0, 1000)})
    older = {p: v[:20] if shape == "wide" else v for p, v in releases.items()}   # what is run
    running = {}
    for d in deployments:
        chosen = [hot] + rng.sample(packages[1:], 29) if shape == "skewed" else rng.sample(packages, 30)
        running[d["deployment_id"]] = {p: rng.choice(older[p]) for p in chosen}

    def scan(deployment_id: str, scan_day: int) -> None:
        packages_run = [{"ecosystem": e, "package": p,
                         "version": spelled(e, v) if rng.random() < 0.2 else v}
                        for (e, p), v in sorted(running[deployment_id].items())]
        if revisions and scan_day and later.random() < 0.08:
            scan_day = max(0, scan_day - later.randint(1, 14))      # a late report
        assert api.call("POST", f"/deployments/{deployment_id}/scans", SCANNER,
                        {"day": scan_day, "packages": packages_run}, "auto")[0] == 200

    plan_times = []
    flagged: set[str] = set()
    for day in range(180):                        # a quarter of history, day by day
        for body in advisories.get(day, ()):
            assert api.call("POST", "/advisories", FEED, {**body, "day": day}, "auto")[0] == 201
            if revisions:
                when, roll, e = day + later.randint(1, 20), later.random(), body["ecosystem"]
                if roll < 0.3:
                    low, high = sorted(later.sample(range(len(releases[e, body["package"]]) + 1), 2))
                    change = {"ranges": [{"introduced": version(low, e), "fixed": version(high, e)}]}
                elif roll < 0.9:
                    change = {"severity": later.randint(0, 100)}
                else:
                    change = None
                path = f"/advisories/{body['advisory_id']}/" + ("withdrawal" if change is None
                                                                else "amendments")
                pending.setdefault(when, []).append((path, {**(change or {}), "day": when}))
        for path, body in pending.pop(day, ()):
            api.call("POST", path, FEED, body, "auto")
        if revisions:
            published = [b["advisory_id"] for d in range(day + 1) for b in advisories.get(d, ())]
            for advisory_id in later.sample(published, min(2, len(published))):
                if advisory_id not in flagged:
                    flagged.add(advisory_id)
                    first = int(advisory_id[4:]) * 180 // 600       # its publication day
                    api.call("POST", f"/advisories/{advisory_id}/exploited", FEED,
                             {"day": day, "since": max(first, day - later.randint(0, 7))}, "auto")
        moved = set(running) if day == 0 else set(rng.sample(sorted(running), 40))
        for d in sorted(moved):
            if day:
                key = rng.choice(sorted(running[d]))
                running[d][key] = rng.choice(older[key])
            scan(d, day)
        if day and day % 6 == 0:
            e, p = rng.choice(sorted(releases))
            api.call("POST", "/yanks", FEED, {"ecosystem": e, "package": p,
                                               "version": rng.choice(releases[e, p]), "day": day}, "auto")
            d = rng.choice(deployments)["deployment_id"]
            assert api.call("POST", "/freezes", OPS, {"deployment_id": d, "from": day,
                                                      "until": day + rng.randint(0, 6), "day": day},
                            "auto")[0] == 201
        if revisions:
            for d in later.sample(sorted(running), 5):
                rows = api.call("GET", f"/exposures?deployment_id={d}&limit=3", OPS)[1]["exposures"]
                if rows:
                    api.call("POST", "/acceptances", OPS, {
                        "deployment_id": d, "advisory_id": rows[0]["advisory_id"],
                        "until": day + 30, "day": day}, "auto")
        status, plan, took = api.call("POST", "/plans", OPS, {"day": day, "slots": 18 if day % 7 < 5 else 6},
                                      "auto")
        assert status == 201, (status, plan)
        plan_times.append(took)
        for u in plan["plan"]["upgrades"]:
            running[u["deployment_id"]][u["ecosystem"], u["package"]] = u["version"]
        for d in sorted({u["deployment_id"] for u in plan["plan"]["upgrades"]}):
            scan(d, day + 1)
    day = 180
    return {"day": day, "deployments": deployments, "teams": teams, "plan_times": plan_times,
            "revisions": revisions}


def measure(api: Http, built: dict) -> None:
    """The limits, against the built state."""
    day = built["day"]
    times = sorted(built["plan_times"])
    report("180 daily plans at full size", times[-1] < 0.5,
           f"slowest {times[-1]:.3f} s, median {times[len(times) // 2]:.3f} s")
    for past in (10, 90, 170):
        status, page, took = api.call("GET", f"/exposures?limit=500&as_of={past}", OPS)
        report(f"exposures as of day {past}, page of 500", status == 200 and took < 0.5,
               f"{took:.3f} s, {len(page['exposures'])} rows")
        status, page, took = api.call("GET", f"/exposures?limit=1&after=d150/ADV-0300&as_of={past}", OPS)
        report(f"exposures as of day {past}, page of 1", status == 200 and took < 0.5, f"{took:.3f} s")
        status, past_summary, took = api.call("GET", f"/summary?as_of={past}", OPS)
        report(f"summary as of day {past}", status == 200 and took < 0.5, f"{took:.3f} s")
    slowest = max(api.call("GET", f"/deployments/{d['deployment_id']}?as_of=90", OPS)[2]
                  for d in built["deployments"])
    report("300 deployments as of day 90", slowest < 0.5, f"slowest {slowest:.3f} s")
    if built["revisions"]:
        known_reads(api, day)
    results = check_burst("50 reads of one past day", burst(
        lambda i: api.call("GET", f"/exposures?limit=500&as_of={40 + i % 2}", OPS)), lambda r: r[0] == 200)
    report("... they agree", len({json.dumps(r[1]) for r in results[0::2]}) == 1
           and len({json.dumps(r[1]) for r in results[1::2]}) == 1, "")
    status, page, took = api.call("GET", "/exposures?limit=500", OPS)
    report("exposures page of 500", status == 200 and took < 0.5, f"{took:.3f} s")
    status, page, took = api.call("GET", "/exposures?limit=1&after=d150/ADV-0300", OPS)
    report("exposures page of 1 mid-list", status == 200 and took < 0.5, f"{took:.3f} s")
    status, page, took = api.call("GET", "/exposures?limit=500&ecosystem=crane", OPS)
    report("exposures page of 500, one ecosystem", status == 200 and took < 0.5, f"{took:.3f} s")
    status, page, took = api.call("GET", "/dashboard")
    report("the dashboard page", status == 200 and took < 0.5, f"{took:.3f} s")
    status, summary, took = api.call("GET", "/summary", OPS)
    report("summary", status == 200 and took < 0.5,
           f"{took:.3f} s, {summary['open_exposures']} open exposures")
    status, _, took = api.call("GET", "/deployments/d000", OPS)
    report("deployment record of 30 packages", status == 200 and took < 0.5, f"{took:.3f} s")
    times = [api.call("POST", "/releases", FEED, {"package": "idle", "version": version(i),
                                                  "day": day}, "auto")[2] for i in range(20)]
    median = sorted(times)[10]
    report("one write at idle (fsync)", median < IDLE_WRITE, f"median {median * 1000:.1f} ms "
           f"(limit {IDLE_WRITE * 1000:.0f} ms)")

    def mixed(i):
        if i % 5 == 0:
            return api.call("GET", "/exposures?limit=500&ecosystem=heron", OPS)
        if i % 5 == 1:
            return api.call("GET", f"/deployments/d{i:03}", f"load-team-{i % 20}")
        if i % 5 == 2:
            return api.call("GET", "/dashboard" if i % 2 else f"/summary?as_of={i}", None if i % 2 else OPS)
        if i % 5 == 3:
            return api.call("POST", "/freezes", f"load-team-{i % 20}", {
                "deployment_id": f"d{i % 20:03}", "from": day, "until": day, "day": day}, "auto")
        return api.call("POST", "/releases", FEED, {"ecosystem": "wren", "package": "mixed",
                                                    "version": version(i), "day": day}, "auto")
    check_burst("50 mixed reads and writes (freezes, the dashboard)", burst(mixed),
                lambda r: r[0] in (200, 201))
    results = check_burst("50 releases of one version written two ways", burst(
        lambda i: api.call("POST", "/releases", FEED, {"ecosystem": "heron", "package": "twice",
                                                       "version": "1.0" if i % 2 else "1.0.0", "day": day},
                           "auto")), lambda r: True)
    codes = sorted(r[0] for r in results if isinstance(r, tuple))
    report("... exactly one accepted", codes.count(201) == 1 and codes.count(409) == 49, str(codes[:3]))
    results = check_burst("50 identical yanks", burst(
        lambda i: api.call("POST", "/yanks", FEED, {"ecosystem": "heron", "package": "twice",
                                                    "version": "1.0.0.0", "day": day}, "auto")), lambda r: True)
    codes = sorted(r[0] for r in results if isinstance(r, tuple))
    report("... exactly one yank", codes.count(200) == 1 and codes.count(409) == 49, str(codes[:3]))
    results = check_burst("50 freezes", burst(
        lambda i: api.call("POST", "/freezes", OPS, {"deployment_id": f"d{i:03}", "from": day + 1,
                                                     "until": day + 2, "day": day}, "auto")),
        lambda r: r[0] == 201)
    same = {"package": "same", "version": "1.0.0", "day": day}
    results = check_burst("50 releases of one version", burst(
        lambda i: api.call("POST", "/releases", FEED, same, "auto")), lambda r: True)
    codes = sorted(r[0] for r in results if isinstance(r, tuple))
    report("... exactly one accepted", codes.count(201) == 1 and codes.count(409) == 49, str(codes[:3]))
    results = check_burst("50 repeats of one key", burst(
        lambda i: api.call("POST", "/releases", FEED, {"package": "keyed", "version": "1.0.0", "day": day},
                           "one-key")), lambda r: True)
    report("... one answer, one effect", len({json.dumps(r[:2]) for r in results if isinstance(r, tuple)}) == 1
           and results[0][0] == 201, str(results[0][:2]))
    results = check_burst("50 new tokens, one value", burst(
        lambda i: api.call("POST", "/tokens", OPS, {"team_id": f"t{i % 20:02}", "token": "contested",
                                                    "day": day}, "auto")), lambda r: True)
    codes = sorted(r[0] for r in results if isinstance(r, tuple))
    report("... exactly one given", codes.count(200) == 1 and codes.count(409) == 49, str(codes[:3]))
    results = check_burst("50 plans for 50 days", burst(
        lambda i: api.call("POST", "/plans", OPS, {"day": day + 1 + i, "slots": 36}, "auto")), lambda r: True)
    accepted = [day + 1 + i for i, r in enumerate(results) if isinstance(r, tuple) and r[0] == 201]
    refused = {r[1]["error"]["code"] for r in results if isinstance(r, tuple) and r[0] != 201}
    report("... refusals are stale_time", bool(accepted) and refused <= {"stale_time"},
           f"{len(accepted)} accepted, refusals {refused}")
    if built["revisions"]:
        late_burst(api, day)
    started = time.monotonic()
    conn = api.conn()
    conn.request("GET", "/_test/export")
    response = conn.getresponse()
    raw, status, took = response.read(), response.status, time.monotonic() - started
    document = json.loads(raw)                     # sent back as it came, as a client would
    report("export", status == 200 and took < 10, f"{took:.3f} s, {len(raw) / 1e6:.1f} MB")
    status, _, took = api.call("POST", "/_test/import", body=raw, timeout_ok=10)
    report("import", status == 204 and took < 10, f"{took:.3f} s")
    status, again, _ = api.call("GET", "/_test/export", timeout_ok=10)
    report("import gives back the export", again == document, "")


def known_reads(api: Http, day: int) -> None:
    """Stage 4: what was known about a past day at the end of a later one."""
    for past, known in ((20, 25), (90, 95), (150, 160), (170, day - 1)):
        query = f"as_of={past}&known={known}"
        status, page, took = api.call("GET", f"/exposures?limit=500&{query}", OPS)
        report(f"exposures as of day {past} known on {known}, page of 500",
               status == 200 and took < 0.5, f"{took:.3f} s, {len(page['exposures'])} rows")
        status, _, took = api.call("GET", f"/exposures?limit=1&after=d150/ADV-0300&{query}", OPS)
        report(f"... page of 1", status == 200 and took < 0.5, f"{took:.3f} s")
        status, _, took = api.call("GET", f"/summary?{query}", OPS)
        report(f"... summary", status == 200 and took < 0.5, f"{took:.3f} s")
    results = check_burst("50 reads of what was known", burst(
        lambda i: api.call("GET", f"/summary?as_of={100 + i % 3}&known={120 + i % 5}", OPS)),
        lambda r: r[0] == 200)
    report("... they agree", len({json.dumps(r[1]) for r in results
                                  if isinstance(r, tuple) and r[0] == 200}) <= 15, "")


def late_burst(api: Http, day: int) -> None:
    """Stage 4: 50 late scans of one deployment at once, 1 to 14 days back, each applied
    once in some order; and acceptances of open exposures."""
    running = api.call("GET", "/deployments/d001", OPS)[1]["deployment"]["packages"]
    day = api.call("GET", "/summary", OPS)[1]["day"]              # the highest day now
    check_burst("50 late scans of one deployment", burst(
        lambda i: api.call("POST", "/deployments/d001/scans", SCANNER, {
            "day": day - 1 - i % 14, "packages": running if i % 2 else running[1:]}, "auto")),
        lambda r: r[0] == 200)
    status, summary, _ = api.call("GET", "/summary", OPS)
    report("... the highest day stays", status == 200 and summary["day"] == day, str(summary["day"]))
    rows = api.call("GET", "/exposures?limit=50", OPS)[1]["exposures"]
    check_burst("50 acceptances", burst(lambda i: api.call("POST", "/acceptances", OPS, {
        "deployment_id": rows[i % len(rows)]["deployment_id"],
        "advisory_id": rows[i % len(rows)]["advisory_id"], "until": day + 30, "day": day}, "auto")),
        lambda r: r[0] in (201, 409))


def check_burst(name, results, good):
    errors = [r for r in results if isinstance(r, Exception)]
    bad = [r for r in results if isinstance(r, tuple) and (r[0] >= 500 or not good(r))]
    slowest = max((r[2] for r in results if isinstance(r, tuple)), default=0)
    report(name, not errors and not bad and slowest < 0.5,
           f"slowest {slowest:.3f} s, {len(errors)} transport errors, {len(bad)} bad"
           + (f": {errors[0]!r}" if errors else ""))
    return results


def restart(api: Http, container: str) -> None:
    """docker restart --signal KILL, then reads must equal and memory stays low."""
    stats = subprocess.run(["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", container],
                           capture_output=True, text=True, check=False).stdout.strip()
    used = mebibytes(stats.split("/")[0]) if stats else None
    report("memory at full size", used is not None and used < MEMORY,
           f"{stats or 'docker stats gave nothing'} (limit {MEMORY} MiB)")
    before = {path: api.call("GET", path, OPS, timeout_ok=10)[1]
              for path in ("/summary", "/exposures?limit=500", "/deployments/d042", "/_test/export")}
    started = time.monotonic()
    subprocess.run(["docker", "restart", "--signal", "KILL", container], check=True, capture_output=True)
    api.local.conn = None
    while True:
        try:
            if api.call("GET", "/health", timeout_ok=60)[0] == 200:
                break
        except (OSError, http.client.HTTPException):
            api.local.conn = None
        if time.monotonic() - started > 60:
            break
        time.sleep(0.1)
    took = time.monotonic() - started
    report("restart over full state to /health", took < 60, f"{took:.1f} s (aim 20 s)")
    after = {path: api.call("GET", path, OPS, timeout_ok=10)[1] for path in before}
    report("reads equal after the kill", after == before, "")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--base", required=True)
    parser.add_argument("--shape", choices=("spread", "skewed", "wide"), default="spread")
    parser.add_argument("--container")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--revisions", action="store_true", help="stage 4's traffic too")
    args = parser.parse_args()
    api = Http(args.base)
    started = time.monotonic()
    built = build(api, args.shape, random.Random(args.seed), args.revisions)
    print(f"built {args.shape} in {time.monotonic() - started:.0f} s; slowest call {api.slowest:.3f} s",
          flush=True)
    measure(api, built)
    if args.container:
        restart(api, args.container)
    print(f"slowest call overall {api.slowest:.3f} s")
    if FAILED:
        print("FAILED: " + "; ".join(FAILED))
        sys.exit(1)


if __name__ == "__main__":
    main()
