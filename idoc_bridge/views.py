"""What the monitor shows, put together from the database. Everything is plain data; the page does the escaping."""

from __future__ import annotations

import json
from typing import Any

from . import reconcile
from .engine import FUNCTIONS, Engine
from .idoc import layout
from .store import Reader, Row

LATEST = 500
LABELS = {
    "ready": "In the queue",
    "working": "Being worked on",
    "done": "Done",
    "parked": "Waiting for a person",
    "dead": "Dead letter",
    "superseded": "Replaced by a newer message",
    "closed": "Closed",
}


def overview(db: Reader) -> dict[str, Any]:
    """One line for every delivery and every stock correction: how far it is, and what holds it up."""
    messages: dict[str, list[Row]] = {}
    columns = (
        "id, kind, lane, delivery, number, state, reason, revision, request <> '' AS built, attempts, due_at, content"
    )
    for row in db.rows(
        f"SELECT {columns}, updated_at FROM messages WHERE kind <> 'status' ORDER BY id DESC LIMIT ?", LATEST * 4
    ):
        messages.setdefault(row["delivery"] or row["lane"], []).insert(0, row)
    lines = []
    for reference, group in messages.items():
        orders = [row for row in group if row["kind"] == "order"]
        others = [row for row in group if row["kind"] != "order"]
        lines.append(delivery_line(reference, orders, others) if orders else other_line(group[-1]))
    lines.sort(key=lambda line: (-line["updated_at"], line["reference"]))
    counts = {state: 0 for state in ("attention", "moving", "done")}
    for line in lines:
        counts[line["group"]] += 1
    undelivered = db.row(
        "SELECT count(*) AS n, min(id) AS first FROM messages WHERE kind = 'status' AND state = 'dead'"
    )
    refused_count = db.row("SELECT count(*) AS n FROM refused")
    assert undelivered is not None and refused_count is not None
    return {
        "lines": lines[:LATEST],
        "counts": counts,
        "status_undelivered": undelivered,
        "refused": refused_count["n"],
    }


def delivery_line(reference: str, orders: list[Row], others: list[Row]) -> dict[str, Any]:
    order = next((row for row in reversed(orders) if row["state"] != "superseded"), orders[-1])
    content = json.loads(order["content"])
    confirmations = [row for row in others if row["state"] != "closed"]
    confirmation = next(
        (row for row in confirmations if row["state"] == "done"), confirmations[-1] if confirmations else None
    )
    waiting = [row for row in [order, *others] if row["state"] in ("parked", "dead")]
    active = [row for row in [order, *others] if row["state"] in ("ready", "working")]
    cancelled = content["function"] == "DEL"

    at_warehouse = {"done": "done", "ready": "moving", "working": "moving"}.get(order["state"], "stuck")
    translated = "done" if order["built"] else at_warehouse
    stops = [
        stop("ERP", "done", f"IDoc {order['number'].lstrip('0')}"),
        stop("Translated", translated, "" if translated == "done" else order["reason"]),
        stop(
            "Cancelled" if cancelled else "At warehouse",
            at_warehouse if order["built"] else "ahead",
            order["reason"] if order["built"] else "",
        ),
    ]
    if not cancelled or confirmation:
        stops.append(stop("Shipped", "done" if confirmation else "ahead", ""))
        posted = (
            {"done": "done", "ready": "moving", "working": "moving"}.get(confirmation["state"], "stuck")
            if confirmation
            else "ahead"
        )
        stops.append(stop("Back in ERP", posted, confirmation["reason"] if confirmation else ""))
    group = "attention" if waiting else "moving" if active or not (confirmation or cancelled) else "done"
    newest = waiting[0] if waiting else active[0] if active else confirmation or order
    return {
        "reference": reference,
        "title": content["delivery"],
        "about": ", ".join(
            part for part in (content["ship_to"].get("name", ""), content["ship_to"].get("city", "")) if part
        ),
        "items": len(content["items"]),
        "function": FUNCTIONS[content["function"]],
        "stops": stops,
        "group": group,
        "says": says(newest, bool(waiting), bool(active), bool(confirmation), cancelled),
        "message": newest["id"],
        "updated_at": max(row["updated_at"] for row in [*orders, *others]),
    }


def says(row: Row, waiting: bool, active: bool, confirmed: bool, cancelled: bool) -> str:
    if waiting:
        return str(row["reason"])
    if active:
        return f"Trying again: {row['reason']}" if row["reason"] else "On its way"
    if confirmed:
        return "Shipped and reported to the ERP"
    return "Cancelled at the warehouse" if cancelled else "At the warehouse, not shipped yet"


