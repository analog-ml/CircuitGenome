"""The Overview page, against the circuit types the code knows.

The page names every circuit type and every topology template.  These tests
fail when a type or a template is added without the page following.
"""
from pathlib import Path

from circuitgenome.synthesizer.loader import CIRCUIT_TYPE_FILES, load_circuit_type

OVERVIEW = Path(__file__).resolve().parents[1] / "docs" / "overview.rst"


def test_docs_overview_names_every_circuit_type():
    """Every ``--type`` value is on the page, written as a literal."""
    page = OVERVIEW.read_text(encoding="utf-8")
    missing = [name for name in CIRCUIT_TYPE_FILES if f"``{name}``" not in page]
    assert not missing, missing


def test_docs_overview_names_every_template():
    """Every topology template of every circuit type is on the page, written
    as a literal."""
    page = OVERVIEW.read_text(encoding="utf-8")
    missing = [template.name
               for circuit_type in CIRCUIT_TYPE_FILES
               for template in load_circuit_type(circuit_type)[1]
               if f"``{template.name}``" not in page]
    assert not missing, missing
