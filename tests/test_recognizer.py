import itertools
import random

import pytest

from circuitgenome.synthesizer.loader import load_modules, load_topologies
from circuitgenome.synthesizer.synthesizer import enumerate_circuits
from circuitgenome.synthesizer.netlist import to_flat_spice
from circuitgenome.synthesizer.models import Device
from circuitgenome.recognizer.netlist_parser import parse
from circuitgenome.recognizer import subcircuit_recognizer
from circuitgenome.recognizer.models import PatternDef, PatternDevice
from circuitgenome.recognizer.subcircuit_recognizer import (
    _check_same_net, _find_assignments, load_patterns, recognize)
from circuitgenome.recognizer.functional_block_recognizer import assign_slots, group_by_category

from tests.synthesized import make_circuit

# For inverter_based_input, enumerate_circuits accepts only the canonical tail
# variant and prunes it to tail_current_absent (0 devices); see
# circuitgenome/synthesizer/compatibility/tail_current.py.
_CANONICAL_TAIL = "current_mirror_tail_pmos"

# inverter_based_input is parked as unsupported for synthesis (issue #113:
# no fixed-Vgs sizing path), but the recognizer must still handle external
# netlists containing it, so the round-trip builders opt back in.
_INCLUDE_UNSUPPORTED = {"include_unsupported": True}


def _expected_pattern_name(variant):
    """The pattern each slot's variant should resolve to.  The constructed
    bias generator resolves to constructed_bias when it has PMOS-referenced
    legs or a cascode leg (a floor resistor -- a shape the legacy hook
    cannot claim); purely NMOS-referenced diode/mirror shapes (and the bare
    master) keep the historical diode_connected_mosfet_bias pattern, whose
    hook discovers the identical device set (see
    hooks.constructed_bias_legs)."""
    if variant.category == "bias_generation":
        constructed = any(
            d.terminals.get("g") == "pref" or d.type == "resistor"
            for d in variant.devices
        )
        return "constructed_bias" if constructed else "diode_connected_mosfet_bias"
    return variant.name


_MODULES = None


def _get_modules():
    global _MODULES
    if _MODULES is None:
        _MODULES = load_modules()
    return _MODULES


def _filled_slots(netlist_text, topology):
    """What the sizer reads from a recognition: each slot's pattern and devices.

    :param netlist_text: The flat SPICE netlist.
    :param topology: The template the netlist was synthesized from.
    :returns: Slot name to ``(pattern name, sorted device refs)``.
    """
    fbr_result = assign_slots(recognize(parse(netlist_text)), topology)
    return {slot: (assigned.pattern_name, sorted(d.ref for d in assigned.structure.devices))
            for slot, assigned in fbr_result.slot_assignments.items()}


def _reordered(netlist_text, order):
    """The same netlist with its device lines in another order.

    :param netlist_text: The flat SPICE netlist.
    :param order: Takes the list of device lines and returns it reordered.
    :returns: The netlist text, ``.subckt`` and ``.ends`` lines in place.
    """
    head, *body, tail = netlist_text.splitlines()
    return "\n".join([head, *order(body), tail]) + "\n"


def _assert_line_order_does_not_matter(circuit, topology):
    """The slots fill the same way whatever order the netlist lists its devices in.

    Reversing the lines flips the order of every pair of devices; the seeded
    shuffle flips only some of them.

    :param circuit: The synthesized circuit.
    :param topology: The template it was synthesized from.
    """
    netlist_text = to_flat_spice(circuit)
    expected = _filled_slots(netlist_text, topology)
    for label, order in (("reversed", lambda body: body[::-1]),
                         ("shuffled", lambda body: random.Random(0).sample(body, len(body)))):
        assert _filled_slots(_reordered(netlist_text, order), topology) == expected, (
            f"{label} device lines change the slots of {circuit.name}")

# Combos covering every reachable one_stage_opamp variant: all 5
# input_pair, every single-ended-reachable load variant
# (current_source_load_* are pruned from single-ended topologies by
# circuitgenome/synthesizer/compatibility/load_branch.py, issue #112), and
# every tail_current variant enumerated by default (the stacked-diode
# cascode tails are bias_infeasible).  The bias generator is constructed
# per combination from the consumer demands
# (synthesizer/bias_construction.py);
# _expected_pattern_name resolves which recognizer pattern each constructed
# shape lands on.
_ONE_STAGE_COMBOS = [
    # ── input_pair: differential_pair_pmos ──────────────────────────────────
    ("differential_pair_pmos",            "telescopic_cascode_load_pmos",                 "current_mirror_tail_pmos"),
    ("differential_pair_pmos",            "telescopic_cascode_load_wideswing_pmos",       "current_mirror_tail_pmos"),
    ("differential_pair_pmos",            "resistor_load_gnd",                            "resistor_tail_vdd"),
    ("differential_pair_pmos",            "active_load_nmos",                             "cascode_current_mirror_tail_pmos"),
    # ── input_pair: differential_pair_nmos ──────────────────────────────────
    ("differential_pair_nmos",            "active_load_pmos",                             "current_mirror_tail_nmos"),
    ("differential_pair_nmos",            "resistor_load_vdd",                            "resistor_tail_gnd"),
    ("differential_pair_nmos",            "telescopic_cascode_load_nmos",                 "cascode_current_mirror_tail_nmos"),
    ("differential_pair_nmos",            "telescopic_cascode_load_wideswing_nmos",       "cascode_current_mirror_tail_nmos"),
    # ── input_pair: degenerated variants ────────────────────────────────────
    ("differential_pair_nmos_degenerated","folded_cascode_load_nmos_input_single_output", "resistor_tail_gnd"),
    ("differential_pair_pmos_degenerated","folded_cascode_load_pmos_input_single_output", "resistor_tail_vdd"),
    # ── input_pair: inverter_based_input (tail pruned to absent) ────────────
    ("inverter_based_input",              "folded_cascode_load_nmos_input_single_output", _CANONICAL_TAIL),
]


@pytest.fixture(scope="module")
def one_stage_fixtures():
    modules = load_modules()
    topology = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    return modules, topology


