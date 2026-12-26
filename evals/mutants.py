"""Breaks one rule of the bridge at a time and checks that the tests notice.

    python -m evals.mutants            # about a minute on a fast machine

Each mutant is a copy of the repository with one small change in the source. If the tests still pass, they do not
protect that rule, and this ends with an error.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).parent.parent
ENGINE, CLIENT, MAPPING = "idoc_bridge/engine.py", "idoc_bridge/client.py", "idoc_bridge/mapping.py"
RECONCILE, API, STORE = "idoc_bridge/reconcile.py", "idoc_bridge/api.py", "idoc_bridge/store.py"
XML, FLAT, MODEL = "idoc_bridge/idoc/xml.py", "idoc_bridge/idoc/flat.py", "idoc_bridge/idoc/model.py"
DOCUMENTS = "idoc_bridge/documents.py"

# Area, what is broken, file, what stands there, what takes its place
MUTANTS: list[tuple[str, str, str, str, str]] = [
    ("Deduplication", "the client is not part of the key", ENGINE,
     'source = f"{order.sender}:{order.client}:{order.number}"', 'source = f"{order.sender}:{order.number}"'),
    ("Deduplication", "a repeat with another content passes", ENGINE,
     'if known["digest"] != digest:', "if False:"),
    ("Deduplication", "events are told apart by their content", ENGINE,
     "source = f\"warehouse:{event['event_id']}\"", 'source = f"warehouse:{digest}"'),
    ("Deduplication", "a second confirmation is posted", ENGINE,
     'if delivery["confirmation"] not in (None, message["id"]):', "if False:"),
    ("Deduplication", "the message ID changes with every attempt", ENGINE,
     'uuid.uuid5(NAMESPACE, message["source_key"])', "uuid.uuid4()"),
    ("Deduplication", "the digest ignores what is not read", XML,
     "if self.builder and text.strip():", "if self.builder and text.strip() and not self.skipping:"),
    ("Order", "an older message is sent after a newer one", ENGINE,
     'if order.order_key < delivery["newest_key"]:', "if False:"),
    ("Order", "what a dead worker left behind is sent after something newer", ENGINE,
     'if message["kind"] == "order" and (newer := self.newer(tx, message)):\n                    self.supersede',
     "if (newer := ''):\n                    self.supersede"),
    ("Order", "a dead letter comes back over a newer message", ENGINE,
     "AND state IN ('ready', 'parked', 'dead')\"", "AND state IN ('ready', 'parked')\""),
    ("Order", "order by number only, without the time", DOCUMENTS,
     'return f"{self.created}-{self.number}"', 'return self.number'),
    ("Order", "two workers in one lane", ENGINE,
     "AND o.state = 'working' AND o.lease_until > :now)", "AND 1 = 0)"),
    ("Order", "the revision never goes up", ENGINE,
     'revision = row["revision"] + 1', "revision = 1"),
    ("Retries", "no pause between attempts", ENGINE,
     'pause = self.settings.retry_base_seconds * 2 ** (message["attempts"] - 1)', "pause = 0.0"),
    ("Retries", "the pause does not grow", ENGINE,
     '* 2 ** (message["attempts"] - 1)', "* 1"),
    ("Retries", "the pause has no upper limit", ENGINE,
     "pause = max(min(pause, self.settings.retry_most_seconds), ", "pause = max(pause, "),
    ("Retries", "the receiver's own wish is ignored", ENGINE,
     "min(wait, self.settings.retry_most_seconds))", "0)"),
    ("Retries", "one attempt too many", ENGINE,
     'elif final or message["attempts"] >= self.settings.attempts:',
     'elif final or message["attempts"] > self.settings.attempts:'),
    ("Retries", "a refusal is repeated", ENGINE,
     'elif final or message["attempts"] >= self.settings.attempts:',
     'elif message["attempts"] >= self.settings.attempts:'),
    ("Retries", "a timeout is taken for a no", CLIENT,
     'f"No answer within {self.settings.timeout_seconds:g} seconds", unknown=True)', '"No answer in time")'),
    ("Retries", "an answer that is not JSON counts as delivered", CLIENT,
     "if not found:\n                return {}, Answer(False,",
     "if not found:\n                return {}, Answer(True,"),
    ("Retries", "a wrong token kills the message", CLIENT,
     "final=code not in (401, 403)", "final=True"),
    ("Retries", "a dead worker's message stays where it is", ENGINE,
     "OR (state = 'working' AND lease_until <= :now))", "OR 1 = 0)"),
    ("Retries", "a worker that lost its lease still writes", ENGINE,
     'if current["lease"] != message["lease"]:', "if False:"),
    ("Dead letters", "the ERP is not told", ENGINE,
     'self.report(tx, message, status, "E", reason)', "pass"),
    ("Dead letters", "a message that kills workers is tried for ever", ENGINE,
     'if message["attempts"] >= self.settings.attempts:\n                    self.bury',
     "if False:\n                    self.bury"),
    ("Replay", "anything can be replayed, finished messages too", ENGINE,
     'if message["state"] not in ("parked", "dead"):', "if False:"),
    ("Replay", "an old page can replay", ENGINE,
     'if message["changes"] != changes:', "if False:"),
    ("Replay", "the mapping is not looked at again", ENGINE,
     'rebuild = 0 if same or message["kind"] == "status" else 1', "rebuild = 0"),
    ("Replay", "a goods movement that may have arrived is written anew", ENGINE,
     'same = message["request"] and message["unknown"] and message["kind"] != "order"', "same = False"),
    ("Replay", "a changed order goes out under the old revision", ENGINE,
     "if not same:\n            row = tx.row(", "if not message['request']:\n            row = tx.row("),
    ("Replay", "nothing is written into the audit trail", ENGINE,
     'tx.audit(who, "replay", ', 'print(who, "replay", '),
    ("Reconciliation", "the second shipment is not noticed", RECONCILE,
     "if times_shipped > 1:", "if times_shipped > 2:"),
    ("Reconciliation", "the second posting is not noticed", RECONCILE,
     "if times_posted > 1:", "if times_posted > 2:"),
    ("Reconciliation", "a missing posting is not noticed", RECONCILE,
     "if times_shipped and not times_posted:", "if False:"),
    ("Reconciliation", "other quantities posted are not noticed", RECONCILE,
     "if times_shipped and shipped != posted:", "if False:"),
    ("Reconciliation", "other quantities ordered are not noticed", RECONCILE,
     "if wanted != ordered:", "if False:"),
    ("Reconciliation", "deliveries only the warehouse knows are left out", RECONCILE,
     "for reference in sorted(set(ours) | set(theirs)):", "for reference in sorted(set(ours)):"),
    ("Reconciliation", "the units are not converted", RECONCILE,
     'return Fraction(quantity) / factor_of(entry["factor"])', "return Fraction(quantity)"),
    ("Reconciliation", "a correction posted twice is not noticed", RECONCILE,
     "elif len(posted) > 1:", "elif False:"),
    ("Quantities", "rounding instead of asking", DOCUMENTS,
     "if thousandths.denominator != 1:", "thousandths = Fraction(round(thousandths))\n    if False:"),
    ("Quantities", "more shipped than ordered is posted", MAPPING,
     'if quantity > Fraction(wanted["quantity"]):', "if False:"),
    ("Quantities", "a line without a word counts as not there", MAPPING,
     'if silent := set(asked) - {line["line"] for line in lines}:', "if silent := set():"),
    ("Quantities", "a short shipment is not marked", MAPPING,
     'changed = Fraction(text) != Fraction(expected.get(number, "0"))', "changed = False"),
    ("Quantities", "the control total is not checked", MAPPING,
     "if len(body[\"lines\"]) != len(order.items) or before != after:", "if False:"),
    ("Parsers", "a document type declaration is let in", XML,
     "parser.StartDoctypeDeclHandler = self.doctype\n        parser.EntityDeclHandler = self.doctype",
     "parser.buffer_text = True"),
    ("Parsers", "an older version of a segment is skipped", FLAT,
     "self.refuse_other_versions(where, name)", "pass"),
    ("Parsers", "an item inside an unknown segment is skipped", XML,
     "if name in builder.kinds:\n                raise fail(", "if False:\n                raise fail("),
    ("Parsers", "long values are cut off", MODEL,
     "if len(text) > allowed:", "text = text[:allowed]\n        if False:"),
    ("Parsers", "segment numbers are believed", FLAT,
     "if not (number.isascii() and number.isdigit()):", "if False:"),
    ("Access", "a revoked token works", "idoc_bridge/access.py",
     "WHERE hash = ? AND revoked_at IS NULL", "WHERE hash = ?"),
    ("Access", "a viewer may replay", "idoc_bridge/access.py",
     '"viewer": frozenset({"look"})', '"viewer": frozenset({"look", "change"})'),
    ("Access", "an ERP may speak for another one", ENGINE,
     "if order.sender != partner:", "if False:"),
    ("Access", "no limit for the size", API,
     "if len(body) > most:", "if False:"),
    ("Access", "the audit trail can be changed", STORE,
     "BEFORE UPDATE ON audit", "BEFORE UPDATE OF id ON audit"),
]  # fmt: skip


def run(mutant: tuple[str, str, str, str, str] | None) -> tuple[bool, str]:
    """Whether the tests failed, and which one was the first."""
    with tempfile.TemporaryDirectory(prefix="ib-mutant-") as directory:
        home = Path(directory) / "repository"
        ignored = shutil.ignore_patterns(".git", ".venv", "ui", "var", "__pycache__", ".*_cache", ".hypothesis", "e2e")
        shutil.copytree(ROOT, home, ignore=ignored)
        if mutant:
            _, _, file, old, new = mutant
            source = (home / file).read_text(encoding="utf-8")
            if source.count(old) != 1:
                raise SystemExit(f"{file} has this {source.count(old)} times, not once: {old}")
            (home / file).write_text(source.replace(old, new), encoding="utf-8")
        command = [sys.executable, "-m", "pytest", "-x", "-q", "--no-header", "-p", "no:cacheprovider"]
        done = subprocess.run(command, cwd=home, capture_output=True, text=True, timeout=600)
        first = next((line for line in done.stdout.splitlines() if line.startswith(("FAILED", "ERROR"))), "")
        return done.returncode != 0, first.split(" - ")[0].replace("FAILED tests/", "")


def main() -> int:
    began = time.monotonic()
    broken, first = run(None)
    if broken:
        print(f"The tests fail without any mutant: {first}")
        return 1
    with ThreadPoolExecutor(max(2, (os.cpu_count() or 2) // 2)) as pool:
        results = list(zip(MUTANTS, pool.map(run, MUTANTS), strict=True))
    for (area, what, *_), (noticed, first) in results:
        print(f"{'noticed ' if noticed else 'SURVIVED'}  {area:15} {what:58} {first}")
    survived = sum(not noticed for _, (noticed, _) in results)
    print(f"\n{len(results) - survived} of {len(results)} noticed. {time.monotonic() - began:.0f} s.")
    return 1 if survived else 0


if __name__ == "__main__":
    sys.exit(main())
