"""The small-signal chain a solved sizing presents to metric evaluation.

Between "here is a circuit with W/L on every device" and "here is its gain and
phase margin" sits one small vocabulary: per-stage transconductance and output
resistance, plus what CMRR/PSRR need -- a nodal solve of the whole circuit
for most single-ended amplifiers, a pair of node conductances for the rest.
This module
owns that vocabulary (:class:`StageChain`) and the extraction that produces it
from a solved sizing (:func:`build_stage_chain`), so
:mod:`~circuitgenome.sizer.physics.evaluate.metrics` can be pure algebra over
the chain.

:func:`build_stage_chain` reads each part of the chain through the module that
knows it: output resistances from :func:`~.rout.node_rout`, CMRR and PSRR from
:mod:`~.extract.rejection`, the common-mode feedback from :mod:`.cmfb_coupling`,
the output swing from :mod:`~.extract.swing`, the supply current from
:mod:`.supply`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec, TransistorSizing
from ..devices.device_model import DeviceModel
from ..loop.compensation import CompensationRules, rules_for
from ..loop.open_loop_response import Buffer
from ..loop.rnmc import RNMC
from ..structure.circuit_view import CircuitView
from ..structure.conventions import (
    OUTPUT_STAGE_ORDER,
    RAILS,
    SECOND_STAGE_ORDER,
    THIRD_STAGE_ORDER,
    first_present_devices,
    is_fully_differential,
    is_signal_device,
)
from ..structure.recognition import (
    first_stage_gain_factor,
    mirror_reference,
    output_follower,
    signal_path_nets,
    single_ended_output_net,
    tail_drain_net,
)
from .cmfb_coupling import cmfb_coupling
from .node_levels import estimate_node_levels
from .rejection import circuit_rejection_db, reports_nodal_rejection
from .rout import devices_by_drain, looking_in_drain, node_rout, source_degeneration_r
from .supply import vdd_supply_currents
from .swing import output_swing_headroom

# ---------------------------------------------------------------------------
# The chain
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Stage:
    """One gain stage's small-signal contribution.

    :param gm: signal-device transconductance in A/V, gm-ceiling clamped.
    :param rout: output resistance in Ω at the stage's output node.
    :param ids: the stage's quiescent current in A -- the input pair's tail
        current for the first stage, the signal device's drain current for a
        gain stage.  It is the most current the stage can push into its output
        node's capacitance, so it sets the stage's slew limit.
    """
    gm: float
    rout: float
    ids: float = 0.0


@dataclass(frozen=True)
class StageChain:
    """Everything metric evaluation needs from a solved sizing.

    :param stages: one :class:`Stage` per *gain* stage, input pair first (a
        follower ``output_stage`` has A ≈ 1 and is deliberately absent).
    :param k_fs: first-stage gain/transconductance factor — ``0.5`` for a
        single-ended tap without a mirror load, else ``1.0``.  Applies to the
        first stage's gain and to its role in GBW/PM, **not** to the raw ``gm``
        CMRR uses.
    :param gd_tail: tail-source output conductance in A/V (CMRR of a chain
        without ``se_rejection_db``).
    :param gd_output_load: output conductance in A/V of the load branch on the
        output-driving stage's output node (PSRR of a chain without
        ``se_rejection_db``) — the second stage's load on a multi-stage chain,
        the first stage's own load on a single-stage one.  Cascode-aware on a
        single stage, and ``1/R`` for a resistor load, so every load family
        reports it (issue #228).
    :param se_rejection_db: a single-ended amplifier's ``(cmrr_db, psrr_db)``
        from a DC nodal solve of the whole circuit (:func:`~.rejection._se_rejection_db`),
        either entry ``None`` when the solve has none.  ``None`` keeps the
        ``gd_tail``/``gd_output_load`` closed forms: on a fully-differential
        chain, whose rejection is set by device mismatch, and on a telescopic
        cascode load (:func:`~.recognition.telescopic_cascode_load`), kept on the closed
        form until the level estimate can see its drain imbalance -- see the
        follow-up in issue #290.
    :param mirror_pole_hz: current-mirror node pole in Hz, ``None`` when the
        chain has no mirror load or the tech supplies no ``cox`` — see
        :func:`_mirror_pole_hz` for the single-stage load family (resistor
        loads) that deliberately lands there.  The first non-dominant pole of
        a **load**-compensated single-stage OTA, so it sets that topology's
        phase margin; a Miller-compensated chain has its own non-dominant pole
        at the output and ignores this one.
    :param cc_pf: Miller compensation cap, ``None`` when uncompensated.
    :param cc2_pf: second compensation cap (three-stage), ``None`` otherwise.
    :param supply_currents: quiescent current in A of each element drawing
        from ``vdd!`` (power; :func:`~.supply.vdd_supply_currents`).
    :param swing_headroom: ``(below_vdd, above_vss)`` in V -- how close the
        output can get to each rail (output swing), either entry ``None`` when
        it cannot be placed.  The second stage's ``Vdsat`` per polarity, or,
        behind a follower ``output_stage``, the follower's level shift on top
        of its driving stage; a DDA CMFB's sense range can bind instead
        (:func:`~.swing.output_swing_headroom`).
    :param gain_measurable: ``False`` when the DC operating point the
        small-signal formulas sit on does not exist, so every gain-derived
        metric is withheld rather than reported optimistically (issue #148).
    :param compensation_scheme: the template's three-stage compensation
        (``topology.config["compensation_scheme"]``), or ``None``;
        :attr:`compensation` turns it into the scheme's rules.
    :param node_caps_f: capacitance in F on each gain stage's output node,
        input pair first -- two entries on a two-stage chain, three on a
        three-stage one.  The inner entries are the gates of every device
        gated there; the second-stage output's is mostly the third stage's
        wide input gate, comparable to ``Cc2``.  The last is the last gain
        stage's output behind an output buffer -- the follower's gate net,
        its gates (the follower's own aside: ``output_buffer`` models it) plus
        the drain junctions on it, nearly all that node carries (issue #266)
        -- and ``0.0`` without one, where ``CL`` dwarfs it.  The open-loop
        model's GBW and phase margin read it.
    :param second_stage_mirror_pole_hz: current-mirror node pole of a
        non-inverting second stage (nested Miller) in Hz, ``None`` when it
        has no mirror.
    :param third_stage_mirror_pole_hz: current-mirror node pole of a
        non-inverting third stage (RNMC) in Hz, ``None`` when it has no mirror.
    :param output_buffer: ``(gm, cgs, g_out)`` of a source-follower output
        buffer (:class:`~.open_loop_response.Buffer`, :func:`_output_buffer`): the
        last gain stage then drives the follower's gate and ``CL`` sits on
        the follower's output; ``None`` without one.  Its gain
        ``gm/(gm + g_out)`` scales the GBW; RNMC's open-loop model also reads its
        ``cgs`` and output pole.
    :param comp_resistors: per half of the amplifier (one entry
        single-ended, ``_p`` then ``_n`` fully differential), whether its
        outer Miller branch and, three-stage, its inner ``Cc2`` branch have a
        series resistor (a nulling or indirect compensation variant).  The
        halves can differ (issues #266, #269).
    :param cmfb_coupling: ``(gm_c, pole_hz)`` of a fully-differential
        amplifier's common-mode feedback (:func:`~.cmfb_coupling.cmfb_coupling`): it couples
        halves whose compensation differs in the two-stage and nested-Miller
        open-loop models; ``None`` without a CMFB.
    :param k_slew: fraction of the tail current the first stage can steer into
        its output node -- ``1.0`` when a current-mirror load collects both
        halves of a single-ended pair, ``0.5`` without a mirror or per side of
        a fully-differential pair (the side swings from half the tail to all
        or none of it).
    :param buffer_ids: bias current in A of a source-follower output stage,
        which alone charges ``CL`` behind it; ``None`` without one.
    """
    stages: tuple[Stage, ...]
    k_fs: float = 1.0
    gd_tail: float = 0.0
    gd_output_load: float = 0.0
    se_rejection_db: tuple[float | None, float | None] | None = None
    mirror_pole_hz: float | None = None
    cc_pf: float | None = None
    cc2_pf: float | None = None
    supply_currents: tuple[float, ...] = ()
    swing_headroom: tuple[float | None, float | None] = (None, None)
    gain_measurable: bool = True
    compensation_scheme: str | None = None
    node_caps_f: tuple[float, ...] = ()
    second_stage_mirror_pole_hz: float | None = None
    third_stage_mirror_pole_hz: float | None = None
    output_buffer: Buffer | None = None
    comp_resistors: tuple[tuple[bool, bool], ...] = ()
    cmfb_coupling: tuple[float, float | None] | None = None
    k_slew: float = 1.0
    buffer_ids: float | None = None

    @property
    def compensation(self) -> CompensationRules:
        """The rules of the chain's compensation scheme, from its
        ``compensation_scheme`` and number of gain stages
        (:func:`~.compensation.rules_for`).

        :raises ValueError: for a three-stage chain whose scheme is missing
            or unknown."""
        return rules_for(self.compensation_scheme, len(self.stages))

    def withheld(self) -> StageChain:
        """Mark the small-signal operating point as non-existent (issue #148)."""
        return replace(self, gain_measurable=False)

    def with_first_stage_gm(self, factor: float) -> StageChain:
        """Scale the input pair's ``gm`` (source degeneration: ``1/(1+gm·R)``)."""
        if not self.stages or factor == 1.0:
            return self
        head = replace(self.stages[0], gm=self.stages[0].gm * factor)
        return replace(self, stages=(head,) + self.stages[1:])

    def with_tail_conductance(self, gd_tail: float) -> StageChain:
        """Set the tail conductance a non-MOSFET tail contributes (CMRR).

        Only takes effect when the device walk found no tail stack: a resistor
        tail and a transistor tail are mutually exclusive.
        """
        if self.gd_tail > 0.0 or gd_tail <= 0.0:
            return self
        return replace(self, gd_tail=gd_tail)

    def with_output_loading(self, gd_extra: float) -> StageChain:
        """Add ``gd_extra`` A/V at the load-driving stage's output node.

        A resistive-sense CMFB averager loads the fully-differential output;
        ``rout`` of the last gain stage drops accordingly.
        """
        if not self.stages or gd_extra <= 0.0:
            return self
        last = self.stages[-1]
        if last.rout == float("inf"):
            return self
        loaded = replace(last, rout=1.0 / (1.0 / last.rout + gd_extra))
        return replace(self, stages=self.stages[:-1] + (loaded,))


# ---------------------------------------------------------------------------
# Extraction
# ---------------------------------------------------------------------------


def _mirror_pole_hz(load_devs: list[Device], mosfets: list[Device],
                   model, sizing) -> float | None:
    """Current-mirror node pole in Hz: ``gm / (2π·ΣCgs)``.

    The mirror's reference device (:func:`~.recognition.mirror_reference`)
    gives its gate node a resistance of ``1/gm``.  ``ΣCgs`` adds up every
    sized device gated by that node, the reference included.

    Returns ``None`` when the pole cannot be placed: the load has no mirror
    (e.g. resistors), the reference device is unsized, or the technology gives
    no ``cox``.  A single-stage OTA then reports no phase margin, on purpose:
    with only one pole the formula would give 90° for every sizing and pass
    any spec (issue #228).

    Derivation: :doc:`/theory/single_stage_phase_margin`.
    """
    ref = mirror_reference(load_devs)
    if ref is None:
        return None
    diode, net = ref
    s = sizing.get(diode.ref)
    if s is None:
        return None
    gm = model.gm(diode.type, s.w_um, s.l_um, s.ids_a)
    c_f = 0.0
    for d in mosfets:
        sd = sizing.get(d.ref)
        if sd is not None and d.terminals.get("g") == net:
            c_f += model.cgs(d.type, sd.w_um, sd.l_um)
    if gm <= 0.0 or c_f <= 0.0:
        return None
    return gm / (2.0 * math.pi * c_f)


def _output_buffer(slot_transistors: dict[str, list[Device]], model,
                   sizing, spec: SizingSpec) -> Buffer | None:
    """The source-follower output buffer, or ``None`` without one.

    ``gm``/``cgs`` are the follower device's (the one gated by the signal);
    ``g_out`` (its ``g``) sums the other conductances on its output node: every
    output-stage device's ``gds``, plus the follower's body transconductance
    when its bulk sits on a rail rather than on its source.  The source is
    the amplifier output, which the feedback holds at ``spec.vcm``; there an
    NMOS follower's ``gmb`` is ~13 % of its ``gm`` on GF180, so its gain
    ``gm/(gm + g_out)`` is ~0.88, not 1 (issue #274).
    """
    devs = first_present_devices(slot_transistors, OUTPUT_STAGE_ORDER)
    fol = next((d for d in devs if is_signal_device(d) and d.ref in sizing), None)
    if fol is None:
        return None
    s = sizing[fol.ref]
    g_out = sum(model.gds(d.type, sizing[d.ref].w_um, sizing[d.ref].l_um,
                          sizing[d.ref].ids_a)
                for d in devs if d.ref in sizing)
    bulk = fol.terminals.get("b")
    if bulk in RAILS and bulk != fol.terminals.get("s"):
        g_out += model.gmb(fol.type, s.w_um, s.l_um, s.ids_a,
                           abs(spec.vcm - spec.rail_v(bulk)))
    return Buffer(model.gm(fol.type, s.w_um, s.l_um, s.ids_a),
                  model.cgs(fol.type, s.w_um, s.l_um), g_out)


def build_stage_chain(
    view: CircuitView,
    sizing: dict[str, TransistorSizing],
    model: DeviceModel,
    spec: SizingSpec,
    *,
    cc_pf: float | None = None,
    cc2_pf: float | None = None,
    gd_load_r: float = 0.0,
    resistor_ohms: dict[str, float] | None = None,
    bias_aware: bool = False,
) -> StageChain:
    """Extract the :class:`StageChain` from a solved sizing.

    ``gd_load_r`` is the first-stage load resistor's conductance in A/V; it
    loads the first stage's output node, which ``node_rout`` — a walk over
    MOSFETs — cannot see.  ``resistor_ohms`` is the sized ``{ref: Ω}`` map;
    the walk reads the input pair's degeneration resistors out of it so a
    degenerated pair gets its ``ro·(1+gm·R)`` boost (issue #226).

    The input pair's source is treated as an AC ground so the pair contributes
    ``ro`` rather than a tail-degenerated cascode — or ``ro·(1+gm·R)`` when it
    reaches that ground through a degeneration resistor.  That net is the tail
    node only for a plain pair; a source-degenerated one reaches its tail
    through a resistor, which :func:`~.recognition.tail_drain_net` hops for the
    closed-form CMRR conductance (issue #224).  The first stage's
    output is the *next* stage's signal gate, not the pair's drain: on a
    folded cascode those are different nets.  With no next stage the output node is resolved structurally
    instead — again not the pair's drain, for the same reason (issue #228).

    ``bias_aware`` reads the first stage's output-resistance walk (its
    ``rout``) at each device's own quiescent ``Vds`` and ``Vsb``, estimated by
    :func:`~.node_levels.estimate_node_levels` from the rails and the input
    common mode (issue #273).  That is where the cascode stacks are.  The
    amplifier output is deliberately left unpinned: a device draining onto it
    reads at the table's own Vdd/2, which on a cascode leans to the safe,
    over-predicting side.  Later gain stages keep the single-point read: their
    ``rout`` is taken at the signal device's drain, which on a non-inverting
    stage is its mirror's diode node rather than its output, and reading those
    devices at their own bias moved GF180 three-stage gains 1-3.5 dB under
    SPICE.  The closed-form CMRR tail walk keeps it too.  Off by
    default, so the requirement-side callers (the RNMC re-plan) keep the
    single-point model and sizing is unchanged.

    A single-ended chain's nodal CMRR and PSRR+ always read every device at
    its own bias, with the output pinned at Vcm (:func:`~.rejection.circuit_rejection_db`):
    the only sizing decision they feed is a CMRR target's, which judges each
    re-size on this same reported CMRR (:func:`~.cmrr.lift_nodal_cmrr`,
    issue #296), and the output-side drain's level is what sets a
    mirror-loaded pair's rejection (issue #290).  A telescopic cascode load is
    kept on the closed forms (:func:`~.rejection.reports_nodal_rejection`).
    """
    slot_transistors = view.slot_transistors
    mosfets = [d for d, _slot in view.all_transistors.values()]
    ip_devs = slot_transistors.get("input_pair", [])
    ip_resistors = view.slot_resistors.get("input_pair", [])
    tail_net = ip_devs[0].terminals.get("s") if ip_devs else None
    stop = frozenset({tail_net}) if tail_net else frozenset()
    degen = source_degeneration_r(ip_devs, ip_resistors, resistor_ohms or {})
    levels: dict[str, float] = {}
    if bias_aware:
        pinned = {net: spec.rail_v(net) for net in RAILS}
        pinned.update({d.terminals.get("g"): spec.vcm for d in ip_devs})
        resistors = list({r.ref: r for rs in view.slot_resistors.values()
                          for r in rs}.values())
        levels = estimate_node_levels(mosfets, resistors, resistor_ohms or {},
                                      sizing, model, pinned)

    def _gm(d: Device) -> float:
        s = sizing.get(d.ref)
        if s is None:
            return 0.0
        return min(model.gm(d.type, s.w_um, s.l_um, s.ids_a),
                   model.gm_ceiling(d.type, s.ids_a, s.l_um))

    def _ids(d: Device | None) -> float:
        s = sizing.get(d.ref) if d is not None else None
        return abs(s.ids_a) if s is not None else 0.0

    def _rout(net: str | None, extra_gd: float = 0.0,
              at_bias: dict[str, float] | None = None) -> float:
        if not net:
            return float("inf")
        r = node_rout(net, mosfets, model, sizing, stop, degen, at_bias)
        g = (1.0 / r if r != float("inf") else 0.0) + extra_gd
        return 1.0 / g if g > 0 else float("inf")

    # Gain slots present, in order; a three-stage always has a second stage.
    slot_devs: list[list[Device]] = []
    for order in (SECOND_STAGE_ORDER, THIRD_STAGE_ORDER):
        devs = first_present_devices(slot_transistors, order)
        if not devs:
            break
        slot_devs.append(devs)
    signal_devs = [next((d for d in devs if is_signal_device(d)), None)
                   for devs in slot_devs]

    # --- Stage 1: input pair into the first-stage output node ---
    out1 = next((d.terminals.get("g") for d in signal_devs if d is not None), None)
    signal_nets = frozenset()
    if out1 is None and ip_devs:
        # One-stage: the amplifier's output node is where the pair's signal
        # path ends.  On a mirror or resistor load that is the pair's own drain
        # (the fallback); on a folded or telescopic cascode load it is one
        # cascode further up, and measuring at the pair's drain would report
        # the cascode *source* -- a low-impedance node -- as the output (#228).
        signal_nets = signal_path_nets(ip_devs, mosfets)
        out1 = (single_ended_output_net(slot_transistors.get("load", []),
                                         signal_nets, mosfets)
                or ip_devs[0].terminals.get("d"))
    # The pair's two drain currents add up to the tail current.
    stages = [Stage(gm=_gm(ip_devs[0]) if ip_devs else 0.0,
                    rout=_rout(out1, gd_load_r, levels),
                    ids=sum(_ids(d) for d in ip_devs if is_signal_device(d)))]

    # --- Stages 2 and 3: each numbered gain slot's signal device ---
    for sig in signal_devs:
        stages.append(Stage(gm=_gm(sig) if sig is not None else 0.0,
                            rout=_rout(sig.terminals.get("d") if sig else None),
                            ids=_ids(sig)))

    # --- Output-stage load conductance (closed-form PSRR) ---
    # Multi-stage: the second stage's current-source load, whose gds is the
    # path supply ripple takes to the output node.  Single-stage: the output
    # node *is* the first stage's, so the same role is played by the load slot
    # -- where the mirror is the load, and both its devices are gate-driven, so
    # the not-a-signal-device test that picks a second-stage load finds nothing
    # and the device on the output node is taken instead (issue #221).
    #
    # Two devices meet on a single stage's output node, and only one of them is
    # the load: the other came up from the input pair (the cascode above it on
    # a telescopic or folded load), so it is excluded by ``signal_nets``.  The
    # load's conductance is read cascode-aware rather than as a bare ``gds`` --
    # a stacked load presents ``1/(ro·(1+gm·R))`` to the rail, and cascoding a
    # load improves supply rejection rather than, as a bare top-device ``gds``
    # would say, degrading it.  A load with no stack reduces to ``gds``
    # unchanged (issue #228).
    gd_output_load = 0.0
    if slot_devs:
        for d in slot_devs[0]:
            s = sizing.get(d.ref)
            if s is not None and not is_signal_device(d):
                gd_output_load = model.gds(d.type, s.w_um, s.l_um, s.ids_a)
    else:
        by_drain = devices_by_drain(mosfets)
        for d in slot_transistors.get("load", []):
            if (sizing.get(d.ref) is None or d.terminals.get("d") != out1
                    or d.terminals.get("s") in signal_nets):
                continue
            r = looking_in_drain(d, by_drain, model, sizing, stop, degen, levels)
            gd_output_load = 1.0 / r if 0.0 < r < float("inf") else 0.0
        # A resistor load has no device to read: the output-node conductance is
        # exactly 1/R, which the sizer already solved for and passed in here.
        if gd_output_load == 0.0:
            gd_output_load = gd_load_r

    # --- Tail conductance (closed-form CMRR): the full stack down to the rail ---
    # Resolved from the pair's source *through* any degeneration resistor, so
    # the walk starts on the net the tail device's drain is really on (#224).
    # Deliberately not reused for ``stop`` above: that set wants the pair's own
    # source pinned as AC ground, with the hop down to it carried by ``degen``
    # as a ``ro`` boost (#226) alongside the ``with_first_stage_gm`` derate.
    tail_current_net = tail_drain_net(tail_net, ip_resistors)
    gd_tail = 0.0
    if slot_transistors.get("tail_current") and tail_current_net:
        r_tail = node_rout(tail_current_net, mosfets, model, sizing, frozenset())
        gd_tail = 1.0 / r_tail if r_tail and r_tail != float("inf") else 0.0

    # --- Multi-stage: the parasitics the open-loop model needs ---
    follower = output_follower(slot_transistors)[0]
    node_caps: tuple[float, ...] = ()
    ss_mirror_pole = ts_mirror_pole = None
    comp_resistors: tuple[tuple[bool, bool], ...] = ()
    if slot_devs:
        def cap_on(net: str | None, terminal: str, cap) -> float:
            """``cap(device, sizing)`` summed over the devices whose
            ``terminal`` is on ``net`` (an output buffer's own gate aside)."""
            return sum(cap(d, sizing[d.ref]) for d in mosfets
                       if net and d.ref in sizing and d.terminals.get(terminal) == net
                       and not (terminal == "g" and d is follower))

        def gate(d, sd):
            # RNMC keeps the Cox estimate its compensation sizing was
            # validated against (#266-#270); the others read the gate at its
            # inversion level, which a weak-inversion second stage needs.
            if view.compensation_scheme == RNMC:
                return model.cgs(d.type, sd.w_um, sd.l_um)
            return model.cgg(d.type, sd.w_um, sd.l_um, sd.ids_a)

        def cdb(d, sd):
            return model.cdb(d.type, sd.w_um)
        # An inner node is the next stage's signal gate (a non-inverting
        # stage's signal device drains into its mirror instead).  Behind a
        # buffer the last gain stage's output is the follower's gate.
        inner = [d.terminals.get("g") if d else None for d in signal_devs[1:]]
        last = follower.terminals.get("g") if follower else None
        node_caps = (cap_on(out1, "g", gate), *(cap_on(n, "g", gate) for n in inner),
                     cap_on(last, "g", gate) + cap_on(last, "d", cdb))
        ss_mirror_pole = _mirror_pole_hz(slot_devs[0], mosfets, model, sizing)
        if len(slot_devs) > 1:
            ts_mirror_pole = _mirror_pole_hz(slot_devs[1], mosfets, model, sizing)
            halves = sorted(slot[len("comp1"):] for slot in view.slot_capacitors
                            if slot.startswith("comp1"))
            comp_resistors = tuple(
                (bool(view.slot_resistors.get(f"comp1{h}")),
                 bool(view.slot_resistors.get(f"comp2{h}")))
                for h in halves)
        else:
            comp_resistors = tuple(
                (bool(view.slot_resistors.get(slot)), False)
                for slot in sorted(view.slot_capacitors)
                if slot == "compensation" or slot.startswith("comp_"))

    k_fs = first_stage_gain_factor(slot_transistors)
    fully_differential = is_fully_differential(slot_transistors)

    return StageChain(
        stages=tuple(stages),
        k_fs=k_fs,
        gd_tail=gd_tail,
        gd_output_load=gd_output_load,
        se_rejection_db=(
            circuit_rejection_db(view, mosfets, ip_devs, sizing, model, spec,
                                  resistor_ohms or {}, gd_load_r)
            if reports_nodal_rejection(slot_transistors) else None),
        mirror_pole_hz=_mirror_pole_hz(
            slot_transistors.get("load", []), mosfets, model, sizing),
        cc_pf=cc_pf,
        cc2_pf=cc2_pf,
        supply_currents=vdd_supply_currents(view, sizing),
        swing_headroom=output_swing_headroom(view, sizing, model, spec),
        compensation_scheme=view.compensation_scheme,
        node_caps_f=node_caps,
        second_stage_mirror_pole_hz=ss_mirror_pole,
        third_stage_mirror_pole_hz=ts_mirror_pole,
        output_buffer=_output_buffer(slot_transistors, model, sizing, spec),
        comp_resistors=comp_resistors,
        cmfb_coupling=(cmfb_coupling(view, mosfets, model, sizing, resistor_ohms or {})
                       if fully_differential else None),
        k_slew=0.5 if fully_differential else k_fs,
        buffer_ids=_ids(follower) if follower is not None else None,
    )
