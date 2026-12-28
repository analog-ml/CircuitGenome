"""The small-signal chain of gain stages a solved sizing presents.

Between "here is a circuit with W/L on every device" and "here is its gain and
phase margin" sits one small vocabulary: per-stage transconductance, output
resistance and node capacitance, and how the loop around the stages is
closed.  This module owns that vocabulary (:class:`StageChain`) and the
extraction that produces it from a solved sizing (:func:`build_stage_chain`),
so gain, GBW, phase margin and slew rate are pure algebra over the chain
(:func:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.evaluate_metrics`), and
a re-plan can try another ``gm`` by editing the chain instead of re-sizing.

The chain holds nothing else.  CMRR and PSRR, the supply current and the
output swing are read off the sized circuit by their own modules
(:mod:`~.extract.rejection`, :mod:`.supply`, :mod:`~.extract.swing`).

:func:`build_stage_chain` reads output resistances through
:func:`~.rout.node_rout` and the common-mode feedback through
:mod:`.cmfb_coupling`; the other parts of the chain each have one helper
below it.
"""
from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, replace

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec
from ....models import TransistorSizing
from ....devices.device_model import (
    DeviceModel,
    SizedDevice,
    clamped_gm,
    node_cap_at,
    sized,
)
from ..loop.compensation import CompensationRules, rules_for
from ..loop.open_loop_response import Buffer
from ..structure.circuit_view import CircuitView
from ....network.rails import RAILS
from ..structure.conventions import (
    SECOND_STAGE_ORDER,
    THIRD_STAGE_ORDER,
    first_present_devices,
    is_fully_differential,
    is_signal_device,
    stage_cascode,
)
from ..structure.recognition import (
    first_stage_gain_factor,
    first_stage_output,
    first_stage_tail_share,
    mirror_reference,
    output_follower,
)
from .cmfb_coupling import cmfb_coupling
from .first_stage import first_stage_walk
from ....network.rout import node_rout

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
    :param pole_hz: pole in Hz that a cascode on the signal device puts on
        the stage's transconductance (:func:`_cascode_pole_hz`, issue #544);
        ``None`` without a cascode.
    """
    gm: float
    rout: float
    ids: float = 0.0
    node_cap_f: float = 0.0
    pole_hz: float | None = None


@dataclass(frozen=True)
class StageChain:
    """The gain stages of a solved sizing and the loop closed around them:
    what gain, GBW, phase margin and slew rate are computed from.

    The fields come in three groups, and are listed in that order:

    * the gain stages -- ``stages``, ``k_fs``;
    * how the loop is closed -- ``compensation_scheme``, ``cc_pf``,
      ``cc2_pf``, ``comp_resistors``, ``cmfb_coupling``, ``mirror_pole_hz``;
    * the follower behind the last gain stage -- ``output_buffer``,
      ``buffer_ids``.

    ``miller_cgd_f`` comes last: it adds to ``Cc``.

    :param stages: one :class:`Stage` per *gain* stage, input pair first (a
        follower ``output_stage`` has A ≈ 1 and is deliberately absent).
    :param k_fs: first-stage gain/transconductance factor — ``0.5`` for a
        single-ended tap without a mirror load, else ``1.0``.  Applies to the
        first stage's gain and to its role in GBW/PM, **not** to the raw ``gm``
        the closed-form CMRR uses.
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
    :param miller_cgd_f: on a two-stage chain, the second stage's
        gate-to-drain capacitance in F (:func:`_miller_cgd`).  It joins the
        same two nodes as ``Cc``, the first stage's output and the second's,
        so the open-loop model adds it to ``Cc``; ``0.0`` otherwise, and
        behind a cascode, whose node the capacitance ends on instead.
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
    miller_cgd_f: float = 0.0

    @property
    def compensation(self) -> CompensationRules:
        """The rules of the chain's compensation scheme, from its
        ``compensation_scheme`` and number of gain stages
        (:func:`~.compensation.rules_for`).

        :returns: the scheme's rules.
        :raises ValueError: for a three-stage chain whose scheme is missing
            or unknown."""
        return rules_for(self.compensation_scheme, len(self.stages))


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
               gate_caps_from_cox: bool) -> tuple[float, ...]:
    """The capacitance on each gain stage's output node
    (:attr:`Stage.node_cap_f`).

    An inner node is the next stage's signal gate (a non-inverting stage's
    signal device drains into its mirror instead).  Behind a buffer the last
    gain stage's output is the follower's gate.

    A gate is read as its capacitance to its source, as a small signal sees
    it, overlap included (:attr:`~.device_model.SizedDevice.gate_caps`): a
    weak-inversion second stage carries far less than the ``Cox`` estimate.
    Its capacitance to its drain is not on the node to ground; on a two-stage
    chain it sits across ``Cc`` (:attr:`StageChain.miller_cgd_f`).  A
    compensation scheme can keep the ``Cox`` estimate instead
    (:attr:`~.compensation.CompensationRules.gate_caps_from_cox`).

    :param first_out: the first stage's output net.
    :param signal_devs: each later gain stage's signal device, ``None`` for a
        stage without one.
    :param follower: the output buffer's follower, or ``None`` without one.
    :param mosfets: every MOSFET of the circuit.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model.
    :param gate_caps_from_cox: read each gate as ``(2/3)·W·L·Cox``
        (``model.cgs``) instead of its AC-measured capacitance to its source
        (:attr:`~.device_model.SizedDevice.gate_caps`).
    :returns: one capacitance in F per gain stage, input pair first; ``0.0``
        throughout a single-stage amplifier.
    """
    if not signal_devs:
        return (0.0,)

    def cap_on(net: str | None, terminal: str, cap) -> float:
        """``cap`` of each sized device whose ``terminal`` is on ``net``,
        summed (an output buffer's own gate aside).

        :param net: the net to add up on, or ``None`` for no net.
        :param terminal: the device terminal that must sit on ``net``:
            ``"g"`` or ``"d"``.
        :param cap: a function from a sized device to the capacitance in F
            it puts on that terminal (``gate`` or ``cdb`` below).
        :returns: the total capacitance in F; ``0.0`` without a net.
        """
        return sum(cap(SizedDevice(model, d, sizing[d.ref])) for d in mosfets
                   if net and d.ref in sizing and d.terminals.get(terminal) == net
                   and not (terminal == "g" and d is follower))

    def gate(sd: SizedDevice) -> float:
        """What a device's gate puts on the node it is gated by.

        :param sd: the sized device.
        :returns: its gate capacitance to its source in F: the ``Cox``
            estimate when ``gate_caps_from_cox`` is set, else the
            AC-measured value.
        """
        return sd.cgs if gate_caps_from_cox else sd.gate_caps[0]

    def cdb(sd: SizedDevice) -> float:
        """What a device's drain junction puts on its drain node.

        :param sd: the sized device.
        :returns: its drain-bulk junction capacitance in F.
        """
        return sd.cdb

    inner = [d.terminals.get("g") if d else None for d in signal_devs[1:]]
    last = follower.terminals.get("g") if follower else None
    return (cap_on(first_out, "g", gate), *(cap_on(n, "g", gate) for n in inner),
            cap_on(last, "g", gate) + cap_on(last, "d", cdb))


