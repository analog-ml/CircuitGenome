"""Stacks: the devices between a net and a rail.

A stack is walked drain to source, from a net down to the supply it hangs
from.  These lookups read only the wiring, so they serve any circuit type:
:func:`devices_by_drain` indexes the devices by the net they drain onto,
:func:`first_by_drain` keeps one device per net, and :func:`stack_from` walks
a stack.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator

from circuitgenome.synthesizer.models import Device

from .rails import RAILS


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
