"""The open-loop model: an amplifier's gain and phase at every frequency,
solved from its nodal equations.

The closed forms in :mod:`.closed_forms` treat each extra pole as separate and
real.  They miss what decides a multi-stage amplifier's stability: poles that
pair up and ring, zeros from the compensation caps, an output buffer's gain
and pole.  This module writes the amplifier's small-signal half circuit as
matrices, ``(G + s·C)·v = b`` (built with :class:`~.nodal.Network`), and
reads GBW, phase margin and pole damping off the solution numerically, with
the toolbox's gain sweep and crossing readers (:mod:`~.frequency_response`).
:doc:`/theory/open_loop_model` explains it step by step;
:doc:`/theory/rnmc_stability` walks one RNMC amplifier through it.

:class:`OpenLoopResponse` solves any amplifier a :class:`CompensationScheme`
row describes.  Three rows are defined: two-stage Miller
(:data:`TWO_STAGE_MILLER`), nested Miller (:data:`NESTED_MILLER`) and reversed
nested Miller (:data:`REVERSED_NESTED_MILLER`).  Another scheme built from
gain stages and caps between their outputs is one more row.

Units are SI: A/V, F, Ω, Hz; angular frequencies in rad/s.
"""
from __future__ import annotations

import math
from functools import cached_property
from typing import NamedTuple

from ....network.frequency_response import (
    gain_sweep,
    near_crossing_margins,
    zero_db_crossings,
)
from ....network.nodal import Network, circuit_poles, has_rhp_pole


# ---------------------------------------------------------------------------
# Describing the amplifier
# ---------------------------------------------------------------------------

class SmallSignalStage(NamedTuple):
    """One gain stage of the small-signal model.

    :param gm: Transconductance in A/V: how strongly the stage's input voltage
        steers its output current.
    :param g: Output conductance in A/V (``1/Rout``): how much current leaks
        from its output per volt.  ``0.0`` is floored to a tiny value so the
        DC gain stays finite.
    :param c: Parasitic capacitance from its output to ground in F, besides
        the load ``CL``.
    :param pole_hz: Pole in Hz on its transconductance from a cascode on its
        signal device: the output current follows the input voltage behind
        it.  ``None`` without a cascode.
    """

    gm: float
    g: float = 0.0
    c: float = 0.0
    pole_hz: float | None = None


class Buffer(NamedTuple):
    """A source-follower output buffer between the last gain stage and ``CL``.

    Unpacks like the plain ``(gm, cgs, g)`` tuple it replaces.

    :param gm: The follower's transconductance in A/V.
    :param cgs: Its gate-source capacitance in F.
    :param g: Every other conductance on its output node in A/V (the
        output-stage drains, plus body effect), besides its own ``gm``.
    """

    gm: float
    cgs: float
    g: float


class CompensationScheme(NamedTuple):
    """How a compensation scheme wires the gain stages and the caps, and how
    its phase margin is read.

    Stages are numbered from ``0``, the input pair, which always inverts.

    :param inverting: Whether each later stage inverts, second stage first.
        A non-inverting stage is the one that passes through a current
        mirror when the amplifier has one.
    :param cap_nodes: ``(from, to)`` stage numbers of each compensation cap,
        outer cap first: the cap runs from one stage's output to the other's.
    :param near_crossings_count: Whether the phase margin also counts every
        *near*-crossing: a stretch where the gain, after dropping more than
        ``NEAR_CROSSING_DB`` (:mod:`~.frequency_response`) under 0 dB past the
        first crossing, climbs back within it.
    """

    inverting: tuple[bool, ...]
    cap_nodes: tuple[tuple[int, int], ...]
    near_crossings_count: bool


#: One Miller cap around the inverting second stage.  The closed forms
#: (``gm1/(2π·Cc)``, :func:`~.closed_forms.phase_margin_two_stage_deg`) miss the
#: output pole pulling the crossing down (~14 % at 55°), the series
#: resistor's zero cancelling that pole, and an output follower's gain and
#: pole (#274).
TWO_STAGE_MILLER = CompensationScheme(
    inverting=(True,), cap_nodes=((0, 1),),
    near_crossings_count=True)

