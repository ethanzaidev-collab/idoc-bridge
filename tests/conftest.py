from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from evals.world import ERP_TOKEN, ERP_URL, WAREHOUSE_TOKEN, WAREHOUSE_URL, Direct, World
from idoc_bridge import views
from idoc_bridge.api import EVENTS
from idoc_bridge.engine import Conflict, Engine
from idoc_bridge.idoc import IdocError
from idoc_bridge.settings import Settings


class Rig:
    """The bridge and both stand-ins in one process, with a clock that only moves when it is told to."""

    def __init__(self, home: Any, **settings: Any):
        self.world = World()
        self.erp, self.warehouse = self.world.erp, self.world.warehouse
        self.wire = Direct(self.world)
        self.time = 1_800_000_000.0
        self.settings = Settings(
            database=str(home / "bridge.db"),
            erp_url=ERP_URL,
            erp_token=ERP_TOKEN,
            warehouse_url=WAREHOUSE_URL,
            warehouse_token=WAREHOUSE_TOKEN,
            **settings,
        )
        self.engine = Engine(self.settings, now=lambda: self.time, transport=self.wire)

    def restart(self) -> None:
        """A new process as far as the bridge can tell: only the database is left."""
        self.engine.close()
        self.engine = Engine(self.settings, now=lambda: self.time, transport=self.wire)

    def post(self, path: str, body: bytes, who: str) -> int:
        try:
            if path == "/idocs":
                self.engine.accept_idocs(body, "erp", "ERPCLNT800")
            else:
                self.engine.accept_event(EVENTS.validate_json(body).model_dump())
        except IdocError:
            return 422
        except Conflict:
            return 409
        return 202

    def carry(self, repeats: int = 1) -> None:
        self.world.carry(self.post, repeats)

    def run(self, seconds: float = 0) -> None:
        """Works until nothing is due, then lets time pass and works again."""
        self.engine.drain()
        end = self.time + seconds
        while self.time < end:
            self.time = min(self.time + 1, end)
            self.engine.drain()

    def settle(self, repeats: int = 1) -> None:
        """Everything handed over and worked on, with plenty of time for retries."""
        for _ in range(3):
            self.carry(repeats)
            self.run(400)

    def rows(self, query: str, *values: object) -> list[dict[str, Any]]:
        with self.engine.store.read() as db:
            return db.rows(query, *values)

    def orders(self) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM messages WHERE kind = 'order' ORDER BY id")

    def only(self, kind: str) -> dict[str, Any]:
        found = self.rows("SELECT * FROM messages WHERE kind = ? ORDER BY id", kind)
        assert len(found) == 1, found
        return found[0]

    def trace(self, message: int) -> list[str]:
        return [row["text"] for row in self.rows("SELECT text FROM trace WHERE message = ? ORDER BY id", message)]

    def statuses(self, docnum: int = 0) -> list[str]:
        """The status history the ERP has for its n-th IDoc."""
        return [one["status"] for one in self.erp.outgoing[docnum]["statuses"]]

    def reconciliation(self) -> dict[tuple[str, str], str]:
        found = views.reconciliation(self.engine)
        return {(line["reference"], line["item"]): line["verdict"] for line in found["lines"]}

    def requests(self, matching: str) -> int:
        both = self.erp.requests + self.warehouse.requests
        return sum(matching in entry["call"] for entry in both)


REF = "ERPCLNT800-0000080001"


@pytest.fixture
def rig(tmp_path: Any) -> Iterator[Rig]:
    made = Rig(tmp_path)
    yield made
    made.engine.close()


@pytest.fixture
def make_rig(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:
    rigs = []

    def make(**settings: Any) -> Rig:
        rigs.append(Rig(tmp_path_factory.mktemp("rig"), **settings))
        return rigs[-1]

    yield make
    for one in rigs:
        one.engine.close()
