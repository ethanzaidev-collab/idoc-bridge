"""A stand-in for the ERP: writes shipping orders as IDocs, takes confirmations, goods movements and status records.

It is a few hundred lines of Python, not an SAP system. It keeps two numbers apart that are easily mixed up: the number
an IDoc has on the way out, and the number an incoming IDoc gets when it is stored here. It recognises a repeated
incoming IDoc by the header SapMessageId, never by its content, which is why the bridge has to send the same ID again.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from typing import Any
from xml.sax.saxutils import escape

from .common import Mock, Reply

SENDER, CLIENT, RECEIVER = "ERPCLNT800", "800", "IDOCBRIDGE"
SHIP_TO = {
    "PARTNER_ID": "0000104711",
    "NAME1": "Karstholm Climbing",
    "STREET1": "Beispielweg 12",
    "POSTL_COD1": "20095",
    "CITY1": "Hamburg",
    "COUNTRY1": "DE",
}

# Offsets in a flat file, written down here a second time and on purpose not shared with the bridge.
CONTROL_AT = {
    "TABNAM": 0, "MANDT": 10, "DOCNUM": 13, "DOCREL": 29, "STATUS": 33, "DIRECT": 35, "OUTMOD": 36, "IDOCTYP": 39,
    "MESTYP": 99, "SNDPOR": 148, "SNDPRT": 158, "SNDPRN": 162, "RCVPOR": 263, "RCVPRT": 273, "RCVPRN": 277,
    "CREDAT": 378, "CRETIM": 386, "SERIAL": 504,
}  # fmt: skip
RECORD_AT = {"SEGNAM": 0, "MANDT": 30, "DOCNUM": 33, "SEGNUM": 49, "PSGNUM": 55}
SEGMENT_AT: dict[str, tuple[str, dict[str, int]]] = {
    "E1EDL20": ("E2EDL20004", {"VBELN": 0, "VSTEL": 10, "VKORG": 14, "LGNUM": 24, "INCO1": 52, "BTGEW": 91}),
    "E1EDL18": ("E2EDL18", {"QUALF": 0}),
    "E1ADRM1": (
        "E2ADRM1001",
        {
            "PARTNER_Q": 0, "PARTNER_ID": 4, "NAME1": 55, "STREET1": 375, "POSTL_COD1": 509, "CITY1": 544,
            "COUNTRY1": 874,
        },
    ),
    "E1EDT13": ("E2EDT13001", {"QUALF": 0, "NTANF": 27, "NTANZ": 35}),
    "E1EDL24": (
        "E2EDL24007",
        {
            "POSNR": 0, "MATNR": 6, "ARKTX": 42, "WERKS": 136, "LGORT": 140, "CHARG": 144, "LFIMG": 176, "VRKME": 191,
            "LGMNG": 194, "MEINS": 209, "HIPOS": 273,
        },
    ),
}  # fmt: skip

Tree = list[tuple[str, dict[str, str], list[Any]]]  # segments: name, fields, children


def put_at(places: dict[str, int], values: dict[str, str], width: int) -> str:
    line = [" "] * width
    for name, value in values.items():
        line[places[name] : places[name] + len(value)] = value
    return "".join(line)


def as_flat(control: dict[str, str], tree: Tree) -> bytes:
    records = [put_at(CONTROL_AT, control, 524)]

    def add(segments: Tree, parent: int) -> None:
        for name, values, children in segments:
            if name not in SEGMENT_AT:
                continue
            definition, places = SEGMENT_AT[name]
            number = len(records)
            header = {
                "SEGNAM": definition,
                "MANDT": control["MANDT"],
                "DOCNUM": control["DOCNUM"],
                "SEGNUM": f"{number:06}",
                "PSGNUM": f"{parent:06}",
            }
            records.append(put_at(RECORD_AT, header, 63) + put_at(places, values, 1000))
            add(children, number)

    add(tree, 0)
    return ("\r\n".join(records) + "\r\n").encode()


def as_xml(control: dict[str, str], tree: Tree) -> bytes:
    lines = []

    def element(depth: int, name: str, values: dict[str, str], children: Tree) -> None:
        lines.append(f'{"  " * depth}<{name} SEGMENT="1">')
        lines.extend(f"{'  ' * depth}  <{key}>{escape(value)}</{key}>" for key, value in values.items() if value)
        for child in children:
            element(depth + 1, *child)
        lines.append(f"{'  ' * depth}</{name}>")

    basic = control["IDOCTYP"]
    element(2, "EDI_DC40", control, [])
    for segment in tree:
        element(2, *segment)
    inside = "\n".join(lines)
    text = f'<?xml version="1.0" encoding="UTF-8"?>\n<{basic}>\n  <IDOC BEGIN="1">\n{inside}\n  </IDOC>\n</{basic}>\n'
    return text.encode()


class Erp(Mock):
    def __init__(self, token: str, start: datetime | None = None, **settings: Any):
        super().__init__(token, **settings)
        self.clock = start or datetime.now(UTC)
        self.numbers = 4711000
        self.inbound_numbers = 9000000
        self.deliveries: dict[str, dict[str, Any]] = {}
        self.outgoing: list[dict[str, Any]] = []  # IDocs on the way to the bridge
        self.incoming: list[dict[str, Any]] = []  # IDocs from the bridge
        self.goods_movements: list[dict[str, Any]] = []
        self.known: dict[str, dict[str, Any]] = {}  # SapMessageId -> the answer given
        self.recognises_repeats = True

    # Out -------------------------------------------------------------------------------------------------------------

    def create(self, number: str, items: list[dict[str, str]], **header: Any) -> dict[str, Any]:
        """A new delivery and its IDoc. Items: item, material, text, quantity and unit, and base_quantity, base_unit."""
        with self.lock:
            delivery = {
                "sender": SENDER,
                "delivery": number.zfill(10),
                "warehouse": header.get("warehouse", "H01"),
                "ship_to": SHIP_TO | header.get("ship_to", {}),
                "planned": header.get("planned", self.clock + timedelta(days=2)),
                "deleted": False,
                "items": [self.item(number, spec) for number, spec in enumerate(items, start=1)],
                "goods_issues": [],
            }
            self.deliveries[delivery["delivery"]] = delivery
            self.send_idoc(delivery, "ORI", header.get("format", "xml"))
            return delivery

    @staticmethod
    def item(number: int, spec: dict[str, str]) -> dict[str, str]:
        quantity, unit = spec["quantity"], spec.get("unit", "PCE")
        return {
            "item": f"{number * 10:06}",
            "material": spec["material"].zfill(18) if spec["material"].isdigit() else spec["material"],
            "text": spec.get("text", ""),
            "plant": spec.get("plant", "DE01"),
            "storage_location": spec.get("storage_location", "0001"),
            "batch": spec.get("batch", ""),
            "parent": spec.get("parent", ""),
            "sales_quantity": quantity,
            "sales_unit": unit,
            "quantity": spec.get("base_quantity", quantity),
            "unit": spec.get("base_unit", unit),
        }

    def change(self, number: str, quantities: dict[str, tuple[str, str]], format: str = "xml") -> None:
        """New quantities per item, in the sales unit and in the base unit."""
        with self.lock:
            delivery = self.deliveries[number.zfill(10)]
            for item in delivery["items"]:
                if item["item"] in quantities:
                    item["sales_quantity"], item["quantity"] = quantities[item["item"]]
            self.send_idoc(delivery, "CHA", format)

    def delete(self, number: str, format: str = "xml") -> None:
        with self.lock:
            delivery = self.deliveries[number.zfill(10)]
            delivery["deleted"] = True
            self.send_idoc(delivery, "DEL", format)

    def send_idoc(self, delivery: dict[str, Any], function: str, format: str) -> None:
        self.numbers += 1
        self.clock += timedelta(seconds=1)
        control = {
            "TABNAM": "EDI_DC40",
            "MANDT": CLIENT,
            "DOCNUM": f"{self.numbers:016}",
            "DOCREL": "740",
            "STATUS": "30",
            "DIRECT": "1",
            "OUTMOD": "2",
            "IDOCTYP": "DELVRY03",
            "MESTYP": "SHPORD",
            "SNDPOR": "SAPERP",
            "SNDPRT": "LS",
            "SNDPRN": SENDER,
            "RCVPOR": "BRIDGE",
            "RCVPRT": "LS",
            "RCVPRN": RECEIVER,
            "CREDAT": self.clock.strftime("%Y%m%d"),
            "CRETIM": self.clock.strftime("%H%M%S"),
            "SERIAL": self.clock.strftime("%Y%m%d%H%M%S"),
        }
        tree = self.tree(delivery, function)
        payload = as_xml(control, tree) if format == "xml" else as_flat(control, tree)
        self.outgoing.append(
            {
                "docnum": control["DOCNUM"],
                "delivery": delivery["delivery"],
                "function": function,
                "payload": payload,
                "statuses": [{"status": "01", "text": "IDoc generated"}],
                "sent": False,
                "tries": 0,
            }
        )

    @staticmethod
    def tree(delivery: dict[str, Any], function: str) -> Tree:
        header = {
            "VBELN": delivery["delivery"],
            "VSTEL": "DE01",
            "VKORG": "1000",
            "LGNUM": delivery["warehouse"],
            "INCO1": "DAP",
            "BTGEW": "12.500",
        }
        sold_to = {"PARTNER_Q": "AG", "PARTNER_ID": "0000100001", "NAME1": "Karstholm Purchasing"}
        children: Tree = [
            ("E1EDL18", {"QUALF": function}, []),
            ("E1ADRM1", sold_to, []),
            ("E1ADRM1", {"PARTNER_Q": "WE", **delivery["ship_to"]}, []),
            ("E1EDT13", {"QUALF": "007", "NTANF": "00000000", "NTANZ": "000000"}, []),
            ("E1EDT13", {"QUALF": "006", "NTANF": delivery["planned"].strftime("%Y%m%d"), "NTANZ": "000000"}, []),
        ]
        for item in delivery["items"]:
            fields = {
                "POSNR": item["item"],
                "MATNR": item["material"],
                "ARKTX": item["text"],
                "WERKS": item["plant"],
                "LGORT": item["storage_location"],
                "CHARG": item["batch"],
                "LFIMG": f"{Decimal(item['sales_quantity']):.3f}",
                "VRKME": item["sales_unit"],
                "LGMNG": f"{Decimal(item['quantity']):.3f}",
                "MEINS": item["unit"],
                "HIPOS": item["parent"],
            }
            children.append(("E1EDL24", fields, [("E1EDL41", {"QUALI": "001", "BSTNR": "PO-88213"}, [])]))
        return [("E1EDL20", header, children)]

    # The harness and the playground carry the IDocs to the bridge; here is only what the ERP remembers about it.

    def pending(self) -> list[dict[str, Any]]:
        with self.lock:
            return [one for one in self.outgoing if not one["sent"]]

    def handed_over(self, docnum: str, ok: bool, text: str = "") -> None:
        with self.lock:
            for one in self.outgoing:
                if one["docnum"] == docnum:
                    one["tries"] += 1
                    one["sent"] = ok
                    one["statuses"].append(
                        {"status": "03" if ok else "02", "text": text or ("Data passed to port OK" if ok else "Error")}
                    )

    # In --------------------------------------------------------------------------------------------------------------

    def answer(self, method: str, path: str, headers: dict[str, str], body: bytes) -> Reply:
        if method == "POST" and path in ("/idocs", "/status"):
            message_id = headers.get("sapmessageid", "")
            if not message_id:
                return Reply(400, {"error": "The header SapMessageId is missing"})
            if self.recognises_repeats and message_id in self.known:
                return Reply(200, {**self.known[message_id], "repeat": True})
            result = self.take_idoc(body, message_id) if path == "/idocs" else self.take_status(body)
            self.known[message_id] = result
            return Reply(200, {**result, "repeat": False})
        if method == "GET" and path == "/extract/deliveries":
            return Reply(200, self.extract())
        if method == "GET" and path == "/extract/goods-movements":
            return Reply(200, self.goods_movements)
        return Reply(404, {"error": f"{method} {path} does not exist"})

    def take_status(self, body: bytes) -> dict[str, Any]:
        for line in body.decode().splitlines():
            if line[:8] != "EDI_DS40" or len(line) != 562:
                raise ValueError("not a status record")
            number, status, text = line[13:29], line[43:45], line[272:342].strip()
            match = [one for one in self.outgoing if one["docnum"] == number]
            if not match:
                raise ValueError(f"no IDoc {number}")
            match[0]["statuses"].append({"status": status, "text": text})
        return {"stored": True}

    def take_idoc(self, body: bytes, message_id: str) -> dict[str, Any]:
        root = ET.fromstring(body)
        idoc = root.find("IDOC")
        control = idoc.find("EDI_DC40") if idoc is not None else None
        if idoc is None or control is None:
            raise ValueError("no IDoc")
        kind = (control.findtext("MESTYP"), control.findtext("IDOCTYP"), control.findtext("DIRECT"))
        if control.findtext("RCVPRN") != SENDER or control.findtext("MANDT") != CLIENT:
            raise ValueError("not for this system")
        self.inbound_numbers += 1
        stored: dict[str, Any] = {
            "docnum": f"{self.inbound_numbers:016}",
            "message_type": kind[0],
            "statuses": [{"status": "50", "text": "IDoc added"}, {"status": "64", "text": "Ready for the application"}],
            "payload": body.decode(),
        }
        self.incoming.append(stored)
        try:
            if kind == ("SHPCON", "DELVRY03", "2"):
                text = self.post_goods_issue(idoc, stored["docnum"])
            elif kind == ("MBGMCR", "MBGMCR03", "2"):
                text = self.post_goods_movement(idoc, stored["docnum"])
            else:
                raise ValueError(f"no partner profile for {kind}")
            stored["statuses"].append({"status": "53", "text": text})
        except ValueError as error:  # the IDoc is kept, its application document is not posted
            stored["statuses"].append({"status": "51", "text": str(error)})
        return {"docnum": stored["docnum"]}

    def post_goods_issue(self, idoc: ET.Element, docnum: str) -> str:
        header = idoc.find("E1EDL20")
        if header is None or [one.findtext("QUALF") for one in header.findall("E1EDL18")] != ["PGI"]:
            raise ValueError("Nothing to post")
        delivery = self.deliveries.get(header.findtext("VBELN") or "")
        if delivery is None:
            raise ValueError("Delivery does not exist")
        if delivery["deleted"]:
            raise ValueError("Delivery was deleted")
        if delivery["goods_issues"]:
            raise ValueError("Goods issue has already been posted")
        dates = [one.findtext("ISDD") for one in header.findall("E1EDT13") if one.findtext("QUALF") == "006"]
        if len(dates) != 1 or not dates[0]:
            raise ValueError("Date of the goods issue is missing")
        items = {item["item"]: item for item in delivery["items"]}
        lines = []
        for segment in header.findall("E1EDL24"):
            item = items.pop(segment.findtext("POSNR") or "", None)
            if item is None or segment.findtext("MATNR") != item["material"]:
                raise ValueError("Item does not exist in the delivery")
            if segment.findtext("VRKME") != item["sales_unit"]:
                raise ValueError("Unit does not fit the item")
            quantity = Fraction(segment.findtext("LFIMG") or "")
            changed = [one.findtext("QUALF") for one in segment.findall("E1EDL19")] == ["QUA"]
            if quantity != Fraction(item["sales_quantity"]) and not changed:
                raise ValueError("Quantity differs, but the item is not marked as changed")
            base = quantity * Fraction(item["quantity"]) / Fraction(item["sales_quantity"])
            lines.append({"item": item["item"], "quantity": plain(base), "unit": item["unit"]})
        if items:
            raise ValueError("Items are missing in the confirmation")
        delivery["goods_issues"].append({"idoc": docnum, "date": dates[0], "lines": lines})
        return f"Goods issue posted for delivery {delivery['delivery']}"

    def post_goods_movement(self, idoc: ET.Element, docnum: str) -> str:
        """Posts whatever arrives. There is nothing in the data by which a second posting could be noticed."""
        root = idoc.find("E1MBGMCR")
        code = root.findtext("E1BP2017_GM_CODE/GM_CODE") if root is not None else None
        head = root.find("E1BP2017_GM_HEAD_01") if root is not None else None
        items = root.findall("E1BP2017_GM_ITEM_CREATE") if root is not None else []
        if code != "04" or head is None or len(items) != 1:
            raise ValueError("Not a transfer posting with one item")
        one = items[0]
        self.goods_movements.append(
            {
                "idoc": docnum,
                "reference": head.findtext("REF_DOC_NO"),
                "date": head.findtext("PSTNG_DATE"),
                "material": one.findtext("MATERIAL"),
                "plant": one.findtext("PLANT"),
                "storage_location": one.findtext("STGE_LOC"),
                "movement_type": one.findtext("MOVE_TYPE"),
                "quantity": plain(Fraction(one.findtext("ENTRY_QNT") or "")),
                "unit": one.findtext("ENTRY_UOM_ISO"),
            }
        )
        return "Material document posted"

    def extract(self) -> list[dict[str, Any]]:
        """What a report in the ERP would list for the reconciliation."""
        keep = ("sender", "delivery", "deleted", "items", "goods_issues")
        copy: list[dict[str, Any]] = json.loads(
            json.dumps([{name: one[name] for name in keep} for one in self.deliveries.values()])
        )
        return copy


def plain(quantity: Fraction) -> str:
    if (quantity * 1000).denominator != 1:
        raise ValueError(f"{quantity} cannot be posted with 3 decimals")
    return f"{Decimal((quantity * 1000).numerator).scaleb(-3):.3f}"
