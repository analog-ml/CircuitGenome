"""
Error-amplifier stage rule for
:func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits` (issue #548).

An LDO's two-stage error amplifier is the two-stage op-amp, so every gain
stage the op-amp takes would enter the LDO with no template change.  The
cascoded common-source stage (issue #544) is held back: it puts one more
node, and one more pole, inside the regulation loop, next to the pass
device's.  The LDO's loop model and its two-stage compensation rule
(``sizer/ldo/compensation.py``) read the error amplifier's second stage as a
single node, and have not been checked against that pole.

:func:`is_error_amplifier_stage_supported` therefore drops a combination
that puts a cascoded gain stage in a template with a pass device.  Issue
#548 either removes this rule, once the LDO sizer handles those circuits, or
keeps it with what the benchmark showed.

The check is structural (no YAML tags): a gain stage is cascoded when one of
its MOSFETs, other than the one its ``in`` port gates, has its source on the
drain of another of its MOSFETs of the same type.  Templates without a pass
device are unaffected.
"""
from __future__ import annotations

from ..models import ModuleVariant, TopologyTemplate

_SUPPLIES = ("vdd", "gnd")

#: The categories of an LDO's pass device: a PMOS, or an NMOS follower.
PASS_DEVICE_CATEGORIES = frozenset({"pass_device", "follower_pass_device"})


def is_cascoded(variant: ModuleVariant) -> bool:
    """Whether a stage variant has a cascode: a device gated from a bias
    rail, stacked on another of its own type.

    A source follower also sits on a device of its own type, its current
    source, but it is gated by the signal, so it does not count.

    :param variant: a stage variant, with an ``in`` port.
    :returns: ``True`` when a MOSFET of the variant that ``in`` does not gate
        has its source on the drain of another of its MOSFETs of the same
        type.
    """
    mosfets = [d for d in variant.devices if d.type in ("nmos", "pmos")]
    return any(upper.terminals.get("s") == lower.terminals.get("d")
               and upper.terminals.get("s") not in _SUPPLIES
               for upper in mosfets if upper.terminals.get("g") != "in"
               for lower in mosfets
               if upper is not lower and upper.type == lower.type)


def is_error_amplifier_stage_supported(topology: TopologyTemplate,
                                       variant_map: dict[str, ModuleVariant]) -> bool:
    """Return ``False`` if an LDO's error amplifier has a cascoded gain stage.

    :param topology: the wiring template.
    :param variant_map: the combination's variants by slot name.
    :returns: ``False`` when the template has a pass device
        (:data:`PASS_DEVICE_CATEGORIES`) and one of its
        ``amplification_stage`` slots holds a cascoded stage
        (:func:`is_cascoded`); ``True`` otherwise.
    """
    if not any(slot.category in PASS_DEVICE_CATEGORIES for slot in topology.slots):
        return True
    return not any(is_cascoded(variant_map[slot.name]) for slot in topology.slots
                   if slot.category == "amplification_stage" and slot.name in variant_map)
