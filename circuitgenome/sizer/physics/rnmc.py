"""Reversed nested Miller (RNMC) compensation: keep the inner poles stable.

An RNMC amplifier has three gain stages and two compensation caps, both
starting at the first stage's output: ``Cc1`` goes to the amplifier output
and ``Cc2`` to the second stage's output.  Besides the slow pole that sets the
bandwidth, the loop has two fast poles that form a *pair*.  Like a spring, a
pair can ring, and it only settles while the third stage is not too strong
for the second (:mod:`~circuitgenome.sizer.physics.equations` derives this)::

    gm3 < gm2 · (1 + CL/Cc1)            (gm3 < 5·gm2 at Cc1 = CL/4)

Sizing for gain pushes gm3 up and leaves gm2 small, which breaks that rule.
This module repairs it:

* :func:`stabilize_rnmc` picks ``gm2``, ``Cc2`` and ``gm3`` for an
  :class:`RnmcAmplifier` so the pair is damped (``DAMPING_TARGET``) and the
  phase margin meets the spec, and returns the :class:`RnmcCandidate` it chose;
* :func:`half_responses` solves the open loop of each half of the amplifier,
  the reading both the search and the reported metrics use;
* :func:`candidate_warnings` says what the search had to change.

The square-law sizer runs the search on its estimates
(:func:`~.preprocess.compute_requirements`); the gm/Id pipeline runs it again
on the sized circuit (:mod:`~circuitgenome.sizer.gmid.rnmc_refine`).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from . import equations as eq
from . import open_loop_response as olr

#: ``compensation_scheme`` value (topology config) that selects this module.
RNMC = "reversed_nested_miller"

#: Target damping ζ of the non-dominant pole pair ("roughly critical").
DAMPING_TARGET = 0.7

#: Lowest damping accepted when ``DAMPING_TARGET`` and the PM spec cannot
#: both be met: the pair still settles (≈16 % overshoot, ~1 dB peaking).
DAMPING_FLOOR = 0.5

#: Cc2 multiples of its starting value tried in order (capped at Cc1).
_CC2_STEPS = (1.0, 1.5, 2.0, 3.0, 4.0)
#: gm3 is lowered geometrically by this factor per step, down to its floor.
_GM3_STEP = 0.85
#: At most this many gm3 steps (0.85^20 ≈ 4 % of the starting gm3).
_GM3_MAX_STEPS = 20
#: gm2 is raised geometrically by this factor per step, up to its ceiling.
_GM2_STEP = 1.15


@dataclass(frozen=True)
class RnmcCandidate:
    """One setting of the three knobs (``gm2``, ``Cc2``, ``gm3``) and how it
    scores.

    :param gm2: second-stage signal gm in A/V.
    :param cc2_f: inner cap (first-stage output → second-stage output) in F.
    :param gm3: third-stage gm in A/V.
    :param damping: damping ζ of the non-dominant pole pair (negative = RHP).
    :param phase_margin_deg: the open-loop model's phase margin in degrees
        (worst over all 0 dB crossings, ``0.0`` when the open loop has RHP
        poles), or ``None``.
    :param meets_targets: ``True`` when ``damping ≥ DAMPING_TARGET`` and the
        phase-margin spec holds.
    """
    gm2: float
    cc2_f: float
    gm3: float
    damping: float
    phase_margin_deg: float | None
    meets_targets: bool


@dataclass(frozen=True)
class RnmcAmplifier:
    """The RNMC amplifier :func:`stabilize_rnmc` starts from.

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


