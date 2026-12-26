"""Plays a morning between an ERP and a warehouse in which most things go wrong once.

    python -m demo            # plays the story, then keeps everything running, with the page on http://127.0.0.1:8320
    python -m demo --once     # plays it, prints the end, tries again what waits, and stops

Three real processes talk over HTTP: this one serves the two stand-ins (8321 and 8322), the bridge runs on 8320 and is
killed once in the middle. Everything is synthetic; the database is new every time.
"""

from __future__ import annotations

import argparse
import os
import secrets
import signal
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from evals.check import violations
from evals.world import items
from idoc_bridge import access, mapping
from idoc_bridge.settings import Settings
from idoc_bridge.store import Store
from mocks.common import start
from mocks.erp import Erp
from mocks.warehouse import Warehouse

BRIDGE, ERP, WAREHOUSE = 8320, 8321, 8322
ROOT = Path(__file__).parent.parent

KARSTHOLM = {"PARTNER_ID": "0000100200", "NAME1": "Karstholm Climbing", "CITY1": "Hamburg", "POSTL_COD1": "20095"}
VELRIKA = {"PARTNER_ID": "0000100300", "NAME1": "Velrika Outdoor", "CITY1": "Aarhus", "COUNTRY1": "DK"}
TARNFELD = {"PARTNER_ID": "0000100400", "NAME1": "Tarnfeld Sport", "CITY1": "Innsbruck", "COUNTRY1": "AT"}
OSMUND = {"PARTNER_ID": "0000100500", "NAME1": "Osmund & Pike", "CITY1": "Leeds", "COUNTRY1": "GB"}

HELMET = {"material": "104711", "text": "Helmet Alto, grey", "unit": "PCE"}
ROPE = {"material": "ROPE-60", "text": "Rope 60 m, dry treated", "unit": "CT", "base_unit": "PCE"}
CHALK = {"material": "104890", "text": "Chalk, loose", "unit": "KGM"}


class Stage:
    """The two stand-ins, the bridge as a process, and somebody who carries messages between them."""

    def __init__(self, home: Path):
        now = datetime.now(UTC)
        tokens = {role: secrets.token_urlsafe(24) for role in ("erp", "warehouse", "operator", "viewer")}
        self.tokens, self.outbound = tokens, secrets.token_urlsafe(24)
        self.erp, self.warehouse = Erp(self.outbound, now), Warehouse(self.outbound, now)
        self.servers = [
            start(ERP, lambda path: (self.erp, path)),
            start(WAREHOUSE, lambda path: (self.warehouse, path)),
        ]
        store = Store(str(home / "bridge.db"), time.time)
        with store.write("mapping loaded") as tx:
            mapping.load(Settings().mapping_file, tx)
        names = {"erp": "erp-800", "warehouse": "warehouse", "operator": "dana", "viewer": "sam"}
        for role, name in names.items():
            access.issue(store, name, role, "ERPCLNT800" if role == "erp" else "", tokens[role])
        store.close()
        self.environment = {
            **os.environ,
            "BRIDGE_DB": str(home / "bridge.db"),
            "ERP_URL": f"http://127.0.0.1:{ERP}",
            "WAREHOUSE_URL": f"http://127.0.0.1:{WAREHOUSE}",
            "ERP_TOKEN": self.outbound,
            "WAREHOUSE_TOKEN": self.outbound,
            "BRIDGE_TIMEOUT_SECONDS": "1",
            "BRIDGE_LEASE_SECONDS": "2",
            "BRIDGE_RETRY_BASE_SECONDS": "0.1",
            "BRIDGE_ATTEMPTS": "4",
        }
        self.http = httpx.Client(base_url=f"http://127.0.0.1:{BRIDGE}", timeout=10)
        self.process: subprocess.Popen[bytes] | None = None

    def start_bridge(self) -> None:
        command = [sys.executable, "-m", "idoc_bridge", "serve", "--port", str(BRIDGE)]
        self.process = subprocess.Popen(command, cwd=ROOT, env=self.environment)
        for _ in range(400):
            if self.process.poll() is not None:
                raise SystemExit("The bridge did not start. Is port 8320 in use?")
            if self.waiting() is not None:
                return
            time.sleep(0.05)
        raise SystemExit("The bridge did not start within 20 seconds")

    def kill_bridge(self) -> None:
        assert self.process is not None
        self.process.send_signal(signal.SIGKILL)
        self.process.wait()

    def stop(self) -> None:
        if self.process and self.process.poll() is None:
            self.process.terminate()
            self.process.wait(15)
        for server in self.servers:
            server.shutdown()

    def waiting(self) -> dict[str, int] | None:
        try:
            return {row["state"]: row["n"] for row in self.http.get("/health").json()["waiting"]}
        except (httpx.HTTPError, ValueError):
            return None

    def post(self, path: str, body: bytes, who: str) -> int:
        try:
            headers = {"Authorization": f"Bearer {self.tokens[who]}"}
            return self.http.post(path, content=body, headers=headers).status_code
        except httpx.HTTPError:
            return 0

    def carry(self, repeats: int = 1) -> bool:
        idocs, events = self.erp.pending(), self.warehouse.pending()
        for one in idocs:
            code = [self.post("/idocs", one["payload"], "erp") for _ in range(repeats)][-1]
            self.erp.handed_over(one["docnum"], code == 202)
        for one in events:
            body = httpx.Request("POST", "http://x", json=one["event"]).content
            code = [self.post("/warehouse/events", body, "warehouse") for _ in range(repeats)][-1]
            self.warehouse.handed_over(one["event"]["event_id"], code == 202)
        return bool(idocs or events)

    def settle(self, repeats: int = 1) -> None:
        for _ in range(3000):
            carried, waiting = self.carry(repeats), self.waiting()
            if not carried and waiting is not None and not (waiting.get("ready") or waiting.get("working")):
                return
            time.sleep(0.02)
        raise SystemExit("The bridge did not come to an end")

    def ask(self, method: str, path: str, body: Any = None) -> Any:
        answer = self.http.request(
            method, path, json=body, headers={"Authorization": f"Bearer {self.tokens['operator']}"}
        )
        answer.raise_for_status()
        return answer.json()


