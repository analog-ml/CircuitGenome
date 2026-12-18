"""The import statements the Sphinx pages quote, against the code.

A page that shows ``from circuitgenome... import name`` promises that the line
runs.  This test runs every such line, so a module that moves without its
pages following fails the test suite.
"""
import re
from pathlib import Path

DOCS = Path(__file__).resolve().parents[1] / "docs"

#: Folders that keep the module paths of their day on purpose.
HISTORICAL = ("adr", "plans")


def _quoted_imports() -> list[tuple[str, str]]:
    """Every ``circuitgenome`` import statement the pages quote.

    :returns: ``(where, statement)`` pairs, ``where`` being ``page:line``.  A
        statement that continues inside parentheses is joined into one line.
    """
    found = []
    for page in sorted(DOCS.rglob("*.rst")):
        if page.relative_to(DOCS).parts[0] in HISTORICAL:
            continue
        lines = page.read_text(encoding="utf-8").splitlines()
        for number, line in enumerate(lines, start=1):
            if not re.match(r"\s*(from circuitgenome[\w.]* import|import circuitgenome)\b", line):
                continue
            statement, following = line.strip(), number
            while statement.count("(") > statement.count(")"):
                statement += " " + lines[following].strip()
                following += 1
            found.append((f"{page.relative_to(DOCS)}:{number}", statement))
    return found


def test_docs_quoted_imports_run():
    """Every import statement a page quotes runs as written."""
    statements = _quoted_imports()
    assert len(statements) >= 30                 # the pattern still finds them
    failed = []
    for where, statement in statements:
        try:
            exec(statement, {})
        except ImportError as error:
            failed.append(f"{where}: {statement} ({error})")
    assert not failed, "\n".join(failed)
