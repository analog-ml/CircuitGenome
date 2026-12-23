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

#: The general toolbox: the parts any circuit type can use.  None of them
#: may import the op-amp.
TOOLBOX = ("models", "loader", "devices", "network", "spice")

#: The op-amp physics sub-packages, in the order a sizer uses them: each may
#: import only from itself and the ones before it.
PHYSICS_ORDER = ("loop", "structure", "plan", "extract", "evaluate", "refine")

#: What each part of the sizer may import from the rest of it.  A part is a
#: top-level module or folder, or a module or folder inside ``opamp/``
#: (:func:`_part`).
MAY_IMPORT = {
    # the general toolbox
    "models": set(),
    "loader": {"models"},
    "devices": {"models"},
    "network": {"models", "devices"},
    "spice": {"models"},
    # the op-amp
    "opamp/models": {"models", "network"},
    "opamp/loader": {"models", "opamp/models"},
    "opamp/bench_limits": set(),
    "opamp/physics": {"models", "devices", "network", "opamp/models", "opamp/bench_limits"},
    "opamp/gmid": {"models", "devices", "network", "opamp/physics", "opamp/models"},
    "opamp/square_law": {"models", "devices", "network", "opamp/physics", "opamp/models"},
    "opamp/verify": {"models", "spice", "opamp/models", "opamp/bench_limits"},
    "opamp/retarget": {"models", "opamp/sizer", "opamp/verify", "opamp/models"},
    "opamp/knob_space": {"models", "devices", "opamp/physics", "opamp/gmid", "opamp/models"},
    "opamp/knob_search": {"models", "opamp/sizer", "opamp/verify", "opamp/models",
                          "opamp/knob_space"},
    "opamp/optimize": {"models", "opamp/verify", "opamp/models", "opamp/knob_space",
                       "opamp/knob_search"},
    "opamp/embedded": {"models", "opamp/sizer", "opamp/gmid", "opamp/models"},
    # the LDO, on top of the op-amp's dispatcher, retarget loop and knob search
    "ldo": {"models", "devices", "network", "spice", "opamp/models", "opamp/sizer",
            "opamp/gmid", "opamp/retarget", "opamp/knob_space", "opamp/knob_search",
            "opamp/embedded"},
    # the active filter, on top of the embedded op-amp
    "filter": {"models", "devices", "network", "spice", "opamp/models", "opamp/gmid",
               "opamp/embedded"},
    # the bandgap reference, on top of the embedded op-amp
    "bandgap": {"models", "devices", "network", "spice", "opamp/models", "opamp/gmid",
                "opamp/embedded"},
    # the charge pump, with the op-amp's pass for the shared bias generator
    "charge_pump": {"models", "devices", "network", "spice", "opamp/models", "opamp/gmid"},
    # the sample-and-hold, on top of the embedded op-amp
    "sample_hold": {"models", "devices", "network", "spice", "opamp/models",
                    "opamp/embedded"},
}


def _part(parts: tuple[str, ...]) -> str:
    """The part of the sizer a file or module belongs to.

    :param parts: path parts below ``circuitgenome/sizer``, of a file
        (``("opamp", "gmid", "plan.py")``) or of a module
        (``("opamp", "gmid", "plan")``).
    :returns: the first part, or ``opamp/`` and the second one for code
        inside the op-amp: ``"devices"``, ``"opamp/gmid"``,
        ``"opamp/models"``.  The op-amp package's own ``__init__.py`` is
        ``"opamp"``, and the front door is ``"__init__"``.
    """
    names = [p.removesuffix(".py") for p in parts]
    if names[0] == "opamp" and len(names) > 1 and names[1] != "__init__":
        return f"opamp/{names[1]}"
    return names[0]


