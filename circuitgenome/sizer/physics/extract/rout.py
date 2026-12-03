"""Cascode-aware output resistance at a node of a sized circuit.

:func:`node_rout` walks the device graph down from a node: a cascode device
boosts the resistance below it by ``1 + gm·R``, which a per-device ``gds`` sum
cannot see -- as does a source-degeneration resistor, which is the same effect
with a resistor in place of the device.  The walk reads only ``model.gm``,
``model.gds`` and ``model.gmb``, so both the square-law and gm/Id backends get
the same treatment.  Given quiescent node levels (:mod:`.node_levels`), each
device is read at its own ``Vds``/``Vsb`` (issue #273).
"""
from __future__ import annotations

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec, TransistorSizing
from ..devices.device_model import DeviceModel
from ..structure.circuit_view import CircuitView
from ..structure.conventions import RAILS
from .node_levels import device_bias, estimate_node_levels


def devices_by_drain(mosfets: list[Device]) -> dict[str, list[Device]]:
    """Net -> every MOSFET whose drain sits on it.

    :param mosfets: the devices to index; one that is not a MOSFET is skipped.
    :returns: drain net -> the MOSFETs that drain onto it.
    """
    by_drain: dict[str, list[Device]] = {}
    for d in mosfets:
        if d.type in ("nmos", "pmos"):
            by_drain.setdefault(d.terminals.get("d"), []).append(d)
    return by_drain


def _parallel_rout(devices, by_drain, model, sizing, stop, degen, levels) -> float:
    """Parallel combination (Ω) of each device's looking-in drain resistance."""
    g = 0.0
    for d in devices:
        r = looking_in_drain(d, by_drain, model, sizing, stop, degen, levels)
        if r > 0:
            g += 1.0 / r
    return 1.0 / g if g > 0 else float("inf")


def looking_in_drain(device, by_drain, model, sizing, stop, degen,
                      levels=None) -> float:
    """Resistance (Ω) looking into ``device``'s drain, cascode-aware.

    A cascode device (source on another device's drain) boosts its own ``ro`` by
    ``1 + gm·R_source`` where ``R_source`` is the resistance below it; a device
    whose source is a rail or in ``stop`` (e.g. the input-pair tail node, an AC
    ground for the differential half-circuit) contributes just ``ro``.  Shallow
    recursion handles multi-high stacks.

    ``R_source`` is every device draining onto the source net, in parallel,
    whatever its type.  On a folded cascode that net is the folding node, where
    the input pair and the current source below the cascode both drain, so
    ``R_source = ro_pair ∥ ro_source``.  Taking only the first drain there found
    the opposite-type pair and dropped the boost entirely (issue #240).

    ``degen`` maps a net to the series resistance between it and AC ground --
    a source-degeneration resistor, which is degeneration in exactly the sense
    a cascode is and boosts ``ro`` by the same ``1 + gm·R``.  The walk is over
    MOSFETs, so ``by_drain`` has no entry for such a net and the device would
    otherwise report a bare ``ro`` (issue #226).  Checked before ``stop``: the
    pair's own source is pinned there as the differential AC ground, and with
    degeneration that ground is one resistor further down.  The ``+ R`` series
    term is dropped, as in the cascode branch above.

    ``levels`` (quiescent node levels, :mod:`~.node_levels`) puts each device
    at its own bias: ``gds`` at its ``Vds`` and, when its source is off its
    bulk, ``gm + gmb`` in the boost -- the source swing modulates the
    threshold too.  Under a cascode the device below sits just above its
    saturation knee, with several times the table's Vdd/2 ``gds``; reading it
    there removes most of the 8-20 dB cascode gain over-estimate (issue #273).
    A device on a net the levels do not reach reads as before.

    :param device: the MOSFET whose drain is looked into.
    :param by_drain: net -> the MOSFETs that drain onto it
        (:func:`devices_by_drain`).
    :param model: the device model, read for ``gm``, ``gds`` and ``gmb``.
    :param sizing: each device's sizing by ref.
    :param stop: nets treated as AC ground.
    :param degen: net -> series resistance in Ω between it and AC ground.
    :param levels: quiescent level in V of each net; ``None`` reads every
        device at the model's own bias point.
    :returns: the resistance in Ω; infinite when the device has no sizing or
        nothing below it conducts.
    """
    s = sizing.get(device.ref)
    if s is None:
        return float("inf")
    vds, vsb = device_bias(device, levels or {})
    gds = model.gds(device.type, s.w_um, s.l_um, s.ids_a, vds=vds)
    ro = 1.0 / gds if gds > 0 else float("inf")
    src = device.terminals.get("s")
    r_deg = degen.get(src)

    def gm_boost() -> float:
        gm = model.gm(device.type, s.w_um, s.l_um, s.ids_a)
        if vsb is not None and device.terminals.get("b") != src:
            gm += model.gmb(device.type, s.w_um, s.l_um, s.ids_a, vsb)
        return gm

    if r_deg:
        return ro * (1.0 + gm_boost() * r_deg)
    if src in RAILS or src in stop or src is None:
        return ro
    below = [d for d in by_drain.get(src, []) if d.ref != device.ref]
    if not below:
        return ro
    r_src = _parallel_rout(below, by_drain, model, sizing, stop, degen, levels)
    return ro * (1.0 + gm_boost() * r_src) if r_src != float("inf") else float("inf")


