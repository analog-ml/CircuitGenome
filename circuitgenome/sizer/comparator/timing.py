"""How fast a sized StrongARM decides and resets, and what a decision costs.

The models follow one decision of an NMOS-input StrongARM (a PMOS-input one is
its mirror image, with the rails swapped).  ``P``/``Q`` are the input pair's
drains, ``X``/``Y`` the latch outputs.  After a full reset every node sits at
``vdd``; the clock then turns the tail switch on, and the tail current ``I``
splits between the two input devices, ``I/2`` each:

1. **P/Q fall** until ``P`` is one threshold of the latch's stacked device
   below ``vdd`` and that device turns on: ``t₁ = C_P·Vth,stack / (I/2)``.
   Without the internal-node reset ``P``/``Q`` start low and ``t₁ = 0``.
2. **X/Y fall** until ``X`` is one threshold of the latch's top device below
   ``vdd`` and the cross-coupled pair is complete:
   ``t₂ = C_X·Vth,top / (I/2)``.  Across steps 1–2 the input pair has
   amplified the input onto ``X − Y`` by ``A_v = (gm₁/(I/2))·Vth,top``.
3. **Regeneration** amplifies that ``ΔV₀ = A_v·ΔV_in`` exponentially, with
   ``τ = C_X / (gm_stack + gm_top)``, until ``|X − Y|`` reaches ``vdd/2``:
   ``t₃ = τ·ln((vdd/2) / ΔV₀)``.
4. **The output buffer**, when there is one, then swings its load through
   half the supply on its on-current: ``t₄ = cl·(vdd/2) / I_on``.

The delay is ``t₁ + t₂ + t₃ + t₄`` (Razavi, "The StrongARM Latch", IEEE
Solid-State Circuits Magazine, 2015).  :doc:`/theory/comparator_sizing`
explains each step and what the models leave out.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .models import ComparatorSpec

#: ``ln 10``: the time constants a node takes to come within 10 % of the rail
#: it is reset to.
SETTLE_TO_10_PERCENT = math.log(10.0)


@dataclass(frozen=True)
class LatchState:
    """What the timing and energy models read of a sized StrongARM.

    :param i_peak: the tail current while deciding, in A.
    :param c_p: the capacitance on each internal node (``P``, ``Q``) in F.
    :param c_x: the capacitance on each latch output (``X``, ``Y``) in F,
        its load included.
    :param gm_pair: the input device's effective transconductance in A/V,
        degeneration included.
    :param gm_latch: the latch's regeneration transconductance in A/V: the
        stacked and top devices of one side together.
    :param vth_stack: the threshold of the latch's stacked device in V (the
        input pair's type).
    :param vth_top: the threshold of the latch's top device in V.
    :param resets_internal: whether the reset switches also reset ``P``/``Q``.
    :param r_reset_x: the on-resistance of an output reset switch in Ω.
    :param r_reset_p: the on-resistance of an internal-node reset switch in Ω,
        or ``None`` without the internal-node reset.
    :param buffer_on_current: the output buffer's on-current in A, the same
        for both edges, or ``None`` without a buffer.
    """
    i_peak: float
    c_p: float
    c_x: float
    gm_pair: float
    gm_latch: float
    vth_stack: float
    vth_top: float
    resets_internal: bool
    r_reset_x: float
    r_reset_p: float | None
    buffer_on_current: float | None


def delay(state: LatchState, spec: ComparatorSpec) -> float:
    """The decision delay at the spec's overdrive, ``t₁ + t₂ + t₃ + t₄``.

    :param state: the sized StrongARM.
    :param spec: the comparator spec; its ``overdrive_v``, ``vdd`` and ``cl``.
    :returns: the delay in s.
    """
    half = state.i_peak / 2.0
    t1 = state.c_p * state.vth_stack / half if state.resets_internal else 0.0
    t2 = state.c_x * state.vth_top / half
    dv0 = (state.gm_pair / half) * state.vth_top * spec.overdrive_v
    tau = state.c_x / state.gm_latch
    t3 = tau * math.log(max((spec.vdd / 2.0) / dv0, 1.0))
    t4 = (spec.cl * (spec.vdd / 2.0) / state.buffer_on_current
          if state.buffer_on_current else 0.0)
    return t1 + t2 + t3 + t4


def energy(state: LatchState, spec: ComparatorSpec) -> float:
    """The energy one decision draws from ``vdd``: what the reset puts back.

    The losing side's ``X`` falls the whole way, costing ``C·vdd²`` to
    recharge; the winning side's ``Y`` only dips by about a threshold before
    regeneration pulls it back, costing ``C·vdd·Vth``.  With the internal-node
    reset ``P``/``Q`` do the same; without it the losing ``P`` is recharged
    only through the stacked device, a threshold short of ``vdd``.  A buffer
    swings ``cl`` once per decision.

    :param state: the sized StrongARM.
    :param spec: the comparator spec; its ``vdd`` and ``cl``.
    :returns: the energy in J.
    """
    vdd = spec.vdd
    outputs = state.c_x * vdd * (vdd + state.vth_top)
    if state.resets_internal:
        internal = state.c_p * vdd * (vdd + state.vth_stack)
    else:
        internal = state.c_p * vdd * (vdd - state.vth_stack)
    buffer = spec.cl * vdd ** 2 if state.buffer_on_current else 0.0
    return outputs + internal + buffer


def reset_time(state: LatchState, spec: ComparatorSpec) -> float:
    """The reset time: the slowest reset node to come within 10 % of its rail.

    The latch outputs, and the internal nodes on the four-switch reset, charge
    through their switches: ``R·C·ln 10``.  Behind a buffer the outputs are
    the buffer's: they turn once the latch passes the buffer's threshold
    (``R·C·ln 2``), then swing 90 % of the supply on the buffer's on-current.

    :param state: the sized StrongARM.
    :param spec: the comparator spec; its ``vdd`` and ``cl``.
    :returns: the reset time in s.
    """
    tau_x = state.r_reset_x * state.c_x
    if state.buffer_on_current:
        outputs = tau_x * math.log(2.0) + spec.cl * 0.9 * spec.vdd / state.buffer_on_current
    else:
        outputs = tau_x * SETTLE_TO_10_PERCENT
    internal = (state.r_reset_p * state.c_p * SETTLE_TO_10_PERCENT
                if state.r_reset_p is not None else 0.0)
    return max(outputs, internal)
