"""How fast a sized current-starved ring oscillates, and what it draws.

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

:doc:`/theory/vco_sizing` explains the models and what they leave out.
"""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from .models import VcoSpec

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
    """
    node_caps: tuple[float, ...]
    i_fall: float
    i_rise: float
    i_bias: float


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
