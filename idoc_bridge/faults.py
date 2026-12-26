"""The moments at which a crash is tried out.

`point` is called before and after every commit and around every request. In normal operation it does nothing. With
BRIDGE_FAULT_TRACE it writes down which moments were passed. With BRIDGE_CRASH_AT it sends this process a SIGKILL at the
given one: no exception, no cleanup, nothing flushed. evals/crash.py uses both.
"""

from __future__ import annotations

import os
import signal
import threading
from collections import Counter

TRACE = os.environ.get("BRIDGE_FAULT_TRACE", "")
CRASH_AT = os.environ.get("BRIDGE_CRASH_AT", "")

_passed: Counter[str] = Counter()
_lock = threading.Lock()


def point(label: str) -> None:
    if not TRACE and not CRASH_AT:
        return
    with _lock:
        _passed[label] += 1
        moment = f"{label}#{_passed[label]}"
        if TRACE:
            with open(TRACE, "a", encoding="utf-8") as trace:
                trace.write(moment + "\n")
        if moment == CRASH_AT:
            os.kill(os.getpid(), signal.SIGKILL)
