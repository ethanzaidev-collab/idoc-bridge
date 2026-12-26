"""Three sides, line by line: what the ERP wanted shipped, what the warehouse shipped, what the ERP has posted.

The comparison takes what the two systems say about themselves. What the bridge believes to have sent is not used as a
number anywhere; it only says whether something is still on its way and which message to look at.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import asdict, dataclass, field
from fractions import Fraction
from typing import Any

from .documents import NotExact, exact
from .mapping import factor_of, sku_of

# Verdict: (everything is in order, what it means)
VERDICTS = {
    "complete": (True, "Shipped as ordered and posted"),
    "short": (True, "Less shipped than ordered, and posted that way"),
    "open": (True, "At the warehouse, not shipped yet"),
    "deleted": (True, "Deleted in the ERP, not shipped"),
    "not_at_warehouse": (False, "The warehouse does not have it"),
    "unknown_to_erp": (False, "The ERP does not know it"),
    "ordered_differs": (False, "The warehouse has another quantity than the ERP"),
    "changed_too_late": (False, "Changed in the ERP after it was shipped"),
    "shipped_twice": (False, "Shipped more than once"),
    "shipped_too_much": (False, "More shipped than ordered"),
    "deleted_but_open": (False, "Deleted in the ERP, still open at the warehouse"),
    "deleted_but_shipped": (False, "Deleted in the ERP, but shipped"),
    "not_posted": (False, "Shipped, but not posted in the ERP"),
    "posted_twice": (False, "Posted more than once in the ERP"),
    "posted_not_shipped": (False, "Posted in the ERP, but not shipped"),
    "posted_differs": (False, "Posted with another quantity than shipped"),
    "not_comparable": (False, "The units cannot be compared"),
}

CORRECTIONS = {
    "complete": "Corrected at the warehouse and posted in the ERP",
    "not_posted": "Corrected at the warehouse, but not posted in the ERP",
    "posted_twice": "Posted more than once in the ERP",
    "posted_not_shipped": "Posted in the ERP, but the warehouse knows nothing of it",
    "posted_differs": "Posted with another quantity than corrected",
    "not_comparable": "The units cannot be compared",
}


@dataclass
class Line:
    kind: str  # delivery or correction
    reference: str
    item: str
    material: str
    unit: str
    wanted: str = ""
    ordered: str = ""
    shipped: str = ""
    posted: str = ""
    verdict: str = ""
    fine: bool = False
    meaning: str = ""
    moving: bool = False  # the bridge still has work to do on it, so a difference may go away by itself
    messages: list[int] = field(default_factory=list)  # those that wait for a person

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class Units:
    """Turns quantities in the warehouse's units back into the ERP's, with the mapping as it is now."""

    def __init__(self, mapping: dict[str, dict[str, str]]):
        self.mapping = mapping

    def base(self, quantity: str, unit: str, erp_unit: str) -> Fraction:
        entry = self.mapping.get(erp_unit)
        if entry is None or entry["unit"] != unit:
            raise LookupError(f"{unit} is not the unit for {erp_unit}")
        return Fraction(quantity) / factor_of(entry["factor"])

    def erp_unit(self, unit: str) -> str:
        found = [source for source, entry in self.mapping.items() if entry["unit"] == unit]
        return found[0] if len(found) == 1 else ""


def shown(quantity: Fraction) -> str:
    try:
        return exact(quantity)
    except NotExact:
        return f"{quantity.numerator}/{quantity.denominator}"


def compare(
    erp: list[dict[str, Any]],
    warehouse: list[dict[str, Any]],
    units: dict[str, dict[str, str]],
    moving: set[str],
    waiting: dict[str, list[int]],
) -> list[Line]:
    """One line for every delivery item that at least one side knows."""
    known = Units(units)
    ours = {f"{delivery['sender']}-{delivery['delivery']}": delivery for delivery in erp}
    theirs = {order["order"]: order for order in warehouse}
    lines = []
    for reference in sorted(set(ours) | set(theirs)):
        delivery, order = ours.get(reference), theirs.get(reference)
        items = {item["item"]: item for item in delivery["items"]} if delivery else {}
        numbers = set(items)
        for part in [order, *order["shipments"]] if order else []:
            numbers |= {line["line"] for line in part["lines"]}
        for issue in delivery["goods_issues"] if delivery else []:
            numbers |= {line["item"] for line in issue["lines"]}
        for number in sorted(numbers):
            line = one_line(reference, number, delivery, items.get(number), order, known)
            line.moving = reference in moving
            line.messages = waiting.get(reference, [])
            line.fine, line.meaning = VERDICTS[line.verdict]
            lines.append(line)
    return lines


def one_line(
    reference: str,
    number: str,
    delivery: dict[str, Any] | None,
    item: dict[str, Any] | None,
    order: dict[str, Any] | None,
    units: Units,
) -> Line:
    asked = [line for line in order["lines"] if line["line"] == number] if order else []
    left = [line for part in order["shipments"] for line in part["lines"] if line["line"] == number] if order else []
    issues = delivery["goods_issues"] if delivery else []
    issued = [line for issue in issues for line in issue["lines"] if line["item"] == number]
    sample = (asked + left)[0] if asked or left else None
    unit = item["unit"] if item else units.erp_unit(sample["unit"]) if sample else ""
    material = item["material"] if item else sample["sku"] if sample else ""
    line = Line("delivery", reference, number, sku_of(material), unit)
    try:
        ordered = sum((units.base(entry["quantity"], entry["unit"], unit) for entry in asked), Fraction(0))
        shipped = sum((units.base(entry["quantity"], entry["unit"], unit) for entry in left), Fraction(0))
    except LookupError:
        line.verdict = "unknown_to_erp" if item is None else "not_comparable"
        return line
    deleted = delivery is not None and delivery["deleted"]
    wanted = Fraction(item["quantity"]) if item and not deleted else Fraction(0)
    posted = sum((Fraction(entry["quantity"]) for entry in issued), Fraction(0))
    line.wanted = shown(wanted) if item else ""
    line.ordered = shown(ordered) if asked else ""
    line.shipped = shown(shipped) if left else ""
    line.posted = shown(posted) if issued else ""
    line.verdict = judge(delivery, item, order, wanted, ordered, shipped, posted, len(asked), len(left), len(issued))
    return line


def judge(
    delivery: dict[str, Any] | None,
    item: dict[str, Any] | None,
    order: dict[str, Any] | None,
    wanted: Fraction,
    ordered: Fraction,
    shipped: Fraction,
    posted: Fraction,
    times_ordered: int,
    times_shipped: int,
    times_posted: int,
) -> str:
    """The first thing that is wrong, the most serious first."""
    if delivery is None or item is None:
        return "unknown_to_erp"
    if times_shipped > 1:
        return "shipped_twice"
    if times_posted > 1:
        return "posted_twice"
    if delivery["deleted"]:
        if times_shipped:
            return "deleted_but_shipped"
        if times_posted:
            return "posted_not_shipped"
        return "deleted_but_open" if order and order["status"] != "cancelled" else "deleted"
    if times_posted and not times_shipped:
        return "posted_not_shipped"
    if not times_ordered:
        return "not_at_warehouse"
    if times_shipped and not times_posted:
        return "not_posted"
    if shipped > ordered:
        return "shipped_too_much"
    if times_shipped and shipped != posted:
        return "posted_differs"
    if wanted != ordered:
        return "changed_too_late" if times_shipped else "ordered_differs"
    if not times_shipped:
        return "open"
    return "short" if shipped < ordered else "complete"


def compare_corrections(
    warehouse: list[dict[str, Any]],
    erp: list[dict[str, Any]],
    units: dict[str, dict[str, str]],
    moving: set[str],
    waiting: dict[str, list[int]],
) -> list[Line]:
    """Stock corrections: each one the warehouse made must be posted in the ERP once, with the same quantity."""
    known = Units(units)
    corrections = {entry["adjustment_id"]: entry for entry in warehouse}
    postings: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for posting in erp:
        postings[posting["reference"]].append(posting)
    lines = []
    for reference in sorted(set(corrections) | set(postings)):
        entry, posted = corrections.get(reference), postings.get(reference, [])
        unit = posted[0]["unit"] if posted else known.erp_unit(entry["unit"]) if entry else ""
        material = entry["sku"] if entry else posted[0]["material"]
        line = Line("correction", reference, "", sku_of(material), unit)
        line.moving, line.messages = reference in moving, waiting.get(reference, [])
        total = sum((Fraction(posting["quantity"]) for posting in posted), Fraction(0))
        line.posted = shown(total) if posted else ""
        try:
            moved = known.base(entry["quantity"], entry["unit"], unit) if entry else Fraction(0)
        except LookupError:
            line.verdict = "not_comparable"
        else:
            line.shipped = shown(moved) if entry else ""
            if entry is None:
                line.verdict = "posted_not_shipped"
            elif not posted:
                line.verdict = "not_posted"
            elif len(posted) > 1:
                line.verdict = "posted_twice"
            else:
                line.verdict = "complete" if total == moved else "posted_differs"
        line.fine, line.meaning = VERDICTS[line.verdict][0], CORRECTIONS[line.verdict]
        lines.append(line)
    return lines
