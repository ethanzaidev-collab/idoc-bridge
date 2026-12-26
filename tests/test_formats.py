"""Reading and writing IDocs: both formats, against files written by somebody else's code and against the layout."""

from __future__ import annotations

import re

import pytest

from evals.world import START, items
from idoc_bridge import documents
from idoc_bridge.idoc import IdocError, flat, layout, read, xml
from mocks.erp import CONTROL_AT, RECORD_AT, SEGMENT_AT, Erp

# Offsets of EDI_DC40 and EDI_DD40 as printed by the University Hospital Basel (link in docs/idoc-subset.md).
BASEL_CONTROL = {
    "TABNAM": 0, "MANDT": 10, "DOCNUM": 13, "DOCREL": 29, "STATUS": 33, "DIRECT": 35, "OUTMOD": 36, "EXPRSS": 37,
    "TEST": 38, "IDOCTYP": 39, "CIMTYP": 69, "MESTYP": 99, "MESCOD": 129, "MESFCT": 132, "STD": 135, "STDVRS": 136,
    "STDMES": 142, "SNDPOR": 148, "SNDPRT": 158, "SNDPFC": 160, "SNDPRN": 162, "SNDSAD": 172, "SNDLAD": 193,
    "RCVPOR": 263, "RCVPRT": 273, "RCVPFC": 275, "RCVPRN": 277, "RCVSAD": 287, "RCVLAD": 308, "CREDAT": 378,
    "CRETIM": 386, "REFINT": 392, "REFGRP": 406, "REFMES": 420, "ARCKEY": 434, "SERIAL": 504,
}  # fmt: skip
BASEL_DATA = {"SEGNAM": 0, "MANDT": 30, "DOCNUM": 33, "SEGNUM": 49, "PSGNUM": 55, "HLEVEL": 61}


def offsets(table: tuple[layout.Field, ...]) -> dict[str, int]:
    return {name: offset for name, (offset, _) in flat.cut("", table).items()}


def test_the_records_have_the_published_offsets() -> None:
    assert offsets(layout.CONTROL) == BASEL_CONTROL
    assert layout.width(layout.CONTROL) == 524
    assert offsets(layout.DATA_HEADER) == BASEL_DATA
    assert flat.HEADER_WIDTH == 63 and flat.RECORD_WIDTH == 1063


def test_the_stand_in_and_the_bridge_agree_on_every_offset_they_both_have() -> None:
    assert CONTROL_AT.items() <= offsets(layout.CONTROL).items()
    assert RECORD_AT.items() <= offsets(layout.DATA_HEADER).items()
    for name, (definition, places) in SEGMENT_AT.items():
        kind = layout.DELIVERY[name]
        ours = offsets(kind.fields)
        assert definition in kind.definitions
        assert {field: place for field, place in places.items() if field in ours}.items() <= ours.items()


def test_offsets_that_two_sources_give() -> None:
    """edinode.com calibrated these against real files; the lengths come from the dictionary pages."""
    item, header = offsets(layout.DELIVERY["E1EDL24"].fields), offsets(layout.DELIVERY["E1ADRM1"].fields)
    assert (item["LGORT"], item["CHARG"], item["LFIMG"], item["VRKME"]) == (140, 144, 176, 191)
    assert (header["PARTNER_ID"], header["NAME1"]) == (4, 55)
    assert offsets(layout.DELIVERY["E1EDT13"].fields)["NTANF"] == 27


def erp_file(format: str, **header: object) -> bytes:
    erp = Erp("t", START)
    erp.create("80001", items(("104711", "5", "PCE"), ("ROPE-9", "2.5", "KGM")), format=format, **header)
    return bytes(erp.outgoing[0]["payload"])


@pytest.mark.parametrize("format", ["xml", "flat"])
def test_a_delivery_written_by_the_erp_is_read_completely(format: str) -> None:
    (idoc,) = read(erp_file(format))
    order = documents.shipping_order(idoc, "IDOCBRIDGE")
    assert (order.number, order.delivery, order.function) == ("0000000004711001", "0000080001", "ORI")
    assert (order.sender, order.client, order.warehouse) == ("ERPCLNT800", "800", "H01")
    assert order.created == "20261228080001" and order.planned_goods_issue == "20261230"
    assert order.ship_to["name"] == "Karstholm Climbing" and order.ship_to["country"] == "DE"
    first, second = order.items
    assert (first.number, first.material, first.plant) == ("000010", "000000000000104711", "DE01")
    assert (second.material, second.base_quantity, second.base_unit) == ("ROPE-9", "2.500", "KGM")


