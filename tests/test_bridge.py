"""The rules of the queue: repeats, order, retries, dead letters, replay, and the way back to the ERP."""

from __future__ import annotations

import itertools
import json
import threading
import time
from typing import Any

import pytest

from evals.check import violations
from evals.world import items
from idoc_bridge.engine import Engine, NotNow
from tests.conftest import REF, Rig

ONE = items(("104711", "5", "PCE"))
AS_ORDERED = {"000010": ("5", "5")}


# The normal way ------------------------------------------------------------------------------------------------------


def test_there_and_back(rig: Rig) -> None:
    rig.erp.create("80001", ONE)
    rig.settle()
    assert rig.statuses() == ["01", "03", "12"]
    rig.warehouse.ship(REF)
    rig.warehouse.adjust("104711", "2", "EA", "damaged")
    rig.settle()
    assert violations(rig.erp, rig.warehouse) == []
    assert [one["statuses"][-1]["status"] for one in rig.erp.incoming] == ["53", "53"]
    assert rig.erp.goods_movements[0]["movement_type"] == "344"
    assert set(rig.reconciliation().values()) == {"complete"}


def test_quantities_come_back_in_the_unit_the_erp_asked_in(rig: Rig) -> None:
    """5 cartons are 60 pieces; the warehouse ships 57, which is 4.75 cartons."""
    carton = {"material": "ROPE-9", "quantity": "5", "unit": "CT", "base_quantity": "60", "base_unit": "PCE"}
    rig.erp.create("80001", items(carton, ("CHALK", "1.5", "KGM"), ("CORD", "2.05", "MTR")))
    rig.settle()
    lines = rig.warehouse.orders[0]["lines"]
    assert [(line["quantity"], line["unit"]) for line in lines] == [("60", "EA"), ("1500", "G"), ("205", "CM")]
    rig.warehouse.ship(REF, less={"000010": "57", "000020": "1499"})
    rig.settle()
    payload = rig.erp.incoming[0]["payload"]
    assert "<LFIMG>4.750</LFIMG>" in payload and "<LFIMG>1.499</LFIMG>" in payload
    assert payload.count("<QUALF>QUA</QUALF>") == 2
    assert violations(rig.erp, rig.warehouse) == []
    assert sorted(rig.reconciliation().values()) == ["complete", "short", "short"]


# Repeats -------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("repeats", [2, 5])
def test_everything_handed_over_several_times_happens_once(rig: Rig, repeats: int) -> None:
    rig.erp.create("80001", ONE)
    rig.settle(repeats)
    rig.warehouse.ship(REF)
    rig.warehouse.adjust("104711", "2", "EA", "damaged")
    rig.settle(repeats)
    assert violations(rig.erp, rig.warehouse) == []
    assert rig.requests("PUT /v1/orders") == 1
    assert len(rig.erp.incoming) == 2


def test_the_same_number_with_another_content_is_refused(rig: Rig) -> None:
    rig.erp.create("80001", ONE)
    first = rig.erp.pending()[0]["payload"]
    assert rig.post("/idocs", first, "erp") == 202
    assert rig.post("/idocs", first.replace(b"<LFIMG>5", b"<LFIMG>6"), "erp") == 409
    # Also where the difference is in something this bridge does not read.
    assert rig.post("/idocs", first.replace(b"PO-88213", b"PO-1"), "erp") == 409
    assert rig.post("/idocs", first, "erp") == 202
    assert len(rig.orders()) == 1


def test_one_number_from_two_clients_is_two_messages(rig: Rig) -> None:
    rig.erp.create("80001", ONE)
    first = rig.erp.pending()[0]["payload"]
    assert rig.post("/idocs", first, "erp") == 202
    other = first.replace(b"<MANDT>800", b"<MANDT>801").replace(b"0000080001", b"0000080002")
    assert rig.post("/idocs", other, "erp") == 202
    assert len(rig.orders()) == 2


def test_a_file_with_several_idocs_is_stored_completely_or_not_at_all(rig: Rig) -> None:
    rig.erp.create("80001", ONE, format="flat")
    rig.erp.create("80002", ONE, format="flat")
    first, second = (one["payload"] for one in rig.erp.pending())
    assert rig.post("/idocs", first + second.replace(b"SHPORD", b"DESADV"), "erp") == 422
    assert rig.orders() == []
    assert rig.post("/idocs", first + second, "erp") == 202
    assert rig.post("/idocs", first, "erp") == 202
    assert len(rig.orders()) == 2


