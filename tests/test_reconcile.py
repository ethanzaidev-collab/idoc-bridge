"""The comparison of the three sides, against rules that are written down here a second time and in another way."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from itertools import product
from typing import Any

import pytest

from evals.world import items
from idoc_bridge.reconcile import VERDICTS, compare, compare_corrections
from tests.conftest import REF, Rig

UNITS = {"PCE": {"unit": "EA", "factor": "1"}, "KGM": {"unit": "G", "factor": "1000"}}


@dataclass(frozen=True)
class Facts:
    """One item as the three sides have it. None: that side does not have it at all."""

    wanted: int | None
    deleted: bool
    ordered: int | None
    cancelled: bool
    shipped: tuple[int, ...]
    posted: tuple[int, ...]
    unit: str


def line_of(facts: Facts) -> Any:
    ours, factor = ("EA", 1) if facts.unit == "PCE" else ("G", 1000)
    item = {"item": "000010", "material": "000000000000104711", "quantity": str(facts.wanted), "unit": facts.unit}
    delivery = {
        "sender": "E",
        "delivery": "1",
        "deleted": facts.deleted,
        "items": [item],
        "goods_issues": [
            {"idoc": "1", "lines": [{"item": "000010", "quantity": f"{quantity}.000", "unit": facts.unit}]}
            for quantity in facts.posted
        ],
    }

    def line(quantity: int) -> dict[str, str]:
        return {"line": "000010", "sku": "104711", "quantity": str(quantity * factor), "unit": ours}

    order = {
        "order": "E-1",
        "status": "cancelled" if facts.cancelled else "open",
        "lines": [] if facts.ordered is None else [line(facts.ordered)],
        "shipments": [{"lines": [line(quantity)]} for quantity in facts.shipped],
    }
    erp = [] if facts.wanted is None else [delivery]
    warehouse = [order] if facts.ordered is not None or facts.shipped or facts.cancelled else []
    return compare(erp, warehouse, UNITS, set(), {})


# What each verdict claims, as a statement about the facts.
CLAIMS: dict[str, Callable[[Facts], bool]] = {
    "complete": lambda f: f.wanted == f.ordered == sum(f.shipped) == sum(f.posted) and not f.deleted,
    "short": lambda f: f.wanted == f.ordered and sum(f.shipped) == sum(f.posted) < f.ordered and bool(f.shipped),
    "open": lambda f: f.wanted == f.ordered and not f.shipped and not f.posted and not f.deleted,
    "deleted": lambda f: f.deleted and not f.shipped and not f.posted and (f.cancelled or f.ordered is None),
    "not_at_warehouse": lambda f: f.ordered is None and not f.deleted,
    "unknown_to_erp": lambda f: f.wanted is None,
    "ordered_differs": lambda f: f.wanted != f.ordered and not f.shipped,
    "changed_too_late": lambda f: f.wanted != f.ordered and bool(f.shipped),
    "shipped_twice": lambda f: len(f.shipped) > 1,
    "shipped_too_much": lambda f: f.ordered is not None and sum(f.shipped) > f.ordered,
    "deleted_but_open": lambda f: f.deleted and not f.cancelled,
    "deleted_but_shipped": lambda f: f.deleted and bool(f.shipped),
    "not_posted": lambda f: bool(f.shipped) and not f.posted,
    "posted_twice": lambda f: len(f.posted) > 1,
    "posted_not_shipped": lambda f: bool(f.posted) and not f.shipped,
    "posted_differs": lambda f: sum(f.posted) != sum(f.shipped),
}


def in_order(f: Facts) -> bool:
    if f.wanted is None or len(f.shipped) > 1 or len(f.posted) > 1 or sum(f.shipped) != sum(f.posted):
        return False
    if bool(f.shipped) != bool(f.posted):
        return False
    if f.deleted:
        return not f.shipped and (f.cancelled or f.ordered is None)
    return f.ordered == f.wanted and sum(f.shipped) <= f.ordered


def every_case() -> Iterator[Facts]:
    """All there are, with up to two shipments and two postings of one to three pieces."""
    amounts = [(), *product((1, 2, 3)), *product((1, 2, 3), repeat=2)]
    known, yes_or_no = (None, 1, 2, 3), (False, True)
    for case in product(known, yes_or_no, known, yes_or_no, amounts, amounts, UNITS):
        yield Facts(*case)


def test_every_verdict_is_true_and_nothing_wrong_is_called_fine() -> None:
    cases = list(every_case())
    assert len(cases) == 21_632
    for facts in cases:
        check(facts)


def check(facts: Facts) -> None:
    lines = line_of(facts)
    if not lines:  # neither side has a line: nothing ordered, nothing shipped
        assert facts.wanted is None and facts.ordered is None and not facts.shipped
        return
    (line,) = lines
    assert CLAIMS[line.verdict](facts), (line.verdict, facts)
    assert line.fine == in_order(facts), (line.verdict, facts)


def test_every_verdict_can_be_reached() -> None:
    assert set(CLAIMS) | {"not_comparable"} == set(VERDICTS)
    facts = Facts(2, False, 2, False, (2,), (2,), "KGM")
    (line,) = line_of(facts)
    assert (line.wanted, line.ordered, line.shipped, line.posted, line.verdict) == ("2", "2", "2", "2", "complete")


def test_a_unit_without_a_mapping_is_not_compared() -> None:
    facts = Facts(2, False, 2, False, (), (), "KGM")
    lines = compare(*_sides(facts), {"KGM": {"unit": "KG", "factor": "1"}}, set(), {})
    assert [line.verdict for line in lines] == ["not_comparable"]


def _sides(facts: Facts) -> tuple[Any, Any]:
    item = {"item": "000010", "material": "1", "quantity": "2", "unit": "KGM"}
    erp = [{"sender": "E", "delivery": "1", "deleted": False, "items": [item], "goods_issues": []}]
    line = {"line": "000010", "sku": "1", "quantity": "2000", "unit": "G"}
    return erp, [{"order": "E-1", "status": "open", "lines": [line], "shipments": []}]


def test_corrections() -> None:
    def entry(number: str, quantity: str = "2") -> dict[str, str]:
        return {"adjustment_id": number, "sku": "104711", "quantity": quantity, "unit": "EA"}

    def posting(number: str, quantity: str = "2.000") -> dict[str, str]:
        return {"reference": number, "material": "000000000000104711", "quantity": quantity, "unit": "PCE"}

    warehouse = [entry("a"), entry("b"), entry("c"), entry("d")]
    erp = [posting("a"), posting("b"), posting("b"), posting("c", "3.000"), posting("e")]
    found = {line.reference: line.verdict for line in compare_corrections(warehouse, erp, UNITS, set(), {})}
    assert found == {
        "a": "complete", "b": "posted_twice", "c": "posted_differs", "d": "not_posted", "e": "posted_not_shipped",
    }  # fmt: skip


# Differences that somebody caused behind the bridge's back -----------------------------------------------------------


def shipped(rig: Rig) -> None:
    rig.erp.create("80001", items(("104711", "5", "PCE")))
    rig.settle()
    rig.warehouse.ship(REF)
    rig.settle()


def test_a_shipment_made_by_hand_shows_up(rig: Rig) -> None:
    shipped(rig)
    order = rig.warehouse.orders[0]
    order["shipments"].append(order["shipments"][0])
    assert rig.reconciliation() == {(REF, "000010"): "shipped_twice"}


def test_an_idoc_the_erp_stored_but_could_not_post_shows_up(rig: Rig) -> None:
    """For the bridge the confirmation is delivered. Status 51 is known to the ERP only, and to the comparison."""
    rig.erp.create("80001", items(("104711", "5", "PCE")))
    rig.settle()
    rig.warehouse.ship(REF)
    rig.erp.deliveries["0000080001"]["items"][0]["sales_unit"] = "KAR"  # somebody changed the unit without telling
    rig.settle()
    assert rig.erp.incoming[0]["statuses"][-1]["status"] == "51"
    assert rig.only("confirmation")["state"] == "done"
    assert rig.reconciliation() == {(REF, "000010"): "not_posted"}


def test_a_quantity_changed_by_hand_in_the_erp_shows_up(rig: Rig) -> None:
    shipped(rig)
    rig.erp.deliveries["0000080001"]["goods_issues"][0]["lines"][0]["quantity"] = "4.000"
    assert rig.reconciliation() == {(REF, "000010"): "posted_differs"}


def test_an_order_nobody_sent_shows_up(rig: Rig) -> None:
    shipped(rig)
    line = {"line": "000010", "sku": "104711", "quantity": "1", "unit": "EA"}
    stray = {"order": "PHONE-1", "warehouse_order": "WO-1", "revision": 1, "status": "open", "shipments": []}
    rig.warehouse.orders.append({**stray, "lines": [line]})
    assert rig.reconciliation()[("PHONE-1", "000010")] == "unknown_to_erp"


def test_a_factor_that_is_corrected_later_uncovers_what_was_sent_with_the_wrong_one(rig: Rig) -> None:
    rig.engine.set_mapping("unit", "KGM", {"unit": "G", "factor": "100"}, 1, "ops", "typing error")
    rig.erp.create("80001", items(("CHALK", "2", "KGM")))
    rig.settle()
    assert rig.reconciliation() == {(REF, "000010"): "open"}
    rig.engine.set_mapping("unit", "KGM", {"unit": "G", "factor": "1000"}, 2, "ops", "corrected")
    assert rig.reconciliation() == {(REF, "000010"): "ordered_differs"}


def test_what_is_still_on_its_way_is_marked(rig: Rig) -> None:
    from idoc_bridge import views

    rig.erp.create("80001", items(("104711", "5", "PCE")))
    rig.carry()
    (line,) = views.reconciliation(rig.engine)["lines"]
    assert line["verdict"] == "not_at_warehouse" and line["moving"]
    rig.warehouse.blocked.add("104711")
    rig.run()
    (line,) = views.reconciliation(rig.engine)["lines"]
    assert not line["moving"] and line["messages"] == [rig.only("order")["id"]]


@pytest.mark.parametrize("side", ["erp", "warehouse"])
def test_a_side_that_does_not_answer_is_an_error_not_an_empty_list(rig: Rig, side: str) -> None:
    from idoc_bridge import views

    shipped(rig)
    mock = rig.erp if side == "erp" else rig.warehouse
    mock.misbehave("GET", "error")
    with pytest.raises(Exception, match="500"):
        views.reconciliation(rig.engine)
