"""Requests to the two systems outside, and what an answer, or none, means for the message.

The difference that matters is between "no" and "don't know". A refused connection or a 422 is a no. A timeout, a broken
connection or a 500 is not: the receiver may have done what it was asked and only failed to say so.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

import httpx

from .faults import point
from .settings import Settings

MOST_ANSWER = 100_000  # bytes that are read of an answer


@dataclass(frozen=True)
class Answer:
    ok: bool
    text: str
    unknown: bool = False  # the request may have been carried out
    final: bool = False  # trying the same again would get the same answer
    wait: float = 0  # seconds the receiver asked to wait


class Outside:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        # Redirects are not followed: they would carry the token to wherever the answer points.
        self.http = httpx.Client(timeout=settings.timeout_seconds, transport=transport, trust_env=False)

    def close(self) -> None:
        self.http.close()

    def order(self, reference: str, request: dict[str, Any]) -> Answer:
        """Puts an order at the warehouse into the state of this revision. Says the same thing however often it runs."""
        url = f"{self.settings.warehouse_url}/v1/orders/{quote(reference, safe='')}"
        body = json.dumps(request, ensure_ascii=False).encode()
        found, answer = self.call("order", "PUT", url, self.settings.warehouse_token, body, "application/json", {})
        if not answer.ok:
            return answer
        if found.get("order") != reference or found.get("revision") != request["revision"]:
            return Answer(False, "The warehouse's answer is not about this order", unknown=True)
        number = str(found.get("warehouse_order", ""))[:40]
        return Answer(True, f"The warehouse has the order as {number}, revision {request['revision']}")

    def idoc(self, kind: str, message_id: str, document: str) -> Answer:
        url, token = f"{self.settings.erp_url}/idocs", self.settings.erp_token
        headers = {"SapMessageId": message_id}
        found, answer = self.call(kind, "POST", url, token, document.encode(), "application/xml", headers)
        if not answer.ok:
            return answer
        number = str(found.get("docnum", ""))
        if not (number.isascii() and number.isdigit()):
            return Answer(False, "The ERP's answer does not name an IDoc", unknown=True)
        return Answer(True, f"The ERP has it as IDoc {number[:16]}")

    def status(self, message_id: str, record: str) -> Answer:
        url, token = f"{self.settings.erp_url}/status", self.settings.erp_token
        headers = {"SapMessageId": message_id}
        _, answer = self.call("status", "POST", url, token, record.encode(), "text/plain; charset=utf-8", headers)
        return Answer(True, "The ERP has the status") if answer.ok else answer

    def fetch(self, side: str, path: str) -> Any:
        """Reads a list for the reconciliation."""
        erp = side == "erp"
        url = f"{self.settings.erp_url if erp else self.settings.warehouse_url}{path}"
        token = self.settings.erp_token if erp else self.settings.warehouse_token
        answer = self.http.get(url, headers={"Authorization": f"Bearer {token}"})
        answer.raise_for_status()
        return answer.json()

    def call(
        self, name: str, method: str, url: str, token: str, body: bytes, content_type: str, headers: dict[str, str]
    ) -> tuple[dict[str, Any], Answer]:
        headers = {"Authorization": f"Bearer {token}", "Content-Type": content_type, **headers}
        point(f"{name}, about to be sent")
        try:
            with self.http.stream(method, url, content=body, headers=headers) as response:
                text = b""
                for part in response.iter_bytes():
                    text += part
                    if len(text) > MOST_ANSWER:
                        break
        except (httpx.ConnectError, httpx.ConnectTimeout):
            return {}, Answer(False, "No connection")
        except httpx.TimeoutException:
            return {}, Answer(False, f"No answer within {self.settings.timeout_seconds:g} seconds", unknown=True)
        except httpx.HTTPError:
            return {}, Answer(False, "The connection broke before the answer", unknown=True)
        point(f"{name}, answered")
        try:
            found = json.loads(text)
        except ValueError:
            found = None
        found = found if isinstance(found, dict) else {}
        code = response.status_code
        if response.is_success:
            if not found:
                return {}, Answer(False, f"Answer {code} without the content it should have", unknown=True)
            return found, Answer(True, "")
        reason = f"Answer {code}"
        if isinstance(found.get("error"), str):
            reason += f": {printable(found['error'])}"
        if code in (408, 425, 429, 503):
            wait = response.headers.get("Retry-After", "")
            return {}, Answer(
                False, reason, unknown=code == 408, wait=float(wait) if wait.isascii() and wait.isdigit() else 0
            )
        if code >= 500 or code < 400:
            return {}, Answer(False, reason, unknown=True)
        # 401 and 403 are settings that somebody will correct; the message itself is not refused.
        return {}, Answer(False, reason, final=code not in (401, 403))


def printable(text: str) -> str:
    return "".join(character if character.isprintable() else " " for character in text)[:300]
