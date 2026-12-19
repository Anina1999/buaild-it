"""The §2 time limits of import and restart at full volume (plan D11, U5(h)), in this process.
Standard library only; meant to run in the service's image:

    docker run --rm --network none --cpus 2 -v <repo>:/repo -v <out>:/out -w /repo/stage-4 <image> \\
        python lab/limits.py build --shape spread --revisions --save /out/s4-spread.json
    ... python lab/limits.py build --shape spread --service /repo/stage-3 --save /out/s3-spread.json
    ... python lab/limits.py time /out/s4-spread.json [--repeats 3] [--profile]
    ... python lab/limits.py resave /out/old.json --save /out/new.json

`build` plays `load.build` (180 days at full volume) against the service of `--service` (this
one by default; the repository's `stage-3/` for a stage-3 document) and saves its export.
`time` imports a saved export into a fresh service `--repeats` times and restarts the last
one as many times (a new service over the same data directory), printing each time and the
format; `--profile` prints where one import's time goes. `resave` imports a saved export
and saves this service's export of it (the same history in the current format).
"""
from __future__ import annotations

import argparse
import cProfile
import gc
import importlib
import json
import pathlib
import pstats
import random
import shutil
import sys
import tempfile
import time

HERE = pathlib.Path(__file__).resolve().parent


def service(directory: str):
    """The `App` class of the service in `directory` (a stage folder)."""
    sys.path.insert(0, directory)
    return importlib.import_module("app.service").App


class Local:
    """`load.Http.call` against a service in this process."""

    def __init__(self, app):
        self.app, self.keys, self.slowest = app, iter(range(10 ** 9)), 0.0

    def call(self, method, path, token=None, body=None, key=None, timeout_ok=1.0):  # pylint: disable=unused-argument,too-many-arguments,too-many-positional-arguments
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


def build(args) -> None:
    """Play the full volume and save the export."""
    app_class = service(args.service)
    sys.path.insert(0, str(HERE))
    import load  # pylint: disable=import-outside-toplevel
    folder = tempfile.mkdtemp(prefix="exposure-limits-")
    app = app_class(folder)
    started = time.monotonic()
    built = load.build(Local(app), args.shape, random.Random(args.seed), args.revisions)
    status, text, _ = app.handle("GET", "/_test/export", lambda name: [], b"")
    assert status == 200, status
    pathlib.Path(args.save).write_text(text, encoding="utf-8")
    records = len(app.records)
    app.log.close()
    shutil.rmtree(folder)
    print(f"built {args.shape} (revisions {built['revisions']}) with {args.service} in "
          f"{time.monotonic() - started:.0f} s: {records} records, "
          f"{len(text) / 2 ** 20:.1f} MiB", flush=True)


def timed(args) -> None:
    """Import and restart a saved export."""
    app_class = service(args.service)
    document = pathlib.Path(args.document).read_bytes()
    print(f"python {sys.version.split()[0]}; {document[:30].decode(errors='replace')}...; "
          f"{len(document) / 2 ** 20:.1f} MiB", flush=True)
    folder = None
    for repeat in range(args.repeats):
        if folder is not None:
            shutil.rmtree(folder)
        folder = tempfile.mkdtemp(prefix="exposure-limits-")
        app = app_class(folder)
        profile = cProfile.Profile() if args.profile and repeat == 0 else None
        started = time.monotonic()
        if profile:
            profile.enable()
        status, text, _ = app.handle("POST", "/_test/import", lambda name: [], document)
        if profile:
            profile.disable()
        took = time.monotonic() - started
        print(f"import {repeat}: {status} in {took:.2f} s {text[:200]}", flush=True)
        if profile:
            pstats.Stats(profile).sort_stats("cumulative").print_stats(25)
        app.log.close()
        del app
        gc.collect()
    for repeat in range(args.repeats):
        started = time.monotonic()
        app = app_class(folder)
        took = time.monotonic() - started
        print(f"restart {repeat}: {took:.2f} s, highest day {app.state.day}", flush=True)
        app.log.close()
        del app
        gc.collect()
    shutil.rmtree(folder)


def resave(args) -> None:
    """Import a saved export and save the export of the result."""
    app_class = service(args.service)
    folder = tempfile.mkdtemp(prefix="exposure-limits-")
    app = app_class(folder)
    status, text, _ = app.handle("POST", "/_test/import", lambda name: [],
                                 pathlib.Path(args.document).read_bytes())
    assert status == 204, text
    status, text, _ = app.handle("GET", "/_test/export", lambda name: [], b"")
    assert status == 200, status
    pathlib.Path(args.save).write_text(text, encoding="utf-8")
    print(f"resaved {args.document} as {args.save}: {len(text) / 2 ** 20:.1f} MiB", flush=True)
    app.log.close()
    shutil.rmtree(folder)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n", maxsplit=1)[0])
    parser.add_argument("action", choices=("build", "time", "resave"))
    parser.add_argument("document", nargs="?")
    parser.add_argument("--service", default=str(HERE.parent))
    parser.add_argument("--shape", choices=("spread", "skewed", "wide"), default="spread")
    parser.add_argument("--seed", type=int, default=7)
    parser.add_argument("--revisions", action="store_true")
    parser.add_argument("--save")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--profile", action="store_true")
    args = parser.parse_args()
    gc.set_threshold(50_000, 20, 100)                   # as `python -m app`
    if args.action == "build":
        build(args)
    elif args.action == "resave":
        resave(args)
    else:
        timed(args)


if __name__ == "__main__":
    main()
