"""Kills the bridge at every moment it can be killed at, and compares the end with that of an undisturbed run.

Each scenario first runs undisturbed and writes down every moment it passes: before and after every commit, before every
request and after every answer (idoc_bridge/faults.py). Then it runs once per moment, and the process gets a SIGKILL
there. A further moment cannot be marked by code inside the bridge: the request has arrived and was carried out, and the
answer is still on its way. There the kill comes from outside, while the stand-in holds the answer back. On top come
kills at random times, up to three in one run.

After a kill the bridge is started again as a new process on the same database. The end must be the same as without the
kill, seen from outside: evals/check.py looks at the records of the ERP and of the warehouse only.

    python -m evals.crash                 # about 500 kills
    python -m evals.crash --weakened      # the same with five bridges or warehouses that lack one rule; each must fail
    python -m evals.crash --write         # also writes evals/results/crash.json and the table in the README
"""

from __future__ import annotations

import argparse
import json
import os
import random
import re
import shutil
import sys
import tempfile
import time
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals.check import violations
from evals.process import Bridge, prepare
from evals.world import World, items
from mocks.common import Mock, start

PORT = 8323
RESULTS = Path(__file__).parent / "results" / "crash.json"
README = Path(__file__).parent.parent / "README.md"
REF = "ERPCLNT800-0000080001"
ONE = items(("104711", "5", "PCE"))
CARTONS = {"material": "ROPE-9", "quantity": "5", "unit": "CT", "base_quantity": "60", "base_unit": "PCE"}
ELSEWHERE = {"material": "104711", "quantity": "5", "unit": "PCE", "plant": "DE03", "storage_location": "0002"}

Step = Callable[["Run"], object]


# Scenarios: what happens outside, step by step. After each step the bridge works until it has nothing left to do. ----


def add_mapping(run: Run) -> None:
    change = {"kind": "site", "source": "DE03/0002", "target": {"site": "BER"}, "version": 0, "reason": "new site"}
    run.insist("PUT", "/api/mappings", change)


def replay(run: Run) -> None:
    run.replay_all()


SCENARIOS: dict[str, list[Step]] = {
    "Ordered, shipped, posted": [
        lambda run: run.world.erp.create("80001", ONE),
        lambda run: run.world.warehouse.ship(REF),
    ],
    "Two flat files, one shipped short, everything sent twice": [
        lambda run: run.twice(),
        lambda run: run.world.erp.create("80001", items(CARTONS), format="flat"),
        lambda run: run.world.erp.create("80002", ONE, format="flat"),
        lambda run: run.world.warehouse.ship(REF, less={"000010": "57"}),
    ],
    "Changed, then deleted": [
        lambda run: run.world.erp.create("80001", ONE),
        lambda run: run.world.erp.change("80001", {"000010": ("7", "7")}),
        lambda run: run.world.erp.delete("80001"),
    ],
    "The change arrives before the order": [
        lambda run: run.out_of_order(),
        lambda run: run.world.warehouse.ship(REF),
    ],
    "Two stock corrections": [
        lambda run: run.world.warehouse.adjust("104711", "2", "EA", "damaged"),
        lambda run: run.world.warehouse.adjust("ROPE-9", "500", "G", "released"),
    ],
    "Mapping missing, added, replayed": [
        lambda run: run.world.erp.create("80001", items(ELSEWHERE)),
        add_mapping,
        replay,
        lambda run: run.world.warehouse.ship(REF),
    ],
    "Refused by the warehouse, corrected, replayed": [
        lambda run: run.world.warehouse.blocked.add("104711"),
        lambda run: run.world.erp.create("80001", ONE),
        lambda run: run.world.warehouse.blocked.clear(),
        replay,
        lambda run: run.world.warehouse.ship(REF),
    ],
    "Order arrived, all answers lost, given up, replayed": [
        lambda run: run.world.warehouse.misbehave("PUT", "lost", times=4),
        lambda run: run.world.erp.create("80001", ONE),
        replay,
        lambda run: run.world.warehouse.ship(REF),
    ],
}


@dataclass(frozen=True)
class Death:
    moment: str  # a label of idoc_bridge.faults, or the request whose answer is on its way
    kind: str = "point"  # point, in flight or random
    seed: int = 0
    span: float = 0  # how long the undisturbed run took, for random times