def test_both_formats_say_the_same() -> None:
    from_xml, from_flat = (documents.shipping_order(read(erp_file(one))[0], "IDOCBRIDGE") for one in ("xml", "flat"))
    assert from_xml == from_flat


@pytest.mark.parametrize("module", [xml, flat])
def test_what_is_written_can_be_read_again(module) -> None:  # type: ignore[no-untyped-def]
    (idoc,) = read(erp_file("xml"))
    (again,) = module.read(module.write([idoc]))
    assert [(one.path, one.values) for one, _ in again.walk()] == [(one.path, one.values) for one, _ in idoc.walk()]
    assert {key: value for key, value in again.control.items() if value} == idoc.control


def test_several_idocs_in_one_file() -> None:
    erp = Erp("t", START)
    erp.create("80001", items(("104711", "5", "PCE")), format="flat")
    erp.create("80002", items(("104712", "6", "PCE")), format="flat")
    both = read(b"".join(one["payload"] for one in erp.outgoing))
    assert [documents.shipping_order(one, "IDOCBRIDGE").delivery for one in both] == ["0000080001", "0000080002"]


def test_segments_outside_the_subset_are_named_not_dropped_in_silence() -> None:
    (idoc,) = read(erp_file("xml"))
    assert idoc.ignored["E1EDL41"] == 2
    assert idoc.ignored["E1EDL20-INCO1"] == 1
    (idoc,) = read(erp_file("flat"))
    assert idoc.ignored["E1EDL20-VKORG"] == 1
    assert idoc.ignored["E1EDL20, further fields"] == 1


def test_records_without_numbers_are_put_together_by_their_order() -> None:
    """Files that partners write often leave client, IDoc number and segment numbers empty in the data records."""
    lines = erp_file("flat").decode().split("\r\n")
    stripped = [lines[0], *(line[:30] + " " * 33 + line[63:] for line in lines[1:] if line)]
    (idoc,) = read("\n".join(stripped).encode())
    assert documents.shipping_order(idoc, "IDOCBRIDGE") == documents.shipping_order(
        read(erp_file("flat"))[0], "IDOCBRIDGE"
    )


# Errors: each names the place and the reason -------------------------------------------------------------------------

XML = re.sub(r">\s+<", "><", erp_file("xml").decode().strip())  # in one line, which is easier to break
FLAT = erp_file("flat").decode()
END = "</E1EDL20>"


def swap(text: str, old: str, new: str) -> str:
    assert old in text, old
    return text.replace(old, new, 1)


def record(number: int, start: int, value: str) -> str:
    """The flat file with `value` written into record `number` (from 1) at position `start` (from 0)."""
    lines = FLAT.split("\r\n")
    line = lines[number - 1]
    lines[number - 1] = line[:start] + value + line[start + len(value) :]
    return "\r\n".join(lines)


BROKEN = {
    "empty": ("", "record 1", "the file is empty"),
    "not an idoc": ("hello", "record 1", 'expected a control record EDI_DC40, found "hello"'),
    "not well-formed": (XML[:-20], "line 1", "not well-formed XML"),
    "another basic type": (XML.replace("DELVRY03", "ORDERS05"), "line 1", "must be a basic type this bridge reads"),
    "control says otherwise": (swap(XML, "<IDOCTYP>DELVRY03", "<IDOCTYP>MBGMCR03"), "line 1", "outermost element is"),
    "no control record": (XML.replace("EDI_DC40 S", "X S").replace("</EDI_DC40", "</X"), "line 1", "first"),
    "field too long": (swap(XML, "<LGNUM>H01", "<LGNUM>H0001"), "column", "5 characters, but the field holds 3"),
    "field twice": (swap(XML, "<LGNUM>", "<LGNUM>H02</LGNUM><LGNUM>"), "column", "appears twice in one segment"),
    "element in a field": (swap(XML, "<LGNUM>H01", "<LGNUM><B/>"), "column", "a field cannot contain the element"),
    "text between fields": (swap(XML, "<LGNUM>", "oops<LGNUM>"), "column", "text outside of a field"),
    "two headers": (XML.replace(END, END + '<E1EDL20 SEGMENT="1"/>'), "column", "occurs more than 1 time"),
    "item at the top": (XML.replace(END, END + '<E1EDL24 SEGMENT="1"/>'), "column", "belongs under E1EDL20"),
    "item in a foreign segment": (
        swap(XML, "<E1EDL24 ", '<Z1X SEGMENT="1"><E1EDL24 ').replace(END, "</Z1X>" + END),
        "column",
        "stands inside Z1X, which this bridge does not read",
    ),
    "unknown version": (swap(FLAT, "E2EDL24007", "E2EDL24001"), "record 8", "the ones read are E2EDL24007"),
    "first version": (swap(FLAT, "E2EDL20004", "E2EDL20   "), "record 2", "was not confirmed"),
    "type instead of definition": (swap(FLAT, "E2EDL20004", "E1EDL20   "), "record 2", "is a segment type"),
    "another idoc's record": (record(3, 33, "0000000000000009"), "record 3, position 34", "belongs to IDoc"),
    "numbers go back": (record(4, 49, "000001"), "record 4, position 50", "does not follow"),
    "wrong parent": (record(8, 55, "000006"), "record 8, position 56", "but by its position it belongs to E1EDL20"),
    "not utf-8": (FLAT.encode() + b"\xff", "record 10", "is not UTF-8"),
    "control character": (record(8, 70, "\x07"), "record 8", "contains a control character"),
}  # fmt: skip


