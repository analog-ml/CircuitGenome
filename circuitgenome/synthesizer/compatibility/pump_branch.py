"""
Charge-pump branch rule for
:func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits` (issue #504).

A charge pump has an up branch, which pushes current from ``vdd`` into the
output, and a down branch, which pulls current from the output to ``gnd``.
Each branch is a current source and a switch.  A transistor passes current
from a rail only when it is of the type that rail suits: a PMOS from
``vdd``, an NMOS to ``gnd``.  The other type would need its gate beyond the
rail to conduct.

:func:`is_pump_branch_valid` therefore keeps a combination only when every
block of the up branch delivers its current through a PMOS, and every block
of the down branch through an NMOS.  That one check also keeps the resistor
tails out: a resistor passes a current that follows the output voltage, not
a fixed one, and has no transistor on its output.

The check is structural (no YAML tags): the device a block delivers its
current through is the one with its drain on the block's ``out`` port.  The
branch is read from the slot's name, ``up_*`` or ``down_*``; templates with
no such slot are unaffected.
"""
from __future__ import annotations

from ..models import ModuleVariant, TopologyTemplate

#: The transistor type each branch delivers its current through, by the
#: first word of the slot's name.
BRANCH_DEVICE_TYPE = {"up": "pmos", "down": "nmos"}


def output_device_types(variant: ModuleVariant) -> set[str]:
    """The types of the transistors a block delivers its current through.

    :param variant: the block's variant.
    :returns: the type of each MOSFET with its drain on the ``out`` port;
        empty when there is none (a resistor tail).
    """
    return {d.type for d in variant.devices
            if d.type in ("nmos", "pmos") and d.terminals.get("d") == "out"}


def is_pump_branch_valid(topology: TopologyTemplate,
                         variant_map: dict[str, ModuleVariant]) -> bool:
    """Return ``False`` if a block of a charge pump's branch cannot pass that
    branch's current.

    :param topology: the wiring template.
    :param variant_map: the combination's variants by slot name; it may be
        partial (see :mod:`circuitgenome.synthesizer.compatibility`).
    :returns: ``False`` when a slot named ``up_*`` or ``down_*`` holds a
        variant whose output is not a single type of transistor, or not the
        type its branch needs; ``True`` otherwise.  A slot ``variant_map``
        does not hold is not checked.
    """
    for slot in topology.slots:
        needed = BRANCH_DEVICE_TYPE.get(slot.name.split("_")[0])
        variant = variant_map.get(slot.name)
        if needed is not None and variant is not None \
                and output_device_types(variant) != {needed}:
            return False
    return True
