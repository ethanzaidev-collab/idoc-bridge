"""An IDoc in memory, the problems found while reading one, and the one place that checks its structure.

The two readers differ only in how they find names and values. Both hand them to a Builder, which knows which segment
may stand where, how long a field may be and what is outside the subset.
"""

from __future__ import annotations

import hashlib
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field

from . import layout

MAX_PROBLEMS = 20
MAX_IDOCS = 100
MAX_SEGMENTS = 20_000


@dataclass(frozen=True)
class Problem:
    """Where something is wrong, and what. `where` is a place in the file, `path` the place in the document."""

    where: str
    path: str
    reason: str

    def __str__(self) -> str:
        return f"{self.where}, {self.path}: {self.reason}" if self.path else f"{self.where}: {self.reason}"

    def as_dict(self) -> dict[str, str]:
        return {"where": self.where, "path": self.path, "reason": self.reason}


class IdocError(ValueError):
    """The input is not an IDoc of the subset. Holds every problem that was found, up to a limit."""

    def __init__(self, problems: list[Problem]):
        self.problems = problems[:MAX_PROBLEMS]
        super().__init__("; ".join(str(problem) for problem in self.problems))


def fail(where: str, path: str, reason: str) -> IdocError:
    return IdocError([Problem(where, path, reason)])


@dataclass
class Segment:
    kind: layout.SegmentType
    where: str = ""
    path: str = ""
    values: dict[str, str] = field(default_factory=dict)
    children: list[Segment] = field(default_factory=list)
    places: dict[str, str] = field(default_factory=dict)  # where each field stands, for messages about its content

    @property
    def name(self) -> str:
        return self.kind.name

    def get(self, name: str) -> str:
        return self.values.get(name, "")

    def all(self, name: str) -> list[Segment]:
        return [child for child in self.children if child.name == name]

    def first(self, name: str, **values: str) -> Segment | None:
        """The first child of that name whose fields have these values."""
        for child in self.all(name):
            if all(child.get(key) == value for key, value in values.items()):
                return child
        return None

    def add(self, name: str, **values: str) -> Segment:
        """For writing: a child with these fields. Empty ones are left out."""
        kinds = {kind.name: kind for basic in layout.BASIC_TYPES.values() for kind in basic.values()}
        child = Segment(kinds[name], values={key: value for key, value in values.items() if value})
        self.children.append(child)
        return child


@dataclass
class Idoc:
    control: dict[str, str] = field(default_factory=dict)
    segments: list[Segment] = field(default_factory=list)
    ignored: Counter[str] = field(default_factory=Counter)  # segments and fields that were there and are not read
    places: dict[str, str] = field(default_factory=dict)  # of the fields of the control record
    digest: str = ""  # over everything in the document, also what is not read
    where: str = ""

    @property
    def number(self) -> str:
        return self.control.get("DOCNUM", "")

    def walk(self) -> Iterator[tuple[Segment, Segment | None]]:
        """All segments in the order they are written, each with its parent."""

        def down(segment: Segment, parent: Segment | None) -> Iterator[tuple[Segment, Segment | None]]:
            yield segment, parent
            for child in segment.children:
                yield from down(child, segment)

        for root in self.segments:
            yield from down(root, None)


class Builder:
    """Puts one IDoc together from its control record and its segments, and collects what is wrong with it."""

    def __init__(self, where: str, problems: list[Problem]):
        self.idoc = Idoc(where=where)
        self.problems = problems
        self.kinds: dict[str, layout.SegmentType] = {}
        self._hash = hashlib.sha256()
        self._count = 0

    def problem(self, where: str, path: str, reason: str) -> None:
        self.problems.append(Problem(where, path, reason))
        if len(self.problems) >= MAX_PROBLEMS:
            raise IdocError(self.problems)

    def seen(self, *parts: str) -> None:
        """Everything in the document goes through here, so that two documents with one digest say the same."""
        for part in parts:
            data = part.encode("utf-8", "surrogatepass")
            self._hash.update(len(data).to_bytes(4, "big") + data)

    def value(self, where: str, path: str, layout_: tuple[layout.Field, ...], name: str, text: str) -> str:
        """One field, without trailing blanks. Reports what cannot stand in it."""
        text = text.rstrip(" ")
        allowed = next(item.length for item in layout_ if item.name == name)
        if len(text) > allowed:
            self.problem(where, f"{path}/{name}", f"{len(text)} characters, but the field holds {allowed}")
        elif any(ord(character) < 32 or ord(character) == 127 for character in text):
            self.problem(where, f"{path}/{name}", "contains a control character")
        return text

    def control(self, where: str, values: dict[str, str]) -> None:
        self.idoc.control = values
        path = layout.CONTROL_NAME
        if values.get("TABNAM", "") != layout.CONTROL_NAME:
            self.problem(
                where, f"{path}/TABNAM", f"must be {layout.CONTROL_NAME}, but is {show(values.get('TABNAM', ''))}"
            )
        basic = values.get("IDOCTYP", "")
        if basic not in layout.BASIC_TYPES:
            known = ", ".join(sorted(layout.BASIC_TYPES))
            self.problem(where, f"{path}/IDOCTYP", f"basic type {show(basic)} is not one of {known}")
            raise IdocError(self.problems)
        self.kinds = layout.BASIC_TYPES[basic]

    def segment(self, where: str, name: str, parent: Segment | None) -> Segment:
        """A new segment under `parent`. The caller has made sure that `name` is in the subset."""
        self._count += 1
        if self._count > MAX_SEGMENTS:
            raise fail(where, "", f"more than {MAX_SEGMENTS:,} segments in one IDoc")
        kind = self.kinds[name]
        siblings = parent.children if parent else self.idoc.segments
        number = sum(sibling.name == name for sibling in siblings) + 1
        path = f"{parent.path}/{name}" if parent else name
        if number > 1:
            path += f"[{number}]"
        actual = parent.name if parent else None
        if kind.parent != actual:
            belongs = f"belongs under {kind.parent}" if kind.parent else "stands at the top"
            found = f"under {actual}" if actual else "at the top"
            self.problem(where, path, f"{belongs}, but was found {found}")
            raise IdocError(self.problems)
        if number > kind.most:
            self.problem(where, path, f"occurs more than {kind.most} time{'s' if kind.most > 1 else ''}")
            raise IdocError(self.problems)
        segment = Segment(kind, where, path)
        siblings.append(segment)
        return segment

    def finish(self) -> Idoc:
        if not self.idoc.segments:
            self.problem(self.idoc.where, "", "the IDoc has a control record but no data this bridge can read")
        self.idoc.digest = self._hash.hexdigest()
        return self.idoc


def show(text: str) -> str:
    """A value for an error message: short, and with nothing in it that could break a line."""
    if not text:
        return "empty"
    clean = "".join(character if character.isprintable() else "?" for character in text)
    return f'"{clean[:40]}{"…" if len(clean) > 40 else ""}"'
