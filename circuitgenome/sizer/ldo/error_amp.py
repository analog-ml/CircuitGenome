"""The error amplifier: sized by the op-amp sizer, checked against the pass gate.

An LDO template copies one op-amp template for its error amplifier (its
``config.error_amp``), so the error amplifier *is* that op-amp, built from the
LDO's own variants (:func:`equivalent_opamp`).  :func:`recognize_error_amp`
runs it through the recognizer, once per LDO; :func:`error_amp_spec` turns
the LDO spec into the op-amp spec it is sized to, and
:func:`size_error_amp` sizes it with the op-amp sizer.
Its devices carry the same names in both netlists, so the sizes carry over to
the LDO by name.

The op-amp sizer does not check that a one-stage amplifier's output can reach
the levels the pass gate needs.  :func:`gate_range` gives those levels and
:func:`output_window` the window the error amplifier's output can reach while
every device under it stays saturated; :func:`swing_misses` compares them.

Behind a pass-gate buffer (:mod:`~.buffer`) the error amplifier drives the
follower instead: its output sits the follower's ``|Vgs|`` below the pass
gate (:func:`output_range`) and is loaded by the follower's gate.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.recognizer.models import (
    FunctionalBlockRecognitionResult,
    ParsedNetlist,
    SubcircuitRecognitionResult,
)
from circuitgenome.synthesizer import to_flat_spice
from circuitgenome.synthesizer.loader import load_circuit_type, load_topologies
from circuitgenome.synthesizer.models import SynthesizedCircuit, TopologyTemplate
from circuitgenome.synthesizer.synthesizer import build_circuit

from ..devices.gmid_model import GmIdModel
from ..devices.iv_table import VTH_CURRENT_DENSITY, load_iv_table
from ..models import SizingResult, TechParams, TransistorSizing
from ..network.stacks import stack_bound
from ..opamp.gmid.intent import GmIdIntent
from ..opamp.models import SizingSpec
from ..opamp.sizer import size_circuit
from .models import LdoSpec
from .pass_device import at_load, gate_capacitance, pass_current, pass_type

#: The error amplifier's output net in its op-amp netlist, and the slot whose
#: devices are its input pair.
OPAMP_OUTPUT, INPUT_PAIR_SLOT = "out", "input_pair"


@dataclass(frozen=True)
class ErrorAmp:
    """An LDO's error amplifier in the form the op-amp sizer takes.

    :param topology: the op-amp template it copies.
    :param circuit: the equivalent op-amp circuit.
    :param parsed: its parsed netlist.
    :param sr: its subcircuit recognition result.
    :param fbr: its functional block recognition result.
    """
    topology: TopologyTemplate
    circuit: SynthesizedCircuit
    parsed: ParsedNetlist
    sr: SubcircuitRecognitionResult
    fbr: FunctionalBlockRecognitionResult


def equivalent_opamp(circuit: SynthesizedCircuit) -> tuple[TopologyTemplate, SynthesizedCircuit]:
    """The op-amp an LDO's error amplifier copies, built from the LDO's variants.

    :param circuit: an LDO circuit.
    :returns: ``(op-amp template, op-amp circuit)``.
    :raises ValueError: when the circuit's template names no error amplifier,
        or the op-amp's filters reject its variants.
    """
    ldo = next((t for t in load_circuit_type("ldo")[1] if t.name == circuit.topology), None)
    opamp_name = ldo.config.get("error_amp") if ldo else None
    opamp = next((t for t in load_topologies() if t.name == opamp_name), None)
    if opamp is None:
        raise ValueError(f"'{circuit.topology}' names no op-amp template as its "
                         f"error amplifier (config.error_amp).")
    built = build_circuit(opamp, {s.name: circuit.variant_map[s.name] for s in opamp.slots})
    if built is None:
        raise ValueError(f"'{opamp.name}' rejects the error amplifier of {circuit.name}.")
    return opamp, built


def gate_level(model: GmIdModel, pass_sizing: TransistorSizing, vin: float,
               iload: float, spec: LdoSpec, vout: float | None = None,
               large_signal: bool = False) -> float:
    """The pass gate's level at a supply and a load: ``vin − |Vgs|`` for a
    PMOS pass device; ``vout + Vgs`` for an NMOS follower, its threshold
    raised by the body effect of its source at ``vout`` over a grounded bulk.

    ``|Vgs|`` comes from the gm/Id table, except below threshold (a current
    density under :data:`~circuitgenome.sizer.devices.iv_table.VTH_CURRENT_DENSITY`
    ``/ L``, the pass device at ``iload_min``) when the technology has an
    I–V table.  There the gm/Id table answers poorly: below its weakest
    inversion it reads its edge, and on sky130 its PMOS points jump from
    748 nA/µm to 1.4 nA/µm across a subthreshold hump, so the light-load
    gate was read 0.24 V off (#476).  The I–V table gives the ``Vgs`` at
    which the device carries the current at its own ``Vds``, ``vin − vout``
    (:meth:`~circuitgenome.sizer.devices.iv_table.IvTable.vgs_for`).

    :param model: the gm/Id model.
    :param pass_sizing: the pass device's sizing.
    :param vin: the supply in V; with ``vout`` it sets the device's ``Vds``.
    :param iload: the load current in A.
    :param spec: the LDO spec (for the divider's bleed current and ``vout``).
    :param vout: the output's level in V; ``spec.vout`` when ``None``.
    :param large_signal: read the I–V table at every current, not only below
        threshold: near dropout the pass device leaves saturation, where the
        gm/Id table does not hold it.
    :returns: the gate level in V.
    """
    vout = spec.vout if vout is None else vout
    dtype, current = pass_type(pass_sizing), pass_current(spec, iload)
    l_um, id_w = pass_sizing.l_um, current / pass_sizing.w_um
    if model.tech.iv_table and (large_signal or id_w < VTH_CURRENT_DENSITY / l_um):
        vgs = load_iv_table(model.tech.iv_table).vgs_for(dtype, l_um, id_w, vin - vout)
    else:
        vgs = abs(at_load(model, pass_sizing, current).vgs_v)
    if dtype == "nmos":
        return vout + vgs + model.body_vth_shift("nmos", vout)
    return vin - vgs


def gate_range(model: GmIdModel, pass_sizing: TransistorSizing,
               spec: LdoSpec) -> tuple[float, float]:
    """The pass gate levels the error amplifier must reach.

    :param model: the gm/Id model.
    :param pass_sizing: the pass device's sizing.
    :param spec: the LDO spec.
    :returns: ``(low, high)``.  A PMOS pass device: fully on at
        ``iload_max`` and the lowest supply, ``vout + dropout_max_v``
        (``vdd`` without a dropout bound); nearly off at ``iload_min`` and
        ``vdd``.  An NMOS follower the other way round: nearly off at
        ``iload_min``, fully on at ``iload_max``.
    """
    vin_low = spec.vdd if spec.dropout_max_v is None else spec.vout + spec.dropout_max_v
    on = gate_level(model, pass_sizing, vin_low, spec.iload_max, spec)
    off = gate_level(model, pass_sizing, spec.vdd, spec.iload_min, spec)
    return (off, on) if pass_type(pass_sizing) == "nmos" else (on, off)


def output_range(model: GmIdModel, pass_sizing: TransistorSizing, spec: LdoSpec,
                 follower: TransistorSizing | None = None) -> tuple[float, float]:
    """The levels the error amplifier's output must reach.

    :param model: the gm/Id model.
    :param pass_sizing: the pass device's sizing.
    :param spec: the LDO spec.
    :param follower: the pass-gate buffer's follower, or ``None`` without a
        buffer.
    :returns: ``(low, high)``: :func:`gate_range`, lowered by the follower's
        ``|Vgs|`` behind a buffer.
    """
    shift = abs(follower.vgs_v) if follower is not None else 0.0
    low, high = gate_range(model, pass_sizing, spec)
    return low - shift, high - shift


def error_amp_spec(model: GmIdModel, pass_sizing: TransistorSizing, spec: LdoSpec,
                   follower: TransistorSizing | None = None) -> SizingSpec:
    """The op-amp spec the error amplifier is sized to.

    It runs from the error amplifier's rail (``spec.ea_vdd``).  Its inputs
    sit at ``vref`` and its output at the pass gate's level at ``iload_max``.
    It drives the pass device's gate capacitance.  Its gain must make up the
    loop gain the pass device and the divider do not give,
    ``T = A_ea·β·A_pass`` at ``iload_max``, the worse load: a PMOS pass
    device's ``gm`` over the output's conductance, an NMOS follower's
    ``gm/(gm + gmb + g_out)``, under one.  Its output must
    reach the top of :func:`output_range`, which the op-amp sizer turns into a
    bound on the load devices' ``Vdsat``.

    Behind a pass-gate buffer it drives the follower's gate capacitance
    instead, and its output sits the follower's ``|Vgs|`` lower.

    :param model: the gm/Id model.
    :param pass_sizing: the pass device's sizing at ``iload_max``.
    :param spec: the LDO spec.
    :param follower: the pass-gate buffer's follower, or ``None`` without a
        buffer.
    :returns: the op-amp spec.
    """
    w, l, ids = pass_sizing.w_um, pass_sizing.l_um, pass_sizing.ids_a
    dtype = pass_type(pass_sizing)
    driven = follower if follower is not None else pass_sizing
    shift = abs(follower.vgs_v) if follower is not None else 0.0
    gain_min_db = None
    if spec.loop_gain_min_db is not None:
        g_out = (model.gds(dtype, w, l, ids, vds=spec.vdd - spec.vout)
                 + spec.i_bleed / spec.vout)
        gm = model.gm(dtype, w, l, ids)
        pass_gain = (gm / (gm + model.gmb(dtype, w, l, ids, spec.vout) + g_out)
                     if dtype == "nmos" else gm / g_out)
        gain_min_db = spec.loop_gain_min_db - 20.0 * math.log10(
            spec.feedback_ratio * pass_gain)
    return SizingSpec(
        vdd=spec.ea_vdd, vss=spec.vss, ibias=spec.ibias,
        cl=gate_capacitance(model, driven),
        gain_min_db=gain_min_db,
        output_swing_max_v=output_range(model, pass_sizing, spec, follower)[1],
        vcm_v=spec.vref,
        vout_level_v=gate_level(model, pass_sizing, spec.vdd, spec.iload_max, spec) - shift)


def recognize_error_amp(circuit: SynthesizedCircuit) -> ErrorAmp:
    """Build an LDO's error amplifier and run it through the recognizer.

    It depends on the circuit alone, so one result serves every sizing of
    that LDO.

    :param circuit: the LDO circuit.
    :returns: the error amplifier, ready for :func:`size_error_amp`.
    :raises ValueError: when the circuit's template names no error amplifier,
        or the op-amp's filters reject its variants (:func:`equivalent_opamp`).
    """
    opamp, ea = equivalent_opamp(circuit)
    parsed = parse(to_flat_spice(ea))
    sr = recognize(parsed)
    return ErrorAmp(opamp, ea, parsed, sr, assign_slots(sr, opamp))


def size_error_amp(error_amp: ErrorAmp, tech: TechParams, ea_spec: SizingSpec,
                   intent: GmIdIntent | None = None) -> SizingResult:
    """Size an LDO's error amplifier with the op-amp sizer.

    :param error_amp: the recognised error amplifier
        (:func:`recognize_error_amp`).
    :param tech: the technology.
    :param ea_spec: the op-amp spec (:func:`error_amp_spec`).
    :param intent: the op-amp sizer's design intent; ``None`` for the
        technology's own.
    :returns: the error amplifier's sizing.
    """
    return size_circuit(error_amp.parsed, error_amp.sr, error_amp.fbr,
                        error_amp.topology, tech, ea_spec, intent=intent)


def output_window(ea: SynthesizedCircuit, sizing: dict[str, TransistorSizing],
                  ea_spec: SizingSpec) -> tuple[float | None, float | None]:
    """How low and how high the error amplifier's output can go with every
    device stacked under it still saturated
    (:func:`~circuitgenome.sizer.network.stacks.stack_bound`).

    :param ea: the equivalent op-amp circuit.
    :param sizing: its devices' sizings.
    :param ea_spec: its spec (rails and input level).
    :returns: ``(low, high)`` in V; ``None`` on a side no MOSFET stack bounds
        (a resistor load sets the level there).
    """
    devices = [d for _, d in ea.devices if d.type in ("nmos", "pmos")]
    pair = {d.ref for d in devices if d.ref.endswith(f"_{INPUT_PAIR_SLOT}")}
    levels = (ea_spec.vdd, ea_spec.vss, ea_spec.vcm)
    return (stack_bound(OPAMP_OUTPUT, "nmos", devices, pair, sizing, *levels),
            stack_bound(OPAMP_OUTPUT, "pmos", devices, pair, sizing, *levels))


def swing_misses(window: tuple[float | None, float | None],
                 needed: tuple[float, float]) -> list[str]:
    """Where the error amplifier's output window falls short of the pass gate.

    :param window: ``(low, high)`` from :func:`output_window`.
    :param needed: ``(low, high)`` from :func:`output_range`.
    :returns: one message per edge the window misses; empty when it covers
        the range.
    """
    (lo, hi), (need_lo, need_hi) = window, needed
    misses = []
    if hi is not None and hi < need_hi:
        misses.append(
            f"the error amplifier's output reaches only {hi:.2f} V, below the "
            f"{need_hi:.2f} V that turns the pass device down to iload_min")
    if lo is not None and lo > need_lo:
        misses.append(
            f"the error amplifier's output goes down only to {lo:.2f} V, above "
            f"the {need_lo:.2f} V that turns the pass device fully on at dropout")
    return misses
