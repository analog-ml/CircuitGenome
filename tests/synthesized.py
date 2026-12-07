"""Circuits for the tests, picked by the module variants they are built from.

A test names its circuit by its variants, never by its number in an
enumeration: the numbers move whenever a module or a filter changes.  Tests
that read numbered netlists from ``circuits/`` (not in the repository) skipped
everywhere, and by the time it was noticed the numbers named other circuits
(#213).
"""
from __future__ import annotations

from circuitgenome.synthesizer.loader import load_modules, load_topologies
from circuitgenome.synthesizer.netlist import to_flat_spice
from circuitgenome.synthesizer.synthesizer import enumerate_circuits

TWO_STAGE_SE = "two_stage_opamp_single_ended"

#: A two-stage op-amp that biases: PMOS pair, resistor load, mirror tail.
PLAIN_TWO_STAGE = {"input_pair": "differential_pair_pmos", "load": "resistor_load_gnd",
                   "tail_current": "current_mirror_tail_pmos",
                   "compensation": "miller_cap", "second_stage": "common_source_nmos"}

#: The same pair behind an NMOS active load, with a mirror tail.
ACTIVE_LOAD_TWO_STAGE = {**PLAIN_TWO_STAGE, "load": "active_load_nmos"}

#: A cascode tail: at ptm45's 1.0 V it has no headroom left, so the sizer
#: flags the design as unable to bias.
CASCODE_TAIL_TWO_STAGE = {**ACTIVE_LOAD_TWO_STAGE,
                          "tail_current": "cascode_current_mirror_tail_pmos"}

#: A wide-swing telescopic load: at ptm45's 1.0 V the sizer's bias checks
#: pass, but the SPICE operating point puts the load and bias devices in
#: triode.
RAILS_IN_SPICE_TWO_STAGE = {**PLAIN_TWO_STAGE,
                            "load": "telescopic_cascode_load_wideswing_pmos"}


def make_circuit(topology_name: str, variant_filter: dict[str, str] | None = None,
                 include_unsupported: bool = False, include_infeasible: bool = False):
    """The first enumerated circuit of a topology built from the given variants.

    :param topology_name: The topology's name, e.g. ``"two_stage_opamp_single_ended"``.
    :param variant_filter: Slot name to variant name; ``None`` takes the first
        circuit.
    :param include_unsupported: Also enumerate parked variants
        (``inverter_based_input`` #113, ``differential_ota_second_stage`` #114).
    :param include_infeasible: Also enumerate bias-infeasible variants (e.g.
        the FD ``cmfb_absent`` combinations, #208).
    :returns: ``(topology, circuit)``.
    :raises ValueError: When no circuit matches.
    """
    topology = next(t for t in load_topologies() if t.name == topology_name)
    config = {"include_unsupported": include_unsupported,
              "include_infeasible": include_infeasible}
    for circuit in enumerate_circuits(topology, load_modules(), config=config):
        if variant_filter is None:
            return topology, circuit
        if all(circuit.variant_map.get(k, {}).name == v for k, v in variant_filter.items()):
            return topology, circuit
    raise ValueError(f"No matching circuit found for {topology_name} with {variant_filter}")


def two_stage_netlist(variants: dict[str, str]) -> str:
    """Flat SPICE netlist of the single-ended two-stage op-amp built from ``variants``.

    :param variants: Slot name to variant name, e.g. :data:`PLAIN_TWO_STAGE`.
    :returns: The netlist text.
    """
    _topology, circuit = make_circuit(TWO_STAGE_SE, variants)
    return to_flat_spice(circuit)
