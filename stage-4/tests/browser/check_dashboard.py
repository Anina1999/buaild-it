"""The dashboard in a real browser (plan U7), driven as the harness drives it: Playwright's
Chromium, elements found by `data-testid`. Not part of `unittest discover`: it needs
Playwright, which the image does not carry.

    python tests/browser/check_dashboard.py            # starts the service itself
    python tests/browser/check_dashboard.py --base http://127.0.0.1:8080

Exits 1 if any check fails.
"""
from __future__ import annotations

import argparse
import http.client
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time
from urllib.parse import urlsplit

from playwright.sync_api import sync_playwright

STAGE = pathlib.Path(__file__).resolve().parents[2]
FEED, SCANNER, OPS = "feed-b", "scanner-b", "ops-b"
ECOSYSTEMS = ("plain", "wren", "heron", "crane")
VERSIONS = {"plain": ("1.0.0", "2.0.0"), "wren": ("1.0.0-rc.1", "1.0.0"),
            "heron": ("1.0", "1!0.1"), "crane": ("1.0~rc1-1", "1.0+dfsg~a-1")}
FAILED: list[str] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"{'PASS' if ok else 'FAIL'}  {name}{': ' + detail if detail else ''}", flush=True)
    if not ok:
        FAILED.append(name)


class Api:
    """Plain HTTP to the service."""

    def __init__(self, base: str):
        parts = urlsplit(base)
        self.host, self.port = parts.hostname, parts.port
        self.keys = 0

    def call(self, method, path, token=None, body=None):
        conn = http.client.HTTPConnection(self.host, self.port, timeout=10)
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = "Bearer " + token
        if method == "POST" and token:
            self.keys += 1
            headers["Idempotency-Key"] = f"browser-{self.keys}"
        conn.request(method, path, None if body is None else json.dumps(body), headers)
        response = conn.getresponse()
        text = response.read().decode()
        conn.close()
        return response.status, (json.loads(text) if text and text[0] == "{" else text), response


def seed(api: Api) -> None:
    """30 deployments, every ecosystem, 61 open exposures: one flagged, the rest open."""
    reset = {"teams": [{"team_id": "t1", "token": "team-b"}],
             "deployments": [{"deployment_id": f"d{i:02}", "team_id": "t1", "criticality": 2,
                              "windows": [0]} for i in range(30)],
             "feed_token": FEED, "scanner_token": SCANNER, "ops_token": OPS}
    assert api.call("POST", "/_test/reset", body=reset)[0] == 204
    for ecosystem in ECOSYSTEMS:
        for version in VERSIONS[ecosystem]:
            assert api.call("POST", "/releases", FEED, {"ecosystem": ecosystem, "package": "libz",
                                                         "version": version, "day": 0})[0] == 201
        for n in (1, 2):
            assert api.call("POST", "/advisories", FEED, {
                "advisory_id": f"A-{ecosystem}-{n}", "ecosystem": ecosystem, "package": "libz",
                "ranges": [{"introduced": None, "fixed": VERSIONS[ecosystem][1]}],
                "severity": 40 * n, "likelihood": 10, "day": 0})[0] == 201
    for i in range(30):
        running = [{"ecosystem": e, "package": "libz", "version": VERSIONS[e][0]}
                   for e in ECOSYSTEMS[: 1 + i % 4]]
        assert api.call("POST", f"/deployments/d{i:02}/scans", SCANNER,
                        {"day": 0, "packages": running})[0] == 200
    assert api.call("POST", "/advisories/A-wren-2/exploited", FEED, {"day": 1})[0] == 200