def node_rout(out_net: str, mosfets: list[Device], model, sizing,
              stop: frozenset = frozenset(),
              degen: dict[str, float] | None = None,
              levels: dict[str, float] | None = None) -> float:
    """Cascode-aware output resistance (Ω) at ``out_net`` = parallel of every
    device whose drain is ``out_net`` (each looking-in, cascode-boosted).

    ``stop`` lists nets to treat as AC ground (typically the input-pair tail node)
    so the input pair contributes ``ro``, not a tail-degenerated cascode.
    ``degen`` maps a net to the series source resistance between it and that AC
    ground, which boosts the device above it by ``1 + gm·R``.  ``levels``
    reads each device at its own quiescent bias (see :func:`looking_in_drain`).
    """
    by_drain = devices_by_drain(mosfets)
    return _parallel_rout(by_drain.get(out_net, []), by_drain, model, sizing,
                          stop, degen or {}, levels)


def source_degeneration_r(ip_devs: list[Device], ip_resistors: list[Device],
                           resistor_ohms: dict[str, float]) -> dict[str, float]:
    """``{input-pair source net: series R (Ω) down to the tail}``.

    Only degeneration resistors that were actually *sized* count: the
    synthesizer emits every resistor at a 1 kΩ placeholder, and
    :func:`~circuitgenome.sizer.gmid.size.resistors.size_resistors` leaves that
    placeholder alone when the intent asks for no degeneration, so an unsized
    r1/r2 must not boost anything.

    :param ip_devs: the input pair's devices.
    :param ip_resistors: the resistors of the ``input_pair`` slot.
    :param resistor_ohms: sized resistor values by ref.
    :returns: source net -> resistance in Ω, for each sized resistor that
        touches one of the pair's source nets.
    """
    sources = {d.terminals.get("s") for d in ip_devs}
    out: dict[str, float] = {}
    for r in ip_resistors:
        ohms = resistor_ohms.get(r.ref, 0.0)
        if ohms <= 0.0:
            continue
        for net in (r.terminals.get("t1"), r.terminals.get("t2")):
            if net and net in sources:
                out[net] = ohms
    return out


def first_stage_walk(
    view: CircuitView, sizing: dict[str, TransistorSizing], model: DeviceModel,
    spec: SizingSpec, resistor_ohms: dict[str, float], bias_aware: bool,
) -> tuple[frozenset[str], dict[str, float], dict[str, float]]:
    """How a walk over the first stage reads the circuit: the ``stop``,
    ``degen`` and ``levels`` of :func:`node_rout`.

    The input pair's source is treated as an AC ground, so the pair
    contributes ``ro`` rather than a tail-degenerated cascode -- or
    ``ro·(1+gm·R)`` when it reaches that ground through a degeneration
    resistor (:func:`source_degeneration_r`, issue #226).

    ``bias_aware`` adds the quiescent level of each net
    (:func:`~.node_levels.estimate_node_levels`), from the rails and the
    input common mode on the pair's gates, so each device is read at its own
    ``Vds`` and ``Vsb`` (issue #273).  The amplifier output is deliberately
    left unpinned: a device draining onto it reads at the table's own Vdd/2,
    which on a cascode leans to the safe, over-predicting side.

    :param view: the circuit, by slot.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model.
    :param spec: the spec, read for the rail voltages and the input common
        mode.
    :param resistor_ohms: sized resistor values by ref.
    :param bias_aware: estimate the levels; ``False`` keeps the single-point
        read.
    :returns: ``(stop, degen, levels)``: the nets treated as AC ground, net
        -> series resistance in Ω down to that ground, and net -> level in V
        (empty without ``bias_aware``).
    """
    ip_devs = view.slot_transistors.get("input_pair", [])
    tail_net = ip_devs[0].terminals.get("s") if ip_devs else None
    stop = frozenset({tail_net}) if tail_net else frozenset()
    degen = source_degeneration_r(
        ip_devs, view.slot_resistors.get("input_pair", []), resistor_ohms)
    if not bias_aware:
        return stop, degen, {}
    mosfets = [d for d, _slot in view.all_transistors.values()]
    pinned = {net: spec.rail_v(net) for net in RAILS}
    pinned.update({d.terminals.get("g"): spec.vcm for d in ip_devs})
    resistors = list({r.ref: r for rs in view.slot_resistors.values()
                      for r in rs}.values())
    return stop, degen, estimate_node_levels(mosfets, resistors, resistor_ohms,
                                             sizing, model, pinned)
