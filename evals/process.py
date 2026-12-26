"""A bridge as a process of its own, listening on a Unix socket, that can be killed and started again."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx

from evals.world import ERP_TOKEN, WAREHOUSE_TOKEN
from idoc_bridge import access, mapping
from idoc_bridge.settings import Settings
from idoc_bridge.store import Store

ROOT = Path(__file__).parent.parent
TOKENS = {"erp": "crash-test-erp", "warehouse": "crash-test-warehouse", "operator": "crash-test-operator"}


def prepare(database: Path) -> None:
    """A database with tables, mapping and tokens, to be copied for every run."""
    store = Store(str(database), time.time)
    with store.write("prepared") as tx:
        mapping.load(Settings().mapping_file, tx)
    for role, token in TOKENS.items():
        access.issue(store, role, role, "ERPCLNT800" if role == "erp" else "", token)
    store.close()


class Bridge:
    def __init__(self, home: Path, outside: str, module: str = "idoc_bridge", **settings: Any):
        self.home, self.module = home, module
        self.socket = home / "s"
        quick = {
            "BRIDGE_TIMEOUT_SECONDS": 0.6,
            "BRIDGE_LEASE_SECONDS": 0.9,
            "BRIDGE_RETRY_BASE_SECONDS": 0.05,
            "BRIDGE_ATTEMPTS": 4,
            "BRIDGE_WORKERS": 1,
        }
        self.environment = {
            **{name: value for name, value in os.environ.items() if not name.startswith("BRIDGE_")},
            "BRIDGE_DB": str(home / "bridge.db"),
            "ERP_URL": f"{outside}/erp",
            "ERP_TOKEN": ERP_TOKEN,
            "WAREHOUSE_URL": f"{outside}/warehouse",
            "WAREHOUSE_TOKEN": WAREHOUSE_TOKEN,
            **{name: str(value) for name, value in {**quick, **settings}.items()},
        }
        self.process: subprocess.Popen[bytes] | None = None
        self.client = httpx.Client(transport=httpx.HTTPTransport(uds=str(self.socket)), base_url="http://localhost")
        self.starts = 0

    def start(self, crash_at: str = "", trace: str = "") -> None:
        self.socket.unlink(missing_ok=True)
        self.client.close()
        self.client = httpx.Client(
            transport=httpx.HTTPTransport(uds=str(self.socket)), base_url="http://localhost", timeout=20
        )
        environment = {**self.environment, "BRIDGE_CRASH_AT": crash_at, "BRIDGE_FAULT_TRACE": trace}
        command = [sys.executable, "-m", self.module, "serve", "--uds", str(self.socket)]
        with open(self.home / "log", "ab") as log:
            self.process = subprocess.Popen(command, cwd=ROOT, env=environment, stdout=log, stderr=log)
        self.starts += 1
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and self.alive():
            if self.waiting() is not None:
                return
            time.sleep(0.01)
        if self.alive():
            raise RuntimeError("The bridge did not start within a minute")

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def kill(self) -> None:
        """SIGKILL: the process gets no chance to finish anything."""
        assert self.process is not None
        self.process.send_signal(signal.SIGKILL)
        self.process.wait()

    def exit_code(self) -> int | None:
        return self.process.poll() if self.process else None

    def stop(self) -> None:
        if self.alive():
            self.kill()
        self.client.close()

    def waiting(self) -> dict[str, int] | None:
        """How many messages are in which state, or None without an answer."""
        try:
            answer = self.client.get("/health").json()
        except (httpx.HTTPError, ValueError):
            return None
        return {row["state"]: row["n"] for row in answer["waiting"]}

    def call(self, method: str, path: str, role: str, **content: Any) -> httpx.Response | None:
        try:
            return self.client.request(method, path, headers={"Authorization": f"Bearer {TOKENS[role]}"}, **content)
        except httpx.HTTPError:
            return None

    def post(self, path: str, body: bytes, who: str) -> int:
        """For the carrier: what the ERP or the warehouse sees of a delivery attempt."""
        answer = self.call("POST", path, who, content=body)
        return answer.status_code if answer is not None else 0
