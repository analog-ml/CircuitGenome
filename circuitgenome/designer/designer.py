"""Designer module (Layer 4): synthesize → size → SPICE-verify → export.

:func:`design` closes the loop the other layers leave manual: enumerate every
valid circuit for the chosen template(s) (synthesizer), size each with the
gm/Id sizer (recognizer + sizer), keep the circuits whose **ngspice-measured**
metrics meet the target spec, export the survivors as sized flat SPICE
netlists, and report statistics with the best design points.

Acceptance is strict: a circuit is rejected when its sizing fails, its DC bias
is infeasible (analytical or SPICE-grounded), the sizer's own gain estimate
falls more than
:data:`~circuitgenome.sizer.opamp.models.ANALYTIC_GAIN_TOL_DB` below
``gain_min_db`` (the analytic gain gate,
:func:`~circuitgenome.sizer.opamp.models.analytic_gain_gate`; issue #125 —
the SPICE bench is skipped for these), any measured spec is missed, or
a constrained spec could **not** be SPICE-measured (stage ``unverified`` —
this includes structurally unmeasurable cases such as swing/slew on
fully-differential topologies).  The affected spec fields are surfaced in the
report's ``unverified_specs``, and every rejection's detail is histogrammed in
each template's ``rejection_reasons``.

With ``retarget_rounds`` above 0, a simulated circuit that missed only
metrics the sizer steers on is first re-sized at corrected targets
(:func:`~circuitgenome.sizer.opamp.retarget.retarget_and_resize`), and its best
round is judged by the same rules.

With ``knob_search_budget`` above 0, a simulated circuit that still misses a
spec after that (the retarget loop was off, skipped it, or did not fix it)
goes to the knob search
(:func:`~circuitgenome.sizer.opamp.knob_search.knob_search`), which searches
the sizer's design knobs from the first sizing; its best point replaces the
sizing when its worst margin is better.
"""
from __future__ import annotations

import json
import re
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from dataclasses import asdict, dataclass, field
from functools import partial
from itertools import islice
from pathlib import Path
from typing import Callable, Iterable, Iterator

from ..recognizer import assign_slots, parse, recognize
from ..sizer import (
    BEST_CRITERIA,
    OPAMP_METRICS,
    SizingSpec,
    TechParams,
    analytic_gain_gate,
    bias_verdict,
    knob_search,
    load_spec,
    load_tech,
    ngspice_available,
    normalized_margins,
    pdk_netlist,
    require_scikit_learn,
    retarget_and_resize,
    simulate_metrics,
    size_circuit,
    sized_netlist,
    worst_margin,
)
from ..synthesizer import enumerate_circuits, to_flat_spice
from ..synthesizer.loader import load_modules, load_topologies
from ..synthesizer.models import TopologyTemplate
from .models import DesignReport, DesignSolution, TemplateStats

# Metric key → (SizingSpec attribute, is_min_spec) for every metric the ngspice
# rig measures: the rows of the sizer's metric table.  A constrained spec whose
# measurement comes back None rejects the candidate (stage "unverified") and is
# reported in DesignReport.unverified_specs.
_MEASURED_SPECS: dict[str, tuple[str, bool]] = {
    metric.key: (metric.spec_field, metric.is_min) for metric in OPAMP_METRICS}

_PROGRESS_EVERY = 25


def _normalize_reason(detail: str) -> str:
    """Collapse numerals to ``#`` so identical failure classes aggregate."""
    return re.sub(r"[-+]?\d+\.?\d*([eE][-+]?\d+)?", "#", detail)[:160] or "(no detail)"


