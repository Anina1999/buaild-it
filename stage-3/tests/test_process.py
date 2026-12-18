"""The real process over HTTP: killed with SIGKILL while requests are in flight, every
response it sent stays true after it starts again (spec §2, §12). POSIX only: it sends
SIGKILL."""
import http.client
import json
import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from tests.helpers import FEED, OPS, SCANNER, fleet

STAGE = pathlib.Path(__file__).resolve().parents[1]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


class Process:
    """`python -m app` on a free port over `folder`."""

    def __init__(self, folder: str):
        self.port = free_port()
        self.proc = subprocess.Popen(  # pylint: disable=consider-using-with
            [sys.executable, "-m", "app"], cwd=STAGE,
            env={**os.environ, "PORT": str(self.port), "DATA_DIR": folder},
            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        deadline = time.monotonic() + 30
        while True:
            try:
                if self.request("GET", "/health")[0] == 200:
                    return
            except OSError:
                pass
            if time.monotonic() > deadline or self.proc.poll() is not None:
                self.kill()
                raise AssertionError(f"no /health: {self.proc.stderr.read()[-2000:]!r}")
            time.sleep(0.05)

    def request(self, method, path, token=None, body=None, key=None):
        """(status, body text) over a new connection."""
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            headers = {"Content-Type": "application/json"}
            if token:
                headers["Authorization"] = f"Bearer {token}"
            if key:
                headers["Idempotency-Key"] = key
            conn.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
            response = conn.getresponse()
            return response.status, response.read().decode()
        finally:
            conn.close()

    def kill(self):
        """SIGKILL: no chance to shut down."""
        if self.proc.poll() is None:
            self.proc.send_signal(signal.SIGKILL)
        self.proc.wait(timeout=10)
        self.proc.stderr.close()


@unittest.skipUnless(hasattr(signal, "SIGKILL"), "needs POSIX signals")
class Killed(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.service = Process(self.folder.name)

    def tearDown(self):
        self.service.kill()
        self.folder.cleanup()

    def test_responses_sent_before_a_kill_stay_true(self):
        s = self.service
        self.assertEqual(s.request("POST", "/_test/reset", body=fleet(3))[0], 204)
        self.assertEqual(s.request("POST", "/releases", FEED, {"package": "p", "version": "1.0.0", "day": 0}, "r0")[0], 201)
        self.assertEqual(s.request("POST", "/advisories", FEED, {
            "advisory_id": "A", "package": "p", "ranges": [{"introduced": None, "fixed": "9.0.0"}],
            "severity": 80, "likelihood": 5, "day": 0}, "a0")[0], 201)
        answered, lock, enough = [], threading.Lock(), threading.Event()

        def worker(i):
            if i % 2:
                job = ("POST", "/releases", FEED, {"package": "p", "version": f"1.{i}.0", "day": 0}, f"w{i}")
            else:
                job = ("POST", f"/deployments/d{i % 3 + 1}/scans", SCANNER,
                       {"day": 0, "packages": [{"package": "p", "version": "1.0.0"}]}, f"w{i}")
            try:
                got = s.request(*job)
            except OSError:
                return
            with lock:
                answered.append((job, got))
                if len(answered) >= 15:
                    enough.set()

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(60)]
        for t in threads:
            t.start()
        enough.wait(timeout=30)
        s.kill()
        for t in threads:
            t.join(timeout=15)
        self.assertGreaterEqual(len(answered), 15)
        self.service = s = Process(self.folder.name)
        for job, first in answered:
            self.assertEqual(s.request(*job), first, job)
        _, summary = s.request("GET", "/summary", OPS)
        _, exported = s.request("GET", "/_test/export")
        s.kill()
        self.service = s = Process(self.folder.name)
        self.assertEqual(s.request("GET", "/summary", OPS)[1], summary)
        self.assertEqual(s.request("GET", "/_test/export")[1], exported)

    def test_bad_requests_leave_the_process_serving(self):
        s = self.service
        with socket.create_connection(("127.0.0.1", s.port)) as raw:
            raw.sendall(b"NONSENSE\r\n\r\n")
            self.assertIn(b"400", raw.recv(1000))
        with socket.create_connection(("127.0.0.1", s.port)) as raw:
            raw.sendall(b"POST /releases HTTP/1.1\r\nContent-Length: 50\r\n\r\n{")    # then hang up
        with socket.create_connection(("127.0.0.1", s.port)) as raw:
            raw.sendall(b"GET /health HTTP/1.1\r\nX: " + b"a" * 70000 + b"\r\n\r\n")
            raw.recv(1000)
        status, text = s.request("POST", "/_test/reset", body=fleet(3))
        self.assertEqual(status, 204, text)
        status, text = s.request("POST", "/releases", FEED, None, "k")
        self.assertEqual((status, json.loads(text)["error"]["code"]), (422, "validation_failed"))
        self.assertEqual(s.request("GET", "/health")[0], 200)


if __name__ == "__main__":
    unittest.main()
