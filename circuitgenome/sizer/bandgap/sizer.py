"""Size a bandgap reference: the PNP core's resistors, the current sources,
then the op-amp by the op-amp sizer.

The order follows what depends on what:

1. **The core.**  Each branch carries the spec's ``ibias`` at 27 °C.  The
   PNP table gives the voltage difference between one PNP and the group at
   that current, and so ``r1``; ``r2`` is the value that makes the output
   move least over the spec's temperature range
   (:mod:`~circuitgenome.sizer.bandgap.core`).
2. **The current sources** are three equal PMOS devices at that current, at
   the length and gm/Id the technology's design intent gives a current
   source.  Their ``|Vgs|`` says where their gate rests below the supply.
3. **The op-amp** is sized by the op-amp sizer
   (:mod:`~circuitgenome.sizer.opamp.embedded`) to a spec derived here
   (:func:`opamp_spec`): its inputs at one PNP's voltage, its output at the
   sources' gate, the three gates as its load, and the gain the output-error
   and line-regulation bounds call for.
4. **The predicted metrics.**  The output and its drift come from the PNP
   table with the op-amp and the sources taken as ideal; the loop gain,
   phase margin, line regulation and PSRR from the whole sized circuit's
   node equations (:mod:`~circuitgenome.sizer.bandgap.loop`); the supply
   current from the three branches and the op-amp's own.

No simulation runs here.
"""
from __future__ import annotations

import math
from dataclasses import replace

import numpy as np

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.bjt_table import BjtTable, load_bjt_table
from ..devices.device_model import CURRENT_SOURCE, sized_transistor
from ..devices.gmid_lut import GmIdLut
from ..devices.gmid_model import GmIdModel
from ..models import SizingResult, TechParams, TransistorSizing, UnsupportedTechError
from ..opamp.embedded import EmbeddedOpamp, recognize_embedded_opamp, size_embedded_opamp
from ..opamp.gmid.intent import intent_for_tech
from ..opamp.models import SizingSpec
from ..spice.temperature import temperature_grid
from .core import (
    ROOM_C,
    TEMP_STEP_C,
    core_resistor,
    drift_ppm_per_c,
    output_resistor,
    reference,
)
from .loop import GATE, GROUP, UNIT, VREF, loop_readings, pnp_resistance
from .models import BANDGAP_METRICS, BandgapSpec

#: The three current sources' refs in a bandgap netlist, the core's two
#: resistors and the PNPs: the single one, the group and the output branch's.
SOURCE_REFS = ("mp1_current_sources", "mp2_current_sources", "mp3_current_sources")
R1_REF, R2_REF = "r1_pnp_core", "r2_pnp_core"
UNIT_PNP_REF, GROUP_PNP_REF, OUTPUT_PNP_REF = "q1_pnp_core", "q2_pnp_core", "q3_pnp_core"

#: How far the op-amp's output may have to sit from where it rests with its
#: inputs equal, in V.  The op-amp's inputs part by that over its gain, and
#: the output moves by ``r2/r1`` times as much.
OUTPUT_OFFSET_V = 0.5


def spec_temperatures(spec: BandgapSpec) -> np.ndarray:
    """The temperatures a bandgap's drift is read over.

    :param spec: the bandgap spec.
    :returns: the temperatures in °C from ``temp_min_c`` to ``temp_max_c``,
        :data:`~.core.TEMP_STEP_C` apart.
    """
    return temperature_grid(spec.temp_min_c, spec.temp_max_c, TEMP_STEP_C)


def size_core(table: BjtTable, spec: BandgapSpec) -> dict[str, float]:
    """The core's two resistors.

    :param table: the unit PNP's table.
    :param spec: the bandgap spec.
    :returns: ref -> Ω: ``r1`` for the spec's ``ibias`` in each branch at
        27 °C, and ``r2`` for the flattest output over the spec's
        temperatures.
    """
    r1 = core_resistor(table, spec.ibias, spec.pnp_ratio)
    return {R1_REF: r1,
            R2_REF: output_resistor(table, r1, spec.pnp_ratio, spec_temperatures(spec))}


def size_sources(model: GmIdModel, spec: BandgapSpec) -> dict[str, TransistorSizing]:
    """The three current sources: equal PMOS devices carrying ``ibias``.

    :param model: the technology's gm/Id model.
    :param spec: the bandgap spec.
    :returns: ref -> sizing, at the length and gm/Id the model's policy
        gives a current source.
    """
    geom = model.geometry_for("pmos", spec.ibias, CURRENT_SOURCE)
    w_um = model.tech.width.snap(geom.w_um)
    return {ref: sized_transistor(model, ref, "pmos", w_um, geom.l_um, spec.ibias)
            for ref in SOURCE_REFS}