@dataclass
class _Outcome:
    """Picklable per-candidate result returned by the worker."""
    index: int
    variants: dict[str, str]
    stage: str  # "accepted" | "sizing_failed" | "bias_infeasible" | "spec_failed" | "unverified" | "errors"  (rejection stages name their TemplateStats counter)
    metrics: dict[str, float | None] = field(default_factory=dict)
    margins: dict[str, float] = field(default_factory=dict)
    netlist: str = ""  # sized netlist text, only when accepted
    detail: str = ""
    notes: list[str] = field(default_factory=list)
    unverified_attrs: list[str] = field(default_factory=list)  # spec fields not measured
    retarget_rounds: int = 0  # the retarget round the final sizing came from
    knob_search_sims: int = 0  # new bench sets the knob search ran, only when accepted


def _evaluate_candidate(
    item: tuple[int, str, dict[str, str]],
    topology: TopologyTemplate,
    tech: TechParams,
    spec: SizingSpec,
    retarget_rounds: int = 0,
    knob_search_budget: int = 0,
) -> _Outcome:
    """Run one circuit through recognize → size → bias check → simulate →
    retarget → knob search → gate.

    :param item: ``(enumeration index, flat netlist text, variant names)``.
    :param topology: the circuit's topology template.
    :param tech: the technology to size and simulate in.
    :param spec: the target spec.
    :param retarget_rounds: the most retarget rounds
        (:func:`~circuitgenome.sizer.opamp.retarget.retarget_and_resize`) a
        simulated circuit that missed the spec may take; 0 skips the loop.
    :param knob_search_budget: the bench sets, the first sizing's included,
        the knob search (:func:`~circuitgenome.sizer.opamp.knob_search.knob_search`)
        may spend on a simulated circuit that still misses the spec after the
        retarget loop; 0 skips the search.
    :returns: the candidate's outcome.
    """
    index, netlist_text, variants = item
    try:
        parsed = parse(netlist_text)
        sr = recognize(parsed)
        fbr = assign_slots(sr, topology)
        result = size_circuit(parsed, sr, fbr, topology, tech, spec)
        if not result.transistors or result.solver_status not in (
                "GMID", "OPTIMAL", "FEASIBLE"):
            return _Outcome(index, variants, "sizing_failed",
                            detail=result.solver_status)
        sound, reason = bias_verdict(netlist_text, result, tech, spec)
        if not sound:
            return _Outcome(index, variants, "bias_infeasible", detail=reason)
        gated = analytic_gain_gate(result.metrics, spec)
        if gated:
            return _Outcome(index, variants, "spec_failed", detail=gated)
        sim = simulate_metrics(netlist_text, result, tech, spec)
        first, first_sim = result, sim
        rounds_taken = 0
        if retarget_rounds:
            loop = retarget_and_resize(parsed, sr, fbr, topology, tech, spec,
                                       netlist_text, result, sim, retarget_rounds)
            result, sim, rounds_taken = loop.sizing, loop.measured, loop.round
        knob_search_sims = 0
        if knob_search_budget and any(m < 0 for m in normalized_margins(sim, spec).values()):
            # The search starts from the first sizing: the default knob
            # setting at the original targets, a point of its knob space.
            search = knob_search(parsed, sr, fbr, topology, tech, spec, netlist_text,
                                 first, first_sim, knob_search_budget)
            knob_search_sims = search.bench_sets
            if worst_margin(search.measured, spec) > worst_margin(sim, spec):
                result, sim, rounds_taken = search.sizing, search.measured, 0
        metrics = {k: sim.get(k) for k in _MEASURED_SPECS}
        notes = list(sim.get("notes") or [])
        margins = normalized_margins(sim, spec)
        if any(m < 0 for m in margins.values()):
            missed = sorted(k for k, m in margins.items() if m < 0)
            return _Outcome(index, variants, "spec_failed",
                            metrics=metrics, margins=margins, notes=notes,
                            detail="missed spec(s): " + ", ".join(missed))
        unmeasured = sorted(
            attr for key, (attr, _is_min) in _MEASURED_SPECS.items()
            if getattr(spec, attr) is not None and sim.get(key) is None)
        if unmeasured:
            detail = ("constrained spec(s) not SPICE-measurable: "
                      + ", ".join(unmeasured))
            if notes:
                detail += " — " + "; ".join(notes)
            return _Outcome(index, variants, "unverified", metrics=metrics,
                            margins=margins, notes=notes, detail=detail,
                            unverified_attrs=unmeasured)
        return _Outcome(index, variants, "accepted", metrics=metrics,
                        margins=margins, notes=notes,
                        netlist=sized_netlist(netlist_text, result),
                        retarget_rounds=rounds_taken,
                        knob_search_sims=knob_search_sims)
    except Exception as e:  # count, report, and keep the run going
        return _Outcome(index, variants, "errors",
                        detail=f"{type(e).__name__}: {e}")


