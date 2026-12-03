"""What CMRR and PSRR need from the sized circuit.

For most single-ended amplifiers that is a DC solve of the whole circuit
(:func:`circuit_rejection_db`).  No closed form follows every topology's
common-mode and supply paths, so the rejection is solved instead: every
transistor becomes its small-signal ``gm``/``gds``/``gmb`` at its own
quiescent bias, the rails and inputs are driven the way the SPICE benches
drive them, and the node equations give the gain from each (issue #290).

:func:`reports_nodal_rejection` says which circuits are read this way.  The
others keep the closed forms (:func:`~.closed_forms.cmrr_db`,
:func:`~.closed_forms.psrr_db_approx`), which divide a ``gm`` by one
conductance each; :func:`closed_form_conductances` reads those two off the
circuit.
"""
from __future__ import annotations

import math

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec, TransistorSizing
from ..devices.device_model import DeviceModel, clamped_gm
from ..structure.circuit_view import CircuitView
from ..structure.conventions import (
    RAILS,
    SECOND_STAGE_ORDER,
    first_present_devices,
    is_fully_differential,
    is_signal_device,
)
from ..structure.recognition import (
    first_stage_output,
    tail_drain_net,
    telescopic_cascode_load,
)
from .node_levels import device_bias, estimate_node_levels
from .rout import devices_by_drain, first_stage_walk, looking_in_drain, node_rout

