"""The small-signal chain a solved sizing presents to metric evaluation.

Between "here is a circuit with W/L on every device" and "here is its gain and
phase margin" sits one small vocabulary: per-stage transconductance and output
resistance, plus what CMRR/PSRR need -- a nodal solve of the whole circuit
for most single-ended amplifiers, a pair of node conductances for the rest.
This module owns that vocabulary (:class:`StageChain`) and the extraction that
produces it from a solved sizing (:func:`build_stage_chain`), so
:mod:`~circuitgenome.sizer.physics.evaluate.metrics` can be pure algebra over
the chain.

:func:`build_stage_chain` reads each part of the chain through the module that
knows it: output resistances from :func:`~.rout.node_rout`, CMRR and PSRR from
:mod:`~.extract.rejection`, the common-mode feedback from :mod:`.cmfb_coupling`,
the output swing from :mod:`~.extract.swing`, the supply current from
:mod:`.supply`.  The parts no other module owns each have one helper below it.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, replace

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec, TransistorSizing
from ..devices.device_model import DeviceModel, clamped_gm
from ..loop.compensation import CompensationRules, rules_for
from ..loop.open_loop_response import Buffer
from ..loop.rnmc import RNMC
from ..structure.circuit_view import CircuitView
from ..structure.conventions import (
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
    :param ids: the most current in A the stage can push into its output
        node's capacitance, so it sets the stage's slew limit.  A gain stage:
        the signal device's drain current.  The input pair: the share of its
        tail current it can steer there -- all of it when a current-mirror
        load collects both halves of a single-ended pair, half of it without
        a mirror or per side of a fully-differential pair (the side swings
        from half the tail to all or none of it).
    :param node_cap_f: capacitance in F on the stage's output node, which the
        open-loop model's GBW and phase margin read.  An inner node carries
        the gates of every device gated there; the second-stage output's is
        mostly the third stage's wide input gate, comparable to ``Cc2``.  The
        last gain stage's is ``0.0``, where ``CL`` dwarfs it -- unless an
        output buffer follows: then it is the follower's gate net, its gates
        (the follower's own aside: ``output_buffer`` models it) plus the
        drain junctions on it, nearly all that node carries (issue #266).
        ``0.0`` throughout a single-stage chain, which is load-compensated.
    """
    gm: float
    rout: float
    ids: float = 0.0
    node_cap_f: float = 0.0


