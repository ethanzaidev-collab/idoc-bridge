"""What the IDocs mean: a shipping order read from one, a shipping confirmation or a goods movement written as one."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from fractions import Fraction

from .idoc import Idoc, IdocError, Problem, Segment, layout
from .idoc.model import show

QUANTITY = re.compile(r"\d{1,11}(\.\d{1,3})?", re.ASCII)


@dataclass(frozen=True)
class Item:
    """One delivery item. Quantities are in the ERP's units, as text exactly as they were sent."""

    number: str
    material: str
    text: str
    plant: str
    storage_location: str
    batch: str
    sales_quantity: str  # LFIMG in VRKME
    sales_unit: str
    base_quantity: str  # LGMNG in MEINS
    base_unit: str


@dataclass(frozen=True)
class ShippingOrder:
    client: str
    sender: str
    receiver: str
    number: str  # of the IDoc
    created: str  # YYYYMMDDhhmmss
    delivery: str
    function: str  # ORI, CHA or DEL
    warehouse: str  # LGNUM
    planned_goods_issue: str
    ship_to: dict[str, str]
    items: list[Item] = field(default_factory=list)
    unsupported: str = ""  # a reason why a person has to look, for content the subset does not cover

    @property
    def order_key(self) -> str:
        """The place of this message among all messages about one delivery: when it was created, then its number."""
        return f"{self.created}-{self.number}"


def shipping_order(idoc: Idoc, partner: str) -> ShippingOrder:
    """Reads a shipping order. Everything that is missing or malformed is reported at once, with its place."""
    problems: list[Problem] = []
    control = idoc.control

    def wrong(segment: Segment | None, name: str, reason: str) -> None:
        around = segment or idoc
        where = around.places.get(name, around.where)
        path = f"{segment.path if segment else layout.CONTROL_NAME}/{name}"
        problems.append(Problem(where, path, reason))

    def need(segment: Segment, name: str) -> str:
        if not segment.get(name):
            wrong(segment, name, "is missing")
        return segment.get(name)

    def expect(name: str, value: str, why: str) -> None:
        if control.get(name, "") != value:
            wrong(None, name, f"must be {value} ({why}), but is {show(control.get(name, ''))}")

    message, basic, direction = layout.SHIPPING_ORDER
    expect("MESTYP", message, "shipping order")
    expect("IDOCTYP", basic, "the basic type read here")
    expect("DIRECT", direction, "outbound, seen from the ERP")
    expect("RCVPRN", partner, "this bridge")
    if control.get("TEST"):
        wrong(None, "TEST", "a test IDoc is not passed on to a real warehouse")
    if not re.fullmatch(r"\d{1,16}", control.get("DOCNUM", ""), re.ASCII):
        wrong(None, "DOCNUM", f"{show(control.get('DOCNUM', ''))} is not an IDoc number")
    if not re.fullmatch(r"\d{3}", control.get("MANDT", ""), re.ASCII):
        wrong(None, "MANDT", f"{show(control.get('MANDT', ''))} is not a client")
    if not re.fullmatch(r"[A-Z0-9_]{1,10}", control.get("SNDPRN", "")):
        wrong(None, "SNDPRN", f"{show(control.get('SNDPRN', ''))} is not a partner number")
    created = control.get("CREDAT", "") + control.get("CRETIM", "")
    if not is_time(created, "%Y%m%d%H%M%S", 14):
        wrong(None, "CREDAT", f"date and time of creation {show(created)} are not YYYYMMDD and HHMMSS")
    if problems:
        raise IdocError(problems)

    header = idoc.segments[0]
    delivery = need(header, "VBELN")
    if delivery and not re.fullmatch(r"[A-Z0-9]{1,10}", delivery):
        wrong(header, "VBELN", f"{show(delivery)} is not a delivery number")
    functions = [segment.get("QUALF") for segment in header.all("E1EDL18")]
    known = [value for value in functions if value in (layout.ORIGINAL, layout.CHANGE, layout.DELETE)]
    if len(known) != 1:
        found = ", ".join(show(value) for value in functions) or "none"
        wrong(header, "E1EDL18/QUALF", f"expected exactly one of ORI, CHA and DEL, found {found}")
    function = known[0] if known else ""

    planned = ""
    if (date := header.first("E1EDT13", QUALF=layout.GOODS_ISSUE_DATE)) is not None:
        planned = date.get("NTANF")
        if planned.strip("0") and not is_time(planned, "%Y%m%d", 8):
            wrong(date, "NTANF", f"{show(planned)} is not a date YYYYMMDD")
        planned = planned if planned.strip("0") else ""

    ship_to = {}
    if (partner_segment := header.first("E1ADRM1", PARTNER_Q=layout.SHIP_TO)) is not None:
        names = {
            "id": "PARTNER_ID",
            "name": "NAME1",
            "street": "STREET1",
            "postal_code": "POSTL_COD1",
            "city": "CITY1",
            "country": "COUNTRY1",
        }
        ship_to = {ours: partner_segment.get(theirs) for ours, theirs in names.items()}
    elif function != layout.DELETE:
        wrong(header, "E1ADRM1", "there is no ship-to party (PARTNER_Q = WE)")

    unsupported = ""
    items: list[Item] = []
    for segment in header.all("E1EDL24"):
        item = Item(
            number=need(segment, "POSNR"),
            material=need(segment, "MATNR"),
            text=segment.get("ARKTX"),
            plant=need(segment, "WERKS"),
            storage_location=segment.get("LGORT"),
            batch=segment.get("CHARG"),
            sales_quantity=need(segment, "LFIMG").strip(),
            sales_unit=need(segment, "VRKME"),
            base_quantity=need(segment, "LGMNG").strip(),
            base_unit=need(segment, "MEINS"),
        )
        for name, value in (("LFIMG", item.sales_quantity), ("LGMNG", item.base_quantity)):
            if value and not QUANTITY.fullmatch(value):
                wrong(segment, name, f"{show(value)} is not a quantity with up to 3 decimals")
            elif value and Decimal(value) == 0 and not unsupported:
                unsupported = f"item {item.number} has the quantity 0, which may be the main item of a batch split"
        if item.number and not re.fullmatch(r"\d{1,6}", item.number, re.ASCII):
            wrong(segment, "POSNR", f"{show(item.number)} is not an item number")
        if any(item.number == other.number for other in items):
            wrong(segment, "POSNR", f"item {item.number} appears twice")
        if segment.get("HIPOS").strip("0"):
            unsupported = f"item {item.number} belongs to item {segment.get('HIPOS')} (batch split or hierarchy)"
        items.append(item)
    if not items and function in (layout.ORIGINAL, layout.CHANGE):
        wrong(header, "E1EDL24", "a new or changed delivery needs at least one item")
    if problems:
        raise IdocError(problems)
    return ShippingOrder(
        client=control["MANDT"],
        sender=control["SNDPRN"],
        receiver=control["RCVPRN"],
        number=control["DOCNUM"].zfill(16),
        created=created,
        delivery=delivery,
        function=function,
        warehouse=header.get("LGNUM"),
        planned_goods_issue=planned,
        ship_to=ship_to,
        items=items,
        unsupported=unsupported,
    )


