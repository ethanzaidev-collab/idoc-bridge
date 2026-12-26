"""The HTTP interface: the door for the ERP, the door for the warehouse, and what the monitor needs."""

from __future__ import annotations

import json
import threading
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any, Literal

import httpx
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi import Path as PathParameter
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, field_validator
from starlette.middleware.trustedhost import TrustedHostMiddleware

from . import access, views
from .engine import Conflict, Engine, NotNow
from .idoc import IdocError

HEADERS = {
    # The page brings everything along. UI5 sets styles in elements, which is the only thing that has to be allowed.
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; font-src 'self' data:; connect-src 'self'; base-uri 'none'; form-action 'none'; "
    "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "X-Frame-Options": "DENY",
}


# What the warehouse may say ------------------------------------------------------------------------------------------


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


Name = Annotated[str, Field(min_length=1, max_length=64, pattern=r"^[A-Za-z0-9._-]+$")]
Quantity = Annotated[str, Field(pattern=r"^[0-9]{1,11}(\.[0-9]{1,3})?$")]  # text, because JSON numbers are not exact
Short = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[ -~]+$")]
Batch = Annotated[str, Field(max_length=10, pattern=r"^[ -~]*$")]


class EventLine(Strict):
    line: Annotated[str, Field(pattern=r"^[0-9]{1,6}$")]
    sku: Short
    batch: Batch = ""
    quantity: Quantity
    unit: Short


class Event(Strict):
    event_id: Name
    occurred_at: str

    @field_validator("occurred_at")
    @classmethod
    def has_a_zone(cls, text: str) -> str:
        if len(text) > 40 or datetime.fromisoformat(text).tzinfo is None:
            raise ValueError("needs a time zone, for example 2026-12-28T14:05:00+01:00")
        return text


class ShipmentConfirmed(Event):
    type: Literal["shipment.confirmed"]
    order: Name
    revision: Annotated[int, Field(ge=1, le=10**9)]
    shipment_id: Name
    lines: Annotated[list[EventLine], Field(min_length=1, max_length=999)]


class StockAdjusted(Event):
    type: Literal["stock.adjusted"]
    adjustment_id: Annotated[str, Field(min_length=1, max_length=16, pattern=r"^[A-Za-z0-9._-]+$")]
    site: Short
    sku: Annotated[str, Field(min_length=1, max_length=18, pattern=r"^[ -~]+$")]
    batch: Batch = ""
    quantity: Quantity
    unit: Short
    reason: Short


EVENTS: TypeAdapter[ShipmentConfirmed | StockAdjusted] = TypeAdapter(
    Annotated[ShipmentConfirmed | StockAdjusted, Field(discriminator="type")]
)


# What people may ask for ---------------------------------------------------------------------------------------------

Number = Annotated[int, PathParameter(ge=1, le=2**62)]
Reason = Annotated[str, Field(min_length=3, max_length=300)]


class Decision(Strict):
    changes: Annotated[int, Field(ge=0, le=10**12)]  # as shown when the person looked at the message
    reason: Reason


class MappingChange(Strict):
    kind: Annotated[str, Field(max_length=40)]
    source: Annotated[str, Field(max_length=40)]
    target: dict[str, str] | None  # None deletes the entry
    version: Annotated[int, Field(ge=0, le=10**12)]
    reason: Reason


async def read_body(request: Request, most: int) -> bytes:
    """The body, but never more than `most` bytes of it, whatever the header claims."""
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > most:
            raise HTTPException(413, f"More than {most:,} bytes in one transmission")
    return bytes(body)


def needs(right: str) -> Callable[[Request], access.Caller]:
    def check(request: Request) -> access.Caller:
        scheme, _, token = request.headers.get("authorization", "").partition(" ")
        engine: Engine = request.app.state.engine
        caller = access.caller(engine.store, token) if scheme.lower() == "bearer" and token else None
        if caller is None:
            raise HTTPException(401, "A valid token is needed", {"WWW-Authenticate": "Bearer"})
        if not caller.may(right):
            raise HTTPException(403, f"The role {caller.role} may not {right}")
        return caller

    return check


Erp = Annotated[access.Caller, Depends(needs("send idocs"))]
Warehouse = Annotated[access.Caller, Depends(needs("send events"))]
Viewer = Annotated[access.Caller, Depends(needs("look"))]
Operator = Annotated[access.Caller, Depends(needs("change"))]