class Run:
    """One scenario, from an empty world to its end, with or without a death on the way."""

    def __init__(self, home: Path, name: str, scenario: str, weakness: str = ""):
        self.home = home / name
        self.home.mkdir()
        shutil.copy(home / "prepared.db", self.home / "bridge.db")
        self.scenario = scenario
        self.world: World = World()
        WORLDS[name] = self.world
        self.patience = 12 if weakness else 60
        self.calm = 0.1 if weakness else 0.0  # one of them stores late, so look twice before believing it is finished
        self.world.warehouse.one_order_per_reference = weakness != FORGETFUL
        module = "evals.weakened" if weakness and weakness != FORGETFUL else "idoc_bridge"
        self.bridge = Bridge(self.home, f"http://127.0.0.1:{PORT}/{name}", module, BRIDGE_WEAKNESS=weakness)
        self.repeats = 1
        self.kills: list[float] = []
        self.began = 0.0

    def play(self, death: Death | None = None, trace: str = "") -> dict[str, Any]:
        held = None
        if death and death.kind == "in flight":
            matching, _, number = death.moment.rpartition("#")
            held = self.world.warehouse if matching.startswith("PUT") else self.world.erp
            held.hold(matching, int(number))
        if death and death.kind == "random":
            chance = random.Random(death.seed)
            self.kills = sorted(chance.uniform(0.2, death.span) for _ in range(chance.randint(1, 3)))
        self.held = held
        self.began = time.monotonic()
        self.bridge.start(death.moment if death and death.kind == "point" else "", trace)
        for step in SCENARIOS[self.scenario]:
            step(self)
            self.settle()
        if death and death.kind != "random" and self.bridge.starts == 1:
            raise LookupError("this moment did not come")
        self.bridge.stop()
        return self.outcome()

    def settle(self) -> None:
        """Carries messages and starts the bridge again when it is dead, until there is nothing left to do."""
        deadline = time.monotonic() + self.patience
        quiet_since = 0.0
        while time.monotonic() < deadline:
            if self.held and self.held.held.is_set():
                self.bridge.kill()
                self.held = None
            if self.kills and time.monotonic() - self.began > self.kills[0]:
                self.kills.pop(0)
                self.bridge.kill()
            if not self.bridge.alive():
                if self.bridge.exit_code() != -9:
                    raise RuntimeError(f"The bridge ended by itself with {self.bridge.exit_code()}")
                self.bridge.start()
            carried = self.world.carry(self.bridge.post, self.repeats)
            waiting = self.bridge.waiting()
            if carried or waiting is None or waiting.get("ready") or waiting.get("working"):
                quiet_since = 0.0
            else:
                quiet_since = quiet_since or time.monotonic()
                if time.monotonic() - quiet_since >= self.calm:
                    return
            time.sleep(0.01)
        raise TimeoutError(f"not finished after {self.patience} seconds")

    # Steps that need more than one line

    def twice(self) -> None:
        self.repeats = 2

    def out_of_order(self) -> None:
        with self.world.erp.lock:
            self.world.erp.create("80001", ONE)
            self.world.erp.change("80001", {"000010": ("7", "7")})
            self.world.erp.outgoing.reverse()

    def insist(self, method: str, path: str, body: dict[str, Any]) -> None:
        """A person who gets no answer tries again; a 409 then means that the first try had worked."""
        for _ in range(50):
            answer = self.bridge.call(method, path, "operator", json=body)
            if answer is not None and answer.status_code in (200, 409):
                return
            if not self.bridge.alive():
                self.bridge.start()
        raise RuntimeError(f"{method} {path} did not work")

    def replay_all(self) -> None:
        for _ in range(3):
            answer = self.bridge.call("GET", "/api/overview", "operator")
            if answer is None:
                self.settle()
                continue
            lines = [line for line in answer.json()["lines"] if line["group"] == "attention"]
            if not lines:
                return
            for line in lines:
                found = self.bridge.call("GET", f"/api/messages/{line['message']}", "operator")
                if found is not None:
                    body = {"changes": found.json()["changes"], "reason": "the cause is gone"}
                    self.insist("POST", f"/api/messages/{line['message']}/replay", body)
            self.settle()

    # The end, without what may differ: times, running numbers and how often something was tried

    def outcome(self) -> dict[str, Any]:
        erp, warehouse = self.world.erp, self.world.warehouse
        return {
            "wrong": violations(erp, warehouse),
            "deliveries": {
                number: {
                    "deleted": delivery["deleted"],
                    "posted": [{"date": issue["date"], "lines": issue["lines"]} for issue in delivery["goods_issues"]],
                }
                for number, delivery in erp.deliveries.items()
            },
            "goods movements": sorted(
                (json.dumps({**one, "idoc": ""}, sort_keys=True) for one in erp.goods_movements),
            ),
            "orders": sorted(
                json.dumps(
                    {
                        "order": order["order"],
                        "status": order["status"],
                        "lines": order["lines"],
                        "shipped": [shipment["lines"] for shipment in order["shipments"]],
                    },
                    sort_keys=True,
                )
                for order in warehouse.orders
            ),
            "statuses": {
                one["docnum"]: sorted({entry["status"] for entry in one["statuses"]} & {"05", "12", "17"})
                for one in erp.outgoing
            },
        }

    def repeated(self) -> int:
        """Requests that arrived a second time and were recognised."""
        calls = Counter(entry["call"] for entry in self.world.warehouse.requests if entry["call"].startswith("PUT"))
        return sum(count - 1 for count in calls.values())


