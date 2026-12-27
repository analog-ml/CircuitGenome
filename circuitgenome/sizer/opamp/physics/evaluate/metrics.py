"""Performance metrics and spec margins of a sized circuit.

:func:`evaluate_metrics` is pure algebra: it touches no device, technology or
device model.  Gain, GBW, phase margin and slew rate come from the
:class:`~.stage_chain.StageChain` a sizer built
(:func:`~.stage_chain.build_stage_chain`); CMRR and PSRR, power and output
swing from three readings the sizer takes off the sized circuit and passes in
-- :func:`~.supply.vdd_supply_currents`,
:func:`~.swing.output_swing_headroom` and :func:`rejection_db`.  Both sizers
reach it the same way, through :func:`evaluate_sizing`, which takes those
readings and passes them in.
"""
from __future__ import annotations

from ...models import OPAMP_METRIC, SizingSpec
from ....models import TransistorSizing
from ....devices.device_model import DeviceModel
from ..extract.rejection import (
    circuit_rejection_db,
    closed_form_conductances,
    reports_nodal_rejection,
)
from ..extract.stage_chain import StageChain
from ..extract.supply import vdd_supply_currents
from ..extract.swing import output_swing_headroom
from ..structure.circuit_view import CircuitView
from ..loop import open_loop_response as olr
from ..loop.compensation import Amplifier
from . import closed_forms


def _loop_stages(chain: StageChain, gm1_loop: float,
                 n: int) -> tuple[olr.SmallSignalStage, ...]:
    """The chain's first ``n`` stages as the open-loop model sees them: each
    stage's gm (``gm1_loop`` for the input pair), output conductance,
    output-node capacitance and cascode pole.

    :param chain: The stage chain.
    :param gm1_loop: The input pair's transconductance as the loop sees it,
        in A/V.
    :param n: How many stages to take, counted from the input.
    :returns: One :class:`~.open_loop_response.SmallSignalStage` per stage,
        input first; a stage with no finite output resistance gets an output
        conductance of ``0``.
    """
    s = chain.stages[:n]
    gms = (gm1_loop, *(st.gm for st in s[1:]))
    return tuple(olr.SmallSignalStage(gm, 1.0 / st.rout if st.rout < float("inf") else 0.0,
                                      st.node_cap_f, st.pole_hz)
                 for gm, st in zip(gms, s))


def open_loop_gbw_pm(chain: StageChain, gm1_loop: float, cc_f: float,
               cc2_f: float | None, cl_f: float) -> tuple[float | None, float | None]:
    """``(GBW, PM)`` of a compensated chain from its open-loop model,
    solved the way its compensation scheme is read
    (:meth:`~.compensation.CompensationRules.solve`).

    The chain's scheme (:attr:`~.stage_chain.StageChain.compensation`) says
    how its stages and caps are wired, which stage's current mirror adds a
    pole and what each series resistor is sized against.  A
    fully-differential chain's halves are solved together, coupled by the
    CMFB.

    :param chain: The stage chain; a three-stage one when ``cc2_f`` is given.
    :param gm1_loop: The input pair's transconductance as the loop sees it,
        in A/V.
    :param cc_f: Outer compensation cap in F; on a two-stage chain the
        second stage's gate-drain capacitance is added to it
        (:attr:`~.stage_chain.StageChain.miller_cgd_f`).
    :param cc2_f: Inner compensation cap in F, ``None`` on a two-stage chain.
    :param cl_f: Load capacitance in F.
    :returns: ``(GBW in Hz, phase margin in °)``; either is ``None`` when the
        gain never reaches 0 dB.
    """
    rules = chain.compensation
    caps_f = (cc_f, cc2_f)[:len(rules.loop.cap_nodes)]
    if len(caps_f) == 1:           # the second stage's Cgd sits across Cc
        caps_f = (cc_f + chain.miller_cgd_f,)
    loop = rules.solve(Amplifier(
        stages=_loop_stages(chain, gm1_loop, len(caps_f) + 1), caps_f=caps_f,
        cl_f=cl_f, mirror_pole_hz=chain.mirror_pole_hz,
        buffer=chain.output_buffer, comp_resistors=chain.comp_resistors,
        cmfb=chain.cmfb_coupling))
    return loop.gbw_hz, loop.phase_margin_deg


