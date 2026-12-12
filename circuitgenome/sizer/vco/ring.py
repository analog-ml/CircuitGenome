"""How fast a sized current-starved ring oscillates, and what it draws: the
closed form the sizing rules work from, and the readings of a tuning curve
and of the jitter.

The closed form is a first estimate.  It reads a current-starved ring's
frequency about half as high again as ngspice does, because it has each
stage switch on one constant current; the sizer sizes the devices from it,
and then reads the frequency and the power from the ring followed step by
step (:mod:`.oscillation`).

A ring of ``N`` inverters oscillates because each stage flips the next and
the last flips the first.  Each ring node ``k`` swings rail to rail, and a
stage is taken to switch once its output has moved half the supply: its
capacitance ``C_k`` charges through ``vdd/2`` at the pull-up current and
discharges through it at the pull-down current.  One period holds one rising
and one falling edge on every node, so

    ``T = Σ_k C_k·(vdd/2)·(1/I_fall + 1/I_rise)``,  ``f = 1/T``.

In a ring starved on both rails both currents are the starving devices'.  In
a ring starved on the NMOS side only, the pull-up is the inverter's own PMOS.

Each period charges every ring node and the load once from ``vdd``, and the
bias branch draws its current throughout:

    ``P = f·vdd²·(Σ_k C_k + cl) + vdd·I_bias``.

The **tuning curve** is the frequency against the control voltage.  It is
read at :data:`TUNING_POINTS` control voltages, evenly spaced over the range
(:func:`tuning_grid`), and :func:`tuning_gain` reduces it to two numbers: the
tuning gain ``K_VCO``, its steepest slope between neighbouring points, and
the linearity, its shallowest slope over its steepest.  The **supply
sensitivity** is how far the frequency at ``vctrl_max`` moves per volt of
supply, between a supply :data:`SUPPLY_STEP` below ``vdd`` and one as far
above (:func:`supply_sensitivity`).  The sizer's predictions and the bench's
measurements go through the same three functions.

**Jitter.**  Thermal noise makes every edge arrive a little early or late.
An edge on node ``k`` ends when the node has moved ``vdd/2`` at the slope
``I/C_k``, so a voltage error ``σ_v`` on the node there is a timing error
``σ_v·C_k/I``.  Two things put noise on the node (:func:`edge_jitter_variance`):
the rail it starts from leaves ``kT/C_k``, and the device setting the current
adds a noise current of density ``4kT·g_n``, integrated for the edge's
``C_k·(vdd/2)/I``.  Its noise conductance is ``g_n = γ·gm + gds``
(:func:`~circuitgenome.sizer.devices.thermal_noise.channel_noise_density`).
Together

    ``σ_t² = (kT·C_k / I²)·(1 + (g_n/I)·vdd)``.

The edges are independent, and one period holds a rising and a falling one
on every node, so the **period jitter** is the root of their sum
(:func:`period_jitter`).  White noise on every period makes the phase wander
as a random walk, which reads as **phase noise** falling 20 dB per decade of
offset ``Δf`` from the carrier (:func:`phase_noise`):

    ``L(Δf) = σ_T²·f³ / Δf²``.

:doc:`/theory/vco_sizing` explains the models and what they leave out.
"""
from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from ..devices.thermal_noise import THERMAL_ENERGY_J
from .models import VcoSpec
from .oscillation import Oscillation

#: How many control voltages the tuning curve is read at, both ends included.
TUNING_POINTS = 9
#: How far either side of ``vdd`` the supply sensitivity is read, as a
#: fraction of ``vdd``.
SUPPLY_STEP = 0.05


@dataclass(frozen=True)
class RingState:
    """What the frequency and power models read of a sized ring at one
    control voltage.

    :param node_caps: the capacitance on each ring node in F, the output
        inverter's input included on the node it buffers.
    :param i_fall: the pull-down current in A.
    :param i_rise: the pull-up current in A.
    :param i_bias: the bias branch's current in A (0 without one).
    :param noise_g_fall: the noise conductance ``γ·gm + gds``, in A/V, of the
        device that sets the pull-down current.
    :param noise_g_rise: the same for the pull-up current.
    :param followed: what the ring does there when it is followed step by
        step (:mod:`.oscillation`); ``None`` when it has not been.
    """
    node_caps: tuple[float, ...]
    i_fall: float
    i_rise: float
    i_bias: float
    noise_g_fall: float
    noise_g_rise: float
    followed: Oscillation | None = None