def _candidates(topology: TopologyTemplate, modules: dict,
                limit: int | None,
                include_infeasible: bool = False,
                ) -> Iterator[tuple[int, str, dict[str, str]]]:
    """Yield ``(index, flat netlist text, variant names)`` per valid circuit."""
    gen = enumerate_circuits(
        topology, modules, config={"include_infeasible": include_infeasible})
    for i, circuit in enumerate(islice(gen, limit), start=1):
        variants = {s: v.name for s, v in circuit.variant_map.items() if v is not None}
        yield i, to_flat_spice(circuit, name=f"circuit_{i:04d}"), variants


def _outcomes(items: Iterator, worker, workers: int) -> Iterator[_Outcome]:
    """Map ``worker`` over ``items``, in-process or via a bounded process pool.

    Chunked submission keeps memory flat on huge enumerations (the netlist
    texts of at most one chunk are alive at a time).
    """
    if workers <= 1:
        for item in items:
            yield worker(item)
        return
    chunk_size = workers * 8
    with ProcessPoolExecutor(max_workers=workers) as pool:
        while True:
            chunk = list(islice(items, chunk_size))
            if not chunk:
                return
            yield from pool.map(worker, chunk)


def _select_templates(templates: list[str] | None) -> list[TopologyTemplate]:
    topologies = load_topologies()
    if templates is None:
        return topologies
    by_name = {t.name: t for t in topologies}
    unknown = [n for n in templates if n not in by_name]
    if unknown:
        raise ValueError(
            f"unknown template(s): {', '.join(unknown)} — available: "
            f"{', '.join(sorted(by_name))}")
    return [by_name[n] for n in templates]


def _criterion_value(solution: DesignSolution, key: str | None) -> float | None:
    """What a best-point criterion ranks a solution by.

    :param solution: an accepted design.
    :param key: the criterion's metric key in
        :data:`~circuitgenome.sizer.opamp.models.BEST_CRITERIA`; ``None`` for
        ``most_robust``.
    :returns: the measured metric, or the worst margin for ``most_robust``;
        ``None`` when the criterion cannot rank the solution: the metric was
        not measured, or no measured spec constrains it (an infinite worst
        margin).
    """
    if key is None:
        return None if solution.worst_margin == float("inf") else solution.worst_margin
    return solution.metrics.get(key)


def _best_points(solutions: list[DesignSolution]) -> dict[str, DesignSolution]:
    """The best accepted design by each best-point criterion.

    :param solutions: the accepted designs.
    :returns: criterion name -> its best design, in
        :data:`~circuitgenome.sizer.opamp.models.BEST_CRITERIA` order; the
        first one wins a tie, and a criterion no design can be ranked by is
        left out.
    """
    best: dict[str, DesignSolution] = {}
    for crit, (key, pick_max) in BEST_CRITERIA.items():
        cands = [s for s in solutions if _criterion_value(s, key) is not None]
        if cands:
            best[crit] = (max if pick_max else min)(
                cands, key=lambda s: _criterion_value(s, key))
    return best