def stabilize_rnmc(
    amplifier: RnmcAmplifier, *,
    gm2_max: float, gm3_min: float = 0.0,
    phase_margin_min_deg: float | None = None,
) -> RnmcCandidate:
    """Find the ``gm2``, ``Cc2`` and ``gm3`` that make an RNMC amplifier stable.

    Stable means the inner pole pair is damped to ``DAMPING_TARGET`` and the
    phase margin meets the spec.  The search changes as little as it can: it
    raises ``gm2`` first, then ``Cc2`` (up to ``Cc1``), and lowers ``gm3``
    only as a last resort, because that costs DC gain.  An amplifier that is
    already stable comes back unchanged.

    When nothing meets both targets, the result has ``meets_targets=False``
    and is the best try.  The phase-margin spec, which SPICE checks, counts
    first, among the tries damped to at least ``DAMPING_FLOOR``: the
    best-damped one that meets it, else the one with the highest phase
    margin.  When no try is damped that well, the best-damped one.

    :param amplifier: the amplifier to start from.
    :param gm2_max: highest gm the second stage can reach, in A/V.
    :param gm3_min: lowest gm the third stage can be sized to, in A/V.
    :param phase_margin_min_deg: phase-margin spec in degrees; ``None`` asks
        only for a positive margin.
    :returns: the chosen candidate and how it scores.
    """
    pm_target = phase_margin_min_deg if phase_margin_min_deg is not None else 0.0
    first, second, third = amplifier.stages

    def c2_at(gm3: float) -> float:
        """Second-stage output parasitic in F, which holds the third stage's
        gate, with the third stage sized for ``gm3``."""
        if amplifier.c2_of_gm3:
            return amplifier.c2_of_gm3(gm3)
        return second.c * gm3 / third.gm

    def score(gm2: float, cc2_f: float, gm3: float) -> RnmcCandidate:
        """Score one choice on the least stable half of the amplifier, with
        the gate parasitics sized for that choice's gm2 and gm3."""
        c1_f = amplifier.c1_of_gm2(gm2) if amplifier.c1_of_gm2 else first.c
        stages = (first._replace(c=c1_f),
                  second._replace(gm=gm2, c=c2_at(gm3)),
                  third._replace(gm=gm3))
        halves = half_responses(stages, amplifier.cc1_f, cc2_f, amplifier.cl_f,
                                amplifier.comp_resistors,
                                mirror_pole_hz=amplifier.mirror_pole_hz,
                                buffer=amplifier.buffer)
        damping = min(h.damping for h in halves)
        pms = [h.phase_margin_deg for h in halves]
        pm = None if None in pms else min(pms)
        meets_targets = (damping >= DAMPING_TARGET - 1e-9
                         and pm is not None and pm >= pm_target)
        return RnmcCandidate(gm2, cc2_f, gm3, damping, pm, meets_targets)

    start = score(second.gm, amplifier.cc2_f, third.gm)
    if start.meets_targets:
        return start

    cc2_steps = list(dict.fromkeys(min(amplifier.cc2_f * k, amplifier.cc1_f)
                                   for k in _CC2_STEPS))
    gm3_steps = [third.gm]
    while len(gm3_steps) <= _GM3_MAX_STEPS and gm3_steps[-1] > gm3_min:
        gm3_steps.append(max(gm3_steps[-1] * _GM3_STEP, gm3_min))

    tried = [start]
    for gm3 in gm3_steps:
        for cc2_f in cc2_steps:
            # gm2 starts at the closed-form damping floor.  Behind an output
            # buffer the third stage no longer drives CL, so that formula does
            # not apply and gm2 starts from its current value.
            floor = (0.0 if amplifier.buffer else
                     eq.rnmc_min_gm2_for_damping(gm3, amplifier.cc1_f, cc2_f,
                                                 amplifier.cl_f, c2_at(gm3),
                                                 DAMPING_TARGET))
            gm2 = max(second.gm, floor)
            if gm2 > gm2_max:
                tried.append(score(gm2_max, cc2_f, gm3))
                continue
            while True:
                candidate = score(gm2, cc2_f, gm3)
                tried.append(candidate)
                if candidate.meets_targets:
                    return candidate
                if gm2 >= gm2_max:
                    break
                gm2 = min(gm2 * _GM2_STEP, gm2_max)

    # The phase-margin spec, which SPICE verifies, comes before the damping
    # heuristic.
    usable = [c for c in tried
              if c.damping >= DAMPING_FLOOR and c.phase_margin_deg is not None]
    meets_pm = [c for c in usable if c.phase_margin_deg >= pm_target]
    if meets_pm:
        return max(meets_pm, key=lambda c: c.damping)
    if usable:
        return max(usable, key=lambda c: c.phase_margin_deg)
    return max(tried, key=lambda c: c.damping)