def test_two_events_for_one_delivery_post_one_goods_issue(rig: Rig) -> None:
    rig.erp.create("80001", ONE)
    rig.settle()
    rig.warehouse.ship(REF)
    again = {**rig.warehouse.events[0]["event"], "event_id": "evt-again"}
    rig.warehouse.events.append({"event": again, "delivered": False, "tries": 0})
    rig.settle()
    assert len(rig.erp.deliveries["0000080001"]["goods_issues"]) == 1
    assert len(rig.erp.incoming) == 1
    states = [row["state"] for row in rig.rows("SELECT state FROM messages WHERE kind = 'confirmation' ORDER BY id")]
    assert states == ["done", "parked"]


# Order ---------------------------------------------------------------------------------------------------------------


def history(rig: Rig, last: str) -> list[dict[str, Any]]:
    """New, changed twice, and then changed once more or deleted."""
    rig.erp.create("80001", ONE)
    rig.erp.change("80001", {"000010": ("7", "7")})
    rig.erp.change("80001", {"000010": ("6", "6")})
    if last == "deleted":
        rig.erp.delete("80001")
    else:
        rig.erp.change("80001", {"000010": ("9", "9")})
    return rig.erp.pending()


@pytest.mark.parametrize("last", ["changed", "deleted"])
@pytest.mark.parametrize("order", list(itertools.permutations(range(4))))
@pytest.mark.parametrize("work_between", [True, False])
def test_in_whatever_order_messages_arrive_the_last_state_wins(
    make_rig: Any, order: tuple[int, ...], last: str, work_between: bool
) -> None:
    rig = make_rig()
    messages = history(rig, last)
    for number in order:
        for _ in range(2):
            assert rig.post("/idocs", messages[number]["payload"], "erp") == 202
        rig.erp.handed_over(messages[number]["docnum"], True)
        if work_between:
            rig.run()
    rig.run()
    assert violations(rig.erp, rig.warehouse) == []
    (stored,) = rig.warehouse.orders
    assert stored["status"] == ("cancelled" if last == "deleted" else "open")
    newest = rig.orders()[order.index(3)]
    assert newest["state"] == "done"
    assert all(row["state"] in ("done", "superseded") for row in rig.orders())
    # A message that was already out of date when it arrived is never sent.
    best = -1
    for number, row in zip(order, rig.orders(), strict=True):
        if number < best:
            assert row["state"] == "superseded" and row["attempts"] == 0
        best = max(best, number)


def test_revisions_only_go_up(rig: Rig) -> None:
    for one in history(rig, "changed"):
        rig.post("/idocs", one["payload"], "erp")
        rig.run()
    assert [row["revision"] for row in rig.orders()] == [1, 2, 3, 4]


def test_the_time_of_creation_counts_before_the_number(rig: Rig) -> None:
    """Application servers draw blocks of numbers in advance, so a later IDoc can have a lower number."""
    rig.erp.create("80001", ONE)
    rig.erp.change("80001", {"000010": ("7", "7")})
    first, second = (one["payload"] for one in rig.erp.pending())
    low = second.replace(b"0000000004711002", b"0000000004700001")
    for one in (low, first):
        assert rig.post("/idocs", one, "erp") == 202
    rig.run()
    assert rig.warehouse.orders[0]["lines"][0]["quantity"] == "7"
    assert [row["state"] for row in rig.orders()] == ["done", "superseded"]


def test_what_a_dead_worker_left_behind_is_not_sent_after_something_newer(rig: Rig) -> None:
    rig.erp.create("80001", ONE)
    rig.carry()
    assert rig.engine.claim() is not None  # and now this worker dies
    rig.erp.change("80001", {"000010": ("7", "7")})
    rig.carry()
    rig.run()
    assert rig.requests("PUT") == 0, "the lane is taken as long as the lease holds"
    rig.time += rig.settings.lease_seconds
    rig.run()
    assert [row["state"] for row in rig.orders()] == ["superseded", "done"]
    assert rig.requests("PUT") == 1


