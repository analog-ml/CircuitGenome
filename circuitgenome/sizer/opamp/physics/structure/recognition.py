"""Questions about a circuit that its wiring answers.

:mod:`.conventions` settles what the slot and net *names* settle.  The
questions here need the connections between devices:

* which device is a current-mirror load's reference, and whether the first
  stage therefore delivers its full gain (:func:`mirror_reference`,
  :func:`first_stage_gain_factor`); which devices copy which reference's
  current anywhere in the circuit (:func:`mirror_groups`);
* where the input pair's signal goes: the net its tail really drains from, the
  nets it drives, and the one that is the amplifier output
  (:func:`tail_drain_net`, :func:`signal_path_nets`,
  :func:`single_ended_output_net`);
* what kind of load a slot holds, and which of its devices are cascodes
  (:class:`LoadKind`, :func:`classify_load`, :func:`cascode_device_refs`,
  :func:`telescopic_cascode_load`);
* which net a later gain stage's output sits on
  (:func:`gain_stage_output_net`);
* which device is the output buffer's follower (:func:`output_follower`).

Each is answered once, here, for both sizers and every later phase.  Which
devices are stacked between a net and a rail is a question about any
circuit, answered in :mod:`~circuitgenome.sizer.network.stacks`.
"""
from __future__ import annotations

from enum import Enum

from circuitgenome.synthesizer.models import Device

from ....network.rails import RAILS
from ....network.stacks import devices_by_drain
from .conventions import (
    OUTPUT_STAGE_ORDER,
    first_present_devices,
    is_fully_differential,
    is_signal_device,
)

# ---------------------------------------------------------------------------
# Current-mirror loads
# ---------------------------------------------------------------------------


def mirror_reference(load_devs: list[Device]) -> tuple[Device, str] | None:
    """The reference device of a current-mirror load, and its gate net.

    The reference device is the one whose gate is closed back onto its own
    current path, so its gate net sits at ``1/gm`` and every device on that net
    copies its current.  Two shapes close that loop:

    * **diode-connected** -- the device's gate is its own drain (``g == d``);
    * **closed through a cascode** -- the device is gated by the *drain* of the
      cascode stacked on it (the cascode's source is the device's drain).  This
      is the wide-swing (Sooch) mirror, whose cascodes are gated from a level
      rail instead of a second diode (issue #241).

    A plain diode wins when both are present, so the loads that already had
    one keep the device they were always measured from.

    :param load_devs: the devices of the ``load`` slot.
    :returns: ``(reference device, mirror gate net)``, or ``None`` when the
        load is not a current mirror.
    """
    mos = [d for d in load_devs if d.type in ("nmos", "pmos")]
    for d in mos:
        g = d.terminals.get("g")
        if g and g == d.terminals.get("d"):
            return d, g
    for d in mos:
        g = d.terminals.get("g")
        if g and any(c.terminals.get("d") == g
                     and c.terminals.get("s") == d.terminals.get("d")
                     for c in mos if c is not d):
            return d, g
    return None


def mirror_groups(mosfets: list[Device]) -> list[tuple[Device, list[Device]]]:
    """Every current mirror among ``mosfets``: a reference and the devices
    that copy its current.

    Devices of one type on one gate net form a group.  A group with a
    diode-connected member (``g == d``) is a mirror: that member sets the
    gate voltage, and every other member carries its current scaled by its
    width.  The first diode in the group is the reference.

    :param mosfets: the devices to group; one that is not a MOSFET, or has no
        gate net, is skipped.
    :returns: ``(reference, outputs)`` per mirror, in the order the groups'
        first members appear; ``outputs`` keeps the members' order and is
        empty for a diode alone on its net.
    """
    groups: dict[tuple[str, str], list[Device]] = {}
    for d in mosfets:
        gate = d.terminals.get("g")
        if d.type in ("nmos", "pmos") and gate:
            groups.setdefault((gate, d.type), []).append(d)
    mirrors = []
    for (gate, _dtype), members in groups.items():
        reference = next((d for d in members if d.terminals.get("d") == gate), None)
        if reference is not None:
            mirrors.append((reference, [d for d in members if d is not reference]))
    return mirrors


