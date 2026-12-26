"""The bridge with one of its rules taken out. The crash test must notice each of them, or it proves nothing.

Only evals/crash.py starts this. Undisturbed, every one of these bridges gives the right result.
"""

from __future__ import annotations

import os
import threading
import time
import uuid
from typing import Any

from idoc_bridge import engine as module
from idoc_bridge.__main__ import main
from idoc_bridge.client import Answer
from idoc_bridge.engine import Engine, Receipt


def answers_before_it_has_stored() -> None:
    real = Engine.accept_idocs

    def accept(self: Engine, raw: bytes, sender: str, partner: str) -> list[Receipt]:
        def later() -> None:
            time.sleep(0.03)
            real(self, raw, sender, partner)

        threading.Thread(target=later, daemon=True).start()
        return [Receipt(0, "", False)]

    Engine.accept_idocs = accept  # type: ignore[method-assign]


def marks_a_message_as_sent_before_sending_it() -> None:
    real = Engine.send

    def send(self: Engine, message: dict[str, Any]) -> None:
        self.arrived(message, Answer(True, "sent"))
        real(self, message)

    Engine.send = send  # type: ignore[method-assign]


def a_new_message_id_for_every_attempt() -> None:
    Engine.message_id = staticmethod(lambda message: str(uuid.uuid4()))  # type: ignore[method-assign]


def never_takes_over_from_a_dead_worker() -> None:
    real = Engine.claim

    def claim(self: Engine) -> Any:
        with self.store.write("leases made endless") as tx:
            tx.run("UPDATE messages SET lease_until = lease_until + 1e9 WHERE state = 'working' AND lease_until < 5e9")
        return real(self)

    Engine.claim = claim  # type: ignore[method-assign]


WEAKNESSES = {
    "answers before it has stored": answers_before_it_has_stored,
    "marks a message as sent before sending it": marks_a_message_as_sent_before_sending_it,
    "a new message ID for every attempt": a_new_message_id_for_every_attempt,
    "never takes over from a dead worker": never_takes_over_from_a_dead_worker,
}

if __name__ == "__main__":
    assert module.Engine is Engine
    WEAKNESSES[os.environ["BRIDGE_WEAKNESS"]]()
    main()
