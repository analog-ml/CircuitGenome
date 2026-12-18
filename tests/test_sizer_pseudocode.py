"""The sizer pseudocode page (``docs/api/sizer/pseudocode.rst``) against the code.

Each pseudocode block on the page describes one function and links the
functions it calls.  These tests fail when a linked name stops existing, when
a block names a call its function does not make or lists the calls in another
order, and when a function gains a public step its block leaves out.
"""
import ast
import importlib
import inspect
import re
import sys
import textwrap
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
PAGE = REPO / "docs" / "api" / "sizer" / "pseudocode.rst"

#: A cross-reference to something in the package, in any Python role, with or
#: without a title of its own (``:obj:`model.vgs <circuitgenome...vgs>```).
LINK = re.compile(
    r":(?:mod|func|class|data|attr|meth|obj|exc):`(?:[^`<]+<)?~?(circuitgenome[\w.]+)>?`")
#: The first line of a pseudocode block: the function the block describes.
HEADER = re.compile(r"\*\*procedure\*\* :obj:`~?(circuitgenome[\w.]+)`")


def _resolve(dotted: str) -> object:
    """The object a dotted name on the page points at.

    :param dotted: a full name, such as ``circuitgenome.sizer.opamp.sizer.size_circuit``.
    :returns: the module, function, class or attribute of that name.
    :raises AttributeError: when the module exists and the attribute does not.
    :raises ModuleNotFoundError: when no prefix of the name is a module.
    """
    parts = dotted.split(".")
    for split in range(len(parts), 0, -1):
        try:
            target = importlib.import_module(".".join(parts[:split]))
        except ModuleNotFoundError:
            continue
        for attribute in parts[split:]:
            target = getattr(target, attribute)
        return target
    raise ModuleNotFoundError(dotted)


def _pseudocode_blocks() -> dict[str, list[str]]:
    """The page's pseudocode blocks.

    :returns: the full name of the function each block describes -> the full
        names the block links below its first line, each once, in the order
        they first appear.
    """
    blocks = {}
    for after_directive in PAGE.read_text(encoding="utf-8").split(".. parsed-literal::")[1:]:
        body = []
        for line in after_directive.splitlines():
            if line.strip() and not line.startswith("   "):
                break                           # the first line that is prose again
            body.append(line)
        block = "\n".join(body)
        header = HEADER.search(block)
        assert header, f"a pseudocode block names no procedure: {block[:80]!r}"
        described = header.group(1)
        assert described not in blocks, f"{described} has two blocks"
        blocks[described] = list(dict.fromkeys(LINK.findall(block[header.end():])))
    return blocks


def _calls(function) -> list:
    """What a function calls, in the order the calls are made.

    Calls inside a nested function count as the outer function's own, and a
    name the function imports in its own body is followed like a module-level
    one.

    :param function: a module-level function of the sizer.
    :returns: one entry per distinct call, first use first: the function or
        class itself for a call by name to something of the sizer package,
        and the attribute name for a call through a dot (``model.vgs(...)``
        gives ``"vgs"``).  Calls to builtins and to other packages are left
        out.
    """
    names = dict(vars(sys.modules[function.__module__]))
    package = function.__module__.rpartition(".")[0]
    tree = ast.parse(textwrap.dedent(inspect.getsource(function)))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            source = importlib.import_module("." * node.level + (node.module or ""), package)
            names.update((alias.asname or alias.name, getattr(source, alias.name))
                         for alias in node.names)
    calls = sorted((node for node in ast.walk(tree) if isinstance(node, ast.Call)),
                   key=lambda node: (node.end_lineno, node.end_col_offset))
    found = []
    for call in calls:
        if isinstance(call.func, ast.Attribute):
            target = call.func.attr
        elif isinstance(call.func, ast.Name):
            target = names.get(call.func.id)
            if not getattr(target, "__module__", "").startswith("circuitgenome.sizer"):
                continue
        else:
            continue
        if not any(target is seen for seen in found):
            found.append(target)
    return found


def test_docs_pseudocode_names_resolve():
    """Every module, function and class the page links to exists."""
    linked = LINK.findall(PAGE.read_text(encoding="utf-8"))
    assert len(linked) >= 80                # the pattern still finds the page's links
    for dotted in sorted(set(linked)):
        _resolve(dotted)


def test_docs_pseudocode_follows_the_code():
    """Each block links only calls its function makes, in the order it makes
    them, and leaves out none of the sizer's public functions it calls.  A
    link to something that cannot be called, such as a constant, is free."""
    blocks = _pseudocode_blocks()
    assert len(blocks) >= 15                # the split still finds the page's blocks
    for described, linked in blocks.items():
        calls = _calls(_resolve(described))
        positions = []
        for dotted in linked:
            target, name = _resolve(dotted), dotted.rsplit(".", 1)[-1]
            if not callable(target):
                continue
            made = [i for i, call in enumerate(calls) if call is target or call == name]
            assert made, f"{described} does not call {dotted}"
            positions.append(made[0])
        assert positions == sorted(positions), f"{described}: calls out of order"

        linked_objects = [_resolve(dotted) for dotted in linked]
        left_out = [call.__name__ for call in calls
                    if inspect.isfunction(call) and not call.__name__.startswith("_")
                    and not any(call is target for target in linked_objects)]
        assert not left_out, f"{described}: the block leaves out {left_out}"