def write_sized_netlist(directory: Path, name: str, sized_text: str,
                        tech: TechParams) -> Path:
    """Write one sized netlist the way the designer exports it.

    :func:`design` writes every accepted circuit with it, and
    :func:`~circuitgenome.designer.single_circuit.optimize` its best point.

    :param directory: the folder to write into; it must exist.
    :param name: the circuit's name, e.g. ``circuit_0007``.
    :param sized_text: the sized flat netlist
        (:func:`~circuitgenome.sizer.spice.netlist.sized_netlist`).
    :param tech: the technology it was sized in.
    :returns: the path of ``<name>_sized.ckt``.  For a technology with a
        foundry library and a device map, a PDK-native sibling
        ``<name>_sized.<tech>.spice`` is written next to it.
    """
    path = directory / f"{name}_sized.ckt"
    path.write_text(sized_text)
    if tech.spice_lib and tech.device_map:
        # PDK-native sibling: directly simulatable (.lib header,
        # subckt devices, native W/L units). The generic .ckt
        # stays the canonical, recognizer-parseable form.
        (directory / f"{name}_sized.{tech.name}.spice").write_text(
            pdk_netlist(sized_text, tech, base_dir=directory))
    return path


def _write_report(report: DesignReport, output_dir: Path) -> None:
    def _solution(s: DesignSolution) -> dict:
        d = asdict(s)
        if d["worst_margin"] == float("inf"):  # unconstrained → not valid JSON
            d["worst_margin"] = None
        return d

    payload = {
        "spec": report.spec,
        "tech": report.tech,
        "unverified_specs": report.unverified_specs,
        "runtime_s": report.runtime_s,
        "templates": {name: asdict(st) for name, st in report.stats.items()},
        "best_points": {crit: s.name for crit, s in report.best_points.items()},
        "solutions": [_solution(s) for s in report.solutions],
    }
    (output_dir / "report.json").write_text(json.dumps(payload, indent=1))