#: Nested Miller (NMC): both caps end on the third stage's output, ``Cc1``
#: from the first-stage output and ``Cc2`` from the second's; the second
#: stage does not invert.  :func:`~.closed_forms.phase_margin_three_stage_deg`
#: ran 15–35° pessimistic against SPICE: behind a buffer the third stage
#: drives only the follower's gate, and the series resistors' zeros move both
#: extra poles (#274).
NESTED_MILLER = CompensationScheme(
    inverting=(False, True), cap_nodes=((0, 2), (1, 2)),
    near_crossings_count=True)

#: Reversed nested Miller (RNMC): both caps start at the first-stage output,
#: ``Cc1`` to the third stage's output and ``Cc2`` to the second's; the third
#: stage does not invert.  That couples the two extra poles into a pair that
#: can ring, and the pair and a buffer's gain below 1 pull the GBW under
#: ``gm1/(2π·Cc1)``, by ~20 % on a buffered design (#274).  A resistor
#: ``≈ 1/gm`` in series with ``Cc2`` cancels the zero a bare ``Cc2`` makes
#: near ``gm2/Cc2`` (#266).
REVERSED_NESTED_MILLER = CompensationScheme(
    inverting=(True, False), cap_nodes=((0, 2), (0, 1)),
    near_crossings_count=False)


# ---------------------------------------------------------------------------
# The open-loop response
# ---------------------------------------------------------------------------

