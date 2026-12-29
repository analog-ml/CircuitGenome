"""Designer module (Layer 4): synthesize → size → SPICE-verify → export.

:func:`design` closes the loop the other layers leave manual: enumerate every
valid circuit for the chosen template(s) (synthesizer), size each with the
gm/Id sizer (recognizer + sizer), keep the circuits whose **ngspice-measured**
metrics meet the target spec, export the survivors as sized flat SPICE
netlists, and report statistics with the best design points.

It designs one circuit type per run (:mod:`~.circuit_types`): op-amps, each
evaluated by :func:`_evaluate_candidate`, LDOs by :func:`_evaluate_ldo`,
comparators by :func:`_evaluate_comparator`, VCOs by :func:`_evaluate_vco`,
active filters by :func:`_evaluate_filter`, bandgap references by
:func:`_evaluate_bandgap`, charge pumps by :func:`_evaluate_charge_pump`, or
sample-and-holds by :func:`_evaluate_sample_hold`.
All eight judge the measurement the same way (:func:`_judge`).  The rest of
this docstring describes the op-amp's evaluation; an LDO, a comparator, a
VCO, a filter, a bandgap, a charge pump or a sample-and-hold is sized from
its synthesized circuit (none has a recognizer) and has no gain gate; of the
seven only the LDO has a retarget loop
(:func:`~circuitgenome.sizer.ldo.retarget.retarget_ldo`) and a knob search
(:func:`~circuitgenome.sizer.ldo.knob_search.knob_search_ldo`).  A comparator that
decides the wrong way, a VCO that does not oscillate rail to rail, a
bandgap that does not start up, or a sample-and-hold that does not settle
within its track phase, is rejected before its metrics are judged.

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
    OPAMP_METRICS,
    SizingSpec,
    TechParams,
    analytic_gain_gate,
    bias_verdict,
    knob_search,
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
from ..sizer.bandgap import BANDGAP_METRICS, simulate_bandgap, size_bandgap
from ..sizer.charge_pump import CHARGE_PUMP_METRICS, simulate_charge_pump, size_charge_pump
from ..sizer.sample_hold import SAMPLE_HOLD_METRICS, simulate_sample_hold, size_sample_hold
from ..sizer.comparator import COMPARATOR_METRICS, simulate_comparator, size_comparator
from ..sizer.comparator.verify import DECISIONS
from ..sizer.filter import FILTER_METRICS, simulate_filter, size_filter
from ..sizer.ldo import LDO_METRICS, knob_search_ldo, retarget_ldo, simulate_ldo, size_ldo
from ..sizer.vco import VCO_METRICS, simulate_vco, size_vco
from ..sizer.models import MetricDef, SizingResult
from ..sizer.models import normalized_margins as table_margins
from ..sizer.models import worst_margin as table_worst_margin
from ..synthesizer import enumerate_circuits, to_flat_spice
from ..synthesizer.loader import load_circuit_type
from ..synthesizer.models import SynthesizedCircuit, TopologyTemplate
from .models import DesignReport, DesignSolution, TemplateStats

_PROGRESS_EVERY = 25


def _normalize_reason(detail: str) -> str:
    """Collapse numerals to ``#`` so identical failure classes aggregate.

    :param detail: a rejected candidate's reason text.
    :returns: the text with every number replaced by ``#``, cut to 160
        characters; ``"(no detail)"`` for an empty text.
    """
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
    ibias_a: float | None = None  # the bias current the sizer chose, only when accepted


def _judge(index: int, variants: dict[str, str], measured: dict, spec,
           metrics: tuple[MetricDef, ...], netlist_text: str, result: SizingResult,
           **accepted: int | float | None) -> _Outcome:
    """Judge a measured candidate against the spec by its type's metric table.

    A missed metric rejects it (``spec_failed``); then a constrained metric
    that could not be measured (``unverified``); otherwise it is accepted.

    :param index: the candidate's enumeration index.
    :param variants: slot name -> variant name.
    :param measured: metric key -> measured value, with ``notes``.
    :param spec: the target spec.
    :param metrics: the circuit type's metric table.
    :param netlist_text: the candidate's unsized netlist.
    :param result: its sizing, written into the netlist when accepted.
    :param accepted: extra :class:`_Outcome` fields for an accepted candidate.
    :returns: the outcome.
    """
    values = {m.key: measured.get(m.key) for m in metrics}
    notes = list(measured.get("notes") or [])
    margins = table_margins(measured, spec, metrics)
    if any(m < 0 for m in margins.values()):
        missed = sorted(k for k, m in margins.items() if m < 0)
        return _Outcome(index, variants, "spec_failed",
                        metrics=values, margins=margins, notes=notes,
                        detail="missed spec(s): " + ", ".join(missed))
    unmeasured = sorted(m.spec_field for m in metrics
                        if getattr(spec, m.spec_field) is not None
                        and measured.get(m.key) is None)
    if unmeasured:
        detail = "constrained spec(s) not SPICE-measurable: " + ", ".join(unmeasured)
        if notes:
            detail += " — " + "; ".join(notes)
        return _Outcome(index, variants, "unverified", metrics=values,
                        margins=margins, notes=notes, detail=detail,
                        unverified_attrs=unmeasured)
    return _Outcome(index, variants, "accepted", metrics=values, margins=margins,
                    notes=notes, netlist=sized_netlist(netlist_text, result),
                    **accepted)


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

    :param item: ``(enumeration index, flat netlist text, variant names)``,
        optionally followed by the synthesized circuit, which is not read.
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
    index, netlist_text, variants = item[:3]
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
        return _judge(index, variants, sim, spec, OPAMP_METRICS, netlist_text, result,
                      retarget_rounds=rounds_taken, knob_search_sims=knob_search_sims)
    except Exception as e:  # count, report, and keep the run going
        return _Outcome(index, variants, "errors",
                        detail=f"{type(e).__name__}: {e}")


def _evaluate_ldo(
    item: tuple[int, str, dict[str, str], SynthesizedCircuit],
    topology: TopologyTemplate,
    tech: TechParams,
    spec,
    retarget_rounds: int = 0,
    knob_search_budget: int = 0,
) -> _Outcome:
    """Run one LDO through size → bias check → simulate → retarget → knob
    search → gate.

    The LDO is sized from its synthesized circuit
    (:func:`~circuitgenome.sizer.ldo.sizer.size_ldo`); a sizing the sizer
    finds unbiasable (``bias_feasible`` false: the error amplifier cannot bias
    or cannot reach the pass gate's levels) is rejected before SPICE.  The
    benches (:func:`~circuitgenome.sizer.ldo.verify.simulate_ldo`) then
    measure it, and :func:`_judge` judges the measurement.

    :param item: ``(enumeration index, flat netlist text, variant names,
        synthesized circuit)``.
    :param topology: the circuit's topology template (unused: the circuit
        carries it).
    :param tech: the technology to size and simulate in.
    :param spec: the target :class:`~circuitgenome.sizer.ldo.models.LdoSpec`.
    :param retarget_rounds: the most retarget rounds
        (:func:`~circuitgenome.sizer.ldo.retarget.retarget_ldo`) a simulated
        LDO that missed the spec may take; 0 skips the loop.
    :param knob_search_budget: the bench sets, the first sizing's included,
        the knob search
        (:func:`~circuitgenome.sizer.ldo.knob_search.knob_search_ldo`) may
        spend on a simulated LDO that still misses the spec after the
        retarget loop; 0 skips the search.
    :returns: the candidate's outcome; an accepted one carries the bias
        current the sizer chose.
    """
    index, netlist_text, variants, circuit = item
    try:
        try:
            result = size_ldo(circuit, tech, spec)
        except ValueError as e:
            return _Outcome(index, variants, "sizing_failed", detail=str(e))
        if not result.transistors:
            return _Outcome(index, variants, "sizing_failed", detail=result.solver_status)
        if not result.bias_feasible:
            return _Outcome(index, variants, "bias_infeasible",
                            detail=next(iter(result.warnings), "bias infeasible"))
        measured = simulate_ldo(netlist_text, result, tech, spec)
        first, first_measured = result, measured
        rounds_taken = 0
        if retarget_rounds:
            loop = retarget_ldo(circuit, tech, spec, netlist_text, result, measured,
                                retarget_rounds)
            result, measured, rounds_taken = loop.sizing, loop.measured, loop.round
        knob_search_sims = 0
        if knob_search_budget and any(
                m < 0 for m in table_margins(measured, spec, LDO_METRICS).values()):
            # As for an op-amp, the search starts from the first sizing.
            search = knob_search_ldo(circuit, tech, spec, netlist_text, first,
                                     first_measured, knob_search_budget)
            knob_search_sims = search.bench_sets
            if (table_worst_margin(search.measured, spec, LDO_METRICS)
                    > table_worst_margin(measured, spec, LDO_METRICS)):
                result, measured, rounds_taken = search.sizing, search.measured, 0
        return _judge(index, variants, measured, spec, LDO_METRICS, netlist_text,
                      result, ibias_a=result.ibias_a, retarget_rounds=rounds_taken,
                      knob_search_sims=knob_search_sims)
    except Exception as e:  # count, report, and keep the run going
        return _Outcome(index, variants, "errors",
                        detail=f"{type(e).__name__}: {e}")


def _evaluate_comparator(
    item: tuple[int, str, dict[str, str], SynthesizedCircuit],
    topology: TopologyTemplate,
    tech: TechParams,
    spec,
) -> _Outcome:
    """Run one comparator through size → headroom check → simulate → gate.

    The comparator is sized from its synthesized circuit
    (:func:`~circuitgenome.sizer.comparator.sizer.size_comparator`); one whose
    input pair leaves the tail switch no headroom is rejected before SPICE.
    The bench (:func:`~circuitgenome.sizer.comparator.verify.simulate_comparator`)
    then measures it.  A comparator that decides any of the bench's decisions
    the wrong way fails, whatever its metrics; otherwise :func:`_judge` judges
    the measurement.

    :param item: ``(enumeration index, flat netlist text, variant names,
        synthesized circuit)``.
    :param topology: the circuit's topology template (unused: the circuit
        carries it).
    :param tech: the technology to size and simulate in.
    :param spec: the target :class:`~circuitgenome.sizer.comparator.models.ComparatorSpec`.
    :returns: the candidate's outcome.
    """
    index, netlist_text, variants, circuit = item
    try:
        try:
            result = size_comparator(circuit, tech, spec)
        except ValueError as e:
            return _Outcome(index, variants, "sizing_failed", detail=str(e))
        if not result.bias_feasible:
            return _Outcome(index, variants, "bias_infeasible",
                            detail=next(iter(result.warnings), "bias infeasible"))
        measured = simulate_comparator(netlist_text, result, tech, spec)
        wrong = measured.get("wrong_decisions")
        if wrong:
            values = {m.key: measured.get(m.key) for m in COMPARATOR_METRICS}
            return _Outcome(
                index, variants, "spec_failed", metrics=values,
                margins=table_margins(measured, spec, COMPARATOR_METRICS),
                notes=list(measured.get("notes") or []),
                detail=f"decided {wrong} of {DECISIONS} decisions the wrong way at "
                       f"±{spec.overdrive_v * 1e3:g} mV")
        return _judge(index, variants, measured, spec, COMPARATOR_METRICS, netlist_text,
                      result)
    except Exception as e:  # count, report, and keep the run going
        return _Outcome(index, variants, "errors",
                        detail=f"{type(e).__name__}: {e}")


def _evaluate_vco(
    item: tuple[int, str, dict[str, str], SynthesizedCircuit],
    topology: TopologyTemplate,
    tech: TechParams,
    spec,
) -> _Outcome:
    """Run one VCO through size → threshold check → simulate → gate.

    The VCO is sized from its synthesized circuit
    (:func:`~circuitgenome.sizer.vco.sizer.size_vco`); one whose ``vctrl_min``
    does not turn its starving devices on is rejected before SPICE.  The bench
    (:func:`~circuitgenome.sizer.vco.verify.simulate_vco`) then measures it.  A
    ring that does not oscillate rail to rail at either end of the control
    range fails, whatever its metrics; otherwise :func:`_judge` judges the
    measurement.

    :param item: ``(enumeration index, flat netlist text, variant names,
        synthesized circuit)``.
    :param topology: the circuit's topology template (unused: the circuit
        carries it).
    :param tech: the technology to size and simulate in.
    :param spec: the target :class:`~circuitgenome.sizer.vco.models.VcoSpec`.
    :returns: the candidate's outcome.
    """
    index, netlist_text, variants, circuit = item
    try:
        try:
            result = size_vco(circuit, tech, spec)
        except ValueError as e:
            return _Outcome(index, variants, "sizing_failed", detail=str(e))
        if not result.bias_feasible:
            return _Outcome(index, variants, "bias_infeasible",
                            detail=next(iter(result.warnings), "bias infeasible"))
        measured = simulate_vco(netlist_text, result, tech, spec)
        stalled = measured.get("not_oscillating")
        if stalled:
            values = {m.key: measured.get(m.key) for m in VCO_METRICS}
            at = " and ".join(f"{v:g} V" for v in stalled)
            return _Outcome(
                index, variants, "spec_failed", metrics=values,
                margins=table_margins(measured, spec, VCO_METRICS),
                notes=list(measured.get("notes") or []),
                detail=f"does not oscillate rail to rail at vctrl = {at}")
        return _judge(index, variants, measured, spec, VCO_METRICS, netlist_text, result)
    except Exception as e:  # count, report, and keep the run going
        return _Outcome(index, variants, "errors",
                        detail=f"{type(e).__name__}: {e}")


def _evaluate_filter(
    item: tuple[int, str, dict[str, str], SynthesizedCircuit],
    topology: TopologyTemplate,
    tech: TechParams,
    spec,
) -> _Outcome:
    """Run one active filter through size → simulate → gate.

    The filter is sized from its synthesized circuit
    (:func:`~circuitgenome.sizer.filter.sizer.size_filter`); one whose op-amp
    the op-amp sizer cannot size or bias is rejected before SPICE.  The bench
    (:func:`~circuitgenome.sizer.filter.verify.simulate_filter`) then measures
    it at the bias current the sizer kept, and :func:`_judge` judges the
    measurement.

    :param item: ``(enumeration index, flat netlist text, variant names,
        synthesized circuit)``.
    :param topology: the circuit's topology template (unused: the circuit
        carries it).
    :param tech: the technology to size and simulate in.
    :param spec: the target :class:`~circuitgenome.sizer.filter.models.FilterSpec`.
    :returns: the candidate's outcome.
    """
    index, netlist_text, variants, circuit = item
    try:
        try:
            result = size_filter(circuit, tech, spec)
        except ValueError as e:
            return _Outcome(index, variants, "sizing_failed", detail=str(e))
        if not result.transistors:
            return _Outcome(index, variants, "sizing_failed", detail=result.solver_status)
        if not result.bias_feasible:
            return _Outcome(index, variants, "bias_infeasible",
                            detail=next(iter(result.warnings), "bias infeasible"))
        measured = simulate_filter(netlist_text, result, tech, spec)
        return _judge(index, variants, measured, spec, FILTER_METRICS, netlist_text,
                      result, ibias_a=result.ibias_a)
    except Exception as e:  # count, report, and keep the run going
        return _Outcome(index, variants, "errors",
                        detail=f"{type(e).__name__}: {e}")


def _evaluate_bandgap(
    item: tuple[int, str, dict[str, str], SynthesizedCircuit],
    topology: TopologyTemplate,
    tech: TechParams,
    spec,
) -> _Outcome:
    """Run one bandgap reference through size → simulate → gate.

    The bandgap is sized from its synthesized circuit
    (:func:`~circuitgenome.sizer.bandgap.sizer.size_bandgap`); one whose
    op-amp the op-amp sizer cannot size, or whose spec the PNP table does
    not cover, is rejected before SPICE.  The bench
    (:func:`~circuitgenome.sizer.bandgap.verify.simulate_bandgap`) then
    measures it.  A bandgap that does not start up fails, whatever else
    could be read; one whose start-up run gave no result is ``unverified``,
    since nothing is known about it; otherwise :func:`_judge` judges the
    measurement.

    The op-amp sizer's own bias check is not a gate here.  The op-amp's
    inputs rest at a PNP's voltage, about 0.7 V, where that check finds a
    cascode tail under an NMOS pair short of headroom; in ngspice those
    bandgaps regulate like the others, so the measurement decides.

    :param item: ``(enumeration index, flat netlist text, variant names,
        synthesized circuit)``.
    :param topology: the circuit's topology template (unused: the circuit
        carries it).
    :param tech: the technology to size and simulate in.
    :param spec: the target :class:`~circuitgenome.sizer.bandgap.models.BandgapSpec`.
    :returns: the candidate's outcome.
    """
    index, netlist_text, variants, circuit = item
    try:
        try:
            result = size_bandgap(circuit, tech, spec)
        except ValueError as e:
            return _Outcome(index, variants, "sizing_failed", detail=str(e))
        if not result.metrics:
            return _Outcome(index, variants, "sizing_failed", detail=result.solver_status)
        measured = simulate_bandgap(netlist_text, result, tech, spec)
        if not measured["started"]:
            # False: it ran and stayed down.  None: the start-up run gave no result.
            stage = "unverified" if measured["started"] is None else "spec_failed"
            return _Outcome(
                index, variants, stage,
                metrics={m.key: measured.get(m.key) for m in BANDGAP_METRICS},
                notes=list(measured["notes"]), detail="; ".join(measured["notes"]))
        return _judge(index, variants, measured, spec, BANDGAP_METRICS, netlist_text,
                      result)
    except Exception as e:  # count, report, and keep the run going
        return _Outcome(index, variants, "errors",
                        detail=f"{type(e).__name__}: {e}")


def _evaluate_charge_pump(
    item: tuple[int, str, dict[str, str], SynthesizedCircuit],
    topology: TopologyTemplate,
    tech: TechParams,
    spec,
) -> _Outcome:
    """Run one charge pump through size → simulate → gate.

    The pump is sized from its synthesized circuit
    (:func:`~circuitgenome.sizer.charge_pump.sizer.size_charge_pump`); one
    whose output range leaves a branch too little room is rejected before
    SPICE, with the sizer's own reason, and so is one whose bias generator
    the sizer finds infeasible.  The bench
    (:func:`~circuitgenome.sizer.charge_pump.verify.simulate_charge_pump`)
    then measures it, and :func:`_judge` judges the measurement.

    :param item: ``(enumeration index, flat netlist text, variant names,
        synthesized circuit)``.
    :param topology: the circuit's topology template (unused: the circuit
        carries it).
    :param tech: the technology to size and simulate in.
    :param spec: the target
        :class:`~circuitgenome.sizer.charge_pump.models.ChargePumpSpec`.
    :returns: the candidate's outcome.
    """
    index, netlist_text, variants, circuit = item
    try:
        result = size_charge_pump(circuit, tech, spec)
        if not result.transistors:
            return _Outcome(index, variants, "sizing_failed",
                            detail=next(iter(result.warnings), result.solver_status))
        if not result.bias_feasible:
            return _Outcome(index, variants, "bias_infeasible",
                            detail=next(iter(result.warnings), "bias infeasible"))
        measured = simulate_charge_pump(netlist_text, result, tech, spec)
        return _judge(index, variants, measured, spec, CHARGE_PUMP_METRICS, netlist_text,
                      result)
    except Exception as e:  # count, report, and keep the run going
        return _Outcome(index, variants, "errors",
                        detail=f"{type(e).__name__}: {e}")


def _evaluate_sample_hold(
    item: tuple[int, str, dict[str, str], SynthesizedCircuit],
    topology: TopologyTemplate,
    tech: TechParams,
    spec,
) -> _Outcome:
    """Run one sample-and-hold through size → simulate → gate.

    The circuit is sized from its synthesized circuit
    (:func:`~circuitgenome.sizer.sample_hold.sizer.size_sample_hold`); one
    whose follower the op-amp sizer cannot size or bias is rejected before
    SPICE.  The bench
    (:func:`~circuitgenome.sizer.sample_hold.verify.simulate_sample_hold`)
    then measures it.  A circuit whose output has not settled when the track
    phase ends fails, whatever else was read: it samples a voltage that is
    still moving.  Otherwise :func:`_judge` judges the measurement.

    :param item: ``(enumeration index, flat netlist text, variant names,
        synthesized circuit)``.
    :param topology: the circuit's topology template (unused: the circuit
        carries it).
    :param tech: the technology to size and simulate in.
    :param spec: the target
        :class:`~circuitgenome.sizer.sample_hold.models.SampleHoldSpec`.
    :returns: the candidate's outcome.
    """
    index, netlist_text, variants, circuit = item
    try:
        result = size_sample_hold(circuit, tech, spec)
        if not result.metrics:
            return _Outcome(index, variants, "sizing_failed", detail=result.solver_status)
        if not result.bias_feasible:
            return _Outcome(index, variants, "bias_infeasible",
                            detail=next(iter(result.warnings), "bias infeasible"))
        measured = simulate_sample_hold(netlist_text, result, tech, spec)
        if measured["acquisition_time_s"] is None and measured["pedestal_v"] is not None:
            return _Outcome(
                index, variants, "spec_failed",
                metrics={m.key: measured.get(m.key) for m in SAMPLE_HOLD_METRICS},
                margins=table_margins(measured, spec, SAMPLE_HOLD_METRICS),
                notes=list(measured["notes"]),
                detail="does not settle within the track phase")
        return _judge(index, variants, measured, spec, SAMPLE_HOLD_METRICS, netlist_text,
                      result)
    except Exception as e:  # count, report, and keep the run going
        return _Outcome(index, variants, "errors",
                        detail=f"{type(e).__name__}: {e}")


def _candidates(topology: TopologyTemplate, modules: dict,
                limit: int | None,
                include_infeasible: bool = False,
                ) -> Iterator[tuple[int, str, dict[str, str], SynthesizedCircuit]]:
    """Yield ``(index, flat netlist text, variant names, circuit)`` per valid
    circuit: the netlist for the circuit types sized from text, the circuit
    for those sized from it (every type but the op-amp).

    :param topology: the topology template to enumerate.
    :param modules: slot category -> the module variants that can fill it.
    :param limit: yield at most this many circuits; ``None`` yields all.
    :param include_infeasible: also yield the variants tagged
        ``bias_infeasible``.
    :yields: ``(index from 1, flat netlist text, slot name -> variant name,
        synthesized circuit)``, in enumeration order.
    """
    gen = enumerate_circuits(
        topology, modules, config={"include_infeasible": include_infeasible})
    for i, circuit in enumerate(islice(gen, limit), start=1):
        variants = {s: v.name for s, v in circuit.variant_map.items() if v is not None}
        yield i, to_flat_spice(circuit, name=f"circuit_{i:04d}"), variants, circuit


def _outcomes(items: Iterator, worker, workers: int) -> Iterator[_Outcome]:
    """Map ``worker`` over ``items``, in-process or via a bounded process pool.

    Chunked submission keeps memory flat on huge enumerations (the netlist
    texts of at most one chunk are alive at a time).

    :param items: the candidates (:func:`_candidates`).
    :param worker: a picklable function that evaluates one candidate and
        returns its :class:`_Outcome`.
    :param workers: the number of worker processes; 1 or less runs in this
        process.
    :yields: each candidate's outcome, in the order of ``items``.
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


