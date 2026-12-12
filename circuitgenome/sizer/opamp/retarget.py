"""Retarget and re-size: correct a sizing from its SPICE measurement.

The sizer predicts a circuit's metrics from a device model, and ngspice
measures something a little different.  When a measured metric misses the
spec, :func:`retarget_and_resize` moves the target the sizer steers on by the
shortfall, sizes the circuit again, measures it again, and keeps the best
round.  It changes only the spec handed to the sizer.  Every round is judged
against the original spec, by the designer's own rules: the normalised margin
(:func:`~circuitgenome.sizer.opamp.models.normalized_margins`) and the DC bias gate
(:func:`~circuitgenome.sizer.opamp.verify.op.bias_verdict`).

The loop itself, :func:`retarget`, knows no circuit type: it is given the
type's metric table and how to size, check and measure one circuit.
:func:`retarget_and_resize` runs it for an op-amp, and
:func:`~circuitgenome.sizer.ldo.retarget.retarget_ldo` for an LDO.

Issue #364 planned it; the knob search (#373) is for the circuits it cannot
fix.  :doc:`/theory/retarget_loop` explains the rule and when the loop stops.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, replace

from circuitgenome.recognizer.models import (
    FunctionalBlockRecognitionResult,
    ParsedNetlist,
    SubcircuitRecognitionResult,
)
from circuitgenome.synthesizer.models import TopologyTemplate

from .models import OPAMP_METRICS, SizingSpec
from ..models import MetricDef, SizingResult, TechParams, normalized_margins, worst_margin
from .sizer import size_circuit
from .verify import bias_verdict, simulate_metrics

#: How far past the spec the loop aims a missed metric, in normalised margin
#: units: 0.02 aims 2 % of the limit beyond it.
GUARD_BAND = 0.02


@dataclass
class RetargetRound:
    """One round of the loop: the targets the sizer was given and how the
    circuit it sized measured.

    :param round: 0 for the sizing the loop starts from, then 1, 2, ...
    :param targets: the steerable targets the sizer was given, by spec field
        (``{"gain_min_db": 95.3}``); only the ones the spec constrains.
    :param measured: the SPICE-measured metrics, keyed like the circuit
        type's metric table
        (:data:`~circuitgenome.sizer.opamp.models.OPAMP_METRICS` for an
        op-amp); empty when the round's circuit could not be measured.
    :param margins: the normalised margin of each constrained, measured
        metric against the original spec; a negative one is a miss, and its
        size.
    :param worst_margin: the smallest margin; ``-inf`` when a constrained
        metric was not measured, or the round's circuit could not be measured.
    :param problem: why the round's circuit could not be measured: the bias
        gate's reason, or the error re-sizing raised; ``""`` when it was.
    :param unchanged: ``True`` when the sizer gave back the last round's
        circuit (equal :func:`_netlist_values`), so the round reused that
        round's measurement and ran neither the bias check nor the bench set.
    """
    round: int
    targets: dict[str, float]
    measured: dict[str, float | None]
    margins: dict[str, float]
    worst_margin: float
    problem: str = ""
    unchanged: bool = False


@dataclass
class RetargetResult:
    """What :func:`retarget_and_resize` returns.

    :param sizing: the best round's sizing; the starting one when no round
        beat it.
    :param measured: that round's measurement, as the simulator returned it
        (its ``notes`` included).
    :param round: the round it came from; 0 means the start came back
        unchanged.
    :param stop: why the loop ended: ``"skipped"`` (the start missed nothing
        the loop may fix), ``"met"``, ``"not bias-sound"``, ``"no improvement"``
        or ``"round limit"``.
    :param trace: every round, the start first.
    """
    sizing: SizingResult
    measured: dict
    round: int
    stop: str
    trace: list[RetargetRound]


def retarget_and_resize(
    parsed: ParsedNetlist,
    sr_result: SubcircuitRecognitionResult,
    fbr_result: FunctionalBlockRecognitionResult,
    topology: TopologyTemplate,
    tech: TechParams,
    spec: SizingSpec,
    netlist_text: str,
    start: SizingResult,
    start_measured: dict,
    rounds: int,
    *,
    simulate: Callable[[str, SizingResult, TechParams, SizingSpec], dict] = simulate_metrics,
    check_bias: Callable[[str, SizingResult, TechParams, SizingSpec],
                         tuple[bool, str]] = bias_verdict,
) -> RetargetResult:
    """Re-size an op-amp at corrected targets until it meets ``spec``:
    :func:`retarget` with the op-amp's dispatcher, bias gate and bench set.

    :param parsed: the parsed netlist, as :func:`~.sizer.size_circuit` takes it.
    :param sr_result: its subcircuit recognition result.
    :param fbr_result: its functional block recognition result.
    :param topology: its topology template.
    :param tech: the technology to size and simulate in.
    :param spec: the original spec; every round is judged against it.
    :param netlist_text: the unsized flat netlist the bias check and the
        simulator read.
    :param start: the sizing at ``spec``, already bias-sound.
    :param start_measured: its measurement.
    :param rounds: the most re-sizings to try.
    :param simulate: measures a sizing; ngspice's
        :func:`~.verify.simulate.simulate_metrics` unless a test injects one.
    :param check_bias: the bias gate; :func:`~.verify.op.bias_verdict`
        unless a test injects one.
    :returns: the bias-sound round with the best worst margin, the start
        when none beats it, and the trace of every round.
    """
    return retarget(
        OPAMP_METRICS, spec, start, start_measured, rounds,
        resize=lambda targeted: size_circuit(parsed, sr_result, fbr_result, topology,
                                             tech, targeted),
        check_bias=lambda sizing: check_bias(netlist_text, sizing, tech, spec),
        simulate=lambda sizing: simulate(netlist_text, sizing, tech, spec))


def retarget(
    metrics: tuple[MetricDef, ...],
    spec,
    start: SizingResult,
    start_measured: dict,
    rounds: int,
    *,
    resize: Callable[[object], SizingResult],
    check_bias: Callable[[SizingResult], tuple[bool, str]],
    simulate: Callable[[SizingResult], dict],
) -> RetargetResult:
    """Re-size a circuit at corrected targets until it meets ``spec``.

    It runs only when the start missed a metric and every miss is one the
    sizer steers on.  Each round moves the target of every steerable metric
    the last round missed (:func:`_retargeted`), sizes the circuit at the new
    targets, checks its bias and measures it.  A round that sizes the last
    round's circuit again (equal :func:`_netlist_values`) reuses that round's
    measurement and runs neither the bias check nor the bench set: the
    sizer's own bias verdict reads the moved targets, so it could reject the
    very circuit it accepted the round before.  It stops when every
    constrained metric is measured and met, when the re-sized circuit is not
    bias-sound, when the worst margin did not improve (always the case on a
    round that reused a measurement), or after ``rounds`` rounds.

    :param metrics: the circuit type's metric table; a metric with a
        ``retarget_scale`` is one the sizer steers on.
    :param spec: the original spec; every round is judged against it.
    :param start: the sizing at ``spec``, already bias-sound.
    :param start_measured: its measurement.
    :param rounds: the most re-sizings to try.
    :param resize: sizes the circuit to a spec, here ``spec`` with moved
        targets; an exception it raises ends the loop as not bias-sound.
    :param check_bias: whether a sizing is bias-sound, and the reason when
        it is not.
    :param simulate: measures a sizing.
    :returns: the bias-sound round with the best worst margin, the start
        when none beats it, and the trace of every round.
    """
    by_key = {m.key: m for m in metrics}
    targets = {m.spec_field: getattr(spec, m.spec_field) for m in metrics
               if m.retarget_scale and getattr(spec, m.spec_field) is not None}
    trace = [_judged(0, targets, start_measured, spec, metrics)]
    missed = [key for key, margin in trace[0].margins.items() if margin < 0]
    if not missed or any(by_key[key].retarget_scale is None for key in missed):
        return RetargetResult(start, start_measured, 0, "skipped", trace)

    best_sizing, best_measured, best_round = start, start_measured, 0
    last_sizing, last_measured = start, start_measured
    stop = "round limit"
    for number in range(1, rounds + 1):
        targets = _retargeted(targets, trace[-1], spec, by_key)
        unchanged = False
        try:
            sizing = resize(replace(spec, **targets))
        except Exception as error:   # a target past what the sizer can handle
            sound, problem = False, f"re-sizing failed: {type(error).__name__}: {error}"
        else:
            # The last round's circuit again: it is neither checked nor
            # measured again, so its worst margin ties the last round's and
            # the rules below stop on it with "no improvement".
            unchanged = _netlist_values(sizing) == _netlist_values(last_sizing)
            sound, problem = (True, "") if unchanged else check_bias(sizing)
        if not sound:
            trace.append(RetargetRound(number, dict(targets), {}, {}, -math.inf, problem))
            stop = "not bias-sound"
            break
        measured = last_measured if unchanged else simulate(sizing)
        trace.append(_judged(number, targets, measured, spec, metrics, unchanged))
        last_sizing, last_measured = sizing, measured
        if trace[-1].worst_margin > trace[best_round].worst_margin:
            best_sizing, best_measured, best_round = sizing, measured, number
        if trace[-1].worst_margin >= 0:
            stop = "met"
            break
        if trace[-1].worst_margin <= trace[-2].worst_margin:
            stop = "no improvement"
            break
    return RetargetResult(best_sizing, best_measured, best_round, stop, trace)


def _judged(number: int, targets: dict[str, float], measured: dict, spec,
            metrics: tuple[MetricDef, ...], unchanged: bool = False) -> RetargetRound:
    """One measured round, judged against the original spec.

    :param number: the round's number.
    :param targets: the targets the sizer was given.
    :param measured: the round's measurement.
    :param spec: the original spec.
    :param metrics: the circuit type's metric table.
    :param unchanged: whether the measurement was reused from the last round,
        whose circuit the sizer gave back.
    :returns: the round, with its margins and worst margin
        (:func:`~circuitgenome.sizer.models.worst_margin`).  A
        constrained metric that was not measured makes the worst margin
        ``-inf``: the designer cannot accept the circuit while it stays
        unmeasured.
    """
    return RetargetRound(number, dict(targets),
                         {m.key: measured.get(m.key) for m in metrics},
                         normalized_margins(measured, spec, metrics),
                         worst_margin(measured, spec, metrics), unchanged=unchanged)


def _netlist_values(sizing: SizingResult) -> tuple:
    """The values of a sizing its netlist is built from.

    :func:`~circuitgenome.sizer.spice.netlist.sized_netlist` builds the
    netlist from each transistor's width, length and finger count and from
    the resistor and capacitor values; the benches read nothing else of a
    sizing.  Two sizings with equal values build the same netlist, so they
    measure the same.

    :param sizing: a sizing.
    :returns: ``(transistors, resistors, capacitors)``: each transistor's
        ``(w_um, l_um, fingers)`` by device reference, then the resistor and
        capacitor values by device reference.
    """
    transistors = {ref: (t.w_um, t.l_um, t.fingers) for ref, t in sizing.transistors.items()}
    return transistors, sizing.resistors, sizing.capacitors


def _retargeted(targets: dict[str, float], last: RetargetRound, spec,
                by_key: dict[str, MetricDef]) -> dict[str, float]:
    """The targets for the next round.

    Each steerable metric the last round missed has its target moved by the
    gap between the measurement and the value that would clear the spec by
    :data:`GUARD_BAND`: added on an ``"additive"`` scale, multiplied on a
    ``"ratio"`` one.  Every other target stays where it is, so a target that
    was met is never loosened and the corrections of successive rounds add up.

    :param targets: this round's targets, by spec field.
    :param last: the last measured round.
    :param spec: the original spec.
    :param by_key: the circuit type's metrics, by key.
    :returns: the next round's targets, by spec field.
    """
    out = dict(targets)
    for key, margin in last.margins.items():
        metric = by_key[key]
        if margin >= 0 or metric.retarget_scale is None:
            continue
        aim = metric.value_at_margin(GUARD_BAND, spec)
        target, measured = targets[metric.spec_field], last.measured[key]
        out[metric.spec_field] = (target + (aim - measured)
                                  if metric.retarget_scale == "additive"
                                  else target * aim / measured)
    return out