@pytest.mark.parametrize("input_pair,load,tail_current", _ONE_STAGE_COMBOS)
def test_round_trip_one_stage_opamp(
    one_stage_fixtures, input_pair, load, tail_current
):
    modules, topology = one_stage_fixtures
    simple_modules = {
        "input_pair":      [v for v in modules["input_pair"]      if v.name == input_pair],
        "load":            [v for v in modules["load"]            if v.name == load],
        "tail_current":    [v for v in modules["tail_current"]    if v.name == tail_current],
        "cmfb":            modules["cmfb"],
        "compensation":    modules["compensation"],
        "amplification_stage": modules["amplification_stage"],
        "output_stage":    modules["output_stage"],
    }
    # telescopic_cascode_load_nmos is bias_infeasible (issue #189), so the
    # round-trip builder opts into both unsupported and infeasible variants.
    circuit = next(enumerate_circuits(
        topology, simple_modules,
        {**_INCLUDE_UNSUPPORTED, "include_infeasible": True}))

    sr_result = recognize(parse(to_flat_spice(circuit)))

    assert sr_result.unrecognized_devices == [], (
        f"unrecognized: {[d.ref for d in sr_result.unrecognized_devices]}"
    )

    fbr_result = assign_slots(sr_result, topology)

    for slot_name, variant in circuit.variant_map.items():
        if not variant.devices:
            continue
        expected = _expected_pattern_name(variant)
        assigned = fbr_result.slot_assignments.get(slot_name)
        assert assigned is not None, (
            f"slot {slot_name!r} missing; expected {expected!r}"
        )
        assert assigned.pattern_name == expected, (
            f"slot {slot_name!r}: expected {expected!r}, got {assigned.pattern_name!r}"
        )
    _assert_line_order_does_not_matter(circuit, topology)


# ─── stacked-diode cascode tail round-trip (design-space exploration) ───────
#
# The stacked-diode cascode tails (issue #111) are tagged bias_infeasible, so
# the round-trip builder opts back in with include_infeasible. They are
# functionally-correct wiring the recognizer must still identify (a DSE run or
# an external stacked netlist), and each resolves to its own 4-device pattern
# (distinct from the 3-device wide-swing cascode_current_mirror_tail_* shape).
_INCLUDE_INFEASIBLE = {"include_infeasible": True}

_STACKED_TAIL_COMBOS = [
    ("differential_pair_pmos", "active_load_nmos", "stacked_cascode_current_mirror_tail_pmos"),
    ("differential_pair_nmos", "active_load_pmos", "stacked_cascode_current_mirror_tail_nmos"),
]


@pytest.mark.parametrize("input_pair,load,tail_current", _STACKED_TAIL_COMBOS)
def test_round_trip_stacked_cascode_tail(one_stage_fixtures, input_pair, load, tail_current):
    modules, topology = one_stage_fixtures
    simple_modules = {
        "input_pair":      [v for v in modules["input_pair"]   if v.name == input_pair],
        "load":            [v for v in modules["load"]         if v.name == load],
        "tail_current":    [v for v in modules["tail_current"] if v.name == tail_current],
        "cmfb":            modules["cmfb"],
        "compensation":    modules["compensation"],
        "amplification_stage": modules["amplification_stage"],
        "output_stage":    modules["output_stage"],
    }
    circuit = next(enumerate_circuits(topology, simple_modules, _INCLUDE_INFEASIBLE))

    sr_result = recognize(parse(to_flat_spice(circuit)))
    assert sr_result.unrecognized_devices == [], (
        f"unrecognized: {[d.ref for d in sr_result.unrecognized_devices]}"
    )

    fbr_result = assign_slots(sr_result, topology)
    assigned = fbr_result.slot_assignments.get("tail_current")
    assert assigned is not None, "tail_current slot missing"
    assert assigned.pattern_name == tail_current, (
        f"expected {tail_current!r}, got {assigned.pattern_name!r}"
    )
    _assert_line_order_does_not_matter(circuit, topology)


# ─── two_stage single-ended round-trip (plain + buffered) ───────────────────
#
# Each combo carries an amplification-stage variant and an optional follower.
# The two source followers (common_drain_pmos/common_drain_nmos) moved to the
# output_stage category (issue #125) and can no longer be a gain stage, so
# every follower row targets two_stage_opamp_buffered_single_ended with the follower
# in its output_stage slot and a level-matched common-source amp stage in the
# second_stage slot; the follower-free rows keep the plain
# two_stage_opamp_single_ended topology.
#
# Combos cover all 3 compensation variants, the common-source amplification
# stages (plain and cascoded) and both followers, and all 5 input_pair
# variants across representative base combinations (current_source_load_*
# are pruned from single-ended topologies by
# circuitgenome/synthesizer/compatibility/load_branch.py, issue #112).
# The stage-interface filter
# (circuitgenome/synthesizer/compatibility/stage_interface.py) restricts each
# tagged pair to the level-reachable amplification stages: pmos pairs take
# common_source_nmos, nmos pairs take common_source_pmos (each plain or
# cascoded), inverter_based_input takes any. It does not constrain the
# follower: either one goes with either pair.
# differential_ota_second_stage cannot appear here even via
# include_unsupported: in a 2-stage topology every compensation variant
# wraps it directly, and the compensation parity filter rejects a
# non-inverting stage with gain (issue #114) -- its round-trip coverage
# lives in the buffered 3-stage NMC combos.
# The constructed bias generator picks its stage-rail leg from the
# amplification/output stage (common_source_nmos/common_drain_pmos: gate_vdd;
# common_source_pmos/common_drain_nmos: gate_gnd) and its rail-7 leg from
# the tail's reference diode; see _ONE_STAGE_COMBOS comment.
_TWO_STAGE_COMBOS = [
    # fmt: off
    # input_pair                           load                                            tail_current                compensation                        amp_stage             follower
    ("differential_pair_pmos",             "telescopic_cascode_load_pmos",                 "current_mirror_tail_pmos", "miller_cap",                       "common_source_nmos",       None),
    ("differential_pair_pmos",             "resistor_load_gnd",                            "resistor_tail_vdd",        "miller_cap",                       "common_source_nmos",       "common_drain_pmos"),
    ("differential_pair_pmos",             "active_load_nmos",                             "current_mirror_tail_pmos", "miller_cap",                       "common_source_nmos",       "common_drain_pmos"),
    ("differential_pair_pmos",             "resistor_load_gnd",                            "resistor_tail_vdd",        "miller_cap_with_nulling_resistor", "common_source_nmos",       None),
    ("differential_pair_nmos",             "active_load_pmos",                             "current_mirror_tail_nmos", "miller_cap_with_nulling_resistor", "common_source_pmos",  "common_drain_nmos"),
    ("differential_pair_nmos",             "active_load_pmos",                             "resistor_tail_gnd",        "miller_cap_with_nulling_resistor", "common_source_pmos",  None),
    ("differential_pair_nmos",             "resistor_load_vdd",                            "resistor_tail_gnd",        "indirect_compensation",            "common_source_pmos",  None),
    ("differential_pair_nmos",             "telescopic_cascode_load_nmos",                 "resistor_tail_gnd",        "indirect_compensation",            "common_source_pmos",  "common_drain_nmos"),
    ("differential_pair_nmos_degenerated", "folded_cascode_load_nmos_input_single_output", "resistor_tail_gnd",        "indirect_compensation",            "common_source_pmos",  "common_drain_nmos"),
    ("differential_pair_pmos_degenerated", "folded_cascode_load_pmos_input_single_output", "resistor_tail_vdd",        "miller_cap",                       "common_source_nmos",       None),
    ("inverter_based_input",               "folded_cascode_load_pmos_input_single_output", _CANONICAL_TAIL,            "miller_cap_with_nulling_resistor", "common_source_nmos",       "common_drain_pmos"),
    # The cascoded common-source stages (issue #544).  A folded or telescopic
    # cascode load's output leg has the same four-device shape (a rail-side
    # device and a cascode on each side of one node), so those loads are here.
    ("differential_pair_pmos",             "active_load_nmos",                             "current_mirror_tail_pmos", "miller_cap",                       "cascode_common_source_nmos", None),
    ("differential_pair_nmos",             "active_load_pmos",                             "resistor_tail_gnd",        "indirect_compensation",            "cascode_common_source_pmos", None),
    ("differential_pair_pmos",             "folded_cascode_load_pmos_input_single_output", "cascode_current_mirror_tail_pmos", "miller_cap_with_nulling_resistor", "cascode_common_source_nmos", None),
    ("differential_pair_nmos_degenerated", "folded_cascode_load_nmos_input_single_output", "current_mirror_tail_nmos", "miller_cap",                       "cascode_common_source_pmos", "common_drain_nmos"),
    ("differential_pair_pmos",             "telescopic_cascode_load_wideswing_pmos",       "resistor_tail_vdd",        "indirect_compensation",            "cascode_common_source_nmos", "common_drain_pmos"),
    ("differential_pair_nmos",             "resistor_load_vdd",                            "cascode_current_mirror_tail_nmos", "miller_cap",               "cascode_common_source_pmos", "common_drain_pmos"),
    # fmt: on
]


