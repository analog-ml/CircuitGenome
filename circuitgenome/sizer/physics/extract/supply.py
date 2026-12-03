"""The quiescent current a sized circuit draws from its positive supply.

:func:`vdd_supply_currents` applies Kirchhoff's current law at ``vdd!``, so
every branch is counted once whatever slot it sits in.  It is what the power
metric multiplies by the supply voltage.
"""
from __future__ import annotations

from circuitgenome.synthesizer.models import Device

from ...models import TransistorSizing
from ..structure.circuit_view import CircuitView
from ..structure.conventions import RAILS


def vdd_supply_currents(view: CircuitView,
                        sizing: dict[str, TransistorSizing]) -> tuple[float, ...]:
    """Planned quiescent current of each element drawing from ``vdd!``, in A.

    KCL at the positive rail: every MOSFET with its source or drain on
    ``vdd!`` contributes its planned ``|IDS|``, and every resistor tied to
    ``vdd!`` the planned current of the MOSFET channels ending on its other
    node (a load or bias-leg resistor feeding one device).  A node no channel
    ends on is a resistor junction, crossed to the resistors' far ends: a
    resistor tail feeds a degenerated pair's sources through its degeneration
    resistors.  Each branch is therefore counted once, whatever slot it sits
    in -- a bias leg's NMOS/PMOS pair, a diode shared by two slots, the CMFB,
    a follower, both branches of a non-inverting stage.  The external
    reference current is not part of it: the bench
    injects ``Iref`` into an NMOS reference diode from ground, so the supply
    current the bench reads (``i(Vsup)``) is this sum too (issue #285).
    """
    mosfets = [d for d, _slot in view.all_transistors.values()]

    def ids(d: Device) -> float:
        s = sizing.get(d.ref)
        return abs(s.ids_a) if s is not None else 0.0

    def channel(d: Device) -> tuple[str | None, str | None]:
        return d.terminals.get("d"), d.terminals.get("s")

    resistors = {r.ref: r for rs in view.slot_resistors.values() for r in rs}

    def far_end(r: Device, net: str) -> str | None:
        t1, t2 = r.terminals.get("t1"), r.terminals.get("t2")
        return t2 if t1 == net else t1

    def fed(net: str | None, via: Device, seen: set[str]) -> float:
        """Current a resistor ``via`` delivers into ``net``."""
        seen.add(via.ref)
        i = sum(ids(d) for d in mosfets if net in channel(d))
        if i or net in RAILS:
            return i
        return sum(fed(far_end(r, net), r, seen) for r in resistors.values()
                   if r.ref not in seen and net in (r.terminals.get("t1"),
                                                    r.terminals.get("t2")))

    currents = [ids(d) for d in mosfets if "vdd!" in channel(d)]
    for r in resistors.values():
        if "vdd!" in (r.terminals.get("t1"), r.terminals.get("t2")):
            currents.append(fed(far_end(r, "vdd!"), r, set()))
    return tuple(currents)
