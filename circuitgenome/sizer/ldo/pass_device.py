"""The pass device and the feedback divider: the two blocks an LDO adds.

The **pass device** is a PMOS common source, or an NMOS source follower
behind a higher rail (#399).  Either is sized to stay saturated at dropout.
At ``iload_max`` and ``vdd = vout + dropout_max_v`` it has just
``dropout_max_v`` across it, so
its ``Vdsat`` must fit under that budget: the sizer takes the strongest
inversion (the lowest gm/Id, so the narrowest device) whose ``Vdsat`` is at
most :data:`VDSAT_FRACTION` of the budget, at the shortest channel, and the
width that carries the full current there.  It then still has gain at dropout,
so the LDO still regulates.

The **divider** sets ``vout = vref·(1 + R1/R2)``, carrying ``i_bleed``.
"""
from __future__ import annotations

import math
from dataclasses import replace

from circuitgenome.synthesizer.models import Device, SynthesizedCircuit

from ..devices.device_model import CURRENT_SOURCE, sized_transistor
from ..devices.gmid_model import GmIdModel
from ..models import TransistorSizing
from .models import LdoSpec

#: The PMOS pass device's ref in an LDO netlist, and the divider's two
#: resistors'.  An NMOS pass device is ``mn1_pass_device``
#: (:func:`pass_device`).
PASS_REF = "mp1_pass_device"
R_TOP_REF, R_BOTTOM_REF = "r1_feedback_network", "r2_feedback_network"

#: The fraction of the dropout budget the pass device's ``Vdsat`` may use at
#: ``iload_max``.  The rest is room for the device to sit above its knee,
#: where its output resistance, and so the loop gain, has not collapsed.
VDSAT_FRACTION = 0.8


def pass_current(spec: LdoSpec, iload: float) -> float:
    """The pass device's current at a load: the load plus the divider's bleed.

    :param spec: the LDO spec.
    :param iload: the load current in A.
    :returns: the drain current in A.
    """
    return iload + spec.i_bleed


def pass_device(circuit: SynthesizedCircuit) -> Device:
    """The LDO's pass device: the transistor of its ``pass_device`` slot.

    :param circuit: the LDO circuit.
    :returns: the device; its ``type`` says which kind it is.
    """
    return next(d for _, d in circuit.devices if d.ref.endswith("_pass_device"))


def pass_type(sizing: TransistorSizing) -> str:
    """The pass device's type, read from the sign of its ``Vgs``.

    :param sizing: its sizing.
    :returns: ``"nmos"`` or ``"pmos"``.
    """
    return "nmos" if sizing.vgs_v > 0 else "pmos"


def size_pass_device(model: GmIdModel, spec: LdoSpec, l_mult: float = 1.0,
                     vdsat_fraction: float = VDSAT_FRACTION,
                     device: Device | None = None) -> TransistorSizing:
    """Size the pass device to stay saturated at dropout.

    :param model: the technology's gm/Id model.
    :param spec: the LDO spec; without ``dropout_max_v`` the device is sized
        at the table's strongest inversion, the narrowest it can be.
    :param l_mult: its channel length, as a multiple of the technology's
        shortest one.
    :param vdsat_fraction: the fraction of the dropout budget its ``Vdsat``
        may use.
    :param device: the circuit's pass device (:func:`pass_device`); ``None``
        for the PMOS one, :data:`PASS_REF`.
    :returns: the sizing at ``iload_max``, with as many fingers as the width
        needs (each at most the technology's widest device).
    :raises ValueError: when no point of the gm/Id table has a ``Vdsat`` that
        small: the dropout budget is below what the technology can reach.
    """
    tech, lut = model.tech, model.lut
    ref, dtype = (device.ref, device.type) if device is not None else (PASS_REF, "pmos")
    l_um = tech.length.snap(l_mult * tech.length.min)
    if spec.dropout_max_v is None:
        gm_id = float(lut.gm_id_axis[0])
    else:
        vdsat_max = vdsat_fraction * spec.dropout_max_v
        gm_id = lut.min_gm_id_for_vdsat(dtype, l_um, vdsat_max)
        if gm_id is None:
            raise ValueError(
                f"A {spec.dropout_max_v * 1e3:.0f} mV dropout needs a pass device "
                f"Vdsat under {vdsat_max * 1e3:.0f} mV, below what {tech.name}'s "
                f"gm/Id table reaches at L = {l_um} µm.")
    ids = pass_current(spec, spec.iload_max)
    geom = model.geometry_for(dtype, ids, CURRENT_SOURCE, gm_id=gm_id, l_um=l_um)
    w_um = tech.width.snap_total(geom.w_um)
    sizing = sized_transistor(model, ref, dtype, w_um, l_um, ids)
    return replace(sizing, fingers=math.ceil(w_um / tech.width.max - 1e-9))


def gate_capacitance(model: GmIdModel, sizing: TransistorSizing) -> float:
    """The capacitance a gate puts on the node that drives it: the pass
    gate's, or the pass-gate follower's.

    :param model: the gm/Id model.
    :param sizing: the device's sizing.
    :returns: its gate's capacitance to the source and to the drain together
        (:meth:`~circuitgenome.sizer.devices.gmid_model.GmIdModel.gate_caps`),
        in F.
    """
    return sum(model.gate_caps(pass_type(sizing), sizing.w_um, sizing.l_um, sizing.ids_a))


def at_load(model: GmIdModel, sizing: TransistorSizing, current: float) -> TransistorSizing:
    """The pass device's sizing read at another current: same geometry, its
    ``Vgs`` and ``Vdsat`` taken from the table there.

    :param model: the gm/Id model.
    :param sizing: the pass device's sizing.
    :param current: the drain current in A.
    :returns: the sizing at ``current``.
    """
    at = sized_transistor(model, sizing.ref, pass_type(sizing), sizing.w_um, sizing.l_um,
                          current)
    return replace(at, fingers=sizing.fingers)


def size_divider(spec: LdoSpec) -> dict[str, float]:
    """The divider's two resistors.

    :param spec: the LDO spec.
    :returns: ref -> Ω: ``R1 = (vout − vref)/i_bleed`` from the output to the
        feedback node, ``R2 = vref/i_bleed`` from there to ground.
    """
    return {R_TOP_REF: (spec.vout - spec.vref) / spec.i_bleed,
            R_BOTTOM_REF: spec.vref / spec.i_bleed}