@pytest.fixture(scope="module")
def two_stage_fixtures():
    modules = load_modules()
    plain = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    buffered = next(t for t in load_topologies() if t.name == "two_stage_opamp_buffered_single_ended")
    return modules, plain, buffered


@pytest.mark.parametrize(
    "input_pair,load,tail_current,compensation,amp_stage,follower",
    _TWO_STAGE_COMBOS,
)
def test_round_trip_two_stage_opamp(
    two_stage_fixtures,
    input_pair, load, tail_current, compensation, amp_stage, follower,
):
    modules, plain, buffered = two_stage_fixtures
    topology = buffered if follower else plain
    # include_unsupported only for the parked inverter_based_input pair (the
    # followers are no longer parked); include_infeasible for the
    # bias_infeasible telescopic_cascode_load_nmos (issue #189).
    config: dict = {}
    if input_pair == "inverter_based_input":
        config["include_unsupported"] = True
    if load == "telescopic_cascode_load_nmos":
        config["include_infeasible"] = True
    simple_modules = {
        "input_pair":         [v for v in modules["input_pair"]         if v.name == input_pair],
        "load":               [v for v in modules["load"]               if v.name == load],
        "tail_current":       [v for v in modules["tail_current"]       if v.name == tail_current],
        "compensation":       [v for v in modules["compensation"]       if v.name == compensation],
        "amplification_stage":[v for v in modules["amplification_stage"] if v.name == amp_stage],
    }
    if follower:
        simple_modules["output_stage"] = [v for v in modules["output_stage"] if v.name == follower]
    circuit = next(enumerate_circuits(topology, simple_modules, config))

    sr_result = recognize(parse(to_flat_spice(circuit)))

    assert sr_result.unrecognized_devices == [], (
        f"unrecognized: {[d.ref for d in sr_result.unrecognized_devices]}"
    )

    fbr_result = assign_slots(sr_result, topology)

    for slot_name, variant in circuit.variant_map.items():
        if not variant.devices:
            continue
        expected = _expected_pattern_name(variant)
        assigned = fbr_result.slot_assignments.get(slot_name)
        assert assigned is not None, (
            f"slot {slot_name!r} missing; expected {expected!r}"
        )
        assert assigned.pattern_name == expected, (
            f"slot {slot_name!r}: expected {expected!r}, got {assigned.pattern_name!r}"
        )
    _assert_line_order_does_not_matter(circuit, topology)


