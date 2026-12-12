"""
Unwired-port rule for
:func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits` (issue #428).

A template wires a slot's ports by name.  A variant may have a port the
template does not wire: the four-switch ``reset`` variants have ``int1`` and
``int2``, for the input pair's drains, and the double-tail comparator's
templates give their ``reset`` slot only ``out1`` and ``out2``.  The devices
on such a port would hang on a net nothing else touches: two switches from
the supply to nowhere.  The circuit would work exactly as the one built from
the two-switch variant, so it would be a duplicate carrying dead devices.

:func:`is_fully_wired` therefore drops a combination when one of its variants
has a port that a device uses and the template leaves unwired.  The check is
structural (no YAML tags).  It leaves alone what the synthesizer wires or
resolves by other rules:

- ``vdd`` and ``gnd``, connected to the supplies by convention;
- ports declared ``role: optional``, which get a not-connected placeholder;
- ports declared ``alias_of`` another port, merged onto that port's net;
- ports no device of the variant uses.

The ``bias_generation`` slot is not checked: its variant is constructed for
the combination, with a port for every rail it feeds.
"""
from __future__ import annotations

from ..models import ModuleVariant, TopologyTemplate

#: The ports every template wires by convention.
SUPPLY_PORTS = frozenset({"vdd", "gnd"})


def unwired_ports(variant: ModuleVariant, wired: set[str]) -> list[str]:
    """The ports of a variant that a device uses and nothing wires.

    :param variant: the module variant.
    :param wired: the port names the template wires for its slot.
    :returns: the names of the unwired ports, in the variant's port order.
    """
    used = {net for device in variant.devices for net in device.terminals.values()}
    return [p.name for p in variant.ports
            if p.name in used and p.name not in wired and p.name not in SUPPLY_PORTS
            and p.role != "optional" and p.alias_of is None]


def is_fully_wired(topology: TopologyTemplate,
                   variant_map: dict[str, ModuleVariant]) -> bool:
    """Return ``False`` if a variant has a port its devices use and the
    template leaves unwired.

    :param topology: the wiring template.
    :param variant_map: the combination's variants by slot name.
    :returns: ``True`` when every slot's variant is fully wired.
    """
    return not any(unwired_ports(variant_map[slot.name],
                                 set(topology.slot_connections(slot.name)))
                   for slot in topology.slots
                   if slot.category != "bias_generation" and slot.name in variant_map)
