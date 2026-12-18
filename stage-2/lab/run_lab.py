"""The lab: play seeded quarters of `world_2` against the service in process, once with
stage 2's starting policy and once with a candidate, and compare the quarters' losses.

    python lab/run_lab.py --test-dir <kickoff>/challenges/exposure/test --seeds 101-108
    python lab/run_lab.py --test-dir ... --seeds 1-6 --grid          # tune Regret
    python lab/run_lab.py --test-dir ... --seeds 1-6 --control       # what sharing buys

Needs the kickoff's `world_2.py`, `world_1.py` and `held.py` (and httpx, which `world_1`
imports). Every quarter ends with `audit`; a broken rule raises and the row says so. The lab
skips fsync: it measures plans, not durability.
"""
from __future__ import annotations

import argparse
import itertools
import multiprocessing
import os
import pathlib
import sys
import time

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app import planner  # noqa: E402  pylint: disable=wrong-import-position
from inprocess import InProcess  # noqa: E402  pylint: disable=wrong-import-position

SIZES = {"default": {}, "largest": None}


def seeds(text: str) -> list[int]:
    """`1-6,9` as [1, 2, 3, 4, 5, 6, 9]."""
    found = []
    for part in text.split(","):
        low, _, high = part.partition("-")
        found += list(range(int(low), int(high or low) + 1))
    return found


class Unshared(planner.Group):
    """A group whose upgrades never share a slot: the control policy's view."""
    shared = False


def control(state, day: int, slots: int) -> list[dict]:
    """The chosen policy blind to slot sharing: every upgrade is valued and counted alone."""
    regret, tables = planner.POLICY, {}
    found = planner.groups(state, day)
    options = [regret.options(state, g, day, regret.cells, tables) for g in found]
    found = [Unshared(g.deployment, g.package, g.start, g.held) for g in found]
    return planner.ordered(planner.select(found, options, slots))


def play(job: tuple) -> dict:
    """Play one quarter with one policy; the row of the table."""
    test_dir, seed, size, name, params = job
    sys.path.insert(0, test_dir)
    import world_2 as sim  # pylint: disable=import-outside-toplevel
    os.fsync = lambda fd: None
    policy = {"baseline": planner.baseline, "control": control}.get(name) \
        or planner.Regret(**params)
    quarter = sim.make_quarter(seed, **(sim.largest() if size == "largest" else {}))
    service = InProcess(policy, error=sim.WorldError)
    started = time.monotonic()
    row = {"seed": seed, "size": size, "policy": name, "params": params}
    try:
        world = sim.World(quarter, service)
        world.play()
        sim.audit(world)
        row.update(loss=world.result.loss, broke=None)
    except Exception as error:  # pylint: disable=broad-exception-caught  # the row reports it
        row.update(loss=None, broke=f"{type(error).__name__}: {error}"[:300])
    row.update(seconds=round(time.monotonic() - started, 1), slowest=round(service.slowest, 3))
    service.close()
    return row


def main() -> None:
    """Run the lab and print a Markdown table."""
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--test-dir", required=True, help="the kickoff's challenges/exposure/test")
    parser.add_argument("--seeds", default="101-108")
    parser.add_argument("--size", choices=SIZES, default="default")
    parser.add_argument("--grid", action="store_true", help="try every slack and lam")
    parser.add_argument("--control", action="store_true", help="also play the control policy")
    parser.add_argument("--try", dest="tries", action="append", default=[],
                        help="a Regret setting to compare, e.g. slack=1,lam=0.5")
    parser.add_argument("--jobs", type=int, default=3)
    args = parser.parse_args()
    sys.path.insert(0, args.test_dir)
    import held  # pylint: disable=import-outside-toplevel

    chosen = {"slack": planner.POLICY.slack, "lam": planner.POLICY.lam}
    grid = ([{"slack": s, "lam": l} for s, l in itertools.product((0, 1, 2, 4), (0, 0.5, 1, 2))]
            if args.grid else [chosen])
    grid += [{k: float(v) if "." in v else int(v) for k, v in (p.split("=") for p in t.split(","))}
             for t in args.tries]
    jobs = [(args.test_dir, seed, args.size, "baseline", {}) for seed in seeds(args.seeds)]
    jobs += [(args.test_dir, seed, args.size, "regret", params)
             for params in grid for seed in seeds(args.seeds)]
    if args.control:
        jobs += [(args.test_dir, seed, args.size, "control", {}) for seed in seeds(args.seeds)]
    with multiprocessing.Pool(args.jobs) as pool:
        rows = pool.map(play, jobs, chunksize=1)
    start = {r["seed"]: r["loss"] for r in rows if r["policy"] == "baseline"}
    print("| seed | size | policy | params | start_loss | loss | score | slowest s | broke |")
    print("|---|---|---|---|---|---|---|---|---|")
    means: dict[str, list] = {}
    for row in rows:
        score = None
        if row["loss"] is not None and start.get(row["seed"]):
            score = held.quarter_score(row["loss"], start[row["seed"]])
        label = {"baseline": "", "control": "control (no sharing)"}.get(row["policy"]) \
            or ", ".join(f"{k}={v}" for k, v in row["params"].items())
        if row["policy"] != "baseline":
            means.setdefault(label, []).append(score or 0.0)
        print(f"| {row['seed']} | {row['size']} | {row['policy']} | {label} | "
              f"{start.get(row['seed'])} | {row['loss']} | {score} | {row['slowest']} | "
              f"{row['broke'] or ''} |")
    print()
    for label, scores in sorted(means.items(), key=lambda kv: -sum(kv[1])):
        print(f"mean score {sum(scores) / len(scores):.1f} over {len(scores)} quarters: {label}")


if __name__ == "__main__":
    main()