def create_app(engine: Engine) -> FastAPI:
    stop = threading.Event()

    @asynccontextmanager
    async def life(app: FastAPI) -> AsyncIterator[None]:
        workers = [
            threading.Thread(target=engine.work, args=(stop,), name=f"worker-{number}", daemon=True)
            for number in range(engine.settings.workers)
        ]
        for worker in workers:
            worker.start()
        yield
        stop.set()
        engine.wake.set()
        for worker in workers:
            await run_in_threadpool(worker.join, engine.settings.timeout_seconds + 1)

    app = FastAPI(title="idoc-bridge", lifespan=life, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.engine = engine
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=list(engine.settings.allowed_hosts))

    @app.middleware("http")
    async def headers(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await call_next(request)
        for name, value in HEADERS.items():
            response.headers[name] = value
        if request.url.path.startswith("/api"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(HTTPException)
    async def refused(_: Request, error: HTTPException) -> JSONResponse:
        return JSONResponse({"error": error.detail}, error.status_code, error.headers)

    @app.get("/health")
    def health() -> dict[str, Any]:
        with engine.store.read() as db:
            return {"ok": True, "waiting": db.rows("SELECT state, count(*) AS n FROM messages GROUP BY state")}

    # The two doors

    @app.post("/idocs")
    async def idocs(request: Request, caller: Erp) -> JSONResponse:
        raw = await read_body(request, engine.settings.most_bytes)
        try:
            receipts = await run_in_threadpool(engine.accept_idocs, raw, caller.name, caller.partner)
        except IdocError as error:
            problems = [problem.as_dict() for problem in error.problems]
            return JSONResponse({"error": "Not accepted, nothing was stored", "problems": problems}, 422)
        except Conflict as error:
            raise HTTPException(409, str(error)) from None
        accepted = [{"docnum": receipt.number, "repeat": receipt.repeat} for receipt in receipts]
        return JSONResponse({"accepted": accepted}, 202)

    @app.post("/warehouse/events")
    async def events(request: Request, caller: Warehouse) -> JSONResponse:
        raw = await read_body(request, engine.settings.most_bytes)
        try:
            event = EVENTS.validate_json(raw)
        except ValidationError as error:
            found = error.errors(include_input=False, include_url=False, include_context=False)[:20]
            problems = [{"where": ".".join(str(part) for part in one["loc"]), "reason": one["msg"]} for one in found]
            return JSONResponse({"error": "Not accepted, nothing was stored", "problems": problems}, 422)
        try:
            receipt = await run_in_threadpool(engine.accept_event, event.model_dump())
        except Conflict as error:
            raise HTTPException(409, str(error)) from None
        return JSONResponse({"event_id": receipt.number, "repeat": receipt.repeat}, 202)

    # For the monitor

    @app.get("/api/me")
    def me(caller: Viewer) -> dict[str, Any]:
        return {"name": caller.name, "role": caller.role, "may_change": caller.may("change")}

    @app.get("/api/overview")
    def overview(_: Viewer) -> dict[str, Any]:
        with engine.store.read() as db:
            return views.overview(db)

    @app.get("/api/messages/{number}")
    def message(number: Number, _: Viewer) -> dict[str, Any]:
        with engine.store.read() as db:
            found = views.message(db, number)
        if found is None:
            raise HTTPException(404, "There is no such message")
        return found

    def decide(action: Callable[[int, int, str, str], None], number: int, body: Decision, who: str) -> dict[str, Any]:
        try:
            action(number, body.changes, who, body.reason)
        except KeyError:
            raise HTTPException(404, "There is no such message") from None
        except NotNow as error:
            raise HTTPException(409, str(error)) from None
        return {"done": True}

    @app.post("/api/messages/{number}/replay")
    def replay(number: Number, body: Decision, caller: Operator) -> dict[str, Any]:
        return decide(engine.replay, number, body, caller.name)

    @app.post("/api/messages/{number}/close")
    def close(number: Number, body: Decision, caller: Operator) -> dict[str, Any]:
        return decide(engine.close_message, number, body, caller.name)

    @app.get("/api/mappings")
    def mappings(_: Viewer) -> list[dict[str, Any]]:
        with engine.store.read() as db:
            return views.mappings(db)

    @app.put("/api/mappings")
    def set_mapping(body: MappingChange, caller: Operator) -> dict[str, Any]:
        try:
            engine.set_mapping(body.kind, body.source, body.target, body.version, caller.name, body.reason)
        except ValueError as error:
            raise HTTPException(422, f"Not saved: {error}") from None
        except KeyError:
            raise HTTPException(404, "There is no such mapping") from None
        except NotNow as error:
            raise HTTPException(409, str(error)) from None
        return {"done": True}

    @app.get("/api/reconciliation")
    def reconciliation(_: Viewer) -> dict[str, Any]:
        try:
            return views.reconciliation(engine)
        except (httpx.HTTPError, json.JSONDecodeError, KeyError, TypeError) as error:
            detail = f"One of the two systems did not deliver its list ({type(error).__name__})"
            raise HTTPException(502, detail) from None

    @app.get("/api/audit")
    def audit(_: Viewer) -> list[dict[str, Any]]:
        with engine.store.read() as db:
            return db.rows("SELECT * FROM audit ORDER BY id DESC LIMIT 500")

    @app.get("/api/refused")
    def refused_inputs(_: Viewer) -> list[dict[str, Any]]:
        with engine.store.read() as db:
            return views.refused(db)

    if Path(engine.settings.ui, "index.html").exists():
        app.mount("/", StaticFiles(directory=engine.settings.ui, html=True))
    else:

        @app.get("/")
        def no_page() -> JSONResponse:
            return JSONResponse({"error": "The page is not built. In ui/: npm ci && npm run build"}, 404)

    return app
