"""Single-circuit mode from a netlist file: find one circuit's best design and
export it.

:func:`optimize` is the designer's front end to
:func:`~circuitgenome.sizer.opamp.optimize.optimize_knobs`.  It loads the
spec, the technology and the template by name, recognises the netlist, runs
the search, and writes the best point's sized netlist the way
:func:`~circuitgenome.designer.designer.design` exports a design, next to a
trace of every point it tried.  :doc:`/theory/single_circuit_mode` explains
the search.
"""
from __future__ import annotations

import json
import math
from dataclasses import asdict
from pathlib import Path
from typing import Callable

from ..recognizer import assign_slots, parse, recognize
from ..sizer import (
    OptimizeResult,
    SizingSpec,
    TechParams,
    load_spec,
    load_tech,
    ngspice_available,
    optimize_knobs,
    require_pycma,
    sized_netlist,
)
from .circuit_types import require_opamp_template
from .designer import _select_templates, write_sized_netlist


def optimize(
    netlist: str | Path,
    topology: str,
    spec: SizingSpec | str | Path,
    output_dir: str | Path,
    tech: TechParams | str | Path = "gf180mcu",
    objective: str = "most_robust",
    budget: int = 300,
    workers: int = 1,
    seed: int = 0,
    progress: Callable[[str], None] | None = None,
) -> OptimizeResult:
    """Find the best design of one circuit and write it, with a trace of the run.

    The best point is written even when no point meets the spec, so the
    closest miss can be inspected; the result's ``met`` and the trace say
    whether it meets the spec.  In ``output_dir``, with ``<name>`` the netlist
    file's name without its extension (a ``.subckt`` name that spells out every
    module can be too long for a file name):

    * ``<name>_sized.ckt``, and for a foundry technology its PDK-native
      sibling, as :func:`~circuitgenome.designer.designer.design` writes them
      (:func:`~circuitgenome.designer.designer.write_sized_netlist`); not
      written when no point could be sized;
    * ``<name>_trace.json``: the run's settings, why it stopped, and every
      point it tried with its knobs, status, metrics, margins and objective
      value.

    :param netlist: the path of the circuit's flat, unsized SPICE netlist
        (e.g. from ``circuitgenome synthesize``).
    :param topology: the name of the topology template it was built from.
    :param spec: the target :class:`~circuitgenome.sizer.SizingSpec`, or a
        path to its YAML file; a hard constraint.
    :param output_dir: where the files are written; created if missing.
    :param tech: technology (``TechParams``, built-in name or YAML path); it
        must carry a gm/Id table.
    :param objective: a name in
        :data:`~circuitgenome.sizer.opamp.models.BEST_CRITERIA`: what the best
        design is best at among the points that meet the spec.
    :param budget: the most bench sets the run spends, the start's included
        (see :func:`~circuitgenome.sizer.opamp.optimize.optimize_knobs`).
    :param workers: processes that measure a generation in parallel; 1 (the
        default) measures in this process.  A script that passes more must
        call this under ``if __name__ == "__main__":``, as any script that
        starts worker processes must.
    :param seed: seeds the search; the same seed gives the same run at any
        number of workers.
    :param progress: optional line sink (e.g. ``print``) for a line per
        generation.
    :returns: the search's :class:`~circuitgenome.sizer.opamp.optimize.OptimizeResult`.
    :raises RuntimeError: when ngspice is not on PATH, or pycma is not
        installed.
    :raises ValueError: for an unknown template or objective, a template of
        another circuit type than the op-amp (an LDO is sized from its
        synthesized circuit, by :func:`~.designer.design`), a technology
        without a gm/Id table, a budget below 1, or ``most_robust`` with a
        spec that constrains no metric.
    """
    require_opamp_template(topology)
    if not ngspice_available():
        raise RuntimeError(
            "single-circuit mode measures every design with ngspice, which was "
            "not found on PATH — install it (e.g. `brew install ngspice`).")
    cma = require_pycma()
    if not isinstance(spec, SizingSpec):
        spec = load_spec(spec)
    if not isinstance(tech, TechParams):
        tech = load_tech(tech)
    if not tech.gmid_lut:
        raise ValueError(
            f"technology '{tech.name}' has no gm/Id LUT — single-circuit mode "
            "turns the gm/Id sizer's knobs (use e.g. 'gf180mcu').")
    template = _select_templates([topology])[1][0]
    netlist_text = Path(netlist).read_text(encoding="utf-8")
    parsed = parse(netlist_text)
    sr_result = recognize(parsed)
    fbr_result = assign_slots(sr_result, template)
    result = optimize_knobs(parsed, sr_result, fbr_result, template, tech, spec,
                            netlist_text, objective, budget, workers=workers,
                            seed=seed, progress=progress)

    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    name = Path(netlist).stem
    if result.sizing is not None:
        write_sized_netlist(output_dir, name,
                            sized_netlist(netlist_text, result.sizing), tech)
    run = {"netlist": str(netlist), "topology": topology, "tech": tech.name,
           "spec": {k: v for k, v in asdict(spec).items() if v is not None},
           "objective": objective, "budget": budget, "seed": seed,
           "cma_version": cma.__version__, "popsize": result.popsize}
    _write_trace(output_dir / f"{name}_trace.json", run, result)
    return result


def _write_trace(path: Path, run: dict, result: OptimizeResult) -> None:
    """Write a run's trace as JSON.

    :param path: the file.
    :param run: the run's settings, written first.
    :param result: the run's result.
    """
    def finite(value: float) -> float | None:
        """``value``, or ``None`` when it is infinite (not valid JSON).

        :param value: a point's worst margin, as a fraction of the spec.
        :returns: ``value``, or ``None`` when it is infinite or not a
            number.
        """
        return value if math.isfinite(value) else None

    payload = {
        **run,
        "knobs": [asdict(k) for k in result.knobs],
        "stop": result.stop,
        "bench_sets": result.bench_sets,
        "points": len(result.trace),
        "best": result.best,
        "met": result.met,
        "evaluations": [{**asdict(p), "worst_margin": finite(p.worst_margin)}
                        for p in result.trace],
    }
    path.write_text(json.dumps(payload, indent=1), encoding="utf-8")
