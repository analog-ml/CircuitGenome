"""The Python API page (``docs/usage/python_api.rst``) against the code.

The page's snippets are meant to run as written.  These tests run the ones
that once did not, and compare the circuit count the page quotes.
"""
import re
import textwrap
from pathlib import Path

import pytest

import circuitgenome.sizer

PAGE = (Path(__file__).resolve().parents[1] / "docs" / "usage" / "python_api.rst"
        ).read_text(encoding="utf-8")
#: A Python snippet of the page: its indented body.
SNIPPET = re.compile(r"\.\. code-block:: python\n\n((?:   .*\n|\n)+)")


def _snippet(marker: str) -> str:
    """The page's one Python snippet that contains a piece of text.

    :param marker: text only that snippet has.
    :returns: the snippet's code, ready for ``exec``.
    """
    (found,) = [body for body in SNIPPET.findall(PAGE) if marker in body]
    return textwrap.dedent(found)


def test_docs_python_api_quotes_the_two_stage_single_ended_count():
    """The first snippet's comment gives the number of circuits it prints."""
    code = _snippet('synthesize({"stages": 2, "output_type": "single_ended"})')
    namespace: dict = {}
    exec(code, namespace)
    quoted = re.search(r'print\(f"\{len\(circuits\)\} circuits"\)  # (\d+)', code)
    assert int(quoted.group(1)) == len(namespace["circuits"])


def test_docs_python_api_recognizer_snippets_run():
    """The topology-mode round trip holds as the page asserts it, and the
    topology-free snippet runs on the same circuit."""
    namespace: dict = {}
    exec(_snippet("assert sr_result.unrecognized_devices == []"), namespace)
    exec(_snippet("group_by_category(sr_result, parsed)"), namespace)
    assert namespace["fbr_result"].groups


@pytest.mark.slow
def test_docs_python_api_vco_snippet_runs(monkeypatch, capsys):
    """The VCO loop gets through every ring, the one no sizing reaches included."""
    monkeypatch.setattr(circuitgenome.sizer, "ngspice_available", lambda: False)
    exec(_snippet("size_vco(circuit, tech, spec)"), {})
    assert "not sized: At no starving length" in capsys.readouterr().out
