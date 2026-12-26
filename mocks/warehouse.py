"""A stand-in for the warehouse system, with the REST interface the bridge expects.

What the bridge relies on is in `put_order`: an order is addressed by the ERP's reference, and there is one per
reference. The same revision again changes nothing, an older one is refused, a newer one replaces the order as long as
it has not been shipped. `one_order_per_reference = False` turns this into a warehouse that starts a new order with
every request, which is how the crash test shows what the guarantee rests on.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from typing import Any
from urllib.parse import unquote

from .common import Mock, Reply

LINE = {"line", "site", "sku", "description", "batch", "quantity", "unit"}


class Warehouse(Mock):
    def __init__(self, token: str, start: datetime | None = None, **settings: Any):
        super().__init__(token, **settings)
        self.clock = start or datetime.now(UTC)
        self.numbers = 50_000
        self.orders: list[dict[str, Any]] = []
        self.adjustments: list[dict[str, Any]] = []
        self.events: list[dict[str, Any]] = []  # on their way to the bridge
        self.blocked: set[str] = set()  # articles it does not know
        self.one_order_per_reference = True

    def answer(self, method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        if method == "PUT" and (match := re.fullmatch(r"/v1/orders/([^/]+)", path)):
            return self.put_order(unquote(match[1]), json.loads(body))
        if method == "GET" and path == "/v1/orders":
            keep = ("order", "warehouse_order", "revision", "status", "lines", "shipments")
            return Reply(200, [{name: order[name] for name in keep} for order in self.orders])
        if method == "GET" and path == "/v1/adjustments":
            return Reply(200, self.adjustments)
        return Reply(404, {"error": f"{method} {path} does not exist"})

    def find(self, reference: str) -> dict[str, Any] | None:
        return next((order for order in reversed(self.orders) if order["order"] == reference), None)

    def put_order(self, reference: str, request: dict[str, Any]) -> Reply:
        if problem := self.problem(request):
            return Reply(422, {"error": problem})
        known = self.find(reference) if self.one_order_per_reference else None
        if known is None:
            self.numbers += 1
            known = {"order": reference, "warehouse_order": f"WO-{self.numbers}", "shipments": [], "repeats": 0}
            self.orders.append(known)
        elif request["revision"] < known["revision"]:
            return Reply(409, {"error": f"Revision {known['revision']} is already here"})
        elif request["revision"] == known["revision"]:
            if request != known["request"]:
                return Reply(409, {"error": f"Revision {known['revision']} is already here with another content"})
            known["repeats"] += 1
        elif known["shipments"]:
            return Reply(409, {"error": "The order has already been shipped"})
        known |= {
            "revision": request["revision"],
            "status": "shipped" if known["shipments"] else request["status"],
            "lines": [
                {"line": line["line"], "sku": line["sku"], "quantity": line["quantity"], "unit": line["unit"]}
                for line in request["lines"]
            ],
            "request": request,
        }
        answer = {"order": reference, "revision": known["revision"], "warehouse_order": known["warehouse_order"]}
        return Reply(200, {**answer, "status": known["status"]})

    def problem(self, request: dict[str, Any]) -> str:
        if type(request.get("revision")) is not int or request["revision"] < 1:
            return "revision must be a number from 1"
        if request.get("status") == "cancelled":
            return "" if request.get("lines") == [] else "a cancelled order has no lines"
        if request.get("status") != "open" or not request.get("lines") or not request.get("warehouse"):
            return "an open order needs a warehouse and lines"
        for line in request["lines"]:
            if set(line) != LINE or not isinstance(line["quantity"], str) or Fraction(line["quantity"]) <= 0:
                return "a line is not complete"
            if line["sku"] in self.blocked:
                return f"Article {line['sku']} is not known in this warehouse"
        return ""

    # What happens on the floor ---------------------------------------------------------------------------------------

    def event(self, **content: Any) -> dict[str, Any]:
        self.clock += timedelta(minutes=1)
        event = {"event_id": f"evt-{len(self.events) + 1:05}", "occurred_at": self.clock.isoformat(timespec="seconds")}
        event |= content
        self.events.append({"event": event, "delivered": False, "tries": 0})
        return event

    def ship(self, reference: str, less: dict[str, str] | None = None) -> None:
        """Ships every order under this reference, and reports it. `less`: quantities that were short, per line."""
        with self.lock:
            for order in self.orders:
                if order["order"] != reference or order["shipments"] or order["status"] != "open":
                    continue
                self.numbers += 1
                lines = [
                    {
                        "line": line["line"],
                        "sku": line["sku"],
                        "batch": line["batch"],
                        "quantity": (less or {}).get(line["line"], line["quantity"]),
                        "unit": line["unit"],
                    }
                    for line in order["request"]["lines"]
                ]
                shipment = {"shipment_id": f"SH-{self.numbers}", "lines": lines}
                order["shipments"].append(shipment)
                order["status"] = "shipped"
                self.event(type="shipment.confirmed", order=reference, revision=order["revision"], **shipment)

    def adjust(self, sku: str, quantity: str, unit: str, reason: str, site: str = "HAM") -> str:
        """Finds stock damaged, for example, and reports it."""
        with self.lock:
            number = f"ADJ-{len(self.adjustments) + 1:04}"
            entry = {"adjustment_id": number, "site": site, "sku": sku, "quantity": quantity, "unit": unit}
            self.adjustments.append({**entry, "reason": reason})
            self.event(type="stock.adjusted", **entry, reason=reason)
            return number

    def pending(self) -> list[dict[str, Any]]:
        with self.lock:
            return [one for one in self.events if not one["delivered"]]

    def handed_over(self, event_id: str, ok: bool) -> None:
        with self.lock:
            for one in self.events:
                if one["event"]["event_id"] == event_id:
                    one["tries"] += 1
                    one["delivered"] = one["delivered"] or ok
