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

from ..structure.conventions import RAILS
from .node_levels import device_bias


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