@dataclass(frozen=True)
class StageChain:
    """Everything metric evaluation needs from a solved sizing.

    The fields come in six groups, by what they are read for, and are listed
    in that order:

    * the gain stages -- ``stages``, ``k_fs``;
    * how the loop is closed (GBW, phase margin, slew rate) --
      ``compensation_scheme``, ``cc_pf``, ``cc2_pf``, ``comp_resistors``,
      ``cmfb_coupling``, ``mirror_pole_hz``;
    * the follower behind the last gain stage (GBW, phase margin, slew rate)
      -- ``output_buffer``, ``buffer_ids``;
    * CMRR and PSRR -- ``se_rejection_db``, ``gd_tail``, ``gd_output_load``;
    * the bias budget (power, output swing) -- ``supply_currents``,
      ``swing_headroom``;
    * validity -- ``gain_measurable``.

    :param stages: one :class:`Stage` per *gain* stage, input pair first (a
        follower ``output_stage`` has A ≈ 1 and is deliberately absent).
    :param k_fs: first-stage gain/transconductance factor — ``0.5`` for a
        single-ended tap without a mirror load, else ``1.0``.  Applies to the
        first stage's gain and to its role in GBW/PM, **not** to the raw ``gm``
        CMRR uses.
    :param compensation_scheme: the template's three-stage compensation
        (``topology.config["compensation_scheme"]``), or ``None``;
        :attr:`compensation` turns it into the scheme's rules.
    :param cc_pf: Miller compensation cap, ``None`` when uncompensated.
    :param cc2_pf: second compensation cap (three-stage), ``None`` otherwise.
    :param comp_resistors: per half of the amplifier (one entry
        single-ended, ``_n`` then ``_p`` fully differential), whether its
        outer Miller branch and, three-stage, its inner ``Cc2`` branch have a
        series resistor (a nulling or indirect compensation variant).  The
        halves can differ (issues #266, #269).
    :param cmfb_coupling: ``(gm_c, pole_hz)`` of a fully-differential
        amplifier's common-mode feedback (:func:`~.cmfb_coupling.cmfb_coupling`): it couples
        halves whose compensation differs in the two-stage and nested-Miller
        open-loop models; ``None`` without a CMFB.
    :param mirror_pole_hz: pole in Hz of the one current mirror the chain's
        phase margin depends on (:func:`_mirror_pole_hz`), ``None`` when it
        has no such mirror or the tech supplies no ``cox``.  Which mirror
        follows from the compensation (:func:`_mirror_stage_devices`).  A
        single-stage OTA is **load**-compensated, and its load's mirror node
        is its first non-dominant pole -- see :func:`_mirror_pole_hz` for the
        load family (resistor loads) that deliberately lands on ``None``.  A
        Miller-compensated chain has its non-dominant pole at the output and
        reads a mirror only on its non-inverting stage: the second under
        nested Miller, the third under reversed nested Miller, none on a
        two-stage chain.
    :param output_buffer: ``(gm, cgs, g_out)`` of a source-follower output
        buffer (:class:`~.open_loop_response.Buffer`, :func:`_output_buffer`): the
        last gain stage then drives the follower's gate and ``CL`` sits on
        the follower's output; ``None`` without one.  Its gain
        ``gm/(gm + g_out)`` scales the GBW; RNMC's open-loop model also reads its
        ``cgs`` and output pole.
    :param buffer_ids: bias current in A of a source-follower output stage,
        which alone charges ``CL`` behind it; ``None`` without one.
    :param se_rejection_db: a single-ended amplifier's ``(cmrr_db, psrr_db)``
        from a DC nodal solve of the whole circuit (:func:`~.rejection._se_rejection_db`),
        either entry ``None`` when the solve has none.  ``None`` keeps the
        ``gd_tail``/``gd_output_load`` closed forms: on a fully-differential
        chain, whose rejection is set by device mismatch, and on a telescopic
        cascode load (:func:`~.recognition.telescopic_cascode_load`), kept on the closed
        form until the level estimate can see its drain imbalance -- see the
        follow-up in issue #290.
    :param gd_tail: tail-source output conductance in A/V (CMRR of a chain
        without ``se_rejection_db``).
    :param gd_output_load: output conductance in A/V of the load branch on the
        output-driving stage's output node (PSRR of a chain without
        ``se_rejection_db``) — the second stage's load on a multi-stage chain,
        the first stage's own load on a single-stage one.  Cascode-aware on a
        single stage, and ``1/R`` for a resistor load, so every load family
        reports it (issue #228).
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
    """
    # The gain stages
    stages: tuple[Stage, ...]
    k_fs: float = 1.0
    # How the loop is closed
    compensation_scheme: str | None = None
    cc_pf: float | None = None
    cc2_pf: float | None = None
    comp_resistors: tuple[tuple[bool, bool], ...] = ()
    cmfb_coupling: tuple[float, float | None] | None = None
    mirror_pole_hz: float | None = None
    # The follower behind the last gain stage
    output_buffer: Buffer | None = None
    buffer_ids: float | None = None
    # CMRR and PSRR
    se_rejection_db: tuple[float | None, float | None] | None = None
    gd_tail: float = 0.0
    gd_output_load: float = 0.0
    # The bias budget
    supply_currents: tuple[float, ...] = ()
    swing_headroom: tuple[float | None, float | None] = (None, None)
    # Validity
    gain_measurable: bool = True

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
# Extraction: one helper per part of the chain
# ---------------------------------------------------------------------------