WORLDS: dict[str, World] = {}
FORGETFUL = "a warehouse that starts a new order with every request"
WEAKNESSES = (
    "answers before it has stored",
    "marks a message as sent before sending it",
    "a new message ID for every attempt",
    "never takes over from a dead worker",
    FORGETFUL,
)


def find(path: str) -> tuple[Mock, str]:
    name, _, rest = path.lstrip("/").partition("/")
    return WORLDS[name].find(rest)


REQUESTS = {
    "order": "PUT /v1/orders",
    "confirmation": "POST /idocs",
    "movement": "POST /idocs",
    "status": "POST /status",
}


def deaths_of(trace: list[str], chance: random.Random, at_random: int, span: float) -> list[Death]:
    deaths = [Death(moment) for moment in trace]
    calls: Counter[str] = Counter()
    for moment in trace:
        if match := re.fullmatch(r"(\w+), about to be sent#\d+", moment):
            call = REQUESTS[match[1]]
            calls[call] += 1
            deaths.append(Death(f"{call}#{calls[call]}", "in flight"))
    return deaths + [Death("at a random time", "random", chance.randrange(10**9), span) for _ in range(at_random)]


KINDS = (
    ("Before a commit", "point", "before the commit"),
    ("After a commit", "point", "after the commit"),
    ("Request about to be sent", "point", "about to be sent"),
    ("Request carried out, answer on its way", "in flight", ""),
    ("Answer received, not stored", "point", "answered"),
    ("At one to three random times", "random", ""),
)


def kind_of(death: Death) -> str:
    return next(name for name, kind, part in KINDS if kind == death.kind and part in death.moment)


def test(
    home: Path, number: int, scenario: str, death: Death, expected: dict[str, Any], weakness: str
) -> dict[str, Any]:
    problem, repeated, starts = "", 0, 0
    for attempt in range(3):
        run = Run(home, f"{number}-{attempt}", scenario, weakness)
        try:
            end = run.play(death)
            repeated, starts = run.repeated(), run.bridge.starts
            if end["wrong"]:
                problem = end["wrong"][0]
            else:
                problem = next(
                    (f"other {part} than undisturbed" for part in expected if end[part] != expected[part]), ""
                )
        except LookupError as error:  # threads do not always take turns the same way; try to get there again
            problem = str(error)
            continue
        except (RuntimeError, TimeoutError) as error:
            problem = str(error)
        finally:
            run.bridge.stop()
            shutil.rmtree(run.home, ignore_errors=True)
        break
    return {
        "scenario": scenario,
        "moment": death.moment if death.kind != "random" else f"random, seed {death.seed}",
        "kind": kind_of(death),
        "kills": starts - 1 if starts else 0,
        "repeated": repeated,
        "problem": problem,
    }


def sweep(home: Path, at_once: int, at_random: int, only: str = "", weakness: str = "") -> list[dict[str, Any]]:
    scenarios = [name for name in SCENARIOS if any(part in name for part in only.split("|"))]
    chance = random.Random(20261228)

    def undisturbed(scenario: str) -> tuple[dict[str, Any], list[str], float]:
        name = f"base-{abs(hash((scenario, weakness)))}"
        run = Run(home, name, scenario, weakness)
        trace = home / f"{name}.trace"
        try:
            end = run.play(trace=str(trace))
        finally:
            run.bridge.stop()
        if end["wrong"]:
            raise SystemExit(f"Wrong without any kill: {scenario}: {end['wrong']}")
        return end, trace.read_text().split("\n")[:-1], time.monotonic() - run.began

    with ThreadPoolExecutor(at_once) as pool:
        bases = dict(zip(scenarios, pool.map(undisturbed, scenarios), strict=True))
        jobs = [
            (scenario, death)
            for scenario in scenarios
            for death in deaths_of(bases[scenario][1], chance, at_random, bases[scenario][2])
        ]
        return list(
            pool.map(
                lambda job: test(home, job[0], job[1][0], job[1][1], bases[job[1][0]][0], weakness),
                enumerate(jobs),
            )
        )


