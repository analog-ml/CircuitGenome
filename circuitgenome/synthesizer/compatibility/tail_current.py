"""
``tail_current``-slot compatibility filter and pruning for
:func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits`.

Every op-amp topology has a ``tail_current`` slot, wired
``input_pair.tail -> net_tail <- tail_current.out``. But only the 4
``differential_pair_*`` ``input_pair`` variants actually reference their
``tail`` port from a device terminal (``s``/``b: tail`` on the tail
transistor, or ``t2: tail`` on the degenerated variants' tail resistor).
The fifth ``input_pair`` variant, ``inverter_based_input`` -- two
back-to-back CMOS inverters -- is self-biased by design and never
references ``tail``, so for that variant ``net_tail`` is a floating,
single-terminal node and ``tail_current`` is synthesized dead.

Without a filter, every ``tail_current`` variant would be enumerated for
every combination, but for ``inverter_based_input`` the choice between them
makes zero difference to the assembled circuit -- pure combinatorial
duplication, plus dead ``tail_current_*`` devices and an unnecessarily
"needed" bias rail 7 (``tail_current.bias``).

:func:`is_tail_current_compatible` collapses this duplication: for an
``input_pair`` that doesn't reference ``tail``, only the canonical
:data:`CANONICAL_TAIL_CURRENT_VARIANT` is allowed through.
:func:`prune_tail_current` then empties that variant's ports/devices for
those combinations, so it contributes no devices and ``tail_current.bias``
is no longer "needed" (see
:func:`~circuitgenome.synthesizer.bias_construction.required_rail_kinds`).

Both the filter and the prune are required together, exactly as with
:func:`~circuitgenome.synthesizer.compatibility.cmfb.is_cmfb_compatible`/
:func:`~circuitgenome.synthesizer.compatibility.cmfb.prune_cmfb`:
the enumeration tries every ``tail_current`` variant for every
combination *before* pruning runs. If :func:`prune_tail_current` ran
unconditionally with no filter, every choice for an
``inverter_based_input`` combination would be pruned to the same empty
``tail_current_absent`` placeholder -- and since pruning happens before the
circuit name is computed, that would yield one
:class:`~circuitgenome.synthesizer.models.SynthesizedCircuit` per variant, with
identical devices *and* identical names for what should be one circuit.
:func:`is_tail_current_compatible` prevents this by rejecting all but
:data:`CANONICAL_TAIL_CURRENT_VARIANT` up front, so
:func:`prune_tail_current` only ever empties that one canonical choice -- 1
circuit per ``(inverter_based_input, load, ...)`` combination, not one per
``tail_current`` variant.

To extend: tag a new or edited ``input_pair`` variant's tail-side device
terminal(s) with ``tail`` to make it a genuine ``tail_current`` consumer --
no code changes needed here. A new self-biased, no-tail ``input_pair``
variant is automatically treated like ``inverter_based_input``.
"""
from __future__ import annotations
import dataclasses

from ..models import ModuleVariant

CANONICAL_TAIL_CURRENT_VARIANT = "current_mirror_tail_pmos"
#: The empty placeholder :func:`prune_tail_current` leaves in the slot.
PRUNED_TAIL_CURRENT_VARIANT = "tail_current_absent"


def _input_pair_uses_tail(input_pair: ModuleVariant) -> bool:
    """Return ``True`` if any of *input_pair*'s devices reference its ``tail`` port.

    :param input_pair: the ``input_pair`` slot's variant.
    :returns: ``True`` when a device has a terminal on ``tail``; ``False``
        otherwise.
    """
    return any("tail" in dev.terminals.values() for dev in input_pair.devices)


def is_tail_current_compatible(variant_map: dict[str, ModuleVariant]) -> bool:
    """Return ``False`` if ``tail_current``'s variant choice is irrelevant for this combination.

    If ``input_pair`` references its ``tail`` port (all 4
    ``differential_pair_*`` variants), every ``tail_current`` variant
    supplies a real bias current and remains distinct. For
    ``inverter_based_input`` -- which is self-biased and never references
    ``tail`` -- ``tail_current.out`` drives nothing, so only
    :data:`CANONICAL_TAIL_CURRENT_VARIANT` is allowed through -- the other
    variants would otherwise be enumerated as duplicate no-op circuits.
    The placeholder :func:`prune_tail_current` leaves passes too, so
    :func:`~circuitgenome.synthesizer.synthesizer.build_circuit` accepts the
    variants of a circuit it built.  A template with no ``tail_current``
    slot (a comparator's tail is a ``clocked_tail``) is unaffected.

    :param variant_map: the combination's variants by slot name; it may be
        partial (see :mod:`circuitgenome.synthesizer.compatibility`).
    :returns: ``False`` for a ``tail_current`` variant other than the
        canonical one under an input pair that needs no tail; ``True``
        otherwise, and while ``variant_map`` holds no ``tail_current`` or no
        ``input_pair``.
    """
    if "tail_current" not in variant_map or "input_pair" not in variant_map:
        return True
    if _input_pair_uses_tail(variant_map["input_pair"]):
        return True
    return variant_map["tail_current"].name in (CANONICAL_TAIL_CURRENT_VARIANT,
                                                PRUNED_TAIL_CURRENT_VARIANT)


def prune_tail_current(variant: ModuleVariant, input_pair: ModuleVariant) -> ModuleVariant:
    """Return an empty placeholder if *input_pair* doesn't consume ``tail_current.out``.

    If *input_pair* references its ``tail`` port, *variant* is returned
    unchanged. Otherwise, returns a copy of *variant* with no ports and no
    devices -- it contributes nothing to the assembled circuit, ``net_tail``
    is no longer left floating, and ``tail_current.bias`` is no longer
    "needed" by
    :func:`~circuitgenome.synthesizer.bias_construction.required_rail_kinds`.

    :param variant: the ``tail_current`` slot's variant.
    :param input_pair: the ``input_pair`` slot's variant.
    :returns: *variant* itself for an input pair that uses its ``tail``
        port; otherwise a copy named ``tail_current_absent`` with no ports
        and no devices.
    """
    if _input_pair_uses_tail(input_pair):
        return variant
    return dataclasses.replace(variant, name=PRUNED_TAIL_CURRENT_VARIANT, ports=[], devices=[])