def _sized_gm(device: Device | None, sizing: dict[str, TransistorSizing],
              model: DeviceModel) -> float:
    """A device's ``gm``, capped at the weak-inversion ceiling.

    :param device: the device, or ``None`` for an absent one.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model.
    :returns: ``gm`` in A/V; ``0.0`` for an absent or unsized device.
    """
    s = sizing.get(device.ref) if device is not None else None
    return clamped_gm(model, device.type, s) if s is not None else 0.0


def _sized_ids(device: Device | None, sizing: dict[str, TransistorSizing]) -> float:
    """A device's quiescent drain current.

    :param device: the device, or ``None`` for an absent one.
    :param sizing: ref -> the device's solved sizing.
    :returns: ``|Ids|`` in A; ``0.0`` for an absent or unsized device.
    """
    s = sizing.get(device.ref) if device is not None else None
    return abs(s.ids_a) if s is not None else 0.0


def _later_stage_devices(slot_transistors: dict[str, list[Device]]) -> list[list[Device]]:
    """The devices of each gain stage after the input pair.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: the second stage's devices, then the third's; a
        fully-differential stage is read from one leg.  Stops at the first
        absent stage: a three-stage amplifier always has a second stage.
    """
    stages: list[list[Device]] = []
    for order in (SECOND_STAGE_ORDER, THIRD_STAGE_ORDER):
        devs = first_present_devices(slot_transistors, order)
        if not devs:
            break
        stages.append(devs)
    return stages


def _first_stage_output(
    slot_transistors: dict[str, list[Device]], ip_devs: list[Device],
    signal_devs: list[Device | None], mosfets: list[Device],
) -> tuple[str | None, frozenset[str]]:
    """The first stage's output node.

    It is the *next* stage's signal gate, not the pair's drain: on a folded
    cascode those are different nets.  With no next stage the amplifier's
    output node is resolved structurally instead, as where the pair's signal
    path ends.  On a mirror or resistor load that is the pair's own drain (the
    fallback); on a folded or telescopic cascode load it is one cascode
    further up, and measuring at the pair's drain would report the cascode
    *source* -- a low-impedance node -- as the output (issue #228).

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param ip_devs: the input pair's devices.
    :param signal_devs: each later gain stage's signal device, ``None`` for a
        stage without one.
    :param mosfets: every MOSFET of the circuit.
    :returns: ``(net, signal_nets)``: the output net, ``None`` when it cannot
        be found, and the nets on the pair's signal path -- filled in only
        for a single-stage amplifier, the one case that walks that path.
    """
    net = next((d.terminals.get("g") for d in signal_devs if d is not None), None)
    if net is not None or not ip_devs:
        return net, frozenset()
    signal_nets = signal_path_nets(ip_devs, mosfets)
    return (single_ended_output_net(slot_transistors.get("load", []),
                                    signal_nets, mosfets)
            or ip_devs[0].terminals.get("d")), signal_nets


def _quiescent_levels(
    view: CircuitView, mosfets: list[Device], ip_devs: list[Device],
    sizing: dict[str, TransistorSizing], model: DeviceModel, spec: SizingSpec,
    resistor_ohms: dict[str, float],
) -> dict[str, float]:
    """The quiescent level of each net, for a ``bias_aware`` first-stage walk.

    Estimated by :func:`~.node_levels.estimate_node_levels` from the rails
    and the input common mode on the pair's gates.  The amplifier output is
    deliberately left unpinned: a device draining onto it reads at the table's
    own Vdd/2, which on a cascode leans to the safe, over-predicting side.

    :param view: the circuit, read for its resistors.
    :param mosfets: every MOSFET of the circuit.
    :param ip_devs: the input pair's devices.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model.
    :param spec: the spec, read for the rail voltages and the input common
        mode.
    :param resistor_ohms: sized resistor values by ref.
    :returns: net -> estimated level in V.
    """
    pinned = {net: spec.rail_v(net) for net in RAILS}
    pinned.update({d.terminals.get("g"): spec.vcm for d in ip_devs})
    resistors = list({r.ref: r for rs in view.slot_resistors.values()
                      for r in rs}.values())
    return estimate_node_levels(mosfets, resistors, resistor_ohms,
                                sizing, model, pinned)


