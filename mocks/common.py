"""What both stand-ins share: a small HTTP server, and the ways in which it can misbehave.

Nothing in mocks/ imports the bridge. The stand-ins read and write their IDocs with code of their own, so that a
mistake in the bridge's idea of the format is not mirrored on the other side.
"""

from __future__ import annotations

import contextlib
import json
import sys
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

# done: whether the request is carried out before things go wrong
FAULTS = {
    "error": (False, "answers 500 and does nothing"),
    "error after": (True, "does it, then answers 500"),
    "busy": (False, "answers 503 and asks to wait"),
    "lost": (True, "does it, then closes the connection without an answer"),
    "cut": (False, "closes the connection without doing anything"),
    "slow": (True, "does it, then takes longer to answer than anybody waits"),
    "garbage": (True, "does it, then answers 200 with something that is not JSON"),
    "page": (False, "does nothing and answers 200 with a web page, as a proxy in front of it might"),
}


@dataclass
class Reply:
    code: int
    body: Any
    fault: str = ""
    headers: dict[str, str] = field(default_factory=dict)

    def raw(self) -> bytes:
        return b"<html>It works!</html>" if self.fault in ("garbage", "page") else json.dumps(self.body).encode()


class Mock:
    """State behind a lock. Subclasses implement `answer`."""

    def __init__(self, token: str, slow_seconds: float = 8.0):
        self.token = token
        self.slow_seconds = slow_seconds
        self.lock = threading.RLock()
        self.faults: deque[tuple[str, str]] = deque()  # (part of "METHOD /path", what goes wrong)
        self.requests: list[dict[str, Any]] = []
        self.held = threading.Event()
        self.hold_at = ("", 0)

    def misbehave(self, matching: str, fault: str, times: int = 1) -> None:
        """The next `times` calls that match go wrong."""
        if fault not in FAULTS:
            raise ValueError(fault)
        with self.lock:
            self.faults.extend([(matching, fault)] * times)

    def hold(self, matching: str, number: int) -> None:
        """Keeps the answer to the n-th call that matches, whatever else goes wrong with it."""
        self.hold_at = (matching, number)

    def take_fault(self, call: str) -> str:
        for entry in self.faults:
            if entry[0] in call:
                self.faults.remove(entry)
                return entry[1]
        return ""

    def handle(self, method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        """The same for every way to get here: over a socket, or directly from a test."""
        call = f"{method} {path}"
        if headers.get("authorization", "") != f"Bearer {self.token}" and not path.startswith("/sim/"):
            return Reply(401, {"error": "A valid token is needed"})
        with self.lock:
            fault = "" if path.startswith("/sim/") else self.take_fault(call)
            if not path.startswith("/sim/"):
                self.requests.append({"call": call, "fault": fault, "began": time.monotonic()})
            entry = self.requests[-1] if self.requests else {}
            if fault and not FAULTS[fault][0]:
                reply = Reply({"busy": 503, "page": 200}.get(fault, 500), {"error": "Internal error"}, fault)
                if fault == "busy":
                    reply.headers["Retry-After"] = "1"
            else:
                try:
                    reply = self.answer(method, path, headers, body)
                except (KeyError, ValueError, TypeError, AttributeError) as error:
                    reply = Reply(400, {"error": f"{type(error).__name__}: {error}"})
                reply.fault = fault
                if fault == "error after":
                    reply.code, reply.body = 500, {"error": "Internal error"}
            matching, number = self.hold_at
            if number and matching in call:
                self.hold_at = (matching, number - 1)
                if number == 1:
                    reply.fault = "hold"
            entry["code"] = reply.code
        return reply

    def answer(self, method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        raise NotImplementedError


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    find: Callable[[str], tuple[Mock, str]]

    def serve(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        mock, path = type(self).find(self.path)
        headers = {name.lower(): value for name, value in self.headers.items()}
        reply = mock.handle(self.command, path, headers, body)
        if reply.fault in ("lost", "cut"):
            self.close_connection = True
            return
        if reply.fault == "slow":
            time.sleep(mock.slow_seconds)
        if reply.fault == "hold":
            mock.held.set()
            with contextlib.suppress(OSError):
                self.connection.recv(1)  # returns when the other side is gone
            self.close_connection = True
            return
        raw = reply.raw()
        with contextlib.suppress(OSError):  # nobody may be waiting any more
            self.send_response(reply.code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            for name, value in reply.headers.items():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(raw)

    do_GET = do_POST = do_PUT = serve

    def log_message(self, format: str, *args: Any) -> None:
        pass


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A bridge that was killed leaves broken connections behind. Anything else is worth knowing."""
        if not isinstance(sys.exc_info()[1], OSError):
            super().handle_error(request, client_address)


def start(port: int, find: Callable[[str], tuple[Mock, str]]) -> Server:
    """Serves in a thread. `find` says which stand-in a path belongs to, and what is left of the path."""
    handler = type("Bound", (Handler,), {"find": staticmethod(find)})
    server = Server(("127.0.0.1", port), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