def say(text: str) -> None:
    print(f"  {text}", flush=True)


def ref(number: str) -> str:
    return f"ERPCLNT800-{number.zfill(10)}"


def story(stage: Stage) -> None:
    erp, warehouse = stage.erp, stage.warehouse

    say("80001  ordered, shipped, posted. Nothing goes wrong.")
    erp.create("80001", items({**HELMET, "quantity": "12"}), ship_to=KARSTHOLM)
    stage.settle()
    warehouse.ship(ref("80001"))

    say("80002  comes as a flat file, every message is sent three times, and 57 of 60 ropes are shipped.")
    rope = {**ROPE, "quantity": "5", "base_quantity": "60"}
    erp.create("80002", items(rope, {**CHALK, "quantity": "2.5"}), ship_to=VELRIKA, format="flat")
    stage.settle(repeats=3)
    warehouse.ship(ref("80002"), less={"000010": "57"})
    stage.settle(repeats=3)

    say("80003  the warehouse takes the order, but its answer is lost twice.")
    warehouse.misbehave("PUT", "lost", times=2)
    erp.create("80003", items({**HELMET, "quantity": "4"}), ship_to=OSMUND)
    stage.settle()
    warehouse.ship(ref("80003"))

    say("80004  the bridge is killed after the warehouse took the order and before it could answer.")
    warehouse.hold("PUT", 1)
    erp.create("80004", items({**HELMET, "quantity": "7"}), ship_to=TARNFELD)
    stage.carry()
    if not warehouse.held.wait(10):
        raise SystemExit("The order did not reach the warehouse")
    stage.kill_bridge()
    stage.start_bridge()
    stage.settle()
    warehouse.ship(ref("80004"))

    say("80005  the change arrives before the order it changes.")
    erp.create("80005", items({**HELMET, "quantity": "3"}), ship_to=KARSTHOLM)
    erp.change("80005", {"000010": ("9", "9")})
    erp.outgoing[-2:] = reversed(erp.outgoing[-2:])
    stage.settle()
    warehouse.ship(ref("80005"))

    say("80006  deleted in the ERP before it is shipped.")
    erp.create("80006", items({**HELMET, "quantity": "1"}), ship_to=VELRIKA)
    stage.settle()
    erp.delete("80006")
    stage.settle()

    say("80007  comes from a storage location that has no mapping yet.")
    elsewhere = {"plant": "DE03", "storage_location": "0002"}
    erp.create("80007", items({**HELMET, "quantity": "6", **elsewhere}), ship_to=OSMUND)

    say("80008  has an article the warehouse does not know.")
    warehouse.blocked.add("LAMP-3")
    lamp = {"material": "LAMP-3", "text": "Head lamp", "quantity": "10", "unit": "PCE"}
    erp.create("80008", items(lamp, {**HELMET, "quantity": "2"}), ship_to=TARNFELD)
    stage.settle()

    say("80009  is sent while the warehouse is down, until the bridge gives up.")
    warehouse.misbehave("PUT", "error", times=4)
    erp.create("80009", items({**HELMET, "quantity": "8"}), ship_to=KARSTHOLM)
    stage.settle()

    say("80010  55 of 60 ropes are shipped. That is 4.58333… cartons, and the ERP takes three decimals.")
    erp.create("80010", items(rope), ship_to=OSMUND)
    stage.settle()
    warehouse.ship(ref("80010"), less={"000010": "55"})

    say("80011  is changed in the ERP after it has left the warehouse.")
    erp.create("80011", items({**HELMET, "quantity": "5"}), ship_to=VELRIKA)
    stage.settle()
    warehouse.ship(ref("80011"))
    stage.settle()
    erp.change("80011", {"000010": ("6", "6")})
    stage.settle()

    say("ADJ-0001  3 helmets are found damaged. The ERP posts it, but its answer is lost.")
    erp.misbehave("POST /idocs", "lost")
    warehouse.adjust("104711", "3", "EA", "damaged")

    say("80012  is at the warehouse and not shipped yet.")
    erp.create("80012", items({**HELMET, "quantity": "20"}, {**CHALK, "quantity": "12"}), ship_to=TARNFELD)

    say("       A file with a broken quantity arrives and is refused.")
    broken = (
        erp.outgoing[0]["payload"].replace(b"<LGMNG>12.000", b"<LGMNG>12,000").replace(b"0004711001", b"0004799999")
    )
    stage.post("/idocs", broken, "erp")
    stage.settle()