def _stage_rout(net: str | None, mosfets: list[Device], model: DeviceModel,
                sizing: dict[str, TransistorSizing], stop: frozenset[str],
                degen: dict[str, float], levels: dict[str, float] | None = None,
                extra_gd: float = 0.0) -> float:
    """Output resistance at a gain stage's output node.

    :func:`~.rout.node_rout` in parallel with ``extra_gd``.

    :param net: the stage's output net, or ``None`` when it has none.
    :param mosfets: every MOSFET of the circuit.
    :param model: the device model.
    :param sizing: ref -> the device's solved sizing.
    :param stop: nets the walk treats as AC ground.
    :param degen: net -> series resistance in Ω between it and that AC ground.
    :param levels: net -> quiescent level in V, to read each device at its own
        bias; ``None`` for the single-point read.
    :param extra_gd: conductance in A/V on the node that the walk, which is
        over MOSFETs, cannot see -- a load resistor's.
    :returns: the resistance in Ω; ``inf`` without a net, or when nothing
        conducts there.
    """
    if not net:
        return float("inf")
    r = node_rout(net, mosfets, model, sizing, stop, degen, levels)
    g = (1.0 / r if r != float("inf") else 0.0) + extra_gd
    return 1.0 / g if g > 0 else float("inf")


def _node_caps(first_out: str | None, signal_devs: list[Device | None],
               follower: Device | None, mosfets: list[Device],
               sizing: dict[str, TransistorSizing], model: DeviceModel,
               scheme: str | None) -> tuple[float, ...]:
    """The capacitance on each gain stage's output node
    (:attr:`Stage.node_cap_f`).

    An inner node is the next stage's signal gate (a non-inverting stage's
    signal device drains into its mirror instead).  Behind a buffer the last
    gain stage's output is the follower's gate.

    A gate is read at its inversion level, which a weak-inversion second
    stage needs.  RNMC keeps the Cox estimate its compensation sizing was
    validated against (issues #266-#270).

    :param first_out: the first stage's output net.
    :param signal_devs: each later gain stage's signal device, ``None`` for a
        stage without one.
    :param follower: the output buffer's follower, or ``None`` without one.
    :param mosfets: every MOSFET of the circuit.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model.
    :param scheme: the template's ``compensation_scheme``, or ``None``.
    :returns: one capacitance in F per gain stage, input pair first; ``0.0``
        throughout a single-stage amplifier.
    """
    if not signal_devs:
        return (0.0,)

    def cap_on(net: str | None, terminal: str, cap) -> float:
        """``cap(device, sizing)`` summed over the devices whose
        ``terminal`` is on ``net`` (an output buffer's own gate aside)."""
        return sum(cap(d, sizing[d.ref]) for d in mosfets
                   if net and d.ref in sizing and d.terminals.get(terminal) == net
                   and not (terminal == "g" and d is follower))

    def gate(d, sd):
        if scheme == RNMC:
            return model.cgs(d.type, sd.w_um, sd.l_um)
        return model.cgg(d.type, sd.w_um, sd.l_um, sd.ids_a)

    def cdb(d, sd):
        return model.cdb(d.type, sd.w_um)

    inner = [d.terminals.get("g") if d else None for d in signal_devs[1:]]
    last = follower.terminals.get("g") if follower else None
    return (cap_on(first_out, "g", gate), *(cap_on(n, "g", gate) for n in inner),
            cap_on(last, "g", gate) + cap_on(last, "d", cdb))


def _second_stage_load_gds(devs: list[Device], sizing: dict[str, TransistorSizing],
                           model: DeviceModel) -> float:
    """Output conductance of a multi-stage amplifier's output-side load
    (:attr:`StageChain.gd_output_load`).

    That is the second stage's current-source load, whose ``gds`` is the path
    supply ripple takes to the output node: the stage's device that is not
    gate-driven by the signal.

    :param devs: the second stage's devices.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model.
    :returns: the load's ``gds`` in A/V; ``0.0`` when the stage has no sized
        load device.
    """
    gds = 0.0
    for d in devs:
        s = sizing.get(d.ref)
        if s is not None and not is_signal_device(d):
            gds = model.gds(d.type, s.w_um, s.l_um, s.ids_a)
    return gds


