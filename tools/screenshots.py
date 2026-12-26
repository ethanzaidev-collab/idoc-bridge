"""Takes the pictures for the README from a running demo.

    python -m demo > var/demo.log          # in another terminal; wait until it says where the page is
    python tools/screenshots.py var/demo.log docs/images

Needs Playwright and an installed Chrome.
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from playwright.sync_api import Page, sync_playwright

URL = "http://127.0.0.1:8320"


def sign_in(page: Page, token: str) -> None:
    page.goto(URL)
    page.locator("input[type=password]").fill(token)
    page.get_by_role("button", name="Sign in").click()
    page.locator(".track").first.wait_for()


def main(log: str, target: str) -> None:
    text = Path(log).read_text(encoding="utf-8")
    found = re.search(r"dana, may change things\s+(\S+)", text)
    if not found:
        raise SystemExit("There is no token in that log. Has the story ended yet?")
    out = Path(target)
    out.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(channel="chrome")
        page = browser.new_page(viewport={"width": 1440, "height": 900}, device_scale_factor=2)
        problems: list[str] = []
        page.on("console", lambda one: problems.append(one.text) if one.type == "error" else None)
        page.on("pageerror", lambda error: problems.append(str(error)))

        def picture(name: str) -> None:
            page.mouse.move(720, 5)  # so that no line is highlighted
            page.wait_for_timeout(700)  # for the end of transitions
            page.screenshot(path=out / f"{name}.png")

        page.goto(URL)
        page.locator("input[type=password]").wait_for()
        picture("sign_in")
        sign_in(page, found[1])
        picture("deliveries")
        page.get_by_text("80009", exact=True).click()
        page.get_by_role("button", name="Send again").wait_for()
        picture("dead_letter")
        page.get_by_role("button", name="Send again").click()
        page.locator("textarea").fill("The warehouse is back since 9:40")
        picture("send_again")
        page.get_by_role("button", name="Cancel").click()
        for name in ("Reconciliation", "Mappings", "Refused input", "Audit trail"):
            page.get_by_role("tab", name=name).click()
            picture(name.lower().replace(" ", "_"))
        browser.close()
    print("\n".join(problems) or "No errors on the console")


if __name__ == "__main__":
    main(*sys.argv[1:3])