def half_responses(stages: tuple[olr.SmallSignalStage, ...], cc1_f: float,
                   cc2_f: float, cl_f: float,
                   comp_resistors: tuple[tuple[bool, bool], ...], *,
                   mirror_pole_hz: float | None = None,
                   buffer: olr.Buffer | None = None) -> list[olr.OpenLoopResponse]:
    """The open-loop response of each half of an RNMC amplifier, solved on
    its own.

    The halves of a fully-differential amplifier can put a series resistor
    on different caps, and one ringing half is enough to make the whole
    amplifier ring, so callers keep the worst reading over the halves.  Each
    resistor is the one ``size_resistors`` builds:
    :func:`~.equations.nulling_resistor_ohm` against the third stage's gm and
    the buffer's gate (``1/gm3`` without a buffer).  Halves with the same
    resistors are solved once.

    :param stages: The input pair, the inverting second stage and the
        non-inverting third stage.
    :param cc1_f: Outer cap, first-stage output → third-stage output, in F.
    :param cc2_f: Inner cap, first-stage output → second-stage output, in F.
    :param cl_f: Load capacitance in F.
    :param comp_resistors: Per half, whether its ``Cc1`` and ``Cc2``
        branches have a series resistor
        (:attr:`~.stage_chain.StageChain.comp_resistors`); empty for one
        half with bare caps.
    :param mirror_pole_hz: Pole of the third stage's current mirror in Hz,
        or ``None`` when it has none.
    :param buffer: The output buffer, or ``None``.
    :returns: One response per distinct half.
    """
    gm3 = stages[2].gm
    c_out_f = buffer.cgs if buffer else 0.0

    def resistor(has_resistor: bool, cc_f: float) -> float:
        """The series resistor in Ω on the branch of ``cc_f``; ``0.0`` for a bare cap."""
        if not has_resistor or gm3 <= 0:
            return 0.0
        return eq.nulling_resistor_ohm(cc_f, c_out_f, gm3)

    distinct = dict.fromkeys((resistor(r1, cc1_f), resistor(r2, cc2_f))
                             for r1, r2 in comp_resistors or ((False, False),))
    return [olr.OpenLoopResponse(olr.REVERSED_NESTED_MILLER, stages, (cc1_f, cc2_f),
                                 cl_f, mirror_pole_hz=mirror_pole_hz, buffer=buffer,
                                 comp_r=(pair,))
            for pair in distinct]


def candidate_warnings(candidate: RnmcCandidate, gm3_start: float,
                       phase_margin_min_deg: float | None) -> list[str]:
    """Plain-language advisories for what :func:`stabilize_rnmc` had to
    change.

    :param candidate: the candidate the search returned.
    :param gm3_start: the third-stage gm the search started from, in A/V.
    :param phase_margin_min_deg: the phase-margin spec in degrees, or ``None``.
    :returns: one advisory when gm3 was capped, one when the design misses
        its targets; empty when neither happened.
    """
    out: list[str] = []
    if candidate.gm3 < gm3_start * (1 - 1e-9):
        out.append(
            f"RNMC compensation: third-stage gm capped at {candidate.gm3 * 1e3:.3g} mS "
            f"— the second stage (gm {candidate.gm2 * 1e3:.3g} mS) cannot match more, "
            f"and gm3 ≥ gm2·(1+CL/Cc1) puts the inner pole pair in the right "
            f"half plane; DC gain is lower as a result.")
    if not candidate.meets_targets:
        pm = ("n/a" if candidate.phase_margin_deg is None
              else f"{candidate.phase_margin_deg:.1f}°")
        target = (f"PM ≥ {phase_margin_min_deg:.0f}°"
                  if phase_margin_min_deg is not None else "a positive PM")
        out.append(
            f"RNMC compensation: no gm2/Cc2/gm3 choice reaches ζ ≥ "
            f"{DAMPING_TARGET} and {target} at this bias (best: ζ = "
            f"{candidate.damping:.2f}, PM {pm}) — raise the second-stage current or the "
            f"compensation cap Cc1.")
    return out