def _single_stage_load_conductance(
    load_devs: list[Device], out_net: str | None, signal_nets: frozenset[str],
    mosfets: list[Device], model: DeviceModel,
    sizing: dict[str, TransistorSizing], stop: frozenset[str],
    degen: dict[str, float], levels: dict[str, float],
) -> float:
    """Output conductance of a single-stage amplifier's load device
    (:attr:`StageChain.gd_output_load`).

    The output node *is* the first stage's, so the role a second stage's load
    plays on a multi-stage amplifier falls to the ``load`` slot.  There the
    mirror is the load, and both its devices are gate-driven, so the
    not-a-signal-device test that picks a second-stage load finds nothing and
    the device on the output node is taken instead (issue #221).

    Two devices meet on that node, and only one of them is the load: the
    other came up from the input pair (the cascode above it on a telescopic
    or folded load), so it is excluded by ``signal_nets``.  The load's
    conductance is read cascode-aware rather than as a bare ``gds`` -- a
    stacked load presents ``1/(ro·(1+gm·R))`` to the rail, and cascoding a
    load improves supply rejection rather than, as a bare top-device ``gds``
    would say, degrading it.  A load with no stack reduces to ``gds``
    unchanged (issue #228).

    :param load_devs: the ``load`` slot's devices.
    :param out_net: the amplifier's output net.
    :param signal_nets: the nets on the input pair's signal path.
    :param mosfets: every MOSFET of the circuit.
    :param model: the device model.
    :param sizing: ref -> the device's solved sizing.
    :param stop: nets the walk treats as AC ground.
    :param degen: net -> series resistance in Ω between it and that AC ground.
    :param levels: net -> quiescent level in V, to read each device at its own
        bias; empty for the single-point read.
    :returns: the conductance in A/V looking into the load device's drain;
        ``0.0`` when the load has no device on the output node (a resistor
        load).
    """
    by_drain = devices_by_drain(mosfets)
    gd = 0.0
    for d in load_devs:
        if (sizing.get(d.ref) is None or d.terminals.get("d") != out_net
                or d.terminals.get("s") in signal_nets):
            continue
        r = looking_in_drain(d, by_drain, model, sizing, stop, degen, levels)
        gd = 1.0 / r if 0.0 < r < float("inf") else 0.0
    return gd


def _tail_conductance(
    slot_transistors: dict[str, list[Device]], tail_net: str | None,
    ip_resistors: list[Device], mosfets: list[Device], model: DeviceModel,
    sizing: dict[str, TransistorSizing],
) -> float:
    """Output conductance of the tail current source
    (:attr:`StageChain.gd_tail`): the full stack down to the rail.

    Resolved from the pair's source *through* any degeneration resistor
    (:func:`~.recognition.tail_drain_net`), so the walk starts on the net the
    tail device's drain is really on (issue #224).  It does not stop at the
    pair's source the way the first stage's output-resistance walk does: that
    walk wants the source pinned as AC ground, with the hop down to it
    carried as a ``ro`` boost (issue #226) alongside the
    :meth:`StageChain.with_first_stage_gm` derate.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param tail_net: the input pair's source net.
    :param ip_resistors: the resistors of the ``input_pair`` slot.
    :param mosfets: every MOSFET of the circuit.
    :param model: the device model.
    :param sizing: ref -> the device's solved sizing.
    :returns: the conductance in A/V; ``0.0`` without a transistor tail.
    """
    tail_current_net = tail_drain_net(tail_net, ip_resistors)
    if not (slot_transistors.get("tail_current") and tail_current_net):
        return 0.0
    r_tail = node_rout(tail_current_net, mosfets, model, sizing, frozenset())
    return 1.0 / r_tail if r_tail and r_tail != float("inf") else 0.0