def _miller_cgd(signal_devs: list[Device | None], cascodes: list[Device | None],
                model: DeviceModel, sizing: dict[str, TransistorSizing]) -> float:
    """The second stage's gate-to-drain capacitance on a two-stage chain
    (:attr:`StageChain.miller_cgd_f`).

    :param signal_devs: each later gain stage's signal device.
    :param cascodes: each later gain stage's cascode, ``None`` without one.
    :param model: the device model.
    :param sizing: ref -> the device's solved sizing.
    :returns: its AC-measured ``Cgd`` in F, overlap included
        (:attr:`~.device_model.SizedDevice.gate_caps`); ``0.0`` on a chain of
        another length, with the device unsized, or with a cascode on it
        (the capacitance then ends on the cascode's node, not the output).
    """
    if len(signal_devs) != 1 or cascodes[0] is not None:
        return 0.0
    sd = sized(model, sizing, signal_devs[0]) if signal_devs[0] is not None else None
    return sd.gate_caps[1] if sd is not None else 0.0


def _cascode_pole_hz(signal: Device, cascode: Device | None, model: DeviceModel,
                     sizing: dict[str, TransistorSizing]) -> float | None:
    """The pole a cascode puts on its stage's transconductance
    (:attr:`Stage.pole_hz`).

    The signal device's current reaches the output through the cascode.  The
    node between them has the cascode's ``1/gm`` as its resistance, so the
    current arrives behind a pole at ``gm / (2π·C)``, with ``C`` what sits
    on that node: the cascode's gate-source capacitance, and the signal
    device's drain junction and gate-drain capacitance.

    :param signal: the stage's signal device.
    :param cascode: the cascode stacked on it
        (:func:`~.conventions.stage_cascode`), or ``None``.
    :param model: the device model.
    :param sizing: ref -> the device's solved sizing.
    :returns: the pole in Hz; ``None`` without a cascode, or with either
        device unsized.
    """
    sig = sized(model, sizing, signal)
    casc = sized(model, sizing, cascode) if cascode is not None else None
    if sig is None or casc is None:
        return None
    c_f = casc.gate_caps[0] + _drain_cap(model, signal.type, sizing[signal.ref],
                                         sizing[signal.ref].w_um)
    return casc.gm / (2.0 * math.pi * c_f) if c_f > 0.0 else None


