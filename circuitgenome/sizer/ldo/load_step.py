"""How far the output dips when the load steps from light to heavy.

When the load jumps from ``iload_min`` to ``iload_max`` the pass device is
still set for the light load, so the output capacitor supplies the difference
and ``vout`` falls.  The error amplifier sees the fall through the divider and
pulls the pass gate down until the pass device carries the new load.
:func:`droop` predicts how far ``vout`` dips below its level before the step,
from three parts:

* **The capacitor's series resistance** drops ``Δi·esr`` at once.
* **The race for the gate.**  ``vout`` falls at ``Δi/cl``.  The error
  amplifier turns the error ``β·Δvout`` into a current ``gm_ea·β·Δvout`` that
  discharges the capacitance ``C_g`` on its output, and the pass device has
  taken over once the gate has moved by ``ΔV_g``, the difference between its
  levels at the two loads.  The gate has moved that far at
  ``t* = √(2·C_g·ΔV_g·cl / (gm_ea·β·Δi))``, when ``vout`` has fallen
  ``Δi·t*/cl = √(2·Δi·C_g·ΔV_g / (gm_ea·β·cl))``.
* **Holding the gate there.**  Once settled, the error amplifier must keep
  the gate ``ΔV_g`` lower, which takes an output error of
  ``ΔV_g / (A_ea·β)`` with ``A_ea = gm_ea·r_out`` its DC gain.  An error
  amplifier with little gain leaves ``vout`` that much lower for good.

The error amplifier's output is the pass gate itself, or the input of the
follower in front of it (:mod:`~circuitgenome.sizer.ldo.buffer`).  The
follower passes the swing on unchanged, and the model takes it as instant.

The last two are the two ends of one settling: where the amplifier has much
gain the race sets the dip, where it has little the dip is the final level.
They are combined as a root sum of squares, which keeps whichever dominates.

A two-stage error amplifier moves the gate through its compensation network
(:mod:`~circuitgenome.sizer.ldo.compensation`): the first stage's current
``gm_ea·β·Δvout`` charges the compensation capacitor, which takes the place
of ``C_g`` in the race.  A resistor ``R`` in series with that capacitor adds
a second, immediate path: the same current through ``R`` moves the gate by
``gm_ea·R·β·Δvout`` at once, so the gate has moved ``ΔV_g`` when ``vout``
has fallen ``ΔV_g / (gm_ea·R·β)``.  The gate takes whichever path gets it
there first.

A capacitor-less LDO has no large capacitor to supply the step, so ``vout``
falls far faster than any error amplifier answers.  What moves the gate is
the capacitor ``C`` across the pass device: it couples the output's fall
onto the gate, less the share the gate's own capacitance ``C_g`` takes.  The
gate has moved ``ΔV_g`` when ``vout`` has fallen ``ΔV_g·(1 + C_g/C)``
(:func:`coupled_droop`); the error amplifier then brings ``vout`` back.
:doc:`/theory/ldo_sizing` compares the result with ngspice.
"""
from __future__ import annotations

import math

from .models import LdoSpec


def droop(spec: LdoSpec, gate_swing_v: float, ea_gm: float, ea_out_ohm: float,
          ea_out_cap_f: float, series_ohm: float = 0.0) -> float:
    """The predicted dip of ``vout`` below its level at ``iload_min`` when the
    load steps to ``iload_max``.

    :param spec: the LDO spec: the load range, ``cl``, ``esr`` and the
        divider's ratio.
    :param gate_swing_v: how far the pass gate moves between the two loads,
        in V.
    :param ea_gm: the error amplifier's transconductance from its feedback
        input to its output, in A/V.
    :param ea_out_ohm: the resistance at the error amplifier's output, in Ω:
        ``ea_gm`` times it is the amplifier's DC gain to the pass gate.
    :param ea_out_cap_f: the capacitance that current has to charge to move
        the gate, in F: the output node's own, or a two-stage amplifier's
        compensation capacitor.
    :param series_ohm: the resistor in series with the compensation
        capacitor, in Ω; 0 without one.
    :returns: the droop in V.
    """
    delta_i = spec.iload_max - spec.iload_min
    drive = ea_gm * spec.feedback_ratio      # gate current per volt of output error
    race = math.sqrt(2.0 * delta_i * ea_out_cap_f * gate_swing_v / (drive * spec.cl))
    if series_ohm > 0:
        race = min(race, gate_swing_v / (drive * series_ohm))
    hold = gate_swing_v / (drive * ea_out_ohm)
    return delta_i * spec.esr + math.hypot(race, hold)


def coupled_droop(spec: LdoSpec, gate_swing_v: float, c_gate: float, c_comp: float) -> float:
    """The predicted dip of a capacitor-less LDO: how far ``vout`` falls
    before the capacitor across the pass device has pulled the gate to its
    level at ``iload_max``.

    :param spec: the LDO spec: the load range and ``esr``.
    :param gate_swing_v: how far the pass gate moves between the two loads,
        in V.
    :param c_gate: the pass gate's own capacitance in F.
    :param c_comp: the capacitor across the pass device, in F.
    :returns: the droop in V.
    """
    return ((spec.iload_max - spec.iload_min) * spec.esr
            + gate_swing_v * (1.0 + c_gate / c_comp))