# ─── two_stage_opamp_fully_differential round-trip ──────────────────────────
#
# The combos cover every cmfb variant, all 3 compensation variants on each of
# comp_p and comp_n independently (including asymmetric comps that
# exercise FBR's same-category disambiguation), the common-source
# amplification stages (plain and cascoded) and the two followers (the
# stage-interface filter restricts pmos pairs to common_source_nmos and
# nmos pairs to common_source_pmos on both output paths;
# differential_ota_second_stage is excluded like in _TWO_STAGE_COMBOS --
# comp_p/comp_n wrap the stage directly, so the compensation parity filter
# rejects it, issue #114), and all 4
# input_pair variants reachable with differential-output
# loads (inverter_based_input excluded: it needs a neutral-load topology).
# Only the output_cardinality "differential" loads --
# folded_cascode_load_*_input_differential_output and the CMFB-driven
# current_source_load_* (issue #112) -- produce a real (non-absent) cmfb
# instance; all other loads get cmfb_absent and cannot test the cmfb
# patterns. The current_source_load_* combos round-trip those loads here
# (their only reachable templates are fully-differential ones).  A real cmfb makes rail 4 gate_gnd (its NMOS tail
# gate), so every FD-with-real-cmfb constructed generator mixes flavors and
# resolves to the constructed_bias pattern -- the consumer sets the retired
# flavor filter used to route to resistor_bias only (and whose
# current_mirror_tail_nmos pairings hit the historical B1 mis-recognition)
# are exactly the ones the per-leg construction and per-leg recognition now
# handle first-class.
# The follower rows (follower set) target two_stage_opamp_buffered_fully_differential
# with the follower in both output_stage_p/n slots and a level-matched CS amp
# in both second_stage_p/n slots; the follower-free rows keep the plain
# topology. is_half_symmetric (issue #208) forces both output paths onto the
# same amp and the same follower, so amp_stage/follower are
# single per row. Compensation asymmetry (comp_p != comp_n) is preserved to
# keep exercising FBR's same-category disambiguation.
_TWO_STAGE_FULLY_DIFF_COMBOS = [
    # fmt: off
    # input_pair                             load                                                  tail_current                         cmfb                     comp_p                              comp_n                              amp_stage             follower
    ("differential_pair_pmos",              "folded_cascode_load_pmos_input_differential_output",  "current_mirror_tail_pmos",          "resistive_sense_cmfb_pmos_mirror",  "miller_cap",                       "miller_cap",                       "common_source_nmos",       None),
    ("differential_pair_pmos",              "folded_cascode_load_pmos_input_differential_output",  "resistor_tail_vdd",                 "dda_cmfb_pmos_mirror",              "miller_cap_with_nulling_resistor",  "miller_cap_with_nulling_resistor",  "common_source_nmos",       "common_drain_pmos"),
    ("differential_pair_pmos",              "folded_cascode_load_pmos_input_differential_output",  "cascode_current_mirror_tail_pmos",  "resistive_sense_cmfb_pmos_mirror",  "indirect_compensation",            "indirect_compensation",            "common_source_nmos",       None),
    ("differential_pair_pmos",              "folded_cascode_load_pmos_input_differential_output",  "current_mirror_tail_pmos",          "dda_cmfb_pmos_mirror",              "miller_cap",                       "miller_cap_with_nulling_resistor",  "common_source_nmos",       "common_drain_pmos"),
    ("differential_pair_nmos",              "folded_cascode_load_nmos_input_differential_output",  "resistor_tail_gnd",                 "resistive_sense_cmfb_nmos_mirror",  "miller_cap",                       "indirect_compensation",            "common_source_pmos",  None),
    ("differential_pair_nmos",              "folded_cascode_load_nmos_input_differential_output",  "resistor_tail_gnd",                 "dda_cmfb_nmos_mirror",              "indirect_compensation",            "miller_cap",                       "common_source_pmos",  "common_drain_nmos"),
    ("differential_pair_nmos",              "folded_cascode_load_nmos_input_differential_output",  "cascode_current_mirror_tail_nmos",  "resistive_sense_cmfb_nmos_mirror",  "miller_cap_with_nulling_resistor",  "indirect_compensation",            "common_source_pmos",  "common_drain_nmos"),
    ("differential_pair_nmos",              "folded_cascode_load_nmos_input_differential_output",  "resistor_tail_gnd",                 "dda_cmfb_nmos_mirror",              "miller_cap",                       "miller_cap_with_nulling_resistor",  "common_source_pmos",  None),
    ("differential_pair_pmos_degenerated",  "folded_cascode_load_pmos_input_differential_output",  "resistor_tail_vdd",                 "resistive_sense_cmfb_pmos_mirror",  "miller_cap_with_nulling_resistor",  "miller_cap_with_nulling_resistor",  "common_source_nmos",       None),
    ("differential_pair_nmos_degenerated",  "folded_cascode_load_nmos_input_differential_output",  "cascode_current_mirror_tail_nmos",  "dda_cmfb_nmos_mirror",              "indirect_compensation",            "indirect_compensation",            "common_source_pmos",  "common_drain_nmos"),
    ("differential_pair_pmos",              "folded_cascode_load_pmos_input_differential_output",  "resistor_tail_vdd",                 "dda_cmfb_pmos_mirror",              "indirect_compensation",            "indirect_compensation",            "common_source_nmos",       "common_drain_pmos"),
    ("differential_pair_pmos",              "current_source_load_nmos",                             "current_mirror_tail_pmos",          "resistive_sense_cmfb_nmos_mirror",  "miller_cap",                       "miller_cap",                       "common_source_nmos",       None),
    ("differential_pair_nmos",              "current_source_load_pmos",                             "current_mirror_tail_nmos",          "dda_cmfb_pmos_mirror",              "indirect_compensation",            "indirect_compensation",            "common_source_pmos",  None),
    # Resistor loads (issue #160): the FD load slot wires its nets under
    # out1/out2, which the resistor_load_* patterns must expose or every load
    # candidate scores 0 and the slot is filled arbitrarily (the tail mirror
    # won, leaving r1/r2_load slotless and unsized). The cmfb column becomes
    # cmfb_absent via the compatibility hook (resistor loads set their own CM).
    ("differential_pair_pmos",              "resistor_load_gnd",                                    "current_mirror_tail_pmos",          "resistive_sense_cmfb_pmos_mirror",  "miller_cap",                       "miller_cap",                       "common_source_nmos",       None),
    ("differential_pair_nmos",              "resistor_load_vdd",                                    "current_mirror_tail_nmos",          "resistive_sense_cmfb_pmos_mirror",  "miller_cap",                       "miller_cap",                       "common_source_pmos",  None),
    # Active loads (issue #216): same gap as #160 -- without out1/out2 pins on
    # active_load_* every load candidate scores 0, and the tail mirror (which
    # also matches the active-load pattern) took the slot.
    ("differential_pair_pmos",              "active_load_nmos",                                     "current_mirror_tail_pmos",          "resistive_sense_cmfb_pmos_mirror",  "miller_cap",                       "miller_cap",                       "common_source_nmos",       None),
    ("differential_pair_nmos",              "active_load_pmos",                                     "current_mirror_tail_nmos",          "resistive_sense_cmfb_pmos_mirror",  "miller_cap",                       "miller_cap",                       "common_source_pmos",  None),
    ("differential_pair_pmos",              "active_load_nmos",                                     "current_mirror_tail_pmos",          "resistive_sense_cmfb_pmos_mirror",  "miller_cap",                       "miller_cap",                       "common_source_nmos",       "common_drain_pmos"),
    ("differential_pair_nmos",              "active_load_pmos",                                     "current_mirror_tail_nmos",          "resistive_sense_cmfb_pmos_mirror",  "miller_cap",                       "miller_cap",                       "common_source_pmos",  "common_drain_nmos"),
    # The cascoded common-source stages (issue #544), plain and buffered.
    ("differential_pair_pmos",              "folded_cascode_load_pmos_input_differential_output",  "current_mirror_tail_pmos",          "resistive_sense_cmfb_pmos_mirror",  "miller_cap",                       "indirect_compensation",            "cascode_common_source_nmos", None),
    ("differential_pair_nmos",              "folded_cascode_load_nmos_input_differential_output",  "cascode_current_mirror_tail_nmos",  "dda_cmfb_nmos_mirror",              "miller_cap_with_nulling_resistor",  "miller_cap",                       "cascode_common_source_pmos", "common_drain_nmos"),
    ("differential_pair_nmos",              "current_source_load_pmos",                             "current_mirror_tail_nmos",          "resistive_sense_cmfb_pmos_mirror",  "miller_cap",                       "miller_cap",                       "cascode_common_source_pmos", None),
    # fmt: on
]


@pytest.fixture(scope="module")
def two_stage_fully_diff_fixtures():
    modules = load_modules()
    plain = next(t for t in load_topologies() if t.name == "two_stage_opamp_fully_differential")
    buffered = next(t for t in load_topologies() if t.name == "two_stage_opamp_buffered_fully_differential")
    return modules, plain, buffered


