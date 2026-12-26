"""IDocs as XML, the way the XML ports write them: <DELVRY03><IDOC BEGIN="1"><EDI_DC40 SEGMENT="1">…

The reader sits directly on expat. A document type declaration is refused before anything in it is looked at, so there
are no entities to expand and nothing outside the document to fetch. Every message says in which line and column.
"""

from __future__ import annotations

from xml.parsers import expat
from xml.sax.saxutils import escape

from . import layout
from .model import MAX_IDOCS, Builder, Idoc, IdocError, Problem, Segment, fail, show

MAX_DEPTH = 12
MAX_TEXT = 4_000  # characters in one element; the longest field of the subset has 70
ENCODINGS = {"utf-8", "utf-16", "iso-8859-1", "us-ascii"}


class _Reader:
    def __init__(self) -> None:
        self.problems: list[Problem] = []
        self.idocs: list[Idoc] = []
        self.root = ""
        self.depth = 0
        self.builder: Builder | None = None
        self.control: dict[str, str] | None = None
        self.control_at = ""
        self.open: list[Segment] = []
        self.field: str | None = None
        self.field_at = ""
        self.text = ""
        self.skipping = 0  # depth inside something that is not in the subset
        self.skipped = ""
        self.parser = parser = expat.ParserCreate()
        parser.buffer_text = True
        parser.XmlDeclHandler = self.declaration
        parser.StartDoctypeDeclHandler = self.doctype
        parser.EntityDeclHandler = self.doctype
        parser.ExternalEntityRefHandler = self.doctype
        parser.StartElementHandler = self.start
        parser.EndElementHandler = self.end
        parser.CharacterDataHandler = self.characters

    @property
    def here(self) -> str:
        return f"line {self.parser.CurrentLineNumber}, column {self.parser.CurrentColumnNumber + 1}"

    def declaration(self, version: str, encoding: str | None, standalone: int) -> None:
        if encoding and encoding.lower() not in ENCODINGS:
            raise fail(self.here, "", f"encoding {show(encoding)} is not supported")

    def doctype(self, *_: object) -> int:
        raise fail(self.here, "", "a document type declaration is not allowed")

    # What an element is follows from where it stands: root, IDOC, control record, segment, field.

    def start(self, name: str, attributes: dict[str, str]) -> None:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise fail(self.here, "", f"elements are nested more than {MAX_DEPTH} deep")
        if self.builder:
            self.builder.seen("<", name)
        if self.depth == 1:
            if name not in layout.BASIC_TYPES:
                known = ", ".join(sorted(layout.BASIC_TYPES))
                raise fail(
                    self.here, name[:40], f"the outermost element must be a basic type this bridge reads: {known}"
                )
            self.root = name
        elif self.depth == 2:
            if name != "IDOC":
                raise fail(self.here, f"{self.root}/{name[:40]}", "expected the element IDOC")
            if len(self.idocs) >= MAX_IDOCS:
                raise fail(self.here, "", f"more than {MAX_IDOCS} IDocs in one transmission")
            self.builder = Builder(self.here, self.problems)
        else:
            self.inside(name, attributes)

    def inside(self, name: str, attributes: dict[str, str]) -> None:
        assert self.builder is not None
        builder = self.builder
        if self.skipping:
            if name in builder.kinds:
                raise fail(self.here, name, f"stands inside {self.skipped}, which this bridge does not read")
            self.skipping += 1
            return
        if self.field is not None:
            raise fail(self.here, f"{self.path}/{self.field}", f"a field cannot contain the element {show(name)}")
        if self.depth == 3 and name == layout.CONTROL_NAME:
            if builder.idoc.control:
                raise fail(self.here, name, "a second control record in one IDoc")
            self.control, self.control_at = {}, self.here
        elif self.control is not None:
            self.begin_field(name, {item.name for item in layout.CONTROL})
        elif not builder.idoc.control:
            raise fail(self.here, name[:40], f"expected the control record {layout.CONTROL_NAME} first")
        elif name in builder.kinds:
            self.open.append(builder.segment(self.here, name, self.open[-1] if self.open else None))
        elif not self.open or "SEGMENT" in attributes:
            self.skip(f"{name[:40]}")
        else:
            self.begin_field(name, self.open[-1].kind.used)

    @property
    def path(self) -> str:
        if self.control is not None:
            return layout.CONTROL_NAME
        return self.open[-1].path if self.open else "IDOC"

    def begin_field(self, name: str, known: frozenset[str] | set[str]) -> None:
        if name not in known:
            self.skip(f"{self.path.rpartition('/')[2].partition('[')[0]}-{name[:40]}")
            return
        values = self.control if self.control is not None else self.open[-1].values
        if name in values:
            assert self.builder is not None
            self.builder.problem(self.here, f"{self.path}/{name}", "appears twice in one segment")
        self.field, self.field_at, self.text = name, self.here, ""

    def skip(self, name: str) -> None:
        assert self.builder is not None
        self.builder.idoc.ignored[name] += 1
        self.skipping, self.skipped = 1, name

    def characters(self, text: str) -> None:
        if self.builder and text.strip():
            self.builder.seen(text)
        if self.skipping:
            return
        if self.field is not None:
            self.text += text
            if len(self.text) > MAX_TEXT:
                raise fail(self.field_at, f"{self.path}/{self.field}", f"more than {MAX_TEXT:,} characters")
        elif text.strip():
            raise fail(self.here, self.path if self.builder else "", f"text outside of a field: {show(text.strip())}")

    def end(self, name: str) -> None:
        self.depth -= 1
        builder = self.builder
        if builder is None:
            return
        builder.seen(">")
        if self.skipping:
            self.skipping -= 1
        elif self.field is not None:
            table = layout.CONTROL if self.control is not None else self.open[-1].kind.fields
            values = self.control if self.control is not None else self.open[-1].values
            places = builder.idoc.places if self.control is not None else self.open[-1].places
            values[self.field] = builder.value(self.field_at, self.path, table, self.field, self.text)
            places[self.field] = self.field_at
            self.field = None
        elif self.control is not None:
            builder.control(self.control_at, self.control)
            if self.control.get("IDOCTYP") != self.root:
                reason = f"says {show(self.control.get('IDOCTYP', ''))}, but the outermost element is {self.root}"
                raise fail(self.control_at, f"{layout.CONTROL_NAME}/IDOCTYP", reason)
            self.control = None
        elif self.open:
            self.open.pop()
        elif name == "IDOC":
            if not builder.idoc.control:
                raise fail(self.here, "IDOC", f"has no control record {layout.CONTROL_NAME}")
            self.idocs.append(builder.finish())
            self.builder = None