def _literal_block(first_line: str) -> list[str]:
    """One literal block of the page.

    :param first_line: a regular expression the block's first line matches
        in full, once its indentation is stripped.
    :returns: the block's lines from that one on, without their three-space
        indentation, up to the first line that is not part of the block.
    """
    lines = PAGE.read_text(encoding="utf-8").splitlines()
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
        parts below ``circuitgenome.sizer`` -- ``("opamp", "physics",
        "plan", "currents")`` -- and the names taken from it, none for
        ``import x``.
        A name taken from the sizer package itself (``from . import x``)
        counts as the module ``x``.
    """
    package = ["circuitgenome", "sizer", *path.parts[:-1]]
    found = []
    for node in ast.walk(ast.parse((SIZER / path).read_text(encoding="utf-8"))):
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
                       PAGE.read_text(encoding="utf-8"))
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
    for line in _literal_block(r"size_circuit\s+opamp/sizer\.py"):
        call = re.match(r"^[│├└─ ]*(\w+)\s+((?:\w+/)*\w+\.py)\b", line)
        if not call:
            continue
        name, file = call.groups()
        defined = {node.name for node in ast.parse((SIZER / file).read_text(encoding="utf-8")).body
                   if isinstance(node, ast.FunctionDef)}
        assert name in defined, f"{name} is not defined in {file}"
        traced += 1
    assert traced >= 20


def test_docs_sizer_import_rules():
    """Rules 1-4 and 6-9 of the page: the toolbox knows no circuit type,
    op-amp physics knows no sizer, the pipelines do not know each other,
    verification stands apart, the retarget loop imports only the
    dispatcher, verification and the models, the knob space only the
    gm/Id pipeline's intent and structure, the stage slot names, the gm/Id
    table and the models, the knob search only the knob space, the
    dispatcher, verification and the models, single-circuit mode only
    the knob search, the knob space, verification and the models, and, of
    rules 11 to 13, the embedded op-amp only the dispatcher, the gm/Id
    pipeline's intent and the models, and the filter sizer and the bandgap
    sizer only the toolbox, the embedded op-amp, the op-amp's models and
    that intent; of rule 14, the charge pump sizer only the toolbox, the
    op-amp's models and the gm/Id pipeline; of rule 15, the sample-and-hold
    sizer only the toolbox, the embedded op-amp and the op-amp's models."""
    for path in _source_files():
        part = _part(path.parts)
        if part not in MAY_IMPORT:
            continue                          # the front doors and the dispatcher
        for module, _ in _sizer_imports(path):
            target = _part(module)
            if target != part:
                assert target in MAY_IMPORT[part], f"{path} imports {'.'.join(module)}"


def test_docs_toolbox_knows_no_circuit_type():
    """Rule 1 of the page, in the table itself: no part of the general
    toolbox is allowed to import any part of the op-amp."""
    assert set(TOOLBOX) <= set(MAY_IMPORT)
    for part in TOOLBOX:
        allowed = MAY_IMPORT[part]
        assert not {p for p in allowed if p.split("/")[0] == "opamp"}, part
        assert allowed <= set(TOOLBOX), part


def test_docs_toolbox_is_read_through_public_names():
    """Rule 1 of the page: code outside a toolbox part imports only its
    public names, never a ``_``-prefixed one."""
    for path in _source_files():
        part = _part(path.parts)
        for module, names in _sizer_imports(path):
            target = _part(module)
            if target in TOOLBOX and target != part:
                private = sorted(n for n in names if n.startswith("_"))
                assert not private, f"{path} imports {private} from {'.'.join(module)}"


def test_docs_physics_phase_order():
    """Rule 5 of the page: inside the op-amp physics a phase imports only
    what comes before it, and never through the front door, which holds
    every phase -- and the page and the package docstring list that order."""
    rank = {name: i for i, name in enumerate(PHYSICS_ORDER)}
    for path in _source_files():
        if path.parts[:2] != ("opamp", "physics") or len(path.parts) < 4:
            continue
        for module, _ in _sizer_imports(path):
            if module[:2] != ("opamp", "physics"):
                continue
            assert len(module) > 2, f"{path} imports the physics front door"
            assert rank[module[2]] <= rank[path.parts[2]], (
                f"{path} imports {'.'.join(module)}")

    in_tree = [p.split("/")[2] for p in _tree_paths()
               if re.fullmatch(r"opamp/physics/\w+/", p)]
    assert tuple(in_tree) == PHYSICS_ORDER

    doc = importlib.import_module("circuitgenome.sizer.opamp.physics").__doc__
    positions = [doc.index(f":mod:`.{name}`") for name in PHYSICS_ORDER]
    assert positions == sorted(positions)


def test_docs_pipelines_take_the_steps_from_the_physics_front_door():
    """A name the op-amp physics package exports is imported from the
    package: not from the module that defines it, and not reached as an
    attribute of that module (``rnmc.stabilize_rnmc``)."""
    exported = set(importlib.import_module("circuitgenome.sizer.opamp.physics").__all__)
    for path in _source_files():
        if _part(path.parts) not in ("opamp/gmid", "opamp/square_law"):
            continue
        for module, names in _sizer_imports(path):
            if module[:2] == ("opamp", "physics") and len(module) > 2:
                deep = exported & names
                assert not deep, f"{path} imports {sorted(deep)} from {'.'.join(module)}"
        tree = ast.parse((SIZER / path).read_text(encoding="utf-8"))
        reached = exported & {node.attr for node in ast.walk(tree)
                              if isinstance(node, ast.Attribute)}
        assert not reached, f"{path} reaches {sorted(reached)} through a module"