def _select_templates(templates: list[str] | None, circuit_type: str | None = None):
    """The circuit type a run designs, and its templates.

    :param templates: template names, or ``None`` for every template of
        ``circuit_type``.
    :param circuit_type: the circuit type; ``None`` reads it from
        ``templates``, or takes the op-amp when there are none.
    :returns: ``(the circuit type's record, its templates)``.
    :raises ValueError: for an unknown template or circuit type, templates
        of more than one type, or a ``circuit_type`` the templates contradict.
    """
    from .circuit_types import CIRCUIT_TYPES, type_of

    if templates is None:
        name = circuit_type or "opamp"
        if name not in CIRCUIT_TYPES:
            raise ValueError(f"unknown circuit type '{name}' — available: "
                             f"{', '.join(CIRCUIT_TYPES)}")
        return CIRCUIT_TYPES[name], load_circuit_type(name)[1]
    types = {type_of(n).name for n in templates}
    if len(types) > 1:
        raise ValueError(f"templates of more than one circuit type ({', '.join(sorted(types))}) "
                         f"cannot be designed in one run")
    name = types.pop()
    if circuit_type is not None and circuit_type != name:
        raise ValueError(f"{', '.join(templates)} is a '{name}' template, "
                         f"not '{circuit_type}'")
    by_name = {t.name: t for t in load_circuit_type(name)[1]}
    return CIRCUIT_TYPES[name], [by_name[n] for n in templates]