class OpenLoopResponse:
    """An amplifier's open loop, solved from its nodal equations.

    Build it once, then read :attr:`gbw_hz`, :attr:`phase_margin_deg` and
    :attr:`damping` off it.  The frequency sweep runs only when a reading
    first needs it, so a search that reads the damping of an unstable
    candidate does not pay for it.

    One entry in ``comp_r`` builds a single-ended amplifier.  Two build the
    ``(p, n)`` halves of a fully-differential one, driven by ``±gm1/2`` and
    read as the difference of their outputs.  Matched halves give exactly
    the single half's response.  When their compensation differs, they are
    coupled through the output common mode, which the CMFB feeds back into
    each first-stage node (#274); without a CMFB they stay independent.

    :param scheme: The :class:`CompensationScheme` the amplifier is wired as.
    :param stages: The gain stages, input pair first: one more than
        ``scheme.inverting`` has entries.  The first stage's ``gm`` is the
        one the loop sees.
    :param caps_f: Each compensation cap in F, in ``scheme.cap_nodes`` order
        (outer cap first).
    :param cl_f: Load capacitance in F, on the buffer's output when there is
        one.
    :param mirror_pole_hz: Pole in Hz of the non-inverting stage's current
        mirror, or ``None`` when it has none.
    :param buffer: The output buffer, or ``None``.
    :param comp_r: Per half, the resistor in Ω in series with each cap
        (``0.0`` for a bare cap), in ``scheme.cap_nodes`` order.  ``None`` is
        one half of bare caps.
    :param cmfb: ``(gm_c, pole_hz)`` of a fully-differential amplifier's
        common-mode feedback: the current it injects into each first-stage
        node per volt of output common mode, in A/V, and its pole in Hz
        (``None``: no pole).  ``None`` without a CMFB.
    """

    def __init__(
        self,
        scheme: CompensationScheme,
        stages: tuple[SmallSignalStage, ...],
        caps_f: tuple[float, ...],
        cl_f: float,
        *, mirror_pole_hz: float | None = None,
        buffer: Buffer | None = None,
        comp_r: tuple[tuple[float, ...], ...] | None = None,
        cmfb: tuple[float, float | None] | None = None,
    ):
        """Build the amplifier's nodal equations and find its poles.

        Each parameter is described in full on the class.

        :param scheme: the compensation scheme the amplifier is wired as.
        :param stages: the gain stages, input pair first.
        :param caps_f: each compensation cap in F, outer cap first.
        :param cl_f: load capacitance in F.
        :param mirror_pole_hz: pole in Hz of the non-inverting stage's
            current mirror, or ``None`` when it has none.
        :param buffer: the output buffer, or ``None``.
        :param comp_r: per half, the resistor in Ω in series with each cap;
            ``None`` is one half of bare caps.
        :param cmfb: ``(gm_c, pole_hz)`` of a fully-differential amplifier's
            common-mode feedback, in A/V and Hz; ``None`` without one.
        """
        stages = _floored(stages)
        self._scheme = scheme
        self._G, self._C, self._b, self._out = _amplifier_network(
            scheme, stages, caps_f, cl_f, mirror_pole_hz, buffer,
            comp_r or ((0.0,) * len(caps_f),), cmfb)
        self._poles = circuit_poles(self._G, self._C)
        self._nominal_crossover = stages[0].gm / caps_f[0]

    @cached_property
    def _sweep_points(self):
        """The gain and phase sweep (:func:`~.frequency_response.gain_sweep`),
        run once.

        :returns: ``(ω in rad/s, gain in dB, phase in °)`` arrays, one entry
            per sweep point.
        """
        return gain_sweep(self._G, self._C, self._b, self._out, self._poles,
                          self._nominal_crossover)

    @cached_property
    def _zero_db_crossings(self) -> list[tuple[float, float]]:
        """Every 0 dB crossing (:func:`~.frequency_response.zero_db_crossings`),
        found once.

        :returns: ``(ω in rad/s, phase margin in °)`` per crossing, in order
            of frequency; empty when the gain never reaches 0 dB.
        """
        return zero_db_crossings(self._G, self._C, self._b, self._out, self._sweep_points)

    @property
    def gbw_hz(self) -> float | None:
        """GBW in Hz: the first 0 dB crossing, the one the AC bench reports.

        :returns: ``None`` when the gain never reaches 0 dB.
        """
        crossings = self._zero_db_crossings
        return crossings[0][0] / (2.0 * math.pi) if crossings else None

    @property
    def phase_margin_deg(self) -> float | None:
        """Phase margin in degrees, the worst over every 0 dB crossing.

        PM = min over every 0 dB crossing of (180° + ∠A(jω))

        The worst crossing counts: a lightly damped pole pair can lift the
        gain back above 0 dB after the phase has passed −180°, which gives a
        negative margin.  A scheme whose ``near_crossings_count`` is set
        counts its near-crossings too.

        :returns: ``0.0`` with a right-half-plane pole
            (:func:`~.nodal.has_rhp_pole`), whether or not the gain reaches
            0 dB; otherwise ``None`` when the gain never reaches 0 dB.
        """
        if has_rhp_pole(self._poles):
            return 0.0
        crossings = self._zero_db_crossings
        if not crossings:
            return None
        margins = [pm for _w, pm in crossings]
        if self._scheme.near_crossings_count:
            margins += near_crossing_margins(self._sweep_points, crossings[0][0])
        return min(margins)

    @property
    def damping(self) -> float:
        """How well damped the loop's poles are: the worst damping ``ζ``.

        ζ = −Re(p) / \\|p\\|  (the cosine of a pole's angle from the negative
        real axis)

        ``1`` is a real pole, ``0`` a pole pair that rings forever, below ``0``
        unstable.  The dominant (slowest) pole is skipped.  The sizer aims an
        RNMC loop at ``0.7``, the Butterworth placement (no resonance peak).

        :returns: The lowest ``ζ`` over the non-dominant poles; negative when
            any is in the right half plane.
        """
        non_dominant = sorted(self._poles, key=abs)[1:]
        return float(min((-p.real / abs(p) for p in non_dominant if abs(p) > 0),
                         default=1.0))


# ---------------------------------------------------------------------------
# Internals: building the circuit
# ---------------------------------------------------------------------------


def _floored(stages):
    """``stages`` with each output conductance floored at ``1e-9·gm``: a zero
    one would make the DC gain infinite, and the floor keeps it finite
    without moving anything near crossover.

    :param stages: The gain stages (:class:`SmallSignalStage`), input pair
        first.
    :returns: The same stages as a tuple, each output conductance ``g`` at
        least ``1e-9`` times its ``gm``, in A/V.
    """
    return tuple(s._replace(g=max(s.g, 1e-9 * s.gm)) for s in stages)