def other_line(row: Row) -> dict[str, Any]:
    """A stock correction, or a confirmation for a delivery nobody has ordered."""
    content = json.loads(row["content"])
    state = {"done": "done", "closed": "done", "ready": "moving", "working": "moving"}.get(row["state"], "stuck")
    correction = row["kind"] == "movement"
    return {
        "reference": row["delivery"] or row["lane"],
        "title": content["adjustment_id"] if correction else content["order"],
        "about": f"{content['quantity']} {content['unit']} of {content['sku']}, {content['reason']}"
        if correction
        else "",
        "items": 1,
        "function": "stock correction" if correction else "unknown delivery",
        "stops": [
            stop("Warehouse", "done", ""),
            stop("Translated", "done" if row["built"] else state, ""),
            stop("In ERP", state if row["built"] else "ahead", ""),
        ],
        "group": {"done": "done", "moving": "moving", "stuck": "attention"}[state],
        "says": row["reason"] or ("Posted in the ERP" if state == "done" else "On its way"),
        "message": row["id"],
        "updated_at": row["updated_at"],
    }


def stop(name: str, state: str, note: str) -> dict[str, str]:
    """One station. state: done, moving, stuck or ahead."""
    return {"name": name, "state": state, "note": note}


def message(db: Reader, number: int) -> dict[str, Any] | None:
    row = db.message(number)
    if row is None:
        return None
    raw = db.row("SELECT raw, format, at FROM transmissions WHERE id = ?", row["transmission"])
    related = db.rows(
        "SELECT id, kind, number, state, revision, updated_at FROM messages "
        "WHERE delivery = ? AND delivery <> '' AND kind <> 'status' ORDER BY id",
        row["delivery"],
    )
    statuses = db.rows(
        "SELECT content, state FROM messages WHERE kind = 'status' AND lane = ? ORDER BY id", f"status:{number}"
    )
    source = raw["raw"].decode("utf-8", "replace") if raw else pretty(row["content"])
    return {
        "id": row["id"],
        "kind": row["kind"],
        "number": row["number"],
        "delivery": row["delivery"],
        "revision": row["revision"],
        "state": row["state"],
        "state_text": LABELS[row["state"]],
        "reason": row["reason"],
        "attempts": row["attempts"],
        "unknown": bool(row["unknown"]),
        "due_at": row["due_at"],
        "changes": row["changes"],
        "created_at": row["created_at"],
        "source": source,
        "source_format": raw["format"] if raw else "json",
        "request": pretty(row["request"]),
        "trace": [
            {**one, "status_text": layout.STATUS_TEXT.get(one["status"], "")}
            for one in db.rows("SELECT at, actor, status, text FROM trace WHERE message = ? ORDER BY id", number)
        ],
        "statuses": [{"status": json.loads(one["content"])["status"], "state": one["state"]} for one in statuses],
        "related": [{**one, "state_text": LABELS[one["state"]]} for one in related],
    }


def pretty(text: str) -> str:
    try:
        return json.dumps(json.loads(text), indent=2, ensure_ascii=False)
    except ValueError:
        return text


def mappings(db: Reader) -> list[dict[str, Any]]:
    rows = db.rows("SELECT * FROM mappings ORDER BY kind, source")
    return [{**row, "target": json.loads(row["target"])} for row in rows]


def refused(db: Reader) -> list[dict[str, Any]]:
    rows = db.rows("SELECT id, at, last_at, seen, sender, problems, raw FROM refused ORDER BY last_at DESC LIMIT 200")
    return [
        {**row, "problems": json.loads(row["problems"]), "raw": row["raw"][:20_000].decode("utf-8", "replace")}
        for row in rows
    ]


def reconciliation(engine: Engine) -> dict[str, Any]:
    """Asks both systems for their lists and compares them."""
    erp = engine.outside.fetch("erp", "/extract/deliveries")
    postings = engine.outside.fetch("erp", "/extract/goods-movements")
    orders = engine.outside.fetch("warehouse", "/v1/orders")
    corrections = engine.outside.fetch("warehouse", "/v1/adjustments")
    with engine.store.read() as db:
        units = {
            row["source"]: json.loads(row["target"]) for row in db.rows("SELECT * FROM mappings WHERE kind = 'unit'")
        }
        moving: set[str] = set()
        waiting: dict[str, list[int]] = {}
        for row in db.rows(
            "SELECT id, kind, delivery, state, content FROM messages "
            "WHERE kind <> 'status' AND state IN ('ready', 'working', 'parked', 'dead')"
        ):
            key = row["delivery"] or json.loads(row["content"])["adjustment_id"]
            if row["state"] in ("ready", "working"):
                moving.add(key)
            else:
                waiting.setdefault(key, []).append(row["id"])
        at = db.now()
    lines = reconcile.compare(erp, orders, units, moving, waiting)
    lines += reconcile.compare_corrections(corrections, postings, units, moving, waiting)
    return {
        "at": at,
        "lines": [line.as_dict() for line in lines],
        "differences": sum(not line.fine for line in lines),
    }