def _criterion_value(solution: DesignSolution, key: str | None) -> float | None:
    """What a best-point criterion ranks a solution by.

    :param solution: an accepted design.
    :param key: the criterion's metric key (the circuit type's
        ``best_criteria``); ``None`` for ``most_robust``.
    :returns: the measured metric, or the worst margin for ``most_robust``;
        ``None`` when the criterion cannot rank the solution: the metric was
        not measured, or no measured spec constrains it (an infinite worst
        margin).
    """
    if key is None:
        return None if solution.worst_margin == float("inf") else solution.worst_margin
    return solution.metrics.get(key)


def _best_points(solutions: list[DesignSolution],
                 criteria: dict[str, tuple[str | None, bool]]) -> dict[str, DesignSolution]:
    """The best accepted design by each best-point criterion.

    :param solutions: the accepted designs.
    :param criteria: the circuit type's criteria: name -> ``(metric key or
        None for most_robust, whether larger is better)``.
    :returns: criterion name -> its best design, in ``criteria`` order; the
        first one wins a tie, and a criterion no design can be ranked by is
        left out.
    """
    best: dict[str, DesignSolution] = {}
    for crit, (key, pick_max) in criteria.items():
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
    path.write_text(sized_text, encoding="utf-8")
    if tech.spice_lib and tech.device_map:
        # PDK-native sibling: directly simulatable (.lib header,
        # subckt devices, native W/L units). The generic .ckt
        # stays the canonical, recognizer-parseable form.
        (directory / f"{name}_sized.{tech.name}.spice").write_text(
            pdk_netlist(sized_text, tech, base_dir=directory), encoding="utf-8")
    return path


