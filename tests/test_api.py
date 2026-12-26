"""The interface: who gets in, what is refused at the door, and what the page is given."""

from __future__ import annotations

import itertools
import json
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient

from evals.world import items
from idoc_bridge import access
from idoc_bridge.api import create_app
from tests.conftest import REF, Rig
from tests.test_bridge import LINE

TOKENS = {"erp": "t-erp", "warehouse": "t-warehouse", "viewer": "t-viewer", "operator": "t-operator"}


@pytest.fixture
def web(make_rig: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[TestClient, Rig]]:
    rig = make_rig(workers=0, allowed_hosts=("testserver",), most_bytes=50_000)
    for role, token in TOKENS.items():
        access.issue(rig.engine.store, f"{role}-user", role, "ERPCLNT800" if role == "erp" else "", token)
    with TestClient(create_app(rig.engine)) as client:
        yield client, rig


def as_role(role: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {TOKENS[role]}"}


def dead_letter(rig: Rig) -> dict[str, Any]:
    rig.warehouse.blocked.add("104711")
    rig.erp.create("80001", items(("104711", "5", "PCE")))
    rig.settle()
    return rig.only("order")


# Who gets in ---------------------------------------------------------------------------------------------------------

# Every route there is, and the roles it lets in. A new route that is missing here makes the test fail.
ROUTES: dict[tuple[str, str], set[str]] = {
    ("GET", "/health"): {"anybody"},
    ("GET", "/"): {"anybody"},
    ("POST", "/idocs"): {"erp"},
    ("POST", "/warehouse/events"): {"warehouse"},
    ("GET", "/api/me"): {"viewer", "operator"},
    ("GET", "/api/overview"): {"viewer", "operator"},
    ("GET", "/api/messages/{number}"): {"viewer", "operator"},
    ("POST", "/api/messages/{number}/replay"): {"operator"},
    ("POST", "/api/messages/{number}/close"): {"operator"},
    ("GET", "/api/mappings"): {"viewer", "operator"},
    ("PUT", "/api/mappings"): {"operator"},
    ("GET", "/api/reconciliation"): {"viewer", "operator"},
    ("GET", "/api/audit"): {"viewer", "operator"},
    ("GET", "/api/refused"): {"viewer", "operator"},
}


def test_the_list_of_routes_is_complete(web: tuple[TestClient, Rig]) -> None:
    client, _ = web
    routes = [route for route in client.app.routes if isinstance(route, APIRoute)]  # type: ignore[attr-defined]
    there = {(method, route.path) for route in routes for method in route.methods}
    assert there - {("GET", "/")} == set(ROUTES) - {("GET", "/")}


@pytest.mark.parametrize(("route", "role"), list(itertools.product(ROUTES, [*TOKENS, "nobody", "wrong", "revoked"])))
def test_every_route_lets_in_the_right_roles_only(
    web: tuple[TestClient, Rig], route: tuple[str, str], role: str
) -> None:
    client, rig = web
    method, path = route
    if role == "revoked":
        token = access.issue(rig.engine.store, "former", "operator")
        access.revoke(rig.engine.store, "former")
        headers = {"Authorization": f"Bearer {token}"}
    else:
        headers = {} if role == "nobody" else {"Authorization": f"Bearer {TOKENS.get(role, 'wrong')}"}
    code = client.request(method, path.replace("{number}", "1"), headers=headers, content=b"{}").status_code
    allowed = ROUTES[route]
    if allowed == {"anybody"} or role in allowed:
        assert code not in (401, 403)
    else:
        assert code == (403 if role in TOKENS else 401)


@pytest.mark.parametrize("header", ["", "Bearer", "Bearer ", "Basic t-operator", "t-operator", "Bearer t-operator x"])
def test_odd_authorization_headers(web: tuple[TestClient, Rig], header: str) -> None:
    client, _ = web
    assert client.get("/api/me", headers={"Authorization": header}).status_code == 401


def test_an_erp_can_only_speak_for_itself(web: tuple[TestClient, Rig]) -> None:
    client, rig = web
    rig.erp.create("80001", items(("104711", "5", "PCE")))
    foreign = rig.erp.pending()[0]["payload"].replace(b"<SNDPRN>ERPCLNT800", b"<SNDPRN>OTHER")
    answer = client.post("/idocs", headers=as_role("erp"), content=foreign)
    assert answer.status_code == 422 and "may send for ERPCLNT800, not for OTHER" in answer.text
    assert rig.orders() == []


def test_tokens_are_not_stored(web: tuple[TestClient, Rig]) -> None:
    _, rig = web
    kept = json.dumps(rig.rows("SELECT * FROM tokens")) + json.dumps(rig.rows("SELECT * FROM audit"))
    assert not any(token in kept for token in TOKENS.values())


def test_another_host_name_is_refused(web: tuple[TestClient, Rig]) -> None:
    client, _ = web
    assert client.get("/health", headers={"Host": "evil.example"}).status_code == 400


def test_every_answer_carries_the_security_headers(web: tuple[TestClient, Rig]) -> None:
    client, _ = web
    for path in ("/health", "/api/me", "/nothing"):
        answer = client.get(path)
        assert "script-src 'self';" in answer.headers["content-security-policy"]
        assert answer.headers["x-content-type-options"] == "nosniff"


# At the door ---------------------------------------------------------------------------------------------------------


def test_an_idoc_is_answered_after_it_was_stored(web: tuple[TestClient, Rig]) -> None:
    client, rig = web
    rig.erp.create("80001", items(("104711", "5", "PCE")))
    payload = rig.erp.pending()[0]["payload"]
    first = client.post("/idocs", headers=as_role("erp"), content=payload)
    assert first.status_code == 202
    assert first.json() == {"accepted": [{"docnum": "0000000004711001", "repeat": False}]}
    assert client.post("/idocs", headers=as_role("erp"), content=payload).json()["accepted"][0]["repeat"] is True
    changed = payload.replace(b"<LFIMG>5", b"<LFIMG>6")
    assert client.post("/idocs", headers=as_role("erp"), content=changed).status_code == 409


def test_a_broken_idoc_is_refused_kept_and_explained(web: tuple[TestClient, Rig]) -> None:
    client, _ = web
    for _ in range(3):
        answer = client.post("/idocs", headers=as_role("erp"), content=b"<DELVRY03><IDOC>")
        assert answer.status_code == 422
        assert answer.json()["problems"][0]["where"].startswith("line 1")
    (kept,) = client.get("/api/refused", headers=as_role("viewer")).json()
    assert kept["seen"] == 3 and kept["raw"] == "<DELVRY03><IDOC>"


@pytest.mark.parametrize("path", ["/idocs", "/warehouse/events"])
def test_a_transmission_that_is_too_large_is_cut_off(web: tuple[TestClient, Rig], path: str) -> None:
    client, _ = web
    role = "erp" if path == "/idocs" else "warehouse"
    assert client.post(path, headers=as_role(role), content=b"x" * 50_001).status_code == 413


GOOD = {
    "event_id": "evt-1",
    "occurred_at": "2026-12-28T10:00:00+01:00",
    "type": "shipment.confirmed",
    "order": REF,
    "revision": 1,
    "shipment_id": "SH-1",
    "lines": [LINE],
}
BAD_EVENTS = [
    {"event_id": ""}, {"event_id": "a b"}, {"event_id": "x" * 65}, {"event_id": None}, {"type": "shipment.lost"},
    {"occurred_at": "2026-12-28T10:00:00"}, {"occurred_at": "yesterday"}, {"occurred_at": 5}, {"revision": 0},
    {"revision": "1"}, {"revision": 10**30}, {"revision": 1.5}, {"revision": True}, {"lines": []}, {"lines": None},
    {"extra": 1},
    {"order": "a/b"}, {"lines": [{**LINE, "quantity": 5}]}, {"lines": [{**LINE, "quantity": "5.0001"}]},
    {"lines": [{**LINE, "quantity": "-5"}]}, {"lines": [{**LINE, "quantity": "NaN"}]},
    {"lines": [{**LINE, "quantity": "1e3"}]}, {"lines": [{**LINE, "quantity": "٥"}]}, {"lines": [{**LINE, "sku": ""}]},
    {"lines": [{**LINE, "sku": "a\nb"}]}, {"lines": [{**LINE, "extra": 1}]}, {"lines": [LINE] * 1000},
]  # fmt: skip


@pytest.mark.parametrize("change", BAD_EVENTS, ids=lambda change: json.dumps(change)[:40])
def test_events_that_do_not_keep_to_the_format(web: tuple[TestClient, Rig], change: dict[str, Any]) -> None:
    client, rig = web
    answer = client.post("/warehouse/events", headers=as_role("warehouse"), content=json.dumps({**GOOD, **change}))
    assert answer.status_code in (413, 422), answer.text
    assert rig.rows("SELECT 1 FROM messages") == []


@pytest.mark.parametrize("raw", [b"", b"{", b"[]", b"null", b'{"type": "shipment.confirmed"}', b"\xff"])
def test_events_that_are_not_even_json_objects(web: tuple[TestClient, Rig], raw: bytes) -> None:
    client, _ = web
    assert client.post("/warehouse/events", headers=as_role("warehouse"), content=raw).status_code == 422


def test_a_good_event_and_its_repeat(web: tuple[TestClient, Rig]) -> None:
    client, _ = web
    first = client.post("/warehouse/events", headers=as_role("warehouse"), json=GOOD)
    assert first.status_code == 202 and first.json() == {"event_id": "evt-1", "repeat": False}
    assert client.post("/warehouse/events", headers=as_role("warehouse"), json=GOOD).json()["repeat"] is True
    other = {**GOOD, "shipment_id": "SH-2"}
    assert client.post("/warehouse/events", headers=as_role("warehouse"), json=other).status_code == 409


# What people do ------------------------------------------------------------------------------------------------------


def test_a_replay_is_recorded_with_name_and_reason(web: tuple[TestClient, Rig]) -> None:
    client, rig = web
    row = dead_letter(rig)
    url = f"/api/messages/{row['id']}/replay"
    for body in ({}, {"changes": row["changes"]}, {"changes": row["changes"], "reason": "x"}, {"reason": "fixed it"}):
        assert client.post(url, headers=as_role("operator"), json=body).status_code == 422
    good = {"changes": row["changes"], "reason": "article added"}
    assert client.post(url, headers=as_role("operator"), json={**good, "who": "somebody"}).status_code == 422
    assert client.post(url, headers=as_role("operator"), json=good).status_code == 200
    assert client.post(url, headers=as_role("operator"), json=good).status_code == 409
    entry = client.get("/api/audit", headers=as_role("viewer")).json()[0]
    assert (entry["who"], entry["action"], entry["reason"]) == ("operator-user", "replay", "article added")
    assert client.post("/api/messages/999/replay", headers=as_role("operator"), json=good).status_code == 404


def test_a_mapping_change_is_recorded_with_before_and_after(web: tuple[TestClient, Rig]) -> None:
    client, _ = web
    change = {"kind": "site", "source": "DE01/0001", "target": {"site": "HAM-2"}, "version": 1, "reason": "moved"}
    assert client.put("/api/mappings", headers=as_role("operator"), json=change).status_code == 200
    assert client.put("/api/mappings", headers=as_role("operator"), json=change).status_code == 409
    assert client.put("/api/mappings", headers=as_role("operator"), json={**change, "kind": "x"}).status_code == 422
    gone = {**change, "target": None, "version": 2}
    assert client.put("/api/mappings", headers=as_role("operator"), json=gone).status_code == 200
    again = {**gone, "version": 0}
    assert client.put("/api/mappings", headers=as_role("operator"), json=again).status_code == 404
    deleted, changed = client.get("/api/audit", headers=as_role("viewer")).json()[:2]
    assert json.loads(changed["before"]) == {"site": "HAM"} and json.loads(changed["after"]) == {"site": "HAM-2"}
    assert deleted["action"] == "delete mapping" and deleted["after"] == ""


def test_nothing_is_changed_without_an_audit_entry(web: tuple[TestClient, Rig]) -> None:
    """Whatever a person changed: the number of entries goes up by exactly the number of changes that worked."""
    client, rig = web
    row = dead_letter(rig)
    before = len(rig.rows("SELECT 1 FROM audit"))
    worked = 0
    for method, path, body in [
        ("POST", f"/api/messages/{row['id']}/close", {"changes": row["changes"], "reason": "settled"}),
        ("POST", f"/api/messages/{row['id']}/replay", {"changes": row["changes"], "reason": "too late"}),
        ("PUT", "/api/mappings", {"kind": "unit", "source": "MTR", "target": None, "version": 1, "reason": "unused"}),
        ("PUT", "/api/mappings", {"kind": "unit", "source": "MTR", "target": None, "version": 1, "reason": "twice"}),
    ]:
        worked += client.request(method, path, headers=as_role("operator"), json=body).status_code == 200
    assert worked == 2
    assert len(rig.rows("SELECT 1 FROM audit")) == before + worked


# What the page is given ----------------------------------------------------------------------------------------------


def test_the_overview_says_how_far_each_delivery_is(web: tuple[TestClient, Rig]) -> None:
    client, rig = web
    dead_letter(rig)
    rig.erp.create("80002", items(("104712", "5", "PCE")))
    rig.erp.create("80003", items(("104712", "5", "PCE")))
    rig.erp.delete("80003")
    rig.settle()
    rig.warehouse.ship("ERPCLNT800-0000080002")
    rig.warehouse.adjust("104712", "1", "EA", "damaged")
    rig.settle()
    found = client.get("/api/overview", headers=as_role("viewer")).json()
    lines = {line["title"]: line for line in found["lines"]}
    assert found["counts"] == {"attention": 1, "moving": 0, "done": 3}
    assert [stop["state"] for stop in lines["0000080001"]["stops"]] == ["done", "done", "stuck", "ahead", "ahead"]
    assert "not known in this warehouse" in lines["0000080001"]["says"]
    assert [stop["state"] for stop in lines["0000080002"]["stops"]] == ["done"] * 5
    assert [stop["name"] for stop in lines["0000080003"]["stops"]] == ["ERP", "Translated", "Cancelled"]
    assert lines["ADJ-0001"]["group"] == "done"


def test_a_message_shows_what_came_in_and_what_goes_out(web: tuple[TestClient, Rig]) -> None:
    client, rig = web
    row = dead_letter(rig)
    found = client.get(f"/api/messages/{row['id']}", headers=as_role("viewer")).json()
    assert found["source"].startswith("<?xml") and json.loads(found["request"])["lines"][0]["sku"] == "104711"
    assert [entry["status"] for entry in found["trace"] if entry["status"]] == ["06", "17"]
    assert found["statuses"] == [{"status": "17", "state": "done"}]
    assert client.get("/api/messages/999", headers=as_role("viewer")).status_code == 404


def test_status_records_that_did_not_get_through_can_be_found_and_sent_again(web: tuple[TestClient, Rig]) -> None:
    client, rig = web
    rig.erp.misbehave("POST /status", "error", times=6)
    rig.erp.create("80001", items(("104711", "5", "PCE")))
    rig.settle()
    lost = client.get("/api/overview", headers=as_role("viewer")).json()["status_undelivered"]
    assert lost["n"] == 1 and rig.statuses() == ["01", "03"]
    found = client.get(f"/api/messages/{lost['first']}", headers=as_role("viewer")).json()
    assert found["kind"] == "status" and "EDI_DS40" in found["request"]
    body = {"changes": found["changes"], "reason": "the ERP is back"}
    assert (
        client.post(f"/api/messages/{lost['first']}/replay", headers=as_role("operator"), json=body).status_code == 200
    )
    rig.settle()
    assert rig.statuses() == ["01", "03", "12"]


@pytest.mark.parametrize("number", ["0", "-1", "99999999999999999999999", "1.5", "x", "1%00"])
def test_odd_message_numbers(web: tuple[TestClient, Rig], number: str) -> None:
    client, _ = web
    assert client.get(f"/api/messages/{number}", headers=as_role("viewer")).status_code == 422


def test_the_reconciliation_and_a_side_that_is_down(web: tuple[TestClient, Rig]) -> None:
    client, rig = web
    dead_letter(rig)
    found = client.get("/api/reconciliation", headers=as_role("viewer")).json()
    assert found["differences"] == 1 and found["lines"][0]["verdict"] == "not_at_warehouse"
    rig.warehouse.misbehave("GET", "error")
    assert client.get("/api/reconciliation", headers=as_role("viewer")).status_code == 502
