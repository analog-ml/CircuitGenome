"""Two-stage GBW and phase margin, re-planned on the sized circuit.

The first plan sizes ``gm1`` and ``gm2`` from closed forms, which leave out
what the open-loop model includes, so a design sized to a spec can read a few
degrees short of it.  :func:`two_stage_replan` finds the least ``gm1`` and
``gm2`` that meet the spec in that model, and :func:`raise_two_stage_gm` writes
them into the gm requirements for the sizer's next pass.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import replace

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec
from ..evaluate.metrics import open_loop_gbw_pm
from ..extract.stage_chain import StageChain
from ..structure.conventions import SECOND_STAGE_SLOTS, is_signal_device

#: How far the two-stage re-plan aims past each spec -- degrees of phase
#: margin, a fraction of GBW -- so the re-sized geometry's rounding cannot
#: leave it a hair short.
_PM_AIM_DEG = 0.5
_GBW_AIM = 0.005


def two_stage_replan(chain: StageChain, spec: SizingSpec,
                     c1_at: Callable[[float], float], gm1_max: float,
                     gm2_max: float) -> tuple[float | None, float | None]:
    """``(gm1, gm2)`` in A/V a two-stage chain needs to meet its GBW and
    phase-margin specs in the open-loop model
    (:class:`~.open_loop_response.OpenLoopResponse`).

    The requirement side sizes both from closed forms -- ``gm1/(2π·Cc)`` and
    ``90° − arctan(gm1·CL/(gm2·Cc))`` -- which leave out the output pole's
    pull on the 0 dB crossing, the bare Miller cap's right-half-plane zero
    and the first-stage node's capacitance; with them a design sized to a
    spec reads up to 2-5° short of it (issue #274).  gm1 is raised first, to
    the least that meets GBW; then gm2, to the least that meets the phase
    margin at that gm1 (a faster output pole only lifts GBW further).
    ``c1_at(gm2)`` is the first-stage output's capacitance once the second
    stage is re-sized for ``gm2``; each gm is searched up to its ``*_max``.

    :param chain: the sized circuit's stage chain, with its Miller cap in
        pF.
    :param spec: the spec, read for the GBW target in Hz, the phase-margin
        target in degrees and the load capacitance in F.
    :param c1_at: a function from the second stage's gm in A/V to the
        first-stage output's capacitance in F.
    :param gm1_max: the most gm1 to search up to, in A/V.
    :param gm2_max: the most gm2 to search up to, in A/V.
    :returns: Each entry the raised gm, or ``None`` when it needs no raise,
        no value up to its maximum meets the spec, or the chain is not a
        two-stage one.
    """
    s = chain.stages
    if len(s) != 2 or not chain.cc_pf or s[0].gm <= 0 or s[1].gm <= 0:
        return None, None
    cc_f = chain.cc_pf * 1e-12

    def loop(gm1: float, gm2: float) -> tuple[float, float]:
        """GBW and phase margin of the chain in the open-loop model, with
        its two stages at other transconductances.

        :param gm1: the input pair's gm in A/V.
        :param gm2: the second stage's gm in A/V.
        :returns: ``(GBW in Hz, phase margin in degrees)``; ``0.0`` and
            ``-inf`` when the gain never reaches 0 dB.
        """
        trial = replace(chain, stages=(replace(s[0], gm=gm1, node_cap_f=c1_at(gm2)),
                                       replace(s[1], gm=gm2)))
        gbw, pm = open_loop_gbw_pm(trial, chain.k_fs * gm1, cc_f, None, spec.cl)
        return (gbw or 0.0), (-math.inf if pm is None else pm)

    def least(lo: float, hi: float, ok: Callable[[float], bool]) -> float | None:
        """Smallest value in ``[lo, hi]`` for which ``ok`` holds (monotone).

        :param lo: the lower end of the range, positive.
        :param hi: the upper end of the range.
        :param ok: the test; once it holds it must hold for every larger
            value.
        :returns: the value, found by bisecting on a log scale, or ``None``
            when ``ok`` fails at ``hi``.
        """
        if not ok(hi):
            return None
        for _ in range(40):
            mid = math.sqrt(lo * hi)
            lo, hi = (lo, mid) if ok(mid) else (mid, hi)
        return hi

    gm1, gm2 = s[0].gm, s[1].gm
    new_gm1 = new_gm2 = None
    gbw_min = spec.gbw_min_hz
    if gbw_min and loop(gm1, gm2)[0] < gbw_min:
        new_gm1 = least(gm1, max(gm1_max, gm1),
                        lambda g: loop(g, gm2)[0] >= gbw_min * (1.0 + _GBW_AIM))
        gm1 = new_gm1 or gm1
    pm_min = spec.phase_margin_min_deg
    if pm_min is not None and loop(gm1, gm2)[1] < pm_min:
        new_gm2 = least(gm2, max(gm2_max, gm2),
                        lambda g: loop(gm1, g)[1] >= pm_min + _PM_AIM_DEG)
    return new_gm1, new_gm2


def raise_two_stage_gm(
    gm_req_map: dict[str, float],
    all_transistors: dict[str, tuple[Device, str]],
    gm1: float | None,
    gm2: float | None,
) -> tuple[dict[str, float], frozenset[str]]:
    """Raise the input pair's and second stage's gm requirements to the gm1
    and gm2 :func:`~.two_stage.two_stage_replan` found on the sized circuit.

    :param gm_req_map: ref -> required gm in A/V, 0 for a device with none.
    :param all_transistors: ref -> ``(Device, slot)``.
    :param gm1: the input pair's new gm in A/V, ``None`` to leave it.
    :param gm2: the second stage's new gm in A/V, ``None`` to leave it.
    :returns: ``(raised, second_stage_refs)``: a new map in which every
        signal device's requirement is at least its new gm, and the refs of
        the second-stage devices raised.
    """
    raised = dict(gm_req_map)
    second_stage_refs = set()
    for ref, g in gm_req_map.items():
        dev, slot = all_transistors[ref]
        if not g or not is_signal_device(dev):
            continue
        if gm1 is not None and slot == "input_pair":
            raised[ref] = max(g, gm1)
        elif gm2 is not None and slot in SECOND_STAGE_SLOTS:
            raised[ref] = max(g, gm2)
            second_stage_refs.add(ref)
    return raised, frozenset(second_stage_refs)
