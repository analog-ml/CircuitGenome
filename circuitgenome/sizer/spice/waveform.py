"""Time-domain stimuli and waveform readers, for any circuit type.

A transient bench drives its circuit with :func:`pulse_source` (a clock, an
input step, an oscillator's start-up kick) and reads the table
:func:`~.ngspice.run` returns: :func:`crossings` finds when a waveform passes a
level (delays, reset times, periods), :func:`window_average` averages one
over a stretch of time (supply current, so energy and power), and
:func:`settled_at` finds when one has come to stay near its target.  Readers
only one
circuit type needs stay in that type's benches.
"""
from __future__ import annotations

import numpy as np

#: The ``direction`` values :func:`crossings` accepts.
DIRECTIONS = ("rising", "falling", "both")


def pulse_source(name: str, node: str, v_low: float, v_high: float,
                 period: float, rise: float, delay: float = 0.0) -> str:
    """The netlist line of a periodic pulse with a 50 % duty cycle.

    The pulse starts at ``v_low``, rises after ``delay``, and spends half of
    each period above the midpoint of ``v_low`` and ``v_high``: rise and fall
    take ``rise`` each, and the flat top is ``period / 2 − rise``.

    :param name: the source's element name, e.g. ``"Vclk"``.
    :param node: the driven net; the source returns to ground.
    :param v_low: the low level in V.
    :param v_high: the high level in V.
    :param period: the period in s.
    :param rise: the rise time, and the fall time, in s.
    :param delay: the time of the first rising edge's start, in s.
    :returns: the ``PULSE`` source line.
    :raises ValueError: when the edges do not fit in half a period.
    """
    width = period / 2 - rise
    if width < 0:
        raise ValueError(f"a {rise:g} s edge does not fit in half of a {period:g} s period")
    return (f"{name} {node} 0 PULSE({v_low:g} {v_high:g} {delay:g} {rise:g} "
            f"{rise:g} {width:g} {period:g})")


def crossings(t: np.ndarray, v: np.ndarray, level: float,
              direction: str = "both") -> np.ndarray:
    """The times a waveform crosses a level, interpolated between samples.

    A sample at exactly ``level`` counts as above it, so a waveform that only
    touches the level from below crosses it up and back down at that sample.

    :param t: the sample times, increasing.
    :param v: the waveform at those times.
    :param level: the level to cross.
    :param direction: ``"rising"``, ``"falling"`` or ``"both"``.
    :returns: the crossing times in order; empty when there are none.
    :raises ValueError: for an unknown ``direction``.
    """
    if direction not in DIRECTIONS:
        raise ValueError(f"direction must be one of {DIRECTIONS}, not {direction!r}")
    t, v = np.asarray(t, dtype=float), np.asarray(v, dtype=float)
    above = v >= level
    i = np.flatnonzero(above[:-1] != above[1:])
    if direction != "both":
        i = i[above[i + 1] == (direction == "rising")]
    return t[i] + (level - v[i]) * (t[i + 1] - t[i]) / (v[i + 1] - v[i])


def window_average(t: np.ndarray, y: np.ndarray, t_start: float, t_end: float) -> float:
    """The average of a waveform over a window, by the trapezoidal rule.

    The waveform is linearly interpolated at the window's edges, so a window
    may start and end between samples.

    :param t: the sample times, increasing.
    :param y: the waveform at those times.
    :param t_start: the window's start in s.
    :param t_end: the window's end in s.
    :returns: the time average of ``y`` over ``[t_start, t_end]``.
    :raises ValueError: when the window is empty or reaches outside ``t``.
    """
    t, y = np.asarray(t, dtype=float), np.asarray(y, dtype=float)
    if not t[0] <= t_start < t_end <= t[-1]:
        raise ValueError(f"window [{t_start:g}, {t_end:g}] s is empty or outside "
                         f"the waveform's [{t[0]:g}, {t[-1]:g}] s")
    inside = (t > t_start) & (t < t_end)
    ts = np.concatenate(([t_start], t[inside], [t_end]))
    ys = np.concatenate(([np.interp(t_start, t, y)], y[inside], [np.interp(t_end, t, y)]))
    return float(np.sum((ys[1:] + ys[:-1]) * np.diff(ts)) / 2 / (t_end - t_start))


def settled_at(t: np.ndarray, v: np.ndarray, target: float, tolerance: float) -> float | None:
    """The instant after which a waveform stays within a tolerance of its
    target.

    A waveform that rings may enter the band and leave it again; only its
    last entry counts.  That entry is interpolated between the last sample
    outside the band and the one after it.

    :param t: the sample times, increasing.
    :param v: the waveform at those times.
    :param target: the level it settles to.
    :param tolerance: how far from ``target`` still counts as settled.
    :returns: the time it enters the band for the last time; ``t[0]`` when it
        is inside from the start; ``None`` when it ends outside.
    """
    t, v = np.asarray(t, dtype=float), np.asarray(v, dtype=float)
    away = np.abs(v - target)
    outside = np.flatnonzero(away > tolerance)
    if outside.size == 0:
        return float(t[0])
    last = int(outside[-1])
    if last == len(t) - 1:
        return None
    return float(t[last] + (away[last] - tolerance) * (t[last + 1] - t[last])
                 / (away[last] - away[last + 1]))

