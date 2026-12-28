"""Compensation rules: what the sizer does differently for each compensation
scheme.

The open-loop model's rows (:class:`~.open_loop_response.CompensationScheme`)
record how each scheme is wired: which stages invert, and which stage
outputs each compensation cap joins.  The sizer needs a few more facts about
each scheme.  Some follow from that wiring; others were learnt in SPICE.
This module keeps them in one row per scheme, so a shared sizing step asks
the row instead of testing for a scheme's name:

* :data:`TWO_STAGE_MILLER`, :data:`NESTED_MILLER` and
  :data:`REVERSED_NESTED_MILLER` are the rows, and :func:`rules_for` picks
  the one an amplifier uses.
* :meth:`CompensationRules.solve` solves an :class:`Amplifier`'s open loop
  the way its scheme is read.
* :attr:`CompensationRules.mirror_stage` tells the stage-chain extraction
  which stage's current mirror adds a pole, and the wiring row itself
  (:attr:`CompensationRules.loop`) tells the metrics which caps load which
  stage.
* The row's planning fields tell the requirements step how to size the
  inner loop and which stages the swing targets bound, and tell the
  stage-chain extraction how to read a node's gate capacitance.
* :func:`nulling_resistor_ohm` and :func:`rnmc_min_gm2_for_damping` are the
  closed-form design rules: the value a compensation part should take.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from . import open_loop_response as olr


@dataclass(frozen=True)
class Amplifier:
    """A compensated amplifier as the open-loop model sees it.

    :param stages: the gain stages, input pair first, each with its gm,
        output conductance and output-node parasitic.
    :param caps_f: each compensation cap in F, outer cap first, in the order
        of the scheme's ``cap_nodes``.
    :param cl_f: load capacitance in F.
    :param mirror_pole_hz: pole in Hz of the non-inverting stage's current
        mirror, or ``None`` when it has none.
    :param buffer: the source-follower output buffer between the last gain
        stage and ``CL``, or ``None``.
    :param comp_resistors: per half of the amplifier, whether each cap's
        branch has a series resistor
        (:attr:`~.stage_chain.StageChain.comp_resistors`); empty for one half
        with bare caps.
    :param cmfb: ``(gm_c, pole_hz)`` of a fully-differential amplifier's
        common-mode feedback (:class:`~.open_loop_response.OpenLoopResponse`),
        or ``None`` without one.
    """
    stages: tuple[olr.SmallSignalStage, ...]
    caps_f: tuple[float, ...]
    cl_f: float
    mirror_pole_hz: float | None = None
    buffer: olr.Buffer | None = None
    comp_resistors: tuple[tuple[bool, ...], ...] = ()
    cmfb: tuple[float, float | None] | None = None


@dataclass(frozen=True)
class CompensationRules:
    """What the sizer does differently for one compensation scheme.

    :param name: the scheme's ``compensation_scheme`` value in the topology
        config; ``None`` for two-stage Miller, which templates do not declare.
    :param loop: how the scheme is wired, as the open-loop model reads it.
    :param resistor_against_buffer_gate: size each compensation series
        resistor against the output buffer's gate, or against nothing
        without a buffer (``R = 1/gm`` of the last stage), instead of
        ``CL``.  Reversed nested Miller needs it: sized against ``CL`` the
        resistor came out ~5x ``1/gm``.  Buffered, that put an extra pole
        inside the inner loop and the designs oscillated (#262); unbuffered,
        it held the loop gain near 0 dB until a second crossing with almost
        no phase left, and the designs rang at ~28 MHz in closed loop
        (#269).  The Miller schemes keep ``CL``: their phase margin relies on
        the zero that larger resistor places (7-27° measured behind a
        buffer).
    :param inner_gm_ratio: plan a three-stage inner loop for damping: the
        third stage's gm at least this many times the second's, and ``Cc2``
        sized for damping ``inner_zeta`` at that ratio, instead of
        ``Cc2 = Cc1/4``.  Nested Miller's non-dominant poles form a pair with
        damping ``ζ = (r−1)/2·√(Cc2/(r·CL))``, ``r = gm3/gm2`` (Leung & Mok).
        gf180 SPICE (open-loop kick) rings at ``r ≈ 2`` for any ``Cc2``, and
        at ``ζ ≲ 0.2`` even with ``r ≈ 3.8`` (#208).  ``None`` keeps
        ``Cc2 = Cc1/4``.
    :param inner_zeta: the damping ``Cc2`` is sized for, with
        ``inner_gm_ratio``; ``None`` without it.
    :param swing_limited_stages: the gain stages, numbered from the input
        pair's ``0``, whose devices the output-swing targets bound (the
        first-stage load always is).  Nested Miller leaves its second stage
        out: it never drives the output, and a swing floor there only
        inflates gm2 (gm/Id ↑ at fixed Id), squeezing the gm3/gm2 ratio its
        inner loop needs.  Reversed nested Miller keeps it: its inner loop
        wraps the second stage, and gf180 SPICE rings without the floor.
    :param gate_caps_from_cox: read the gate capacitance on each stage's
        output node as ``(2/3)·W·L·Cox`` (``model.cgs``) instead of its
        AC-measured capacitance to its source (``SizedDevice.gate_caps``).  Reversed nested Miller
        keeps the ``Cox`` estimate its compensation sizing was validated
        against (#266-#270).
    :param inner_pair_search: plan gm2, ``Cc2`` and gm3 with the search that
        keeps the inner pole pair damped (:func:`~.rnmc.stabilize_rnmc`)
        instead of from closed forms.  Reversed nested Miller needs it: its
        two non-dominant poles form a pair that rings, and is unstable once
        ``gm3 ≥ gm2·(1 + CL/Cc1)``.
    """
    name: str | None
    loop: olr.CompensationScheme
    resistor_against_buffer_gate: bool = False
    inner_gm_ratio: float | None = None
    inner_zeta: float | None = None
    swing_limited_stages: tuple[int, ...] = (1, 2)
    gate_caps_from_cox: bool = False
    inner_pair_search: bool = False

    @property
    def mirror_stage(self) -> int | None:
        """The gain stage whose current mirror adds a pole: the first that
        does not invert, numbered from the input pair's ``0``.  The open-loop
        model puts ``mirror_pole_hz`` on a non-inverting stage only.

        :returns: the stage number, or ``None`` when every stage inverts.
        """
        return next((stage for stage, inverting
                     in enumerate(self.loop.inverting, start=1) if not inverting),
                    None)

    def solve(self, amplifier: Amplifier) -> olr.OpenLoopResponse:
        """The amplifier's open loop, solved the way this scheme is read.

        Each series resistor is the one ``size_resistors`` puts in the
        netlist: :func:`~.compensation.nulling_resistor_ohm` against the last
        gain stage's gm and ``CL``, or the buffer's gate when
        ``resistor_against_buffer_gate`` is set.  The two halves of a
        fully-differential amplifier go in one network, coupled by the CMFB,
        and are read as the difference of their outputs (#274, #315).

        :param amplifier: the amplifier to solve.
        :returns: its open-loop response.
        """
        gm_out = amplifier.stages[-1].gm
        if self.resistor_against_buffer_gate:
            load_f = amplifier.buffer.cgs if amplifier.buffer else 0.0
        else:
            load_f = amplifier.cl_f

        def resistor(has_resistor: bool, cc_f: float) -> float:
            """The series resistor in Ω on the branch of ``cc_f``; ``0.0``
            for a bare cap.

            :param has_resistor: whether the cap's branch has a series
                resistor.
            :param cc_f: the branch's compensation cap in F.
            :returns: the resistance in Ω; ``0.0`` without a resistor, or
                when the last gain stage's gm is not positive.
            """
            if not has_resistor or gm_out <= 0:
                return 0.0
            return nulling_resistor_ohm(cc_f, load_f, gm_out)

        flags_per_half = amplifier.comp_resistors or ((False,) * len(amplifier.caps_f),)
        halves = tuple(tuple(resistor(flag, cc_f)
                             for flag, cc_f in zip(flags, amplifier.caps_f))
                       for flags in flags_per_half)
        return olr.OpenLoopResponse(self.loop, amplifier.stages, amplifier.caps_f,
                                    amplifier.cl_f,
                                    mirror_pole_hz=amplifier.mirror_pole_hz,
                                    buffer=amplifier.buffer, comp_r=halves,
                                    cmfb=amplifier.cmfb)


#: One Miller cap around the second stage.
TWO_STAGE_MILLER = CompensationRules(name=None, loop=olr.TWO_STAGE_MILLER)

#: Nested Miller (NMC): both caps end on the amplifier output.
NESTED_MILLER = CompensationRules(
    name="nested_miller", loop=olr.NESTED_MILLER,
    inner_gm_ratio=3.5, inner_zeta=0.3, swing_limited_stages=(2,))

#: Reversed nested Miller (RNMC): both caps start at the first-stage output.
REVERSED_NESTED_MILLER = CompensationRules(
    name="reversed_nested_miller", loop=olr.REVERSED_NESTED_MILLER,
    resistor_against_buffer_gate=True, gate_caps_from_cox=True,
    inner_pair_search=True)


#: The three-stage rows, by their ``compensation_scheme`` name.
_THREE_STAGE_RULES = {rules.name: rules for rules in (NESTED_MILLER, REVERSED_NESTED_MILLER)}


def rules_for(scheme: str | None, gain_stages: int) -> CompensationRules:
    """The compensation rules of an amplifier.

    Fewer than three gain stages give two-stage Miller, whatever the name.
    Three give the row ``scheme`` names.

    :param scheme: the template's ``compensation_scheme``, or ``None``.
    :param gain_stages: the amplifier's number of gain stages, input pair
        included.
    :returns: the rules row.
    :raises ValueError: when three stages come with ``None`` or a name no
        row has.  Sized as another scheme, the amplifier would be reported
        with that scheme's wiring and phase margin (#316).
    """
    if gain_stages < 3:
        return TWO_STAGE_MILLER
    if scheme not in _THREE_STAGE_RULES:
        raise ValueError(
            f"compensation_scheme {scheme!r} is not a three-stage scheme the "
            f"sizer can model; declare one of {sorted(_THREE_STAGE_RULES)} in "
            f"the topology config, or add the scheme's rows (see 'Sizing a new "
            f"compensation scheme' in docs/extending.rst)")
    return _THREE_STAGE_RULES[scheme]


# ---------------------------------------------------------------------------
# Compensation design rules
# ---------------------------------------------------------------------------
# Reversed nested Miller (RNMC) puts both caps on the first-stage output: Cc1
# to the output (around gm2·gm3) and Cc2 to the second-stage output (around
# gm2 only).  That couples the two extra poles into a pair, which can ring or
# go unstable.  For high stage gains the loop's denominator reduces to
#
#   s·Cc1·gm2·gm3 · [1 + s·a1 + s²·a2]
#   a1 = Cc2·((CL+Cc1)·gm2 − Cc1·gm3) / (Cc1·gm2·gm3)
#   a2 = CL·Cc2·K / (gm2·gm3),   K = 1 + C2·(1/Cc2 + 1/Cc1 + 1/CL)
#
# with C2 the parasitic on the second-stage output (mostly the third stage's
# wide gate).  Matching 1 + a1·s + a2·s² to 1 + (2ζ/ωn)·s + s²/ωn² gives the
# pair's damping ζ = a1/(2·√a2), positive (stable) only while
# gm3 < gm2·(1 + CL/Cc1).  docs/theory/compensation_design_rules.rst derives ζ.


def nulling_resistor_ohm(cc_f: float, c_out_f: float, gm_out: float) -> float:
    """Resistor in series with a compensation cap that moves the cap's zero
    onto the output pole.

    Without it the zero is in the right half plane and costs phase margin.
    Setting zero = pole and solving for R (#108)::

        gm_out / (Cc·(1 − gm_out·R)) = −gm_out / C
        R = (Cc + C) / (gm_out·Cc) = 1/gm_out + C/(gm_out·Cc)

    ``1/gm_out`` removes the zero; the rest moves it onto the pole.

    :param cc_f: Compensation cap in F.
    :param c_out_f: Capacitance C that sets the output pole, in F: ``CL``,
        except in RNMC, where it is the output buffer's gate (#262) or ``0``
        without a buffer (#269), which only removes the zero.
    :param gm_out: Transconductance of the last gain stage in A/V.  RNMC's
        inner cap wraps the second stage but uses this gm too, so its zero is
        removed exactly only when ``gm2 = gm3``.
    :returns: Series resistance R in Ω.
    """
    return (cc_f + c_out_f) / (gm_out * cc_f)


def rnmc_min_gm2_for_damping(gm3: float, cc1_f: float, cc2_f: float,
                             cl_f: float, c2_f: float = 0.0,
                             zeta_target: float = 0.7) -> float:
    """Smallest second-stage gm that damps the RNMC pole pair to
    ``zeta_target``.

    A smaller gm2 rings more; a low enough one is unstable.  Solves
    ``ζ = a1/(2·√a2) = zeta_target`` (see the comment above) for gm2, a
    quadratic in ``√gm2``::

        a·(√gm2)² + b·√gm2 + c = 0
        a = CL + Cc1
        b = −2·zeta_target·Cc1·√(CL·K·gm3/Cc2)
        c = −Cc1·gm3

    The answer is the positive root, squared.  It is a starting point for
    :func:`~.rnmc.stabilize_rnmc`, not a final size: it checks damping only, and
    ignores output conductances, the first-stage parasitic, a third-stage
    mirror and an output buffer, which
    :attr:`~.open_loop_response.OpenLoopResponse.damping` includes.

    :param gm3: Third-stage transconductance in A/V.
    :param cc1_f: Outer cap, first-stage output → output, in F.
    :param cc2_f: Inner cap, first-stage output → second-stage output, in F.
    :param cl_f: Load capacitance in F.
    :param c2_f: Parasitic on the second-stage output in F.
    :param zeta_target: Target damping; ``0.7`` is the Butterworth placement
        (no resonance peak).
    :returns: Smallest second-stage transconductance gm2 in A/V.
    """
    k = 1.0 + c2_f * (1.0 / cc2_f + 1.0 / cc1_f + 1.0 / cl_f)
    a = cl_f + cc1_f
    b = -2.0 * zeta_target * cc1_f * math.sqrt(cl_f * k * gm3 / cc2_f)
    c = -cc1_f * gm3
    sqrt_gm2 = (-b + math.sqrt(b * b - 4.0 * a * c)) / (2.0 * a)
    return sqrt_gm2 ** 2
