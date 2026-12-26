"""IDocs as flat files, the way the file ports write them: one record per line, every field at a fixed offset.

A data record names a segment definition (E2EDL24007), not a segment type (E1EDL24). The number at the end is the
version, and an older version can have other lengths: the first E2EDL20 has 18 characters where the current one has 15
or 17, which moves everything behind it. So only the versions whose layout was confirmed are read, and any other version
of a segment that matters is an error, not a guess.
"""

from __future__ import annotations

import re
from datetime import datetime

from . import layout
from .model import MAX_IDOCS, Builder, Idoc, IdocError, Problem, Segment, fail, show

HEADER_WIDTH = layout.width(layout.DATA_HEADER)
RECORD_WIDTH = HEADER_WIDTH + layout.SDATA_LENGTH
CONTROL_WIDTH = layout.width(layout.CONTROL)
STATUS_WIDTH = layout.width(layout.STATUS)


def cut(record: str, table: tuple[layout.Field, ...]) -> dict[str, tuple[int, str]]:
    """Each field with its offset and its raw text."""
    found, offset = {}, 0
    for item in table:
        found[item.name] = (offset, record[offset : offset + item.length])
        offset += item.length
    return found


def lines_of(data: bytes) -> list[str]:
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError as error:
        line = data.count(b"\n", 0, error.start) + 1
        raise fail(f"record {line}", "", f"byte {error.start} is not UTF-8") from None
    return [line.removesuffix("\r") for line in text.split("\n")]


class _Reader:
    def __init__(self) -> None:
        self.problems: list[Problem] = []
        self.idocs: list[Idoc] = []
        self.builder: Builder | None = None
        self.definitions: dict[str, layout.SegmentType] = {}
        self.open: list[Segment] = []
        self.numbers: dict[int, str] = {}  # id of a segment object -> its SEGNUM
        self.last_number = 0

    def read(self, data: bytes) -> list[Idoc]:
        for number, line in enumerate(lines_of(data), start=1):
            if not line.strip(" "):
                continue
            where = f"record {number}"
            name = line[:30].split(" ")[0]
            if name == layout.CONTROL_NAME:
                self.control(where, line)
            elif self.builder is None:
                raise fail(where, "", f"expected a control record {layout.CONTROL_NAME}, found {show(name)}")
            else:
                self.data(where, line)
        self.close()
        if self.problems:
            raise IdocError(self.problems)
        if not self.idocs:
            raise fail("record 1", "", "the file is empty")
        return self.idocs

    def close(self) -> None:
        if self.builder:
            self.idocs.append(self.builder.finish())
            self.builder = None

    def control(self, where: str, line: str) -> None:
        self.close()
        if len(self.idocs) >= MAX_IDOCS:
            raise fail(where, "", f"more than {MAX_IDOCS} IDocs in one transmission")
        if len(line.rstrip(" ")) > CONTROL_WIDTH:
            raise fail(where, layout.CONTROL_NAME, f"longer than the {CONTROL_WIDTH} characters of a control record")
        self.builder = builder = Builder(where, self.problems)
        self.open, self.numbers, self.last_number = [], {}, 0
        builder.seen(line.rstrip(" "))
        values = {}
        for name, (offset, raw) in cut(line, layout.CONTROL).items():
            place = f"{where}, position {offset + 1}"
            values[name] = builder.value(place, layout.CONTROL_NAME, layout.CONTROL, name, raw)
            builder.idoc.places[name] = place
        builder.control(where, values)
        self.definitions = {definition: kind for kind in builder.kinds.values() for definition in kind.definitions}

    def data(self, where: str, line: str) -> None:
        builder = self.builder
        assert builder is not None
        builder.seen(line.rstrip(" "))
        if len(line.rstrip(" ")) > RECORD_WIDTH:
            raise fail(where, "", f"longer than the {RECORD_WIDTH:,} characters of a data record")
        header = {name: raw.strip(" ") for name, (_, raw) in cut(line, layout.DATA_HEADER).items()}
        name = header["SEGNAM"]
        if not re.fullmatch(r"[A-Z0-9_/]+", name):
            raise fail(where, "SEGNAM", f"{show(name)} is not the name of a segment")
        if header["DOCNUM"] and header["DOCNUM"] != builder.idoc.number:
            reason = f"belongs to IDoc {show(header['DOCNUM'])}, but stands in IDoc {show(builder.idoc.number)}"
            raise fail(f"{where}, position 34", name, reason)
        self.check_number(where, name, header["SEGNUM"])
        kind = self.definitions.get(name)
        if kind is None:
            self.refuse_other_versions(where, name)
            builder.idoc.ignored[name] += 1
            return
        while self.open and self.open[-1].name != kind.parent:
            self.open.pop()
        parent = self.open[-1] if self.open else None
        segment = builder.segment(where, kind.name, parent)
        self.open.append(segment)
        self.numbers[id(segment)] = header["SEGNUM"]
        self.check_parent(where, segment, parent, header["PSGNUM"])
        self.values(where, line[HEADER_WIDTH:], segment)

    def check_number(self, where: str, name: str, number: str) -> None:
        if not number:
            return  # files that do not come from an ERP often leave it out
        if not (number.isascii() and number.isdigit()):
            raise fail(f"{where}, position 50", name, f"segment number {show(number)} is not a number")
        if int(number) <= self.last_number:
            raise fail(f"{where}, position 50", name, f"segment number {number} does not follow {self.last_number:06}")
        self.last_number = int(number)

    def check_parent(self, where: str, segment: Segment, parent: Segment | None, given: str) -> None:
        """PSGNUM is optional here, but where it is filled it must say the same as the order of the records."""
        expected = self.numbers.get(id(parent), "") if parent else "0"
        if not given or not expected:
            return
        if not (given.isascii() and given.isdigit()) or int(given) != int(expected):
            found = f"names segment {show(given)} as its parent"
            reason = f"{found}, but by its position it belongs to {parent.path if parent else 'the top'}"
            raise fail(f"{where}, position 56", segment.path, reason)

    def refuse_other_versions(self, where: str, name: str) -> None:
        assert self.builder is not None
        for kind in self.builder.kinds.values():
            if name == kind.name:
                reason = "is a segment type; a flat file names segment definitions, which begin with E2"
                raise fail(where, name, reason)
            if re.fullmatch(re.escape("E2" + kind.name[2:]) + r"(\d{3})?", name):
                known = " or ".join(kind.definitions)
                hint = f"the ones read are {known}" if known else "this basic type can be read as XML only"
                raise fail(where, name, f"the layout of this version of {kind.name} was not confirmed; {hint}")

    def values(self, where: str, sdata: str, segment: Segment) -> None:
        assert self.builder is not None
        for name, (offset, raw) in cut(sdata, segment.kind.fields).items():
            if name in segment.kind.used:
                place = f"{where}, position {HEADER_WIDTH + offset + 1}"
                text = self.builder.value(place, segment.path, segment.kind.fields, name, raw)
                segment.places[name] = place
                if text:
                    segment.values[name] = text
            elif raw.strip(" "):
                self.builder.idoc.ignored[f"{segment.name}-{name}"] += 1
        if sdata[layout.width(segment.kind.fields) :].strip(" "):
            self.builder.idoc.ignored[f"{segment.name}, further fields"] += 1


