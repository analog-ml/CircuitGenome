"""A feedback loop's gain over frequency, read off its nodal equations.

The loop is given as the matrices of ``(G + s·C)·v = b`` that
:meth:`~.nodal.Network.matrices` builds, with ``b`` driving the loop's input
and ``out`` naming the node (or the ``(p, n)`` pair of nodes) where it is
read.  :func:`loop_gain` solves the gain at given frequencies,
:func:`gain_sweep` sweeps it over every decade where something happens,
:func:`zero_db_crossings` finds each 0 dB crossing and the phase margin
there, :func:`near_crossing_margins` the margins of a gain that climbs
back to just under 0 dB, and :func:`worst_phase_margin` the one margin a
loop reports.  Nothing here knows what circuit the loop belongs to.  :doc:`/theory/open_loop_model` explains the readings on an op-amp.

Units are SI: A/V, F; angular frequencies in rad/s.
"""
from __future__ import annotations

import math

import numpy as np

from .nodal import circuit_poles, has_rhp_pole


def loop_gain(G, C, b, out, w):
    """Loop gain ``A(jω)`` at each angular frequency in ``w``.

    :param G: the conductance matrix, in A/V.
    :param C: the capacitance matrix, in F.
    :param b: the stimulus vector that drives the loop's input.
    :param out: The output node, or a ``(p, n)`` pair read as ``v[p] − v[n]``.
    :param w: the angular frequencies in rad/s, as an array.
    :returns: Complex gains, signed so that ``A(0) > 0``.
    """
    def read(v):
        """The output read off solved node voltages.

        :param v: the node voltages in V, indexed by node on the last axis.
        :returns: the voltage at ``out``, or ``v[p] − v[n]`` for a pair.
        """
        return v[..., out[0]] - v[..., out[1]] if isinstance(out, tuple) else v[..., out]
    rhs = np.broadcast_to(b[:, None], (len(w), len(b), 1))
    v = np.linalg.solve(G + 1j * w[:, None, None] * C, rhs)[..., 0]
    return read(v) * np.sign(read(np.linalg.solve(G, b)))


def driven_response(G, C, b, b_c, out, w):
    """A network's output at each angular frequency in ``w``, for a drive
    that reaches it through conductances and through capacitors.

    Unlike :func:`loop_gain` it applies no sign: a drive through a capacitor
    gives no output at DC to take a sign from.

    :param G: the conductance matrix, in A/V.
    :param C: the capacitance matrix, in F.
    :param b: the part of the stimulus that comes in through conductances
        (:meth:`~.nodal.Network.matrices`).
    :param b_c: the part that comes in through capacitors, per unit of
        ``jω`` (:meth:`~.nodal.Network.capacitive_stimulus`).
    :param out: the output node.
    :param w: the angular frequencies in rad/s, as an array.
    :returns: the complex output at each frequency.
    """
    rhs = (b[None, :] + 1j * w[:, None] * b_c[None, :])[..., None]
    return np.linalg.solve(G + 1j * w[:, None, None] * C, rhs)[:, out, 0]


def gain_sweep(G, C, b, out, poles, w_t):
    """Loop gain on a 4000-point log sweep, from two decades below the
    lowest of the poles and ``w_t`` (the nominal crossover in rad/s) to two
    decades above the highest.

    :param G: the conductance matrix, in A/V.
    :param C: the capacitance matrix, in F.
    :param b: the stimulus vector that drives the loop's input.
    :param out: the output node, or a ``(p, n)`` pair (:func:`loop_gain`).
    :param poles: the loop's poles in rad/s
        (:func:`~.nodal.circuit_poles`).
    :param w_t: the nominal crossover in rad/s.
    :returns: ``(ω in rad/s, |A| in dB, ∠A in °)`` arrays; the phase is
        unwrapped.
    """
    corners = [abs(p) for p in poles if abs(p) > 0] + [w_t]
    w = np.logspace(math.log10(min(corners)) - 2, math.log10(max(corners)) + 2, 4000)
    a = loop_gain(G, C, b, out, w)
    return w, 20.0 * np.log10(np.abs(a)), np.degrees(np.unwrap(np.angle(a)))