def _slew_rate(chain: StageChain, cc_f: float, cc2_f: float | None,
               cl_f: float) -> float | None:
    """Slew rate: the slowest node, each charged by the one current that feeds it.

    A large step drives every stage into its current limit at once, and the
    output can move no faster than the slowest of these (``I / C``,
    :func:`~.closed_forms.slew_rate_vps`).  Which cap loads which stage comes
    from the scheme's wiring (``compensation.loop.cap_nodes``, from
    :attr:`~.stage_chain.StageChain.compensation`):

    * the first stage steering its share of the tail current (its ``ids``)
      into the outer Miller cap;
    * the last gain stage's quiescent current into every cap on its output
      node -- the Miller caps whose far end is there, plus ``CL`` unless a
      follower sits behind it;
    * a later stage's quiescent current into a cap that starts at its
      output: nested Miller's ``Cc2``, from the second stage to the output
      (reversed nested Miller's ``Cc2`` starts at the first-stage output and
      ends off the output, so it adds no limit);
    * a follower output stage's bias current into ``CL``.

    A limit whose stage current is unknown (``0``) is skipped.

    :param chain: The stage chain.
    :param cc_f: Outer compensation cap in F.
    :param cc2_f: Inner compensation cap in F, ``None`` (or ``0``) without one.
    :param cl_f: Load capacitance in F.
    :returns: The slew rate in V/s, or ``None`` when no stage current is
        known.
    """
    s = chain.stages
    wiring = chain.compensation.loop
    output_stage = len(wiring.inverting)
    caps = [(start, end, c_f)
            for (start, end), c_f in zip(wiring.cap_nodes, (cc_f, cc2_f)) if c_f]
    c_out = sum(c_f for _start, end, c_f in caps if end == output_stage)
    if chain.buffer_ids is None:
        c_out += cl_f
    limits = [(s[0].ids, cc_f), (s[-1].ids, c_out)]
    limits += [(s[start].ids, c_f) for start, _end, c_f in caps if start > 0]
    if chain.buffer_ids is not None:
        limits.append((chain.buffer_ids, cl_f))
    rates = [closed_forms.slew_rate_vps(i, c) for i, c in limits if i > 0]
    return min(rates) if rates else None


def _closed_form_rejection_db(
    chain: StageChain, gd_tail: float, gd_output_load: float,
) -> tuple[float | None, float | None]:
    """Closed-form ``(CMRR, PSRR+)`` in dB.

    CMRR is the raw pair ``gm`` against the tail's finite conductance
    (:func:`~.closed_forms.cmrr_db`).  PSRR+ is the output-driving stage's
    ``gm`` against its load's (:func:`~.closed_forms.psrr_db_approx`): the
    second stage's, or on a single-stage chain the pair's as the loop sees it
    (``k_fs`` applied).

    :param chain: the stage chain, read for those two ``gm``.
    :param gd_tail: tail-source output conductance in A/V.
    :param gd_output_load: output conductance in A/V of the load branch on the
        output-driving stage's output node.
    :returns: ``(cmrr_db, psrr_db)``; an entry is ``None`` when its ``gm`` or
        its conductance is not positive.
    """
    stages = chain.stages
    gm1 = stages[0].gm if stages else 0.0
    gm_out = stages[1].gm if len(stages) > 1 else chain.k_fs * gm1
    return (closed_forms.cmrr_db(gm1, gd_tail)
            if gm1 > 0 and gd_tail > 0 else None,
            closed_forms.psrr_db_approx(gm_out, gd_output_load)
            if gm_out > 0 and gd_output_load > 0 else None)


