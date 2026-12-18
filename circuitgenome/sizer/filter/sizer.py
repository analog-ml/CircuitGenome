"""Size an active filter: the op-amp by the op-amp sizer, then the network.

A filter's response is set by its network only as long as its op-amp is
close to ideal beside it.  Three things about the op-amp move the response,
and the sizer has one lever for each:

* **Its speed and its output resistance** rise and fall with its bias
  current.  A slow op-amp shifts the cutoff and sharpens the corner; a high
  output resistance lets the signal leak past a Sallen-Key's op-amp above
  the cutoff.  The sizer starts at the spec's ``ibias`` and raises it
  (:data:`BIAS_STEP`), sizing the op-amp again each time
  (:mod:`~circuitgenome.sizer.opamp.embedded`), for as long as a raise
  brings the predicted response closer to the spec and keeps the predicted
  power inside its bound.
* **How hard the network loads it** depends on the network's resistance.
  Any resistance gives the same ideal filter if the capacitors scale with
  it, so the sizer tries each of :data:`R_GRID_OHM` whose capacitors a chip
  can hold, and takes the smallest that meets the spec: small resistors
  keep the capacitors large beside the transistors' own capacitance.
* **Its gain** is asked of the op-amp sizer, from the gain-error bound
  (:func:`opamp_spec`).

Every choice is judged on the predicted response of the whole sized circuit
(:func:`~.response.predicted_response`); no simulation runs here.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.gmid_lut import GmIdLut
from ..devices.gmid_model import GmIdModel
from ..models import SizingResult, TechParams, UnsupportedTechError, worst_margin
from ..opamp.embedded import EmbeddedOpamp, recognize_embedded_opamp, size_embedded_opamp
from ..opamp.gmid.intent import intent_for_tech
from ..opamp.models import SizingSpec
from .models import FILTER_METRICS, FilterSpec
from .network import MFB, ideal_attenuation_db, is_highpass, network_values, shape_of
from .response import predicted_response, read_response

#: The resistances tried for the network, in Ω: 10 kΩ to 10 MΩ, four a decade.
R_GRID_OHM: tuple[float, ...] = tuple(float(r) for r in np.logspace(4, 7, 13))

#: The smallest network capacitor in F.  Below it the transistors' own
#: capacitance on the same nodes is no longer small beside it.  The largest
#: is the technology's (``tech.cap.max``).
CAP_FLOOR_F = 0.5e-12

#: The bias current is multiplied by this at each raise, at most
#: :data:`BIAS_ROUNDS` times.
BIAS_STEP, BIAS_ROUNDS = 1.5, 6

#: What the op-amp is asked for besides its gain: this phase margin, since it
#: runs in feedback, and this much gain beyond what the gain-error bound needs.
OPAMP_PHASE_MARGIN_DEG, OPAMP_GAIN_MARGIN_DB = 60.0, 6.0

#: What the sizer aims at where the spec leaves a response metric unbounded:
#: the cutoff within this fraction, the passband gain and the peaking within
#: these dB, and the stopband attenuation within this many dB of the ideal
#: response's.
CUTOFF_AIM, GAIN_AIM_DB, PEAKING_AIM_DB, STOPBAND_SHORTFALL_DB = 0.05, 0.5, 1.0, 5.0

#: The metrics read off the response: every one but the power, which the
#: network's resistance does not move.
RESPONSE_METRICS = tuple(m for m in FILTER_METRICS if m.key != "power_w")


@dataclass(frozen=True)
class _Candidate:
    """One sizing the search has tried.

    :param worst: its worst normalised margin against the sizer's aims, over
        the response metrics.
    :param ibias: the bias current in A.
    :param opamp: the op-amp's sizing at that current.
    :param resistors: the network's resistors in Ω by ref.
    :param capacitors: the network's capacitors in F by ref.
    :param metrics: the predicted metrics.
    """
    worst: float
    ibias: float
    opamp: SizingResult
    resistors: dict[str, float]
    capacitors: dict[str, float]
    metrics: dict[str, float | None]


def response_aims(spec: FilterSpec) -> FilterSpec:
    """The spec the sizer steers by: the given one, with the sizer's own aim
    in place of each response bound it leaves out.

    :param spec: the filter spec.
    :returns: a spec with all four response bounds set.
    """
    ideal = ideal_attenuation_db(spec.f_cutoff_hz, spec.q, spec.stopband_hz,
                                 spec.highpass)
    aims = {"f_cutoff_error_max": CUTOFF_AIM, "gain_error_max_db": GAIN_AIM_DB,
            "peaking_max_db": PEAKING_AIM_DB,
            "stopband_atten_min_db": ideal - STOPBAND_SHORTFALL_DB}
    return replace(spec, **{name: aim for name, aim in aims.items()
                            if getattr(spec, name) is None})


def opamp_spec(spec: FilterSpec, shape: str, ibias: float) -> SizingSpec:
    """The op-amp spec a filter's op-amp is sized to.

    In feedback an op-amp of gain ``A`` leaves a gain error of about
    ``n/A``, where ``n`` is how much of the output the feedback returns
    inverted: 1 for a follower, ``1 + gain`` for a multiple-feedback filter.
    The op-amp is asked for the gain that keeps that inside the gain-error
    aim, and :data:`OPAMP_GAIN_MARGIN_DB` more.  Its inputs and its output
    rest at the spec's ``vcm``.

    :param spec: the filter spec.
    :param shape: the filter's shape (:func:`~.network.shape_of`).
    :param ibias: the op-amp's bias current in A.
    :returns: the op-amp spec.
    """
    allowed = 10.0 ** (response_aims(spec).gain_error_max_db / 20.0) - 1.0
    feedback = 1.0 + spec.gain if shape == MFB else 1.0
    return SizingSpec(
        vdd=spec.vdd, vss=spec.vss, ibias=ibias, cl=spec.cl,
        gain_min_db=20.0 * math.log10(feedback / allowed) + OPAMP_GAIN_MARGIN_DB,
        phase_margin_min_deg=OPAMP_PHASE_MARGIN_DEG,
        vcm_v=spec.vcm_v, vout_level_v=spec.vcm_v)


def resistances(tech: TechParams, shape: str, spec: FilterSpec) -> list[float]:
    """The network resistances whose capacitors a chip can hold.

    :param tech: the technology, for its largest capacitor.
    :param shape: the filter's shape.
    :param spec: the filter spec.
    :returns: the members of :data:`R_GRID_OHM`, rising, whose capacitors
        are all between :data:`CAP_FLOOR_F` and ``tech.cap.max``.
    :raises ValueError: when none qualifies: the cutoff is too high or too
        low for a network of these resistors and capacitors.
    """
    largest = tech.cap.max * 1e-12
    fitting = [r for r in R_GRID_OHM
               if all(CAP_FLOOR_F <= c <= largest
                      for c in network_values(shape, spec, r)[1].values())]
    if not fitting:
        raise ValueError(
            f"No network of {R_GRID_OHM[0] / 1e3:g} kΩ to {R_GRID_OHM[-1] / 1e6:g} MΩ "
            f"resistors and {CAP_FLOOR_F * 1e12:g} to {tech.cap.max:g} pF capacitors "
            f"makes a {spec.f_cutoff_hz:g} Hz cutoff.")
    return fitting


def _at_bias(circuit: SynthesizedCircuit, model: GmIdModel, opamp: SizingResult,
             shape: str, spec: FilterSpec, ibias: float, grid: list[float]) -> _Candidate:
    """The network for one sizing of the op-amp: the smallest resistance
    whose predicted response meets the sizer's aims, or the one that comes
    closest.

    :param circuit: the filter circuit.
    :param model: the gm/Id model.
    :param opamp: the op-amp's sizing.
    :param shape: the filter's shape.
    :param spec: the filter spec.
    :param ibias: the bias current the op-amp was sized at, in A.
    :param grid: the resistances to try, rising (:func:`resistances`).
    :returns: the candidate.
    """
    aims, best = response_aims(spec), None
    for r_ohm in grid:
        resistors, capacitors = network_values(shape, spec, r_ohm)
        try:
            freq_hz, gain_db = predicted_response(
                circuit, model, opamp.transistors, {**opamp.resistors, **resistors},
                {**opamp.capacitors, **capacitors}, spec)
            metrics = read_response(freq_hz, gain_db, spec)
        except np.linalg.LinAlgError:
            metrics = {m.key: None for m in RESPONSE_METRICS}
        metrics["power_w"] = opamp.metrics.get("power_w")
        candidate = _Candidate(worst_margin(metrics, aims, RESPONSE_METRICS), ibias, opamp,
                               resistors, capacitors, metrics)
        if best is None or candidate.worst > best.worst:
            best = candidate
        if best.worst >= 0.0:
            break
    return best


def size_filter(circuit: SynthesizedCircuit, tech: TechParams, spec: FilterSpec, *,
                opamp: EmbeddedOpamp | None = None) -> SizingResult:
    """Size a filter circuit to a spec.

    :param circuit: a filter circuit, as ``synthesize(circuit_type="filter")``
        builds it.
    :param tech: the technology; it must have a gm/Id table.
    :param spec: the filter spec; its ``ibias`` is where the bias current
        starts.
    :param opamp: the circuit's recognised op-amp
        (:func:`~circuitgenome.sizer.opamp.embedded.recognize_embedded_opamp`),
        when the caller already has it.
    :returns: every device's sizing and the predicted metrics, keyed by
        :data:`~.models.FILTER_METRICS`, with ``ibias_a`` the bias current
        of the round that was kept.  A raise whose predicted power passes
        ``power_max_w`` is not kept; the spec's own ``ibias`` is the
        starting point and is kept whatever it draws.  ``solver_status``,
        ``bias_feasible`` and the op-amp's warnings are the op-amp sizer's.
        When the op-amp sizer returns no sizes the network is left unsized
        and every metric is missing.
    :raises UnsupportedTechError: when ``tech`` has no gm/Id table.
    :raises ValueError: when the spec asks for the other response than the
        circuit's (a low-pass spec for a high-pass filter, or the reverse),
        or no network fits the cutoff (:func:`resistances`).
    """
    if not getattr(tech, "gmid_lut", None):
        raise UnsupportedTechError(
            f"Filter sizing needs a gm/Id table; technology '{tech.name}' has none.")
    if is_highpass(circuit) != spec.highpass:
        built, asked = (("high-pass", "low-pass") if is_highpass(circuit)
                        else ("low-pass", "high-pass"))
        raise ValueError(f"'{circuit.topology}' is a {built} filter; the spec asks "
                         f"for a {asked}.")
    opamp = opamp or recognize_embedded_opamp(circuit)
    shape = shape_of(circuit)
    grid = resistances(tech, shape, spec)
    model = GmIdModel(tech, GmIdLut(tech.gmid_lut), intent_for_tech(tech.name).role_policy())
    best, ibias = None, spec.ibias
    for _ in range(BIAS_ROUNDS + 1):
        sized = size_embedded_opamp(opamp, tech, opamp_spec(spec, shape, ibias))
        if not sized.transistors:
            if best is None:
                return replace(sized, metrics={}, margins={}, ibias_a=ibias,
                               warnings=[f"op-amp: {w}" for w in sized.warnings])
            break
        candidate = _at_bias(circuit, model, sized, shape, spec, ibias, grid)
        over_budget = (spec.power_max_w is not None
                       and (candidate.metrics["power_w"] or 0.0) > spec.power_max_w)
        if best is not None and (over_budget or candidate.worst <= best.worst):
            break       # a raise past the power bound, or one that does not help, is not kept
        best = candidate
        if best.worst >= 0.0 or over_budget:
            break
        ibias *= BIAS_STEP
    margins = {m.key: m.margin(best.metrics[m.key], spec) for m in FILTER_METRICS
               if best.metrics.get(m.key) is not None
               and getattr(spec, m.spec_field) is not None}
    warnings = [f"op-amp: {w}" for w in best.opamp.warnings]
    if best.worst < 0.0:
        warnings.append("the predicted response misses the spec at every network "
                        "resistance and bias current tried")
    return SizingResult(
        transistors=best.opamp.transistors,
        resistors={**best.opamp.resistors, **best.resistors},
        capacitors={**best.opamp.capacitors, **best.capacitors},
        metrics=best.metrics, margins=margins, solver_status=best.opamp.solver_status,
        bias_feasible=best.opamp.bias_feasible, warnings=warnings, ibias_a=best.ibias)
