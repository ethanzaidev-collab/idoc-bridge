"""The page in a real browser, against a real server. Needs the built page, Playwright and Chrome.

python -m pytest -q tests/e2e
"""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from playwright.sync_api import Browser, Page, expect, sync_playwright

from evals.world import items
from idoc_bridge import access
from idoc_bridge.api import create_app
from idoc_bridge.settings import Settings
from tests.conftest import REF, Rig

PORT = 8324
URL = f"http://127.0.0.1:{PORT}"
HOSTILE = '<img src=x onerror="window.hacked=1">'
EVIL = [HOSTILE, "{= window.hacked=1 }", "{i18n>appTitle}", "</textarea><script>window.hacked=1</script>"]

if not Path(Settings().ui, "index.html").exists():
    raise RuntimeError("The page is not built. In ui/: npm ci && npm run build")


@pytest.fixture(scope="module")
def browser() -> Iterator[Browser]:
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        yield browser
        browser.close()


@pytest.fixture
def rig(tmp_path: Any) -> Iterator[Rig]:
    made = Rig(tmp_path, workers=1)
    for role in ("operator", "viewer"):
        access.issue(made.engine.store, f"{role}-user", role, token=f"t-{role}")
    server = uvicorn.Server(uvicorn.Config(create_app(made.engine), port=PORT, log_level="error"))
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    yield made
    server.should_exit = True
    thread.join()
    made.engine.close()


@pytest.fixture
def page(browser: Browser, rig: Rig) -> Iterator[Page]:
    page = browser.new_page(viewport={"width": 1440, "height": 900})
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.on("console", lambda one: errors.append(one.text) if one.type == "error" else None)
    page.goto(URL)
    yield page
    page.close()
    # Chrome remarks on the word "unload" in the library itself; failed requests are what some of these tests are about.
    assert [one for one in errors if "unload" not in one and "Failed to load resource" not in one] == []


def sign_in(page: Page, role: str = "operator") -> None:
    page.locator("input[type=password]").fill(f"t-{role}")
    page.get_by_role("button", name="Sign in").click()
    expect(page.get_by_text(f"{role}-user, {role}")).to_be_visible()


def settle(rig: Rig) -> None:
    rig.carry()
    deadline = time.monotonic() + 10
    while not rig.engine.idle() and time.monotonic() < deadline:
        time.sleep(0.02)


def tab(page: Page, name: str) -> None:
    page.get_by_role("tab", name=name).click()


def test_nobody_looks_without_a_token(page: Page, rig: Rig) -> None:
    rig.erp.create("80001", items(("104711", "5", "PCE")))
    settle(rig)
    page.locator("input[type=password]").fill("wrong")
    page.get_by_role("button", name="Sign in").click()
    expect(page.locator("[id$=token-message-text]")).to_contain_text("This token is not valid")
    expect(page.get_by_text("80001")).to_have_count(0)
    assert page.evaluate("sessionStorage.length") == 0


def test_a_missing_mapping_is_added_and_the_message_sent_again(page: Page, rig: Rig) -> None:
    far = {"material": "104711", "quantity": "5", "unit": "PCE", "plant": "DE03", "storage_location": "0002"}
    rig.erp.create("80001", items(far))
    settle(rig)
    sign_in(page)
    expect(page.locator(".stop-stuck")).to_have_text("Translated: stuck. ")
    tab(page, "Mappings")
    page.locator(".mapping").filter(has_text="Plant / storage location").get_by_role("button", name="Add").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_label("ERP").fill("DE03/0002")
    dialog.get_by_label("Site").fill("BER")
    expect(dialog.get_by_role("button", name="Save")).to_be_disabled()
    dialog.get_by_label("Reason").fill("new storage location")
    dialog.get_by_role("button", name="Save").click()
    expect(page.get_by_role("gridcell", name="DE03/0002")).to_be_visible()

    tab(page, "Deliveries")
    page.get_by_text("80001", exact=True).click()
    page.get_by_role("button", name="Send again").click()
    dialog = page.get_by_role("dialog")
    dialog.get_by_role("textbox").fill("mapping added")
    dialog.get_by_role("button", name="Send again").click()
    expect(page.get_by_text("12 Dispatch OK")).to_be_visible(timeout=15_000)
    expect(page.get_by_role("button", name="Send again")).to_have_count(0)
    assert rig.warehouse.orders[0]["request"]["lines"][0]["site"] == "BER"

    tab(page, "Audit trail")
    expect(page.get_by_role("gridcell", name="mapping added")).to_be_visible()
    expect(page.get_by_role("gridcell", name="new storage location")).to_be_visible()