def first_stage_gain_factor(slot_transistors: dict[str, list[Device]]) -> float:
    """First-stage transconductance/gain factor ``k_fs``.

    A differential pair tapped **single-ended** only delivers ``gm1·Rout1/2``
    (and a Miller loop transconductance of ``gm1/2``) unless an active
    **current-mirror** load combines both branches to recover the full
    ``gm1·Rout1``.  Applied to the first-stage gain and to ``gm1``'s role in
    GBW/PM (not to the raw-device ``gm1`` used for CMRR).

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: ``1.0`` for a current-mirror load (see :func:`mirror_reference`,
        which also recognises a diode closed through a cascode) or a
        fully-differential output (both branches feed the next stage);
        ``0.5`` for a single-ended output with a resistor or plain
        current-source (non-mirror) load.
    """
    if is_fully_differential(slot_transistors):
        return 1.0  # both branches drive the next stage
    is_mirror = mirror_reference(slot_transistors.get("load", [])) is not None
    return 1.0 if is_mirror else 0.5


def first_stage_tail_share(slot_transistors: dict[str, list[Device]]) -> float:
    """Share of the tail current the input pair can steer into one output node.

    A large input step sends the whole tail current down one side of the
    pair.  A current-mirror load copies that side's current to the output,
    which so gets all of it.  Without a mirror the output's own load keeps
    carrying its half, and the node is left with half the tail current: at
    the single-ended tap of a resistor or current-source load, and at each
    output of a fully-differential stage.

    The share sets the first stage's slew rate into the Miller cap, so the
    slew metric and the planner's bound on that cap both read it here.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: ``1.0`` for a single-ended current-mirror load, ``0.5``
        otherwise.
    """
    if is_fully_differential(slot_transistors):
        return 0.5
    return first_stage_gain_factor(slot_transistors)


# ---------------------------------------------------------------------------
# The input pair's signal path
# ---------------------------------------------------------------------------


def tail_drain_net(pair_source: str | None,
                      ip_resistors: list[Device]) -> str | None:
    """The net the tail current source's drain actually sits on.

    For a plain differential pair that is the pair's own source net.  A
    **source-degenerated** pair puts a resistor between each device's source
    and the shared tail node, so the pair's source is one hop short of it:
    nothing but a resistor touches that net, and a MOSFET-only walk like
    :func:`~.rout.node_rout` finds no drain there and reports infinite resistance --
    which read as "no tail" and withheld CMRR for every degenerated pair with
    a transistor tail (issue #224).

    Hopping the series resistor costs 0.02 dB of CMRR to ignore in the other
    direction: the degeneration R is ~0.25% of a simple mirror tail's ``ro``
    (5.1 kΩ against 2.05 MΩ on GF180) and ~0.0006% of a cascode tail's, so the
    series term is dropped and only the node resolution is corrected.

    :param pair_source: the input pair's source net, or ``None`` without a
        pair.
    :param ip_resistors: the resistors of the ``input_pair`` slot.
    :returns: the far end of the resistor on ``pair_source`` when there is
        one, otherwise ``pair_source`` itself; ``None`` when that is ``None``.
    """
    if pair_source is None:
        return None
    for r in ip_resistors:
        t1, t2 = r.terminals.get("t1"), r.terminals.get("t2")
        if t1 == pair_source and t2:
            return t2
        if t2 == pair_source and t1:
            return t1
    return pair_source


