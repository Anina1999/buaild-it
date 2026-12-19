"""Rule 4's single moves at full size (review R1 of stage 3): a plan with slots left never
leaves out an allowed single upgrade that closes an exposure, however long the plan took to
get there. Standard library only; meant to run in the service's image:

    docker run --rm --network none --cpus 2 -v "$PWD":/stage -w /stage <image> \\
        python lab/rule4.py --shape spread --repeats 3

Builds the full volume with `load.build` (in this process, no sockets) and exports it.
Then, `--repeats` times, it imports the export into a fresh service and asks for the first
plans after the import, one each at 36, 100 and 1000 slots, each for a new day; the order
turns each time, so each count is the very first plan once. Every plan is checked from the
state the service holds. A group (`planner.groups`) that the plan leaves unmoved has its
live releases tried, newest last, when they are newer than the running one, close one of
its exposures and fit beside the plan. If one passes `bundles.broken` and the plan used
fewer slots than it had, that is a miss. Last, on another fresh import, it times plans
whose every deadline has passed, which leaves only the single moves (the first of them
on a cold state). Prints one line per
plan and exits 1 on a miss.
"""
from __future__ import annotations

import argparse
import gc
import json
import pathlib
import random
import shutil
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
sys.path.insert(0, str(HERE))

import load  # noqa: E402  pylint: disable=wrong-import-position
from app import bundles, planner  # noqa: E402  pylint: disable=wrong-import-position
from app.service import App  # noqa: E402  pylint: disable=wrong-import-position

SLOTS = (36, 100, 1000)


class Local:
    """`load.Http.call` against a service in this process."""

    def __init__(self, app: App):
        self.app, self.keys, self.slowest = app, iter(range(10 ** 9)), 0.0

    def call(self, method, path, token=None, body=None, key=None, timeout_ok=1.0):  # pylint: disable=unused-argument
        """(status, json or text, seconds)."""
        headers = {}
        if token:
            headers["Authorization"] = [f"Bearer {token}"]
        if key == "auto":
            key = f"load-{next(self.keys)}"
        if key:
            headers["Idempotency-Key"] = [key]
        raw = b"" if body is None else (body if isinstance(body, bytes) else json.dumps(body).encode())
        started = time.monotonic()
        status, text, _ = self.app.handle(method, path, lambda name: headers.get(name, []), raw)
        took = time.monotonic() - started
        self.slowest = max(self.slowest, took)
        return status, (json.loads(text) if text[:1] in ("{", "[") else text), took


def fresh(document: bytes) -> tuple[App, str]:
    """A new service in a new data directory, holding the imported `document`."""
    folder = tempfile.mkdtemp(prefix="exposure-rule4-")
    app = App(folder)
    started = time.monotonic()
    status, _, _ = Local(app).call("POST", "/_test/import", body=document)
    assert status == 204, status
    print(f"imported in {time.monotonic() - started:.1f} s", flush=True)
    return app, folder


def close(app: App, folder: str) -> None:
    """Stop using the service and remove its data."""
    app.log.close()
    shutil.rmtree(folder)


def misses(state, day: int, slots: int, upgrades: list[dict]) -> tuple[int, list]:
    """(slots the plan uses, the single moves rule 4 says it left out)."""
    plan = planner.Plan(slots)
    moves: dict[str, dict] = {}
    for u in upgrades:
        key = (u["ecosystem"], u["package"])
        release = next(r for r in state.packages[key].live() if r[1] == u["version"])
        moves.setdefault(u["deployment_id"], {})[key] = release
    for deployment_id, extra in moves.items():
        plan.add(state.deployments[deployment_id], extra)
    if plan.used >= slots:
        return plan.used, []
    found = []
    for group in planner.groups(state, day):
        fixed = plan.fixed(group.deployment)
        if group.key in fixed:
            continue
        running = group.deployment.running[group.key][1]
        for release in group.package.live():
            if release[0] <= running or not group.held & ~group.package.mask(release[0]):
                continue
            extra = {group.key: release}
            if plan.fits(extra) and bundles.broken(state, group.deployment, {**fixed, **extra}) is None:
                found.append((group.deployment.deployment_id, *group.key, release[1]))
                break
    return plan.used, found


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("--shape", choices=("spread", "skewed", "wide"), default="spread")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--document", help="import this export instead of building one")
    parser.add_argument("--save", help="write the built export here")
    args = parser.parse_args()
    gc.set_threshold(50_000, 20, 100)                    # as `python -m app`
    print(f"python {sys.version.split()[0]}, shape {args.shape}", flush=True)

    if args.document:
        document = pathlib.Path(args.document).read_bytes()
    else:
        folder = tempfile.mkdtemp(prefix="exposure-rule4-")
        app = App(folder)
        started = time.monotonic()
        load.build(Local(app), args.shape, random.Random(args.seed))
        status, text, _ = app.handle("GET", "/_test/export", lambda name: [], b"")
        assert status == 200, status
        document = text.encode()
        print(f"built in {time.monotonic() - started:.0f} s; export {len(document) / 2 ** 20:.1f} MiB",
              flush=True)
        close(app, folder)
        if args.save:
            pathlib.Path(args.save).write_bytes(document)

    failed = []
    for repeat in range(args.repeats):
        app, folder = fresh(document)
        order = SLOTS[repeat % 3:] + SLOTS[:repeat % 3]
        for slots in order:
            day = app.state.day + 1
            status, body, took = Local(app).call("POST", "/plans", load.OPS, {"day": day, "slots": slots},
                                              f"rule4-{repeat}-{slots}")    # not a key of the import
            assert status == 201, (status, body)
            used, left = misses(app.state, day, slots, body["plan"]["upgrades"])
            print(f"repeat {repeat} day {day} slots {slots}: {took:.3f} s, "
                  f"{len(planner.groups(app.state, day))} groups, {used} used, "
                  f"{len(left)} single moves left out {left[:2]}", flush=True)
            if left:
                failed.append((repeat, day, slots))
        close(app, folder)

    app, folder = fresh(document)
    late = planner.Regret(glimpse=0, stop=0, limit=0)
    day = app.state.day + 1
    for slots in SLOTS:
        started = time.monotonic()
        selection = planner.Selection(late, app.state, day, slots)
        grouped = time.monotonic() - started
        upgrades = selection.run()
        took = time.monotonic() - started
        used, left = misses(app.state, day, slots, upgrades)
        print(f"single moves only, day {day} slots {slots}: {took:.3f} s ({grouped:.3f} s finding "
              f"{len(selection.found)} groups), {used} used, {len(left)} left out", flush=True)
        if left:
            failed.append(("singles only", day, slots))
    close(app, folder)
    if failed:
        print(f"FAILED: {failed}")
        sys.exit(1)


if __name__ == "__main__":
    main()