#: A single-ended amplifier's output port.
_SE_OUTPUT = "out"
_SPICE_SCALE = {"t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "m": 1e-3,
                "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}


def _netlist_ohms(r: Device) -> float | None:
    """The value a resistor's netlist line carries (``1k`` -> 1000.0), or
    ``None`` when it has none: what ngspice simulates for a resistor the
    sizer left at its placeholder."""
    text = r.params.get("value", "").lower()
    for suffix in sorted(_SPICE_SCALE, key=len, reverse=True):
        if text.endswith(suffix):
            text, scale = text[:-len(suffix)], _SPICE_SCALE[suffix]
            break
    else:
        scale = 1.0
    try:
        return float(text) * scale
    except ValueError:
        return None


def _se_rejection_db(
    mosfets: list[Device],
    params: dict[str, tuple[float, float, float]],
    resistors: list[tuple[str, str, float]],
    inputs: tuple[str, str],
    output: str,
) -> tuple[float | None, float | None]:
    """Single-ended ``(cmrr_db, psrr_db)`` from a DC nodal solve (issue #290).

    The network is every MOSFET -- ``params[ref] = (gm, gds, gmb)``, drain
    current ``gm·vgs + gds·vds + gmb·vbs`` -- and every ``(net, net, Ω)``
    resistor; capacitors are open at DC, and the bias generator's
    reference-current pin floats on its ideal source.  The rails and both
    ``inputs`` are driven, as the SPICE benches drive them: ``inputs[0]``
    alone (Adm), both together (Acm), and ``vdd!`` (Avdd), each 1 V.  CMRR is
    ``Adm/Acm`` and PSRR+ ``Adm/Avdd`` at ``output``.

    No closed form follows every topology's common-mode and supply paths: a
    mirror load cancels the common-mode current the tail lets through, so
    the pair's two halves' unequal ``gds`` -- their drains sit at the diode
    node and at the output -- set CMRR instead; and supply ripple reaches the
    output through whichever bias nodes do not follow VDD.  Each entry is
    ``None`` when ``output`` is not in the network, the network is singular,
    or its gain is zero.
    """
    import numpy as np

    driven = set(RAILS) | set(inputs)
    nets = sorted({n for d in mosfets if d.ref in params
                   for n in (d.terminals.get(t) for t in "dgsb")}
                  | {n for a, b, _ in resistors for n in (a, b)})
    nodes = [n for n in nets if n not in driven]
    if output not in nodes:
        return None, None
    idx = {n: i for i, n in enumerate(nodes)}
    stimuli = ({inputs[0]: 1.0}, {inputs[0]: 1.0, inputs[1]: 1.0}, {"vdd!": 1.0})
    G = np.zeros((len(nodes), len(nodes)))
    rhs = np.zeros((len(nodes), len(stimuli)))

    def add(row, col, x):
        """Current ``x·v[col]`` leaving ``row``."""
        if row not in idx:
            return
        if col in idx:
            G[idx[row], idx[col]] += x
        else:
            rhs[idx[row]] -= [x * s.get(col, 0.0) for s in stimuli]

    for d in mosfets:
        if d.ref not in params:
            continue
        dn, gn, sn, bn = (d.terminals.get(t) for t in "dgsb")
        for x, ctrl in zip(params[d.ref], (gn, dn, bn)):
            for row, sign in ((dn, 1.0), (sn, -1.0)):   # i_ds leaves d, enters s
                add(row, ctrl, sign * x)
                add(row, sn, -sign * x)
    for a, b, ohms in resistors:
        for x, y in ((a, b), (b, a)):
            add(x, x, 1.0 / ohms)
            add(x, y, -1.0 / ohms)
    try:
        v = np.linalg.solve(G, rhs)[idx[output]]
    except np.linalg.LinAlgError:
        return None, None
    adm, acm, avdd = (abs(x) for x in v)
    if adm == 0.0:
        return None, None
    return tuple(20.0 * math.log10(adm / a) if a > 0.0 else None
                 for a in (acm, avdd))


def reports_nodal_rejection(slot_transistors: dict[str, list[Device]]) -> bool:
    """Whether the circuit's CMRR/PSRR+ come from the DC nodal solve
    (:func:`circuit_rejection_db`) rather than the closed forms.

    That is a single-ended two-device pair whose load is not a telescopic
    cascode (:func:`~.recognition.telescopic_cascode_load`).  A sizer sizes a CMRR target
    against the same model (issue #296).
    """
    ip_devs = slot_transistors.get("input_pair", [])
    return (not is_fully_differential(slot_transistors) and len(ip_devs) == 2
            and not telescopic_cascode_load(ip_devs, slot_transistors.get("load", [])))


def circuit_rejection_db(view: CircuitView, mosfets: list[Device],
                          ip_devs: list[Device], sizing, model, spec: SizingSpec,
                          resistor_ohms: dict[str, float],
                          gd_load_r: float) -> tuple[float | None, float | None]:
    """:func:`_se_rejection_db` of the whole sized circuit.

    Each MOSFET is read at its own quiescent bias (:mod:`~.node_levels`), with
    the output pinned at Vcm as the benches' DC loop holds it -- the level that
    sets how far the pair's output-side drain sits from its diode-side one.
    Resistors take their sized value; the load resistors theirs from
    ``gd_load_r``, and an unsized one the netlist value it is simulated at.

    :param view: the circuit's structural view; its resistors are read.
    :param mosfets: every MOSFET of the circuit.
    :param ip_devs: the input pair's two devices.
    :param sizing: each device's sizing by ref.
    :param model: the device model.
    :param spec: the sizing spec, read for the rail and common-mode levels.
    :param resistor_ohms: sized resistor values by ref.
    :param gd_load_r: the first-stage load resistor's conductance in A/V,
        ``0.0`` without one.
    :returns: ``(CMRR, PSRR+)`` in dB; each is ``None`` when the solve does
        not give it.
    """
    pinned = {net: spec.rail_v(net) for net in RAILS}
    pinned.update({d.terminals.get("g"): spec.vcm for d in ip_devs})
    pinned[_SE_OUTPUT] = spec.vcm
    by_ref = {r.ref: (slot, r) for slot, rs in view.slot_resistors.items() for r in rs}
    levels = estimate_node_levels(mosfets, [r for _, r in by_ref.values()],
                                  resistor_ohms, sizing, model, pinned)
    params = {}
    for d in mosfets:
        s = sizing.get(d.ref)
        if s is None:
            continue
        vds, vsb = device_bias(d, levels)
        gmb = (model.gmb(d.type, s.w_um, s.l_um, s.ids_a, vsb or 0.0)
               if d.terminals.get("b") != d.terminals.get("s") else 0.0)
        params[d.ref] = (clamped_gm(model, d.type, s),
                         model.gds(d.type, s.w_um, s.l_um, s.ids_a, vds=vds), gmb)
    resistors = []
    for ref, (slot, r) in by_ref.items():
        ohms = (resistor_ohms.get(ref)
                or (1.0 / gd_load_r if slot == "load" and gd_load_r else None)
                or _netlist_ohms(r))
        if ohms:
            resistors.append((r.terminals.get("t1"), r.terminals.get("t2"), ohms))
    inputs = tuple(d.terminals.get("g") for d in ip_devs)
    return _se_rejection_db(mosfets, params, resistors, inputs, _SE_OUTPUT)


def _tail_conductance(
    slot_transistors: dict[str, list[Device]], tail_net: str | None,
    ip_resistors: list[Device], mosfets: list[Device], model: DeviceModel,
    sizing: dict[str, TransistorSizing],
) -> float:
    """Output conductance of the tail current source: the full stack down to
    the rail.

    Resolved from the pair's source *through* any degeneration resistor
    (:func:`~.recognition.tail_drain_net`), so the walk starts on the net the
    tail device's drain is really on (issue #224).  It does not stop at the
    pair's source the way the first stage's output-resistance walk does
    (:func:`~.rout.first_stage_walk`): that walk wants the source pinned as AC
    ground, with the hop down to it carried as a ``ro`` boost (issue #226).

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


def _second_stage_load_gds(devs: list[Device], sizing: dict[str, TransistorSizing],
                           model: DeviceModel) -> float:
    """Output conductance of a multi-stage amplifier's output-side load.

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
    """Output conductance of a single-stage amplifier's load device.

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


def closed_form_conductances(
    view: CircuitView,
    sizing: dict[str, TransistorSizing],
    model: DeviceModel,
    spec: SizingSpec,
    *,
    gd_load_r: float = 0.0,
    resistor_ohms: dict[str, float] | None = None,
    bias_aware: bool = False,
) -> tuple[float, float]:
    """The two conductances the closed-form CMRR and PSRR+ divide a ``gm`` by.

    CMRR is the input pair's ``gm`` against the tail source's output
    conductance (:func:`~.closed_forms.cmrr_db`).  PSRR+ is the
    output-driving stage's ``gm`` against the conductance of the load branch
    on its output node (:func:`~.closed_forms.psrr_db_approx`): the second
    stage's load on a multi-stage amplifier, the first stage's own load on a
    single-stage one.  That one is cascode-aware on a single stage, and
    ``1/R`` for a resistor load, so every load family reports it
    (issue #228).

    :param view: the circuit, by slot.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model.
    :param spec: the spec, read for the rail voltages and the input common
        mode.
    :param gd_load_r: the first-stage load resistor's conductance in A/V,
        ``0.0`` without one.  A resistor load has no device to read: its
        output-node conductance is exactly ``1/R``, which the sizer already
        solved for.
    :param resistor_ohms: the sized ``{ref: Ω}`` map, or ``None``.
    :param bias_aware: read a single stage's load at each device's own bias,
        as :func:`~.stage_chain.build_stage_chain` reads the first stage's
        output resistance (:func:`~.rout.first_stage_walk`).
    :returns: ``(gd_tail, gd_output_load)`` in A/V; an entry is ``0.0`` when
        the circuit has nothing to read it from.
    """
    slot_transistors = view.slot_transistors
    mosfets = [d for d, _slot in view.all_transistors.values()]
    ip_devs = slot_transistors.get("input_pair", [])
    tail_net = ip_devs[0].terminals.get("s") if ip_devs else None
    gd_tail = _tail_conductance(
        slot_transistors, tail_net, view.slot_resistors.get("input_pair", []),
        mosfets, model, sizing)
    second_stage = first_present_devices(slot_transistors, SECOND_STAGE_ORDER)
    if second_stage:
        return gd_tail, _second_stage_load_gds(second_stage, sizing, model)
    stop, degen, levels = first_stage_walk(view, sizing, model, spec,
                                           resistor_ohms or {}, bias_aware)
    out_net, signal_nets = first_stage_output(slot_transistors, ip_devs, [], mosfets)
    return gd_tail, _single_stage_load_conductance(
        slot_transistors.get("load", []), out_net, signal_nets, mosfets,
        model, sizing, stop, degen, levels) or gd_load_r
