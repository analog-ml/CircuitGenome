"""
Pass-gate buffer rule for
:func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits` (issue #397).

An LDO template may put a source follower (an ``output_stage`` slot) between
the error amplifier and the pass device's gate.  A follower shifts the level
by one ``Vgs``: a PMOS follower's input sits one ``|Vgs|`` *below* its
output, an NMOS follower's one ``Vgs`` *above*.

A PMOS pass device is turned down by a gate within about a threshold of
``vdd``.  An NMOS follower would then need its input above ``vdd``, where no
error amplifier's output can go; the mirror image holds for an NMOS pass
device and a PMOS follower.  No sizing can close that gap, so
:func:`is_pass_gate_buffer_compatible` keeps a follower only when its signal
device is of the pass device's type.

The check is structural (no YAML tags): the follower's signal device is the
one gated by its ``in`` port, the pass device the one gated by its ``gate``
port.  Templates without a follower on the pass gate are unaffected.
"""
from __future__ import annotations

from ..models import ModuleVariant, TopologyTemplate


def _gated_by(variant: ModuleVariant, port: str) -> str | None:
    """The type of the variant's device whose gate is ``port``, or ``None``.

    :param variant: the variant to look in.
    :param port: the name of the port the gate must be on.
    :returns: the type of the first such device (``"nmos"``/``"pmos"``), or
        ``None`` when no device has its gate on ``port``.
    """
    return next((d.type for d in variant.devices if d.terminals.get("g") == port), None)


def is_pass_gate_buffer_compatible(topology: TopologyTemplate,
                                   variant_map: dict[str, ModuleVariant]) -> bool:
    """Return ``False`` if a follower on the pass gate cannot turn the pass
    device down.

    :param topology: the wiring template.
    :param variant_map: the combination's variants by slot name; it may be
        partial (see :mod:`circuitgenome.synthesizer.compatibility`).
    :returns: ``False`` when an ``output_stage`` slot drives a ``pass_device``
        slot's gate net and the follower's signal device and the pass device
        are of different types; ``True`` otherwise, and while ``variant_map``
        does not hold both slots.
    """
    by_category = {s.category: s.name for s in topology.slots}
    pass_slot, buffer_slot = by_category.get("pass_device"), by_category.get("output_stage")
    if pass_slot not in variant_map or buffer_slot not in variant_map:
        return True
    gate_net = topology.slot_connections(pass_slot).get("gate")
    if topology.slot_connections(buffer_slot).get("out") != gate_net:
        return True
    follower = _gated_by(variant_map[buffer_slot], "in")
    passing = _gated_by(variant_map[pass_slot], "gate")
    return follower is None or passing is None or follower == passing