def test_a_newer_message_takes_the_place_of_one_that_waits(rig: Rig) -> None:
    """The first version cannot be delivered; the second one corrects it, so nobody has to replay the first."""
    rig.warehouse.blocked.add("104711")
    rig.erp.create("80001", ONE)
    rig.settle()
    assert rig.orders()[0]["state"] == "dead"
    rig.warehouse.blocked.clear()
    rig.erp.change("80001", {"000010": ("7", "7")})
    rig.settle()
    assert [row["state"] for row in rig.orders()] == ["superseded", "done"]
    assert violations(rig.erp, rig.warehouse) == []
    with pytest.raises(NotNow):
        rig.engine.replay(rig.orders()[0]["id"], rig.orders()[0]["changes"], "ops", "try")


def test_one_delivery_is_never_worked_on_twice_at_a_time_but_different_ones_are(tmp_path: Any) -> None:
    rig = Rig(tmp_path)
    rig.engine.close()
    active: dict[str, int] = {}
    most_at_once, overlaps, lock = 0, [], threading.Lock()
    handle = rig.warehouse.handle

    def slow(method: str, path: str, headers: dict[str, str], body: bytes) -> Any:
        nonlocal most_at_once
        with lock:
            active[path] = active.get(path, 0) + 1
            if active[path] > 1:
                overlaps.append(path)
            most_at_once = max(most_at_once, sum(active.values()))
        time.sleep(0.02)
        reply = handle(method, path, headers, body)
        with lock:
            active[path] -= 1
        return reply

    rig.warehouse.handle = slow  # type: ignore[method-assign]
    engine, second = (Engine(rig.settings, transport=rig.wire) for _ in range(2))  # with the real clock
    rig.engine = engine
    for number in range(6):
        rig.erp.create(str(80001 + number), ONE)
        rig.erp.change(str(80001 + number), {"000010": ("7", "7")})
        rig.erp.change(str(80001 + number), {"000010": ("8", "8")})
    stop = threading.Event()
    workers = [threading.Thread(target=one.work, args=(stop,)) for one in (engine, second) for _ in range(3)]
    for worker in workers:
        worker.start()
    for one in rig.erp.pending():
        rig.post("/idocs", one["payload"], "erp")
        time.sleep(0.005)
    deadline = time.monotonic() + 20
    while not engine.idle() and time.monotonic() < deadline:
        time.sleep(0.01)
    stop.set()
    for worker in workers:
        worker.join()
    engine.close()
    second.close()
    assert overlaps == []
    assert most_at_once > 1
    assert {order["lines"][0]["quantity"] for order in rig.warehouse.orders} == {"8"}


# Retries and dead letters --------------------------------------------------------------------------------------------

FAULTS = ["error", "error after", "busy", "lost", "cut", "slow", "garbage", "page"]


@pytest.mark.parametrize("fault", FAULTS)
@pytest.mark.parametrize("call", ["PUT /v1/orders", "POST /idocs", "POST /status"])
def test_a_request_that_fails_is_repeated_and_carried_out_once(rig: Rig, fault: str, call: str) -> None:
    (rig.warehouse if call.startswith("PUT") else rig.erp).misbehave(call, fault, times=2)
    rig.erp.create("80001", ONE)
    rig.settle()
    rig.warehouse.ship(REF)
    rig.warehouse.adjust("104711", "2", "EA", "damaged")
    rig.settle()
    assert violations(rig.erp, rig.warehouse) == []
    assert rig.engine.idle()
    assert rig.rows("SELECT 1 FROM messages WHERE state <> 'done'") == []
    assert rig.statuses() == ["01", "03", "12"]


def test_waiting_gets_longer_up_to_a_limit_and_then_ends(make_rig: Any) -> None:
    rig = make_rig(attempts=6, retry_base_seconds=2, retry_most_seconds=20)
    rig.wire.down = True
    rig.erp.create("80001", ONE)
    rig.carry()
    pauses = []
    for _ in range(5):
        rig.run()
        row = rig.only("order")
        assert row["state"] == "ready"
        pauses.append(round(row["due_at"] - rig.time, 3))
        rig.time = row["due_at"] - 0.01
        rig.run()
        assert rig.only("order")["attempts"] == row["attempts"], "tried again too early"
        rig.time = row["due_at"]
    rig.run()
    assert pauses == [2, 4, 8, 16, 20]
    dead = rig.only("order")
    assert (dead["state"], dead["attempts"], dead["unknown"]) == ("dead", 6, 0)
    assert "No connection" in dead["reason"]


def test_the_receiver_can_ask_for_a_longer_pause(make_rig: Any) -> None:
    rig = make_rig(retry_base_seconds=0.1)
    rig.warehouse.misbehave("PUT", "busy")
    rig.erp.create("80001", ONE)
    rig.carry()
    rig.run()
    assert rig.only("order")["due_at"] - rig.time == pytest.approx(1)


