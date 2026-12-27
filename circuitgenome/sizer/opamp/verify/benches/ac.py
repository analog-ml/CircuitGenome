"""The open-loop AC bench: DC gain, GBW and phase margin.

On a single-ended amplifier a huge inductor closes the loop at DC, so the
amplifier biases itself, and leaves it open for the AC sweep, where a huge
capacitor grounds the inverting input.  A fully-differential one has its
inputs anchored at Vcm instead, and its CMFB sets the output level
(:func:`~.rig._loop_fb`).  The bench also finds which input is the
non-inverting one, for the other benches to reuse.
"""
from __future__ import annotations

import numpy as np

from ...bench_limits import AC_START_HZ
from ....spice.ngspice import run
from ..rig import Bench, _deck, _fb_netmap, _loop_fb, _POLARITIES


def _pm_plausible(pm: float | None) -> bool:
    """True unless ``pm`` is outside the physical ``(0°, 180°]`` range.

    A stable amplifier's phase at the 0-dB crossing lies below its DC phase, so
    ``PM = 180° + phase`` lands in ``(0°, 180°]``.  A value **above 180°**
    (phase lead on a falling gain) is a non-minimum-phase — right-half-plane —
    response: a genuinely mis-compensated circuit, e.g. Miller-family
    compensation wrapped around a non-inverting second stage.  On the SE
    bench a value ≤ 0° means the crossing came from a corrupted sweep —
    typically the wrong feedback polarity settling into a measurable but
    meaningless response, or a phase-unwrap glitch.  Neither is a usable
    gain/GBW/PM measurement.  (The FD bench has no feedback loop to corrupt,
    so :func:`_measure_ac` reports its PM ≤ 0° as a real instability.)
    ``None`` (no crossing found) carries no such evidence.

    :param pm: the phase margin in degrees at the first 0 dB crossing, or
        ``None`` when the sweep has no crossing.
    :returns: ``True`` for ``None`` or a value in ``(0°, 180°]``.
    """
    return pm is None or 0.0 < pm <= 180.0


def _phase_from_dc(phase_deg: np.ndarray) -> np.ndarray:
    """An open-loop sweep's phase, measured from its DC phase.

    The DC phase is 0° for a non-inverting drive and ±180° otherwise, so the
    baseline is the multiple of 180° nearest the sweep's first point.  It is
    not the first point's own phase: above about 190 dB of gain the dominant
    pole sits at or under the sweep's first frequency, and the first point
    already lags DC by tens of degrees (issue #544).

    :param phase_deg: the unwrapped phase in degrees, lowest frequency first.
    :returns: the phase in degrees relative to DC.
    """
    return phase_deg - 180.0 * round(float(phase_deg[0]) / 180.0)


def _zero_db_crossings(f, gdb, phase) -> list[tuple[float, float]]:
    """``[(f_hz, pm_deg), ...]`` at every 0 dB crossing of an open-loop sweep.

    Each crossing is interpolated linearly in log-frequency; its margin is
    ``180° + phase`` there.  Crossings in either direction count: a gain that
    comes back above 0 dB crosses twice more.

    :param f: the sweep's frequencies in Hz, lowest first.
    :param gdb: the gain in dB at each frequency.
    :param phase: the phase in degrees relative to DC at each frequency
        (:func:`_phase_from_dc`).
    :returns: ``(frequency in Hz, phase margin in °)`` per crossing, in
        order of frequency; empty when the gain never crosses 0 dB.
    """
    out = []
    for i0 in np.nonzero(np.diff(np.sign(gdb)))[0]:
        i1 = i0 + 1
        t = (0 - gdb[i0]) / (gdb[i1] - gdb[i0])
        lf0, lf1 = np.log10(f[i0]), np.log10(f[i1])
        out.append((float(10 ** (lf0 + t * (lf1 - lf0))),
                    float(180.0 + phase[i0] + t * (phase[i1] - phase[i0]))))
    return out


