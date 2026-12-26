"""Value mappings, and the translation of a shipping order into the warehouse's terms and of its answer back.

Quantities are exact fractions from end to end. What three decimals cannot hold is not rounded; it goes to a person.
"""

from __future__ import annotations

import json
import tomllib
from collections import defaultdict
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Any

from .documents import Movement, NotExact, Shipped, ShippingOrder, exact
from .idoc import layout
from .store import Reader, Transaction, as_json

KINDS: dict[str, tuple[str, ...]] = {
    "site": ("site",),
    "warehouse": ("warehouse",),
    "unit": ("unit", "factor"),
    "movement": ("gm_code", "move_type"),
}
NAMES = {
    "site": "plant and storage location",
    "warehouse": "warehouse number",
    "unit": "unit",
    "movement": "stock correction",
}


class NeedsPerson(Exception):
    """The message cannot go on without a decision or a change that only a person can make."""


def check(kind: str, source: str, target: dict[str, Any]) -> dict[str, str]:
    """A mapping entry in its stored form, or a ValueError that says what is wrong with it."""
    if kind not in KINDS:
        raise ValueError(f"there is no mapping called {kind!r}")
    if not source or len(source) > 40 or not source.isprintable() or source != source.strip():
        raise ValueError("the ERP's value must have 1 to 40 characters and no blanks around it")
    if set(target) != set(KINDS[kind]):
        raise ValueError(f"needs exactly these values: {', '.join(KINDS[kind])}")
    clean: dict[str, str] = {}
    for name, value in target.items():
        if not isinstance(value, str) or not value or len(value) > 40 or not value.isprintable():
            raise ValueError(f"{name} must be text of 1 to 40 characters")
        if value != value.strip():
            raise ValueError(f"{name} has blanks around it")
        clean[name] = value
    if kind == "unit":
        factor_of(clean["factor"])
    if kind == "movement" and not (len(clean["gm_code"]) == 2 and len(clean["move_type"]) == 3):
        raise ValueError("gm_code has 2 characters and move_type has 3")
    return clean


def factor_of(text: str) -> Fraction:
    try:
        factor = Fraction(text)
    except (ValueError, ZeroDivisionError):
        raise ValueError(f"factor {text!r} is not a number such as 1000, 0.5 or 1/12") from None
    if not 0 < factor <= 10**9 or factor.denominator > 10**9:
        raise ValueError("factor must be above 0 and at most 1,000,000,000")
    return factor


def load(file: str, tx: Transaction) -> None:
    """Fills an empty mapping table from the file."""
    if tx.row("SELECT 1 FROM mappings LIMIT 1"):
        return
    tables = tomllib.loads(Path(file).read_text(encoding="utf-8"))
    for kind, entries in tables.items():
        for source, target in entries.items():
            tx.insert("mappings", kind=kind, source=source, target=as_json(check(kind, source, target)), version=1)


def look_up(db: Reader, kind: str, source: str) -> dict[str, str]:
    row = db.row("SELECT target FROM mappings WHERE kind = ? AND source = ?", kind, source)
    if row is None:
        shown = source if source.strip("/") else "(empty)"
        raise NeedsPerson(f"No mapping for the {NAMES[kind]} {shown}")
    return dict(json.loads(row["target"]))


def look_up_backwards(db: Reader, kind: str, name: str, value: str) -> tuple[str, dict[str, str]]:
    """The ERP's value for one of the warehouse's. It must be the only one."""
    found = []
    for row in db.rows("SELECT source, target FROM mappings WHERE kind = ? ORDER BY source", kind):
        target = json.loads(row["target"])
        if target[name] == value:
            found.append((row["source"], target))
    if len(found) != 1:
        many = f"{len(found)} mappings lead" if found else "no mapping leads"
        raise NeedsPerson(f"For the {NAMES[kind]}, {many} to the warehouse's value {value}")
    return found[0]


# Materials: the ERP writes a number with leading zeros up to 18 places, the warehouse without -------------------------


def sku_of(material: str) -> str:
    return (material.lstrip("0") or "0") if material.isascii() and material.isdigit() else material


def material_of(sku: str) -> str:
    return sku.zfill(18) if sku.isascii() and sku.isdigit() else sku


# To the warehouse ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Translated:
    body: dict[str, Any]  # the request, without its revision
    basis: dict[str, Any]  # per line: the unit and factor that were used, and the ERP's quantities


