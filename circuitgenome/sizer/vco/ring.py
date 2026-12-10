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

:doc:`/theory/vco_sizing` explains the models and what they leave out.
"""
from __future__ import annotations

from dataclasses import dataclass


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
