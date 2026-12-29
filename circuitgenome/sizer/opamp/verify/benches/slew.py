"""The slew-rate bench: the steepest part of the output's answer to a large
step.

Single-ended circuits are measured as a unity buffer, fully-differential ones
in the gain −1 rig (:func:`~.rig._fd_inverting_fb`).  A pulse whose output does
not follow it, or is still oscillating at the end of a half, gives no slew
rate.
"""
from __future__ import annotations

import numpy as np

from ....spice.ngspice import run
from ..rig import Bench, _deck, _fb_netmap, _fd_inverting_fb, _pols

_SR_SPAN = 0.2   # fraction of the total edge swing the slew window spans
_SR_RANGE = (0.1, 0.9)   # the part of the swing a slew window must lie within


def _edge_slew(t, vo, vdd) -> float | None:
    """Peak slew rate of one output transition (V/s): the steepest secant
    across any window spanning ``_SR_SPAN`` of the total swing, inside the
    usual 10 %–90 % measurement range (``_SR_RANGE``).

    Slew rate is the *current-limited* rate the output can move — the fast,
    roughly constant ramp early in a large step. The previous 20%-80% average
    measured that only when the edge had fully settled inside the window; on an
    edge whose transient ends on a slow pole-zero-doublet *settling* tail the
    80% mark lands in the tail and the "slew" collapsed to the settling speed
    (e.g. 0.7 V/µs measured vs the current-limited ibias/Cc plateau — issue #65).

    A fixed-voltage-span secant reads the plateau instead: for each start sample
    it takes the first later sample that has moved ``_SR_SPAN`` of the swing in
    the edge's direction (via the running extreme, so end-ringing can't cut a
    window short), and keeps the steepest such secant. The span is wide enough
    to skip the sub-sample feedback-cap feedthrough spike, short enough not to
    average in the settling tail.

    Slewing is the current-limited middle of the edge, so a window must start
    no earlier than the first sample past 10 % of the swing and end by the
    first one past 90 %.  Both ends of an edge can outrun its ramp: the step
    couples straight through the Miller caps into the output at the start
    (three-stage edges read ~8 % high off that jump), and near the target the
    input stage leaves saturation and the loop pulls the output in -- as do
    the overshoot and ringing past it (a two-stage edge ramping at ~6 V/µs
    read 10 V/µs off its undershoot).

    :param t: the time in s of each sample of one pulse half.
    :param vo: the output in V at each of those samples.
    :param vdd: the supply voltage in V.
    :returns: the slew rate in V/s; ``None`` for fewer than four samples, an
        edge that moves less than 5 % of the supply, or one with no window
        inside the measurement range.
    """
    if len(t) < 4:
        return None
    swing = vo[-1] - vo[0]
    if abs(swing) < 0.05 * vdd:
        return None
    span = _SR_SPAN * abs(swing)
    # First sample that is `span` past each start, in the edge's direction. The
    # running extreme is monotone, so searchsorted finds that crossing per start.
    if swing > 0:
        j = np.searchsorted(np.maximum.accumulate(vo), vo + span)
    else:
        j = np.searchsorted(-np.minimum.accumulate(vo), span - vo)
    # First samples past 10 % and 90 % of the swing bound the windows.
    toward = vo if swing > 0 else -vo
    lo, hi = (toward[0] + f * abs(swing) for f in _SR_RANGE)
    start, end = int(np.argmax(toward >= lo)), int(np.argmax(toward >= hi))
    i = np.arange(len(t))
    reached = (i >= start) & (j <= end)
    if not reached.any():
        return None
    i, j = i[reached], j[reached]
    dt = t[j] - t[i]
    good = dt > 0
    if not good.any():
        return None
    return float(np.max(np.abs(vo[j] - vo[i])[good] / dt[good]))


def _follows_pulse(v_rise, v_fall, step) -> bool:
    """Whether a unity buffer's output followed the pulse: up by at least half
    the step on its rising half, and back down by as much on its falling half.

    The wrong feedback polarity is positive feedback: the output starts at the
    CM (the ``.op`` sits on the unstable equilibrium) and then latches to a rail
    instead, and that collapse would otherwise be read as a fast edge.

    :param v_rise: the output samples in V over the pulse's rising half.
    :param v_fall: the output samples in V over its falling half.
    :param step: the pulse's height in V.
    :returns: ``True`` when the output followed both halves; ``False`` also
        when either half has no sample.
    """
    if len(v_rise) == 0 or len(v_fall) == 0:
        return False
    return (v_rise.max() - v_rise[0] >= 0.5 * step
            and v_fall[0] - v_fall.min() >= 0.5 * step)


