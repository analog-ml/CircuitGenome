"""Reversed-nested-Miller (RNMC) compensation sizing (PR #249).

RNMC puts both compensation caps on the first-stage output: ``Cc1`` to the
amplifier output and ``Cc2`` to the second-stage output.  That makes the two
non-dominant poles a *pair* (see the compensation design rules in
:mod:`~circuitgenome.sizer.physics.equations`), not two separate real poles,
and the pair is only in the left half plane while

    gm3 < gm2 · (1 + CL/Cc1)            (gm3 < 5·gm2 at Cc1 = CL/4)

The generic three-stage requirements push gm3 to its ceiling and leave gm2 at
whatever the second stage's minimum width gives, so an RNMC amplifier could be
sized straight into the right half plane.  :func:`find_stable_rnmc_design`
picks ``(gm2, Cc2, gm3)`` so the pair is damped to ``ζ ≈ 0.7`` and the
open-loop model's phase margin
(:attr:`~.open_loop_response.OpenLoopResponse.phase_margin_deg`) meets the
spec, trying the knobs in this order:

1. **raise gm2** — the second stage's signal device gets a larger gm
   requirement (up to its weak-inversion ceiling);
2. **raise Cc2** — in steps up to ``Cc1``, which damps the pair further;
3. **cap gm3** — only as a last resort, since it costs DC gain.

The square-law sizer runs it inside :func:`~.preprocess.compute_requirements` on
estimated values (its geometry delivers what it is asked for); the gm/Id
pipeline runs it after geometry (:mod:`~circuitgenome.sizer.gmid.rnmc_refine`),
because its DC-bias repair can move the input pair's gm far from the GBW
requirement and only the sized circuit shows the third stage's gate
capacitance.  A gm3 cap lands on the third stage's *input* device only, so a
non-inverting stage's mirror keeps its sizing (and the output its swing).

The model also sees each compensation branch's series resistor and, behind
an output buffer, the drains on the third stage's output, and scores the
worse half of a fully-differential amplifier (issues #266, #269,
:func:`worst_half`).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from . import equations as eq
from . import open_loop_response as olr
from .device_model import SIGNAL

#: ``compensation_scheme`` value (topology config) that selects this module.
RNMC = "reversed_nested_miller"

#: Target damping of the non-dominant pole pair ("roughly critical").
ZETA_TARGET = 0.7

#: Lowest damping accepted when ``ZETA_TARGET`` and the PM spec cannot both
#: be met: the pair still settles (≈16 % overshoot, ~1 dB peaking).
ZETA_FLOOR = 0.5

#: Cc2 multiples of its starting value tried in order (capped at Cc1).
_CC2_STEPS = (1.0, 1.5, 2.0, 3.0, 4.0)
#: gm3 is lowered geometrically by this factor per step, down to its floor.
_GM3_STEP = 0.85
#: At most this many gm3 steps (0.85^20 ≈ 4 % of the starting gm3).
_GM3_MAX_STEPS = 20
#: gm2 is raised geometrically by this factor per step, up to its ceiling.
_GM2_STEP = 1.15


@dataclass(frozen=True)
class RnmcDesign:
    """One RNMC operating choice and how it scores.

    :param gm2: second-stage signal gm in A/V.
    :param cc2_f: inner cap (first-stage output → second-stage output) in F.
    :param gm3: third-stage gm in A/V.
    :param zeta: damping of the non-dominant pole pair (negative = RHP).
    :param pm_deg: the open-loop model's phase margin in degrees (worst over all 0 dB
        crossings, ``0.0`` when the open loop has RHP poles), or ``None``.
    :param met: ``True`` when ``zeta ≥ ZETA_TARGET`` and the PM target holds.
    """
    gm2: float
    cc2_f: float
    gm3: float
    zeta: float
    pm_deg: float | None
    met: bool


@dataclass(frozen=True)
class RnmcLoop:
    """The RNMC amplifier a search starts from.

    :param stages: the input pair, second stage and third stage, each with
        its starting gm, output conductance and output-node parasitic.
    :param cc1_f: outer cap (first-stage output → amplifier output) in F.
    :param cc2_f: starting inner cap (first-stage output → second-stage
        output) in F.
    :param cl_f: load capacitance in F.
    :param mirror_pole_hz: pole of the third stage's current mirror in Hz, or
        ``None`` when it has none.
    :param buffer: the source-follower output buffer between the third stage
        and ``CL``, or ``None``.
    :param comp_resistors: per half of the amplifier, whether its ``Cc1`` and
        ``Cc2`` branches have a series resistor
        (:attr:`~.stage_chain.StageChain.comp_resistors`).
    :param c1_of_gm2: first-stage output parasitic in F for a given gm2 (a
        larger gm2 widens the second stage's gate there).  ``None`` keeps it
        at ``stages[0].c``.
    :param c2_of_gm3: second-stage output parasitic in F for a given gm3 (the
        third stage's gate).  ``None`` scales ``stages[1].c`` in proportion
        to gm3.
    """
    stages: tuple[olr.SmallSignalStage, olr.SmallSignalStage, olr.SmallSignalStage]
    cc1_f: float
    cc2_f: float
    cl_f: float
    mirror_pole_hz: float | None = None
    buffer: olr.Buffer | None = None
    comp_resistors: tuple[tuple[bool, bool], ...] = ()
    c1_of_gm2: Callable[[float], float] | None = None
    c2_of_gm3: Callable[[float], float] | None = None


def find_stable_rnmc_design(
    loop: RnmcLoop, *,
    gm2_max: float, gm3_min: float = 0.0,
    pm_min_deg: float | None = None,
) -> RnmcDesign:
    """Find the ``gm2``, ``Cc2`` and ``gm3`` that make an RNMC loop stable.

    Stable means the inner pole pair is damped to ``ZETA_TARGET`` and the
    phase margin meets the spec.  The search changes as little as it can: it
    raises ``gm2`` first, then ``Cc2`` (up to ``Cc1``), and lowers ``gm3``
    only as a last resort, because that costs DC gain.  A loop that is
    already stable comes back unchanged.

    When nothing meets both targets, the result has ``met=False`` and is the
    best try: among those damped to at least ``ZETA_FLOOR``, the best-damped
    one that meets the phase margin, else the one with the highest phase
    margin; failing even that, the best-damped one.

    :param loop: the amplifier to start from.
    :param gm2_max: highest gm the second stage can reach, in A/V.
    :param gm3_min: lowest gm the third stage can be sized to, in A/V.
    :param pm_min_deg: phase-margin spec in degrees; ``None`` asks only for a
        positive margin.
    :returns: the chosen design and how it scores.
    """
    pm_target = pm_min_deg if pm_min_deg is not None else 0.0
    first, second, third = loop.stages
    gm2_start, gm3_start = second.gm, third.gm
    cc1_f, cl_f = loop.cc1_f, loop.cl_f

    def c1_at(gm2: float) -> float:
        return loop.c1_of_gm2(gm2) if loop.c1_of_gm2 else first.c

    def c2_at(gm3: float) -> float:
        if loop.c2_of_gm3:
            return loop.c2_of_gm3(gm3)
        return second.c * gm3 / gm3_start if gm3_start > 0 else second.c

    c_out_f = loop.buffer[1] if loop.buffer else 0.0

    def score(gm2: float, cc2_f: float, gm3: float) -> RnmcDesign:
        # Each candidate is scored on its worse half, with the series
        # resistors the sizer would give it.
        stages = (first._replace(c=c1_at(gm2)),
                  second._replace(gm=gm2, c=c2_at(gm3)),
                  third._replace(gm=gm3))
        zeta, pm = worst_half(
            stages, cc1_f, cc2_f, cl_f,
            comp_resistances(loop.comp_resistors, gm3, cc1_f, cc2_f, c_out_f),
            mirror_pole_hz=loop.mirror_pole_hz, buffer=loop.buffer)
        met = zeta >= ZETA_TARGET - 1e-9 and pm is not None and pm >= pm_target
        return RnmcDesign(gm2, cc2_f, gm3, zeta, pm, met)

    start = score(gm2_start, loop.cc2_f, gm3_start)
    if start.met:
        return start

    gm3_ladder = [gm3_start]
    while (len(gm3_ladder) <= _GM3_MAX_STEPS
           and gm3_ladder[-1] * _GM3_STEP >= gm3_min):
        gm3_ladder.append(gm3_ladder[-1] * _GM3_STEP)
    if gm3_ladder[-1] > gm3_min > 0 and len(gm3_ladder) <= _GM3_MAX_STEPS:
        gm3_ladder.append(gm3_min)
    cc2_ladder = []
    for k in _CC2_STEPS:
        c = min(loop.cc2_f * k, cc1_f)
        if c not in cc2_ladder:
            cc2_ladder.append(c)

    tried = [start]
    for gm3 in gm3_ladder:
        for cc2_f in cc2_ladder:
            # gm2 starts at the closed-form damping floor.  Behind an output
            # buffer the third stage no longer drives CL, so that formula does
            # not apply and gm2 starts from its current value.
            floor = (0.0 if loop.buffer else
                     eq.rnmc_min_gm2_for_damping(gm3, cc1_f, cc2_f, cl_f,
                                                 c2_at(gm3), ZETA_TARGET))
            gm2 = max(gm2_start, floor)
            if gm2 > gm2_max:
                tried.append(score(gm2_max, cc2_f, gm3))
                continue
            while True:
                d = score(gm2, cc2_f, gm3)
                tried.append(d)
                if d.met:
                    return d
                if gm2 >= gm2_max:
                    break
                gm2 = min(gm2 * _GM2_STEP, gm2_max)

    # The phase-margin spec, which SPICE verifies, comes before the damping
    # heuristic.
    usable = [d for d in tried if d.zeta >= ZETA_FLOOR and d.pm_deg is not None]
    meets_pm = [d for d in usable if d.pm_deg >= pm_target]
    if meets_pm:
        return max(meets_pm, key=lambda d: d.zeta)
    if usable:
        return max(usable, key=lambda d: d.pm_deg)
    return max(tried, key=lambda d: d.zeta)


def comp_resistances(comp_resistors: tuple[tuple[bool, bool], ...], gm3: float,
                     cc1_f: float, cc2_f: float,
                     c_out_f: float) -> list[tuple[float, float]]:
    """The distinct ``(R1, R2)`` in Ω, in series with ``(Cc1, Cc2)``, of an
    RNMC amplifier's halves.

    Each resistor is the one :func:`~.equations.nulling_resistor_ohm`
    sizes against the third stage's gm and ``c_out_f`` (the buffer's gate, or
    ``0`` without one: ``1/gm3``, as ``size_resistors`` sizes it for RNMC); a
    bare cap gets ``0.0``.  No halves (``comp_resistors`` empty)
    gives one bare-cap pair.
    """
    if not comp_resistors or gm3 <= 0:
        return [(0.0, 0.0)]
    def r(cc_f: float) -> float:
        return eq.nulling_resistor_ohm(cc_f, c_out_f, gm3)
    return sorted({(r(cc1_f) if r1 else 0.0, r(cc2_f) if r2 else 0.0)
                   for r1, r2 in comp_resistors})


def half_responses(stages: tuple[olr.SmallSignalStage, ...], cc1_f: float, cc2_f: float,
                   cl_f: float, pairs: list[tuple[float, float]],
                   **kw) -> list[olr.OpenLoopResponse]:
    """The RNMC open-loop response of each half, solved on its own.

    :param stages: The input pair, the inverting second stage and the
        non-inverting third stage.
    :param cc1_f: Outer cap, first-stage output → third-stage output, in F.
    :param cc2_f: Inner cap, first-stage output → second-stage output, in F.
    :param cl_f: Load capacitance in F.
    :param pairs: Each half's ``(R1, R2)`` in Ω in series with ``Cc1`` and
        ``Cc2`` (:func:`comp_resistances`).
    :param kw: ``mirror_pole_hz`` and ``buffer``, as for
        :class:`~.open_loop_response.OpenLoopResponse`.
    :returns: One response per entry in ``pairs``.
    """
    return [olr.OpenLoopResponse(olr.REVERSED_NESTED_MILLER, stages, (cc1_f, cc2_f),
                                 cl_f, comp_r=(r,), **kw)
            for r in pairs]


def worst_half(stages: tuple[olr.SmallSignalStage, ...], cc1_f: float, cc2_f: float,
               cl_f: float, pairs: list[tuple[float, float]],
               **kw) -> tuple[float, float | None]:
    """``(ζ, PM)`` of the least stable half: the lowest damping
    (:attr:`~.open_loop_response.OpenLoopResponse.damping`) and the lowest
    phase margin
    (:attr:`~.open_loop_response.OpenLoopResponse.phase_margin_deg`, ``None``
    when any half's gain never reaches 0 dB) over the halves' compensation
    resistors ``pairs``.  An unstable half is enough to make the amplifier
    ring.  Parameters as for :func:`half_responses`.
    """
    halves = half_responses(stages, cc1_f, cc2_f, cl_f, pairs, **kw)
    pms = [h.phase_margin_deg for h in halves]
    return min(h.damping for h in halves), (None if None in pms else min(pms))


def signal_cgs_estimate(model, dtype: str, gm: float, ids: float, tech) -> float:
    """Gate capacitance in F of a signal device sized for ``gm`` at ``ids``.

    Used before geometry exists: the gm/Id model inverts its LUT for the
    width (:meth:`~.device_model.GmIdModel.geometry_for`); the square-law model
    solves the square law ``W = gm²·L / (2·µCox·Id)`` at minimum length.
    Either width is clamped to the technology's range.
    """
    if gm <= 0 or ids <= 0:
        return 0.0
    if hasattr(model, "geometry_for"):
        geo = model.geometry_for(dtype, ids, SIGNAL, gm)
        w_um, l_um = geo.w_um, geo.l_um
    else:
        p = tech.nmos if dtype == "nmos" else tech.pmos
        l_um = tech.length.min
        w_um = gm * gm * l_um / (2.0 * p.mu_cox * ids)
    w_um = min(max(w_um, tech.width.min), tech.width.max)
    return model.cgs(dtype, w_um, l_um)


def design_warnings(d: RnmcDesign, gm3_0: float,
                    pm_min_deg: float | None) -> list[str]:
    """Plain-language advisories for what :func:`find_stable_rnmc_design`
    had to change."""
    out: list[str] = []
    if d.gm3 < gm3_0 * (1 - 1e-9):
        out.append(
            f"RNMC compensation: third-stage gm capped at {d.gm3 * 1e3:.3g} mS "
            f"— the second stage (gm {d.gm2 * 1e3:.3g} mS) cannot match more, "
            f"and gm3 ≥ gm2·(1+CL/Cc1) puts the inner pole pair in the right "
            f"half plane; DC gain is lower as a result.")
    if not d.met:
        pm = "n/a" if d.pm_deg is None else f"{d.pm_deg:.1f}°"
        target = (f"PM ≥ {pm_min_deg:.0f}°" if pm_min_deg is not None
                  else "a positive PM")
        out.append(
            f"RNMC compensation: no gm2/Cc2/gm3 choice reaches ζ ≥ "
            f"{ZETA_TARGET} and {target} at this bias (best: ζ = "
            f"{d.zeta:.2f}, PM {pm}) — raise the second-stage current or the "
            f"compensation cap Cc1.")
    return out