def _drain_cap(model: DeviceModel, dtype: str, s: TransistorSizing,
               w_um: float) -> float:
    """What a signal device puts on its drain node at a given width: its
    drain junction and its gate-drain capacitance.

    :param model: the device model.
    :param dtype: the device's type, ``"nmos"`` or ``"pmos"``.
    :param s: the device's sizing, for its length and current.
    :param w_um: the width to read it at, in µm.
    :returns: the capacitance in F.
    """
    return model.cdb(dtype, w_um) + model.gate_caps(dtype, w_um, s.l_um, abs(s.ids_a))[1]


def cascode_pole_of_gm(
    signal: Device, cascode: Device | None, model: DeviceModel,
    sizing: dict[str, TransistorSizing], *, capped: bool = True,
) -> Callable[[float], float] | None:
    """A cascode's pole (:func:`_cascode_pole_hz`) as a function of the gm
    its signal device is re-sized for.

    More gm at the same current is a wider signal device, whose drain then
    puts more capacitance on the cascode's node: the pole comes down as gm
    goes up.  A search that raises the stage's gm must see that.

    :param signal: the stage's signal device.
    :param cascode: the cascode stacked on it, or ``None``.
    :param model: the device model.
    :param sizing: ref -> the device's solved sizing.
    :param capped: keep the signal device's width at or under the widest
        single device; ``False`` for one built from parallel fingers.
    :returns: a function from gm in A/V to the pole in Hz; ``None`` without
        a cascode, or with either device unsized.
    """
    pole_hz = _cascode_pole_hz(signal, cascode, model, sizing)
    if pole_hz is None:
        return None
    s = sizing[signal.ref]
    gm_c = sized(model, sizing, cascode).gm
    node_cap = node_cap_at(
        model, signal.type, s, gm_c / (2.0 * math.pi * pole_hz),
        lambda w_um: _drain_cap(model, signal.type, s, w_um), capped=capped)
    return lambda gm: gm_c / (2.0 * math.pi * node_cap(gm))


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
                          rules: CompensationRules) -> list[Device]:
    """The devices of the stage whose current mirror the chain's phase margin
    depends on (:attr:`StageChain.mirror_pole_hz`).

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param later_devs: the devices of each gain stage after the input pair.
    :param rules: the rules of the chain's compensation scheme.
    :returns: the ``load`` slot's devices on a single-stage amplifier; on a
        compensated one the devices of the scheme's non-inverting stage
        (:attr:`~.compensation.CompensationRules.mirror_stage`), or ``[]``
        when every stage inverts.
    """
    if not later_devs:
        return slot_transistors.get("load", [])
    stage = rules.mirror_stage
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
    reference = sized(model, sizing, diode)
    if reference is None:
        return None
    gm = reference.gm
    c_f = 0.0
    for d in mosfets:
        sd = sized(model, sizing, d)
        if sd is not None and d.terminals.get("g") == net:
            c_f += sd.cgs
    if gm <= 0.0 or c_f <= 0.0:
        return None
    return gm / (2.0 * math.pi * c_f)