def design(
    spec: SizingSpec | str | Path,
    output_dir: str | Path,
    templates: Iterable[str] | None = None,
    tech: TechParams | str | Path = "gf180mcu",
    limit: int | None = None,
    workers: int = 1,
    include_infeasible: bool = False,
    progress: Callable[[str], None] | None = None,
    retarget_rounds: int = 0,
    knob_search_budget: int = 0,
) -> DesignReport:
    """Synthesize, size and SPICE-verify circuits against ``spec``; export the
    designs that meet it.

    :param spec: the target :class:`~circuitgenome.sizer.SizingSpec`, or a path
        to its YAML file.
    :param output_dir: where the sized netlists (one ``<topology>/`` folder per
        template) and ``report.json`` are written.  Created if missing.
    :param templates: topology template names to design, or ``None`` for all.
    :param tech: technology (``TechParams``, built-in name or YAML path).  Must
        carry a gm/Id LUT — this pipeline sizes with the gm/Id sizer.
    :param limit: evaluate at most this many circuits per template
        (enumeration order); ``None`` = exhaustive.
    :param workers: parallel worker processes for size+simulate (1 = in-process).
    :param include_infeasible: when ``True``, also evaluate variants tagged
        ``bias_infeasible`` (functionally-correct wiring the default spec class
        cannot bias, e.g. the stacked-diode cascode tails, issue #111). For
        design-space exploration; these are expected to be rejected at the DC
        bias gate (the ``"bias_infeasible"`` outcome).
    :param progress: optional line sink (e.g. ``print``) for progress output.
    :param retarget_rounds: when above 0, a circuit that was simulated and
        missed only metrics the sizer steers on is re-sized at corrected
        targets, up to this many times
        (:func:`~circuitgenome.sizer.opamp.retarget.retarget_and_resize`), and
        then judged against ``spec`` as before.  ``0`` (the default) turns
        the loop off.
    :param knob_search_budget: when above 0, a circuit that was simulated and
        still misses a spec after the retarget loop (off, skipped or not
        fixed) goes to the knob search
        (:func:`~circuitgenome.sizer.opamp.knob_search.knob_search`), which may
        spend this many bench sets on it, its first sizing's included; its best
        point is then judged against ``spec`` as before.  ``0`` (the default)
        turns the search off.  The search needs scikit-learn
        (``pip install 'circuitgenome[optimize]'``).
    :returns: the :class:`~.models.DesignReport` (also written as ``report.json``).
    :raises RuntimeError: when ngspice is not on PATH (acceptance is
        SPICE-measured by definition), or when ``knob_search_budget`` is above
        0 and scikit-learn is not installed.
    :raises ValueError: for an unknown template name or a tech without a
        gm/Id LUT.
    """
    if not ngspice_available():
        raise RuntimeError(
            "the designer verifies acceptance with ngspice, which was not "
            "found on PATH — install it (e.g. `brew install ngspice`).")
    if knob_search_budget:
        require_scikit_learn()
    if not isinstance(spec, SizingSpec):
        spec = load_spec(spec)
    if not isinstance(tech, TechParams):
        tech = load_tech(tech)
    if not tech.gmid_lut:
        raise ValueError(
            f"technology '{tech.name}' has no gm/Id LUT — the designer sizes "
            "with the gm/Id pipeline (use e.g. 'gf180mcu').")

    selected = _select_templates(list(templates) if templates is not None else None)
    modules = load_modules()
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    say = progress or (lambda _line: None)

    report = DesignReport(
        spec={k: v for k, v in asdict(spec).items() if v is not None},
        tech=tech.name,
    )
    unverified_attrs: set[str] = set()
    t_run = time.perf_counter()

    for topology in selected:
        say(f"Template: {topology.name}")
        t0 = time.perf_counter()
        stats = TemplateStats(template=topology.name)
        reasons: Counter[str] = Counter()
        worker = partial(_evaluate_candidate, topology=topology, tech=tech, spec=spec,
                         retarget_rounds=retarget_rounds,
                         knob_search_budget=knob_search_budget)
        tdir = output_dir / topology.name

        for outcome in _outcomes(_candidates(topology, modules, limit,
                                             include_infeasible),
                                 worker, workers):
            stats.enumerated += 1
            if outcome.stage == "accepted":
                stats.accepted += 1
                if outcome.retarget_rounds:
                    stats.accepted_by_retarget += 1
                if outcome.knob_search_sims:
                    stats.accepted_by_knob_search += 1
                tdir.mkdir(parents=True, exist_ok=True)
                name = f"circuit_{outcome.index:04d}"
                path = write_sized_netlist(tdir, name, outcome.netlist, tech)
                report.solutions.append(DesignSolution(
                    name=name, topology=topology.name, variants=outcome.variants,
                    metrics=outcome.metrics, margins=outcome.margins,
                    worst_margin=min(outcome.margins.values(), default=float("inf")),
                    netlist_path=str(path), notes=outcome.notes,
                    retarget_rounds=outcome.retarget_rounds,
                    knob_search_sims=outcome.knob_search_sims))
            else:
                setattr(stats, outcome.stage, getattr(stats, outcome.stage) + 1)
                reasons[_normalize_reason(outcome.detail)] += 1
                unverified_attrs.update(outcome.unverified_attrs)
            if stats.enumerated % _PROGRESS_EVERY == 0:
                say(f"  {stats.enumerated} evaluated, {stats.accepted} accepted "
                    f"({time.perf_counter() - t0:.0f}s)")

        stats.runtime_s = time.perf_counter() - t0
        stats.rejection_reasons = dict(reasons.most_common())
        report.stats[topology.name] = stats
        say(f"  done: {stats.accepted}/{stats.enumerated} accepted "
            f"in {stats.runtime_s:.1f}s")

    report.best_points = _best_points(report.solutions)
    # Constrained specs that could not be measured on at least one candidate:
    # those candidates were rejected as "unverified".
    report.unverified_specs = sorted(unverified_attrs)
    report.runtime_s = time.perf_counter() - t_run
    _write_report(report, output_dir)
    return report