# What must have come of it: the group each delivery is in, and the result of the comparison for its first item.
EXPECTED = {
    "0000080001": ("done", "complete"),
    "0000080002": ("done", "short"),
    "0000080003": ("done", "complete"),
    "0000080004": ("done", "complete"),
    "0000080005": ("done", "complete"),
    "0000080006": ("done", "deleted"),
    "0000080007": ("attention", "not_at_warehouse"),
    "0000080008": ("attention", "not_at_warehouse"),
    "0000080009": ("attention", "not_at_warehouse"),
    "0000080010": ("attention", "not_posted"),
    "0000080011": ("attention", "changed_too_late"),
    "0000080012": ("moving", "open"),
    "ADJ-0001": ("done", "complete"),
}
AFTERWARDS = EXPECTED | {number: ("moving", "open") for number in ("0000080007", "0000080008", "0000080009")}


def show(stage: Stage, expected: dict[str, tuple[str, str]]) -> bool:
    lines = {line["title"]: line for line in stage.ask("GET", "/api/overview")["lines"]}
    verdicts: dict[str, dict[str, Any]] = {}
    for line in stage.ask("GET", "/api/reconciliation")["lines"]:
        verdicts.setdefault(
            line["reference"].rpartition("-")[2] if line["kind"] == "delivery" else line["reference"], line
        )
    print(f"\n  {'':10}{'ERP wants':>10}{'shipped':>9}{'posted':>8}      result")
    good = set(lines) == set(expected)
    for title in sorted(lines):
        line, found = lines[title], verdicts[title]
        right = expected.get(title) == (line["group"], found["verdict"])
        good &= right
        numbers = "".join(
            f"{found[name] or '–':>{size}}" for name, size in (("wanted", 10), ("shipped", 9), ("posted", 8))
        )
        note = f" [{line['says']}]" if line["group"] == "attention" else ""
        note += "" if right else "  <-- NOT EXPECTED"
        print(f"  {title.lstrip('0'):10}{numbers} {found['unit']:4} {found['meaning']}{note}")
    return good


def try_again(stage: Stage) -> None:
    """What a person would do on the page: add what is missing, then send again."""
    stage.warehouse.blocked.clear()
    site = {
        "kind": "site",
        "source": "DE03/0002",
        "target": {"site": "BER"},
        "version": 0,
        "reason": "new storage location",
    }
    stage.ask("PUT", "/api/mappings", site)
    for line in stage.ask("GET", "/api/overview")["lines"]:
        if line["title"] in ("0000080007", "0000080008", "0000080009"):
            message = stage.ask("GET", f"/api/messages/{line['message']}")
            body = {"changes": message["changes"], "reason": "the cause is gone"}
            stage.ask("POST", f"/api/messages/{line['message']}/replay", body)
    stage.settle()


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--once", action="store_true", help="play the story, check the end, and stop")
    args = parser.parse_args()
    signal.signal(signal.SIGTERM, signal.default_int_handler)  # end in an orderly way, and take the bridge along
    with tempfile.TemporaryDirectory(prefix="idoc-bridge-demo-") as home:
        stage = Stage(Path(home))
        try:
            stage.start_bridge()
            print("\nThe story\n")
            story(stage)
            print("\nThe end, as the two systems outside tell it")
            good = show(stage, EXPECTED)
            if not args.once:
                stage.warehouse.blocked.clear()
                if not Path(Settings().ui, "index.html").exists():
                    print("\nThe page is not built yet. In ui/: npm ci && npm run build, then start this again.")
                print(f"\nThe page is on http://127.0.0.1:{BRIDGE}. Sign in with one of these tokens:")
                print(f"  dana, may change things   {stage.tokens['operator']}")
                print(f"  sam, may look             {stage.tokens['viewer']}")
                print(
                    "\nThe causes behind 80007, 80008 and 80009 can be dealt with there: add the mapping DE03/0002 for"
                )
                print("the first one, then send all three again. Ctrl-C ends everything.")
                while True:
                    stage.carry()
                    time.sleep(0.5)
            print("\nThe mapping is added, the article and the warehouse are back, and three messages are sent again.")
            try_again(stage)
            good &= show(stage, AFTERWARDS)
            doubled = [one for one in violations(stage.erp, stage.warehouse, finished=False)]
            print("\nLost or done twice, going by the records of the ERP and the warehouse:", len(doubled) or "nothing")
            for one in doubled:
                print(f"  {one}")
            return 0 if good and not doubled else 1
        except KeyboardInterrupt:
            print("\nEverything is stopped.")
            return 0
        finally:
            stage.stop()


if __name__ == "__main__":
    sys.exit(main())
