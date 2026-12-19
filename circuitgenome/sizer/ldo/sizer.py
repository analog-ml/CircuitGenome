"""Size an LDO: the pass device, the divider and the error amplifier.

:func:`size_ldo` runs the steps in order:

1. the pass device, saturated at dropout, and the divider
   (:mod:`~.pass_device`);
2. the error amplifier, sized by the op-amp sizer to the spec the LDO spec
   maps to (:mod:`~.error_amp`), and checked for reaching the pass gate's
   levels; on a buffered template, the follower in front of the pass gate
   and its bias (:mod:`~.buffer`); on a two-stage template, the
   compensation network across the second stage
   (:mod:`~circuitgenome.sizer.ldo.compensation`);
3. the predicted metrics: the loop's readings at both loads
   (:mod:`~circuitgenome.sizer.ldo.loop`), the dropout, the quiescent current
   and the load-transient droop (:mod:`~circuitgenome.sizer.ldo.load_step`);
4. while the phase margin falls short, a higher bias current for the error
   amplifier (:func:`bias_step`), and steps 2--3 again; a raise that gains
   too little margin is not kept (:func:`raise_pays`).

:class:`LdoIntent` holds the choices the steps make on their own, the same
for every LDO; the knob search
(:mod:`~circuitgenome.sizer.ldo.knob_search`) turns them.
:doc:`/theory/ldo_sizing` explains each step.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

import numpy as np

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.device_model import clamped_gm
from ..devices.gmid_lut import GmIdLut
from ..devices.gmid_model import GmIdModel
from ..models import SizingResult, TechParams, UnsupportedTechError
from ..opamp.embedded import (
    EmbeddedOpamp,
    recognize_embedded_opamp,
    size_embedded_opamp,
)
from ..opamp.gmid.intent import GmIdIntent, intent_for_tech
from .buffer import (
    BUFFER_CURRENT_RATIO,
    FOLLOWER_GM_ID,
    REFERENCE_REF,
    buffer_current,
    has_buffer,
    size_buffer_bias,
    size_follower,
)
from .compensation import (
    ESR_ZERO_FRACTION,
    MAX_ON_CHIP_F,
    PASS_CROSSOVER_RATIO,
    ZERO_RATIO,
    compensates_pass_device,
    compensation_refs,
    second_stage_gm,
    size_compensation,
    size_pass_compensation,
)
from .error_amp import (
    error_amp_spec,
    gate_level,
    output_range,
    output_window,
    swing_misses,
)
from .load_step import coupled_droop, droop
from .loop import VIN, input_supply, loop_readings, node_drive, quiescent_levels, to_db
from .reach import dropout, output_error, resistor_load_reach
from .models import LDO_METRICS, LdoSpec
from .pass_device import (
    VDSAT_FRACTION,
    at_load,
    gate_capacitance,
    pass_current,
    pass_device,
    pass_type,
    size_divider,
    size_pass_device,
)


#: The most rounds the phase-margin loop takes, and the most it raises the
#: error amplifier's bias current in one round.
PM_ROUNDS, PM_MAX_STEP = 5, 4.0
#: The least a raise must gain to be kept, as a fraction of the phase margin
#: the two-pole estimate promised for it (:func:`raise_pays`).
PM_MIN_GAIN = 0.5

#: How far past the target a raise aims, in degrees: the two-pole estimate
#: undershoots, so a raise aimed at the target itself creeps up on it.
PM_AIM_DEG = 1.0

#: How far past a rail, in V, a net's estimated quiescent level may sit.
#: The estimate is first-order and reads a few tens of mV past a rail where a
#: device sits right at it; a net further out has a device with no headroom,
#: which ngspice then runs far from its design point (#472).
RAIL_SLACK_V = 0.1

#: The design margin the predicted phase margin must clear the spec by, in
#: degrees.  With the gate capacitances the table measures by AC (#459) the
#: model reads the LDO loop's margin within 1.5° of ngspice on most of the
#: GF180 benchmark, and 3.7° above it on one LDO, which the designer's
#: retarget loop then brings in.  Before, with the intrinsic gate capacitance
#: alone, it read 4–8° above and the margin was 5°.  The loop sizes to
#: ``phase_margin_min_deg`` plus this, so the *measured* margin meets the
#: spec.
PM_MODEL_MARGIN_DEG = 2.0


@dataclass(frozen=True)
class LdoIntent:
    """The design choices the LDO sizer makes on its own.

    The defaults are the sizer's own rules, so ``LdoIntent()`` sizes an LDO
    exactly as :func:`size_ldo` does without one.

    :param error_amp: the op-amp sizer's design intent for the error
        amplifier; ``None`` for the technology's own
        (:func:`~circuitgenome.sizer.opamp.gmid.intent_for_tech`).
    :param pass_device_l_mult: the pass device's channel length, as a
        multiple of the technology's shortest one.
    :param pass_device_vdsat_fraction: the fraction of the dropout budget the
        pass device's ``Vdsat`` may use
        (:data:`~.pass_device.VDSAT_FRACTION`).
    :param buffer_gm_id: the pass-gate follower's gm/Id in 1/V
        (:data:`~.buffer.FOLLOWER_GM_ID`).
    :param buffer_current_ratio: the follower's current as a multiple of the
        error amplifier's bias current (:data:`~.buffer.BUFFER_CURRENT_RATIO`).
    :param compensation_zero_ratio: how far below the light-load crossover a
        two-stage error amplifier's compensation zero sits
        (:data:`~.compensation.ZERO_RATIO`).
    :param compensation_esr_zero_fraction: the heavy-load crossover as a
        fraction of the output capacitor's ESR zero
        (:data:`~.compensation.ESR_ZERO_FRACTION`).
    :param compensation_pass_crossover_ratio: how far below its second pole a
        capacitor-less loop's crossover sits
        (:data:`~.compensation.PASS_CROSSOVER_RATIO`).
    """
    error_amp: GmIdIntent | None = None
    pass_device_l_mult: float = 1.0
    pass_device_vdsat_fraction: float = VDSAT_FRACTION
    buffer_gm_id: float = FOLLOWER_GM_ID
    buffer_current_ratio: float = BUFFER_CURRENT_RATIO
    compensation_zero_ratio: float = ZERO_RATIO
    compensation_esr_zero_fraction: float = ESR_ZERO_FRACTION
    compensation_pass_crossover_ratio: float = PASS_CROSSOVER_RATIO


def size_ldo(circuit: SynthesizedCircuit, tech: TechParams, spec: LdoSpec, *,
             intent: LdoIntent | None = None,
             error_amp: EmbeddedOpamp | None = None) -> SizingResult:
    """Size an LDO circuit to a spec.

    The loop's phase margin is set by how far the pole at the pass gate --
    the error amplifier's output conductance against the gate's capacitance
    -- sits above the loop's crossover.  The error amplifier's bias current
    raises that conductance without moving the crossover, so when the
    predicted margin falls short of ``phase_margin_min_deg`` plus the model's
    design margin (:data:`PM_MODEL_MARGIN_DEG`) the sizer raises the current
    (:func:`bias_step`) and sizes again, for up to :data:`PM_ROUNDS` rounds,
    within the ``iq_max_a`` budget.  A raise that gains too little margin
    (:func:`raise_pays`) is not kept, and ends the loop: the current it would
    cost buys nothing.

    :param circuit: an LDO circuit, as ``synthesize(circuit_type="ldo")``
        builds it.
    :param tech: the technology; it must have a gm/Id table.
    :param spec: the LDO spec; its ``ibias`` is where the bias current starts.
        Its ``vaux`` is left out for an LDO with no ``vin`` net
        (:meth:`~.models.LdoSpec.without_unused_vaux`).
    :param intent: the sizer's design choices; ``None`` for its own rules.
    :param error_amp: the circuit's recognised error amplifier
        (:func:`~circuitgenome.sizer.opamp.embedded.recognize_embedded_opamp`),
        when the caller already has it: a search that sizes one LDO many
        times recognises it once.
    :returns: every device's sizing and the predicted metrics, keyed by
        :data:`~.models.LDO_METRICS`, with ``ibias_a`` the bias current of
        the last round that was kept.  The output error and the dropout
        are predicted only for an LDO that passes the checks, and only where
        its error amplifier settles on the I–V table
        (:func:`~.reach.output_error`, :func:`~.reach.dropout`); elsewhere
        the dropout is the pass device's ``Vdsat``.  ``solver_status`` and the error amplifier's
        warnings are the op-amp sizer's; ``bias_feasible`` is ``False`` when
        the error amplifier cannot bias or cannot reach the pass gate's
        levels (a resistor load's reach is settled on the I–V table,
        :func:`~.reach.resistor_load_reach`), or a net would sit past a rail
        (:data:`RAIL_SLACK_V`).  A
        phase margin still short at the end is a warning.
    :raises UnsupportedTechError: when ``tech`` has no gm/Id table.
    :raises ValueError: when the dropout bound is below what the technology
        reaches (:func:`~.pass_device.size_pass_device`).
    """
    if not getattr(tech, "gmid_lut", None):
        raise UnsupportedTechError(
            f"LDO sizing needs a gm/Id table; technology '{tech.name}' has none.")
    spec = spec.without_unused_vaux(input_supply([d for _, d in circuit.devices]) == VIN)
    intent = intent or LdoIntent()
    error_amp = error_amp or recognize_embedded_opamp(circuit)
    model = GmIdModel(tech, GmIdLut(tech.gmid_lut),
                      (intent.error_amp or intent_for_tech(tech.name)).role_policy())
    pass_sizing = size_pass_device(model, spec, intent.pass_device_l_mult,
                                   intent.pass_device_vdsat_fraction, pass_device(circuit))
    result = _size_at(circuit, tech, model, spec, spec.ibias, pass_sizing, error_amp,
                      intent)
    for _ in range(PM_ROUNDS):
        step = bias_step(result.metrics, spec)
        if step is None:
            break
        raised = _size_at(circuit, tech, model, spec, result.ibias_a * step, pass_sizing,
                          error_amp, intent)
        if not raise_pays(result.metrics.get("phase_margin_deg"),
                          raised.metrics.get("phase_margin_deg"), step):
            break
        result = raised
    if result.bias_feasible:
        _add_dc_readings(circuit, tech, model, spec, result)
    pm, target = result.metrics.get("phase_margin_deg"), spec.phase_margin_min_deg
    if pm is not None and target is not None and pm < target + PM_MODEL_MARGIN_DEG:
        result.warnings.append(
            f"predicted phase margin {pm:.1f}° is short of {target:.1f}° plus the "
            f"{PM_MODEL_MARGIN_DEG:.0f}° design margin at an error-amplifier bias "
            f"of {result.ibias_a * 1e6:.1f} µA")
    return result


def bias_step(metrics: dict[str, float], spec: LdoSpec) -> float | None:
    """How much to raise the error amplifier's bias current for the phase
    margin, or ``None`` when no raise is needed or allowed.

    For a two-pole loop ``PM ≈ 90° − atan(ω_u / p_g)``, and the gate pole
    ``p_g`` moves in proportion to the current while the crossover ``ω_u``
    does not.  Reaching the target from ``PM`` then takes
    ``tan(90° − PM) / tan(90° − target)`` times the current.  The target is
    the spec plus :data:`PM_MODEL_MARGIN_DEG`; the raise aims
    :data:`PM_AIM_DEG` past it, and is capped at
    :data:`PM_MAX_STEP` and at what the ``iq_max_a`` budget leaves (the
    quiescent current above the divider's bleed scales with the bias).

    :param metrics: the predicted metrics of the last round.
    :param spec: the LDO spec.
    :returns: the factor, above 1; ``None`` when the margin is met or
        unconstrained or unread, or the budget leaves no room.
    """
    pm, floor = metrics.get("phase_margin_deg"), spec.phase_margin_min_deg
    if pm is None or floor is None:
        return None
    target = floor + PM_MODEL_MARGIN_DEG
    if pm >= target:
        return None
    needed = math.tan(math.radians(90.0 - pm)) if pm > 0 else math.inf
    aim = math.tan(math.radians(90.0 - target - PM_AIM_DEG))
    step = min(needed / max(aim, 1e-3), PM_MAX_STEP)
    iq = metrics.get("iq_a")
    if spec.iq_max_a is not None and iq is not None and iq > spec.i_bleed:
        step = min(step, (spec.iq_max_a - spec.i_bleed) / (iq - spec.i_bleed))
    return step if step > 1.0 else None


def raise_pays(pm_before: float, pm_after: float | None, step: float) -> bool:
    """Whether a raise of the error amplifier's bias current gained enough
    phase margin to be kept.

    The two-pole estimate behind :func:`bias_step` promises
    ``90° − atan(tan(90° − PM) / step)`` after a raise of ``step`` times.
    Where the pole that sets the margin does not follow the bias current --
    behind a pass-gate buffer it is at the error amplifier's own output -- a
    raise gains almost none of that, and only costs quiescent current.

    :param pm_before: the predicted phase margin before the raise, in degrees.
    :param pm_after: the predicted phase margin after it; ``None`` when the
        raised sizing has none.
    :param step: the factor the bias current was raised by, above 1.
    :returns: ``True`` when the raise gained at least :data:`PM_MIN_GAIN` of
        what the estimate promised; below a margin of zero, where the
        estimate promises nothing, when it gained anything at all.
    """
    if pm_after is None:
        return False
    if pm_before <= 0.0:
        return pm_after > pm_before
    promised = 90.0 - math.degrees(math.atan(math.tan(math.radians(90.0 - pm_before)) / step))
    return pm_after - pm_before >= PM_MIN_GAIN * (promised - pm_before)


def _add_dc_readings(circuit, tech, model, spec, result) -> None:
    """Predict where the closed loop holds ``vout`` at DC and add it, with
    the margins, to the result: the output error
    (:func:`~.reach.output_error`) and the dropout
    (:func:`~.reach.dropout`), which replaces the pass device's ``Vdsat``
    where the error amplifier settles.  Both are predicted once, after the
    bias loop: the loop does not steer on them, and they settle the error
    amplifier on the I–V table.

    :param circuit: the LDO circuit.
    :param tech: the technology.
    :param model: the gm/Id model.
    :param spec: the LDO spec.
    :param result: the LDO's sizing, changed in place.
    """
    pass_sizing = result.transistors[pass_device(circuit).ref]
    levels = [gate_level(model, pass_sizing, spec.vdd, iload, spec)
              for iload in (spec.iload_min, spec.iload_max)]
    readings = {
        "vout_error_v": output_error(circuit, result.transistors, result.resistors, spec,
                                     tech, levels),
        "dropout_v": dropout(circuit, result.transistors, result.resistors, spec, tech,
                             lambda vin, vout: gate_level(model, pass_sizing, vin,
                                                          spec.iload_max, spec, vout,
                                                          large_signal=True)),
    }
    for metric in LDO_METRICS:
        value = readings.get(metric.key)
        if value is None:
            continue
        result.metrics[metric.key] = value
        if getattr(spec, metric.spec_field) is not None:
            result.margins[metric.key] = metric.margin(value, spec)


def _size_at(circuit, tech, model, spec, ibias, pass_sizing, error_amp,
             intent) -> SizingResult:
    """One sizing of the LDO with its error amplifier at a bias current.

    :param circuit: the LDO circuit.
    :param tech: the technology.
    :param model: the gm/Id model.
    :param spec: the LDO spec; the metrics' margins are taken against it.
    :param ibias: the error amplifier's bias current in A.
    :param pass_sizing: the pass device's sizing.
    :param error_amp: the recognised error amplifier.
    :param intent: the sizer's design choices.
    :returns: the sizing, with ``ibias_a = ibias``.
    """
    biased = replace(spec, ibias=ibias)
    follower = (size_follower(model, ibias, intent.buffer_gm_id,
                              intent.buffer_current_ratio)
                if has_buffer(circuit) else None)
    ea_spec = error_amp_spec(model, pass_sizing, biased, follower)
    ea_result = size_embedded_opamp(error_amp, tech, ea_spec, intent.error_amp)
    transistors = {**ea_result.transistors, pass_sizing.ref: pass_sizing}
    if follower is not None and ea_result.transistors:
        transistors[follower.ref] = follower
        transistors.update(size_buffer_bias(model, transistors[REFERENCE_REF], ibias,
                                            intent.buffer_current_ratio))
    resistors = {**ea_result.resistors, **size_divider(spec)}
    capacitors = dict(ea_result.capacitors)
    if ea_result.transistors:
        _compensate(circuit, model, transistors, resistors, capacitors, spec, intent)
    warnings = [f"error amplifier: {w}" for w in ea_result.warnings]
    low, high = output_window(error_amp.circuit, ea_result.transistors, ea_spec)
    reach = (resistor_load_reach(circuit, transistors, resistors, spec, tech)
             if ea_result.transistors else None)
    if reach is not None:
        high = reach if high is None else min(high, reach)
    misses = swing_misses((low, high), output_range(model, pass_sizing, spec, follower))
    misses += _compensation_misses(circuit, capacitors, spec)
    if ea_result.transistors:
        misses += _level_misses(circuit, model, transistors, resistors, spec)
    warnings += misses
    metrics = _predicted_metrics(circuit, model, transistors, resistors, capacitors,
                                 biased, ea_result, intent) if ea_result.transistors else {}
    margins = {m.key: m.margin(metrics[m.key], spec) for m in LDO_METRICS
               if metrics.get(m.key) is not None
               and getattr(spec, m.spec_field) is not None}
    return SizingResult(
        transistors=transistors, resistors=resistors, capacitors=capacitors,
        metrics=metrics, margins=margins, solver_status=ea_result.solver_status,
        bias_feasible=ea_result.bias_feasible and not misses, warnings=warnings,
        ibias_a=ibias)


def _compensate(circuit, model, transistors, resistors, capacitors, spec, intent) -> None:
    """Size the compensation network for the LDO's loop, in place: a
    two-stage error amplifier's (:func:`~.compensation.size_compensation`),
    or the one across a capacitor-less LDO's pass device
    (:func:`~.compensation.size_pass_compensation`).

    A two-stage error amplifier's network without a series resistor, or an
    amplifier whose equations cannot be solved, keeps the values it has.

    :param circuit: the LDO circuit.
    :param model: the gm/Id model.
    :param transistors: every MOSFET's sizing, the pass device's at
        ``iload_max``.
    :param resistors: every sized resistor's value by ref; the compensation
        resistor's is replaced.
    :param capacitors: every sized capacitor's value by ref; the compensation
        capacitor's is replaced.
    :param spec: the LDO spec.
    :param intent: the sizer's design choices.
    """
    resistor_ref, capacitor_ref = compensation_refs(circuit)
    across_pass = compensates_pass_device(circuit)
    if capacitor_ref is None or (resistor_ref is None and not across_pass):
        return
    pass_sizing = transistors[pass_device(circuit).ref]
    dtype = pass_type(pass_sizing)
    light, heavy = (at_load(model, pass_sizing, pass_current(spec, iload))
                    for iload in (spec.iload_min, spec.iload_max))
    try:
        gm, _, c_node = node_drive(
            circuit, model, {**transistors, pass_sizing.ref: heavy}, resistors, spec,
            gate_level(model, pass_sizing, spec.vdd, spec.iload_max, spec))
    except np.linalg.LinAlgError:
        return
    c_gate = gate_capacitance(model, pass_sizing)
    if across_pass:
        resistor, capacitor = size_pass_compensation(
            spec, gm, c_gate, clamped_gm(model, dtype, light),
            intent.compensation_pass_crossover_ratio)
    else:
        resistor, capacitor = size_compensation(
            spec, gm, second_stage_gm(circuit, model, transistors), c_node, c_gate,
            clamped_gm(model, dtype, light), clamped_gm(model, dtype, heavy),
            intent.compensation_zero_ratio, intent.compensation_esr_zero_fraction)
    capacitors[capacitor_ref] = capacitor
    if resistor_ref is not None:
        resistors[resistor_ref] = resistor


def _level_misses(circuit, model, transistors, resistors, spec) -> list[str]:
    """Why the sized LDO cannot sit at its design point: a net whose
    estimated quiescent level, at either load, lies more than
    :data:`RAIL_SLACK_V` past a rail.

    A PMOS input pair that needs more gate drive than the supply leaves above
    ``vref``, for one, would put its tail above ``vdd``.

    :param circuit: the LDO circuit.
    :param model: the gm/Id model.
    :param transistors: every MOSFET's sizing, the pass device's at
        ``iload_max``.
    :param resistors: every sized resistor's value by ref.
    :param spec: the LDO spec.
    :returns: the reason for the net furthest out, or nothing.
    """
    pass_sizing = transistors[pass_device(circuit).ref]
    worst = (RAIL_SLACK_V, None, None)
    for iload in (spec.iload_min, spec.iload_max):
        levels = quiescent_levels(
            circuit, model, {**transistors, pass_sizing.ref: at_load(
                model, pass_sizing, pass_current(spec, iload))},
            resistors, spec, gate_level(model, pass_sizing, spec.vdd, iload, spec))
        for net, level in levels.items():
            past = max(spec.vss - level, level - spec.ea_vdd)
            if past > worst[0]:
                worst = (past, net, level)
    past, net, level = worst
    if net is None:
        return []
    return [f"the {net} net would sit at {level:.2f} V, {past:.2f} V past a rail: "
            f"a device on it has no headroom"]


def _compensation_misses(circuit, capacitors, spec) -> list[str]:
    """Why a capacitor-less LDO's compensation cannot be built: it needs more
    capacitance across the pass device than counts as integrated
    (:data:`~.compensation.MAX_ON_CHIP_F`).

    :param circuit: the LDO circuit.
    :param capacitors: every sized capacitor's value by ref.
    :param spec: the LDO spec.
    :returns: the reason, or nothing for any other LDO.
    """
    capacitor = capacitors.get(compensation_refs(circuit)[1])
    if not compensates_pass_device(circuit) or capacitor is None \
            or capacitor <= MAX_ON_CHIP_F:
        return []
    return [f"the {spec.cl * 1e9:g} nF output capacitor is too large for a "
            f"capacitor-less loop: it needs {capacitor * 1e9:.3g} nF across the pass "
            f"device, more than the {MAX_ON_CHIP_F * 1e12:.0f} pF that counts as "
            f"integrated"]


def _predicted_metrics(circuit, model, transistors, resistors, capacitors, spec,
                       ea_result, intent):
    """The predicted metrics of a sized LDO.

    :param circuit: the LDO circuit.
    :param model: the gm/Id model.
    :param transistors: every MOSFET's sizing, the pass device's at
        ``iload_max``.
    :param resistors: every sized resistor's value by ref.
    :param capacitors: every sized capacitor's value by ref.
    :param spec: the LDO spec.
    :param ea_result: the error amplifier's sizing, read for its power.
    :param intent: the sizer's design choices, read for the buffer's current.
    :returns: metric key -> value, for each metric that could be predicted.
        The quiescent current is the error amplifier's, the divider's bleed
        and, on a buffered template, the buffer's.
    """
    pass_sizing = transistors[pass_device(circuit).ref]
    readings = {}
    for iload in (spec.iload_min, spec.iload_max):
        at = at_load(model, pass_sizing, pass_current(spec, iload))
        readings[iload] = loop_readings(
            circuit, model, {**transistors, pass_sizing.ref: at}, resistors, spec,
            gate_level(model, pass_sizing, spec.vdd, iload, spec), capacitors)
    gains = [r["loop_gain"] for r in readings.values()]
    margins = [r["phase_margin_deg"] for r in readings.values()]
    heavy = readings[spec.iload_max]
    power = ea_result.metrics.get("power_w")
    extra = spec.i_bleed + (buffer_current(spec.ibias, intent.buffer_current_ratio)
                            if has_buffer(circuit) else 0.0)
    gate_swing = abs(gate_level(model, pass_sizing, spec.vdd, spec.iload_min, spec)
                     - gate_level(model, pass_sizing, spec.vdd, spec.iload_max, spec))
    metrics = {
        "dropout_v": abs(pass_sizing.vds_sat_v),
        "loop_gain_db": to_db(min(gains)) if None not in gains else None,
        "phase_margin_deg": min(margins) if None not in margins else None,
        "line_reg_v_per_v": heavy["line_v_per_v"],
        "load_reg_v_per_a": heavy["zout_ohm"],
        "psrr_db": (-20.0 * math.log10(heavy["line_v_per_v"])
                    if heavy["line_v_per_v"] else None),
        "iq_a": power / spec.ea_vdd + extra if power is not None else None,
        "droop_v": (_droop(circuit, spec, gate_swing, heavy, resistors, capacitors,
                           gate_capacitance(model, pass_sizing))
                    if heavy["ea_gm"] else None),
    }
    return {k: v for k, v in metrics.items() if v is not None}


def _droop(circuit, spec, gate_swing, readings, resistors, capacitors, c_gate) -> float:
    """The predicted load-transient droop (:func:`~.load_step.droop`).

    A two-stage error amplifier moves the gate through its compensation
    network: its first stage's transconductance, its whole DC gain, the
    compensation capacitor and the resistor in series with it.  In a
    capacitor-less LDO the output's own fall moves the gate, through the
    capacitor across the pass device (:func:`~.load_step.coupled_droop`).

    :param circuit: the LDO circuit.
    :param spec: the LDO spec.
    :param gate_swing: how far the pass gate moves between the two loads, in V.
    :param readings: the loop's readings at ``iload_max``
        (:func:`~.loop.loop_readings`).
    :param resistors: every sized resistor's value by ref.
    :param capacitors: every sized capacitor's value by ref.
    :param c_gate: the pass gate's capacitance in F.
    :returns: the droop in V.
    """
    resistor_ref, capacitor_ref = compensation_refs(circuit)
    if compensates_pass_device(circuit):
        return coupled_droop(spec, gate_swing, c_gate, capacitors[capacitor_ref])
    if capacitor_ref is None:
        return droop(spec, gate_swing, readings["ea_gm"], readings["ea_out_ohm"],
                     readings["ea_out_cap_f"])
    return droop(spec, gate_swing, readings["ea_gm"],
                 readings["ea_gain"] / readings["ea_gm"], capacitors[capacitor_ref],
                 resistors.get(resistor_ref, 0.0))