@pytest.mark.parametrize(
    "input_pair,load,tail_current,cmfb,comp_p,comp_n,amp_stage,follower",
    _TWO_STAGE_FULLY_DIFF_COMBOS,
)
def test_round_trip_two_stage_fully_diff(
    two_stage_fully_diff_fixtures,
    input_pair, load, tail_current, cmfb,
    comp_p, comp_n, amp_stage, follower,
):
    modules, plain, buffered = two_stage_fully_diff_fixtures
    topology = buffered if follower else plain
    simple_modules = {
        "input_pair":      [v for v in modules["input_pair"]      if v.name == input_pair],
        "load":            [v for v in modules["load"]            if v.name == load],
        "tail_current":    [v for v in modules["tail_current"]    if v.name == tail_current],
        "cmfb":            [v for v in modules["cmfb"]            if v.name == cmfb],
        # Both comp variants must be present so enumerate_circuits can fill
        # comp_p and comp_n independently; it maps by slot.category, not name.
        "compensation":    [v for v in modules["compensation"]    if v.name in (comp_p, comp_n)],
        "amplification_stage": [v for v in modules["amplification_stage"] if v.name == amp_stage],
    }
    if follower:
        simple_modules["output_stage"] = [v for v in modules["output_stage"] if v.name == follower]
    # The resistor/active-load rows are cmfb_absent combinations, skipped by
    # default (issue #208); the pinned pool keeps the flag from adding others.
    circuit = next(enumerate_circuits(topology, simple_modules, _INCLUDE_INFEASIBLE))

    sr_result = recognize(parse(to_flat_spice(circuit)))

    assert sr_result.unrecognized_devices == [], (
        f"unrecognized: {[d.ref for d in sr_result.unrecognized_devices]}"
    )

    fbr_result = assign_slots(sr_result, topology)

    for slot_name, variant in circuit.variant_map.items():
        if not variant.devices:
            continue
        expected = _expected_pattern_name(variant)
        assigned = fbr_result.slot_assignments.get(slot_name)
        assert assigned is not None, (
            f"slot {slot_name!r} missing; expected {expected!r}"
        )
        assert assigned.pattern_name == expected, (
            f"slot {slot_name!r}: expected {expected!r}, got {assigned.pattern_name!r}"
        )
    _assert_line_order_does_not_matter(circuit, topology)


# ── Three-stage topologies ───────────────────────────────────────────────────
#
# The 3-stage NMC topologies need a non-inverting second stage: their comp1
# wraps the second+third cascade, and a CS+CS cascade is non-inverting with
# gain (issue #114). The followers that used to satisfy that outer loop moved
# to the output_stage category (issue #125) -- they can no longer be a gain
# stage -- so the plain NMC rows take a noninverting_stage_* second stage
# (issue #139). The parked differential_ota_second_stage (opted in) is
# covered on the *buffered* NMC topologies, where it takes the second_stage
# slot with a CS third stage (ota + CS = 3 inversions, the sign-correct
# nesting comp1 requires) and a follower fills output_stage.
#
# Each combo carries a target topology name plus ss/ts (the two amplification
# gain slots) and an optional follower (the output_stage slot, buffered
# topologies only). Follower rows use the buffered topology; the ota rows use
# the buffered NMC topology with include_unsupported; RNMC rows take a CS ss
# and a noninverting_stage_* ts (comp1 wraps ss+ts, comp2 wraps ss alone --
# issue #236), both polarities of the non-inverting stage.
#
# The FBR assigned_ids mechanism (from #31) correctly handles the same-category
# gain slots via connectivity scoring on distinct nets.

_NMC_SE = "three_stage_opamp_nmc_buffered_single_ended"
_NMC_SE_PLAIN = "three_stage_opamp_nmc_single_ended"
_RNMC_SE_PLAIN = "three_stage_opamp_rnmc_single_ended"
_RNMC_SE_BUF = "three_stage_opamp_rnmc_buffered_single_ended"
_NMC_FD = "three_stage_opamp_nmc_buffered_fully_differential"
_NMC_FD_PLAIN = "three_stage_opamp_nmc_fully_differential"
_RNMC_FD_PLAIN = "three_stage_opamp_rnmc_fully_differential"
_RNMC_FD_BUF = "three_stage_opamp_rnmc_buffered_fully_differential"

_THREE_STAGE_SE_COMBOS = [
    # (topology, input_pair, load, tail_current, ss, ts, follower, comp1, comp2)
    # Polarity rule: pmos input pair -> pmos_input-polarity loads
    # (active_load_nmos, folded_cascode_load_pmos_*, telescopic_cascode_load_pmos)
    # and an ss whose input device is an NMOS; nmos input pair ->
    # nmos_input-polarity loads and an ss whose input device is a PMOS; ts
    # and the follower take either type.
    # current_source_load_* are pruned from single-ended
    # topologies (issue #112). Covers all 3 comp variants, the CS/ota gain
    # stages and both followers, both polarities, degenerated pairs, several
    # load types.
    # Plain RNMC (CS ss + non-inverting ts; issue #236):
    (_RNMC_SE_PLAIN, "differential_pair_pmos", "active_load_nmos", "current_mirror_tail_pmos",
     "common_source_nmos", "noninverting_stage_nmos", None, "miller_cap", "miller_cap"),
    (_RNMC_SE_PLAIN, "differential_pair_nmos", "active_load_pmos", "resistor_tail_gnd",
     "common_source_pmos", "noninverting_stage_pmos", None, "indirect_compensation", "indirect_compensation"),
    # The cascoded common-source stage (issue #544) in each scheme's inverting
    # slot: the second stage under RNMC, the third under NMC.
    (_RNMC_SE_PLAIN, "differential_pair_pmos", "folded_cascode_load_pmos_input_single_output",
     "current_mirror_tail_pmos", "cascode_common_source_nmos", "noninverting_stage_nmos", None,
     "miller_cap", "miller_cap_with_nulling_resistor"),
    (_RNMC_SE_BUF, "differential_pair_nmos", "active_load_pmos", "current_mirror_tail_nmos",
     "cascode_common_source_pmos", "noninverting_stage_pmos", "common_drain_nmos",
     "indirect_compensation", "miller_cap"),
    (_NMC_SE_PLAIN, "differential_pair_pmos", "active_load_nmos", "resistor_tail_vdd",
     "noninverting_stage_nmos", "cascode_common_source_nmos", None, "miller_cap", "miller_cap"),
    (_NMC_SE, "differential_pair_nmos", "folded_cascode_load_nmos_input_single_output",
     "cascode_current_mirror_tail_nmos", "noninverting_stage_pmos", "cascode_common_source_pmos",
     "common_drain_pmos", "miller_cap_with_nulling_resistor", "indirect_compensation"),
    (_RNMC_SE_PLAIN, "differential_pair_nmos", "active_load_pmos", "cascode_current_mirror_tail_nmos",
     "common_source_pmos", "noninverting_stage_nmos", None, "indirect_compensation", "miller_cap"),
    # Buffered RNMC (CS ss + non-inverting ts + follower output_stage):
    (_RNMC_SE_BUF, "differential_pair_pmos", "resistor_load_gnd", "resistor_tail_vdd",
     "common_source_nmos", "noninverting_stage_pmos", "common_drain_pmos", "miller_cap", "indirect_compensation"),
    (_RNMC_SE_BUF, "differential_pair_nmos_degenerated", "active_load_pmos", "current_mirror_tail_nmos",
     "common_source_pmos", "noninverting_stage_nmos", "common_drain_nmos", "miller_cap_with_nulling_resistor", "miller_cap"),
    (_RNMC_SE_BUF, "differential_pair_pmos", "active_load_nmos", "resistor_tail_vdd",
     "common_source_nmos", "noninverting_stage_nmos", "common_drain_pmos", "miller_cap_with_nulling_resistor", "miller_cap_with_nulling_resistor"),
    # Buffered NMC (ota ss + CS ts + follower output_stage; ota is parked, so
    # include_unsupported -- ota + CS = 3 inversions is the parity-legal NMC
    # nesting comp1 requires):
    (_NMC_SE, "differential_pair_pmos", "folded_cascode_load_pmos_input_single_output", "cascode_current_mirror_tail_pmos",
     "differential_ota_second_stage", "common_source_nmos", "common_drain_pmos", "miller_cap_with_nulling_resistor", "indirect_compensation"),
    (_NMC_SE, "differential_pair_pmos", "telescopic_cascode_load_pmos", "resistor_tail_vdd",
     "differential_ota_second_stage", "common_source_nmos", "common_drain_pmos", "indirect_compensation", "miller_cap_with_nulling_resistor"),
    # Plain NMC (noninverting_stage_* ss + CS ts; issue #139) -- the
    # current-mirror non-inverting second stage supplies the +2 inversions
    # comp1 needs (ss 2 + ts 1 = 3, odd), and comp2 wraps the inverting CS
    # third alone. No include_unsupported: the non-inverting stage is a
    # first-class enumerable variant. Both polarities; the recognizer must
    # tell noninverting_stage_* apart from the CS third stage (and from the
    # ota, whose mirror node differs):
    (_NMC_SE_PLAIN, "differential_pair_pmos", "active_load_nmos", "current_mirror_tail_pmos",
     "noninverting_stage_nmos", "common_source_nmos", None, "miller_cap", "miller_cap"),
    (_NMC_SE_PLAIN, "differential_pair_nmos", "active_load_pmos", "current_mirror_tail_nmos",
     "noninverting_stage_pmos", "common_source_pmos", None, "indirect_compensation", "miller_cap"),
]