def test_a_refusal_is_not_repeated(rig: Rig) -> None:
    rig.warehouse.blocked.add("104711")
    rig.erp.create("80001", ONE)
    rig.settle()
    dead = rig.only("order")
    assert (dead["state"], dead["attempts"]) == ("dead", 1)
    assert "Article 104711 is not known in this warehouse" in dead["reason"]
    assert rig.requests("PUT") == 1
    assert rig.statuses() == ["01", "03", "17"]


def test_a_wrong_token_is_not_the_messages_fault(rig: Rig) -> None:
    rig.warehouse.token = "another"
    rig.erp.create("80001", ONE)
    rig.carry()
    rig.run(3)
    assert rig.only("order")["state"] == "ready"
    rig.warehouse.token = "warehouse-side-test-token"
    rig.settle()
    assert rig.only("order")["state"] == "done"


def test_giving_up_is_reported_to_the_erp(rig: Rig) -> None:
    rig.warehouse.misbehave("PUT", "error", times=6)
    rig.erp.create("80001", ONE)
    rig.settle()
    assert rig.only("order")["state"] == "dead"
    assert rig.statuses() == ["01", "03", "11"]


# Replay --------------------------------------------------------------------------------------------------------------


def replay(rig: Rig, kind: str = "order") -> None:
    row = rig.only(kind)
    rig.engine.replay(row["id"], row["changes"], "ops", "the cause is gone")


@pytest.mark.parametrize("fault", FAULTS)
def test_a_replay_does_not_ship_twice_whatever_became_of_the_first_attempts(rig: Rig, fault: str) -> None:
    rig.warehouse.misbehave("PUT", fault, times=6)
    rig.erp.create("80001", ONE)
    rig.settle()
    assert rig.only("order")["state"] == "dead"
    replay(rig)
    rig.settle()
    assert rig.only("order")["state"] == "done"
    rig.warehouse.ship(REF)
    rig.settle()
    assert violations(rig.erp, rig.warehouse) == []
    assert rig.statuses()[-2:] == ["11", "12"]


@pytest.mark.parametrize("kind", ["confirmation", "movement"])
@pytest.mark.parametrize("fault", FAULTS)
def test_a_replay_to_the_erp_does_not_post_twice(rig: Rig, fault: str, kind: str) -> None:
    rig.erp.create("80001", ONE)
    rig.settle()
    rig.erp.misbehave("POST /idocs", fault, times=6)
    if kind == "movement":
        rig.warehouse.adjust("104711", "2", "EA", "damaged")
    else:
        rig.warehouse.ship(REF)
    rig.settle()
    assert rig.only(kind)["state"] == "dead"
    replay(rig, kind)
    rig.settle()
    assert rig.only(kind)["state"] == "done"
    if kind == "confirmation":
        assert violations(rig.erp, rig.warehouse) == []
    else:
        assert len(rig.erp.goods_movements) == 1


def test_a_missing_mapping_waits_and_goes_on_after_it_was_added(rig: Rig) -> None:
    far = {"material": "104711", "quantity": "5", "unit": "PCE", "plant": "DE03", "storage_location": "0002"}
    rig.erp.create("80001", items(far), warehouse="X9")
    rig.settle()
    row = rig.only("order")
    assert row["state"] == "parked"
    assert "warehouse number X9" in row["reason"] and "plant and storage location DE03/0002" in row["reason"]
    assert rig.requests("PUT") == 0
    assert rig.statuses() == ["01", "03", "05"]
    rig.engine.set_mapping("site", "DE03/0002", {"site": "BER"}, 0, "ops", "new site")
    rig.engine.set_mapping("warehouse", "X9", {"warehouse": "BER-1"}, 0, "ops", "new site")
    replay(rig)
    rig.settle()
    assert rig.warehouse.orders[0]["request"]["lines"][0]["site"] == "BER"
    assert violations(rig.erp, rig.warehouse) == []
    assert rig.statuses() == ["01", "03", "05", "12"]