def zero_db_crossings(G, C, b, out, sweep) -> list[tuple[float, float]]:
    """Every 0 dB crossing of the loop, in order of frequency.

    Each crossing is found between two points of ``sweep`` (what
    :func:`gain_sweep` returns) and refined by three false-position steps, so it
    does not depend on the sweep's grid.  The phase is read at the refined
    point.

    :param G: the conductance matrix, in A/V.
    :param C: the capacitance matrix, in F.
    :param b: the stimulus vector that drives the loop's input.
    :param out: the output node, or a ``(p, n)`` pair (:func:`loop_gain`).
    :param sweep: what :func:`gain_sweep` returns for the same loop.
    :returns: ``(ω in rad/s, phase margin in °)`` per crossing.
    """
    def gain(lw):
        """The loop gain at one frequency.

        :param lw: the base-10 logarithm of the angular frequency in rad/s.
        :returns: the complex gain there (:func:`loop_gain`).
        """
        return loop_gain(G, C, b, out, np.array([10.0 ** lw]))[0]

    w, mag_db, phase = sweep
    found = []
    for i in np.nonzero(np.diff(np.sign(mag_db)))[0]:
        x0, x1 = math.log10(w[i]), math.log10(w[i + 1])
        d0, d1 = mag_db[i], mag_db[i + 1]
        for _ in range(3):
            x = x0 + d0 / (d0 - d1) * (x1 - x0)
            d = 20.0 * math.log10(abs(gain(x)))
            if d == 0.0:
                break
            if (d > 0.0) == (d0 > 0.0):
                x0, d0 = x, d
            else:
                x1, d1 = x, d
        lw = x if d == 0.0 else x0 + d0 / (d0 - d1) * (x1 - x0)
        turn = np.angle(gain(lw) / gain(math.log10(w[i])), deg=True)
        found.append((10.0 ** lw, float(180.0 + phase[i] + turn)))
    return found


#: dB under 0 dB within which a gain that climbs back counts as reaching it.
#: Past the first crossing a lightly damped pole pair can lift the gain back
#: toward 0 dB; model and SPICE agree on that peak only to 0.07–0.45 dB, so a
#: peak at −0.3 dB in the model can be a real second crossing (#274).
NEAR_CROSSING_DB = 0.5


def near_crossing_margins(sweep, first_crossing) -> list[float]:
    """Phase margin in ° at every sweep point of a near-crossing: a stretch
    where the gain, after dropping more than ``NEAR_CROSSING_DB`` under 0 dB
    past the first crossing, climbs back within it.

    :param sweep: What :func:`gain_sweep` returns.
    :param first_crossing: The first 0 dB crossing in rad/s.
    :returns: the margin at each such sweep point, in order of frequency;
        empty when the gain never climbs back.
    """
    w, mag_db, phase = sweep
    past = w > first_crossing
    dipped = np.cumsum(past & (mag_db < -NEAR_CROSSING_DB)) > 0
    near = dipped & (mag_db >= -NEAR_CROSSING_DB) & (mag_db < 0.0)
    return [float(180.0 + p) for p in phase[near]]


def worst_phase_margin(G, C, b, out, dc_gain: float) -> tuple[float | None, float | None]:
    """A loop's phase margin and crossover.

    :param G: the conductance matrix, in A/V.
    :param C: the capacitance matrix, in F.
    :param b: the stimulus vector that drives the loop's opened input.
    :param out: the node the loop's return is read at (:func:`loop_gain`).
    :param dc_gain: the loop's DC gain, which places the sweep's nominal
        crossover at ``dc_gain`` times the slowest pole.
    :returns: ``(phase margin in °, crossover in Hz)``: the worst margin over
        every 0 dB crossing and the first crossing; ``0.0`` for the margin
        with a right-half-plane pole; ``None`` for both when the gain never
        reaches 0 dB.
    """
    poles = circuit_poles(G, C)
    slowest = min((abs(p) for p in poles if abs(p) > 0), default=1.0)
    sweep = gain_sweep(G, C, b, out, poles, dc_gain * slowest)
    crossings = zero_db_crossings(G, C, b, out, sweep)
    if not crossings:
        return (0.0 if has_rhp_pole(poles) else None), None
    margin = 0.0 if has_rhp_pole(poles) else min(pm for _w, pm in crossings)
    return margin, crossings[0][0] / (2.0 * math.pi)
