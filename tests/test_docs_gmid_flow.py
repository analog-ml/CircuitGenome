"""The gm/Id sizing flow page (``docs/theory/gmid_sizing_flow.rst``) against the code.

The page walks one circuit through the pipeline: each Python snippet builds on
the ones before it, and the text block under a snippet is what it prints.
"""
import contextlib
import io
import re
import textwrap
from pathlib import Path

from circuitgenome.sizer.opamp.gmid.intent import DEFAULT_BLOCK_INTENTS

PAGE = Path(__file__).resolve().parents[1] / "docs" / "theory" / "gmid_sizing_flow.rst"
#: A literal block of the page: its language, then its indented body.
BLOCK = re.compile(r"\.\. code-block:: (python|text)\n\n((?:   .*\n|\n)+)")
#: A row of the page's block table: the block's name, its role and its gm/Id.
BLOCK_ROW = re.compile(r"\* - ``(\w+)``\n +- (\w+)\n +- (\S+)\n")
#: How many of the page's snippets print something.
PRINTING_SNIPPETS = 8


def _squeezed(text: str) -> str:
    """Text with its comments and all its whitespace removed.

    The page wraps long output lines and annotates some with a ``#`` comment.

    :param text: a snippet's output, or the block the page shows for it.
    :returns: the text to compare.
    """
    return re.sub(r"\s+", "", re.sub(r"#.*", "", text))


def test_docs_gmid_flow_snippets_print_what_the_page_shows():
    """Every snippet of the walkthrough runs, in order, and prints the block
    the page shows under it."""
    blocks = [(kind, textwrap.dedent(body))
              for kind, body in BLOCK.findall(PAGE.read_text(encoding="utf-8"))]
    namespace: dict = {}
    checked = 0
    for (kind, body), (next_kind, shown) in zip(blocks, blocks[1:]):
        if kind != "python":
            continue
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            exec(body, namespace)
        if printed.getvalue().strip():
            assert next_kind == "text", f"the page shows no output under:\n{body}"
            assert _squeezed(printed.getvalue()) == _squeezed(shown), (
                f"the page's output is stale under:\n{body}")
            checked += 1
    assert checked == PRINTING_SNIPPETS


def test_docs_gmid_flow_block_table_gives_each_block_its_role_and_gm_id():
    """Every row of the page's block table names a block of the registry and
    gives the role and the gm/Id the registry has for it."""
    page = PAGE.read_text(encoding="utf-8")
    table = page[page.index(".. list-table:: Default block registry"):]
    rows = BLOCK_ROW.findall(table[:table.index(".. note::")])
    assert rows, "the page has no block table"
    for name, role, gm_id in rows:
        block = DEFAULT_BLOCK_INTENTS[name]
        assert role.lower() == block.role, name
        assert gm_id == ("solved" if block.gm_id is None else f"{block.gm_id:g}"), name
