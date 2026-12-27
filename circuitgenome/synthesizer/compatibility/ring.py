"""
Ring-oscillator rules for
:func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits` (issue #419).

A ring's frequency is set by its stage delay, so :func:`is_ring_uniform`
requires every ``delay_cell`` slot to hold the same variant: stages of mixed
variants would each have their own delay.

The ``vctrl_bias`` branch turns ``vctrl`` into the PMOS starving gate level
``vbp``.  A ring of NMOS-only starved inverters has no PMOS starving device,
so nothing reads ``vbp`` and the branch would only burn current:
:func:`prune_vctrl_bias` replaces it with an empty placeholder.  Templates
without these categories are unaffected by both.
"""
from __future__ import annotations

import dataclasses

from ..models import ModuleVariant


def _delay_cells(variant_map: dict[str, ModuleVariant]) -> list[ModuleVariant]:
    """The variants that fill a ring's ``delay_cell`` slots.

    :param variant_map: the combination's variants by slot name.
    :returns: the variants of category ``delay_cell``, in the map's order;
        empty for a template without such slots.
    """
    return [v for v in variant_map.values() if v.category == "delay_cell"]


def is_ring_uniform(variant_map: dict[str, ModuleVariant]) -> bool:
    """Return ``False`` if a ring's ``delay_cell`` slots use different variants.

    :param variant_map: the combination's variants by slot name; it may be
        partial (see :mod:`circuitgenome.synthesizer.compatibility`).
    :returns: ``False`` when two ``delay_cell`` variants have different
        names; ``True`` otherwise, and for a map with no delay cell.
    """
    return len({v.name for v in _delay_cells(variant_map)}) <= 1


def prune_vctrl_bias(variant: ModuleVariant,
                     variant_map: dict[str, ModuleVariant]) -> ModuleVariant:
    """Return an empty placeholder if no delay cell reads ``vbp``.

    :param variant: the ``vctrl_bias`` slot's variant.
    :param variant_map: the combination's variants.
    :returns: ``variant`` unchanged when a delay cell has a ``vbp`` port, or a
        copy with no ports and no devices.
    """
    if any(p.name == "vbp" for cell in _delay_cells(variant_map) for p in cell.ports):
        return variant
    return dataclasses.replace(variant, name="vctrl_bias_absent", ports=[], devices=[])