def rejection_db(
    view: CircuitView,
    sizing: dict[str, TransistorSizing],
    model: DeviceModel,
    spec: SizingSpec,
    chain: StageChain,
    *,
    gd_load_r: float = 0.0,
    resistor_ohms: dict[str, float] | None = None,
    bias_aware: bool = False,
    gd_tail_override: float | None = None,
) -> tuple[float | None, float | None]:
    """``(CMRR, PSRR+)`` of a sized circuit in dB.

    Most single-ended amplifiers (:func:`~.rejection.reports_nodal_rejection`)
    get a DC nodal solve of the whole circuit, which follows each topology's
    own common-mode and supply paths (:func:`~.rejection.circuit_rejection_db`,
    issue #290).  It always reads every device at its own bias, with the
    output pinned at Vcm: the only sizing decision it feeds is a CMRR
    target's, which judges each re-size on this same reported CMRR
    (:func:`~.cmrr.lift_nodal_cmrr`, issue #296), and the output-side drain's
    level is what sets a mirror-loaded pair's rejection.

    The others keep the closed forms (:func:`_closed_form_rejection_db`): a
    fully-differential amplifier, whose rejection is set by device mismatch,
    and a telescopic cascode load, until the level estimate can see its drain
    imbalance (the follow-up in issue #290).

    :param view: the circuit, by slot.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model.
    :param spec: the spec, read for the rail voltages and the input common
        mode.
    :param chain: the circuit's stage chain; the closed forms read their
        ``gm`` from it.
    :param gd_load_r: the first-stage load resistor's conductance in A/V,
        ``0.0`` without one.
    :param resistor_ohms: the sized ``{ref: Ω}`` map, or ``None``.
    :param bias_aware: read a single stage's load for the closed-form PSRR+ at
        each device's own bias; pass what the chain was built with.
    :param gd_tail_override: ``1/R`` of a resistor tail in A/V, or ``None``.
        It stands in for the tail conductance of the closed-form CMRR only
        when the circuit has no transistor tail: the two are mutually
        exclusive.
    :returns: ``(cmrr_db, psrr_db)``; an entry is ``None`` when it cannot be
        read.
    """
    slot_transistors = view.slot_transistors
    if reports_nodal_rejection(slot_transistors):
        return circuit_rejection_db(
            view, view.mosfets,
            slot_transistors.get("input_pair", []), sizing, model, spec,
            resistor_ohms or {}, gd_load_r)
    gd_tail, gd_output_load = closed_form_conductances(
        view, sizing, model, spec, gd_load_r=gd_load_r,
        resistor_ohms=resistor_ohms, bias_aware=bias_aware)
    if not gd_tail > 0.0 and gd_tail_override and gd_tail_override > 0.0:
        gd_tail = gd_tail_override
    return _closed_form_rejection_db(chain, gd_tail, gd_output_load)