def to_warehouse(db: Reader, order: ShippingOrder) -> Translated:
    if order.function == layout.DELETE:
        return Translated({"status": "cancelled", "lines": []}, {})
    if order.unsupported:
        raise NeedsPerson(f"Not covered: {order.unsupported}")
    missing = []
    lines, basis = [], {}

    def mapped(kind: str, source: str) -> dict[str, str]:
        try:
            return look_up(db, kind, source)
        except NeedsPerson as reason:
            if str(reason) not in missing:
                missing.append(str(reason))
            return dict.fromkeys(KINDS[kind], "1")

    warehouse = mapped("warehouse", order.warehouse)["warehouse"]
    for item in order.items:
        site = mapped("site", f"{item.plant}/{item.storage_location}")["site"]
        unit = mapped("unit", item.base_unit)
        try:
            quantity = exact(Fraction(item.base_quantity) * factor_of(unit["factor"]))
        except NotExact as problem:
            raise NeedsPerson(f"Item {item.number}: in {unit['unit']}, {problem}") from None
        lines.append(
            {
                "line": item.number,
                "site": site,
                "sku": sku_of(item.material),
                "description": item.text,
                "batch": item.batch,
                "quantity": quantity,
                "unit": unit["unit"],
            }
        )
        basis[item.number] = {
            "unit": unit["unit"],
            "factor": unit["factor"],
            "base_quantity": item.base_quantity,
            "base_unit": item.base_unit,
            "sales_quantity": item.sales_quantity,
            "sales_unit": item.sales_unit,
        }
    if missing:
        raise NeedsPerson(". ".join(missing))
    date = order.planned_goods_issue
    body = {
        "status": "open",
        "warehouse": warehouse,
        "planned_goods_issue": f"{date[:4]}-{date[4:6]}-{date[6:]}" if date else None,
        "ship_to": order.ship_to,
        "lines": lines,
    }
    check_totals(order, body, basis)
    return Translated(body, basis)


def check_totals(order: ShippingOrder, body: dict[str, Any], basis: dict[str, Any]) -> None:
    """Counts again, from the finished request: as many lines as items, and the same total for every unit."""
    before: dict[str, Fraction] = defaultdict(Fraction)
    after: dict[str, Fraction] = defaultdict(Fraction)
    for item in order.items:
        before[item.base_unit] += Fraction(item.base_quantity)
    for line in body["lines"]:
        used = basis[line["line"]]
        after[used["base_unit"]] += Fraction(line["quantity"]) / Fraction(used["factor"])
    if len(body["lines"]) != len(order.items) or before != after:
        raise RuntimeError(f"The totals of delivery {order.delivery} changed in translation: {before} to {after}")


# Back to the ERP -----------------------------------------------------------------------------------------------------


def to_erp(
    order: dict[str, Any], request: dict[str, Any], basis: dict[str, Any], lines: list[dict], expected: dict[str, str]
) -> list[Shipped]:
    """The shipped quantities in the units the ERP asked in.

    `order` and `request` are the version the warehouse has shipped. `expected` is what the ERP has in the delivery now:
    if it was changed in the meantime, the quantity has to be marked as different although the warehouse shipped all.
    """
    items = {item["number"]: item for item in order["items"]}
    asked = {line["line"]: line for line in request["lines"]}
    if len({line["line"] for line in lines}) != len(lines):
        raise NeedsPerson("The warehouse confirms one line twice")
    if unknown := {line["line"] for line in lines} - set(asked):
        raise NeedsPerson(f"The warehouse confirms line {min(unknown)}, which was not ordered")
    if silent := set(asked) - {line["line"] for line in lines}:
        raise NeedsPerson(f"The warehouse says nothing about line {min(silent)}")
    shipped = []
    for line in lines:
        number = line["line"]
        item, wanted, used = items[number], asked[number], basis[number]
        for name, called in (("sku", "article"), ("unit", "unit"), ("batch", "batch")):
            if line[name] != wanted[name]:
                told = f"{called} {line[name] or '(none)'} instead of {wanted[name] or '(none)'}"
                raise NeedsPerson(f"Line {number}: the warehouse confirms {told}")
        quantity = Fraction(line["quantity"])
        if quantity > Fraction(wanted["quantity"]):
            raise NeedsPerson(f"Line {number}: {line['quantity']} shipped, but only {wanted['quantity']} ordered")
        base = quantity / factor_of(used["factor"])
        sales = base * Fraction(used["sales_quantity"]) / Fraction(used["base_quantity"])
        try:
            text = exact(sales)
        except NotExact as problem:
            raise NeedsPerson(f"Line {number}: in {used['sales_unit']}, {problem}") from None
        changed = Fraction(text) != Fraction(expected.get(number, "0"))
        shipped.append(Shipped(number, item["material"], item["batch"], text, used["sales_unit"], changed))
    if not any(Fraction(line.quantity) for line in shipped):
        raise NeedsPerson("The warehouse shipped nothing, so there is no goods issue to post")
    return sorted(shipped, key=lambda line: line.item)


def to_movement(db: Reader, event: dict[str, Any]) -> Movement:
    place, _ = look_up_backwards(db, "site", "site", event["site"])
    base_unit, unit = look_up_backwards(db, "unit", "unit", event["unit"])
    kind = look_up(db, "movement", event["reason"])
    plant, _, storage_location = place.partition("/")
    try:
        quantity = exact(Fraction(event["quantity"]) / factor_of(unit["factor"]))
    except NotExact as problem:
        raise NeedsPerson(f"In {base_unit}, {problem}") from None
    return Movement(
        material=material_of(event["sku"]),
        plant=plant,
        storage_location=storage_location,
        batch=event["batch"],
        code=kind["gm_code"],
        movement_type=kind["move_type"],
        quantity=quantity,
        unit=base_unit,
    )