def test_a_corrected_mapping_becomes_a_new_revision_even_if_the_first_one_arrived(rig: Rig) -> None:
    """The order did arrive, only no answer ever came. The replay with another mapping must replace it, not add one."""
    rig.warehouse.misbehave("PUT", "lost", times=6)
    rig.erp.create("80001", ONE)
    rig.settle()
    assert rig.warehouse.orders[0]["revision"] == 1
    rig.engine.set_mapping("site", "DE01/0001", {"site": "HAM-NEW"}, 1, "ops", "moved")
    replay(rig)
    rig.settle()
    (order,) = rig.warehouse.orders
    assert order["revision"] == 2 and order["request"]["lines"][0]["site"] == "HAM-NEW"


@pytest.mark.parametrize("fault", ["error after", "lost", "slow", "garbage"])
def test_a_goods_movement_that_may_have_arrived_is_not_translated_anew(rig: Rig, fault: str) -> None:
    rig.erp.misbehave("POST /idocs", fault, times=6)
    rig.warehouse.adjust("104711", "2", "EA", "damaged")
    rig.settle()
    rig.engine.set_mapping("movement", "damaged", {"gm_code": "04", "move_type": "343"}, 1, "ops", "wrong way round")
    before = rig.only("movement")["request"]
    replay(rig, "movement")
    rig.settle()
    row = rig.only("movement")
    assert row["state"] == "done" and row["request"] == before
    assert [one["movement_type"] for one in rig.erp.goods_movements] == ["344"]


def test_two_people_replay_at_the_same_time_and_one_of_them_does(rig: Rig) -> None:
    rig.warehouse.blocked.add("104711")
    rig.erp.create("80001", ONE)
    rig.settle()
    row = rig.only("order")
    rig.engine.replay(row["id"], row["changes"], "ops", "first")
    with pytest.raises(NotNow):
        rig.engine.replay(row["id"], row["changes"], "ops", "second")
    rig.settle()
    row = rig.only("order")
    with pytest.raises(NotNow, match="changed since"):
        rig.engine.replay(row["id"], row["changes"] - 1, "ops", "from an old page")


def test_only_what_waits_for_a_person_can_be_replayed(rig: Rig) -> None:
    rig.erp.create("80001", ONE)
    rig.carry()
    for _ in range(2):  # in the queue, then done
        row = rig.only("order")
        with pytest.raises(NotNow):
            rig.engine.replay(row["id"], row["changes"], "ops", "no reason")
        with pytest.raises(NotNow):
            rig.engine.close_message(row["id"], row["changes"], "ops", "no reason")
        rig.settle()
    with pytest.raises(KeyError):
        rig.engine.replay(999, 0, "ops", "no such message")
    assert rig.requests("PUT") == 1


def test_closing_a_message_leaves_the_difference_visible(rig: Rig) -> None:
    rig.warehouse.blocked.add("104711")
    rig.erp.create("80001", ONE)
    rig.settle()
    row = rig.only("order")
    rig.engine.close_message(row["id"], row["changes"], "ops", "settled by phone")
    rig.settle()
    assert rig.only("order")["state"] == "closed"
    assert rig.reconciliation() == {(REF, "000010"): "not_at_warehouse"}


# The way back --------------------------------------------------------------------------------------------------------


def event(rig: Rig, **changes: Any) -> dict[str, Any]:
    line = {"line": "000010", "sku": "104711", "batch": "", "quantity": "5", "unit": "EA"}
    base = {
        "event_id": "evt-x",
        "occurred_at": "2026-12-28T10:00:00+01:00",
        "type": "shipment.confirmed",
        "order": REF,
        "revision": 1,
        "shipment_id": "SH-1",
        "lines": [line],
    }
    return {**base, **changes, "lines": changes.get("lines", [{**line, **changes.pop("line", {})}])}


LINE = {"line": "000010", "sku": "104711", "batch": "", "quantity": "5", "unit": "EA"}
ODD = {
    "more than ordered": ([{**LINE, "quantity": "6"}], "6 shipped, but only 5 ordered"),
    "nothing at all": ([{**LINE, "quantity": "0"}], "no goods issue to post"),
    "another article": ([{**LINE, "sku": "104712"}], "article 104712 instead of 104711"),
    "another unit": ([{**LINE, "unit": "G"}], "unit G instead of EA"),
    "a batch nobody asked for": ([{**LINE, "batch": "B7"}], "batch B7 instead of (none)"),
    "a line nobody ordered": ([LINE, {**LINE, "line": "000020"}], "line 000020, which was not ordered"),
    "one line twice": ([LINE, LINE], "one line twice"),
}


