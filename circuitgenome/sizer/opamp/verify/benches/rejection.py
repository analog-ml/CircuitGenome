"""The CMRR and PSRR benches.

Single-ended circuits are read in the DC-feedback loop of the AC bench
(:func:`~.rig._loop_fb`): the low-frequency gain from the input common mode,
or from the supply, against the differential gain.  A matched
fully-differential circuit rejects both exactly, so it is measured under the
PDK's device mismatch instead: a clamped, DC-only servo nulls each draw's
offset at the inputs (:func:`_fd_servo_fb`), and the worst draw is reported.
"""
from __future__ import annotations

import re
from dataclasses import replace

import numpy as np

from ...bench_limits import AC_START_HZ
from ....spice.ngspice import run, run_capture
from ..rig import Bench, _deck, _fb_netmap, _loop_fb


def _lf_mag(bench: Bench, fb, netmap, outexpr,
            sup_ac: bool = False):
    """Low-frequency (1 mHz, matching the gain bench's first AC point)
    magnitude of ``outexpr`` for a 1 V AC stimulus.

    :param bench: the device under test and the conditions the spec puts it
        in.
    :param fb: the testbench's own lines: its feedback network and its
        sources, one of which carries the 1 V AC unless ``sup_ac`` does.
    :param netmap: DUT port -> the testbench net it connects to.
    :param outexpr: the ngspice expression of the output, e.g. ``v(out)``.
    :param sup_ac: ride the 1 V AC stimulus on the supply.
    :returns: the output's magnitude in V, which for a 1 V stimulus is the
        gain in V/V; ``None`` when the run fails.
    """
    control = (f"ac lin 1 {AC_START_HZ:g} {AC_START_HZ:g}\nlet vod={outexpr}\n"
               "wrdata __OUT__ real(vod) imag(vod)")
    deck = _deck(bench, fb, netmap, control,
                 sup_ac=sup_ac)
    a = run(deck)
    if a is None or a.shape[1] < 4:
        return None
    row = a[0]
    return float(np.hypot(row[1], row[3]))


def _measure_cmrr(bench: Bench, polarity, adm_db):
    """Single-ended common-mode rejection: ``CMRR = Adm − Acm`` in dB.

    Same DC feedback loop as the gain bench, but the 1 V AC rides on the
    ``cm`` node itself, i.e. on the input **common mode** (the inverting input
    receives it through ``Cfb``, the non-inverting one through the 0 V
    ``Vid``).  Fully-differential designs use :func:`_measure_fd_rejection`.

    :param bench: the device under test and the conditions the spec puts it
        in.
    :param polarity: the ``(non-inverting, inverting)`` input ports the AC
        bench detected, or ``None``.
    :param adm_db: the differential gain in dB the AC bench measured, or
        ``None``.
    :returns: the CMRR in dB; ``None`` without a polarity or a differential
        gain, or when the common-mode gain could not be measured.
    """
    topo, vcm = bench.topo, bench.vcm
    if adm_db is None or polarity is None:
        return None
    inp, inn = polarity
    netmap = _fb_netmap(topo, inp, inn)
    fb, outexpr = _loop_fb(topo, vcm, "Vid inp cm dc 0\n")
    fb = fb.replace(f"Vcm cm 0 {vcm}\n", f"Vcm cm 0 dc {vcm} ac 1\n")
    acm = _lf_mag(bench, fb, netmap, outexpr)
    if acm is None or acm <= 1e-12:   # numerical zero → nothing was measured
        return None
    return adm_db - 20.0 * np.log10(acm)


