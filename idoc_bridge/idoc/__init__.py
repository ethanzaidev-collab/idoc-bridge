"""Reading and writing IDocs: the subset for deliveries to a warehouse, shipping confirmations and goods movements."""

from __future__ import annotations

from . import flat, xml
from .model import Idoc, IdocError, Problem, Segment

__all__ = ["Idoc", "IdocError", "Problem", "Segment", "flat", "kind_of", "read", "xml"]


def kind_of(data: bytes) -> str:
    """xml or flat, going by the first character that is not blank."""
    head = data[:64].lstrip(b"\xef\xbb\xbf\xff\xfe \t\r\n\x00")
    return "xml" if head.startswith(b"<") else "flat"


def read(data: bytes) -> list[Idoc]:
    return xml.read(data) if kind_of(data) == "xml" else flat.read(data)