def start_service() -> tuple[subprocess.Popen, str, tempfile.TemporaryDirectory]:
    folder = tempfile.TemporaryDirectory()
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    proc = subprocess.Popen([sys.executable, "-m", "app"], cwd=STAGE,  # pylint: disable=consider-using-with
                            env={**os.environ, "PORT": str(port), "DATA_DIR": folder.name},
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    for _ in range(200):
        try:
            if Api(base).call("GET", "/health")[0] == 200:
                return proc, base, folder
        except OSError:
            time.sleep(0.05)
    proc.kill()
    raise SystemExit("the service did not start")


def rows(page) -> list[dict]:
    """The exposure rows shown, as the API's fields."""
    return page.evaluate("""() => [...document.querySelector("[data-testid='exposures']").children]
        .map((row) => {
            const id = row.getAttribute("data-testid");
            const part = (name) => row.querySelector(`[data-testid='${id}-${name}']`).innerText.trim();
            return {id, package: part("package"), version: part("version"), due: part("due"),
                    state: part("state")};
        })""")


def expected(api: Api, ecosystem: str = "") -> list[dict]:
    query = "/exposures?limit=50" + (f"&ecosystem={ecosystem}" if ecosystem else "")
    listed = api.call("GET", query, OPS)[1]["exposures"]
    return [{"id": f"exposure-{e['deployment_id']}/{e['advisory_id']}",
             "package": f"{e['ecosystem']} {e['package']}", "version": e["version"],
             "due": str(e["fix_by"]),
             "state": "exploited" if e["exploited"] else "overdue" if e["overdue"] else "open"}
            for e in listed]


def visible_fleet(page) -> list[str]:
    """data-testids of summary-* and exposure* elements that are visible."""
    return page.evaluate("""() => [...document.querySelectorAll("[data-testid^='summary-'], [data-testid^='exposure']")]
        .filter((el) => el.checkVisibility()).map((el) => el.getAttribute("data-testid"))""")


def main() -> None:  # pylint: disable=too-many-locals,too-many-statements
    parser = argparse.ArgumentParser()
    parser.add_argument("--base")
    args = parser.parse_args()
    proc = folder = None
    base = args.base
    if base is None:
        proc, base, folder = start_service()
    api = Api(base)
    try:
        status, _, response = api.call("GET", "/dashboard")
        check("GET /dashboard is 200 HTML with the CSP",
              status == 200 and response.getheader("Content-Type", "").startswith("text/html")
              and "default-src 'none'" in response.getheader("Content-Security-Policy", ""))
        seed(api)
        origin = f"{urlsplit(base).scheme}://{urlsplit(base).netloc}"
        with sync_playwright() as driver:
            browser = driver.chromium.launch(
                channel="chromium", args=[f"--unsafely-treat-insecure-origin-as-secure={origin}"])
            context = browser.new_context(base_url=base)
            page = context.new_page()
            requests, console = [], []
            page.on("request", lambda r: requests.append(r.url))
            page.on("console", lambda m: console.append(f"{m.type}: {m.text}"))
            page.goto("/dashboard")
            check("before open nothing of the fleet is visible", visible_fleet(page) == [],
                  str(visible_fleet(page)))
            tid = lambda name: f"[data-testid='{name}']"  # noqa: E731
            for name, token in (("an unknown token", "nobody"), ("a team token", "team-b"),
                                ("the feed token", FEED), ("an empty token", "")):
                page.fill(tid("dashboard-token"), token)
                page.click(tid("dashboard-open"))
                page.locator(tid("dashboard-error")).wait_for(state="visible")
                message = page.locator(tid("dashboard-error")).inner_text().strip()
                check(f"{name} shows the error and no fleet", bool(message) and visible_fleet(page) == [],
                      message)
            page.fill(tid("dashboard-token"), OPS)
            page.click(tid("dashboard-open"))
            page.locator(tid("summary-day")).wait_for(state="visible")
            summary = api.call("GET", "/summary", OPS)[1]
            shown = {n: page.locator(tid(f"summary-{n.replace('_', '-')}")).inner_text().strip()
                     for n in summary}
            check("the five summary fields", shown == {k: str(v) for k, v in summary.items()}, str(shown))
            check("the error is hidden after success",
                  not page.locator(tid("dashboard-error")).is_visible())
            got, want = rows(page), expected(api)
            check("the first 50 exposures, in order, with their fields", got == want and len(got) == 50,
                  f"{len(got)} rows")
            check("an exploited row says exploited", any(r["state"] == "exploited" for r in got))
            options = page.eval_on_selector(tid("exposures-ecosystem"),
                                            "s => [...s.options].map(o => o.value)")
            check("the select's five options", sorted(options) == sorted(["", *ECOSYSTEMS]), str(options))
            for ecosystem in (*ECOSYSTEMS, ""):
                page.select_option(tid("exposures-ecosystem"), ecosystem)
                want = expected(api, ecosystem)
                page.wait_for_function(
                    "n => document.querySelector(\"[data-testid='exposures']\").children.length === n",
                    arg=len(want))
                page.wait_for_timeout(200)
                check(f"the {ecosystem or 'every'} filter", rows(page) == want, f"{len(want)} rows")
            for ecosystem in ("plain", "heron", "crane", "wren"):          # quickly, ends on wren
                page.select_option(tid("exposures-ecosystem"), ecosystem)
            page.wait_for_timeout(1000)
            check("the last of quick changes wins", rows(page) == expected(api, "wren"))
            assert api.call("POST", "/deployments/d01/scans", SCANNER, {"day": 41, "packages": [
                {"ecosystem": "wren", "package": "libz", "version": "1.0.0"}]})[0] == 200
            page.click(tid("dashboard-refresh"))
            page.wait_for_function("() => document.querySelector(\"[data-testid='summary-day']\").innerText.trim() === '41'")
            page.wait_for_timeout(300)
            check("refresh keeps the token and the filter",
                  page.locator(tid("exposures-ecosystem")).input_value() == "wren"
                  and rows(page) == expected(api, "wren"))
            page.select_option(tid("exposures-ecosystem"), "plain")
            page.wait_for_timeout(500)
            check("overdue rows say overdue after day 41", rows(page) == expected(api, "plain")
                  and any(r["state"] == "overdue" for r in rows(page)))
            foreign = [u for u in requests if not u.startswith(origin + "/")]
            check("every request goes to the service itself", not foreign, str(foreign[:3]))
            violations = [m for m in console if "Content Security Policy" in m or "error" in m.split(":")[0]]
            unexpected = [m for m in violations if "401" not in m and "403" not in m]
            check("no CSP violation or script error in the console", not unexpected, str(unexpected[:3]))
            browser.close()
    finally:
        if proc is not None:
            proc.kill()
            proc.wait()
            folder.cleanup()
    print("FAILED: " + "; ".join(FAILED) if FAILED else "all dashboard checks passed")
    sys.exit(1 if FAILED else 0)


if __name__ == "__main__":
    main()
