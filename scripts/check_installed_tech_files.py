"""Check that an installed CircuitGenome ships every file its built-in techs use.

The test suite cannot catch a data file the wheel leaves out: it imports the
source tree, where every file is present whether the wheel ships it or not.
The vendored SKY130 models reached ``main`` that way and were caught only at
release time (#210).  Run this script with the Python of a clean environment
the wheel was installed into::

    uv build
    uv venv /tmp/wheel-env
    uv pip install --python /tmp/wheel-env dist/*.whl
    /tmp/wheel-env/bin/python scripts/check_installed_tech_files.py

Build from a clean checkout: setuptools reuses the file list of a leftover
``circuitgenome.egg-info/``, so a stale one can ship files the package data
no longer names, and the check then passes when CI's would fail.

For every built-in ``tech_*.yaml`` it loads the tech as a user would, then
checks that each file the tech points to (``spice_model``, ``gmid_lut``,
``iv_table``, ``bjt_table``, ``spice_lib.file`` and ``spice_lib.design``), and each file those SPICE
libraries pull in with ``.include`` or ``.lib``, is inside the installed
package.  It exits with status 1 when one is missing.
"""
import re
import sys
from pathlib import Path

import circuitgenome
from circuitgenome.sizer.loader import load_tech

PACKAGE_DIR = Path(circuitgenome.__file__).resolve().parent

#: A quoted file name after ``.include``, ``.inc`` or ``.lib``.
_INCLUDE = re.compile(r"""^\s*\.(?:include|inc|lib)\s+["']([^"']+)["']""",
                      re.IGNORECASE | re.MULTILINE)


def spice_files(roots: list[Path]) -> set[Path]:
    """The SPICE files ``roots`` and every file they include, recursively.

    :param roots: SPICE files to start from.
    :returns: Their resolved paths and those of every file they ``.include``
        or ``.lib``, read relative to the including file, as ngspice does.
    """
    found, pending = set(), [p.resolve() for p in roots]
    while pending:
        path = pending.pop()
        if path in found:
            continue
        found.add(path)
        if path.is_file():
            pending += [(path.parent / name).resolve()
                        for name in _INCLUDE.findall(path.read_text(encoding="utf-8"))]
    return found


def tech_files(tech_name: str) -> set[Path]:
    """Every file the built-in tech ``tech_name`` needs at run time.

    :param tech_name: The tech's short name, e.g. ``"sky130"``.
    :returns: Resolved paths of its gm/Id, I–V and PNP tables and its SPICE files,
        with everything those include.
    """
    tech = load_tech(tech_name)
    lib = tech.spice_lib
    spice_roots = [Path(p) for p in (tech.spice_model, lib and lib.file,
                                     lib and lib.design) if p]
    tables = {Path(p).resolve() for p in (tech.gmid_lut, tech.iv_table, tech.bjt_table) if p}
    return tables | spice_files(spice_roots)


def main() -> int:
    """Check every built-in tech's files and print one line per file.

    :returns: ``0`` when every file is inside the installed package, ``1``
        when one is missing, ``2`` when run against the source tree.
    """
    if "site-packages" not in PACKAGE_DIR.parts:
        print(f"circuitgenome imports from {PACKAGE_DIR}, not an installed wheel; "
              "run this with the Python of the environment the wheel went into.")
        return 2
    missing = 0
    for yaml_path in sorted((PACKAGE_DIR / "sizer" / "config").glob("tech_*.yaml")):
        name = yaml_path.stem[len("tech_"):]
        for path in sorted(tech_files(name)):
            shipped = path.is_file() and PACKAGE_DIR in path.parents
            missing += not shipped
            shown = path.relative_to(PACKAGE_DIR) if PACKAGE_DIR in path.parents else path
            print(f"{'ok' if shipped else 'MISSING':7}  {name:8}  {shown}")
    print(f"{missing} missing file(s) under {PACKAGE_DIR}")
    return 1 if missing else 0


if __name__ == "__main__":
    sys.exit(main())
