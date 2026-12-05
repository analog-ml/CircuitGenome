"""Tests for the knob space of the knob search (``sizer/opamp/knob_space.py``).

No circuit is sized: the tests check which knobs a circuit gets, their
ranges, the intent and spec one knob vector decodes to, and the sampler.
"""
from dataclasses import replace

import pytest

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.sizer import SizingSpec, load_tech
from circuitgenome.sizer.opamp.gmid import (
    DEFAULT_BLOCK_INTENTS,
    INTENT_BY_TECH,
    intent_for_tech,
    make_intent,
)
from circuitgenome.sizer.opamp.knob_space import (
    Knob,
    circuit_knobs,
    decode_knobs,
    latin_hypercube,
    make_knobs,
)
from circuitgenome.synthesizer.netlist import to_flat_spice
from tests.synthesized import CASCODE_TAIL_TWO_STAGE, TWO_STAGE_SE, make_circuit

SPEC = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12)


def _cascode_tail_knobs():
    """The knobs of a two-stage op-amp with a cascode tail, on GF180.

    :returns: ``(knobs, tech)``.
    """
    topology, circuit = make_circuit(TWO_STAGE_SE, CASCODE_TAIL_TWO_STAGE)
    fbr = assign_slots(recognize(parse(to_flat_spice(circuit))), topology)
    tech = load_tech("gf180mcu")
    return circuit_knobs(fbr, topology, tech, SPEC), tech


def test_a_known_circuit_gets_its_blocks_and_its_one_stage_ratio():
    knobs, _ = _cascode_tail_knobs()
    # Signal blocks get only an L knob; the cascode's gm/Id floor is the
    # GF180 table's smallest gm/Id, 6/V, not 8 ÷ 2.  A two-stage op-amp has a
    # second stage and no third, so only the second stage's ratio is a knob.
    assert [(k.name, k.default, k.low, k.high) for k in knobs] == [
        ("input_stage.l_mult", 2.0, 1.0, 4.0),
        ("gain_stage.l_mult", 2.0, 1.0, 4.0),
        ("stage_load.l_mult", 4.0, 2.0, 8.0),
        ("stage_load.gm_id", 10.0, 6.0, 20.0),
        ("tail_current.l_mult", 4.0, 2.0, 8.0),
        ("tail_current.gm_id", 10.0, 6.0, 20.0),
        ("bias_generator.l_mult", 4.0, 2.0, 8.0),
        ("bias_generator.gm_id", 10.0, 6.0, 20.0),
        ("cascode.l_mult", 3.0, 1.5, 6.0),
        ("cascode.gm_id", 8.0, 6.0, 16.0),
        ("second_stage_current_ratio", 2.0, 1.0, 4.0),
    ]


def test_the_default_vector_decodes_to_the_default_intent_and_spec():
    knobs, tech = _cascode_tail_knobs()
    intent, spec = decode_knobs(knobs, [k.default for k in knobs], SPEC, tech)
    # The intent size_circuit uses when it is given none.
    assert intent == intent_for_tech(tech.name)
    assert spec == SPEC


def test_knob_defaults_follow_the_technologys_own_intent(monkeypatch):
    """A technology with its own registered intent gets its knob defaults from
    it, and the default vector decodes to exactly that intent, resistor
    settings included: the start of the knob search is the sizer's own sizing."""
    tech = load_tech("gf180mcu")
    own = replace(make_intent(cs_l_mult=6.0, cs_gm_id=12.0), degeneration_factor=0.25)
    monkeypatch.setitem(INTENT_BY_TECH, tech.name, own)
    knobs, _ = _cascode_tail_knobs()
    tail = {k.name: k for k in knobs}["tail_current.l_mult"]
    assert (tail.default, tail.low, tail.high) == (6.0, 3.0, 12.0)
    assert {k.name: k for k in knobs}["tail_current.gm_id"].default == 12.0
    intent, _ = decode_knobs(knobs, [k.default for k in knobs], SPEC, tech)
    assert intent == own


