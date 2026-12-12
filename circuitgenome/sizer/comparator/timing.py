"""How fast a sized StrongARM decides and resets, what a decision costs, and
how far device mismatch and thermal noise move the input it flips at.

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
Solid-State Circuits Magazine, 2015).  The same ``A_v`` sets the offset
(:func:`offset_sigma`): the input pair's threshold mismatch is at the input
as it is, and the latch's is divided by ``A_v``.  It sets the noise too
(:func:`noise_sigma`): steps 1 and 2 integrate the input pair's noise current
on the same nodes as the signal.
:doc:`/theory/comparator_sizing` explains each step and what the models leave
out.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .models import ComparatorSpec

#: ``ln 10``: the time constants a node takes to come within 10 % of the rail
#: it is reset to.
SETTLE_TO_10_PERCENT = math.log(10.0)

#: ``kT`` in J at 300.15 K, ngspice's default temperature (27 °C).
THERMAL_ENERGY_J = 1.380649e-23 * 300.15
#: A MOSFET channel's thermal noise is a current of spectral density
#: ``4kT·γ·gm``; ``γ`` is 2/3 for a long channel in saturation, and close to
#: that in weak inversion.
NOISE_GAMMA = 2.0 / 3.0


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
    :param sigma_pair: the standard deviation of the threshold difference
        between the two input devices, in V.
    :param sigma_stack: the same between the latch's two stacked devices.
    :param sigma_top: the same between the latch's two top devices.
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
    sigma_pair: float
    sigma_stack: float
    sigma_top: float


def integration_gain(state: LatchState) -> float:
    """``A_v``: how much the input pair has amplified the input onto
    ``X − Y`` when regeneration starts, ``(gm₁/(I/2))·Vth,top``.

    :param state: the sized StrongARM.
    :returns: the gain in V/V.
    """
    return state.gm_pair / (state.i_peak / 2.0) * state.vth_top


def delay(state: LatchState, spec: ComparatorSpec) -> float:
    """The decision delay at the spec's overdrive, ``t₁ + t₂ + t₃ + t₄``.

    :param state: the sized StrongARM.
    :param spec: the comparator spec; its ``overdrive_v``, ``vdd`` and ``cl``.
    :returns: the delay in s.
    """
    dv0 = integration_gain(state) * spec.overdrive_v
    tau = state.c_x / state.gm_latch
    t3 = tau * math.log(max((spec.vdd / 2.0) / dv0, 1.0))
    t4 = (spec.cl * (spec.vdd / 2.0) / state.buffer_on_current
          if state.buffer_on_current else 0.0)
    return integration_time(state) + t3 + t4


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


def latch_offset_sigma(state: LatchState) -> float:
    """The latch's part of the input-referred offset: its two device pairs'
    threshold mismatches, divided by the gain in front of them.

    :param state: the sized StrongARM.
    :returns: the standard deviation in V.
    """
    return math.hypot(state.sigma_stack, state.sigma_top) / integration_gain(state)


def offset_sigma(state: LatchState) -> float:
    """The input-referred offset over device mismatch, as one standard
    deviation.

    The input pair's threshold mismatch shifts the input the decision flips
    at by the same amount.  The latch's mismatches act on ``X − Y`` once the
    pair has amplified the input by ``A_v`` (:func:`integration_gain`), so
    they count ``1/A_v`` as much (:func:`latch_offset_sigma`).  The three are
    independent, so their variances add.

    :param state: the sized StrongARM.
    :returns: the standard deviation of the offset in V.
    """
    return math.hypot(state.sigma_pair, latch_offset_sigma(state))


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