_THREE_STAGE_FD_COMBOS = [
    # (topology, input_pair, load, tail_current, cmfb, ss, ts, follower, c1, c2)
    # Per-path ss/ts/follower are single per row (is_half_symmetric forces
    # both output paths onto the same variants); compensation is symmetric
    # here (c1/c2 on both paths).
    # Covers every cmfb variant, all 3 comp variants, CS/ota gain stages and
    # both followers, both polarities, degenerated pairs. Topology selection
    # mirrors the SE combos.
    # The cascoded common-source stage (issue #544), in the inverting slot:
    (_RNMC_FD_PLAIN, "differential_pair_pmos", "folded_cascode_load_pmos_input_differential_output",
     "current_mirror_tail_pmos", "resistive_sense_cmfb_pmos_mirror",
     "cascode_common_source_nmos", "noninverting_stage_nmos", None, "miller_cap", "miller_cap"),
    (_NMC_FD_PLAIN, "differential_pair_nmos", "folded_cascode_load_nmos_input_differential_output",
     "current_mirror_tail_nmos", "dda_cmfb_nmos_mirror",
     "noninverting_stage_pmos", "cascode_common_source_pmos", None, "miller_cap", "indirect_compensation"),
    # Plain RNMC FD (CS ss + non-inverting ts; issue #236):
    (_RNMC_FD_PLAIN, "differential_pair_pmos", "folded_cascode_load_pmos_input_differential_output",
     "current_mirror_tail_pmos", "resistive_sense_cmfb_pmos_mirror",
     "common_source_nmos", "noninverting_stage_nmos", None, "miller_cap", "miller_cap"),
    (_RNMC_FD_PLAIN, "differential_pair_nmos", "folded_cascode_load_nmos_input_differential_output",
     "cascode_current_mirror_tail_nmos", "resistive_sense_cmfb_nmos_mirror",
     "common_source_pmos", "noninverting_stage_pmos", None, "indirect_compensation", "indirect_compensation"),
    (_RNMC_FD_PLAIN, "differential_pair_pmos", "folded_cascode_load_pmos_input_differential_output",
     "resistor_tail_vdd", "dda_cmfb_pmos_mirror",
     "common_source_nmos", "noninverting_stage_pmos", None, "miller_cap", "indirect_compensation"),
    # Buffered RNMC FD (CS ss + non-inverting ts + follower output_stage):
    (_RNMC_FD_BUF, "differential_pair_nmos", "folded_cascode_load_nmos_input_differential_output",
     "cascode_current_mirror_tail_nmos", "dda_cmfb_nmos_mirror",
     "common_source_pmos", "noninverting_stage_nmos", "common_drain_nmos", "miller_cap_with_nulling_resistor", "miller_cap_with_nulling_resistor"),
    (_RNMC_FD_BUF, "differential_pair_pmos_degenerated", "folded_cascode_load_pmos_input_differential_output",
     "resistor_tail_vdd", "resistive_sense_cmfb_pmos_mirror",
     "common_source_nmos", "noninverting_stage_pmos", "common_drain_pmos", "miller_cap_with_nulling_resistor", "miller_cap_with_nulling_resistor"),
    (_RNMC_FD_BUF, "differential_pair_nmos", "folded_cascode_load_nmos_input_differential_output",
     "resistor_tail_gnd", "resistive_sense_cmfb_nmos_mirror",
     "common_source_pmos", "noninverting_stage_pmos", "common_drain_nmos", "miller_cap", "miller_cap"),
    # Buffered NMC FD (ota ss + CS ts + follower output_stage; include_unsupported):
    (_NMC_FD, "differential_pair_pmos", "folded_cascode_load_pmos_input_differential_output",
     "resistor_tail_vdd", "dda_cmfb_pmos_mirror",
     "differential_ota_second_stage", "common_source_nmos", "common_drain_pmos",
     "miller_cap_with_nulling_resistor", "miller_cap_with_nulling_resistor"),
    # Plain NMC FD (noninverting_stage_* ss + CS ts; issue #139) -- first-class
    # enumerable, no include_unsupported:
    (_NMC_FD_PLAIN, "differential_pair_pmos", "folded_cascode_load_pmos_input_differential_output",
     "current_mirror_tail_pmos", "resistive_sense_cmfb_pmos_mirror",
     "noninverting_stage_nmos", "common_source_nmos", None, "miller_cap", "miller_cap"),
]


@pytest.fixture(scope="module")
def three_stage_topos():
    modules = load_modules()
    topos = {t.name: t for t in load_topologies()}
    return modules, topos