def read(data: bytes) -> list[Idoc]:
    """All IDocs of a file, or an IdocError that says what is wrong and in which record."""
    return _Reader().read(data)


def pad(values: dict[str, str], table: tuple[layout.Field, ...]) -> str:
    for item in table:
        if len(values.get(item.name, "")) > item.length:
            raise ValueError(f"{item.name} holds {item.length} characters, got {show(values[item.name])}")
    return "".join(values.get(item.name, "").ljust(item.length) for item in table)


def write(idocs: list[Idoc]) -> bytes:
    """Full-width records. HLEVEL stays empty, because its counting could not be confirmed; readers do not need it."""
    records = []
    for idoc in idocs:
        records.append(pad(idoc.control, layout.CONTROL))
        numbers: dict[int, int] = {}
        for number, (segment, parent) in enumerate(idoc.walk(), start=1):
            if not segment.kind.definitions:
                raise ValueError(f"{segment.name} has no confirmed definition for a flat file")
            numbers[id(segment)] = number
            header = {
                "SEGNAM": segment.kind.definitions[0],
                "MANDT": idoc.control.get("MANDT", ""),
                "DOCNUM": idoc.number,
                "SEGNUM": f"{number:06}",
                "PSGNUM": f"{numbers[id(parent)] if parent else 0:06}",
            }
            sdata = pad(segment.values, segment.kind.fields)
            records.append(pad(header, layout.DATA_HEADER) + sdata.ljust(layout.SDATA_LENGTH))
    return ("\n".join(records) + "\n").encode("utf-8")


# Status records ------------------------------------------------------------------------------------------------------


def write_status(client: str, number: str, at: datetime, status: str, kind: str, text: str) -> str:
    """One record EDI_DS40, which tells the ERP how far its IDoc has come."""
    values = {
        "TABNAM": layout.STATUS_NAME,
        "MANDT": client,
        "DOCNUM": number,
        "LOGDAT": at.strftime("%Y%m%d"),
        "LOGTIM": at.strftime("%H%M%S"),
        "STATUS": status,
        "STATYP": kind,
        "STATXT": "".join(character if character.isprintable() else " " for character in text)[:70],
    }
    return pad(values, layout.STATUS)


def read_status(data: bytes) -> list[dict[str, str]]:
    records = []
    for number, line in enumerate(lines_of(data), start=1):
        if not line.strip(" "):
            continue
        where = f"record {number}"
        if len(line.rstrip(" ")) > STATUS_WIDTH:
            raise fail(where, layout.STATUS_NAME, f"longer than the {STATUS_WIDTH} characters of a status record")
        values = {name: raw.rstrip(" ") for name, (_, raw) in cut(line, layout.STATUS).items()}
        if values["TABNAM"] != layout.STATUS_NAME:
            raise fail(where, "TABNAM", f"must be {layout.STATUS_NAME}, but is {show(values['TABNAM'])}")
        if not re.fullmatch(r"[0-9]{1,16}", values["DOCNUM"]):
            raise fail(f"{where}, position 14", "DOCNUM", f"{show(values['DOCNUM'])} is not an IDoc number")
        if not re.fullmatch(r"[0-9]{2}", values["STATUS"]):
            raise fail(f"{where}, position 44", "STATUS", f"{show(values['STATUS'])} is not a status")
        records.append(values)
    if not records:
        raise fail("record 1", "", "the file is empty")
    return records
