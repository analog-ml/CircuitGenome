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
  discharges the gate's capacitance ``C_g``, and the pass device has taken
  over once the gate has moved by ``ΔV_g``, the difference between its levels
  at the two loads.  The gate has moved that far at
  ``t* = √(2·C_g·ΔV_g·cl / (gm_ea·β·Δi))``, when ``vout`` has fallen
  ``Δi·t*/cl = √(2·Δi·C_g·ΔV_g / (gm_ea·β·cl))``.
* **Holding the gate there.**  Once settled, the error amplifier must keep
  the gate ``ΔV_g`` lower, which takes an output error of
  ``ΔV_g / (A_ea·β)`` with ``A_ea = gm_ea·r_gate`` its DC gain.  An error
  amplifier with little gain leaves ``vout`` that much lower for good.

The last two are the two ends of one settling: where the amplifier has much
gain the race sets the dip, where it has little the dip is the final level.
They are combined as a root sum of squares, which keeps whichever dominates.
:doc:`/theory/ldo_sizing` compares the result with ngspice.
"""
from __future__ import annotations

import math

from .models import LdoSpec


def droop(spec: LdoSpec, gate_swing_v: float, ea_gm: float, gate_ohm: float,
          gate_cap_f: float) -> float:
    """The predicted dip of ``vout`` below its level at ``iload_min`` when the
    load steps to ``iload_max``.

    :param spec: the LDO spec: the load range, ``cl``, ``esr`` and the
        divider's ratio.
    :param gate_swing_v: how far the pass gate moves between the two loads,
        in V.
    :param ea_gm: the error amplifier's transconductance from its feedback
        input to the pass gate, in A/V.
    :param gate_ohm: the resistance at the pass gate, in Ω.
    :param gate_cap_f: the capacitance at the pass gate, in F.
    :returns: the droop in V.
    """
    delta_i = spec.iload_max - spec.iload_min
    drive = ea_gm * spec.feedback_ratio      # gate current per volt of output error
    race = math.sqrt(2.0 * delta_i * gate_cap_f * gate_swing_v / (drive * spec.cl))
    hold = gate_swing_v / (drive * gate_ohm)
    return delta_i * spec.esr + math.hypot(race, hold)
