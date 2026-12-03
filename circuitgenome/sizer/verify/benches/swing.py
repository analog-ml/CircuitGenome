"""The output-swing bench: how far the output follows a slow sweep of its
target before it stops tracking.

Single-ended circuits are swept in an inverting rig at a fixed input common
mode, fully-differential ones in the gain −1 rig
(:func:`~.rig._fd_inverting_fb`), so the bench reads output limits and never
the input common-mode range.
"""
from __future__ import annotations

import numpy as np

from ..ngspice import _run
from ..rig import _deck, _fb_netmap, _fd_inverting_fb, _pols


def _measure_swing(name, ports, body_dut, topo, vdd, ibias, cl, vcm, polarity=None):
    """Inverting −1 DC sweep → ``(swing_max, swing_min)`` in V.  FD:
    :func:`_measure_swing_fd`.

    The output is driven across the supply through an inverting gain −1
    network while the non-inverting input stays at CM, so the input stage
    never leaves its common-mode range: the sweep measures **output** swing,
    not the intersection of output swing and ICMR (a unity buffer, whose
    input rides with the output, conflates the two — issue #126).  Large
    feedback resistors keep the DUT's output unloaded.

    The output is read over the contiguous **tracking region** around CM
    (small-signal slope ≤ −0.7 — outside it the output stage has saturated
    and the output no longer follows).  The region's edge values are the
    reachable output extremes.
    """
    if topo.fd:
        return _measure_swing_fd(name, ports, body_dut, topo, vdd, ibias, cl,
                                 vcm, polarity)
    step = max(vdd / 200.0, 1e-3)
    for inp, inn in _pols(polarity):
        netmap = _fb_netmap(topo, inp, inn)
        fb = (f"Rfb out inn 10meg\nRin src inn 10meg\n"
              f"Vp inp 0 dc {vcm}\nVin src 0 dc {vcm}\n")
        deck = _deck(name, ports, body_dut, vdd, ibias, cl, fb, netmap,
                     f"dc Vin 0 {vdd} {step}\nwrdata __OUT__ v(out)")
        a = _run(deck, ["v(out)"])
        if a is None or a.shape[0] < 20 or a.shape[1] < 2:
            continue
        vin, vo = a[:, 0], a[:, 1]           # ideal: vo = 2·vcm − vin
        slope = np.gradient(vo, vin)
        track = slope <= -0.7
        icm = int(np.argmin(np.abs(vin - vcm)))
        if not track[icm]:
            continue   # loop does not even track at CM → wrong polarity
        lo = hi = icm
        while lo > 0 and track[lo - 1]:
            lo -= 1
        while hi < len(track) - 1 and track[hi + 1]:
            hi += 1
        return float(vo[lo]), float(vo[hi])  # inverting: max at low vin
    return None, None


def _measure_swing_fd(name, ports, body_dut, topo, vdd, ibias, cl, vcm,
                      polarity=None):
    """FD output swing ``(swing_max, swing_min)`` in V, per output.

    DC-sweeps the differential source ``vd`` from −Vdd to +Vdd through the
    gain −1 rig (:func:`~.rig._fd_inverting_fb`), so ideally
    ``outp = Vocm − vd/2`` and ``outn`` its mirror, each crossing the whole
    supply.  The tracking region is the contiguous span around ``vd = 0``
    where **both** outputs still follow (absolute slope ≥ 0.7 of the ideal ½); at
    its edge the first output has saturated.  Reported per output, as the
    sizer predicts
    it (``Vdd − Vdsat`` / ``Vss + Vdsat`` of the output device): the lower of
    the two outputs' highs and the higher of their lows.
    """
    step = max(vdd / 200.0, 1e-3)
    src = "Vd vd 0 dc 0\n"
    for inp, inn in _pols(polarity):
        netmap = _fb_netmap(topo, inp, inn)
        deck = _deck(name, ports, body_dut, vdd, ibias, cl,
                     _fd_inverting_fb(vcm, src), netmap,
                     f"dc Vd {-vdd} {vdd} {step}\nwrdata __OUT__ v(outp) v(outn)")
        a = _run(deck, ["v(outp)", "v(outn)"])
        if a is None or a.shape[0] < 20 or a.shape[1] < 4:
            continue
        vd, vp, vn = a[:, 0], a[:, 1], a[:, 3]
        track = (np.gradient(vp, vd) <= -0.35) & (np.gradient(vn, vd) >= 0.35)
        icm = int(np.argmin(np.abs(vd)))
        if not track[icm]:
            continue   # does not track at CM → wrong polarity (latched)
        lo = hi = icm
        while lo > 0 and track[lo - 1]:
            lo -= 1
        while hi < len(track) - 1 and track[hi + 1]:
            hi += 1
        # outp peaks at the low-vd edge, outn at the high-vd edge.
        return (float(min(vp[lo], vn[hi])), float(max(vp[hi], vn[lo])))
    return None, None
