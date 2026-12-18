"""Takeover of a real stage-1 service's state (plan U4), the way the harness checks it: the
stage-1 service plays the first days of a stage-1 quarter under `world_1.World`, its export
is imported here, and the same world plays on against this service.

    python lab/takeover.py --test-dir <kickoff>/challenges/exposure/test --stage1 ../stage-1

Checks: every read equals the exporter's (plain ecosystems aside); every response the
stage-1 service completed comes back byte for byte; the rest of the quarter passes
`world_1.audit`; this service's own export, after a kill and restart, imports into a fresh
reset of it and answers the same. Exits 1 if a check fails.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
import time

STAGE = pathlib.Path(__file__).resolve().parents[1]
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{': ' + detail if detail else ''}", flush=True)
    if not ok:
        FAILED.append(name)


class Service:
    """`python -m app` from `folder` on a free port, its data in `data`."""

    def __init__(self, folder: pathlib.Path, data: str):
        self.folder, self.data = folder, data
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            self.port = sock.getsockname()[1]
        self.base = f"http://127.0.0.1:{self.port}"
        self.proc = None
        self.start()

    def start(self) -> None:
        import httpx  # pylint: disable=import-outside-toplevel
        self.proc = subprocess.Popen(  # pylint: disable=consider-using-with
            [sys.executable, "-m", "app"], cwd=self.folder, stdout=subprocess.DEVNULL,
            env={**os.environ, "PORT": str(self.port), "DATA_DIR": self.data})
        for _ in range(400):
            try:
                if httpx.get(f"{self.base}/health", timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.05)
        raise SystemExit(f"{self.folder} did not start")

    def kill(self) -> None:
        self.proc.send_signal(signal.SIGKILL)
        self.proc.wait()


def plainless(value):
    if isinstance(value, dict):
        return {k: plainless(v) for k, v in value.items() if not (k == "ecosystem" and v == "plain")}
    if isinstance(value, list):
        return [plainless(v) for v in value]
    return value


def reads(http, world) -> dict:
    """Every read the world can make, as ops."""
    found = {"summary": http.get("/summary", world.ops),
             "exposures": world.pages("/exposures", "exposures",
                                      lambda r: f"{r['deployment_id']}/{r['advisory_id']}")}
    for deployment_id in world.deployments:
        found[deployment_id] = http.get(f"/deployments/{deployment_id}", world.ops)
    for advisory_id in world.advisories:
        found[advisory_id] = http.get(f"/advisories/{advisory_id}", world.ops)
    return plainless(found)


def replays(http, world, document) -> tuple[int, list]:
    """Send every completed request of `document` again; (how many, the ones that differ)."""
    tokens = {"feed": world.feed, "scanner": world.scanner, "ops": world.ops}
    differ = []
    for record in document["records"]:
        token = tokens.get(record["caller"]) or world.now(world.team_tokens[record["caller"][5:]])
        response = http.client.post(record["path"], json=record["body"], headers={
            "Authorization": f"Bearer {token}", "Idempotency-Key": record["key"]})
        if (response.status_code, response.text) != (record["status"], record["response"]):
            differ.append((record["path"], record["status"], response.status_code))
    return len(document["records"]), differ


def main() -> None:  # pylint: disable=too-many-locals
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--test-dir", required=True)
    parser.add_argument("--stage1", default=str(STAGE.parent / "stage-1"))
    parser.add_argument("--seed", type=int, default=11)
    parser.add_argument("--stop", type=int, default=30, help="days the stage-1 service plays")
    parser.add_argument("--days", type=int, default=45)
    args = parser.parse_args()
    sys.path.insert(0, args.test_dir)
    import world_1  # pylint: disable=import-outside-toplevel
    with tempfile.TemporaryDirectory() as one, tempfile.TemporaryDirectory() as two:
        old, new = Service(pathlib.Path(args.stage1), one), Service(STAGE, two)
        try:
            quarter = world_1.make_quarter(args.seed, days=args.days)
            previous = world_1.Http(old.base)
            world = world_1.World(quarter, previous, 1)
            for _ in range(args.stop):
                world.step()
            document = previous.client.get("/_test/export", timeout=10).json()
            before = reads(previous, world)
            service = world_1.Http(new.base)
            got = service.client.post("/_test/import", json=document, timeout=10)
            check("a stage-1 export imports", got.status_code == 204, got.text[:200])
            world.service = service
            check("every read equals the exporter's", reads(service, world) == before)
            count, differ = replays(service, world, document)
            check(f"all {count} completed responses come back byte for byte", not differ, str(differ[:3]))
            world.play()
            world_1.audit(world)
            check("the rest of the quarter plays and audits", True,
                  f"{world.result.days} days, slowest {service.slowest:.3f} s")
            mine = service.client.get("/_test/export", timeout=10).json()
            played = reads(service, world)
            new.kill()
            new.start()
            service.reconnect()
            check("after a kill the export is unchanged",
                  service.client.get("/_test/export", timeout=10).json() == mine)
            assert service.client.post("/_test/reset", json=quarter["reset"], timeout=10).status_code == 204
            got = service.client.post("/_test/import", json=mine, timeout=10)
            check("its own export imports into a fresh reset", got.status_code == 204, got.text[:200])
            check("and answers as before", reads(service, world) == played
                  and service.client.get("/_test/export", timeout=10).json() == mine)
            count, differ = replays(service, world, mine)
            check(f"all {count} of its own responses come back byte for byte", not differ, str(differ[:3]))
        except world_1.WorldError as error:
            check("the world played without a broken rule", False, str(error)[:300])
        finally:
            for running in (old, new):
                if running.proc.poll() is None:
                    running.kill()
    print("FAILED: " + "; ".join(FAILED) if FAILED else "takeover checks passed")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
