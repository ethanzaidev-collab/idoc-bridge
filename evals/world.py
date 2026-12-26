"""Both stand-ins together with a carrier that hands their messages to the bridge until it has taken them.

An ERP keeps an IDoc until its port has got rid of it, and a warehouse keeps an event until it has been acknowledged.
Both of that is what the carrier does here; without it, no bridge could promise anything.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

import httpx

from mocks.common import Mock
from mocks.erp import Erp
from mocks.warehouse import Warehouse

START = datetime(2026, 12, 28, 8, 0, tzinfo=UTC)
ERP_TOKEN, WAREHOUSE_TOKEN = "erp-side-test-token", "warehouse-side-test-token"


class World:
    def __init__(self) -> None:
        self.erp = Erp(ERP_TOKEN, START)
        self.warehouse = Warehouse(WAREHOUSE_TOKEN, START)

    def find(self, path: str) -> tuple[Mock, str]:
        """/erp/idocs is /idocs of the ERP."""
        side, _, rest = path.lstrip("/").partition("/")
        return (self.erp if side == "erp" else self.warehouse), "/" + rest

    def carry(self, post: Callable[[str, bytes, str], int], repeats: int = 1) -> bool:
        """One round: everything that waits is handed over. Returns whether anything was waiting.

        `post` takes a path, a body and who sends it, and returns the HTTP status, or 0 if there was no answer.
        """
        idocs, events = self.erp.pending(), self.warehouse.pending()
        for one in idocs:
            for _ in range(repeats):
                code = post("/idocs", one["payload"], "erp")
            self.erp.handed_over(one["docnum"], code == 202)
        for one in events:
            body = httpx.Request("POST", "http://x", json=one["event"]).content
            for _ in range(repeats):
                code = post("/warehouse/events", body, "warehouse")
            self.warehouse.handed_over(one["event"]["event_id"], code == 202)
        return bool(idocs or events)


class Direct(httpx.BaseTransport):
    """Requests of the bridge go straight to the stand-ins, without a socket. What goes wrong looks the same to it."""

    def __init__(self, world: World):
        self.world = world
        self.down = False

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        url = urlsplit(str(request.url))
        mock, path = self.world.find(url.path)
        headers = {name.lower(): value for name, value in request.headers.items()}
        reply = mock.handle(request.method, path, headers, request.read())
        if reply.fault in ("lost", "cut", "hold"):
            raise httpx.RemoteProtocolError("closed", request=request)
        if reply.fault == "slow":
            raise httpx.ReadTimeout("slow", request=request)
        return httpx.Response(reply.code, content=reply.raw(), headers=reply.headers, request=request)


ERP_URL, WAREHOUSE_URL = "http://outside.example/erp", "http://outside.example/warehouse"


def items(*specs: tuple[str, str, str] | dict[str, Any]) -> list[dict[str, Any]]:
    """('104711', '5', 'PCE') for an item, or a dictionary for one that needs more."""
    return [
        spec
        if isinstance(spec, dict)
        else {"material": spec[0], "quantity": spec[1], "unit": spec[2], "text": "Article"}
        for spec in specs
    ]