def signal_path_nets(ip_devs: list[Device],
                      mosfets: list[Device]) -> frozenset[str]:
    """Every net the input pair drives, walking up through cascodes above it.

    Starts at the pair's own drains and repeatedly adds the drain of any MOSFET
    *sourcing* from a net already in the set -- which is exactly what a cascode
    device does.  The result is the signal path from the pair to wherever it
    ends, and it is the one structural fact that separates the two branches
    meeting on a single stage's output node: the branch that came up from the
    pair, and the branch that came from a rail (issue #228).

    :param ip_devs: the input pair's devices.
    :param mosfets: every MOSFET of the circuit.
    :returns: the pair's drain nets and every net reached from them.
    """
    nets = {d.terminals.get("d") for d in ip_devs} - {None}
    for _ in range(len(mosfets)):          # bounded: each pass adds ≥1 net
        grown = {d.terminals.get("d") for d in mosfets
                 if d.terminals.get("s") in nets} - {None}
        if grown <= nets:
            break
        nets |= grown
    return frozenset(nets)


def single_ended_output_net(load_devs: list[Device], signal_nets: frozenset[str],
                             mosfets: list[Device]) -> str | None:
    """The net a single-stage load presents as the amplifier output, or ``None``.

    The output is where the input pair's signal path *ends*: a net in
    ``signal_nets`` that no further device sources from, that gates nothing,
    and whose devices are not diode-connected.  The last two exclusions drop
    the mirror reference node, which also terminates a signal path -- on a
    telescopic or folded cascode both legs terminate, and only one of them is
    the output (issue #228).

    ``None`` when the rule does not single one out.  That happens exactly for a
    **resistor** load: with no load device there is no diode leg to exclude, so
    both of the pair's drains terminate identically.  They are also
    interchangeable -- the two halves are symmetric -- so the caller's fallback
    to the pair's own drain is the right answer, and returning ``None`` keeps
    it the documented one instead of a coin flip between two equal nets.

    :param load_devs: the devices of the ``load`` slot.
    :param signal_nets: the pair's signal path, from :func:`signal_path_nets`.
    :param mosfets: every MOSFET of the circuit.
    :returns: the output net, or ``None`` when no single net qualifies.
    """
    gates = {d.terminals.get("g") for d in mosfets}
    sources = {d.terminals.get("s") for d in mosfets}
    diodes = {d.terminals.get("d") for d in load_devs
              if d.terminals.get("g") and d.terminals.get("g") == d.terminals.get("d")}
    ends = [n for n in signal_nets
            if n not in sources and n not in gates and n not in diodes]
    return ends[0] if len(ends) == 1 else None


# ---------------------------------------------------------------------------
# Load kinds and cascodes
# ---------------------------------------------------------------------------


class LoadKind(Enum):
    """How a stage load converts/combines current (sets gain & headroom)."""
    MIRROR = "mirror"               # active current-mirror (diode-connected member)
    CASCODE = "cascode"             # series-stacked devices
    RESISTOR = "resistor"           # resistor load
    CURRENT_SOURCE = "current_source"  # plain (non-mirror) current-source load
    NONE = "none"