def evaluate_metrics(
    chain: StageChain,
    spec: SizingSpec,
    *,
    supply_currents: tuple[float, ...] = (),
    swing_headroom: tuple[float | None, float | None] = (None, None),
    rejection: tuple[float | None, float | None] = (None, None),
    gain_measurable: bool = True,
) -> tuple[dict[str, float], dict[str, float]]:
    """Return ``(metrics, margins)`` for a sized circuit against ``spec``.

    The keys, and which spec field constrains each, are the rows of
    :data:`~circuitgenome.sizer.opamp.models.OPAMP_METRICS`.  A margin is present
    only when the spec constrains that metric, and is always signed so
    **positive means the spec is met**.  A metric that
    cannot be supported (no compensation cap, a railed operating point, an
    absent stage, a mirror pole that cannot be placed, a reading that is
    ``None``) is omitted rather than reported as zero.

    Stage count picks the compensation regime, not the metric set: single- and
    multi-stage chains alike report gain, GBW, phase margin and slew rate
    (issue #221).

    One documented exception survives: a single stage whose load is a resistor
    reports no ``phase_margin_deg``, because in this model it has no
    non-dominant pole to place -- see :func:`~.stage_chain._mirror_pole_hz`
    for why that is a deliberate omission rather than a gap (issue #228).

    :param chain: the stage chain: gain, GBW, phase margin and slew rate are
        computed from it.
    :param spec: the spec the margins are measured against.
    :param supply_currents: quiescent current in A of each element drawing
        from ``vdd!`` (:func:`~.supply.vdd_supply_currents`); power is their
        sum across the supply.
    :param swing_headroom: ``(below_vdd, above_vss)`` in V, how close the
        output can get to each rail (:func:`~.swing.output_swing_headroom`);
        an entry that is ``None`` is not reported.
    :param rejection: ``(cmrr_db, psrr_db)`` of the sized circuit
        (:func:`rejection_db`); an entry that is ``None`` is not reported.
    :param gain_measurable: ``False`` when the DC operating point the
        small-signal formulas sit on does not exist, so every gain-derived
        metric (gain, GBW, phase margin, CMRR, PSRR) is withheld rather than
        reported optimistically (issue #148).
    :returns: ``(metrics, margins)``, each keyed by metric name.
    """
    metrics: dict[str, float] = {}
    margins: dict[str, float] = {}

    def _record(key: str, value: float) -> None:
        """Report ``value`` under ``key``, with its margin when the spec
        constrains that metric (:meth:`~.models.MetricDef.margin`).

        :param key: the metric's name, a key of ``OPAMP_METRIC``
            (``"gain_db"``, ``"gbw_hz"``, ...).
        :param value: the metric's value, in that metric's own unit.
        """
        metrics[key] = value
        margin = OPAMP_METRIC[key].margin(value, spec)
        if margin is not None:
            margins[key] = margin

    stages = chain.stages
    k_fs = chain.k_fs
    gm1 = stages[0].gm if stages else 0.0
    # k_fs is the transconductance the Miller loop and the first stage's gain
    # actually see.
    gm1_loop = k_fs * gm1
    # Stages contribute gain only up to the first one with no finite output
    # resistance — beyond that the cascade product is not defined.
    usable = 0
    while usable < len(stages) and stages[usable].rout < float("inf"):
        usable += 1

    # --- Gain ---
    # An un-derated single-point upper bound: the naive per-stage cascade
    # product with no efficiency derate (#155).  It over-estimates multi-stage
    # DC gain and is not open-loop-measurable above closed_forms.OPEN_LOOP_GAIN_CEILING_DB;
    # callers surface that via SizingResult.open_loop_gain_measurable.
    if gain_measurable and usable:
        stage_gains = [s.gm * s.rout for s in stages[:usable]]
        stage_gains[0] *= k_fs
        if chain.output_buffer is not None:   # a follower passes a little under 1
            buffer = chain.output_buffer
            stage_gains.append(buffer.gm / (buffer.gm + buffer.g))
        if all(g > 0 for g in stage_gains):
            _record("gain_db", closed_forms.open_loop_gain_db(stage_gains))

    # --- GBW, phase margin, slew rate ---
    # Two compensation regimes, deliberately not sharing a formula (#221).  A
    # multi-stage chain is Miller-compensated: the dominant pole is at Cc and
    # the non-dominant one at the output.  A single-stage OTA is *load*
    # compensated: CL itself sets the dominant pole and the non-dominant one is
    # the mirror node.  The roles of CL and the internal node are exchanged
    # between them, so each regime gets its own branch.
    cc_f = (chain.cc_pf * 1e-12) if chain.cc_pf else None
    cc2_f = (chain.cc2_pf * 1e-12) if chain.cc2_pf else None
    if cc_f and len(stages) > 1 and gm1 > 0:
        if gain_measurable:
            # GBW and phase margin both come off the amplifier's open-loop
            # model (issue #274); a chain without one, or a loop
            # that never reaches 0 dB, falls back to gm1/(2π·Cc) behind the
            # output follower's gain.
            buffer = chain.output_buffer
            fol_gain = buffer.gm / (buffer.gm + buffer.g) if buffer else 1.0
            gm2 = stages[1].gm
            gbw = pm = None
            if len(stages) > 2 and gm2 > 0 and stages[2].gm > 0 and cc2_f:
                gbw, pm = open_loop_gbw_pm(chain, gm1_loop, cc_f, cc2_f, spec.cl)
            elif len(stages) == 2 and gm2 > 0:
                gbw, pm = open_loop_gbw_pm(chain, gm1_loop, cc_f, None, spec.cl)
            elif gm2 > 0:   # a three-stage chain with no Cc2 or no third stage
                pm = closed_forms.phase_margin_two_stage_deg(gm1_loop, gm2, cc_f, spec.cl)
            _record("gbw_hz", gbw or closed_forms.unity_gain_bw(gm1_loop, cc_f, gain=fol_gain))
            if pm is not None:
                _record("phase_margin_deg", pm)

        # Slew is set by bias currents and caps alone, so a railed small-signal
        # operating point does not invalidate it (#148 gates only gain-derived
        # metrics).
        slew = _slew_rate(chain, cc_f, cc2_f, spec.cl)
        if slew is not None:
            _record("slew_rate_vps", slew)
    elif len(stages) == 1 and gm1 > 0 and spec.cl > 0:
        # Load-compensated: every equation above still applies with CL in the
        # place of Cc, because CL is what the tail current drives and what sets
        # the dominant pole.  Phase margin is the exception -- it needs the
        # mirror pole, which the chain reports only when it can be placed.
        if gain_measurable:
            gbw = closed_forms.unity_gain_bw(gm1_loop, spec.cl)
            _record("gbw_hz", gbw)
            if chain.mirror_pole_hz:
                _record("phase_margin_deg",
                        closed_forms.phase_margin_single_stage_deg(
                            gbw, chain.mirror_pole_hz))

        if stages[0].ids > 0:
            _record("slew_rate_vps",
                    closed_forms.slew_rate_vps(stages[0].ids, spec.cl))

    # --- Power (always available; a railed output still burns current) ---
    _record("power_w",
            closed_forms.quiescent_power(spec.vdd, spec.vss, list(supply_currents)))

    # --- Output swing: each rail minus the output's headroom to it ---
    head_hi, head_lo = swing_headroom
    if spec.output_swing_max_v is not None and head_hi is not None:
        _record("output_swing_max_v", spec.vdd - head_hi)
    if spec.output_swing_min_v is not None and head_lo is not None:
        _record("output_swing_min_v", spec.vss + head_lo)

    # --- CMRR and PSRR ---
    if gain_measurable:
        for key, value in zip(("cmrr_db", "psrr_db"), rejection):
            if value is not None:
                _record(key, value)

    return metrics, margins


