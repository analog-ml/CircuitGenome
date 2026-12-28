"""The circuit-count tables of the docs (``scripts/gen_topology_counts.py``).

The script snapshots how many circuits each template builds, one table per
circuit type, and sums them into the table of circuits per circuit type
(``docs/circuit_counts.rst``).  These tests keep that summary, and the
README's headline number, in step with the per-template tables.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))

import gen_topology_counts as counts  # noqa: E402

from circuitgenome.synthesizer import synthesize  # noqa: E402
from circuitgenome.synthesizer.loader import CIRCUIT_TYPE_FILES  # noqa: E402


def _recorded() -> dict:
    """Every circuit type's recorded counts, by type."""
    return {t: counts.recorded_counts(t) for t in CIRCUIT_TYPE_FILES}


def test_every_circuit_type_has_a_label_and_a_recorded_table():
    assert set(counts.TYPE_LABELS) == set(CIRCUIT_TYPE_FILES)
    for circuit_type, rows in _recorded().items():
        assert rows, circuit_type
        assert all(n > 0 for _, n in rows), circuit_type


def test_a_table_is_read_back_as_it_was_written():
    rows = [("one_stage_opamp", 54), ("two_stage_opamp_single_ended", 1234)]
    text = counts._render(rows)
    assert "**1,288**" in text
    assert re.findall(r"\* - ``(\w+)``\n +- ([\d,]+)", text) == \
        [("one_stage_opamp", "54"), ("two_stage_opamp_single_ended", "1,234")]


def test_the_summary_has_one_row_per_type_largest_first_and_a_total():
    text = counts.render_summary({"vco": [("a", 2), ("b", 4)], "opamp": [("c", 1500)]})
    table = text[text.index("   * - "):]
    rows = [[cell.strip(" -") for cell in row.splitlines()]
            for row in table.split("   * - ") if row]
    assert rows == [["Circuit type", "``--type``", "Templates", "Circuits generated"],
                    ["Op-amp", "``opamp``", "1", "1,500"],
                    ["Ring VCO", "``vco``", "2", "6"],
                    ["**Total**", "", "**3**", "**1,506**"]]


def test_docs_the_summary_is_the_sum_of_the_per_template_tables():
    """``docs/circuit_counts.rst`` is what the script writes from the tables
    on disk: regenerate it when one of them changes."""
    assert counts.SUMMARY.read_text(encoding="utf-8") == counts.render_summary(_recorded())


def test_docs_the_small_types_tables_match_the_synthesizer():
    """The types cheap enough to enumerate here (the op-amp's 108,594 take
    over a minute) build exactly what their tables record."""
    for circuit_type in ("vco", "charge_pump", "comparator", "bandgap"):
        built = len(synthesize(circuit_type=circuit_type))
        assert built == sum(n for _, n in counts.recorded_counts(circuit_type)), circuit_type


def test_docs_the_readme_headline_is_under_the_recorded_total():
    """The README says "100,000+ circuits" and "more than 100,000"; the
    overview page says the same above its table, and the landing page in its
    list of what the toolkit does."""
    total = sum(n for rows in _recorded().values() for _, n in rows)
    assert total > 100_000
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    assert "<strong>100,000+ circuits</strong>" in readme
    assert "more than 100,000 structurally distinct netlists" in readme
    assert "more than 100,000 structurally distinct circuits" in \
        (ROOT / "docs" / "overview.rst").read_text(encoding="utf-8")
    assert "more than 100,000 structurally distinct netlists" in \
        (ROOT / "docs" / "index.rst").read_text(encoding="utf-8")
