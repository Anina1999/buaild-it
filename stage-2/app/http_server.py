"""HTTP/1.1 around `App.handle`: a threaded listener that answers every request with one
write, JSON errors included, and never lets a bad request end a worker silently."""
from __future__ import annotations

import socket
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .service import HTML, JSON, App, dumps

BODY_LIMIT = 1 << 20              # an API request body (spec §2's data volume is far below)
TEST_LIMIT = 512 << 20            # POST /_test/reset and /_test/import
REASONS = {200: "OK", 201: "Created", 204: "No Content", 400: "Bad Request",
           401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
           405: "Method Not Allowed", 409: "Conflict", 422: "Unprocessable Content",
           500: "Internal Server Error"}


PAGE_POLICY = ("default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; "
               "connect-src 'self'; base-uri 'none'; form-action 'none'")


class TooLarge(Exception):
    """A request body over its limit."""


class Handler(BaseHTTPRequestHandler):
    """One connection; `server.app` answers its requests."""
    protocol_version = "HTTP/1.1"
    server_version = "exposure"
    sys_version = ""

    def setup(self):
        super().setup()
        self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

    def log_message(self, format, *args):  # pylint: disable=redefined-builtin
        """Quiet: a request log per call would cost more than the call."""

    def do_GET(self):  # pylint: disable=invalid-name
        """Any method is answered the same way."""
        self.answer()

    do_POST = do_PUT = do_PATCH = do_DELETE = do_GET

    def answer(self) -> None:
        """Read the body, ask the app, write the response."""
        try:
            body = self.body(TEST_LIMIT if self.path.startswith("/_test/") else BODY_LIMIT)
        except TooLarge:
            self.close_connection = True
            self.send(422, dumps({"error": {"code": "validation_failed",
                                            "message": "request body too large"}}))
            return
        except (ValueError, OSError):
            self.close_connection = True
            self.send(400, dumps({"error": {"code": "bad_request",
                                            "message": "malformed request body"}}))
            return
        try:
            status, text, kind = self.server.app.handle(
                self.command, self.path, lambda name: self.headers.get_all(name) or [], body)
        except Exception:  # pylint: disable=broad-exception-caught  # a bug answers 500, the worker lives
            traceback.print_exc(file=sys.stderr)
            self.close_connection = True
            status, text, kind = 500, dumps({"error": {"code": "internal",
                                                       "message": "internal error"}}), JSON
        self.send(status, text, kind)

    def body(self, limit: int) -> bytes:
        """The request body, from Content-Length or chunked encoding."""
        if "chunked" in (self.headers.get("Transfer-Encoding") or "").lower():
            parts, size = [], 0
            while True:
                line = self.rfile.readline(1026)
                length = int(line.split(b";", 1)[0].strip(), 16)
                if length == 0:
                    while self.rfile.readline(1026).strip():
                        pass
                    return b"".join(parts)
                size += length
                if size > limit:
                    raise TooLarge()
                parts.append(self.rfile.read(length))
                self.rfile.readline(3)
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0:
            raise ValueError("negative Content-Length")
        if length > limit:
            raise TooLarge()
        data = self.rfile.read(length) if length else b""
        if len(data) != length:
            raise ConnectionError("the body ended early")
        return data

    def send(self, status: int, text: str, kind: str = JSON) -> None:
        """The whole response in one write."""
        data = text.encode()
        head = [f"HTTP/1.1 {status} {REASONS.get(status, 'Status')}"]
        if status != 204:
            head += [f"Content-Type: {kind}", f"Content-Length: {len(data)}"]
        if kind == HTML:     # the dashboard: nothing from another host, nothing cached
            head += ["Cache-Control: no-store", f"Content-Security-Policy: {PAGE_POLICY}"]
        if self.close_connection:
            head.append("Connection: close")
        self.wfile.write(("\r\n".join(head) + "\r\n\r\n").encode() + data)

    def send_error(self, code, message=None, explain=None):
        """Errors the request line or headers cause, as JSON (spec §4)."""
        self.close_connection = True
        self.send(code, dumps({"error": {"code": "bad_request", "message": message or ""}}))


class Server(ThreadingHTTPServer):
    """A threaded listener with room for spec §2's 50 requests in flight."""
    daemon_threads = True
    request_queue_size = 256
    allow_reuse_address = True

    def __init__(self, port: int, app: App):
        self.app = app
        super().__init__(("0.0.0.0", port), Handler)