def evaluate_sizing(
    view: CircuitView,
    sizing: dict[str, TransistorSizing],
    model: DeviceModel,
    spec: SizingSpec,
    chain: StageChain,
    *,
    gd_load_r: float = 0.0,
    resistor_ohms: dict[str, float] | None = None,
    bias_aware: bool = False,
    gd_tail_override: float | None = None,
    gain_measurable: bool = True,
) -> tuple[dict[str, float], dict[str, float]]:
    """``(metrics, margins)`` of a sized circuit, the way both sizers read them.

    Takes the supply currents (:func:`~.supply.vdd_supply_currents`), the
    output's headroom to each rail (:func:`~.swing.output_swing_headroom`)
    and the rejection (:func:`rejection_db`) off the sized circuit, and hands
    them with ``chain`` to :func:`evaluate_metrics`.  The keyword arguments
    after ``gd_load_r`` are the ones only the gm/Id sizer sets.

    :param view: the circuit, by slot.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model.
    :param spec: the spec the margins are measured against.
    :param chain: the circuit's stage chain.
    :param gd_load_r: the first-stage load resistor's conductance in A/V,
        ``0.0`` without one.
    :param resistor_ohms: the sized ``{ref: Ω}`` map, or ``None``.
    :param bias_aware: read a single stage's load for the closed-form PSRR+ at
        each device's own bias; pass what the chain was built with.
    :param gd_tail_override: ``1/R`` of a resistor tail in A/V, or ``None``
        (:func:`rejection_db`).
    :param gain_measurable: ``False`` to withhold every gain-derived metric
        (:func:`evaluate_metrics`).
    :returns: ``(metrics, margins)``, each keyed by metric name.
    """
    return evaluate_metrics(
        chain, spec,
        supply_currents=vdd_supply_currents(view, sizing),
        swing_headroom=output_swing_headroom(view, sizing, model, spec),
        rejection=rejection_db(
            view, sizing, model, spec, chain,
            gd_load_r=gd_load_r, resistor_ohms=resistor_ohms,
            bias_aware=bias_aware, gd_tail_override=gd_tail_override),
        gain_measurable=gain_measurable)