def _half_circuit(net, drive, scheme, stages, caps_f, cl_f, mirror_pole_hz,
                  buffer, comp_r):
    """Add one half circuit to ``net``, wired as ``scheme`` describes.

    :param net: The :class:`~.nodal.Network` to add to.
    :param drive: The input pair's transconductance for this half in A/V
        (signed; half of ``gm1`` per side when fully differential).
    :param scheme: The :class:`CompensationScheme` to wire.
    :param stages: Floored stages, input pair first; the first's ``gm`` is
        replaced by ``drive``.
    :param caps_f: Each compensation cap in F, in ``scheme.cap_nodes`` order.
    :param cl_f: Load capacitance in F.
    :param mirror_pole_hz: Pole in Hz of the non-inverting stage's current
        mirror, or ``None`` when it has none.
    :param buffer: The output :class:`Buffer`, or ``None``.
    :param comp_r: Resistor in Ω in series with each cap (``0.0`` for a bare
        cap), in ``scheme.cap_nodes`` order.
    :returns: ``(first-stage node, node carrying CL)``.
    """
    first, *later = stages
    nodes = [net.input_stage(drive, first.g, first.c)]
    for s, inverting in zip(later, scheme.inverting):
        nodes.append(net.stage(nodes[-1], s.gm, s.g, s.c, inverting=inverting,
                               pole_hz=s.pole_hz if inverting else mirror_pole_hz))
    for (start, end), c_f, r_ohm in zip(scheme.cap_nodes, caps_f, comp_r):
        net.branch(nodes[start], nodes[end], c_f, r_ohm)
    return nodes[0], net.load(nodes[-1], cl_f, buffer)


def _amplifier_network(scheme, stages, caps_f, cl_f, mirror_pole_hz, buffer,
                       comp_r, cmfb):
    """Nodal equations of an amplifier wired as ``scheme`` (``Vin = 1``).

    ``stages`` are floored; every parameter is as for
    :class:`OpenLoopResponse`, whose docstring also says how one or two
    halves in ``comp_r`` are built and coupled.

    :param scheme: The :class:`CompensationScheme` to wire.
    :param stages: Floored stages, input pair first.
    :param caps_f: Each compensation cap in F, in ``scheme.cap_nodes`` order.
    :param cl_f: Load capacitance in F.
    :param mirror_pole_hz: Pole in Hz of the non-inverting stage's current
        mirror, or ``None`` when it has none.
    :param buffer: The output :class:`Buffer`, or ``None``.
    :param comp_r: Per half, the resistor in Ω in series with each cap
        (``0.0`` for a bare cap); one entry single-ended, two fully
        differential.
    :param cmfb: ``(gm_c, pole_hz)`` of the common-mode feedback, in A/V and
        Hz, or ``None`` without one.
    :returns: ``(G, C, b, out)``; ``out`` is the output node, or the ``(p, n)``
        pair of nodes.
    """
    net = Network()
    gm1 = stages[0].gm

    def half(drive, r):
        """Add one half of the amplifier to the network.

        :param drive: The input pair's transconductance for this half in
            A/V, signed.
        :param r: The resistor in Ω in series with each of this half's caps.
        :returns: ``(first-stage node, node carrying CL)``.
        """
        return _half_circuit(net, drive, scheme, stages, caps_f, cl_f,
                             mirror_pole_hz, buffer, r)
    if len(comp_r) == 1:
        _v1, out = half(gm1, comp_r[0])
        return (*net.matrices(), out)
    (v1p, op), (v1n, on) = half(gm1 / 2.0, comp_r[0]), half(-gm1 / 2.0, comp_r[1])
    if cmfb:
        gm_c, pole_hz = cmfb
        m = net.node()
        net.vccs(m, op, -0.5)
        net.vccs(m, on, -0.5)
        net.conductance(m, None, 1.0)
        if pole_hz:
            net.cap(m, None, 1.0 / (2.0 * math.pi * pole_hz))
        net.vccs(v1p, m, -gm_c)
        net.vccs(v1n, m, -gm_c)
    return (*net.matrices(), (op, on))