def frequency(state: RingState, vdd: float) -> float:
    """The oscillation frequency, ``1 / Σ_k C_k·(vdd/2)·(1/I_fall + 1/I_rise)``.

    :param state: the sized ring at one control voltage.
    :param vdd: the supply in V.
    :returns: the frequency in Hz.
    """
    return 1.0 / (sum(state.node_caps) * (vdd / 2.0)
                  * (1.0 / state.i_fall + 1.0 / state.i_rise))


def power(state: RingState, vdd: float, cl: float) -> float:
    """The power drawn from ``vdd``: every ring node and the load charged once
    per period, and the bias branch's current.

    :param state: the sized ring at one control voltage.
    :param vdd: the supply in V.
    :param cl: the load on the output in F.
    :returns: the power in W.
    """
    return frequency(state, vdd) * vdd ** 2 * (sum(state.node_caps) + cl) \
        + vdd * state.i_bias


def tuning_grid(spec: VcoSpec) -> list[float]:
    """The control voltages the tuning curve is read at.

    :param spec: the VCO spec.
    :returns: :data:`TUNING_POINTS` voltages in V, evenly spaced from
        ``vctrl_min`` to ``vctrl_max``.
    """
    span = spec.vctrl_max - spec.vctrl_min
    return [spec.vctrl_min + span * k / (TUNING_POINTS - 1) for k in range(TUNING_POINTS)]


def tuning_gain(vctrl: Sequence[float], frequencies: Sequence[float]) -> tuple[float, float]:
    """The tuning gain and the linearity of a tuning curve.

    :param vctrl: the control voltages in V, increasing.
    :param frequencies: the frequency at each, in Hz.
    :returns: ``(K_VCO, linearity)``: the steepest slope between neighbouring
        points in Hz/V, and the shallowest slope over the steepest, so 1 is a
        straight line.
    """
    slopes = [(f1 - f0) / (v1 - v0)
              for v0, v1, f0, f1 in zip(vctrl, vctrl[1:], frequencies, frequencies[1:])]
    return max(slopes), min(slopes) / max(slopes)


def supply_sensitivity(f_below: float, f_above: float, vdd: float) -> float:
    """How far the frequency moves per volt of supply.

    :param f_below: the frequency in Hz at ``vdd·(1 − SUPPLY_STEP)``.
    :param f_above: the frequency in Hz at ``vdd·(1 + SUPPLY_STEP)``.
    :param vdd: the nominal supply in V.
    :returns: ``|Δf / Δvdd|`` in Hz/V.
    """
    return abs(f_above - f_below) / (2.0 * SUPPLY_STEP * vdd)


def edge_jitter_variance(cap: float, current: float, noise_g: float, vdd: float) -> float:
    """The variance of the instant one edge ends at,
    ``(kT·C / I²)·(1 + (g_n/I)·vdd)``.

    :param cap: the capacitance on the node in F.
    :param current: the current that moves it, in A.
    :param noise_g: the noise conductance ``γ·gm + gds`` of the device
        setting that current, in A/V.
    :param vdd: the supply in V; the edge ends after half of it.
    :returns: the variance in s².
    """
    return THERMAL_ENERGY_J * cap / current ** 2 * (1.0 + (noise_g / current) * vdd)


def period_jitter(state: RingState, vdd: float) -> float:
    """The period jitter from thermal noise, as one standard deviation: the
    root of the sum of :func:`edge_jitter_variance` over every node's falling
    and rising edge.

    :param state: the sized ring at one control voltage.
    :param vdd: the supply in V.
    :returns: the jitter in s.
    """
    return math.sqrt(sum(
        edge_jitter_variance(cap, state.i_fall, state.noise_g_fall, vdd)
        + edge_jitter_variance(cap, state.i_rise, state.noise_g_rise, vdd)
        for cap in state.node_caps))


def phase_noise(jitter_s: float, frequency_hz: float, offset_hz: float) -> float:
    """The phase noise a white period jitter makes at an offset from the
    carrier, ``σ_T²·f³ / Δf²``.

    :param jitter_s: the period jitter in s, one standard deviation.
    :param frequency_hz: the oscillation frequency in Hz.
    :param offset_hz: the offset from the carrier in Hz.
    :returns: the phase noise in dBc/Hz.
    """
    return 10.0 * math.log10(jitter_s ** 2 * frequency_hz ** 3 / offset_hz ** 2)