def _write_report(report: DesignReport, output_dir: Path) -> None:
    """Write a design report as ``report.json``.

    Each template numbers its circuits from ``circuit_0001``, so a best point
    is named ``<template>/<circuit>``: the folder its netlist is written in,
    and its name there.

    :param report: the run's report.
    :param output_dir: the run's output folder; it must exist.
    :returns: nothing.
    """
    def _solution(s: DesignSolution) -> dict:
        """One accepted design as a JSON-ready dict.

        :param s: the accepted design.
        :returns: its fields; an infinite ``worst_margin`` (no spec
            constrains it) becomes ``None``.
        """
        d = asdict(s)
        if d["worst_margin"] == float("inf"):  # unconstrained → not valid JSON
            d["worst_margin"] = None
        return d

    payload = {
        "spec": report.spec,
        "tech": report.tech,
        "circuit_type": report.circuit_type,
        "unverified_specs": report.unverified_specs,
        "runtime_s": report.runtime_s,
        "templates": {name: asdict(st) for name, st in report.stats.items()},
        "best_points": {crit: f"{s.topology}/{s.name}" for crit, s in report.best_points.items()},
        "solutions": [_solution(s) for s in report.solutions],
    }
    (output_dir / "report.json").write_text(json.dumps(payload, indent=1), encoding="utf-8")


