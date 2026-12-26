"""Damaged and invented input. evals/fuzz.py runs the same check on far more files."""

from __future__ import annotations

from hypothesis import given, settings
from hypothesis import strategies as st

from evals import fuzz
from idoc_bridge.idoc import IdocError, flat, read, xml
from tests.test_formats import FLAT, XML


def test_damaged_files_are_refused_with_a_reason_or_understood() -> None:
    found, samples = fuzz.batch((7, 15_000))
    assert samples == {}
    assert found["refused"] > 1_000 and found["understood"] > 1_000, "the damage is too heavy or too light"


@given(st.binary(max_size=2_000))
def test_any_bytes(data: bytes) -> None:
    for reader in (read, xml.read, flat.read):
        try:
            reader(data)
        except IdocError as error:
            assert error.problems


ELEMENTS = st.sampled_from(["DELVRY03", "IDOC", "EDI_DC40", "E1EDL20", "E1EDL24", "E1EDL19", "VBELN", "POSNR", "Z1X"])
TREES = st.recursive(
    st.text(max_size=20),
    lambda inner: st.tuples(ELEMENTS, st.lists(inner, max_size=5)),
    max_leaves=40,
)


def as_text(tree: object) -> str:
    if isinstance(tree, tuple):
        return f'<{tree[0]} SEGMENT="1">{"".join(as_text(child) for child in tree[1])}</{tree[0]}>'
    return "".join(character for character in str(tree) if character not in "<&" and character.isprintable())


@given(st.lists(TREES, max_size=5))
@settings(max_examples=300)
def test_any_tree_of_known_elements(trees: list[object]) -> None:
    """Well-formed, with the right names in the wrong places."""
    control = XML[XML.index("<EDI_DC40") : XML.index("</EDI_DC40>") + len("</EDI_DC40>")]
    inside = "".join(as_text(tree) for tree in trees)
    try:
        xml.read(f'<DELVRY03><IDOC BEGIN="1">{control}{inside}</IDOC></DELVRY03>'.encode())
    except IdocError as error:
        assert all(problem.where.startswith("line 1, column") for problem in error.problems)


@given(st.lists(st.sampled_from(FLAT.split("\r\n")[1:-1]), max_size=8))
def test_any_order_of_valid_records(records: list[str]) -> None:
    control = FLAT.split("\r\n")[0]
    try:
        flat.read("\n".join([control, *records]).encode())
    except IdocError as error:
        assert all(problem.where.startswith("record ") for problem in error.problems)
