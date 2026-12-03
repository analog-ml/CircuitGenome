"""Compensation rules: one row per scheme, picked by name and stage count."""
from pathlib import Path

import pytest

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.sizer import load_spec, load_tech, size_circuit
from circuitgenome.synthesizer.loader import load_modules, load_topologies
from circuitgenome.synthesizer.netlist import to_flat_spice
from circuitgenome.synthesizer.synthesizer import enumerate_circuits
from circuitgenome.sizer.physics.loop import compensation, open_loop_response as olr
from circuitgenome.sizer.physics.structure.circuit_view import CircuitView
from circuitgenome.sizer.physics.loop.compensation import (
    NESTED_MILLER,
    REVERSED_NESTED_MILLER,
    TWO_STAGE_MILLER,
    Amplifier,
    rules_for,
)
from circuitgenome.sizer.physics.extract.stage_chain import Stage, StageChain

REPO = Path(__file__).resolve().parents[1]
S = olr.SmallSignalStage
STAGES = (S(100e-6, 1e-7, 50e-15), S(1e-3, 2e-6, 100e-15), S(1e-3, 5e-6, 30e-15))
CAPS_F, CL_F = (1e-12, 0.5e-12), 5e-12
BUFFER = olr.Buffer(0.3e-3, 8e-15, 20e-6)
# The halves of a fully-differential amplifier with a resistor on different caps.
MISMATCHED = ((False, True), (True, False))


@pytest.mark.parametrize("scheme, gain_stages, rules", [
    (None, 2, TWO_STAGE_MILLER),
    ("reversed_nested_miller", 2, TWO_STAGE_MILLER),
    ("reversed_nested_miller", 3, REVERSED_NESTED_MILLER),
    ("nested_miller", 3, NESTED_MILLER),
])
def test_rules_for_picks_the_row_by_name_and_stage_count(scheme, gain_stages, rules):
    assert rules_for(scheme, gain_stages) is rules


@pytest.mark.parametrize("scheme", [None, "cascade_miller"])
def test_rules_for_refuses_a_three_stage_scheme_it_cannot_model(scheme):
    """Sized as nested Miller, such a circuit reported the phase margin of
    different wiring (#316)."""
    with pytest.raises(ValueError, match=f"compensation_scheme {scheme!r}"):
        rules_for(scheme, 3)


@pytest.mark.parametrize("rules, stage", [
    (TWO_STAGE_MILLER, None), (NESTED_MILLER, 1), (REVERSED_NESTED_MILLER, 2)])
def test_mirror_stage_is_the_first_stage_that_does_not_invert(rules, stage):
    """The open-loop model puts the mirror pole on a non-inverting stage only."""
    assert rules.mirror_stage == stage


def test_the_chain_and_the_view_pick_their_rows():
    three = tuple(Stage(1e-3, 1e5) for _ in range(3))
    assert StageChain(stages=three, compensation_scheme="nested_miller"
                      ).compensation is NESTED_MILLER
    assert StageChain(stages=three[:2], compensation_scheme="reversed_nested_miller"
                      ).compensation is TWO_STAGE_MILLER
    assert StageChain(stages=three, compensation_scheme="reversed_nested_miller"
                      ).compensation is REVERSED_NESTED_MILLER
    rnmc_view = CircuitView(slot_transistors={"third_stage": []},
                            compensation_scheme="reversed_nested_miller")
    assert rnmc_view.compensation is REVERSED_NESTED_MILLER
    assert CircuitView(compensation_scheme="reversed_nested_miller"
                       ).compensation is TWO_STAGE_MILLER


@pytest.mark.parametrize("tech", ["generic", "gf180mcu"])
def test_docs_extending_cascade_example_is_refused_before_sizing(tech):
    """The extending guide's cascade_miller template synthesizes, but both
    sizers refuse its scheme instead of sizing it as nested Miller (#316)."""
    topology = load_topologies(REPO / "examples/custom_topologies/cascade_miller.yaml")[0]
    circuit = next(iter(enumerate_circuits(topology, load_modules())))
    parsed = parse(to_flat_spice(circuit))
    recognized = recognize(parsed)
    with pytest.raises(ValueError, match="compensation_scheme 'cascade_miller'"):
        size_circuit(parsed, recognized, assign_slots(recognized, topology), topology,
                     load_tech(tech),
                     load_spec(REPO / "examples/three_stage_se_specs/spec_generic.yaml"))


def readings(responses):
    """Each response's GBW, phase margin and damping."""
    return [(r.gbw_hz, r.phase_margin_deg, r.damping) for r in responses]


def by_hand(scheme, halves, **kw):
    """The open loop built directly, with each half's resistors in Ω."""
    return olr.OpenLoopResponse(scheme, STAGES, CAPS_F, CL_F, buffer=BUFFER,
                                comp_r=halves, **kw)


def test_nested_miller_solves_both_halves_together_against_cl():
    """The Miller schemes size each resistor against CL and couple the
    halves through the CMFB in one network."""
    cmfb = (1e-4, 50e6)
    r1, r2 = (compensation.nulling_resistor_ohm(c, CL_F, STAGES[-1].gm) for c in CAPS_F)
    halves = NESTED_MILLER.solve(Amplifier(STAGES, CAPS_F, CL_F, buffer=BUFFER,
                                           comp_resistors=MISMATCHED, cmfb=cmfb))
    expected = by_hand(olr.NESTED_MILLER, ((0.0, r2), (r1, 0.0)), cmfb=cmfb)
    assert readings(halves) == readings([expected])


def test_reversed_nested_miller_solves_each_half_alone_against_the_buffer_gate():
    """RNMC sizes each resistor against the buffer's gate and solves every
    distinct half on its own, ignoring the CMFB."""
    r1, r2 = (compensation.nulling_resistor_ohm(c, BUFFER.cgs, STAGES[-1].gm) for c in CAPS_F)

    def solved(comp_resistors):
        return readings(REVERSED_NESTED_MILLER.solve(Amplifier(
            STAGES, CAPS_F, CL_F, buffer=BUFFER, comp_resistors=comp_resistors,
            cmfb=(1e-4, 50e6))))

    assert solved(MISMATCHED) == readings([
        by_hand(olr.REVERSED_NESTED_MILLER, ((0.0, r2),)),
        by_hand(olr.REVERSED_NESTED_MILLER, ((r1, 0.0),))])
    assert solved(((True, True), (True, True))) == readings([
        by_hand(olr.REVERSED_NESTED_MILLER, ((r1, r2),))])


def test_no_halves_is_one_half_with_bare_caps():
    for rules in (NESTED_MILLER, REVERSED_NESTED_MILLER):
        bare = Amplifier(STAGES, CAPS_F, CL_F, buffer=BUFFER)
        expected = by_hand(rules.loop, ((0.0, 0.0),))
        assert readings(rules.solve(bare)) == readings([expected])
