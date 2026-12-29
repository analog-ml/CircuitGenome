"""
Current-source gate rule for
:func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits` (issue #498).

A bandgap's op-amp drives the gate of its PMOS current sources, which sits
one ``|Vgs|`` below ``vdd``: about 2.1 V on a 3.3 V supply.  The op-amp's
inputs rest on the PNP core, at 0.5 to 0.8 V.  Whether the op-amp's output
can rise to the gate's level follows from its first stage, as for a second
stage's gate (:mod:`~circuitgenome.synthesizer.compatibility.stage_interface`):

- An **NMOS pair** confines its output above its tail node, toward ``vdd``:
  the gate's level is inside its window.
- A **PMOS pair** confines its output below its own source, which sits one
  ``|Vgs|`` above the inputs, near 1.5 V.  The gate's level is out of reach.
  ngspice on GF180 shows the loop then settles with the op-amp's inputs
  tens of millivolts apart and the output far from 1.2 V; with the sources
  starved until their gate falls inside the window, the output moves about
  100 mV per volt of supply.
- A **folded cascode** is the exception: its pair's drains land on folding
  nodes that a cascode device of the other type holds near the far rail, and
  the output hangs between two cascode stacks, free of the pair's window.

:func:`is_source_gate_reachable` therefore keeps a combination when the pair
is of the type the gate's level suits
(:func:`~circuitgenome.synthesizer.compatibility.stage_interface.required_pair_type`),
or when the load folds.  The check is structural (no YAML tags): the gate's
level is read from the device the ``gate`` port drives, and a load folds
when one of its devices, of the other channel type than the pair, has its
source on a node the pair's drains feed (``in1``/``in2``).  A telescopic
load's cascode there is of the pair's own type, and a mirror load has no
device source there at all.  Templates without a ``current_sources`` slot on
the first stage's output are unaffected.
"""
from __future__ import annotations

from ..models import ModuleVariant, TopologyTemplate
from .stage_interface import LOAD_OUTPUT_PORTS, PAIR_DEVICE_TYPE, required_pair_type

#: The ``load`` ports the input pair's drains feed.
_PAIR_DRAIN_PORTS = ("in1", "in2")


def _folds(load: ModuleVariant, pair_type: str) -> bool:
    """Whether a load folds the pair's current onto a cascode of the other type.

    :param load: the ``load`` slot's variant.
    :param pair_type: the input pair's channel type, ``"nmos"`` or ``"pmos"``.
    :returns: ``True`` when a load device of the other channel type has its
        source on ``in1`` or ``in2``.
    """
    return any(dev.type in ("nmos", "pmos") and dev.type != pair_type
               and dev.terminals.get("s") in _PAIR_DRAIN_PORTS
               for dev in load.devices)


def is_source_gate_reachable(topology: TopologyTemplate,
                             variant_map: dict[str, ModuleVariant]) -> bool:
    """Return ``False`` if the op-amp's output cannot reach the level the
    current sources' gate needs.

    :param topology: the wiring template.
    :param variant_map: the combination's variants by slot name; it may be
        partial (see :mod:`circuitgenome.synthesizer.compatibility`).
    :returns: ``False`` when a ``current_sources`` slot's ``gate`` is on the
        first stage's output, the input pair is not of the type that level
        suits, and the load does not fold; ``True`` otherwise, and while
        ``variant_map`` does not hold all three slots.
    """
    sources = next((s.name for s in topology.slots if s.category == "current_sources"), None)
    input_pair, load = variant_map.get("input_pair"), variant_map.get("load")
    if sources not in variant_map or input_pair is None or load is None:
        return True
    output_nets = {net for port, net in topology.slot_connections("load").items()
                   if port in LOAD_OUTPUT_PORTS}
    if topology.slot_connections(sources).get("gate") not in output_nets:
        return True
    pair_type = PAIR_DEVICE_TYPE.get(input_pair.polarity)
    required = required_pair_type(variant_map[sources], port="gate")
    if pair_type is None or required is None or required == pair_type:
        return True
    return _folds(load, pair_type)