def table(cells: list[dict[str, Any]]) -> str:
    def count(some: list[dict[str, Any]]) -> str:
        return f"| {sum(not cell['problem'] for cell in some):,} | {len(some):,} |"

    lines = ["| Killed | Same end | Runs |", "|---|---:|---:|"]
    lines += [f"| {name} {count([cell for cell in cells if cell['kind'] == name])}" for name, _, _ in KINDS]
    lines += [f"| **All** {count(cells)}", "", "| Scenario | Same end | Runs |", "|---|---:|---:|"]
    names = dict.fromkeys(cell["scenario"] for cell in cells)
    lines += [f"| {name} {count([cell for cell in cells if cell['scenario'] == name])}" for name in names]
    return "\n".join(lines)


def weakened_table(found: dict[str, list[dict[str, Any]]]) -> str:
    lines = ["| Weakened: one rule taken out | Wrong ends | Runs | For example |", "|---|---:|---:|---|"]
    for name, cells in found.items():
        wrong = [cell["problem"] for cell in cells if cell["problem"]]
        example = Counter(re.sub(r"^\S+: ", "", problem) for problem in wrong).most_common(1)[0][0] if wrong else ""
        lines.append(f"| {name[0].upper() + name[1:]} | {len(wrong)} | {len(cells)} | {example} |")
    return "\n".join(lines)


def put_into_readme(name: str, block: str) -> None:
    begin, end = f"<!-- {name}: start -->\n", f"\n<!-- {name}: end -->"
    text = README.read_text(encoding="utf-8")
    before, rest = text.split(begin)
    README.write_text(f"{before}{begin}{block}{end}{rest.split(end, 1)[1]}", encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--only", default="", help="part of a scenario's name")
    parser.add_argument("--random", type=int, default=10, help="kills at random times, per scenario")
    parser.add_argument("--at-once", type=int, default=max(2, min(16, (os.cpu_count() or 2))))
    parser.add_argument("--weakened", action="store_true", help="check that the test notices a missing rule")
    parser.add_argument("--write", action="store_true")
    args = parser.parse_args()
    began = time.monotonic()
    server = start(PORT, find)
    stored: dict[str, Any] = json.loads(RESULTS.read_text()) if RESULTS.exists() else {}
    with tempfile.TemporaryDirectory(prefix="ib") as directory:
        home = Path(directory)
        prepare(home / "prepared.db")
        if args.weakened:
            found = {name: sweep(home, args.at_once, 0, args.only or "posted|corrections", name) for name in WEAKNESSES}
            print(weakened_table(found))
            blind = [name for name, cells in found.items() if not any(cell["problem"] for cell in cells)]
            stored["weakened"] = found
            block, name, failed = weakened_table(found), "weakened", bool(blind)
            print(f"\n{len(found) - len(blind)} of {len(found)} noticed. {time.monotonic() - began:.0f} s.")
        else:
            cells = sweep(home, args.at_once, args.random, args.only)
            print(table(cells))
            wrong = [cell for cell in cells if cell["problem"]]
            kills, repeated = sum(cell["kills"] for cell in cells), sum(cell["repeated"] > 0 for cell in cells)
            said = (
                f"{len(cells)} runs, {kills} kills, {len(wrong)} with another end than undisturbed. In {repeated} of "
                "them the warehouse got a request a second time."
            )
            print(f"\n{said} {time.monotonic() - began:.0f} s.")
            for cell in wrong[:40]:
                print(f"WRONG {cell['scenario']} / {cell['moment']}: {cell['problem']}")
            stored["runs"] = cells
            block, name, failed = f"{table(cells)}\n\n{said}", "crash", bool(wrong)
    server.shutdown()
    if args.write:
        RESULTS.parent.mkdir(exist_ok=True)
        RESULTS.write_text(json.dumps(stored, indent=1) + "\n", encoding="utf-8")
        put_into_readme(name, block)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
