"""Whether the two systems outside agree. Computed from their own records, with its own table of units.

This does not import the bridge and knows nothing of its database: a bridge that loses a shipment and is sure that it
did not would be found out here.
"""

from __future__ import annotations

from collections import Counter
from decimal import Decimal
from typing import Any

from mocks.erp import Erp
from mocks.warehouse import Warehouse

UNITS = {"PCE": ("EA", Decimal(1)), "KGM": ("G", Decimal(1000)), "MTR": ("CM", Decimal(100))}


def base(quantity: str, unit: str, erp_unit: str) -> Decimal | None:
    ours, factor = UNITS[erp_unit]
    return Decimal(quantity) / factor if unit == ours else None


def violations(erp: Erp, warehouse: Warehouse, finished: bool = True) -> list[str]:
    """Everything that is lost, doubled or wrong. `finished`: nothing is on its way, so nothing may be missing."""
    found: list[str] = []
    by_reference: dict[str, list[dict[str, Any]]] = {}
    for order in warehouse.orders:
        by_reference.setdefault(order["order"], []).append(order)
    for reference in by_reference:
        if reference.split("-", 1)[-1] not in erp.deliveries:
            found.append(f"{reference}: the ERP never had this delivery")
    for number, delivery in erp.deliveries.items():
        found += one_delivery(f"{delivery['sender']}-{number}", delivery, by_reference, finished)
    found += corrections(erp, warehouse, finished)
    for one in erp.incoming:
        if one["statuses"][-1]["status"] != "53":
            found.append(f"IDoc {one['docnum']} was not posted: {one['statuses'][-1]['text']}")
    if finished:
        found += [f"IDoc {one['docnum']} never left the ERP" for one in erp.outgoing if not one["sent"]]
        found += [f"{one['event']['event_id']} never left the warehouse" for one in warehouse.pending()]
    return found


def one_delivery(reference: str, delivery: dict[str, Any], orders: dict[str, list], finished: bool) -> list[str]:
    found = []
    here = orders.get(reference, [])
    shipments = [shipment for order in here for shipment in order["shipments"]]
    issues = delivery["goods_issues"]
    if len(here) > 1:
        found.append(f"{reference}: {len(here)} orders at the warehouse")
    if len(shipments) > 1:
        found.append(f"{reference}: shipped {len(shipments)} times")
    if len(issues) > 1:
        found.append(f"{reference}: goods issue posted {len(issues)} times")
    if finished and not here and not delivery["deleted"]:
        found.append(f"{reference}: never arrived at the warehouse")
    if finished and len(issues) != min(len(shipments), 1):
        found.append(f"{reference}: shipped {len(shipments)} times, posted {len(issues)} times")
    if here and finished and not shipments:
        order = here[0]
        if delivery["deleted"] != (order["status"] == "cancelled"):
            found.append(f"{reference}: deleted is {delivery['deleted']}, but the order is {order['status']}")
        if not delivery["deleted"]:
            wanted = {item["item"]: Decimal(item["quantity"]) for item in delivery["items"]}
            if quantities(order["lines"], delivery) != wanted:
                found.append(f"{reference}: the warehouse has other quantities than the ERP")
    if shipments and issues:
        posted = {line["item"]: Decimal(line["quantity"]) for line in issues[0]["lines"]}
        if quantities(shipments[0]["lines"], delivery) != posted:
            found.append(f"{reference}: posted with other quantities than shipped")
    return found


def quantities(lines: list[dict[str, Any]], delivery: dict[str, Any]) -> dict[str, Decimal | None]:
    units = {item["item"]: item["unit"] for item in delivery["items"]}
    return {line["line"]: base(line["quantity"], line["unit"], units.get(line["line"], "PCE")) for line in lines}


def corrections(erp: Erp, warehouse: Warehouse, finished: bool) -> list[str]:
    found = []
    times = Counter(posting["reference"] for posting in erp.goods_movements)
    for entry in warehouse.adjustments:
        number = entry["adjustment_id"]
        if times[number] > 1 or (finished and times[number] != 1):
            found.append(f"{number}: posted {times[number]} times")
        for posting in erp.goods_movements:
            if posting["reference"] == number:
                same = base(entry["quantity"], entry["unit"], posting["unit"]) == Decimal(posting["quantity"])
                if not same or posting["material"].lstrip("0") != entry["sku"].lstrip("0"):
                    found.append(f"{number}: posted as something else")
    unknown = set(times) - {entry["adjustment_id"] for entry in warehouse.adjustments}
    return found + [f"{number}: the warehouse never reported this correction" for number in sorted(unknown)]
