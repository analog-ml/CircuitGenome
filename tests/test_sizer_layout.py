"""The sizer package layout page (``docs/api/sizer/layout.rst``) against the code.

The page shows where every module of ``circuitgenome.sizer`` lives and states
which folder may import which.  These tests fail when a file moves, a named
function is renamed or an import crosses a boundary without the page following.
"""
import ast
import importlib
import re
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
SIZER = REPO / "circuitgenome" / "sizer"
PAGE = REPO / "docs" / "api" / "sizer" / "layout.rst"

#: Folders the tree names without listing their contents (data, not code).
DATA_DIRS = ("config", "pdk")

#: The physics sub-packages, in the order a sizer uses them: each may import
#: only from itself and the ones before it.
PHYSICS_ORDER = ("devices", "loop", "structure", "plan", "extract", "evaluate", "refine")

#: What each top-level part of the sizer may import from the rest of it.
MAY_IMPORT = {
    "physics": {"models", "bench_limits"},
    "gmid": {"physics", "models"},
    "square_law": {"physics", "models"},
    "verify": {"models", "bench_limits"},
    "models": set(),
    "bench_limits": set(),
    "loader": {"models"},
    "closed_loop": {"sizer", "verify", "models"},
}


def _literal_block(first_line: str) -> list[str]:
    """One literal block of the page.

    :param first_line: a regular expression the block's first line matches
        in full, once its indentation is stripped.
    :returns: the block's lines from that one on, without their three-space
        indentation, up to the first line that is not part of the block.
    """
    lines = PAGE.read_text().splitlines()
    start = next(i for i, line in enumerate(lines) if re.fullmatch(first_line, line.strip()))
    block = []
    for line in lines[start:]:
        if line.strip() and not line.startswith("   "):
            break
        block.append(line[3:])
    return block


def _tree_paths() -> list[str]:
    """Every path in the page's tree, relative to ``circuitgenome/sizer``.

    :returns: paths in the order the tree lists them; a folder ends in ``/``.
    """
    paths, stack = [], []
    for line in _literal_block(r"circuitgenome/sizer/"):
        entry = re.match(r"^((?:│   |    )*)(?:├── |└── )(\S+)", line)
        if not entry:
            continue                      # a connector line between groups
        depth = len(entry.group(1)) // 4
        name = entry.group(2)
        stack[depth:] = [name.rstrip("/")]
        paths.append("/".join(stack) + ("/" if name.endswith("/") else ""))
    return paths


def _source_files() -> list[Path]:
    """The sizer's Python files, as git sees the working tree.

    Git is asked rather than the disk, so a folder git ignores does not
    count; a file not yet committed does.  Outside a git checkout every
    ``.py`` file on disk is taken.

    :returns: paths relative to ``circuitgenome/sizer``.
    """
    try:
        listed = subprocess.run(
            ["git", "ls-files", "--cached", "--others", "--exclude-standard", "--", "*.py"],
            cwd=SIZER, capture_output=True, text=True, check=True).stdout.split()
        return [Path(p) for p in listed if (SIZER / p).exists()]
    except (OSError, subprocess.CalledProcessError):
        return [p.relative_to(SIZER) for p in SIZER.rglob("*.py")]