def opamp_spec(model: GmIdModel, sources: dict[str, TransistorSizing],
               resistors: dict[str, float], v_pnp: float, spec: BandgapSpec) -> SizingSpec:
    """The op-amp spec a bandgap's op-amp is sized to.

    Its inputs rest at one PNP's voltage and its output at the current
    sources' gate, whose capacitance is its load.  An op-amp of gain ``A``
    whose output must sit ``ΔV`` from where it rests with equal inputs holds
    its inputs ``ΔV/A`` apart, and that reaches the output multiplied by
    ``r2/r1``.  Two bounds ask for gain:

    * the output error, with ``ΔV`` taken as :data:`OUTPUT_OFFSET_V`;
    * the line regulation, with the gate following the supply volt for volt
      and the op-amp's resting level not following at all, the worse case.

    :param model: the gm/Id model.
    :param sources: the current sources' sizing (:func:`size_sources`).
    :param resistors: the core's resistors (:func:`size_core`).
    :param v_pnp: one PNP's voltage at the branch current and 27 °C, in V.
    :param spec: the bandgap spec.
    :returns: the op-amp spec; without either bound it asks for no gain.
    """
    source = sources[SOURCE_REFS[0]]
    ratio = resistors[R2_REF] / resistors[R1_REF]
    gains = []
    if spec.vref_error_max_v is not None:
        gains.append(ratio * OUTPUT_OFFSET_V / spec.vref_error_max_v)
    if spec.line_reg_max_v_per_v is not None:
        gains.append(ratio / spec.line_reg_max_v_per_v)
    return SizingSpec(
        vdd=spec.vdd, vss=spec.vss, ibias=spec.ibias,
        cl=len(sources) * sum(model.gate_caps("pmos", source.w_um, source.l_um, source.ids_a)),
        gain_min_db=20.0 * math.log10(max(gains)) if gains else None,
        vcm_v=v_pnp, vout_level_v=spec.vdd - abs(source.vgs_v))


def size_bandgap(circuit: SynthesizedCircuit, tech: TechParams, spec: BandgapSpec, *,
                 opamp: EmbeddedOpamp | None = None) -> SizingResult:
    """Size a bandgap circuit to a spec.

    :param circuit: a bandgap circuit, as
        ``synthesize(circuit_type="bandgap")`` builds it.
    :param tech: the technology; it must have a gm/Id table and a PNP table.
    :param spec: the bandgap spec.
    :param opamp: the circuit's recognised op-amp
        (:func:`~circuitgenome.sizer.opamp.embedded.recognize_embedded_opamp`),
        when the caller already has it.
    :returns: every device's sizing, the PNP group's count in
        ``bjt_counts``, and the predicted metrics, keyed by
        :data:`~.models.BANDGAP_METRICS`.  ``solver_status``,
        ``bias_feasible`` and the op-amp's warnings are the op-amp sizer's.
        When the op-amp sizer returns no sizes only the core and the sources
        are sized and every metric is missing.
    :raises UnsupportedTechError: when ``tech`` has no gm/Id table or no PNP
        table.
    :raises ValueError: when the PNP table does not cover the spec: a PNP's
        current, anywhere in the temperature range, or the range itself
        reaches outside it
        (:meth:`~circuitgenome.sizer.devices.bjt_table.BjtTable.veb`).
    """
    if not getattr(tech, "gmid_lut", None) or not getattr(tech, "bjt_table", None):
        raise UnsupportedTechError(
            f"Bandgap sizing needs a gm/Id table and a PNP table; technology "
            f"'{tech.name}' lacks one.")
    table = load_bjt_table(str(tech.bjt_table))
    model = GmIdModel(tech, GmIdLut(tech.gmid_lut), intent_for_tech(tech.name).role_policy())
    resistors, sources = size_core(table, spec), size_sources(model, spec)
    v_pnp = table.veb(spec.ibias, ROOM_C)
    counts = {GROUP_PNP_REF: spec.pnp_ratio}

    sized = size_embedded_opamp(opamp or recognize_embedded_opamp(circuit), tech,
                                opamp_spec(model, sources, resistors, v_pnp, spec))
    warnings = [f"op-amp: {w}" for w in sized.warnings]
    if not sized.transistors:
        return replace(sized, transistors=sources, resistors=resistors, metrics={},
                       margins={}, warnings=warnings, bjt_counts=counts)
    transistors = {**sized.transistors, **sources}
    resistors = {**sized.resistors, **resistors}

    temps = spec_temperatures(spec)
    vref = reference(table, resistors[R1_REF], resistors[R2_REF], spec.pnp_ratio, temps)
    vref_room = float(reference(table, resistors[R1_REF], resistors[R2_REF],
                                spec.pnp_ratio, np.array([ROOM_C]))[0])
    readings = loop_readings(
        circuit, model, transistors, resistors, sized.capacitors,
        {UNIT_PNP_REF: pnp_resistance(table, spec.ibias, ROOM_C),
         GROUP_PNP_REF: pnp_resistance(table, spec.ibias, ROOM_C, spec.pnp_ratio),
         OUTPUT_PNP_REF: pnp_resistance(table, spec.ibias, ROOM_C)},
        spec, {UNIT: v_pnp, GROUP: v_pnp, VREF: vref_room,
               GATE: spec.vdd - abs(sources[SOURCE_REFS[0]].vgs_v)})
    line, power = readings["line_v_per_v"], sized.metrics.get("power_w")
    metrics = {
        "vref_error_v": abs(vref_room - spec.vref),
        "temp_drift_ppm_per_c": drift_ppm_per_c(temps, vref),
        "line_reg_v_per_v": line,
        "psrr_db": -20.0 * math.log10(line) if line else None,
        "supply_current_a": (len(sources) * spec.ibias + power / spec.vdd
                             if power is not None else None),
        "phase_margin_deg": readings["phase_margin_deg"],
    }
    margins = {m.key: m.margin(metrics[m.key], spec) for m in BANDGAP_METRICS
               if metrics.get(m.key) is not None and getattr(spec, m.spec_field) is not None}
    return SizingResult(
        transistors=transistors, resistors=resistors, capacitors=dict(sized.capacitors),
        metrics=metrics, margins=margins, solver_status=sized.solver_status,
        bias_feasible=sized.bias_feasible, warnings=warnings, bjt_counts=counts)