def _measure_ac(bench: Bench):
    """Open-loop AC: returns ``(gain_db, gbw_hz, pm_deg, reason, polarity)``.

    AC-coupled feedback: huge L closes the loop at DC (sets bias ≈ CM), huge C
    AC-grounds the inverting input; a 1 V AC source drives the non-inverting
    input.  The (in1,in2)->(non-inv,inv) assignment is auto-detected via the DC
    operating point (output must settle near CM, not a rail), and among the
    branches that settle the one with a *plausible* phase margin wins (higher
    gain breaks ties): a corrupted branch shows an implausible PM and must not
    outrank the honest measurement just because its gain reads higher.  The
    winning ``polarity`` is returned for the other benches to reuse (``None``
    when nothing usable settled).

    ``gbw`` is the first 0 dB crossing; ``pm`` is the **worst** margin over
    every crossing (issue #269): a gain that dips under 0 dB and comes back
    above it crosses again, possibly with almost no phase left, and reading
    only the first crossing reported ~104° for designs that ring in closed
    loop.  It can then be ≤ 0°.

    The **measured** low-frequency gain is reported even when it is ≤ 0 dB (a
    mis-biased circuit that does not amplify) — ``gbw``/``pm`` are then ``None``
    (no 0-dB crossing) and ``reason`` explains why.  When every settled branch
    is corrupt (first-crossing PM outside ``(0°, 180°]``) the whole extraction
    is discarded: all three values are ``None`` and ``reason`` says so.  The
    one exception is a fully-differential PM ≤ 0°, which is a real open-loop
    instability and is returned as measured (issue #236).  ``reason`` is ``None`` on a normal
    (positive-gain) measurement.

    :param bench: the device under test and the conditions the spec puts it
        in.
    :returns: ``(gain_db, gbw_hz, pm_deg, reason, polarity)``: the
        low-frequency gain in dB, the GBW in Hz, the phase margin in
        degrees, why a value is missing (or ``None``), and the
        ``(non-inverting, inverting)`` input ports (or ``None``).
    """
    topo, vdd, vcm = bench.topo, bench.vdd, bench.vcm
    settled = False
    best: tuple[float, float | None, float | None] | None = None
    best_rank: tuple[bool, float] | None = None
    best_pol: tuple[str, str] | None = None
    for inp, inn in _POLARITIES:
        netmap = _fb_netmap(topo, inp, inn)
        # No AC-grounding caps in the FD drive — they would short out Vid.
        drive = ("Vid inp inn ac 1\n" if topo.fd else "Vid inp cm ac 1\n")
        fb, outexpr = _loop_fb(topo, vcm, drive)
        # DC check: output must settle near CM (negative feedback), else swap.
        dc = _deck(bench, fb, netmap,
                   f"op\nlet vchk={outexpr}\nwrdata __OUT__ vchk")
        d = run(dc)
        if d is None:
            continue
        vchk = float(d.flatten()[-1])
        ok = (abs(vchk) < 0.3 * vdd) if topo.fd else (0.1 * vdd < vchk < 0.9 * vdd)
        if not ok:
            continue
        settled = True
        # AC: dump real/imag of the (differential) output; mag/phase in numpy.
        # wrdata writes a scale (frequency) column per vector → [f, re, f, im].
        # The sweep starts at 1 mHz so the first point sits below even a
        # sub-Hz dominant pole (high-gain designs): the phase baseline and the
        # reported low-frequency gain are then genuinely DC values — starting
        # at 1 Hz skews the phase reference (and thus PM) by tens of degrees.
        ac = _deck(bench, fb, netmap,
                   f"ac dec 30 {AC_START_HZ:g} 1e10\nlet vod={outexpr}\n"
                   "wrdata __OUT__ real(vod) imag(vod)")
        a = run(ac)
        if a is None or a.shape[0] < 5 or a.shape[1] < 4:
            continue
        f, re, im = a[:, 0], a[:, 1], a[:, 3]
        mag = np.hypot(re, im)
        good = (f > 0) & (mag > 0)
        f, mag = f[good], mag[good]
        re, im = re[good], im[good]
        if len(f) < 5:
            continue
        gdb = 20 * np.log10(mag)
        # Phase relative to DC removes the unknown inverting-input baseline.
        phase = _phase_from_dc(np.degrees(np.unwrap(np.arctan2(im, re))))
        gain_db = float(gdb[0])
        gbw = pm = pm_first = None
        crossings = _zero_db_crossings(f, gdb, phase)
        if crossings and gdb[0] > 0:
            gbw, pm_first = crossings[0]   # excess phase is negative → PM < 180
            # A gain that dips under 0 dB and comes back above it crosses
            # again, often with far less phase left: the worst crossing is
            # the loop's margin (issue #269).
            pm = min(p for _f, p in crossings)
        # Keep the plausible-PM branch, then the higher gain (the negative-
        # feedback one); report it even if ≤ 0 dB so a mis-biased circuit
        # isn't silently dropped.  Plausibility is judged at the first
        # crossing, where a corrupted sweep shows; a later one may genuinely
        # read ≤ 0° (gain back above 0 dB past −180°).
        rank = (_pm_plausible(pm_first), gain_db)
        if best_rank is None or rank > best_rank:
            best, best_rank, best_pol = (gain_db, gbw, pm, pm_first), rank, (inp, inn)
    if best is None:
        reason = ("open-loop AC did not settle (output railed) — gain not measurable"
                  if not settled else "open-loop AC sweep did not converge")
        return None, None, None, reason, None
    gain_db, gbw, pm, pm_first = best
    if not _pm_plausible(pm_first):
        pm = pm_first
        if pm > 180.0:
            # Phase LEAD at the crossing on a falling gain = a non-minimum-
            # phase (right-half-plane) response — a genuinely mis-compensated
            # circuit (e.g. Miller-family compensation wrapped around a
            # non-inverting second stage), not a sweep artifact.
            return None, None, None, (
                f"AC phase leads at the 0-dB crossing (PM {pm:.0f}° > 180°) — "
                "right-half-plane response; the stage-inversion/compensation "
                "combination is unsound"), None
        if topo.fd:
            # The FD bench has no loop around the DUT (resistor-anchored
            # inputs, the CMFB owns the output CM), so the input polarity only
            # flips the sign of v(outp)-v(outn): it cannot corrupt the sweep.
            # PM ≤ 0° is a real instability at this load — report it, so the
            # design fails its PM spec on the number (issue #236).
            return gain_db, gbw, pm, None, best_pol
        # Every settled branch was corrupt: its gain/GBW come from the same
        # meaningless sweep, so discard the extraction rather than report it.
        return None, None, None, (
            f"AC phase at the 0-dB crossing is implausible (PM {pm:.0f}° "
            f"outside (0°, 180°]) — extraction artifact, discarded"), None
    reason = (None if gain_db > 0
              else "measured gain ≤ 0 dB — circuit does not amplify as biased")
    return gain_db, gbw, pm, reason, best_pol