@pytest.mark.parametrize("name", BROKEN)
def test_a_broken_file_gets_a_message_with_place_and_reason(name: str) -> None:
    text, place, reason = BROKEN[name]
    with pytest.raises(IdocError) as error:
        read(text if isinstance(text, bytes) else text.encode())
    assert place in str(error.value) and reason in str(error.value), str(error.value)


WRONG = {
    "wrong message type": ("<MESTYP>SHPORD", "<MESTYP>DESADV", "MESTYP", "must be SHPORD"),
    "wrong direction": ("<DIRECT>1", "<DIRECT>2", "DIRECT", "must be 1"),
    "for somebody else": ("<RCVPRN>IDOCBRIDGE", "<RCVPRN>OTHER", "RCVPRN", "must be IDOCBRIDGE"),
    "test idoc": ("<DIRECT>1</DIRECT>", "<DIRECT>1</DIRECT><TEST>X</TEST>", "TEST", "test IDoc"),
    "no such day": ("<CREDAT>20261228", "<CREDAT>20261328", "CREDAT", "are not YYYYMMDD"),
    "no idoc number": ("<DOCNUM>0000000004711001", "<DOCNUM>47A", "DOCNUM", "is not an IDoc number"),
    "no delivery": ("<VBELN>0000080001</VBELN>", "", "E1EDL20/VBELN", "is missing"),
    "unknown function": ("<QUALF>ORI", "<QUALF>PGI", "E1EDL18/QUALF", "exactly one of ORI, CHA and DEL"),
    "no ship-to": ("<PARTNER_Q>WE", "<PARTNER_Q>SP", "E1ADRM1", "no ship-to party"),
    "quantity in words": ("<LGMNG>5.000", "<LGMNG>five", "E1EDL24/LGMNG", "is not a quantity"),
    "negative quantity": ("<LGMNG>5.000", "<LGMNG>5.000-", "E1EDL24/LGMNG", "is not a quantity"),
    "comma": ("<LFIMG>5.000", "<LFIMG>5,000", "E1EDL24/LFIMG", "is not a quantity"),
    "arabic digits": ("<LFIMG>5.000", "<LFIMG>٥", "E1EDL24/LFIMG", "is not a quantity"),
    "item twice": ("<POSNR>000020", "<POSNR>000010", "E1EDL24[2]/POSNR", "appears twice"),
    "no unit": ("<MEINS>PCE</MEINS>", "", "E1EDL24/MEINS", "is missing"),
}


@pytest.mark.parametrize("name", WRONG)
def test_content_that_makes_no_sense_is_reported_with_its_path(name: str) -> None:
    old, new, path, reason = WRONG[name]
    with pytest.raises(IdocError) as error:
        documents.shipping_order(read(swap(XML, old, new).encode())[0], "IDOCBRIDGE")
    assert any(path in one.path and reason in one.reason for one in error.value.problems), str(error.value)


def test_a_wrong_value_is_reported_where_it_stands() -> None:
    lines = erp_file("xml").decode().split("\n")
    line = next(number for number, text in enumerate(lines, start=1) if "<LGMNG>5.000" in text)
    with pytest.raises(IdocError) as error:
        documents.shipping_order(read("\n".join(lines).replace("<LGMNG>5.000", "<LGMNG>5,0").encode())[0], "IDOCBRIDGE")
    assert error.value.problems[0].where == f"line {line}, column 9"
    with pytest.raises(IdocError) as error:
        documents.shipping_order(read(record(8, 63 + 194, "5,000").encode())[0], "IDOCBRIDGE")
    assert error.value.problems[0].where == f"record 8, position {63 + 194 + 1}"