def _comp_resistors(view: CircuitView,
                    later_stages: int) -> tuple[tuple[bool, bool], ...]:
    """Which compensation branches have a series resistor
    (:attr:`StageChain.comp_resistors`).

    The slots name the halves: ``compensation``, or ``comp_n``/``comp_p``
    fully differential, on a two-stage amplifier; ``comp1`` for the outer
    branch and ``comp2`` for the inner one, each with the half's suffix, on a
    three-stage one.

    :param view: the circuit, read for its capacitor and resistor slots.
    :param later_stages: how many gain stages follow the input pair.
    :returns: one ``(outer branch, inner branch)`` pair per half of the
        amplifier; ``()`` on a single-stage one, which has no compensation
        branch.
    """
    if later_stages == 0:
        return ()
    if later_stages == 1:
        return tuple(
            (bool(view.slot_resistors.get(slot)), False)
            for slot in sorted(view.slot_capacitors)
            if slot == "compensation" or slot.startswith("comp_"))
    halves = sorted(slot[len("comp1"):] for slot in view.slot_capacitors
                    if slot.startswith("comp1"))
    return tuple(
        (bool(view.slot_resistors.get(f"comp1{h}")),
         bool(view.slot_resistors.get(f"comp2{h}")))
        for h in halves)


def _mirror_stage_devices(slot_transistors: dict[str, list[Device]],
                          later_devs: list[list[Device]],
                          scheme: str | None) -> list[Device]:
    """The devices of the stage whose current mirror the chain's phase margin
    depends on (:attr:`StageChain.mirror_pole_hz`).

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param later_devs: the devices of each gain stage after the input pair.
    :param scheme: the template's ``compensation_scheme``, or ``None``.
    :returns: the ``load`` slot's devices on a single-stage amplifier; on a
        compensated one the devices of the scheme's non-inverting stage
        (:attr:`~.compensation.CompensationRules.mirror_stage`), or ``[]``
        when every stage inverts.
    :raises ValueError: for a three-stage amplifier whose scheme is missing
        or unknown (:func:`~.compensation.rules_for`).
    """
    if not later_devs:
        return slot_transistors.get("load", [])
    stage = rules_for(scheme, len(later_devs) + 1).mirror_stage
    return later_devs[stage - 1] if stage is not None else []