@pytest.mark.parametrize("name", ODD)
def test_a_confirmation_that_does_not_fit_waits_for_a_person(rig: Rig, name: str) -> None:
    lines, reason = ODD[name]
    rig.erp.create("80001", ONE)
    rig.settle()
    rig.engine.accept_event(event(rig, lines=lines))
    rig.run(10)
    row = rig.only("confirmation")
    assert row["state"] == "parked" and reason in row["reason"]
    assert rig.erp.incoming == []


def test_a_line_the_warehouse_does_not_mention_is_not_taken_for_zero(rig: Rig) -> None:
    rig.erp.create("80001", items(("104711", "5", "PCE"), ("104712", "5", "PCE")))
    rig.settle()
    rig.engine.accept_event(event(rig))
    rig.run(10)
    assert "says nothing about line 000020" in rig.only("confirmation")["reason"]


def test_a_confirmation_for_an_unknown_order_waits(rig: Rig) -> None:
    rig.engine.accept_event(event(rig))
    rig.run(10)
    assert "was never sent to it" in rig.only("confirmation")["reason"]


def test_a_quantity_that_has_no_exact_form_is_not_rounded(rig: Rig) -> None:
    """55 of 60 pieces are 4.58333… cartons, and the ERP takes three decimals."""
    carton = {"material": "ROPE-9", "quantity": "5", "unit": "CT", "base_quantity": "60", "base_unit": "PCE"}
    rig.erp.create("80001", items(carton))
    rig.settle()
    rig.warehouse.ship(REF, less={"000010": "55"})
    rig.settle()
    row = rig.only("confirmation")
    assert row["state"] == "parked" and "55/12 has no exact form" in row["reason"]
    assert rig.reconciliation() == {(REF, "000010"): "not_posted"}


def test_a_shipment_proves_that_the_order_arrived(rig: Rig) -> None:
    """Every answer to the order was lost and it ended with the dead letters. Then the goods leave the warehouse."""
    rig.warehouse.misbehave("PUT", "lost", times=6)
    rig.erp.create("80001", ONE)
    rig.settle()
    assert rig.only("order")["state"] == "dead"
    rig.warehouse.ship(REF)
    rig.settle()
    assert rig.only("order")["state"] == "done"
    assert rig.statuses() == ["01", "03", "11", "12"]
    assert violations(rig.erp, rig.warehouse) == []


def test_a_change_that_comes_after_the_shipment_is_refused_and_shows_up(rig: Rig) -> None:
    rig.erp.create("80001", ONE)
    rig.settle()
    rig.warehouse.ship(REF)
    rig.erp.change("80001", {"000010": ("9", "9")})
    rig.settle()
    late = rig.orders()[1]
    assert late["state"] == "dead" and "already been shipped" in late["reason"]
    assert rig.reconciliation() == {(REF, "000010"): "changed_too_late"}
    assert rig.warehouse.orders[0]["shipments"][0]["lines"][0]["quantity"] == "5"


def test_batch_splits_and_zero_quantities_are_not_guessed(rig: Rig) -> None:
    main = {"material": "104711", "quantity": "0", "unit": "PCE"}
    part = {"material": "104711", "quantity": "5", "unit": "PCE", "batch": "B1", "parent": "000010"}
    rig.erp.create("80001", items(main, part))
    rig.settle()
    row = rig.only("order")
    assert row["state"] == "parked" and "batch split" in row["reason"]
    assert rig.requests("PUT") == 0


# Workers that stop ---------------------------------------------------------------------------------------------------


def test_a_dead_workers_message_is_taken_over_after_its_lease(rig: Rig) -> None:
    rig.erp.create("80001", ONE)
    rig.carry()
    claimed = rig.engine.claim()
    assert claimed is not None
    rig.restart()
    assert rig.engine.drain() == 0, "the lease still holds"
    rig.time += rig.settings.lease_seconds
    rig.run()
    assert rig.only("order")["state"] == "done"
    assert any("another one takes over" in text for text in rig.trace(claimed["id"]))


def test_a_worker_that_wakes_up_too_late_changes_nothing(rig: Rig) -> None:
    rig.erp.create("80001", ONE)
    rig.carry()
    frozen = rig.engine.claim()
    assert frozen is not None
    rig.time += rig.settings.lease_seconds
    rig.run()
    before = rig.only("order")
    assert rig.engine.build(frozen) is None
    rig.engine.failed(frozen, "too late", unknown=True)
    rig.engine.failed(frozen, "too late", unknown=True, final=True)
    assert rig.only("order") == before