def test_all_problems_are_reported_at_once() -> None:
    text = XML.replace("<MEINS>PCE</MEINS>", "").replace("<WERKS>DE01</WERKS>", "").replace("<LFIMG>5.000", "<LFIMG>x")
    with pytest.raises(IdocError) as error:
        documents.shipping_order(read(text.encode())[0], "IDOCBRIDGE")
    assert len(error.value.problems) == 4  # one unit, two plants, one quantity


# What an attacker might send -----------------------------------------------------------------------------------------

DOCTYPES = {
    "external entity": '<!DOCTYPE x [<!ENTITY e SYSTEM "file:///etc/passwd">]>',
    "external dtd": '<!DOCTYPE x SYSTEM "http://127.0.0.1:1/x.dtd">',
    "parameter entity": '<!DOCTYPE x [<!ENTITY % p SYSTEM "file:///etc/hostname"> %p;]>',
    "billion laughs": '<!DOCTYPE x [<!ENTITY a "ha"><!ENTITY b "&a;&a;&a;&a;"><!ENTITY c "&b;&b;&b;&b;">]>',
    "harmless one": "<!DOCTYPE DELVRY03>",
}


@pytest.mark.parametrize("name", DOCTYPES)
def test_no_document_type_declaration_gets_past_the_door(name: str) -> None:
    text = XML.replace("?>", "?>" + DOCTYPES[name], 1).replace(
        "<LGNUM>H01", "<LGNUM>&e;" if "ENTITY e" in DOCTYPES[name] else "<LGNUM>H01"
    )
    with pytest.raises(IdocError, match="document type declaration is not allowed"):
        read(text.encode())


def test_an_entity_without_a_declaration_is_an_error() -> None:
    with pytest.raises(IdocError, match="undefined entity"):
        read(swap(XML, "<LGNUM>H01", "<LGNUM>&x;").encode())


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        (swap(XML, "<LGNUM>", '<Z1A SEGMENT="1">' + "<A>" * 5000), "nested more than"),
        (swap(XML, "<ARKTX>Article", "<ARKTX>" + "x" * 5000), "more than 4,000 characters"),
        (XML.replace("UTF-8", "UTF-7"), "encoding"),
        (XML.replace("UTF-8", "no-such-thing"), "encoding"),
        ("<DELVRY03>" + '<IDOC BEGIN="1"/>' * 3 + "</DELVRY03>", "has no control record"),
        ("<DELVRY03/>", "contains no IDOC element"),
    ],
)
def test_limits(text: str, reason: str) -> None:
    with pytest.raises(IdocError, match=reason):
        read(text.encode())


def test_too_many_segments() -> None:
    many = '<E1EDL18 SEGMENT="1"/>' * 200
    with pytest.raises(IdocError, match="occurs more than 99 times"):
        read(swap(XML, '<E1EDL18 SEGMENT="1">', many + '<E1EDL18 SEGMENT="1">').encode())


def test_the_digest_covers_what_is_not_read() -> None:
    changed = read(swap(XML, "PO-88213", "PO-99999").encode())[0].digest
    assert changed != read(XML.encode())[0].digest
    spaced = XML.replace("><", ">\n  <")
    assert read(spaced.encode())[0].digest == read(XML.encode())[0].digest


# Status records ------------------------------------------------------------------------------------------------------


def test_a_status_record_has_its_fields_where_they_belong() -> None:
    line = flat.write_status("800", "0000000004711001", START, "12", "S", "Dispatch OK")
    assert len(line) == 562
    assert (line[0:8], line[10:13], line[13:29], line[29:43], line[43:45]) == (
        "EDI_DS40", "800", "0000000004711001", "20261228080000", "12",
    )  # fmt: skip
    assert line[71] == "S" and line[272:283] == "Dispatch OK"
    (record,) = flat.read_status(line.encode())
    assert record["STATUS"] == "12" and record["STATXT"] == "Dispatch OK"


def test_a_status_text_cannot_break_the_record() -> None:
    line = flat.write_status("800", "1", START, "05", "E", "a\nb\x00" + "ü" * 100)
    assert len(line) == 562 and "\n" not in line and "\x00" not in line


@pytest.mark.parametrize(
    "text", ["", "EDI_DC40", "EDI_DS40  800" + "x" * 16, "EDI_DS40  800" + "1" * 30 + "XX", "x" * 600]
)
def test_broken_status_records(text: str) -> None:
    with pytest.raises(IdocError):
        flat.read_status(text.encode())


def test_fields_that_do_not_fit_are_not_cut_off_in_silence() -> None:
    with pytest.raises(ValueError, match="holds 10 characters"):
        flat.pad({"VBELN": "12345678901"}, layout.DELIVERY["E1EDL20"].fields)
