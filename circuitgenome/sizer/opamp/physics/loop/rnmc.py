"""Reversed nested Miller (RNMC) compensation: keep the inner poles stable.

An RNMC amplifier has three gain stages and two compensation caps, both
starting at the first stage's output: ``Cc1`` goes to the amplifier output
and ``Cc2`` to the second stage's output.  Besides the slow pole that sets the
bandwidth, the loop has two fast poles that form a *pair*.  Like a spring, a
pair can ring, and it only settles while the third stage is not too strong
for the second (:mod:`~.loop.compensation` derives this)::

    gm3 < gm2 · (1 + CL/Cc1)            (gm3 < 5·gm2 at Cc1 = CL/4)

Sizing for gain pushes gm3 up and leaves gm2 small, which breaks that rule.
This module repairs it:

* :func:`stabilize_rnmc` picks ``gm2``, ``Cc2`` and ``gm3`` for an
  :class:`RnmcAmplifier` so the pair is damped (``DAMPING_TARGET``) and the
  phase margin meets the spec, and returns the :class:`RnmcCandidate` it chose;
* :func:`candidate_advisories` says what the search had to change;
  :func:`candidate_warnings` is the same as a list.

Each candidate's phase margin is read the way the metrics read an RNMC
amplifier: through its compensation rules
(:data:`~.compensation.REVERSED_NESTED_MILLER`), whose
:meth:`~.compensation.CompensationRules.solve` couples a fully-differential
amplifier's halves through the CMFB.  Its damping is read on the halves
without the CMFB.

The square-law sizer runs the search on its estimates
(:func:`~.requirements.compute_requirements`); the gm/Id pipeline runs it again
on the sized circuit (:mod:`~circuitgenome.sizer.opamp.gmid.refine.rnmc`).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace

from .compensation import REVERSED_NESTED_MILLER, Amplifier, rnmc_min_gm2_for_damping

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
class RnmcAmplifier(Amplifier):
    """The RNMC amplifier :func:`stabilize_rnmc` starts from: an
    :class:`~.compensation.Amplifier`, plus how two node parasitics move as
    the search re-sizes the stages.

    Its ``stages`` are the input pair, second stage and third stage.  Its
    ``caps_f`` are ``(Cc1, Cc2)``, both from the first-stage output: the
    outer cap to the amplifier output and the inner cap to the second-stage
    output.  Its ``mirror_pole_hz`` is the third stage's current mirror.  The
    other fields are as for :class:`~.compensation.Amplifier`.

    :param c1_of_gm2: first-stage output parasitic in F for a given gm2 (a
        larger gm2 widens the second stage's gate there).  ``None`` keeps it
        at ``stages[0].c``.
    :param c2_of_gm3: second-stage output parasitic in F for a given gm3 (the
        third stage's gate).  ``None`` scales ``stages[1].c`` in proportion
        to gm3.
    :param pole2_of_gm2: pole in Hz of a cascode on the second stage's signal
        device for a given gm2 (a larger gm2 widens that device, which loads
        the cascode's node, issue #544).  ``None`` keeps it at
        ``stages[1].pole_hz``.
    """
    c1_of_gm2: Callable[[float], float] | None = None
    c2_of_gm3: Callable[[float], float] | None = None
    pole2_of_gm2: Callable[[float], float] | None = None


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
    cc1_f, start_cc2_f = amplifier.caps_f
    first, second, third = amplifier.stages

    def c2_at(gm3: float) -> float:
        """Second-stage output parasitic in F, which holds the third stage's
        gate, with the third stage sized for ``gm3``.

        :param gm3: the third-stage gm in A/V.
        :returns: the parasitic in F: the amplifier's ``c2_of_gm3`` when it
            has one, else the starting value scaled in proportion to gm3.
        """
        if amplifier.c2_of_gm3:
            return amplifier.c2_of_gm3(gm3)
        return second.c * gm3 / third.gm

    def score(gm2: float, cc2_f: float, gm3: float) -> RnmcCandidate:
        """Score one choice, with the gate parasitics sized for that
        choice's gm2 and gm3.

        The damping is read on the same network without the CMFB, so it is
        the least damped half's: the CMFB loop's own poles are not the pair
        ``DAMPING_TARGET`` is for (#315).

        :param gm2: the second-stage gm in A/V.
        :param cc2_f: the inner compensation cap in F.
        :param gm3: the third-stage gm in A/V.
        :returns: the candidate, with its damping, its phase margin in
            degrees and whether it meets both targets.
        """
        c1_f = amplifier.c1_of_gm2(gm2) if amplifier.c1_of_gm2 else first.c
        pole2_hz = (amplifier.pole2_of_gm2(gm2) if amplifier.pole2_of_gm2
                    else second.pole_hz)
        trial = replace(amplifier, caps_f=(cc1_f, cc2_f),
                        stages=(first._replace(c=c1_f),
                                second._replace(gm=gm2, c=c2_at(gm3),
                                                pole_hz=pole2_hz),
                                third._replace(gm=gm3)))
        damping = REVERSED_NESTED_MILLER.solve(replace(trial, cmfb=None)).damping
        pm = REVERSED_NESTED_MILLER.solve(trial).phase_margin_deg
        meets_targets = (damping >= DAMPING_TARGET - 1e-9
                         and pm is not None and pm >= pm_target)
        return RnmcCandidate(gm2, cc2_f, gm3, damping, pm, meets_targets)

    start = score(second.gm, start_cc2_f, third.gm)
    if start.meets_targets:
        return start

    cc2_steps = list(dict.fromkeys(min(start_cc2_f * k, cc1_f) for k in _CC2_STEPS))
    gm3_steps = [third.gm]
    while len(gm3_steps) <= _GM3_MAX_STEPS and gm3_steps[-1] > gm3_min:
        gm3_steps.append(max(gm3_steps[-1] * _GM3_STEP, gm3_min))

    tried = [start]
    for gm3 in gm3_steps:
        for cc2_f in cc2_steps:
            # gm2 starts at the closed-form damping floor, capped at its
            # ceiling: the floor leaves out parasitics the full model counts,
            # so the ceiling can pass even when the floor lies above it.
            # Behind an output buffer the third stage no longer drives CL, so
            # that formula does not apply and gm2 starts from its current value.
            floor = (0.0 if amplifier.buffer else
                     rnmc_min_gm2_for_damping(gm3, cc1_f, cc2_f, amplifier.cl_f,
                                                 c2_at(gm3), DAMPING_TARGET))
            gm2 = min(max(second.gm, floor), gm2_max)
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


def candidate_advisories(candidate: RnmcCandidate, gm3_start: float,
                         phase_margin_min_deg: float | None,
                         ) -> tuple[str | None, str | None]:
    """Plain-language advisories for what :func:`stabilize_rnmc` had to
    change, each kind in a slot of its own.

    :param candidate: the candidate the search returned.
    :param gm3_start: the third-stage gm the search started from, in A/V.
    :param phase_margin_min_deg: the phase-margin spec in degrees, or ``None``.
    :returns: ``(gm3 capped, targets unmet)``: the advisory for a capped gm3
        and the one for a design that misses its targets, each ``None`` when
        it did not happen.
    """
    capped = unmet = None
    if candidate.gm3 < gm3_start * (1 - 1e-9):
        capped = (
            f"RNMC compensation: third-stage gm capped at {candidate.gm3 * 1e3:.3g} mS "
            f"— the second stage (gm {candidate.gm2 * 1e3:.3g} mS) cannot match more, "
            f"and gm3 ≥ gm2·(1+CL/Cc1) puts the inner pole pair in the right "
            f"half plane; DC gain is lower as a result.")
    if not candidate.meets_targets:
        pm = ("n/a" if candidate.phase_margin_deg is None
              else f"{candidate.phase_margin_deg:.1f}°")
        target = (f"PM ≥ {phase_margin_min_deg:.0f}°"
                  if phase_margin_min_deg is not None else "a positive PM")
        unmet = (
            f"RNMC compensation: no gm2/Cc2/gm3 choice reaches ζ ≥ "
            f"{DAMPING_TARGET} and {target} at this bias (best: ζ = "
            f"{candidate.damping:.2f}, PM {pm}) — raise the second-stage current or the "
            f"compensation cap Cc1.")
    return capped, unmet


def candidate_warnings(candidate: RnmcCandidate, gm3_start: float,
                       phase_margin_min_deg: float | None) -> list[str]:
    """The advisories of :func:`candidate_advisories` that apply, as a list.

    :param candidate: the candidate the search returned.
    :param gm3_start: the third-stage gm the search started from, in A/V.
    :param phase_margin_min_deg: the phase-margin spec in degrees, or ``None``.
    :returns: one advisory when gm3 was capped, one when the design misses
        its targets; empty when neither happened.
    """
    return [advisory for advisory in candidate_advisories(
        candidate, gm3_start, phase_margin_min_deg) if advisory]
