"""What a decision of a sized double-tail comparator costs, how fast it
resets, and how far thermal noise moves the input it flips at.

A double-tail comparator (Schinkel et al., "A Double-Tail Latch-Type Voltage
Sense Amplifier with 18ps Setup+Hold Time", ISSCC 2007) splits the StrongARM's
one stack into two stages, each with a clocked tail of its own.  The models
picture one decision of an NMOS-input one as a sequence (a PMOS-input one is
its mirror image, with the rails swapped).  ``P``/``Q`` are the input pair's
drains, ``X``/``Y`` the latch outputs.  After a reset ``P``/``Q`` sit at
``vdd``.  They turn the latch stage's two input devices fully on, and those
hold ``X``/``Y`` at ground.  The clock then turns both tails on:

1. **P/Q fall**, each on half the preamp's tail current ``I₁``, until they
   reach the gate level ``V_let`` at which a latch-stage input device passes
   only its half of the latch's tail current ``I₂`` and lets its output go:
   ``t₁ = C_P·(vdd − V_let) / (I₁/2)``.  Meanwhile the input pair has put
   ``A₁ = (gm₁/(I₁/2))·(vdd − V_let)`` times the input onto ``P − Q``
   (:func:`preamp_gain`).
2. **X/Y rise** on ``I₂/2`` each until they are one threshold above ground
   and the latch's ground-side devices turn on.  The two input devices let
   go at slightly different moments, which puts
   ``A₂ = (gm_in/(I₂/2))·Vth`` times ``P − Q`` onto ``X − Y``
   (:func:`latch_stage_gain`).
3. **Regeneration** then amplifies that difference exponentially until the
   outputs are ``vdd/2`` apart, and an **output buffer**, when there is one,
   swings its load.

(After Babayan-Mashhadi and Lotfi, "Analysis and Design of a Low-Voltage
Low-Power Double-Tail Comparator", IEEE TVLSI, 2014.)  ``I₁`` and ``I₂`` are
the currents the two tail switches really pass, read from the decision itself
(:meth:`~.decision.Decision.peak_current`), and so are the delay and the
offset (:mod:`.decision`): the sequence is too coarse for them.  It is what
the energy, the reset time and the noise read.
:doc:`/theory/comparator_sizing` explains each step and what the models leave
out.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from .decision import Decision
from .models import ComparatorSpec
from .timing import SETTLE_TO_10_PERCENT, integration_noise_sigma


@dataclass(frozen=True)
class DoubleTailState:
    """What the models read of a sized double-tail comparator.

    :param i_preamp: the most the preamp's tail switch passes while deciding,
        ``I₁``, in A.
    :param i_latch: the most the latch stage's tail switch passes, ``I₂``,
        in A.
    :param c_p: the capacitance on each of the input pair's drains (``P``,
        ``Q``) in F.
    :param c_x: the capacitance on each latch output (``X``, ``Y``) in F,
        its load included.
    :param gm_pair: the input device's effective transconductance at
        ``I₁/2``, in A/V, degeneration included.
    :param gm_input: the transconductance of a latch-stage input device at
        ``I₂/2``, in A/V.
    :param gm_source: the transconductance of a cross-coupled device on the
        latch stage's tail, the one that feeds an output, at ``I₂/2``, in A/V.
    :param v_let: the gate-source voltage at which a latch-stage input device
        passes ``I₂/2``, in V, as a magnitude.
    :param vth_latch: the threshold of the latch's cross-coupled device on
        the side the outputs reset to, in V.
    :param r_precharge: the on-resistance of a precharge switch in Ω.
    :param r_input: the on-resistance of a latch-stage input device with its
        gate a full supply from its source, in Ω.
    :param buffer_on_current: the output buffer's on-current in A, the same
        for both edges, or ``None`` without a buffer.
    :param decision: the sized comparator's decision, followed through the
        clock's edge: the delay and the offset are read from it.
    """
    i_preamp: float
    i_latch: float
    c_p: float
    c_x: float
    gm_pair: float
    gm_input: float
    gm_source: float
    v_let: float
    vth_latch: float
    r_precharge: float
    r_input: float
    buffer_on_current: float | None
    decision: Decision | None = None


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
