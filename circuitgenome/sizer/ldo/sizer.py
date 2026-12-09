"""Size an LDO: the pass device, the divider and the error amplifier.

:func:`size_ldo` runs the steps in order:

1. the pass device, saturated at dropout, and the divider
   (:mod:`~.pass_device`);
2. the error amplifier, sized by the op-amp sizer to the spec the LDO spec
   maps to (:mod:`~.error_amp`), and checked for reaching the pass gate's
   levels;
3. the predicted metrics: the loop's DC readings at both loads
   (:mod:`~circuitgenome.sizer.ldo.loop`), the dropout and the quiescent current.

:doc:`/theory/ldo_sizing` explains each step.
"""
from __future__ import annotations

import math

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.gmid_lut import GmIdLut
from ..devices.gmid_model import GmIdModel
from ..models import SizingResult, TechParams, UnsupportedTechError
from ..opamp.gmid.intent import intent_for_tech
from .error_amp import (
    error_amp_spec,
    gate_level,
    gate_range,
    output_window,
    size_error_amp,
    swing_misses,
)
from .loop import dc_readings, to_db
from .models import LDO_METRICS, LdoSpec
from .pass_device import PASS_REF, at_load, pass_current, size_divider, size_pass_device


def size_ldo(circuit: SynthesizedCircuit, tech: TechParams, spec: LdoSpec) -> SizingResult:
    """Size an LDO circuit to a spec.

    :param circuit: an LDO circuit, as ``synthesize(circuit_type="ldo")``
        builds it.
    :param tech: the technology; it must have a gm/Id table.
    :param spec: the LDO spec.
    :returns: every device's sizing and the predicted metrics, keyed by
        :data:`~.models.LDO_METRICS`.  ``solver_status`` and the error
        amplifier's warnings are the op-amp sizer's; ``bias_feasible`` is
        ``False`` when the error amplifier cannot bias or cannot reach the
        pass gate's levels, with the reason in ``warnings``.
    :raises UnsupportedTechError: when ``tech`` has no gm/Id table.
    :raises ValueError: when the dropout bound is below what the technology
        reaches (:func:`~.pass_device.size_pass_device`).
    """
    if not getattr(tech, "gmid_lut", None):
        raise UnsupportedTechError(
            f"LDO sizing needs a gm/Id table; technology '{tech.name}' has none.")
    model = GmIdModel(tech, GmIdLut(tech.gmid_lut), intent_for_tech(tech.name).role_policy())
    pass_sizing = size_pass_device(model, spec)
    divider = size_divider(spec)
    ea_spec = error_amp_spec(model, pass_sizing, spec)
    ea, ea_result = size_error_amp(circuit, tech, ea_spec)
    transistors = {**ea_result.transistors, PASS_REF: pass_sizing}
    resistors = {**ea_result.resistors, **divider}
    warnings = [f"error amplifier: {w}" for w in ea_result.warnings]
    misses = swing_misses(output_window(ea, ea_result.transistors, ea_spec),
                          gate_range(model, pass_sizing, spec))
    warnings += misses
    metrics = _predicted_metrics(circuit, model, transistors, resistors, spec,
                                 ea_result) if ea_result.transistors else {}
    margins = {m.key: m.margin(metrics[m.key], spec) for m in LDO_METRICS
               if metrics.get(m.key) is not None
               and getattr(spec, m.spec_field) is not None}
    return SizingResult(
        transistors=transistors, resistors=resistors, capacitors={},
        metrics=metrics, margins=margins, solver_status=ea_result.solver_status,
        bias_feasible=ea_result.bias_feasible and not misses, warnings=warnings)


def _predicted_metrics(circuit, model, transistors, resistors, spec, ea_result):
    """The predicted metrics of a sized LDO.

    :param circuit: the LDO circuit.
    :param model: the gm/Id model.
    :param transistors: every MOSFET's sizing, the pass device's at
        ``iload_max``.
    :param resistors: every sized resistor's value by ref.
    :param spec: the LDO spec.
    :param ea_result: the error amplifier's sizing, read for its power.
    :returns: metric key -> value, for each metric that could be predicted.
    """
    pass_sizing = transistors[PASS_REF]
    readings = {}
    for iload in (spec.iload_min, spec.iload_max):
        at = at_load(model, pass_sizing, pass_current(spec, iload))
        readings[iload] = dc_readings(
            circuit, model, {**transistors, PASS_REF: at}, resistors, spec,
            gate_level(model, pass_sizing, spec.vdd, iload, spec))
    gains = [r["loop_gain"] for r in readings.values()]
    heavy = readings[spec.iload_max]
    power = ea_result.metrics.get("power_w")
    metrics = {
        "dropout_v": abs(pass_sizing.vds_sat_v),
        "loop_gain_db": to_db(min(gains)) if None not in gains else None,
        "line_reg_v_per_v": heavy["line_v_per_v"],
        "load_reg_v_per_a": heavy["zout_ohm"],
        "psrr_db": (-20.0 * math.log10(heavy["line_v_per_v"])
                    if heavy["line_v_per_v"] else None),
        "iq_a": power / spec.vdd + spec.i_bleed if power is not None else None,
    }
    return {k: v for k, v in metrics.items() if v is not None}