def test_who_may_only_look_sees_no_button_to_change_anything(page: Page, rig: Rig) -> None:
    rig.warehouse.blocked.add("104711")
    rig.erp.create("80001", items(("104711", "5", "PCE")))
    settle(rig)
    sign_in(page, "viewer")
    page.get_by_text("80001", exact=True).click()
    expect(page.get_by_text("Dead letter")).to_be_visible()
    expect(page.get_by_role("button", name="Send again")).to_have_count(0)
    tab(page, "Mappings")
    expect(page.get_by_text("DE01/0001")).to_be_visible()
    expect(page.get_by_role("button", name="Add")).to_have_count(0)


@pytest.mark.parametrize("text", EVIL)
def test_text_from_outside_stays_text(page: Page, rig: Rig, text: str) -> None:
    """The same hostile text in every place from which it can reach the page."""
    short = text[:40]
    item = {"material": short[:18], "text": short, "quantity": "5", "unit": "PCE"}
    rig.erp.create("80001", items(item), ship_to={"NAME1": short, "CITY1": short})
    rig.warehouse.blocked.add(short[:18])
    settle(rig)
    rig.post("/idocs", f"<DELVRY03>{text}".encode(), "erp")
    rig.engine.set_mapping("site", short, {"site": short}, 0, short, text)
    sign_in(page)
    expect(page.get_by_text(short).first).to_be_visible()
    page.get_by_text("80001", exact=True).click()
    expect(page.locator(".source").first).to_contain_text("E1EDL24")
    for name, place in (("Reconciliation", ".lines"), ("Mappings", ".mapping"), ("Refused input", ".source")):
        tab(page, name)
        expect(page.locator(f"{place}:visible").first).to_be_visible()
    expect(page.locator(".source:visible")).to_contain_text(text)
    tab(page, "Audit trail")
    expect(page.locator(".lines:visible")).to_contain_text(text)
    assert page.evaluate("window.hacked") is None
    assert page.locator("img[src=x]").count() == 0


def test_the_reconciliation_shows_the_difference_and_leads_to_its_cause(page: Page, rig: Rig) -> None:
    rig.erp.create("80001", items(("104711", "1234.5", "PCE")))
    settle(rig)
    rig.warehouse.ship(REF)
    settle(rig)
    rig.warehouse.blocked.add("104712")
    rig.erp.create("80002", items(("104712", "5", "PCE")))
    settle(rig)
    sign_in(page)
    tab(page, "Reconciliation")
    expect(page.get_by_text("1 of 2 lines differ.")).to_be_visible()
    page.get_by_role("switch").click()
    expect(page.get_by_text("Shipped as ordered and posted")).to_have_count(0)
    page.get_by_text("Open message").click()
    expect(page.get_by_role("note").first).to_contain_text("Article 104712 is not known in this warehouse")


def test_a_bridge_that_is_gone_is_reported_and_not_shown_as_an_empty_list(page: Page, rig: Rig) -> None:
    rig.erp.create("80001", items(("104711", "5", "PCE")))
    settle(rig)
    sign_in(page)
    page.route("**/api/overview", lambda route: route.abort())
    expect(page.get_by_text("The bridge does not answer")).to_be_visible(timeout=10_000)
    expect(page.get_by_text("80001", exact=True)).to_be_visible()
    page.unroute("**/api/overview")
    expect(page.get_by_text("The bridge does not answer")).to_have_count(0, timeout=10_000)