def _run_three_stage_se(modules, topology, input_pair, load, tail_current,
                        ss, ts, follower, comp1, comp2, config):
    simple_modules = {
        "input_pair":      [v for v in modules["input_pair"]      if v.name == input_pair],
        "load":            [v for v in modules["load"]            if v.name == load],
        "tail_current":    [v for v in modules["tail_current"]    if v.name == tail_current],
        # second_stage + third_stage slots both have category amplification_stage.
        "amplification_stage": [v for v in modules["amplification_stage"] if v.name in (ss, ts)],
        # comp1 and comp2 both have category 'compensation'.
        "compensation":    [v for v in modules["compensation"]    if v.name in (comp1, comp2)],
    }
    if follower:
        simple_modules["output_stage"] = [v for v in modules["output_stage"] if v.name == follower]
    circuit = next(enumerate_circuits(topology, simple_modules, config))
    sr_result = recognize(parse(to_flat_spice(circuit)))
    assert sr_result.unrecognized_devices == [], (
        f"unrecognized: {[d.ref for d in sr_result.unrecognized_devices]}"
    )
    fbr_result = assign_slots(sr_result, topology)
    for slot_name, variant in circuit.variant_map.items():
        if not variant.devices:
            continue
        expected = _expected_pattern_name(variant)
        assigned = fbr_result.slot_assignments.get(slot_name)
        assert assigned is not None, (
            f"slot {slot_name!r} missing; expected {expected!r}"
        )
        assert assigned.pattern_name == expected, (
            f"slot {slot_name!r}: expected {expected!r}, got {assigned.pattern_name!r}"
        )
    _assert_line_order_does_not_matter(circuit, topology)


def _run_three_stage_fd(modules, topology, input_pair, load, tail_current, cmfb,
                        ss, ts, follower, c1, c2, config):
    simple_modules = {
        "input_pair":      [v for v in modules["input_pair"]      if v.name == input_pair],
        "load":            [v for v in modules["load"]            if v.name == load],
        "tail_current":    [v for v in modules["tail_current"]    if v.name == tail_current],
        "cmfb":            [v for v in modules["cmfb"]            if v.name == cmfb],
        # 4 amplification_stage slots (ss_p, ts_p, ss_n, ts_n) draw from this pool.
        "amplification_stage": [v for v in modules["amplification_stage"] if v.name in (ss, ts)],
        # 4 compensation-category slots draw from this pool.
        "compensation":    [v for v in modules["compensation"]    if v.name in (c1, c2)],
    }
    if follower:
        simple_modules["output_stage"] = [v for v in modules["output_stage"] if v.name == follower]
    circuit = next(enumerate_circuits(topology, simple_modules, config))
    sr_result = recognize(parse(to_flat_spice(circuit)))
    assert sr_result.unrecognized_devices == [], (
        f"unrecognized: {[d.ref for d in sr_result.unrecognized_devices]}"
    )
    fbr_result = assign_slots(sr_result, topology)
    for slot_name, variant in circuit.variant_map.items():
        if not variant.devices:
            continue
        expected = _expected_pattern_name(variant)
        assigned = fbr_result.slot_assignments.get(slot_name)
        assert assigned is not None, (
            f"slot {slot_name!r} missing; expected {expected!r}"
        )
        assert assigned.pattern_name == expected, (
            f"slot {slot_name!r}: expected {expected!r}, got {assigned.pattern_name!r}"
        )
    _assert_line_order_does_not_matter(circuit, topology)


@pytest.mark.parametrize(
    "topo_name,input_pair,load,tail_current,ss,ts,follower,comp1,comp2",
    _THREE_STAGE_SE_COMBOS,
)
def test_round_trip_three_stage_se(
    three_stage_topos,
    topo_name, input_pair, load, tail_current, ss, ts, follower, comp1, comp2,
):
    modules, topos = three_stage_topos
    topology = topos[topo_name]
    # include_unsupported only where differential_ota_second_stage appears.
    config = _INCLUDE_UNSUPPORTED if ss == "differential_ota_second_stage" else {}
    _run_three_stage_se(modules, topology, input_pair, load, tail_current,
                        ss, ts, follower, comp1, comp2, config)


@pytest.mark.parametrize(
    "topo_name,input_pair,load,tail_current,cmfb,ss,ts,follower,c1,c2",
    _THREE_STAGE_FD_COMBOS,
)
def test_round_trip_three_stage_fd(
    three_stage_topos,
    topo_name, input_pair, load, tail_current, cmfb, ss, ts, follower, c1, c2,
):
    modules, topos = three_stage_topos
    topology = topos[topo_name]
    config = _INCLUDE_UNSUPPORTED if ss == "differential_ota_second_stage" else {}
    _run_three_stage_fd(modules, topology, input_pair, load, tail_current, cmfb,
                        ss, ts, follower, c1, c2, config)


# ── the order of a netlist's device lines ────────────────────────────────────
#
# A symmetric pattern (two matched load resistors, a differential pair) fits
# its devices two ways round, and the search meets first whichever the order
# of the netlist's lines leads to.  Only the template's wiring says which way
# is right, so the recognizer keeps both and assign_slots scores the better.

def test_a_symmetric_pattern_is_recognized_both_ways_round():
    """Two matched resistors to ground fit resistor_load_gnd either way round:
    the structure keeps the other way as its mirror, in1 and in2 swapped."""
    netlist = parse(".subckt pair a b gnd!\nr1 a gnd! 1k\nr2 b gnd! 1k\n.ends\n")
    (load,) = [s for s in recognize(netlist).structures if s.name == "resistor_load_gnd"]
    (mirror,) = load.mirrors
    assert (load.pins["in1"], load.pins["in2"]) == ("a", "b")
    assert (mirror.pins["in1"], mirror.pins["in2"]) == ("b", "a")
    assert [d.ref for d in mirror.devices] == ["r2", "r1"]


def test_swapping_two_load_resistor_lines_keeps_the_load_slot():
    """Listing r2_load before r1_load turned the load's match round: its pins
    then disagreed with the slot's wiring, the tail mirror took the load slot,
    and the sizer left the resistors unsized."""
    topology, circuit = make_circuit("one_stage_opamp", {
        "input_pair": "differential_pair_pmos", "load": "resistor_load_gnd",
        "tail_current": "current_mirror_tail_pmos"})
    lines = to_flat_spice(circuit).splitlines()
    first, second = (i for i, line in enumerate(lines)
                     if line.startswith(("r1_load", "r2_load")))
    lines[first], lines[second] = lines[second], lines[first]
    fbr_result = assign_slots(recognize(parse("\n".join(lines) + "\n")), topology)
    load = fbr_result.slot_assignments["load"]
    assert load.pattern_name == "resistor_load_gnd"
    assert sorted(d.ref for d in load.structure.devices) == ["r1_load", "r2_load"]
    # The structure comes back the way round the template wires the slot.
    assert (load.structure.pins["in1"], load.structure.pins["out2"]) == ("net_diff1", "out")


# ── same_net pruning keeps the pattern search small ──────────────────────────
#
# _find_assignments binds template devices one at a time and calls
# _check_same_net after each binding. A same_net group must be rejected as soon
# as two of its *bound* refs disagree: a group usually includes a device bound
# late, and waiting for the whole group made the 9-device CMFB patterns try
# every combination of the earlier devices first (minutes per FD netlist).

