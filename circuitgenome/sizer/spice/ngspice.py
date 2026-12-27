"""Running ngspice: one deck in, a table or the printed text out.

Measurement-agnostic.  A run is single-threaded and bounded by CPU time, so a
busy machine slows a healthy run down instead of turning it into a missing
measurement.  :func:`run` returns the table a deck writes with ``wrdata``,
:func:`run_capture` the text it prints; both return ``None`` for a run that
does not finish.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

#: CPU seconds one ngspice run may use.  Bounded by CPU rather than wall-clock
#: time, so a busy machine slows a healthy run down instead of turning it into
#: a missing measurement; the slowest healthy bench measured (a sized RNMC FD
#: settling transient) uses ~3 s.
_CPU_LIMIT_S = 60
#: Wall-clock backstop for a run that stalls without using CPU.
_WALL_LIMIT_S = 600
#: Read by ngspice from its working directory after the system ``spinit``,
#: which may ask for one OpenMP thread per core: parallel benches then
#: oversubscribe the machine, and 8 threads burned ~4x the CPU of one.
_SPICEINIT = "set num_threads=1\n"

#: Deck line of solver tolerances for a reading good to microvolts.
#: ngspice's default ``reltol`` of 0.1 % lets a 0.5 V node settle half a
#: millivolt off, by an amount that depends on how a sweep reaches it: too
#: loose for a regulator's millivolt-level regulation or a reference's drift.
PRECISE_OPTIONS = ".options reltol=1e-6 vntol=1e-9 abstol=1e-15\n"


def ngspice_available() -> bool:
    """True if the ``ngspice`` binary is on PATH.

    :returns: ``True`` when it is, ``False`` otherwise.
    """
    return shutil.which("ngspice") is not None


def _limit_cpu() -> None:
    """Child-process hook: cap the run's CPU time (POSIX ``RLIMIT_CPU``)."""
    import resource
    resource.setrlimit(resource.RLIMIT_CPU, (_CPU_LIMIT_S, _CPU_LIMIT_S))


def _ngspice(sp: Path) -> subprocess.CompletedProcess | None:
    """Run deck file ``sp`` in ngspice -b from its own directory --
    single-threaded and CPU-time limited; ``None`` when it does not finish.

    :param sp: the deck file; a ``.spiceinit`` is written beside it.
    :returns: the finished process, with its printed text; ``None`` when
        ngspice cannot be started, runs past the wall-clock limit or is
        killed (the CPU limit).
    """
    (sp.parent / ".spiceinit").write_text(_SPICEINIT, encoding="utf-8")
    try:
        p = subprocess.run(
            ["ngspice", "-b", sp.name], cwd=sp.parent, capture_output=True,
            text=True, timeout=_WALL_LIMIT_S,
            preexec_fn=_limit_cpu if os.name == "posix" else None)
    except Exception:
        return None
    return None if p.returncode < 0 else p   # < 0: killed (e.g. the CPU limit)


def run(deck: str) -> np.ndarray | None:
    """Run ``deck`` in ngspice -b and return the table its ``wrdata`` writes.

    :param deck: The netlist, with ``__OUT__`` where the wrdata filename goes
        and a ``.control`` block ending in ``wrdata __OUT__ <vectors>``; that
        line names the vectors the table holds.
    :returns: The wrdata table, or ``None`` on failure.
    """
    with tempfile.TemporaryDirectory() as d:
        out = Path(d) / "o.dat"
        sp = Path(d) / "deck.sp"
        sp.write_text(deck.replace("__OUT__", str(out)), encoding="utf-8")
        if _ngspice(sp) is None or not out.exists():
            return None
        try:
            data = np.loadtxt(out)
        except Exception:
            return None
        return np.atleast_2d(data)


def run_capture(deck: str) -> str | None:
    """Run ``deck`` in ngspice -b and return what it prints.

    :param deck: the netlist, with a ``.control`` block whose ``print``
        commands write the values to read.
    :returns: ngspice's standard output, or ``None`` when the run fails.
    """
    with tempfile.TemporaryDirectory() as d:
        sp = Path(d) / "deck.sp"
        sp.write_text(deck, encoding="utf-8")
        p = _ngspice(sp)
        return p.stdout if p is not None else None