def _with_stage_output_level(levels: dict[str, float], out_net: str,
                             follower: Device | None, model: DeviceModel,
                             sizing: dict[str, TransistorSizing],
                             spec: SizingSpec) -> dict[str, float]:
    """The quiescent levels with a cascoded stage's output added, so its
    cascodes are read at their own ``Vds``.

    The level estimate leaves the amplifier output out
    (:func:`~.first_stage.first_stage_walk`).  A stage that drives it sits at
    :attr:`~.SizingSpec.vout_level`; one that drives an output follower's
    gate sits the follower's ``|Vgs|`` away from that level, body effect
    included.  A stage between two others is already placed by the next
    stage's gate.

    :param levels: net -> quiescent level in V.
    :param out_net: the stage's output net.
    :param follower: the output buffer's follower, or ``None`` without one.
    :param model: the device model.
    :param sizing: ref -> the device's solved sizing.
    :param spec: the spec, read for the output level and the rails.
    :returns: ``levels``, with ``out_net`` added when it was missing.
    """
    if out_net in levels:
        return levels
    level = spec.vout_level
    if (follower is not None and follower.terminals.get("g") == out_net
            and follower.ref in sizing):
        vgs = abs(sizing[follower.ref].vgs_v)
        bulk = follower.terminals.get("b")
        if bulk in RAILS and bulk != follower.terminals.get("s"):
            vgs += model.body_vth_shift(
                follower.type, abs(spec.vout_level - spec.rail_v(bulk)))
        level += vgs if follower.type == "nmos" else -vgs
    return {**levels, out_net: level}


