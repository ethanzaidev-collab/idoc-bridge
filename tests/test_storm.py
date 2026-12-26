"""Random mixtures of everything that can go wrong, and proof that a missing rule would show in them."""

from __future__ import annotations

import uuid
from typing import Any

import pytest

from evals import storm
from idoc_bridge.engine import Engine


def test_nothing_is_lost_or_done_twice() -> None:
    results = [storm.run(seed) for seed in range(120)]
    assert [(seed, found) for seed, found, _ in results if found] == []
    total = sum((count for _, _, count in results), storm.Counter())
    assert min(total[what] for what in ("changed", "deleted", "shipped", "repeat", "fault", "death", "replayed")) > 20


def new_message_id(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Engine, "message_id", staticmethod(lambda message: str(uuid.uuid4())))


def sent_before_it_is_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Engine.send

    def send(self: Engine, message: dict[str, Any]) -> None:
        self.arrived(message, storm.client.Answer(True, "sent"))
        real(self, message)

    monkeypatch.setattr(Engine, "send", send)


def any_order(monkeypatch: pytest.MonkeyPatch) -> None:
    real = Engine.store_order

    def store_order(self: Engine, tx: Any, transmission: int, found: Any, order: Any) -> Any:
        tx.run("UPDATE deliveries SET newest_key = ''")
        return real(self, tx, transmission, found, order)

    monkeypatch.setattr(Engine, "store_order", store_order)


@pytest.mark.parametrize("weaken", [new_message_id, sent_before_it_is_sent, any_order])
def test_a_missing_rule_shows(weaken: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    weaken(monkeypatch)
    assert any(storm.run(seed)[1] for seed in range(60))