_SR_OSC = 0.1   # back-and-forth travel, as a fraction of the step, that marks
                # an oscillating pulse half


def _oscillates(v, step) -> bool:
    """Whether the output is still oscillating at the end of one pulse half:
    over the half's last fifth it travels more than ``_SR_OSC`` of the step
    beyond its net change.

    A large step can kick a loop that is stable at small signal (nested Miller
    on GF180) into a sustained oscillation.  The edge readout measures against
    the half's last sample, so it would read an edge against wherever the
    oscillation happens to be (one such design read +66 %).  An edge still
    creeping one way to its final level travels no more than its net change,
    so a slow design whose window ends early is not mistaken for one.

    :param v: the output samples in V over one pulse half.
    :param step: the pulse's height in V.
    :returns: ``True`` when the half's last fifth still oscillates.
    """
    tail = v[int(0.8 * len(v)):]
    travel = float(np.abs(np.diff(tail)).sum())
    return travel - abs(float(tail[-1] - tail[0])) > _SR_OSC * step


def _sr_window(vdd, sr_hint: float | None) -> float:
    """Pulse half-width (s) for a slew rate of about ``sr_hint``: 3× the time
    the 0.3·Vdd step takes at that rate, so a design slewing at ≥ 1/3 of it
    completes its transition (default 1 µs without a hint).

    :param vdd: the supply voltage in V.
    :param sr_hint: the slew rate to expect in V/s, or ``None``.
    :returns: the half-width in s, at least 60 ns with a hint.
    """
    return max(3.0 * 0.3 * vdd / sr_hint, 60e-9) if sr_hint else 1e-6


def _measure_sr(bench: Bench, polarity=None, sr_hint: float | None = None):
    """Unity-gain large-signal pulse → slew rate (V/s), the **min of the
    rising and falling edges** (best-effort).  FD: :func:`_measure_sr_fd`.

    The transient starts from the DC operating point (no ``uic`` — a
    zero-state start would measure the power-up transient instead of the step
    response), and the pulse width is scaled so a design slewing at ≥ 1/3 of
    the spec target (``sr_hint``) completes its transition inside the window.

    The transient takes 2000 steps over the window, so a design slewing far
    faster than the spec target gets an edge only a few samples long (GF180
    designs slew ~5–25 V/µs against a 0.2 V/µs target: a ~15 µs window at
    15 ns steps for a ~70 ns edge), and the readout's secant across 20 % of the
    swing read up to +46 % off those samples.  So the pulse is measured
    twice: the second time with the window fitted to the first reading (a
    third of it as ``sr_hint``, which leaves the edge 9× its slewing time to
    complete and settle), putting ~20 samples in that secant.  Should the
    second run fail its checks, the first reading stands.

    Either run is rejected when its output does not follow the pulse
    (:func:`_follows_pulse`) or is still oscillating at the end of either
    pulse half (:func:`_oscillates`); with both polarities rejected the result
    is ``None``.

    The step is centred on Vcm (``Vcm ± 0.15·Vdd``): a unity buffer's input
    common mode rides with the output, and a step from Vcm up to
    Vcm + 0.3·Vdd moved it a whole step away from the quiescent point the
    amplifier was sized at -- starving a resistor tail on a PMOS pair, or the
    headroom of a PMOS tail, and pushing an NMOS pair under a telescopic
    cascode out of saturation (rising edges read 30-85 % slow).  Centring
    halves that excursion, so the edges measure slewing rather than the
    input common-mode range.

    :param bench: the device under test and the conditions the spec puts it
        in.
    :param polarity: the ``(non-inverting, inverting)`` input ports the AC
        bench detected, tried first; ``None`` tries both assignments.
    :param sr_hint: the spec's slew-rate target in V/s, which sizes the
        first pulse; ``None`` uses a 1 µs pulse half.
    :returns: the slew rate in V/s, or ``None`` when no pulse passed its
        checks.
    """
    topo, vdd = bench.topo, bench.vdd
    pulse = _measure_sr_fd if topo.fd else _measure_sr_se
    sr, polarity = pulse(bench, _pols(polarity), _sr_window(vdd, sr_hint))
    if sr is not None and _sr_window(vdd, sr / 3) < _sr_window(vdd, sr_hint):
        fine, _ = pulse(bench, (polarity,), _sr_window(vdd, sr / 3))
        if fine is not None:
            sr = fine
    return sr