def design(
    spec,
    output_dir: str | Path,
    templates: Iterable[str] | None = None,
    tech: TechParams | str | Path = "gf180mcu",
    limit: int | None = None,
    workers: int = 1,
    include_infeasible: bool = False,
    progress: Callable[[str], None] | None = None,
    retarget_rounds: int = 0,
    knob_search_budget: int = 0,
    circuit_type: str | None = None,
) -> DesignReport:
    """Synthesize, size and SPICE-verify circuits against ``spec``; export the
    designs that meet it.

    :param spec: the target spec of the run's circuit type (an op-amp's
        :class:`~circuitgenome.sizer.SizingSpec`, an LDO's
        :class:`~circuitgenome.sizer.ldo.models.LdoSpec`), or a path to its
        YAML file.
    :param output_dir: where the sized netlists (one ``<topology>/`` folder per
        template) and ``report.json`` are written.  Created if missing.
    :param templates: topology template names to design, all of one circuit
        type, or ``None`` for every template of ``circuit_type`` that suits
        the spec (a filter spec takes the templates of its own response,
        low-pass or high-pass).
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
        (:func:`~circuitgenome.sizer.opamp.retarget.retarget_and_resize` for
        an op-amp, :func:`~circuitgenome.sizer.ldo.retarget.retarget_ldo` for
        an LDO), and then judged against ``spec`` as before.  ``0`` (the
        default) turns the loop off.
    :param knob_search_budget: when above 0, a circuit that was simulated and
        still misses a spec after the retarget loop (off, skipped or not
        fixed) goes to the knob search
        (:func:`~circuitgenome.sizer.opamp.knob_search.knob_search` for an
        op-amp, :func:`~circuitgenome.sizer.ldo.knob_search.knob_search_ldo`
        for an LDO), which may
        spend this many bench sets on it, its first sizing's included; its best
        point is then judged against ``spec`` as before.  ``0`` (the default)
        turns the search off.  The search needs scikit-learn
        (``pip install 'circuitgenome[optimize]'``).
    :param circuit_type: the circuit type to design (``"opamp"``, ``"ldo"``;
        :data:`~.circuit_types.CIRCUIT_TYPES`).  ``None`` reads it from
        ``templates``, or takes the op-amp when there are none.
    :returns: the :class:`~.models.DesignReport` (also written as ``report.json``).
    :raises RuntimeError: when ngspice is not on PATH (acceptance is
        SPICE-measured by definition), or when ``knob_search_budget`` is above
        0 and scikit-learn is not installed.
    :raises ValueError: for an unknown template name or circuit type,
        templates of more than one type, a spec that is not the type's, the
        retarget loop or the knob search asked of a comparator, VCO, filter,
        bandgap, charge pump or sample-and-hold run,
        or a tech without a gm/Id LUT.
    """
    if not ngspice_available():
        raise RuntimeError(
            "the designer verifies acceptance with ngspice, which was not "
            "found on PATH — install it (e.g. `brew install ngspice`).")
    ctype, selected = _select_templates(
        list(templates) if templates is not None else None, circuit_type)
    for asked, search in ((retarget_rounds, "retarget loop"),
                          (knob_search_budget, "knob search")):
        if asked and ctype.name not in ("opamp", "ldo"):
            raise ValueError(f"the {search} sizes op-amps and LDOs only; this "
                             f"run designs '{ctype.name}' circuits")
    if knob_search_budget:
        require_scikit_learn()
    spec = ctype.spec_for(spec)
    if templates is None:
        selected = [t for t in selected if ctype.suits(t, spec)]
    if not isinstance(tech, TechParams):
        tech = load_tech(tech)
    if not tech.gmid_lut:
        raise ValueError(
            f"technology '{tech.name}' has no gm/Id LUT — the designer sizes "
            "with the gm/Id pipeline (use e.g. 'gf180mcu').")

    modules = load_circuit_type(ctype.name)[0]
    searches = {name: n for name, n in (("retarget_rounds", retarget_rounds),
                                        ("knob_search_budget", knob_search_budget)) if n}
    output_dir = Path(output_dir)
    output_dir.mkdir(parents=True, exist_ok=True)
    say = progress or (lambda _line: None)

    report = DesignReport(
        spec={k: v for k, v in asdict(spec).items() if v is not None},
        tech=tech.name, circuit_type=ctype.name,
    )
    unverified_attrs: set[str] = set()
    t_run = time.perf_counter()

    for topology in selected:
        say(f"Template: {topology.name}")
        t0 = time.perf_counter()
        stats = TemplateStats(template=topology.name)
        reasons: Counter[str] = Counter()
        worker = partial(ctype.evaluate, topology=topology, tech=tech, spec=spec,
                         **searches)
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
                    knob_search_sims=outcome.knob_search_sims,
                    ibias_a=outcome.ibias_a))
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

    report.best_points = _best_points(report.solutions, ctype.best_criteria)
    # Constrained specs that could not be measured on at least one candidate:
    # those candidates were rejected as "unverified".
    report.unverified_specs = sorted(unverified_attrs)
    report.runtime_s = time.perf_counter() - t_run
    _write_report(report, output_dir)
    return report