def test_a_message_that_kills_every_worker_does_not_do_so_for_ever(rig: Rig) -> None:
    rig.erp.create("80001", ONE)
    rig.carry()
    for _ in range(rig.settings.attempts):
        assert rig.engine.claim() is not None
        rig.time += rig.settings.lease_seconds
    assert rig.engine.claim() is not None  # the status record about it
    row = rig.only("order")
    assert row["state"] == "dead" and "stopped in the middle" in row["reason"]


def test_a_bug_in_the_translation_ends_with_the_dead_letters(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    def broken(*_: object) -> None:
        raise ZeroDivisionError("oops")

    monkeypatch.setattr("idoc_bridge.mapping.to_warehouse", broken)
    rig.erp.create("80001", ONE)
    rig.erp.create("80002", ONE)
    rig.settle()
    assert [row["state"] for row in rig.orders()] == ["dead", "dead"]
    assert "Internal error: ZeroDivisionError" in rig.orders()[0]["reason"]


# Totals and mapping --------------------------------------------------------------------------------------------------


def test_the_totals_are_counted_again_from_the_finished_request(rig: Rig, monkeypatch: pytest.MonkeyPatch) -> None:
    """If the translation dropped a line, the control total would notice."""
    from idoc_bridge import mapping

    real = mapping.check_totals

    def loses_a_line(order: Any, body: Any, basis: Any) -> None:
        body["lines"].pop()
        real(order, body, basis)

    monkeypatch.setattr(mapping, "check_totals", loses_a_line)
    rig.erp.create("80001", items(("104711", "5", "PCE"), ("104712", "5", "PCE")))
    rig.settle()
    assert "changed in translation" in rig.only("order")["reason"]
    assert rig.requests("PUT") == 0


@pytest.mark.parametrize(
    ("kind", "source", "target", "reason"),
    [
        ("plant", "DE01", {"site": "X"}, "no mapping called"),
        ("site", "", {"site": "X"}, "1 to 40 characters"),
        ("site", " DE01/0001", {"site": "X"}, "no blanks"),
        ("site", "DE01/0001", {"site": ""}, "1 to 40 characters"),
        ("site", "DE01/0001", {"city": "X"}, "exactly these values"),
        ("unit", "PCE", {"unit": "EA"}, "exactly these values"),
        ("unit", "PCE", {"unit": "EA", "factor": "0"}, "above 0"),
        ("unit", "PCE", {"unit": "EA", "factor": "-1"}, "above 0"),
        ("unit", "PCE", {"unit": "EA", "factor": "nan"}, "not a number"),
        ("unit", "PCE", {"unit": "EA", "factor": "1/0"}, "not a number"),
        ("movement", "lost", {"gm_code": "4", "move_type": "344"}, "2 characters"),
    ],
)
def test_nonsense_does_not_get_into_the_mapping(rig: Rig, kind: str, source: str, target: Any, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        rig.engine.set_mapping(kind, source, target, 0, "ops", "test")


def test_a_mapping_that_leads_back_to_two_places_is_not_used_to_go_back(rig: Rig) -> None:
    rig.engine.set_mapping("site", "DE09/0001", {"site": "HAM"}, 0, "ops", "second plant in the same building")
    rig.warehouse.adjust("104711", "2", "EA", "damaged")
    rig.settle()
    assert "2 mappings lead to the warehouse's value HAM" in rig.only("movement")["reason"]


def test_the_mapping_file_is_only_read_into_an_empty_database(rig: Rig) -> None:
    rig.engine.set_mapping("site", "DE01/0001", {"site": "NEW"}, 1, "ops", "moved")
    rig.restart()
    row = rig.rows("SELECT target, version FROM mappings WHERE kind = 'site' AND source = 'DE01/0001'")[0]
    assert json.loads(row["target"]) == {"site": "NEW"} and row["version"] == 2


def test_the_audit_trail_cannot_be_rewritten(rig: Rig) -> None:
    rig.engine.set_mapping("site", "DE01/0001", {"site": "NEW"}, 1, "ops", "moved")
    for statement in ("UPDATE audit SET who = 'me'", "DELETE FROM audit"):
        with pytest.raises(Exception, match="audit trail cannot be"), rig.engine.store.write("test") as tx:
            tx.run(statement)
    assert rig.rows("SELECT who FROM audit") == [{"who": "ops"}]