def _sizer_imports(path: Path) -> list[tuple[tuple[str, ...], set[str]]]:
    """What one sizer file imports from the sizer package.

    Both ``from x import y`` and ``import x`` are read, relative or absolute.

    :param path: the file, relative to ``circuitgenome/sizer``.
    :returns: one ``(module, names)`` pair per import: the module as its path
        parts below ``circuitgenome.sizer`` -- ``("physics", "plan",
        "currents")`` -- and the names taken from it, none for ``import x``.
        A name taken from the sizer package itself (``from . import x``)
        counts as the module ``x``.
    """
    package = ["circuitgenome", "sizer", *path.parts[:-1]]
    found = []
    for node in ast.walk(ast.parse((SIZER / path).read_text())):
        if isinstance(node, ast.Import):
            imports = [(alias.name.split("."), set()) for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            base = package[:len(package) - (node.level - 1)] if node.level else []
            imports = [(base + (node.module.split(".") if node.module else []),
                        {alias.name for alias in node.names})]
        else:
            continue
        for module, names in imports:
            if module[:2] != ["circuitgenome", "sizer"]:
                continue
            if len(module) > 2:
                found.append((tuple(module[2:]), names))
            else:                                         # from . import x
                found.extend(((name,), set()) for name in names)
    return found


def test_docs_sizer_layout_tree_matches_the_files():
    """The tree lists every tracked module and folder, and nothing else."""
    listed = [p for p in _tree_paths() if not p.endswith("__init__.py")]
    assert len(listed) == len(set(listed)), "a path is listed twice"

    modules = {p.as_posix() for p in _source_files() if p.name != "__init__.py"}
    folders = {parent.as_posix() + "/" for p in _source_files() for parent in p.parents
               if parent != Path(".")}
    expected = modules | folders | {f"{d}/" for d in DATA_DIRS}
    assert set(listed) == expected

    for path in _tree_paths():               # the __init__.py files it does show
        assert (SIZER / path).exists(), path


def test_docs_sizer_layout_names_resolve():
    """Every module, function and class the page links to exists."""
    roles = re.findall(r":(?:mod|func|class|data|attr|meth):`~?(circuitgenome[\w.]+)`",
                       PAGE.read_text())
    assert len(roles) >= 40                 # the pattern still finds the page's links
    for dotted in sorted(set(roles)):
        parts = dotted.split(".")
        for split in range(len(parts), 0, -1):
            try:
                target = importlib.import_module(".".join(parts[:split]))
            except ModuleNotFoundError:
                continue
            for attribute in parts[split:]:
                assert hasattr(target, attribute), dotted
                target = getattr(target, attribute)
            break
        else:
            pytest.fail(f"{dotted} is not importable")


def test_docs_sizer_layout_trace_names_the_defining_files():
    """Each call in the page's worked trace is defined in the file beside it."""
    traced = 0
    for line in _literal_block(r"size_circuit\s+sizer\.py"):
        call = re.match(r"^[│├└─ ]*(\w+)\s+((?:\w+/)*\w+\.py)\b", line)
        if not call:
            continue
        name, file = call.groups()
        defined = {node.name for node in ast.parse((SIZER / file).read_text()).body
                   if isinstance(node, ast.FunctionDef)}
        assert name in defined, f"{name} is not defined in {file}"
        traced += 1
    assert traced >= 20


def test_docs_sizer_import_rules():
    """Rules 1-3 and 5 of the page: physics knows no sizer, the pipelines do
    not know each other, verification stands apart, and the retarget loop
    imports only the dispatcher, verification and the models."""
    for path in _source_files():
        part = path.parts[0].removesuffix(".py")
        if part not in MAY_IMPORT:
            continue                          # the front door and the dispatcher
        for module, _ in _sizer_imports(path):
            if module[0] != part:
                assert module[0] in MAY_IMPORT[part], f"{path} imports {'.'.join(module)}"


def test_docs_physics_phase_order():
    """Rule 4 of the page: inside physics a phase imports only what comes
    before it, and never through the front door, which holds every phase --
    and the page and the package docstring list that order."""
    rank = {name: i for i, name in enumerate(PHYSICS_ORDER)}
    for path in _source_files():
        if path.parts[0] != "physics" or len(path.parts) < 3:
            continue
        for module, _ in _sizer_imports(path):
            if module[0] != "physics":
                continue
            assert len(module) > 1, f"{path} imports the physics front door"
            assert rank[module[1]] <= rank[path.parts[1]], (
                f"{path} imports {'.'.join(module)}")

    in_tree = [p.split("/")[1] for p in _tree_paths()
               if re.fullmatch(r"physics/\w+/", p)]
    assert tuple(in_tree) == PHYSICS_ORDER

    doc = importlib.import_module("circuitgenome.sizer.physics").__doc__
    positions = [doc.index(f":mod:`.{name}`") for name in PHYSICS_ORDER]
    assert positions == sorted(positions)


def test_docs_pipelines_take_the_steps_from_the_physics_front_door():
    """A name the physics package exports is imported from the package: not
    from the module that defines it, and not reached as an attribute of that
    module (``rnmc.stabilize_rnmc``)."""
    exported = set(importlib.import_module("circuitgenome.sizer.physics").__all__)
    for path in _source_files():
        if path.parts[0] not in ("gmid", "square_law"):
            continue
        for module, names in _sizer_imports(path):
            if module[0] == "physics" and len(module) > 1:
                deep = exported & names
                assert not deep, f"{path} imports {sorted(deep)} from {'.'.join(module)}"
        reached = exported & {node.attr for node in ast.walk(ast.parse((SIZER / path).read_text()))
                              if isinstance(node, ast.Attribute)}
        assert not reached, f"{path} reaches {sorted(reached)} through a module"
