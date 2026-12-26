"""What the README says is what the stored results say, and what it links to is there."""

from __future__ import annotations

import json
import re
from pathlib import Path

from evals import crash
from idoc_bridge.idoc import layout

ROOT = Path(__file__).parent.parent
README = (ROOT / "README.md").read_text(encoding="utf-8")
SUBSET = (ROOT / "docs" / "idoc-subset.md").read_text(encoding="utf-8")


def test_the_tables_are_those_of_the_stored_runs() -> None:
    stored = json.loads(crash.RESULTS.read_text(encoding="utf-8"))
    assert crash.table(stored["runs"]) in README
    assert crash.weakened_table(stored["weakened"]) in README
    assert not any(cell["problem"] for cell in stored["runs"])
    assert set(stored["weakened"]) == set(crash.WEAKNESSES)
    assert all(any(cell["problem"] for cell in cells) for cells in stored["weakened"].values())


def test_links_to_files_lead_somewhere() -> None:
    for document in [ROOT / "README.md", *(ROOT / "docs").glob("*.md")]:
        for target in re.findall(r"\]\(([^)#]+)(?:#[^)]*)?\)", document.read_text(encoding="utf-8")):
            if "://" not in target:
                assert (document.parent / target).exists(), (document.name, target)


def test_every_segment_field_and_version_is_documented() -> None:
    rows = {match[1]: line for line in SUBSET.splitlines() if (match := re.match(r"\| \[`(\w+)`\]", line))}
    for kinds in layout.BASIC_TYPES.values():
        for kind in kinds.values():
            row = rows[kind.name]
            assert all(f"`{name}`" in row for name in kind.used - {"TESTRUN"}), kind.name
            assert all(f"`{name}`" in row for name in kind.definitions), kind.name
    for status in ("05", "06", "11", "12", "17"):
        assert f"| {status} | {layout.STATUS_TEXT[status]} |" in SUBSET


def test_every_setting_is_in_the_example() -> None:
    source = (ROOT / "idoc_bridge" / "settings.py").read_text(encoding="utf-8")
    example = (ROOT / ".env.example").read_text(encoding="utf-8")
    names = re.findall(r'^        "([A-Z_]+)": "', source, re.MULTILINE)
    assert len(names) > 10
    assert all(f"# {name}=" in example for name in names)
