"""Everything at once: many deliveries, and at every step something may be repeated, reordered, lost, or interrupted.

evals/crash.py kills real processes, one scenario at a time. This plays random mixtures of all of it in one process,
which is fast enough for thousands of them. Here a death is an exception out of a crash point, after which only the
database is left. When the storm is over, a person sends the dead letters again, and evals/check.py compares the
records of the ERP and the warehouse.

    python -m evals.storm                 # 2,000 runs on all cores
    python -m evals.storm --seed 17       # one of them, with everything that happened
"""

from __future__ import annotations

import argparse
import os
import random
import sys
import tempfile
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from evals.check import violations
from evals.world import ERP_TOKEN, ERP_URL, WAREHOUSE_TOKEN, WAREHOUSE_URL, Direct, World, items
from idoc_bridge import client, faults, store
from idoc_bridge.api import EVENTS
from idoc_bridge.engine import Engine
from idoc_bridge.settings import Settings

FAULTS = ["error", "error after", "busy", "lost", "cut", "slow", "garbage", "page"]
ARTICLES = [("104711", "PCE"), ("CHALK", "KGM"), ("CORD", "MTR")]


class Died(BaseException):
    """Not an Exception, so that nothing in the bridge can catch it."""


class Storm:
    def __init__(self, home: Path, seed: int, talk: bool = False):
        self.chance = random.Random(seed)
        self.talk = talk
        self.count: Counter[str] = Counter()
        self.world = World()
        self.wire = Direct(self.world)
        self.time = 1_800_000_000.0
        self.settings = Settings(
            database=str(home / "bridge.db"),
            erp_url=ERP_URL,
            erp_token=ERP_TOKEN,
            warehouse_url=WAREHOUSE_URL,
            warehouse_token=WAREHOUSE_TOKEN,
        )
        self.danger = 0.0  # of dying at a crash point
        self.engine = Engine(self.settings, now=lambda: self.time, transport=self.wire)
        store.point = client.point = self.point  # type: ignore[attr-defined]

    def say(self, what: str) -> None:
        self.count[what.split(":")[0]] += 1
        if self.talk:
            print(f"{self.time - 1_800_000_000:8.1f}  {what}")

    def point(self, label: str) -> None:
        if self.chance.random() < self.danger:
            self.say(f"death: {label}")
            raise Died

    def alive(self, action: str, *arguments: object) -> bool:
        """Lets the bridge do something. False if it died on the way; then it is started again."""
        try:
            getattr(self.engine, action)(*arguments)
            return True
        except Died:
            danger, self.danger = self.danger, 0.0
            self.engine.close()
            self.engine = Engine(self.settings, now=lambda: self.time, transport=self.wire)
            self.danger = danger
            return False

    def carry(self) -> None:
        """Hands over what waits outside, in any order, some of it more than once."""
        for one in self.chance.sample(self.world.erp.outgoing, len(self.world.erp.outgoing)):
            again = one["sent"] and self.chance.random() < 0.1
            if again or (not one["sent"] and self.chance.random() < 0.7):
                stored = self.alive("accept_idocs", one["payload"], "erp", "ERPCLNT800")
                self.say(f"{'repeat' if again else 'handed over'}: IDoc {one['docnum']}")
                if not again:
                    self.world.erp.handed_over(one["docnum"], stored)
        for one in self.chance.sample(self.world.warehouse.events, len(self.world.warehouse.events)):
            again = one["delivered"] and self.chance.random() < 0.1
            if again or (not one["delivered"] and self.chance.random() < 0.7):
                body = EVENTS.validate_python(one["event"]).model_dump()
                stored = self.alive("accept_event", body)
                self.say(f"{'repeat' if again else 'handed over'}: {one['event']['event_id']}")
                if not again:
                    self.world.warehouse.handed_over(one["event"]["event_id"], stored)

    def outside(self, number: int) -> None:
        """Something happens to one delivery."""
        erp, warehouse, name = self.world.erp, self.world.warehouse, f"{80000 + number:010}"
        reference = f"ERPCLNT800-{name}"
        delivery, order = erp.deliveries.get(name), warehouse.find(reference)
        amount = str(self.chance.randint(1, 50))
        format = self.chance.choice(["xml", "flat"])
        if delivery is None:
            some = [(*self.chance.choice(ARTICLES),) for _ in range(self.chance.randint(1, 3))]
            erp.create(name, items(*[(article, amount, unit) for article, unit in some]), format=format)
            self.say(f"ordered: {name}")
        elif delivery["deleted"] or (order and order["shipments"]):
            return
        elif self.chance.random() < 0.15:
            erp.delete(name, format)
            self.say(f"deleted: {name}")
        elif self.chance.random() < 0.4:
            erp.change(name, {"000010": (amount, amount)}, format)
            self.say(f"changed: {name} to {amount}")
        elif order and order["status"] == "open" and self.current(name, order):
            first = order["lines"][0]
            less = {first["line"]: str(int(first["quantity"]) // 2)} if self.chance.random() < 0.3 else {}
            warehouse.ship(reference, less if less.get(first["line"]) != "0" else {})
            self.say(f"shipped: {name} {less or 'in full'}")

    def current(self, name: str, order: dict) -> bool:
        """Whether the warehouse has the newest version; a change after the shipment is another story."""
        waiting = [one for one in self.world.erp.outgoing if one["delivery"] == name and not one["sent"]]
        with self.engine.store.read() as db:
            busy = db.rows("SELECT 1 FROM messages WHERE delivery = ? AND kind = 'order' AND state NOT IN "
                           "('done', 'superseded')", order["order"])  # fmt: skip
        return not waiting and not busy

    def play(self) -> list[str]:
        self.danger = 0.01
        for _ in range(self.chance.randint(20, 60)):
            if self.chance.random() < 0.5:
                self.outside(self.chance.randint(1, 4))
            if self.chance.random() < 0.1:
                self.world.warehouse.adjust("104711", str(self.chance.randint(1, 9)), "EA", "damaged")
                self.say("corrected")
            if self.chance.random() < 0.3:
                mock = self.chance.choice([self.world.erp, self.world.warehouse])
                fault = self.chance.choice(FAULTS)
                mock.misbehave("", fault, times=self.chance.choice((1, 1, 1, 7)))
                self.say(f"fault: {fault}")
            self.carry()
            for _ in range(self.chance.randint(0, 6)):
                self.alive("step")
            self.time += self.chance.choice((0.1, 1, 5, 40))
        self.calm()
        return violations(self.world.erp, self.world.warehouse)

    def calm(self) -> None:
        """The storm is over: nothing goes wrong any more, and somebody sends the dead letters again."""
        self.danger = 0.0
        self.world.erp.faults.clear()
        self.world.warehouse.faults.clear()
        for _ in range(12):
            self.carry()
            for _ in range(30):
                self.engine.drain()
                self.time += 60
            with self.engine.store.read() as db:
                waiting = db.rows("SELECT id, changes FROM messages WHERE state IN ('dead', 'parked')")
            for row in waiting:
                self.say("replayed")
                self.engine.replay(row["id"], row["changes"], "ops", "the storm is over")


def run(seed: int, talk: bool = False) -> tuple[int, list[str], Counter[str]]:
    real = faults.point
    with tempfile.TemporaryDirectory(prefix="ib-storm-") as home:
        storm = Storm(Path(home), seed, talk)
        try:
            return seed, storm.play(), storm.count
        finally:
            storm.engine.close()
            store.point = client.point = real  # type: ignore[attr-defined]


def main() -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n")[0])
    parser.add_argument("--runs", type=int, default=2_000)
    parser.add_argument("--seed", type=int)
    args = parser.parse_args()
    if args.seed is not None:
        _, found, _ = run(args.seed, talk=True)
        print("\n".join(found) or "Nothing lost, nothing done twice.")
        return 1 if found else 0
    began, total, wrong = time.monotonic(), Counter[str](), []
    with ProcessPoolExecutor(os.cpu_count()) as pool:
        for seed, found, count in pool.map(run, range(args.runs), chunksize=8):
            total += count
            if found:
                wrong.append((seed, found[0]))
    print(
        f"{args.runs:,} storms: {total['ordered']:,} deliveries, {total['changed'] + total['deleted']:,} changes and "
        f"deletions, {total['shipped']:,} shipments, {total['corrected']:,} stock corrections; {total['repeat']:,} "
        f"repeats, {total['fault']:,} faults, {total['death']:,} deaths, {total['replayed']:,} replays. "
        f"{len(wrong)} with something lost, doubled or wrong. {time.monotonic() - began:.0f} s."
    )
    for seed, first in wrong[:20]:
        print(f"  seed {seed}: {first}")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