def test_fixed_gm_id_blocks_get_a_gm_id_knob_and_signal_blocks_do_not():
    knobs = make_knobs({"input_stage", "tail_current", "cascode"},
                       ["second_stage_current_ratio"], SPEC, DEFAULT_BLOCK_INTENTS,
                       l_mult_max=14.0, gm_id_min=6.0, gm_id_max=24.0)
    got = {k.name: (k.default, k.low, k.high) for k in knobs}
    # The signal block's gm/Id is solved by the sizer, so it has no gm_id knob;
    # ranges are default ÷ 2 to default × 2, clipped to the table.
    assert got == {
        "input_stage.l_mult": (2.0, 1.0, 4.0),
        "tail_current.l_mult": (4.0, 2.0, 8.0),
        "tail_current.gm_id": (10.0, 6.0, 20.0),
        "cascode.l_mult": (3.0, 1.5, 6.0),
        "cascode.gm_id": (8.0, 6.0, 16.0),
        "second_stage_current_ratio": (2.0, 1.0, 4.0),
    }


def test_ranges_are_clipped_to_the_technology():
    knobs = make_knobs({"output_stage", "tail_current", "cascode"}, [], SPEC,
                       DEFAULT_BLOCK_INTENTS, l_mult_max=5.0, gm_id_min=6.0, gm_id_max=18.0)
    assert [(k.name, k.default, k.low, k.high) for k in knobs] == [
        ("output_stage.l_mult", 1.0, 1.0, 2.0),      # no shorter than L_min
        ("output_stage.gm_id", 15.0, 7.5, 18.0),     # the table's largest gm/Id
        ("tail_current.l_mult", 4.0, 2.0, 5.0),      # the longest L
        ("tail_current.gm_id", 10.0, 6.0, 18.0),     # both table ends
        ("cascode.l_mult", 3.0, 1.5, 5.0),
        ("cascode.gm_id", 8.0, 6.0, 16.0),           # the table's smallest gm/Id
    ]


def test_knob_value_and_position_are_inverse_on_a_log_scale():
    knob = Knob("tail_current.gm_id", 10.0, 5.0, 20.0)
    assert knob.value_at(0.0) == 5.0 and knob.value_at(1.0) == 20.0
    assert knob.value_at(0.5) == 10.0
    assert knob.unit_of(knob.value_at(0.3)) == pytest.approx(0.3, abs=1e-3)


def test_decode_replaces_only_the_knobbed_blocks_and_ratios():
    knobs = [Knob("tail_current.l_mult", 4.0, 2.0, 8.0),
             Knob("tail_current.gm_id", 10.0, 6.0, 20.0),
             Knob("second_stage_current_ratio", 2.0, 1.0, 4.0)]
    intent, new_spec = decode_knobs(knobs, [6.5, 14.0, 3.0], SPEC, load_tech("gf180mcu"))
    tail = intent.block_intents["tail_current"]
    assert (tail.l_mult, tail.gm_id) == (6.5, 14.0)
    assert tail.role == DEFAULT_BLOCK_INTENTS["tail_current"].role
    assert all(intent.block_intents[b] == bi for b, bi in DEFAULT_BLOCK_INTENTS.items()
               if b != "tail_current")
    assert new_spec.second_stage_current_ratio == 3.0
    assert new_spec.ibias == SPEC.ibias and SPEC.second_stage_current_ratio == 2.0


def test_latin_hypercube_is_seeded_and_puts_one_point_in_each_stratum():
    points = latin_hypercube(10, 3, "0:c01")
    assert points == latin_hypercube(10, 3, "0:c01")
    assert points != latin_hypercube(10, 3, "0:c02")
    for axis in range(3):
        assert sorted(int(p[axis] * 10) for p in points) == list(range(10))