def _measure_psrr(bench: Bench, polarity, adm_db):
    """Single-ended positive-supply rejection: ``PSRR+ = Adm − Avdd`` in dB.

    Same DC feedback loop as the gain bench with a quiet input; the 1 V AC
    rides on VDD and the supply-to-output gain is read at low frequency.
    Fully-differential designs use :func:`_measure_fd_rejection`.

    :param bench: the device under test and the conditions the spec puts it
        in.
    :param polarity: the ``(non-inverting, inverting)`` input ports the AC
        bench detected, or ``None``.
    :param adm_db: the differential gain in dB the AC bench measured, or
        ``None``.
    :returns: the PSRR+ in dB; ``None`` without a polarity or a differential
        gain, or when the supply gain could not be measured.
    """
    topo, vcm = bench.topo, bench.vcm
    if adm_db is None or polarity is None:
        return None
    inp, inn = polarity
    netmap = _fb_netmap(topo, inp, inn)
    fb, outexpr = _loop_fb(topo, vcm, "Vid inp cm dc 0\n")
    avdd = _lf_mag(bench, fb, netmap, outexpr,
                   sup_ac=True)
    if avdd is None or avdd <= 1e-12:   # numerical zero → nothing was measured
        return None
    return adm_db - 20.0 * np.log10(avdd)


# Seeds of the PDK mismatch draws the FD rejection benches run; the worst
# draw is reported.
_MISMATCH_SEEDS = tuple(range(1, 9))
_SERVO_CLAMP_V = 0.05   # per-input limit on the FD offset servo's correction


# One run per draw: the DC differential output and output common mode (did
# the draw settle?), then the 1 mHz differential output for each 1 V AC
# stimulus in turn — input difference, input common mode, supply.
_FD_REJECTION_CONTROL = """op
let vchk=v(outp)-v(outn)
print vchk
let vocm=(v(outp)+v(outn))/2
print vocm
ac lin 1 1e-3 1e-3
let adm=mag(v(outp)-v(outn))
print adm
alter vdi acmag=0
alter vci acmag=1
ac lin 1 1e-3 1e-3
let acm=mag(v(outp)-v(outn))
print acm
alter vci acmag=0
alter vsup acmag=1
ac lin 1 1e-3 1e-3
let avdd=mag(v(outp)-v(outn))
print avdd"""


def _fd_servo_fb(vcm, sign: int) -> str:
    """FD rig whose inputs a DC servo moves to null the differential output.

    Mismatch gives the amplifier an input offset of a few mV, and its open-loop
    gain turns that into a railed differential output on the resistor-anchored
    gain bench (:func:`~.rig._loop_fb`).  Here the differential output is fed back to
    the inputs through a 1e12 s low-pass, so the servo cancels the offset at DC
    and is open at the 1 mHz measurement point.  Its correction is clamped to
    ``±_SERVO_CLAMP_V`` per input — ample for an mV offset — so it cannot drive
    the inputs out of range into a latched operating point.  ``sign`` picks the
    feedback direction (the FD polarity hint cannot tell it).  ``Vdi`` (input
    difference) carries the AC; ``Vci`` (input common mode) is quiet until
    :data:`_FD_REJECTION_CONTROL` moves the AC onto it.

    :param vcm: the level in V of the input common mode and of ``vcm_ref``.
    :param sign: the servo's feedback direction, ``1`` or ``-1``.
    :returns: the rig's lines: the ``vcm_ref``, ``Vci`` and ``Vdi`` sources,
        the servo's low-pass and the two behavioural input sources.
    """
    lim = _SERVO_CLAMP_V
    corr = f"max(min({sign}*v(lp)/2,{lim}),-{lim})"
    return (f"Vocm ocm 0 {vcm}\nVci ci 0 dc 0\nVdi di 0 dc 0 ac 1\n"
            "Esrv vsrv 0 outp outn 1\nRsrv vsrv lp 1\nCsrv lp 0 1e12\n"
            f"Binp inp 0 v={vcm}+v(ci)+v(di)/2-{corr}\n"
            f"Binn inn 0 v={vcm}+v(ci)-v(di)/2+{corr}\n")