def _output_buffer(follower: Device | None, bias_devs: list[Device],
                   model: DeviceModel, sizing: dict[str, TransistorSizing],
                   spec: SizingSpec) -> Buffer | None:
    """The source-follower output buffer (:attr:`StageChain.output_buffer`).

    ``gm``/``cgs`` are the follower's; ``g_out`` (the buffer's ``g``) sums
    the other conductances on its output node: every output-stage device's
    ``gds``, plus the follower's body transconductance when its bulk sits on
    a rail rather than on its source.  The source is the amplifier output, at
    :attr:`~.SizingSpec.vout_level`; there an NMOS follower's ``gmb``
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
    fol = SizedDevice(model, follower, sizing[follower.ref])
    g_out = sum(SizedDevice(model, d, sizing[d.ref]).gds()
                for d in (follower, *bias_devs) if d.ref in sizing)
    bulk = follower.terminals.get("b")
    if bulk in RAILS and bulk != follower.terminals.get("s"):
        g_out += fol.gmb(abs(spec.vout_level - spec.rail_v(bulk)))
    return Buffer(fol.gm, fol.cgs, g_out)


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
    gm1_factor: float = 1.0,
    gd_out_extra: float = 0.0,
) -> StageChain:
    """Extract the :class:`StageChain` from a solved sizing.

    The first stage's output resistance is read with the input pair's source
    as an AC ground (:func:`~.first_stage.first_stage_walk`), so the pair contributes
    ``ro`` rather than a tail-degenerated cascode.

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
        (:func:`~.first_stage.first_stage_walk`, issue #273).  That is where the
        cascode stacks are; a cascoded later stage (issue #544) is read the
        same way.  The other later gain stages keep the single-point read:
        their ``rout`` is taken at the signal device's drain, which on a
        non-inverting stage is its mirror's diode node rather than its
        output, and reading those devices at their own bias moved GF180
        three-stage gains 1-3.5 dB under SPICE.  Off by default, so the
        requirement-side callers (the RNMC re-plan) keep the single-point
        model and sizing is unchanged.
    :param gm1_factor: what a source-degeneration resistor leaves of the input
        pair's ``gm``, ``1/(1+gm·R)``; ``1.0`` without one.  It scales the
        first stage's ``gm``.
    :param gd_out_extra: conductance in A/V that loads the amplifier's
        output: a resistive-sense CMFB averager on a fully-differential
        output.  It lowers the last gain stage's ``rout``, or, behind an
        output buffer, joins the conductances on the follower's output
        (issue #544: there it does not load the gain stage).  ``0.0``
        without one.
    :returns: the chain.
    :raises ValueError: for a three-stage circuit whose compensation scheme
        is missing or unknown (:func:`~.compensation.rules_for`).
    """
    slot_transistors = view.slot_transistors
    resistor_ohms = resistor_ohms or {}
    mosfets = view.mosfets
    ip_devs = slot_transistors.get("input_pair", [])
    later_devs = _later_stage_devices(slot_transistors)
    signal_devs = [next((d for d in devs if is_signal_device(d)), None)
                   for devs in later_devs]
    cascodes = [stage_cascode(sig, devs) if sig is not None else None
                for sig, devs in zip(signal_devs, later_devs)]
    follower, follower_bias = output_follower(slot_transistors)
    fully_differential = is_fully_differential(slot_transistors)
    k_fs = first_stage_gain_factor(slot_transistors)
    rules = rules_for(view.compensation_scheme, len(later_devs) + 1)

    stop, degen, levels = first_stage_walk(view, sizing, model, spec,
                                           resistor_ohms, bias_aware)
    out1, _signal_nets = first_stage_output(slot_transistors, ip_devs,
                                            signal_devs, mosfets)
    node_caps = _node_caps(out1, signal_devs, follower, mosfets, sizing, model,
                           rules.gate_caps_from_cox)
    # The pair's two drain currents add up to the tail current; this share of
    # it is what the pair can steer into its output node (``Stage.ids``).
    tail_share = first_stage_tail_share(slot_transistors)
    stages = [Stage(
        gm=_sized_gm(ip_devs[0] if ip_devs else None, sizing, model) * gm1_factor,
        rout=_stage_rout(out1, mosfets, model, sizing, stop, degen, levels,
                         gd_load_r),
        ids=tail_share * sum(_sized_ids(d, sizing)
                             for d in ip_devs if is_signal_device(d)),
        node_cap_f=node_caps[0])]
    for sig, cascode, node_cap in zip(signal_devs, cascodes, node_caps[1:]):
        out_net = (cascode or sig).terminals.get("d") if sig else None
        stage_levels = (_with_stage_output_level(levels, out_net, follower, model,
                                                 sizing, spec)
                        if cascode is not None and levels else None)
        stages.append(Stage(
            gm=_sized_gm(sig, sizing, model),
            rout=_stage_rout(out_net, mosfets, model, sizing, stop, degen,
                             stage_levels),
            ids=_sized_ids(sig, sizing),
            node_cap_f=node_cap,
            pole_hz=(_cascode_pole_hz(sig, cascode, model, sizing)
                     if sig else None)))
    last = stages[-1]
    buffer = _output_buffer(follower, follower_bias, model, sizing, spec)
    if buffer is not None:
        buffer = buffer._replace(g=buffer.g + gd_out_extra)
    elif gd_out_extra > 0.0 and last.rout != float("inf"):
        stages[-1] = replace(last, rout=1.0 / (1.0 / last.rout + gd_out_extra))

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
            _mirror_stage_devices(slot_transistors, later_devs, rules),
            mosfets, model, sizing),
        output_buffer=buffer,
        buffer_ids=_sized_ids(follower, sizing) if follower is not None else None,
        miller_cgd_f=_miller_cgd(signal_devs, cascodes, model, sizing),
    )