def first_stage_output(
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
        stage without one; empty on a single-stage amplifier.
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


def _has_diode(devs: list[Device]) -> bool:
    """Whether any MOSFET of ``devs`` is diode-connected (gate on its own
    drain).

    :param devs: the devices of one slot.
    :returns: ``True`` when one of them has its gate on its drain.
    """
    return any(d.type in ("nmos", "pmos") and d.terminals.get("g") == d.terminals.get("d")
               for d in devs)


def has_cascode(devs: list[Device]) -> bool:
    """True if any two same-type devices are series-stacked (source==drain).

    :param devs: the devices of one slot.
    :returns: ``True`` when one MOSFET's source sits on another's drain.
    """
    mos = [d for d in devs if d.type in ("nmos", "pmos")]
    drains = {d.terminals.get("d") for d in mos}
    return any(d.terminals.get("s") in drains for d in mos)


def cascode_device_refs(slot_transistors: dict[str, list[Device]]) -> set[str]:
    """Refs of cascode devices: a non-signal device whose *source* sits on
    another same-slot device's *drain* (i.e. it is stacked on a device below).

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: the refs of the cascode devices, over every slot.
    """
    out: set[str] = set()
    for devs in slot_transistors.values():
        mos = [d for d in devs if d.type in ("nmos", "pmos")]
        drains = {d.terminals.get("d") for d in mos}
        for d in mos:
            src = d.terminals.get("s")
            if src not in RAILS and src in drains and not is_signal_device(d):
                out.add(d.ref)
    return out


def classify_load(mosfets: list[Device], resistors: list[Device]) -> LoadKind:
    """Classify a load slot by its devices.

    :param mosfets: the slot's MOSFETs.
    :param resistors: the slot's resistors.
    :returns: ``CASCODE`` for stacked MOSFETs, else ``MIRROR`` with a
        diode-connected one, else ``RESISTOR`` with any resistor, else
        ``CURRENT_SOURCE`` with any MOSFET, else ``NONE``.
    """
    if has_cascode(mosfets):
        return LoadKind.CASCODE
    if _has_diode(mosfets):
        return LoadKind.MIRROR
    if resistors:
        return LoadKind.RESISTOR
    if mosfets:
        return LoadKind.CURRENT_SOURCE
    return LoadKind.NONE


def telescopic_cascode_load(ip_devs: list[Device], load_devs: list[Device]) -> bool:
    """Whether the load stacks a cascode of the pair's own type on a pair drain.

    That is a telescopic cascode (wide-swing or not); a folded cascode hangs
    an opposite-type device there, and a mirror or current source sits on a
    rail.  Such a load keeps the closed-form CMRR/PSRR: its cascodes hold the
    pair's drains within ~1 mV of each other, an imbalance the level estimate
    cannot see, so :func:`~.rejection._se_rejection_db` over-predicts it (CMRR +47 dB,
    PSRR+ +19 dB median on GF180) where the closed forms under-predict
    (issue #290).

    :param ip_devs: the input pair's devices.
    :param load_devs: the devices of the ``load`` slot.
    :returns: ``True`` for a telescopic cascode load.
    """
    drains = {d.terminals.get("d") for d in ip_devs}
    types = {d.type for d in ip_devs}
    return any(d.terminals.get("s") in drains and d.type in types for d in load_devs)


# ---------------------------------------------------------------------------
# A later gain stage's output
# ---------------------------------------------------------------------------


def gain_stage_output_net(stage: list[Device]) -> str | None:
    """The net a second or third gain stage's output sits on.

    It is the net an NMOS and a PMOS of the stage both drain onto and that
    gates none of the stage's own devices.  A non-inverting stage's mirror
    node also has both types draining onto it, but gates its mirror; the node
    under a cascode is drained onto by one type only.

    :param stage: the MOSFETs of the gain stage's slot.
    :returns: the output net, or ``None`` when the stage has no such net.
    """
    gates = {d.terminals.get("g") for d in stage}
    return next((net for net, devices in devices_by_drain(stage).items()
                 if net not in gates
                 and {d.type for d in devices} == {"nmos", "pmos"}), None)


# ---------------------------------------------------------------------------
# The output buffer
# ---------------------------------------------------------------------------


def output_follower(
    slot_transistors: dict[str, list[Device]],
) -> tuple[Device | None, list[Device]]:
    """``(follower, its bias source(s))`` of the ``output_stage`` buffer.

    The follower is the buffer's signal device (gate on the amplifier node);
    its partner, gated from a bias net, is the current source biasing it.
    ``(None, [])`` without a buffer.  FD circuits have one per output leg;
    the legs are sized identically, so the ``_p`` leg represents both.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: the follower and the devices that bias it.
    """
    devs = first_present_devices(slot_transistors, OUTPUT_STAGE_ORDER)
    fol = next((d for d in devs if is_signal_device(d)), None)
    return fol, [d for d in devs if d is not fol]