def _fd_draw(bench: Bench, netmap, sign) -> dict[str, float] | None:
    """One mismatch draw in the servo rig: ``vchk``/``vocm``/``adm``/``acm``/``avdd``.

    ``None`` when ngspice does not print all five (e.g. no ``.op``).

    :param bench: the bench, with this draw's DUT block as its ``body_dut``.
    :param netmap: DUT port -> the testbench net it connects to.
    :param sign: the servo's feedback direction, ``1`` or ``-1``.
    :returns: the five readings by name: ``vchk``, the DC differential
        output in V; ``vocm``, the DC output common mode in V; ``adm``,
        ``acm`` and ``avdd``, the 1 mHz differential output in V for a 1 V
        differential, common-mode and supply stimulus.  ``None`` when one is
        missing.
    """
    vcm = bench.vcm
    deck = _deck(bench, _fd_servo_fb(vcm, sign), netmap, _FD_REJECTION_CONTROL)
    txt = run_capture(deck)
    if not txt:
        return None
    vals = dict(re.findall(r"^(vchk|vocm|adm|acm|avdd)\s*=\s*([-\d.eE+]+)",
                           txt, re.M))
    if len(vals) < 5:
        return None
    return {k: float(v) for k, v in vals.items()}


def _draw_settled(r: dict[str, float] | None, vdd: float) -> bool:
    """Whether a draw (:func:`_fd_draw`) settled at a live operating point.

    The servo must have nulled the difference to within an offset (a draw it
    cannot hold sits near a rail instead), and the output common mode must
    sit inside the ``0.1–0.9·Vdd`` window the FD bias check uses: both outputs
    collapsed to one rail, the all-off state some mismatch draws settle in,
    null the difference too but have almost no gain.

    :param r: the draw's readings (:func:`_fd_draw`), or ``None`` when it
        gave none.
    :param vdd: the supply voltage in V.
    :returns: ``True`` when the differential output is within 5 % of the
        supply of zero and the output common mode is inside the window.
    """
    return (r is not None and abs(r["vchk"]) < 0.05 * vdd
            and 0.1 * vdd < r["vocm"] < 0.9 * vdd)


def _measure_fd_rejection(bench: Bench, mc_bodies, polarity):
    """Fully-differential ``(cmrr_db, psrr_db, skipped)``: the worst over
    mismatch draws, and how many draws did not settle.

    A perfectly matched FD circuit turns neither input common mode nor supply
    ripple into a differential output — both halves move together — so its
    rejection is set by device mismatch alone.  Each body in ``mc_bodies`` is
    the DUT with one seeded PDK mismatch draw (``netlist.dut(mismatch_seed=…)``).
    Per draw, the servo rig (:func:`_fd_servo_fb`) reads the 1 mHz differential
    output for a differential (Adm), common-mode (Acm) and supply (Avdd) 1 V
    stimulus at that draw's own operating point: ``CMRR = Adm/Acm`` and
    ``PSRR+ = Adm/Avdd``, in dB.  The minimum over the draws is reported; a
    draw that does not settle at a live operating point (:func:`_draw_settled`)
    with either servo direction is skipped and counted, and a metric with no
    usable draw is ``None``.

    :param bench: the device under test and the conditions the spec puts it
        in; each draw's block replaces its ``body_dut``.
    :param mc_bodies: the DUT blocks, one per mismatch draw.
    :param polarity: the ``(non-inverting, inverting)`` input ports the AC
        bench detected, or ``None``.
    :returns: ``(cmrr_db, psrr_db, skipped)``: the lowest CMRR and PSRR+ in
        dB over the draws, each ``None`` without a usable draw, and the
        number of draws left out; ``(None, None, 0)`` without a polarity.
    """
    topo, vdd = bench.topo, bench.vdd
    if polarity is None:
        return None, None, 0
    netmap = _fb_netmap(topo, *polarity)
    cmrr: list[float] = []
    psrr: list[float] = []
    signs = (1, -1)
    skipped = 0
    for body in mc_bodies:
        for sign in signs:
            r = _fd_draw(replace(bench, body_dut=body), netmap, sign)
            if _draw_settled(r, vdd):
                break
        else:   # neither servo direction settled this draw
            skipped += 1
            continue
        signs = (sign, -sign)   # the direction is the circuit's, not the draw's
        for out, key in ((cmrr, "acm"), (psrr, "avdd")):
            if r["adm"] > 0 and r[key] > 1e-12:   # numerical zero → not measured
                out.append(20.0 * np.log10(r["adm"] / r[key]))
    return (min(cmrr) if cmrr else None, min(psrr) if psrr else None, skipped)