def is_time(text: str, pattern: str, length: int) -> bool:
    if len(text) != length or not (text.isascii() and text.isdigit()):
        return False
    try:
        return datetime.strptime(text, pattern).year >= 1900
    except ValueError:
        return False


# Quantities ----------------------------------------------------------------------------------------------------------


class NotExact(ValueError):
    """A quantity that three decimals cannot hold. Rounding it would change what was shipped."""


def exact(quantity: Fraction) -> str:
    """The number with as few decimals as it needs, or NotExact if three are not enough."""
    thousandths = quantity * 1000
    if thousandths.denominator != 1:
        raise NotExact(f"{quantity.numerator}/{quantity.denominator} has no exact form with 3 decimals")
    text = str(Decimal(thousandths.numerator).scaleb(-3))
    return text.rstrip("0").rstrip(".") if "." in text else text


def for_idoc(quantity: str) -> str:
    """The way quantities look in an IDoc: always three decimals."""
    return f"{Decimal(quantity):.3f}"


# Writing -------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Shipped:
    item: str
    material: str
    batch: str
    quantity: str  # in the sales unit
    unit: str
    changed: bool  # it is not what was ordered


def control_record(kind: tuple[str, str, str], number: str, at: datetime, client: str, us: str, them: str) -> dict:
    message, basic, direction = kind
    return {
        "TABNAM": layout.CONTROL_NAME,
        "MANDT": client,
        "DOCNUM": number,
        "DIRECT": direction,
        "IDOCTYP": basic,
        "MESTYP": message,
        "SNDPOR": us,
        "SNDPRT": "LS",
        "SNDPRN": us,
        "RCVPOR": them,
        "RCVPRT": "LS",
        "RCVPRN": them,
        "CREDAT": at.strftime("%Y%m%d"),
        "CRETIM": at.strftime("%H%M%S"),
    }


def shipping_confirmation(control: dict[str, str], delivery: str, shipped_at: datetime, lines: list[Shipped]) -> Idoc:
    """SHPCON: post the goods issue of the delivery, with the quantities that really left."""
    kinds = layout.DELIVERY
    header = Segment(kinds["E1EDL20"], values={"VBELN": delivery})
    header.add("E1EDL18", QUALF=layout.POST_GOODS_ISSUE)
    header.add(
        "E1EDT13",
        QUALF=layout.GOODS_ISSUE_DATE,
        ISDD=shipped_at.strftime("%Y%m%d"),
        ISDZ=shipped_at.strftime("%H%M%S"),
    )
    for line in lines:
        item = header.add(
            "E1EDL24",
            POSNR=line.item,
            MATNR=line.material,
            CHARG=line.batch,
            LFIMG=for_idoc(line.quantity),
            VRKME=line.unit,
        )
        if line.changed:
            item.add("E1EDL19", QUALF=layout.CHANGE_QUANTITY)
    return Idoc(control=control, segments=[header])


@dataclass(frozen=True)
class Movement:
    material: str
    plant: str
    storage_location: str
    batch: str
    code: str  # GM_CODE
    movement_type: str
    quantity: str
    unit: str


def goods_movement(control: dict[str, str], posted_at: datetime, reference: str, movement: Movement) -> Idoc:
    """MBGMCR: a stock correction the warehouse reports, for example goods that were found damaged."""
    root = Segment(layout.GOODS_MOVEMENT["E1MBGMCR"])
    day = posted_at.strftime("%Y%m%d")
    root.add("E1BP2017_GM_HEAD_01", PSTNG_DATE=day, DOC_DATE=day, REF_DOC_NO=reference)
    root.add("E1BP2017_GM_CODE", GM_CODE=movement.code)
    root.add(
        "E1BP2017_GM_ITEM_CREATE",
        MATERIAL=movement.material,
        PLANT=movement.plant,
        STGE_LOC=movement.storage_location,
        BATCH=movement.batch,
        MOVE_TYPE=movement.movement_type,
        ENTRY_QNT=for_idoc(movement.quantity),
        ENTRY_UOM_ISO=movement.unit,
    )
    return Idoc(control=control, segments=[root])
