"""What a decision of a sized StrongARM costs, how fast it resets, and how
far thermal noise moves the input it flips at.

The models picture one decision of an NMOS-input StrongARM as a sequence (a
PMOS-input one is its mirror image, with the rails swapped).  ``P``/``Q`` are
the input pair's drains, ``X``/``Y`` the latch outputs.  After a full reset
every node sits at ``vdd``; the clock then turns the tail switch on, and the
tail current ``I`` splits between the two input devices, ``I/2`` each:

1. **P/Q fall** until ``P`` is one threshold of the latch's stacked device
   below ``vdd`` and that device turns on: ``t₁ = C_P·Vth,stack / (I/2)``.
   Without the internal-node reset ``P``/``Q`` start low and ``t₁ = 0``.
2. **X/Y fall** until ``X`` is one threshold of the latch's top device below
   ``vdd`` and the cross-coupled pair is complete:
   ``t₂ = C_X·Vth,top / (I/2)``.
3. **Regeneration** then amplifies the difference between ``X`` and ``Y``
   exponentially until the outputs are ``vdd/2`` apart, and an **output
   buffer**, when there is one, swings its load.

(Razavi, "The StrongARM Latch", IEEE Solid-State Circuits Magazine, 2015.)
``I`` is the current the tail switch really passes, read from the decision
itself (:meth:`~.decision.Decision.peak_current`), and so are the delay and
the offset (:mod:`.decision`): the sequence is too coarse for them.  It is
what the rest reads.  Steps 1 and 2 integrate the input pair's noise current
on the same nodes as the signal, which sets the noise (:func:`noise_sigma`).
The nodes' swings set the energy (:func:`energy`), and the reset switches'
resistances the reset time (:func:`reset_time`).
:doc:`/theory/comparator_sizing` explains each step and what the models leave
out.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from ..devices.thermal_noise import NOISE_GAMMA, THERMAL_ENERGY_J
from .decision import Decision
from .models import ComparatorSpec

#: ``ln 10``: the time constants a node takes to come within 10 % of the rail
#: it is reset to.
SETTLE_TO_10_PERCENT = math.log(10.0)


@dataclass(frozen=True)
class LatchState:
    """What the models read of a sized StrongARM.

    :param i_peak: the most the tail switch passes while deciding, in A.
    :param c_p: the capacitance on each internal node (``P``, ``Q``) in F.
    :param c_x: the capacitance on each latch output (``X``, ``Y``) in F,
        its load included.
    :param gm_pair: the input device's effective transconductance at
        ``i_peak/2``, in A/V, degeneration included.
    :param vth_stack: the threshold of the latch's stacked device in V (the
        input pair's type).
    :param vth_top: the threshold of the latch's top device in V.
    :param resets_internal: whether the reset switches also reset ``P``/``Q``.
    :param r_reset_x: the on-resistance of an output reset switch in Ω.
    :param r_reset_p: the on-resistance of an internal-node reset switch in Ω,
        or ``None`` without the internal-node reset.
    :param buffer_on_current: the output buffer's on-current in A, the same
        for both edges, or ``None`` without a buffer.
    :param decision: the sized comparator's decision, followed through the
        clock's edge: the delay and the offset are read from it.
    """
    i_peak: float
    c_p: float
    c_x: float
    gm_pair: float
    vth_stack: float
    vth_top: float
    resets_internal: bool
    r_reset_x: float
    r_reset_p: float | None
    buffer_on_current: float | None
    decision: Decision | None = None


def energy(state: LatchState, spec: ComparatorSpec) -> float:
    """The energy one decision draws from ``vdd``: what the reset puts back.

    The losing side's ``X`` falls the whole way, costing ``C·vdd²`` to
    recharge; the winning side's ``Y`` only dips by about a threshold before
    regeneration pulls it back, costing ``C·vdd·Vth``.  ``P`` and ``Q`` both
    fall to the far rail, whichever side wins: the input devices stay on and
    drain them through the tail.  With the internal-node reset each is
    recharged to ``vdd``; without it only through the stacked device, a
    threshold short of ``vdd``.  A buffer swings ``cl`` once per decision.

    :param state: the sized StrongARM.
    :param spec: the comparator spec; its ``vdd`` and ``cl``.
    :returns: the energy in J.
    """
    vdd = spec.vdd
    outputs = state.c_x * vdd * (vdd + state.vth_top)
    recharged_to = vdd if state.resets_internal else vdd - state.vth_stack
    internal = 2.0 * state.c_p * vdd * recharged_to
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


def integration_time(state: LatchState) -> float:
    """How long the input pair's current discharges the nodes before
    regeneration takes over: steps 1 and 2, ``t₁ + t₂``.

    :param state: the sized StrongARM.
    :returns: the time in s.
    """
    half = state.i_peak / 2.0
    t1 = state.c_p * state.vth_stack / half if state.resets_internal else 0.0
    return t1 + state.c_x * state.vth_top / half


def integration_noise_sigma(charge_per_volt: float, capacitance: float,
                            noisy_gm_ratio: float = 1.0) -> float:
    """The input-referred noise of a stage that integrates its input onto a
    pair of nodes, as one standard deviation.

    Over the integration time ``t`` an input ``ΔV`` puts a charge difference
    ``Q_v·ΔV`` on the two nodes, with ``Q_v = gm·t`` the signal's charge per
    volt.  Noise puts charge there too:

    - a device carrying the integrated current adds a white current of
      density ``4kT·γ·gm``, which over ``t`` leaves a charge variance of
      ``2kT·γ·gm·t`` on its node, and twice that between the two nodes;
    - the reset leaves ``kT·C`` of charge variance on each node, ``2kT·C``
      between the two.

    Dividing by ``Q_v``:
    ``σ² = 4kT·γ·(Σgm/gm_in)/Q_v + 2kT·C/Q_v²``.

    :param charge_per_volt: ``Q_v`` in C/V: the input device's
        transconductance times the integration time.
    :param capacitance: the capacitance ``C`` on each node the reset leaves
        its noise on, in F.
    :param noisy_gm_ratio: ``Σgm/gm_in``: the transconductances of one side's
        devices that carry the integrated current, over the input device's.
    :returns: the standard deviation in V.
    """
    integrated = 4.0 * THERMAL_ENERGY_J * NOISE_GAMMA * noisy_gm_ratio / charge_per_volt
    sampled = 2.0 * THERMAL_ENERGY_J * capacitance / charge_per_volt ** 2
    return math.sqrt(integrated + sampled)


def noise_sigma(state: LatchState) -> float:
    """The input-referred thermal noise, as one standard deviation.

    The input pair's current, and its noise with it, is integrated through
    steps 1 and 2 (:func:`integration_time`), and the reset leaves its noise
    on ``X``/``Y`` (:func:`integration_noise_sigma`).  The latch's stacked
    devices only pass the pair's current on, so their own noise counts
    little and is left out.

    :param state: the sized StrongARM.
    :returns: the standard deviation of the noise in V.
    """
    return integration_noise_sigma(state.gm_pair * integration_time(state), state.c_x)
