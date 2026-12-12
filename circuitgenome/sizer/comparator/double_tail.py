"""How fast a sized double-tail comparator decides and resets, what a decision
costs, and how far device mismatch moves the input it flips at.

A double-tail comparator (Schinkel et al., "A Double-Tail Latch-Type Voltage
Sense Amplifier with 18ps Setup+Hold Time", ISSCC 2007) splits the StrongARM's
one stack into two stages, each with a clocked tail of its own.  The models
follow one decision of an NMOS-input one (a PMOS-input one is its mirror
image, with the rails swapped).  ``P``/``Q`` are the input pair's drains,
``X``/``Y`` the latch outputs.  After a reset ``P``/``Q`` sit at ``vdd``.
They turn the latch stage's two input devices fully on, and those hold
``X``/``Y`` at ground.  The clock then turns both tails on:

1. **P/Q fall**, each on half the preamp's tail current ``I₁``, until they
   reach the gate level ``V_let`` at which a latch-stage input device passes
   only its half of the latch's tail current ``I₂`` and lets its output go:
   ``t₁ = C_P·(vdd − V_let) / (I₁/2)``.  Meanwhile the input pair has put
   ``A₁ = (gm₁/(I₁/2))·(vdd − V_let)`` times the input onto ``P − Q``
   (:func:`preamp_gain`).
2. **X/Y rise** on ``I₂/2`` each until they are one threshold above ground
   and the latch's ground-side devices turn on: ``t₂ = C_X·Vth / (I₂/2)``.
   The two input devices let go at slightly different moments, which puts
   ``A₂ = (gm_in/(I₂/2))·Vth`` times ``P − Q`` onto ``X − Y``
   (:func:`latch_stage_gain`).
3. **Regeneration** amplifies ``ΔV₀ = A₁·A₂·ΔV_in`` exponentially, with
   ``τ = C_X / gm_latch``, until ``|X − Y|`` reaches ``vdd/2``:
   ``t₃ = τ·ln((vdd/2) / ΔV₀)``.
4. **The output buffer**, when there is one, then swings its load through
   half the supply on its on-current: ``t₄ = cl·(vdd/2) / I_on``.

The delay is ``t₁ + t₂ + t₃ + t₄``, after the analysis of Babayan-Mashhadi
and Lotfi ("Analysis and Design of a Low-Voltage Low-Power Double-Tail
Comparator", IEEE TVLSI, 2014).  :doc:`/theory/comparator_sizing` explains
each step and what the models leave out.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .models import ComparatorSpec
from .timing import SETTLE_TO_10_PERCENT, integration_noise_sigma


@dataclass(frozen=True)
class DoubleTailState:
    """What the timing and energy models read of a sized double-tail
    comparator.

    :param i_preamp: the preamp's tail current while deciding, ``I₁``, in A.
    :param i_latch: the latch stage's tail current, ``I₂``, in A.
    :param c_p: the capacitance on each of the input pair's drains (``P``,
        ``Q``) in F.
    :param c_x: the capacitance on each latch output (``X``, ``Y``) in F,
        its load included.
    :param gm_pair: the input device's effective transconductance in A/V,
        degeneration included.
    :param gm_input: the transconductance of a latch-stage input device at
        ``I₂/2``, in A/V.
    :param gm_source: the transconductance of a cross-coupled device on the
        latch stage's tail, the one that feeds an output, at ``I₂/2``, in A/V.
    :param gm_latch: the latch's regeneration transconductance in A/V: the
        two cross-coupled devices of one side together.
    :param v_let: the gate-source voltage at which a latch-stage input device
        passes ``I₂/2``, in V, as a magnitude.
    :param vth_latch: the threshold of the latch's cross-coupled device on
        the side the outputs reset to, in V.
    :param r_precharge: the on-resistance of a precharge switch in Ω.
    :param r_input: the on-resistance of a latch-stage input device with its
        gate a full supply from its source, in Ω.
    :param buffer_on_current: the output buffer's on-current in A, the same
        for both edges, or ``None`` without a buffer.
    :param sigma_pair: the standard deviation of the threshold difference
        between the two input devices, in V.
    :param sigma_input: the same between the latch stage's two input devices.
    :param sigma_source: the same between the two cross-coupled devices on
        the latch stage's tail.
    :param sigma_rail: the same between the two cross-coupled devices on the
        rail the outputs reset to.
    """
    i_preamp: float
    i_latch: float
    c_p: float
    c_x: float
    gm_pair: float
    gm_input: float
    gm_source: float
    gm_latch: float
    v_let: float
    vth_latch: float
    r_precharge: float
    r_input: float
    buffer_on_current: float | None
    sigma_pair: float
    sigma_input: float
    sigma_source: float
    sigma_rail: float


def preamp_gain(state: DoubleTailState, spec: ComparatorSpec) -> float:
    """``A₁``: how much the input pair has amplified the input onto ``P − Q``
    when the latch stage's input devices let go,
    ``(gm₁/(I₁/2))·(vdd − V_let)``.

    :param state: the sized comparator.
    :param spec: the comparator spec; its ``vdd``.
    :returns: the gain in V/V.
    """
    return state.gm_pair / (state.i_preamp / 2.0) * (spec.vdd - state.v_let)


def latch_stage_gain(state: DoubleTailState) -> float:
    """``A₂``: how much the latch stage's input devices amplify ``P − Q`` onto
    ``X − Y`` before regeneration starts, ``(gm_in/(I₂/2))·Vth``.

    :param state: the sized comparator.
    :returns: the gain in V/V.
    """
    return state.gm_input / (state.i_latch / 2.0) * state.vth_latch


def delay(state: DoubleTailState, spec: ComparatorSpec) -> float:
    """The decision delay at the spec's overdrive, ``t₁ + t₂ + t₃ + t₄``.

    :param state: the sized comparator.
    :param spec: the comparator spec; its ``overdrive_v``, ``vdd`` and ``cl``.
    :returns: the delay in s.
    """
    t1 = state.c_p * (spec.vdd - state.v_let) / (state.i_preamp / 2.0)
    t2 = state.c_x * state.vth_latch / (state.i_latch / 2.0)
    dv0 = preamp_gain(state, spec) * latch_stage_gain(state) * spec.overdrive_v
    tau = state.c_x / state.gm_latch
    t3 = tau * math.log(max((spec.vdd / 2.0) / dv0, 1.0))
    t4 = (spec.cl * (spec.vdd / 2.0) / state.buffer_on_current
          if state.buffer_on_current else 0.0)
    return t1 + t2 + t3 + t4


def energy(state: DoubleTailState, spec: ComparatorSpec) -> float:
    """The energy one decision draws from ``vdd``.

    Both ``P`` and ``Q`` fall the whole way and are precharged again,
    ``C·vdd²`` each.  The winning output rises the whole way; the losing one
    rises by about a threshold before regeneration pulls it back.  While
    ``P``/``Q`` are still high the latch stage's input devices short its tail
    current to ground: ``I₂·vdd`` for the time ``t₁`` they take to let go.  A
    buffer swings ``cl`` once per decision.

    :param state: the sized comparator.
    :param spec: the comparator spec; its ``vdd`` and ``cl``.
    :returns: the energy in J.
    """
    vdd = spec.vdd
    t1 = state.c_p * (vdd - state.v_let) / (state.i_preamp / 2.0)
    preamp = 2.0 * state.c_p * vdd ** 2
    outputs = state.c_x * vdd * (vdd + state.vth_latch)
    shorted = state.i_latch * vdd * t1
    buffer = spec.cl * vdd ** 2 if state.buffer_on_current else 0.0
    return preamp + outputs + shorted + buffer


def reset_time(state: DoubleTailState, spec: ComparatorSpec) -> float:
    """The reset time: the slowest reset node to come within 10 % of its rail.

    ``P``/``Q`` charge through the precharge switches: ``R·C·ln 10``.  The
    outputs are reset by the latch stage's input devices, which turn on only
    once ``P``/``Q`` have risen to ``V_let``, ``R·C·ln(vdd/(vdd − V_let))``
    after the edge, and then discharge the output: ``R·C·ln 10``.  Behind a
    buffer the outputs are the buffer's: they turn once the latch passes the
    buffer's threshold (``R·C·ln 2``), then swing 90 % of the supply on the
    buffer's on-current.

    :param state: the sized comparator.
    :param spec: the comparator spec; its ``vdd`` and ``cl``.
    :returns: the reset time in s.
    """
    tau_p, tau_x = state.r_precharge * state.c_p, state.r_input * state.c_x
    turn_on = tau_p * math.log(spec.vdd / (spec.vdd - state.v_let))
    if state.buffer_on_current:
        outputs = (turn_on + tau_x * math.log(2.0)
                   + spec.cl * 0.9 * spec.vdd / state.buffer_on_current)
    else:
        outputs = turn_on + tau_x * SETTLE_TO_10_PERCENT
    return max(tau_p * SETTLE_TO_10_PERCENT, outputs)


def offset_sigma(state: DoubleTailState, spec: ComparatorSpec) -> float:
    """The input-referred offset over device mismatch, as one standard
    deviation.

    The input pair's threshold mismatch counts in full.  The latch stage's
    input devices act on ``P − Q``, after the preamp's gain ``A₁``.  So do
    the cross-coupled devices on the stage's tail: they feed the two outputs
    while those rise, so a threshold difference between them unbalances the
    outputs as a difference between the input devices would, in proportion
    to their transconductance.  The cross-coupled devices on the outputs'
    reset rail only turn on when regeneration starts, after ``A₁·A₂``.  The
    mismatches are independent, so their variances add.

    :param state: the sized comparator.
    :param spec: the comparator spec; its ``vdd``, for ``A₁``.
    :returns: the standard deviation of the offset in V.
    """
    a1 = preamp_gain(state, spec)
    source = state.sigma_source * state.gm_source / state.gm_input
    return math.sqrt(state.sigma_pair ** 2
                     + (state.sigma_input ** 2 + source ** 2) / a1 ** 2
                     + (state.sigma_rail / (a1 * latch_stage_gain(state))) ** 2)


def noise_sigma(state: DoubleTailState, spec: ComparatorSpec) -> float:
    """The input-referred thermal noise, as one standard deviation.

    Each stage integrates (:func:`~.timing.integration_noise_sigma`), and a
    stage of gain ``A`` onto nodes of capacitance ``C`` holds ``A·C`` of
    signal charge per volt: the preamp ``A₁·C_P`` on ``P``/``Q``, where only
    the input device carries the integrated current; the latch stage
    ``A₂·C_X`` on ``X``/``Y``, where an input device and a cross-coupled
    device on the tail do.  The latch stage's noise is behind the preamp, so
    it counts ``1/A₁`` as much.

    :param state: the sized comparator.
    :param spec: the comparator spec; its ``vdd``.
    :returns: the standard deviation of the noise in V.
    """
    a1 = preamp_gain(state, spec)
    preamp = integration_noise_sigma(a1 * state.c_p, state.c_p)
    latch_stage = integration_noise_sigma(latch_stage_gain(state) * state.c_x, state.c_x,
                                          1.0 + state.gm_source / state.gm_input)
    return math.hypot(preamp, latch_stage / a1)