def _mirror_pole_hz(load_devs: list[Device], mosfets: list[Device],
                    model: DeviceModel,
                    sizing: dict[str, TransistorSizing]) -> float | None:
    """Current-mirror node pole in Hz: ``gm / (2π·ΣCgs)``.

    The mirror's reference device (:func:`~.recognition.mirror_reference`)
    gives its gate node a resistance of ``1/gm``.  ``ΣCgs`` adds up every
    sized device gated by that node, the reference included.

    A single-stage OTA whose pole cannot be placed reports no phase margin,
    on purpose: with only one pole the formula would give 90° for every
    sizing and pass any spec (issue #228).

    Derivation: :doc:`/theory/single_stage_phase_margin`.

    :param load_devs: the devices of the stage that may hold the mirror.
    :param mosfets: every MOSFET of the circuit.
    :param model: the device model.
    :param sizing: ref -> the device's solved sizing.
    :returns: the pole in Hz, or ``None`` when it cannot be placed: the
        devices hold no mirror (e.g. a resistor load), the reference device
        is unsized, or the technology gives no ``cox``.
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


def _output_buffer(follower: Device | None, bias_devs: list[Device],
                   model: DeviceModel, sizing: dict[str, TransistorSizing],
                   spec: SizingSpec) -> Buffer | None:
    """The source-follower output buffer (:attr:`StageChain.output_buffer`).

    ``gm``/``cgs`` are the follower's; ``g_out`` (the buffer's ``g``) sums
    the other conductances on its output node: every output-stage device's
    ``gds``, plus the follower's body transconductance when its bulk sits on
    a rail rather than on its source.  The source is the amplifier output,
    which the feedback holds at ``spec.vcm``; there an NMOS follower's ``gmb``
    is ~13 % of its ``gm`` on GF180, so its gain ``gm/(gm + g_out)`` is ~0.88,
    not 1 (issue #274).

    :param follower: the follower, the output stage's device gated by the
        signal (:func:`~.recognition.output_follower`), or ``None``.
    :param bias_devs: the output stage's other devices, which bias it.
    :param model: the device model.
    :param sizing: ref -> the device's solved sizing.
    :param spec: the spec, read for the output's quiescent level and the
        rail voltages.
    :returns: the buffer, or ``None`` without a sized follower.
    """
    if follower is None or follower.ref not in sizing:
        return None
    s = sizing[follower.ref]
    g_out = sum(model.gds(d.type, sizing[d.ref].w_um, sizing[d.ref].l_um,
                          sizing[d.ref].ids_a)
                for d in (follower, *bias_devs) if d.ref in sizing)
    bulk = follower.terminals.get("b")
    if bulk in RAILS and bulk != follower.terminals.get("s"):
        g_out += model.gmb(follower.type, s.w_um, s.l_um, s.ids_a,
                           abs(spec.vcm - spec.rail_v(bulk)))
    return Buffer(model.gm(follower.type, s.w_um, s.l_um, s.ids_a),
                  model.cgs(follower.type, s.w_um, s.l_um), g_out)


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

    The input pair's source is treated as an AC ground so the pair contributes
    ``ro`` rather than a tail-degenerated cascode — or ``ro·(1+gm·R)`` when it
    reaches that ground through a degeneration resistor.  That net is the tail
    node only for a plain pair; a source-degenerated one reaches its tail
    through a resistor, which the closed-form CMRR conductance hops
    (:func:`_tail_conductance`).

    A single-ended chain's nodal CMRR and PSRR+ always read every device at
    its own bias, with the output pinned at Vcm (:func:`~.rejection.circuit_rejection_db`):
    the only sizing decision they feed is a CMRR target's, which judges each
    re-size on this same reported CMRR (:func:`~.cmrr.lift_nodal_cmrr`,
    issue #296), and the output-side drain's level is what sets a
    mirror-loaded pair's rejection (issue #290).  A telescopic cascode load is
    kept on the closed forms (:func:`~.rejection.reports_nodal_rejection`).

    :param view: the circuit, by slot.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model.
    :param spec: the spec, read for the rail voltages and the input common
        mode.
    :param cc_pf: Miller compensation cap in pF, carried into the chain
        unread; ``None`` when uncompensated.
    :param cc2_pf: second compensation cap in pF (three-stage), carried into
        the chain unread; ``None`` otherwise.
    :param gd_load_r: the first-stage load resistor's conductance in A/V,
        ``0.0`` without one.  It loads the first stage's output node, which
        the output-resistance walk — over MOSFETs — cannot see.
    :param resistor_ohms: the sized ``{ref: Ω}`` map, or ``None``.  The walk
        reads the input pair's degeneration resistors out of it so a
        degenerated pair gets its ``ro·(1+gm·R)`` boost (issue #226).
    :param bias_aware: read the first stage's output-resistance walk (its
        ``rout``) at each device's own quiescent ``Vds`` and ``Vsb``
        (:func:`_quiescent_levels`, issue #273).  That is where the cascode
        stacks are.  Later gain stages keep the single-point read: their
        ``rout`` is taken at the signal device's drain, which on a
        non-inverting stage is its mirror's diode node rather than its
        output, and reading those devices at their own bias moved GF180
        three-stage gains 1-3.5 dB under SPICE.  The closed-form CMRR tail
        walk keeps it too.  Off by default, so the requirement-side callers
        (the RNMC re-plan) keep the single-point model and sizing is
        unchanged.
    :returns: the chain.
    :raises ValueError: for a three-stage circuit whose compensation scheme
        is missing or unknown (:func:`~.compensation.rules_for`).
    """
    slot_transistors = view.slot_transistors
    resistor_ohms = resistor_ohms or {}
    mosfets = [d for d, _slot in view.all_transistors.values()]
    ip_devs = slot_transistors.get("input_pair", [])
    ip_resistors = view.slot_resistors.get("input_pair", [])
    later_devs = _later_stage_devices(slot_transistors)
    signal_devs = [next((d for d in devs if is_signal_device(d)), None)
                   for devs in later_devs]
    follower, follower_bias = output_follower(slot_transistors)
    fully_differential = is_fully_differential(slot_transistors)
    k_fs = first_stage_gain_factor(slot_transistors)

    # How the first stage's output-resistance walk reads the circuit.
    tail_net = ip_devs[0].terminals.get("s") if ip_devs else None
    stop = frozenset({tail_net}) if tail_net else frozenset()
    degen = source_degeneration_r(ip_devs, ip_resistors, resistor_ohms)
    levels = (_quiescent_levels(view, mosfets, ip_devs, sizing, model, spec,
                                resistor_ohms)
              if bias_aware else {})

    out1, signal_nets = _first_stage_output(slot_transistors, ip_devs,
                                            signal_devs, mosfets)
    node_caps = _node_caps(out1, signal_devs, follower, mosfets, sizing, model,
                           view.compensation_scheme)
    # The pair's two drain currents add up to the tail current; this share of
    # it is what the pair can steer into its output node (``Stage.ids``).
    tail_share = 0.5 if fully_differential else k_fs
    stages = [Stage(
        gm=_sized_gm(ip_devs[0] if ip_devs else None, sizing, model),
        rout=_stage_rout(out1, mosfets, model, sizing, stop, degen, levels,
                         gd_load_r),
        ids=tail_share * sum(_sized_ids(d, sizing)
                             for d in ip_devs if is_signal_device(d)),
        node_cap_f=node_caps[0])]
    for sig, node_cap in zip(signal_devs, node_caps[1:]):
        stages.append(Stage(
            gm=_sized_gm(sig, sizing, model),
            rout=_stage_rout(sig.terminals.get("d") if sig else None,
                             mosfets, model, sizing, stop, degen),
            ids=_sized_ids(sig, sizing),
            node_cap_f=node_cap))

    if later_devs:
        gd_output_load = _second_stage_load_gds(later_devs[0], sizing, model)
    else:
        # A resistor load has no device to read: the output-node conductance
        # is exactly 1/R, which the sizer already solved for and passed in.
        gd_output_load = _single_stage_load_conductance(
            slot_transistors.get("load", []), out1, signal_nets, mosfets,
            model, sizing, stop, degen, levels) or gd_load_r

    return StageChain(
        stages=tuple(stages),
        k_fs=k_fs,
        compensation_scheme=view.compensation_scheme,
        cc_pf=cc_pf,
        cc2_pf=cc2_pf,
        comp_resistors=_comp_resistors(view, len(later_devs)),
        cmfb_coupling=(cmfb_coupling(view, mosfets, model, sizing, resistor_ohms)
                       if fully_differential else None),
        mirror_pole_hz=_mirror_pole_hz(
            _mirror_stage_devices(slot_transistors, later_devs,
                                  view.compensation_scheme),
            mosfets, model, sizing),
        output_buffer=_output_buffer(follower, follower_bias, model, sizing, spec),
        buffer_ids=_sized_ids(follower, sizing) if follower is not None else None,
        se_rejection_db=(
            circuit_rejection_db(view, mosfets, ip_devs, sizing, model, spec,
                                 resistor_ohms, gd_load_r)
            if reports_nodal_rejection(slot_transistors) else None),
        gd_tail=_tail_conductance(slot_transistors, tail_net, ip_resistors,
                                  mosfets, model, sizing),
        gd_output_load=gd_output_load,
        supply_currents=vdd_supply_currents(view, sizing),
        swing_headroom=output_swing_headroom(view, sizing, model, spec),
    )