def _nmos(ref, source):
    return Device(ref=ref, type="nmos", terminals={"d": f"{ref}_d", "g": "g", "s": source, "b": "gnd!"})


def test_same_net_rejects_a_group_whose_bound_refs_already_disagree():
    pattern = PatternDef(
        name="pair_with_tail", category=None, circuit_block=None,
        devices=[PatternDevice("m1", "nmos"), PatternDevice("m2", "nmos"), PatternDevice("m3", "nmos")],
        same_net=[["m1.s", "m2.s", "m3.d"]], pins={})
    a, same, other = _nmos("ma", "tail"), _nmos("mb", "tail"), _nmos("mc", "elsewhere")
    assert not _check_same_net(pattern, {"m1": a, "m2": other})   # m3 unbound, already unsatisfiable
    assert _check_same_net(pattern, {"m1": a, "m2": same})        # consistent so far
    assert _check_same_net(pattern, {"m1": a})                    # one bound ref: nothing to compare


def test_large_cmfb_pattern_search_stays_small(monkeypatch):
    """The 9-device DDA CMFB pattern on a 74-device three-stage FD netlist finds
    its one match in ~24k same_net checks; checking only fully-bound groups took
    ~49 million (about 110 s for this one pattern)."""
    modules = load_modules()
    topology = next(t for t in load_topologies()
                    if t.name == "three_stage_opamp_rnmc_buffered_fully_differential")
    pick = {"input_pair": "differential_pair_nmos",
            "load": "folded_cascode_load_nmos_input_differential_output",
            "tail_current": "cascode_current_mirror_tail_nmos",
            "cmfb": "dda_cmfb_nmos_mirror",
            "output_stage": "common_drain_nmos"}
    pool = {cat: [v for v in modules[cat] if v.name == name] for cat, name in pick.items()}
    pool["amplification_stage"] = [v for v in modules["amplification_stage"]
                                   if v.name in ("common_source_pmos", "noninverting_stage_nmos")]
    pool["compensation"] = [v for v in modules["compensation"]
                            if v.name == "miller_cap_with_nulling_resistor"]
    netlist = parse(to_flat_spice(next(enumerate_circuits(topology, pool))))
    # The chain is net-inverting, so the synthesizer emits the inverting CMFB.
    pattern = next(p for p in load_patterns() if p.name == "dda_cmfb_nmos_mirror_inverting")

    calls = 0
    real_check = subcircuit_recognizer._check_same_net

    def counting_check(pattern, assignment):
        nonlocal calls
        calls += 1
        return real_check(pattern, assignment)

    monkeypatch.setattr(subcircuit_recognizer, "_check_same_net", counting_check)
    matches = list(_find_assignments(pattern, netlist.devices))

    assert [sorted(d.ref for d in ways[0].values()) for ways in matches] == [
        [f"m{i}_cmfb" for i in range(1, 10)]]
    assert calls < 100_000, f"{calls} same_net checks: the search is no longer pruning early"


# --- topology-free mode -------------------------------------------------------

def _best_guesses(circuit):
    """What topology-free grouping reads of a synthesized circuit.

    :param circuit: The circuit.
    :returns: Block name -> category -> the names of its kept candidates;
              the gain stages first, in signal order.
    """
    parsed = parse(to_flat_spice(circuit))
    groups = group_by_category(recognize(parsed), parsed).groups
    return {cb: {cat: [s.name for s in structs] for cat, structs in cats.items()}
            for cb, cats in groups.items()}


def _built_from(circuit, stages):
    """The blocks a circuit was built from, as topology-free grouping names them.

    :param circuit: The circuit.
    :param stages: Its template's number of gain stages.
    :returns: Block name -> category -> its variants' names (sorted for a
              stage with two halves), for the gain stages and any output stage.
    """
    vm = circuit.variant_map
    tail = vm["tail_current"].name
    first = {"input_pair": vm["input_pair"].name, "load": vm["load"].name,
             **({} if tail.endswith("_absent") else {"tail_current": tail})}
    blocks = {"gain_stage_1": {cat: [name] for cat, name in first.items()}}
    for number, prefix in ((2, "second_stage"), (3, "third_stage")):
        if number <= stages:
            blocks[f"gain_stage_{number}"] = {"amplification_stage": sorted(
                v.name for slot, v in vm.items() if slot.startswith(prefix))}
    buffers = sorted(v.name for slot, v in vm.items() if slot.startswith("output_stage"))
    if buffers:
        blocks["output_stage_block"] = {"output_stage": buffers}
    return blocks


def _sample_circuits(topology, count, seed):
    """A few circuits of a template, from seeded random variant choices.

    A template's first circuits differ only in their last slots, so each try
    offers the enumerator three random variants per category and keeps the
    first circuit it builds from them.

    :param topology: The template.
    :param count: How many circuits to return.
    :param seed: The random seed.
    :returns: Up to ``count`` circuits, the opt-in variants included.
    """
    modules, rng, circuits = load_modules(), random.Random(seed), []
    categories = {slot.category for slot in topology.slots if modules.get(slot.category)}
    for _ in range(400):
        pools = {cat: rng.sample(modules[cat], min(3, len(modules[cat]))) for cat in sorted(categories)}
        try:
            circuit = next(enumerate_circuits(topology, pools, _INCLUDE_UNSUPPORTED), None)
        except ValueError:      # a bias-infeasible pick, which the enumerator drops
            continue
        if circuit is not None and circuit.name not in {c.name for c in circuits}:
            circuits.append(circuit)
            if len(circuits) == count:
                break
    return circuits


@pytest.mark.slow
@pytest.mark.parametrize("topology", load_topologies(), ids=lambda t: t.name)
def test_topology_free_grouping_reads_the_blocks_a_circuit_was_built_from(topology):
    """Without a template, the groups hold the circuit's gain stages in signal
    order and no others, and each one's best guess is the variant it was built
    from: the input pair, the load, the tail current (none behind a tail-less
    input pair), every later stage, and any output buffer.  Three circuits a
    template, the opt-in variants included."""
    stages = topology.config["stages"]
    circuits = _sample_circuits(topology, 3, seed=stages)
    assert len(circuits) == 3
    for circuit in circuits:
        guesses = _best_guesses(circuit)
        assert list(guesses)[:stages] == [f"gain_stage_{n}" for n in range(1, stages + 1)]
        assert not any(cb.startswith("gain_stage_") for cb in list(guesses)[stages:])
        best = {cb: {cat: sorted(names if cb != "gain_stage_1" else names[:1])
                     for cat, names in cats.items()}
                for cb, cats in guesses.items()
                if cb.startswith("gain_stage_") or cb == "output_stage_block"}
        assert best == _built_from(circuit, stages), circuit.name
