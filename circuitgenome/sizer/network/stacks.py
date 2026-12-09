"""Stacks: the devices between a net and a rail.

A stack is walked drain to source, from a net down to the supply it hangs
from.  These lookups read only the wiring, so they serve any circuit type:
:func:`devices_by_drain` indexes the devices by the net they drain onto,
:func:`first_by_drain` keeps one device per net, and :func:`stack_from` walks
a stack.  :func:`stack_bound` reads a sized stack: the level a net must keep
for every device below it to stay saturated.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator

from circuitgenome.synthesizer.models import Device

from .rails import RAILS, rail_level


def devices_by_drain(mosfets: Iterable[Device]) -> dict[str, list[Device]]:
    """Net -> every MOSFET whose drain sits on it.

    :param mosfets: the devices to index; one that is not a MOSFET is skipped.
    :returns: drain net -> the MOSFETs that drain onto it.
    """
    by_drain: dict[str, list[Device]] = {}
    for d in mosfets:
        if d.type in ("nmos", "pmos"):
            by_drain.setdefault(d.terminals.get("d"), []).append(d)
    return by_drain


def first_by_drain(mosfets: Iterable[Device],
                   dtype: str | None = None) -> dict[str, Device]:
    """Net -> the first MOSFET whose drain sits on it.

    :param mosfets: the devices to index, in netlist order.
    :param dtype: keep only ``"nmos"`` or ``"pmos"`` devices; ``None`` keeps
        both.
    :returns: drain net -> the first such device, the lookup
        :func:`stack_from` walks.
    """
    return {net: devices[0] for net, devices in devices_by_drain(
        d for d in mosfets if dtype is None or d.type == dtype).items()}


def stack_from(net: str | None, by_drain: dict[str, Device]) -> Iterator[Device]:
    """The devices stacked between ``net`` and a rail, nearest first.

    A stack is walked drain to source: the device draining onto ``net``,
    then the one draining onto that device's source, and so on.  The walk
    stops at a rail, at a net no device drains onto, and before it would
    visit a net twice.

    :param net: the net the stack hangs from.
    :param by_drain: drain net -> the device to follow there, e.g.
        :func:`first_by_drain` of the devices that may be in the stack.
    :returns: the stack's devices.  The source of the last one says where the
        walk ended: on a rail, or short of one.
    """
    seen: set[str | None] = set()
    while net not in RAILS and net not in seen and net in by_drain:
        seen.add(net)
        device = by_drain[net]
        yield device
        net = device.terminals.get("s")


def diode_level(net: str | None, diode_by_net: dict[str, Device], sizing: dict,
                vdd: float, vss: float) -> float | None:
    """DC level of ``net`` when a diode chain ties it to a rail, else ``None``.

    Each diode of the chain sits one ``V_GS`` further from the rail, so the
    drops are added from the rail outward.

    :param net: the net to read.
    :param diode_by_net: drain net -> the diode-connected device draining onto
        it (:func:`first_by_drain` of the diodes).
    :param sizing: device ref -> its sizing (a ``vgs_v``).
    :param vdd: the positive supply in V.
    :param vss: the negative supply in V.
    :returns: the level in V; ``None`` when the chain does not end on a rail
        or one of its diodes is unsized.
    """
    diodes = list(stack_from(net, diode_by_net))
    end = diodes[-1].terminals.get("s") if diodes else net
    if end not in RAILS or any(d.ref not in sizing for d in diodes):
        return None
    level = rail_level(end, vdd, vss)
    for d in reversed(diodes):
        vgs = abs(sizing[d.ref].vgs_v)
        level = level + vgs if d.type == "nmos" else level - vgs
    return level


def stack_bound(net: str, dtype: str, devs: list[Device], pair_refs: set[str],
                sizing: dict, vdd: float, vss: float,
                pair_gate_v: float) -> float | None:
    """Level the ``dtype`` stack at ``net`` demands of the node.

    ``nmos`` → a *lower* bound (the node must sit above the stack to keep it
    saturated); ``pmos`` → an *upper* bound.  ``None`` when no such stack
    hangs off ``net``.

    Walks drain→source from ``net`` toward the rail, accumulating each crossed
    device's Vdsat, until an anchor with a known level: a supply rail, a
    mirror cascode whose gate level comes from diode drops (source pinned at
    gate − ``V_GS``), or the input pair (source pinned at ``pair_gate_v`` ∓
    ``V_GS`` by the feedback-held inputs).

    :param net: the node the stack hangs from.
    :param dtype: ``"nmos"`` or ``"pmos"``: which stack to walk.
    :param devs: the MOSFETs that may be in the stack.
    :param pair_refs: refs of the input pair's devices.
    :param sizing: device ref -> its sizing (``vgs_v``, ``vds_sat_v``).
    :param vdd: the positive supply in V.
    :param vss: the negative supply in V.
    :param pair_gate_v: the level of the input pair's gates in V (the input
        common mode).
    :returns: the bound in V, or ``None`` when no such stack hangs off
        ``net`` or one of its devices is unsized.
    """
    sgn = 1.0 if dtype == "nmos" else -1.0
    by_drain = first_by_drain(devs, dtype)
    diode_by_net = first_by_drain(
        (d for d in devs if d.terminals.get("g") == d.terminals.get("d")), dtype)
    floor = 0.0
    for dev in stack_from(net, by_drain):
        s = sizing.get(dev.ref)
        if s is None:
            return None
        floor += abs(s.vds_sat_v)
        if dev.ref in pair_refs:
            return pair_gate_v - sgn * abs(s.vgs_v) + sgn * floor
        gate = dev.terminals.get("g")
        g_lvl = (diode_level(gate, diode_by_net, sizing, vdd, vss)
                 if gate != dev.terminals.get("d") else None)
        if g_lvl is not None:
            return g_lvl - sgn * abs(s.vgs_v) + sgn * floor
        src = dev.terminals.get("s")
        if src in RAILS:
            return rail_level(src, vdd, vss) + sgn * floor
    return None
