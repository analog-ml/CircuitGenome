"""The counts the recognizer and synthesizer module pages quote, against the code.

``docs/modules/subcircuit_recognizer.rst`` counts the pattern library and its
hooks; ``docs/modules/synthesizer.rst`` counts the module variants and the
first-stage combinations.  Each number here is recomputed from what the code
loads.
"""
import collections
import itertools
import re
from pathlib import Path

from circuitgenome.recognizer import hooks
from circuitgenome.recognizer.subcircuit_recognizer import load_patterns
from circuitgenome.synthesizer.compatibility import (
    is_combination_valid, is_output_type_compatible)
from circuitgenome.synthesizer.loader import load_modules, load_topologies

REPO = Path(__file__).resolve().parents[1]
RECOGNIZER_PAGE = (REPO / "docs" / "modules" / "subcircuit_recognizer.rst"
                   ).read_text(encoding="utf-8")
SYNTHESIZER_PAGE = (REPO / "docs" / "modules" / "synthesizer.rst").read_text(encoding="utf-8")
#: The slots of an op-amp's first stage, whose combinations the synthesizer page counts.
FIRST_STAGE_CATEGORIES = ("input_pair", "load", "tail_current")


def _patterns_per_category() -> collections.Counter:
    """How many patterns of the built-in library each category has.

    :returns: category name to count; ``None`` counts the primitive and
        structural patterns, which have no category.
    """
    return collections.Counter(pattern.category for pattern in load_patterns())


def test_docs_recognizer_page_counts_the_patterns_of_each_category():
    """The page's category table, its total and its count of patterns without
    a category are the library's."""
    per_category = _patterns_per_category()
    uncategorized = per_category.pop(None)
    rows = re.findall(r"\* - ``(\w+)``\n +- (\d+)\n", RECOGNIZER_PAGE)
    assert {name: int(count) for name, count in rows} == dict(per_category)
    total = sum(per_category.values())
    assert f"{total} patterns across eight categories" in RECOGNIZER_PAGE
    assert len(per_category) == 8
    assert f"the {uncategorized} primitive and structural patterns" in RECOGNIZER_PAGE
    assert f"The counts total all {total}" in RECOGNIZER_PAGE
    introduced = re.findall(r"     - (?:\+)?(\d+) — ", RECOGNIZER_PAGE)
    assert sum(map(int, introduced)) == total


def test_docs_recognizer_page_names_every_hook_and_config_file():
    """Every hook a pattern uses is on the page, and the files it says the
    library is loaded from exist."""
    used = {pattern.hook.split(":")[1] for pattern in load_patterns() if pattern.hook}
    named = set(re.findall(r":func:`~circuitgenome\.recognizer\.hooks\.(\w+)`", RECOGNIZER_PAGE))
    assert named == used
    assert all(callable(getattr(hooks, name)) for name in named)
    number_words = {6: "Six", 7: "Seven", 8: "Eight", 9: "Nine", 10: "Ten"}
    assert f"{number_words[len(used)]} hooks are implemented" in RECOGNIZER_PAGE
    config = REPO / "circuitgenome" / "recognizer" / "config"
    quoted = set(re.findall(r"- ``(\w+\.yaml)`` -- ", RECOGNIZER_PAGE))
    assert quoted == {path.name for path in config.glob("*.yaml")}


def test_docs_synthesizer_page_counts_the_variants_of_each_category():
    """Each heading of the page's category table gives the category's active
    and parked variant counts, and lists that many variants."""
    headings = {"Input pair": "input_pair", "Load": "load", "Tail current": "tail_current",
                "CMFB": "cmfb", "Compensation": "compensation",
                "Amplification stage": "amplification_stage", "Output stage": "output_stage"}
    modules = load_modules()
    table = SYNTHESIZER_PAGE[SYNTHESIZER_PAGE.index("   * - Category\n"):
                             SYNTHESIZER_PAGE.index("Parked variants are excluded")]
    rows = re.findall(r"\* - ([\w ]+) \((\d+)(?: \+ (\d+))?\)\n((?: +(?:- )?\| .*\n)+)", table)
    assert {heading for heading, *_ in rows} == set(headings)
    for heading, active, parked, listed in rows:
        variants = modules[headings[heading]]
        is_parked = [bool(v.unsupported or v.bias_infeasible) for v in variants]
        assert (int(active), int(parked or 0)) == (is_parked.count(False), is_parked.count(True)), heading
        assert len(listed.splitlines()) == len(variants), heading
        assert listed.count(":strike:") == is_parked.count(True), heading


def test_docs_synthesizer_page_counts_the_first_stage_combinations():
    """The page's combination table follows the default pool through the
    polarity and output-cardinality filters."""
    modules = load_modules()
    pool = {category: [v for v in modules[category] if not (v.unsupported or v.bias_infeasible)]
            for category in FIRST_STAGE_CATEGORIES}
    sizes = [len(pool[category]) for category in FIRST_STAGE_CATEGORIES]
    combinations = [dict(zip(FIRST_STAGE_CATEGORIES, variants))
                    for variants in itertools.product(*pool.values())]
    same_polarity = [c for c in combinations if is_combination_valid(c)]
    templates = {t.name: t for t in load_topologies()}
    valid = {name: sum(is_output_type_compatible(templates[name], c) for c in same_polarity)
             for name in ("one_stage_opamp", "two_stage_opamp_fully_differential")}

    def row(combination: str, count: int) -> str:
        """A row of the combination table, as the page writes it."""
        return f"   * - {combination}\n     - {count}\n"

    assert row("{} ``input_pair`` × {} ``load`` × {} ``tail_current`` (raw)".format(*sizes),
               len(combinations)) in SYNTHESIZER_PAGE
    assert row("compatible PMOS/NMOS polarities", len(same_polarity)) in SYNTHESIZER_PAGE
    assert row("valid for single-ended templates", valid["one_stage_opamp"]) in SYNTHESIZER_PAGE
    assert row("valid for fully-differential templates",
               valid["two_stage_opamp_fully_differential"]) in SYNTHESIZER_PAGE
    cardinality = collections.Counter(c["load"].output_cardinality for c in same_polarity)
    assert f"exclude the {cardinality['differential']} differential-only loads" in SYNTHESIZER_PAGE
    assert f"the {cardinality['single']} single-output cascode" in SYNTHESIZER_PAGE


def test_docs_synthesizer_page_counts_the_bias_rails():
    """The page gives the number of bias rails the op-amp templates wire."""
    wired = (REPO / "circuitgenome" / "synthesizer" / "config" / "opamp_topologies.yaml"
             ).read_text(encoding="utf-8")
    rails = {int(number) for number in re.findall(r"net_bias(\d+)", wired)}
    assert rails == set(range(1, len(rails) + 1))
    assert f"net_bias1..{len(rails)} " in SYNTHESIZER_PAGE
    assert f"``out1``..``out{len(rails)}``" in SYNTHESIZER_PAGE
    assert f"the {len(rails)} rails feeds" in SYNTHESIZER_PAGE
