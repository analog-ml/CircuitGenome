"""Every text file is read and written as UTF-8, on every platform.

Python's default text encoding follows the platform: UTF-8 on Linux and
macOS, a legacy code page (cp1252) on Windows.  The config, spec, netlist and
docs files are UTF-8, so a call that leaves the encoding out works on Linux
and fails on Windows.
"""
import ast
import io
import sys
from pathlib import Path

from circuitgenome.cli import main

from tests.synthesized import PLAIN_TWO_STAGE, two_stage_netlist

ROOT = Path(__file__).resolve().parents[1]
#: The folders whose Python files are held to the rule.
CHECKED_DIRS = ("circuitgenome", "scripts", "tests")
#: The methods that open a text file unless told otherwise.
TEXT_METHODS = ("open", "read_text", "write_text")


def calls_without_encoding(source: str) -> list[int]:
    """Find the calls that open a text file without naming its encoding.

    A call is one of the builtin ``open(...)`` or a ``.open(...)``,
    ``.read_text(...)`` or ``.write_text(...)`` method.  One that opens the
    file in binary mode has no encoding to name.

    :param source: a Python file's text.
    :returns: the line number of each such call with no ``encoding=`` argument.
    """
    missing = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.Call):
            continue
        if isinstance(node.func, ast.Name) and node.func.id == "open":
            mode_position = 1           # open(file, mode)
        elif isinstance(node.func, ast.Attribute) and node.func.attr in TEXT_METHODS:
            mode_position = 0 if node.func.attr == "open" else None   # path.open(mode)
        else:
            continue
        keywords = {keyword.arg: keyword.value for keyword in node.keywords}
        if "encoding" in keywords:
            continue
        mode = keywords.get("mode")
        if mode_position is not None and len(node.args) > mode_position:
            mode = node.args[mode_position]
        if isinstance(mode, ast.Constant) and "b" in str(mode.value):
            continue
        missing.append(node.lineno)
    return missing


def test_the_check_tells_a_bare_text_open_from_a_binary_or_an_encoded_one():
    """The rule flags exactly the text opens that name no encoding."""
    source = (
        "open(p)\n"
        "open(p, 'rb')\n"
        "open(p, encoding='utf-8')\n"
        "p.read_text()\n"
        "p.write_text(s)\n"
        "p.open('w', newline='')\n"
        "p.open('wb')\n"
        "p.read_text(encoding='utf-8')\n")
    assert calls_without_encoding(source) == [1, 4, 5, 6]


def test_every_text_file_is_opened_with_a_named_encoding():
    """No call in the package, the scripts or the tests relies on the platform's default."""
    missing = [f"{path.relative_to(ROOT).as_posix()}:{line}"
               for folder in CHECKED_DIRS
               for path in sorted((ROOT / folder).rglob("*.py"))
               for line in calls_without_encoding(path.read_text(encoding="utf-8"))]
    assert not missing, "text opened with the platform's default encoding:\n" + "\n".join(missing)


def test_the_cli_prints_its_symbols_to_a_stream_that_is_not_utf8(tmp_path, monkeypatch):
    """Output redirected on Windows is cp1252, which has no Ω or ✓: the CLI switches it to UTF-8."""
    monkeypatch.setattr("circuitgenome.sizer.ngspice_available", lambda: False)
    netlist = tmp_path / "circuit_flat.ckt"
    netlist.write_text(two_stage_netlist(PLAIN_TWO_STAGE), encoding="utf-8")
    spec = tmp_path / "relaxed.yaml"
    spec.write_text(
        "vdd: 5.0\nvss: 0.0\nibias: 20.0e-6\ncl: 5.0e-12\n"
        "second_stage_current_ratio: 2.5\ngain_min_db: 20\ngbw_min_hz: 3.0e+5\n"
        "phase_margin_min_deg: 45\nslew_rate_min_vps: 1.0e+5\n", encoding="utf-8")
    raw = io.BytesIO()
    monkeypatch.setattr(sys, "stdout", io.TextIOWrapper(raw, encoding="cp1252"))
    main(["size", str(netlist), "--topology", "two_stage_opamp_single_ended",
          "--spec", str(spec), "--tech", "generic"])
    sys.stdout.flush()
    assert "✓" in raw.getvalue().decode("utf-8")