def read(data: bytes) -> list[Idoc]:
    """All IDocs of a transmission, or an IdocError that says what is wrong and where."""
    reader = _Reader()
    try:
        reader.parser.Parse(data, True)
    except expat.ExpatError as error:
        place = f"line {error.lineno}, column {error.offset + 1}"
        raise fail(place, "", f"not well-formed XML: {expat.ErrorString(error.code)}") from None
    except (LookupError, ValueError) as error:
        if isinstance(error, IdocError):
            raise
        raise fail("line 1, column 1", "", "the encoding named in the XML declaration cannot be used") from None
    if reader.problems:
        raise IdocError(reader.problems)
    if not reader.idocs:
        raise fail("line 1, column 1", reader.root, "contains no IDOC element")
    return reader.idocs


def write(idocs: list[Idoc]) -> bytes:
    """The IDocs of one basic type as one XML document."""
    root = idocs[0].control["IDOCTYP"]
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', f"<{root}>"]

    def element(depth: int, name: str, text: str) -> None:
        lines.append(f"{'  ' * depth}<{name}>{escape(text)}</{name}>")

    def put(segment: Segment, depth: int) -> None:
        lines.append(f'{"  " * depth}<{segment.name} SEGMENT="1">')
        for item in segment.kind.fields:
            if segment.get(item.name):
                element(depth + 1, item.name, segment.get(item.name))
        for child in segment.children:
            put(child, depth + 1)
        lines.append(f"{'  ' * depth}</{segment.name}>")

    for idoc in idocs:
        lines.append('  <IDOC BEGIN="1">')
        lines.append(f'    <{layout.CONTROL_NAME} SEGMENT="1">')
        for item in layout.CONTROL:
            if idoc.control.get(item.name):
                element(3, item.name, idoc.control[item.name])
        lines.append(f"    </{layout.CONTROL_NAME}>")
        for segment in idoc.segments:
            put(segment, 2)
        lines.append("  </IDOC>")
    lines.append(f"</{root}>")
    return ("\n".join(lines) + "\n").encode("utf-8")
