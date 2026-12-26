"""The bridge itself: take a message in, work on it, send it on, and what happens when that fails.

Four kinds of message run through one queue:

  order         a shipping order from the ERP, on its way to the warehouse
  confirmation  the warehouse has shipped, on its way to the ERP as a shipping confirmation
  movement      the warehouse corrects its stock, on its way to the ERP as a goods movement
  status        what became of an order, on its way to the ERP as a status record

Rules that hold for all of them:

  - A message is stored before its sender gets an answer. A repeat is recognised by sender and number.
  - What is sent on is fixed and stored before the first attempt, together with what identifies it for the receiver:
    delivery and revision for the warehouse, a message ID for the ERP. Every further attempt sends the same again.
  - Nothing is held in memory. A worker that dies leaves a lease behind; when that runs out, another one goes on.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import uuid
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from hashlib import sha256
from typing import Any

import httpx

from . import documents, idoc, mapping
from .client import Answer, Outside
from .documents import ShippingOrder
from .idoc import IdocError, flat, layout, xml
from .mapping import NeedsPerson
from .settings import Settings
from .store import OPEN, Reader, Row, Store, Transaction, as_json

log = logging.getLogger(__name__)

NAMESPACE = uuid.UUID("6f0e6c1c-6d0f-4c59-9c5e-0f5d3f1f9a11")


class Conflict(Exception):
    """The same number was used before for a message with another content."""


class NotNow(Exception):
    """What a person asked for does not fit the state the message is in."""


@dataclass(frozen=True)
class Receipt:
    message: int
    number: str
    repeat: bool


def reference(order: ShippingOrder) -> str:
    return f"{order.sender}-{order.delivery}"


class Engine:
    def __init__(
        self,
        settings: Settings,
        now: Callable[[], float] = time.time,
        transport: httpx.BaseTransport | None = None,
    ):
        self.settings = settings
        self.now = now
        self.store = Store(settings.database, now)
        self.outside = Outside(settings, transport)
        self.wake = threading.Event()
        with self.store.write("mapping loaded") as tx:
            mapping.load(settings.mapping_file, tx)

    def close(self) -> None:
        self.outside.close()
        self.store.close()

    # In: from the ERP ------------------------------------------------------------------------------------------------

    def accept_idocs(self, raw: bytes, sender: str, partner: str) -> list[Receipt]:
        """Stores all IDocs of a transmission, or none of them. `partner` is who the caller may speak for."""
        try:
            found = idoc.read(raw)
            orders = [documents.shipping_order(document, self.settings.partner) for document in found]
            for document, order in zip(found, orders, strict=True):
                if order.sender != partner:
                    reason = f"this token may send for {partner}, not for {order.sender}"
                    raise IdocError([idoc.Problem(document.where, f"{layout.CONTROL_NAME}/SNDPRN", reason)])
        except IdocError as error:
            self.refuse(raw, sender, error)
            raise
        with self.store.write("shipping order stored") as tx:
            transmission = tx.insert("transmissions", at=self.now(), sender=sender, format=idoc.kind_of(raw), raw=raw)
            receipts = [
                self.store_order(tx, transmission, document, order)
                for document, order in zip(found, orders, strict=True)
            ]
            if all(receipt.repeat for receipt in receipts):
                tx.run("DELETE FROM transmissions WHERE id = ?", transmission)
        self.wake.set()
        return receipts

    def store_order(self, tx: Transaction, transmission: int, found: idoc.Idoc, order: ShippingOrder) -> Receipt:
        source = f"{order.sender}:{order.client}:{order.number}"
        if (known := self.repeat(tx, source, found.digest, f"IDoc {order.number}")) is not None:
            return Receipt(known, order.number, True)
        ref = reference(order)
        tx.run(
            "INSERT OR IGNORE INTO deliveries (ref, sender, delivery) VALUES (?, ?, ?)",
            ref,
            order.sender,
            order.delivery,
        )
        delivery = tx.row("SELECT * FROM deliveries WHERE ref = ?", ref)
        assert delivery is not None
        number = self.insert(
            tx,
            kind="order",
            source_key=source,
            digest=found.digest,
            lane=f"order:{ref}",
            order_key=order.order_key,
            delivery=ref,
            number=order.number,
            transmission=transmission,
            content=as_json(asdict(order)),
        )
        tx.trace(number, "ERP", f"IDoc {order.number} received and stored ({FUNCTIONS[order.function]})")
        if found.ignored:
            tx.trace(number, "bridge", f"Not read, because it is outside the subset: {listed(found.ignored)}")
        if order.order_key < delivery["newest_key"]:
            tx.update_message(number, state="superseded", reason="A newer message about this delivery was here first")
            tx.trace(number, "bridge", "Not sent: a newer message about this delivery was here first")
            return Receipt(number, order.number, False)
        tx.run("UPDATE deliveries SET newest_key = ? WHERE ref = ?", order.order_key, ref)
        waiting = "SELECT id FROM messages WHERE lane = ? AND id <> ? AND state IN ('ready', 'parked', 'dead')"
        for older in tx.rows(waiting, f"order:{ref}", number):
            self.supersede(tx, older["id"], order.number)
        return Receipt(number, order.number, False)

    @staticmethod
    def supersede(tx: Transaction, number: int, by: str) -> None:
        tx.update_message(number, state="superseded", reason=f"Replaced by IDoc {by}", lease="", lease_until=0)
        tx.trace(number, "bridge", f"Not sent any more: IDoc {by} says how the delivery looks now")

    def repeat(self, tx: Transaction, source: str, digest: str, name: str) -> int | None:
        """The message that is already here under this key, or None."""
        known = tx.row("SELECT id, digest FROM messages WHERE source_key = ?", source)
        if known is None:
            return None
        if known["digest"] != digest:
            raise Conflict(f"{name} is already here with another content")
        tx.trace(known["id"], "bridge", f"{name} was sent again; the repeat was ignored")
        return int(known["id"])

    def insert(self, tx: Transaction, **values: Any) -> int:
        now = self.now()
        return tx.insert("messages", **{"state": "ready", "due_at": now, "created_at": now, "updated_at": now} | values)

    def refuse(self, raw: bytes, sender: str, error: IdocError) -> None:
        """Keeps what could not be read, once for each content, so that it can be looked at."""
        digest = sha256(raw).hexdigest()
        problems = as_json([problem.as_dict() for problem in error.problems])
        with self.store.write("refused input stored") as tx:
            tx.run(
                "INSERT INTO refused (digest, at, last_at, seen, sender, problems, raw) VALUES (?, ?, ?, 1, ?, ?, ?) "
                "ON CONFLICT (digest) DO UPDATE SET seen = seen + 1, last_at = excluded.last_at",
                *(digest, self.now(), self.now(), sender, problems, raw),
            )

    # In: from the warehouse ------------------------------------------------------------------------------------------

    def accept_event(self, event: dict[str, Any]) -> Receipt:
        """Stores something the warehouse reports. `event` has been checked by the interface."""
        name, content = f"Event {event['event_id']}", as_json(event)
        digest = sha256(content.encode()).hexdigest()
        source = f"warehouse:{event['event_id']}"
        with self.store.write("warehouse event stored") as tx:
            if (known := self.repeat(tx, source, digest, name)) is not None:
                return Receipt(known, event["event_id"], True)
            shipped = event["type"] == "shipment.confirmed"
            number = self.insert(
                tx,
                kind="confirmation" if shipped else "movement",
                source_key=source,
                digest=digest,
                lane=f"confirmation:{event['order']}" if shipped else source,
                delivery=event["order"] if shipped else "",
                content=content,
            )
            tx.trace(number, "warehouse", f"{name} received and stored")
        self.wake.set()
        return Receipt(number, event["event_id"], False)

    # Work ------------------------------------------------------------------------------------------------------------

    def step(self) -> bool:
        """Works on one message. False if there is nothing to do right now."""
        message = self.claim()
        if message is None:
            return False
        try:
            if message["rebuild"]:
                message = self.build(message)
            if message is not None:
                self.send(message)
        except Exception as error:
            # A bug or a full disk must not take the queue down with it: the message is tried again and ends up with
            # the dead letters, where somebody sees it.
            assert message is not None
            sent = not message["rebuild"]
            self.failed(message, f"Internal error: {type(error).__name__}: {error}", unknown=sent)
        return True

    def claim(self) -> Row | None:
        """The next message that is due and whose lane is free, under a lease. Takes over from dead workers."""
        query = """
          SELECT * FROM messages AS m
          WHERE ((state = 'ready' AND due_at <= :now) OR (state = 'working' AND lease_until <= :now))
            AND NOT EXISTS (SELECT 1 FROM messages AS o WHERE o.lane = m.lane AND o.id <> m.id
                            AND o.state = 'working' AND o.lease_until > :now)
            AND NOT (kind = 'status' AND EXISTS (SELECT 1 FROM messages AS o WHERE o.lane = m.lane AND o.id < m.id
                                                 AND o.state IN ('ready', 'working')))
          ORDER BY due_at, id LIMIT 1"""
        with self.store.read() as db:  # most of the time there is nothing, and then nobody has to be locked out
            if not db.rows(query.replace(":now", "?1"), self.now()):
                return None
        with self.store.write("message claimed") as tx:
            while (message := tx.row(query.replace(":now", "?1"), self.now())) is not None:
                number, again = message["id"], message["state"] == "working"
                if again:
                    tx.trace(number, "bridge", "The worker stopped in the middle; another one takes over")
                if message["kind"] == "order" and (newer := self.newer(tx, message)):
                    self.supersede(tx, number, newer)
                    continue
                if message["attempts"] >= self.settings.attempts:
                    self.bury(tx, message, "Every worker that tried this message stopped in the middle")
                    continue
                lease = uuid.uuid4().hex
                until = self.now() + self.settings.lease_seconds
                attempts = message["attempts"] + 1
                tx.update_message(number, state="working", lease=lease, lease_until=until, attempts=attempts)
                return tx.message(number)
        return None

    @staticmethod
    def newer(db: Reader, message: Row) -> str:
        """The number of a newer IDoc about the same delivery, or nothing."""
        found = db.row(
            "SELECT m.number FROM messages AS m JOIN deliveries AS d ON d.newest_key = m.order_key "
            "WHERE m.lane = ? AND d.ref = ? AND m.order_key > ?",
            *(message["lane"], message["delivery"], message["order_key"]),
        )
        return str(found["number"]) if found else ""

    def holds(self, db: Reader, message: Row) -> bool:
        """Whether the lease is still ours. A worker that was frozen for too long finds out here."""
        return db.row("SELECT 1 FROM messages WHERE id = ? AND lease = ?", message["id"], message["lease"]) is not None

    def build(self, message: Row) -> Row | None:
        """Works out what is sent on and stores it. None if the message has to wait for a person."""
        with self.store.write(f"{message['kind']} translated") as tx:
            if not self.holds(tx, message):
                return None
            try:
                if message["kind"] == "order":
                    self.build_order(tx, message)
                elif message["kind"] == "confirmation":
                    self.build_confirmation(tx, message)
                elif message["kind"] == "movement":
                    self.build_movement(tx, message)
            except NeedsPerson as reason:
                tx.update_message(message["id"], state="parked", reason=str(reason), lease="", lease_until=0)
                order = message["kind"] == "order"
                tx.trace(message["id"], "bridge", f"Waits for a person: {reason}", "05" if order else "")
                if order:
                    self.report(tx, message, "05", "E", str(reason))
                return None
            return tx.message(message["id"])

    def build_order(self, tx: Transaction, message: Row) -> None:
        translated = mapping.to_warehouse(tx, ShippingOrder(**order_fields(json.loads(message["content"]))))
        body, revision = translated.body, message["revision"]
        same = message["request"] and json.loads(message["request"]) == {**body, "revision": revision}
        if not same:
            row = tx.row("SELECT revision FROM deliveries WHERE ref = ?", message["delivery"])
            assert row is not None
            revision = row["revision"] + 1
            tx.run("UPDATE deliveries SET revision = ? WHERE ref = ?", revision, message["delivery"])
        request, basis = as_json({**body, "revision": revision}), as_json(translated.basis)
        tx.update_message(message["id"], request=request, basis=basis, revision=revision, rebuild=0)
        said = "unchanged since the last attempt" if same else f"revision {revision} for the warehouse"
        tx.trace(message["id"], "bridge", f"Translated: {said}", "06")

    def build_confirmation(self, tx: Transaction, message: Row) -> None:
        event = json.loads(message["content"])
        ref = event["order"]
        order = tx.row(
            "SELECT * FROM messages WHERE kind = 'order' AND delivery = ? AND revision = ? AND request <> ''",
            *(ref, event["revision"]),
        )
        if order is None:
            raise NeedsPerson(
                f"The warehouse shipped revision {event['revision']} of {ref}, which was never sent to it"
            )
        delivery = tx.row("SELECT * FROM deliveries WHERE ref = ?", ref)
        assert delivery is not None
        if delivery["confirmation"] not in (None, message["id"]):
            raise NeedsPerson(f"{ref} was already confirmed with another event; goods must not be issued twice")
        content = json.loads(order["content"])
        request, basis = json.loads(order["request"]), json.loads(order["basis"])
        newest = tx.row(
            "SELECT content FROM messages WHERE kind = 'order' AND delivery = ? AND order_key = ?",
            *(ref, delivery["newest_key"]),
        )
        assert newest is not None
        expected = {item["number"]: item["sales_quantity"] for item in json.loads(newest["content"])["items"]}
        lines = mapping.to_erp(content, request, basis, event["lines"], expected)
        tx.run("UPDATE deliveries SET confirmation = ? WHERE ref = ?", message["id"], ref)
        self.proven(tx, order)
        shipped_at = datetime.fromisoformat(event["occurred_at"])
        control = self.control(tx, message, layout.SHIPPING_CONFIRMATION, content["client"], content["sender"])
        document = documents.shipping_confirmation(control, content["delivery"], shipped_at, lines)
        self.store_idoc(tx, message, document, "shipping confirmation")

    def build_movement(self, tx: Transaction, message: Row) -> None:
        event = json.loads(message["content"])
        movement = mapping.to_movement(tx, event)
        client, partner = self.settings.erp_client, self.settings.erp_partner
        control = self.control(tx, message, layout.GOODS_MOVEMENT_POSTING, client, partner)
        posted_at = datetime.fromisoformat(event["occurred_at"])
        document = documents.goods_movement(control, posted_at, event["adjustment_id"], movement)
        self.store_idoc(tx, message, document, "goods movement")

    def control(
        self, tx: Transaction, message: Row, kind: tuple[str, str, str], client: str, partner: str
    ) -> dict[str, str]:
        number = message["number"] or f"{tx.next_number('idoc'):016}"
        at = datetime.fromtimestamp(self.now(), UTC)
        return documents.control_record(kind, number, at, client, self.settings.partner, partner)

    def store_idoc(self, tx: Transaction, message: Row, document: idoc.Idoc, name: str) -> None:
        request = xml.write([document]).decode()
        idoc.read(request.encode())  # what this bridge writes, it must also be able to read
        tx.update_message(message["id"], request=request, number=document.number, rebuild=0)
        tx.trace(message["id"], "bridge", f"Written as IDoc {document.number}, {name}")

    def proven(self, tx: Transaction, order: Row) -> None:
        """The warehouse shipped an order it never acknowledged: the request did arrive, only its answer was lost."""
        if order["state"] in ("ready", "parked", "dead"):
            tx.update_message(order["id"], state="done", reason="", unknown=0)
            tx.trace(order["id"], "warehouse", "The order was shipped, so it had arrived. Nothing more to send", "12")
            self.report(tx, order, "12", "S", "Order at the warehouse, proven by its shipment")

    # Out -------------------------------------------------------------------------------------------------------------

    def send(self, message: Row) -> None:
        kind = message["kind"]
        if kind == "order":
            answer = self.outside.order(message["delivery"], json.loads(message["request"]))
        elif kind == "status":
            answer = self.outside.status(self.message_id(message), message["request"])
        else:
            answer = self.outside.idoc(kind, self.message_id(message), message["request"])
        if answer.ok:
            self.arrived(message, answer)
        else:
            self.failed(message, answer.text, answer.unknown, answer.final, answer.wait)

    @staticmethod
    def message_id(message: Row) -> str:
        """What the ERP recognises a repeat by. It follows from the message, so every attempt has the same one."""
        return str(uuid.uuid5(NAMESPACE, message["source_key"]))

    def arrived(self, message: Row, answer: Answer) -> None:
        with self.store.write(f"{message['kind']} answered") as tx:
            if not self.holds(tx, message):
                return
            tx.update_message(
                message["id"], state="done", reason="", unknown=0, answer=answer.text, lease="", lease_until=0
            )
            order = message["kind"] == "order"
            tx.trace(message["id"], "warehouse" if order else "ERP", answer.text, "12" if order else "")
            if order:
                self.report(tx, message, "12", "S", "Order accepted by the warehouse")

    def failed(self, message: Row, reason: str, unknown: bool, final: bool = False, wait: float = 0) -> None:
        with self.store.write(f"{message['kind']} failed") as tx:
            current = tx.message(message["id"])
            assert current is not None
            if current["lease"] != message["lease"]:
                return
            # A refusal answers for the attempts before it as well: had one of them been carried out, this one
            # would have been recognised as its repeat.
            unknown = not final and bool(unknown or current["unknown"])
            tx.update_message(message["id"], unknown=int(unknown), lease="", lease_until=0)
            if message["kind"] == "order" and (newer := self.newer(tx, message)):
                tx.trace(message["id"], "bridge", f"Attempt {message['attempts']} failed: {reason}")
                self.supersede(tx, message["id"], newer)
            elif final or message["attempts"] >= self.settings.attempts:
                self.bury(tx, message, reason, refused=final)
            else:
                pause = self.settings.retry_base_seconds * 2 ** (message["attempts"] - 1)
                pause = max(min(pause, self.settings.retry_most_seconds), min(wait, self.settings.retry_most_seconds))
                tx.update_message(message["id"], state="ready", reason=reason, due_at=self.now() + pause)
                again = f"Next one in {pause:.1f} seconds" if pause < 60 else f"Next one in {pause / 60:.0f} minutes"
                tx.trace(message["id"], "bridge", f"Attempt {message['attempts']} failed: {reason}. {again}")

    def bury(self, tx: Transaction, message: Row, reason: str, refused: bool = False) -> None:
        """To the dead letters. A refusal is final at once; anything else gets here when the attempts are used up."""
        tx.update_message(message["id"], state="dead", reason=reason, lease="", lease_until=0)
        order = message["kind"] == "order"
        status = "17" if refused else "11"
        said = "Refused" if refused else f"Given up after {message['attempts']} attempts"
        tx.trace(message["id"], "bridge", f"{said}: {reason}", status if order else "")
        if order:
            self.report(tx, message, status, "E", reason)

    def report(self, tx: Transaction, order: Row, status: str, kind: str, text: str) -> None:
        """Puts a status record for the ERP into the queue, in the same transaction as what it reports."""
        client = json.loads(order["content"])["client"]
        count = tx.row("SELECT count(*) AS n FROM messages WHERE lane = ?", f"status:{order['id']}")
        assert count is not None
        at = datetime.fromtimestamp(self.now(), UTC)
        number = self.insert(
            tx,
            kind="status",
            source_key=f"status:{order['source_key']}:{count['n'] + 1}",
            digest="",
            lane=f"status:{order['id']}",
            delivery=order["delivery"],
            number=order["number"],
            content=as_json({"order": order["id"], "status": status}),
            request=flat.write_status(client, order["number"], at, status, kind, text),
            rebuild=0,
        )
        tx.trace(number, "bridge", f"Status {status} for IDoc {order['number']}: {layout.STATUS_TEXT[status]}")

    # What people do --------------------------------------------------------------------------------------------------

    def replay(self, number: int, changes: int, who: str, reason: str) -> None:
        """Tries a parked or dead message again, with the mapping as it is now."""
        with self.store.write("message replayed") as tx:
            message = self.for_person(tx, number, changes)
            # The ERP keeps what it got under a message ID, so as long as it may have got it, it must get the
            # same again. An order can always be worked out anew: if that changes it, it goes out as a new revision.
            same = message["request"] and message["unknown"] and message["kind"] != "order"
            rebuild = 0 if same or message["kind"] == "status" else 1
            tx.update_message(number, state="ready", reason="", attempts=0, due_at=self.now(), rebuild=rebuild)
            tx.trace(number, who, f"Sent again by hand: {reason}")
            tx.audit(who, "replay", f"message {number}", {"state": message["state"]}, {"state": "ready"}, reason)
        self.wake.set()

    def close_message(self, number: int, changes: int, who: str, reason: str) -> None:
        """Takes a parked or dead message out of the list for good, because it was settled in another way."""
        with self.store.write("message closed") as tx:
            message = self.for_person(tx, number, changes)
            tx.update_message(number, state="closed", reason=reason)
            tx.run("UPDATE deliveries SET confirmation = NULL WHERE confirmation = ?", number)
            tx.trace(number, who, f"Closed by hand: {reason}")
            tx.audit(who, "close", f"message {number}", {"state": message["state"]}, {"state": "closed"}, reason)

    @staticmethod
    def for_person(tx: Transaction, number: int, changes: int) -> Row:
        message = tx.message(number)
        if message is None:
            raise KeyError(number)
        if message["state"] not in ("parked", "dead"):
            raise NotNow(f"This message is {STATES[message['state']]}; only one that waits for a person can be changed")
        if message["changes"] != changes:
            raise NotNow("This message has changed since you opened it")
        return message

    def set_mapping(
        self, kind: str, source: str, target: dict[str, Any] | None, version: int, who: str, reason: str
    ) -> None:
        """Adds, changes or (with None) deletes an entry. `version` is the one the person saw, 0 for a new entry."""
        clean = None if target is None else mapping.check(kind, source, target)
        with self.store.write("mapping changed") as tx:
            known = tx.row("SELECT target, version FROM mappings WHERE kind = ? AND source = ?", kind, source)
            if (known["version"] if known else 0) != version:
                raise NotNow("This mapping has changed since you opened it")
            if known is None and clean is None:
                raise KeyError(source)
            if clean is None:
                tx.run("DELETE FROM mappings WHERE kind = ? AND source = ?", kind, source)
            else:
                tx.run(
                    "INSERT INTO mappings VALUES (?, ?, ?, ?) ON CONFLICT (kind, source) "
                    "DO UPDATE SET target = excluded.target, version = excluded.version",
                    *(kind, source, as_json(clean), version + 1),
                )
            before = json.loads(known["target"]) if known else None
            tx.audit(
                who, "delete mapping" if clean is None else "set mapping", f"{kind} {source}", before, clean, reason
            )

    # Workers ---------------------------------------------------------------------------------------------------------

    def drain(self, limit: int = 100_000) -> int:
        """Works until nothing is due. For tests and tools."""
        done = 0
        while done < limit and self.step():
            done += 1
        return done

    def work(self, stop: threading.Event) -> None:
        """One worker. Any number of them can run, also from several processes on one database."""
        while not stop.is_set():
            try:
                busy = self.step()
            except Exception:  # the database was not available; the message is still where it was
                log.exception("A worker could not go on")
                busy = False
            if not busy:
                self.wake.wait(0.2)
                self.wake.clear()

    def idle(self) -> bool:
        """Whether everything has reached an end that no worker can change."""
        with self.store.read() as db:
            return db.row("SELECT 1 FROM messages WHERE state IN ('ready', 'working') LIMIT 1") is None


FUNCTIONS = {layout.ORIGINAL: "new delivery", layout.CHANGE: "changed delivery", layout.DELETE: "deleted delivery"}
STATES = {
    "ready": "in the queue",
    "working": "being worked on",
    "done": "done",
    "parked": "waiting for a person",
    "dead": "a dead letter",
    "superseded": "replaced by a newer one",
    "closed": "closed",
}
assert set(OPEN) < set(STATES)


def listed(names: Counter[str], most: int = 12) -> str:
    shown = [f"{name} ×{count}" if count > 1 else name for name, count in sorted(names.items())]
    return ", ".join(shown[:most]) + (f" and {len(shown) - most} more" if len(shown) > most else "")


def order_fields(content: dict[str, Any]) -> dict[str, Any]:
    return {**content, "items": [documents.Item(**item) for item in content["items"]]}