def _measure_sr_se(bench: Bench, pols, t_edge):
    """One SE unity-buffer pulse of half-width ``t_edge`` (s), trying the
    polarities ``pols`` in turn → ``(slew rate, polarity)``, or
    ``(None, None)`` when every polarity is rejected (see :func:`_measure_sr`).

    :param bench: the device under test and the conditions the spec puts it
        in.
    :param pols: the ``(non-inverting, inverting)`` input-port pairs to try,
        in order.
    :param t_edge: the pulse's half-width in s.
    :returns: ``(slew rate, polarity)``: the slower of the two edges in V/s
        and the pair it was measured with, or ``(None, None)``.
    """
    topo, vdd, vcm = bench.topo, bench.vdd, bench.vcm
    step = 0.3 * vdd
    t0 = 0.02 * t_edge                     # settle margin before the step
    for inp, inn in pols:
        netmap = _fb_netmap(topo, inp, inn)
        # unity buffer: out -> inverting input (direct), pulse the non-inverting
        # input across a step centred on Vcm
        lo, hi = vcm - step / 2, vcm + step / 2
        fb = (f"Rfb out inn 1\n"
              f"Vstep inp 0 pulse({lo} {hi} {t0} 10p 10p {t_edge} 1)\n")
        deck = _deck(bench, fb, netmap,
                     f"tran {(t0 + 2 * t_edge) / 2000} {t0 + 2 * t_edge}\n"
                     "wrdata __OUT__ v(out)")
        a = run(deck)
        if a is None or a.shape[0] < 10:
            continue
        t, vo = a[:, 0], a[:, 1]
        if abs(vo[0] - lo) > 0.4 * vdd:    # unity buffer must start near the low step
            continue
        rising = t < t0 + t_edge           # pulse falls back at t0 + t_edge
        if (not _follows_pulse(vo[rising], vo[~rising], step)
                or _oscillates(vo[rising], step) or _oscillates(vo[~rising], step)):
            continue
        edges = [s for s in (_edge_slew(t[rising], vo[rising], vdd),
                             _edge_slew(t[~rising], vo[~rising], vdd))
                 if s is not None]
        if edges:
            return float(min(edges)), (inp, inn)
    return None, None


def _measure_sr_fd(bench: Bench, pols, t_edge):
    """FD slew rate (V/s): a differential step through the gain −1 rig
    (:func:`~.rig._fd_inverting_fb`), the **min over the rising and falling edge of
    each output** → ``(slew rate, polarity)``, or ``(None, None)``.

    Per output, like the SE bench and like the sizer's ``ibias/Cc`` (each half
    slews its own Miller cap): the differential source steps 0.6·Vdd, so each
    output moves 0.3·Vdd — the same excursion as the SE unity-buffer step.  One
    pulse of half-width ``t_edge`` (s), trying the polarities ``pols`` in turn;
    :func:`_measure_sr` sizes the window and runs it twice.

    :param bench: the device under test and the conditions the spec puts it
        in.
    :param pols: the ``(non-inverting, inverting)`` input-port pairs to try,
        in order.
    :param t_edge: the pulse's half-width in s.
    :returns: ``(slew rate, polarity)``: the slowest of the four edges in
        V/s and the pair it was measured with, or ``(None, None)`` when
        every polarity is rejected.
    """
    topo, vdd, vcm = bench.topo, bench.vdd, bench.vcm
    step = 0.3 * vdd
    t0 = 0.02 * t_edge
    src = f"Vd vd 0 pulse(0 {2 * step} {t0} 10p 10p {t_edge} 1)\n"
    for inp, inn in pols:
        netmap = _fb_netmap(topo, inp, inn)
        deck = _deck(bench, _fd_inverting_fb(vcm, src), netmap,
                     f"tran {(t0 + 2 * t_edge) / 2000} {t0 + 2 * t_edge}\n"
                     "wrdata __OUT__ v(outp) v(outn)")
        a = run(deck)
        if a is None or a.shape[0] < 10 or a.shape[1] < 4:
            continue
        t, vp, vn = a[:, 0], a[:, 1], a[:, 3]
        # Negative feedback holds both outputs at the CM before the step; the
        # wrong polarity latches them apart.
        if abs(vp[0] - vcm) > 0.4 * vdd or abs(vn[0] - vcm) > 0.4 * vdd:
            continue
        first = t < t0 + t_edge            # pulse returns at t0 + t_edge
        if any(_oscillates(vo[part], step)
               for vo in (vp, vn) for part in (first, ~first)):
            continue
        edges = [s for vo in (vp, vn) for part in (first, ~first)
                 if (s := _edge_slew(t[part], vo[part], vdd)) is not None]
        if len(edges) == 4:
            return float(min(edges)), (inp, inn)
    return None, None
