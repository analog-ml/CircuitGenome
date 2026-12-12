"""The comparator's decision model (``sizer/comparator/decision.py``, issue
#459).

``Decision`` follows one decision of a sized comparator through the clock's
edge from the I–V table.  The delay, the current a clocked switch really
passes and each transistor's offset weight are read from it.
"""
from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pytest

from circuitgenome.sizer.comparator import simulate_comparator, size_comparator
from circuitgenome.sizer.comparator.decision import GIVE_UP, STEP_S, Decision
from circuitgenome.sizer.comparator.sizer import PAIR, TAIL, _sizer_for, size_at
from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.synthesizer import to_flat_spice
from tests.test_comparator_sizer import FULL_NMOS, SPEC, _circuit, _tech

BUFFERED = "strongarm_comparator_buffered"
TWO_SWITCH = (BUFFERED, "differential_pair_nmos", "reset_outputs_pmos")
FOUR_SWITCH = (BUFFERED, "differential_pair_nmos", "reset_outputs_and_internal_pmos")
DOUBLE_TAIL = ("double_tail_comparator", "differential_pair_nmos", "reset_outputs_pmos")


def _decision(circuit_key=FULL_NMOS, i_peak=50e-6, spec=SPEC) -> Decision:
    """The decision of a comparator sized by the rules for ``i_peak``."""
    return size_at(_circuit(*circuit_key), _tech(), spec, i_peak)[2].decision


def test_the_delay_runs_from_the_clocks_edge_until_the_outputs_split():
    decision = _decision()
    assert 0.0 < decision.delay() < SPEC.half_period
    # A heavier load takes longer to split.
    assert _decision(spec=replace(SPEC, cl=2 * SPEC.cl)).delay() > decision.delay()
    # A larger input needs less regeneration.
    assert _decision(spec=replace(SPEC, overdrive_v=0.1)).delay() < decision.delay()


def test_a_comparator_that_never_decides_has_no_delay():
    """With the input a threshold below the pair's turn-on, no current flows.
    The decision is given up at twice the delay bound, not followed through
    the whole evaluation phase of a slow clock."""
    circuit = _circuit(*FULL_NMOS)
    spec = replace(SPEC, vcm=0.2, f_clk=1e6)
    sizer = _sizer_for(circuit, _tech(), SPEC)
    transistors, resistors, _ = sizer.size(50e-6)
    decision = Decision(circuit, transistors, resistors, _tech(), spec, sizer.iv,
                        evaluates_high=True)
    steps = []
    step = decision._step
    decision._step = lambda *args: steps.append(args[3]) or step(*args)
    assert decision.delay() == math.inf
    assert sum(s for s in steps if s == STEP_S) == pytest.approx(GIVE_UP * spec.delay_max_s,
                                                                 rel=0.01)


def test_a_minimum_width_tail_switch_passes_several_times_the_rules_current():
    """Sized for 5 µA, the tail switch would be far narrower than the
    technology allows; at the minimum width it passes many times that."""
    transistors, _, state = size_at(_circuit(*FULL_NMOS), _tech(), SPEC, 5e-6)
    assert transistors[TAIL].w_um == _tech().width.min
    assert state.decision.peak_current(TAIL) > 5 * 5e-6
    assert state.i_peak == state.decision.peak_current(TAIL)


def test_a_tail_switch_wider_than_the_minimum_passes_about_the_rules_current():
    transistors, _, state = size_at(_circuit(*FULL_NMOS), _tech(), SPEC, 500e-6)
    assert transistors[TAIL].w_um > _tech().width.min
    assert state.decision.peak_current(TAIL) == pytest.approx(500e-6, rel=0.25)


def test_an_input_devices_threshold_counts_in_full_and_a_shared_devices_not_at_all():
    weights = _decision().offset_weights()
    assert [weights[ref] for ref in PAIR] == pytest.approx([1.0, 1.0], rel=1e-4)
    assert weights[TAIL] == pytest.approx(0.0, abs=1e-4)
    # The two devices of a pair count alike, and the latch counts less than
    # the input pair: the pair has amplified the input before the latch acts.
    assert weights["mn1_latch"] == pytest.approx(weights["mn2_latch"], rel=1e-3)
    assert 0.0 < weights["mn1_latch"] < 0.5 and 0.0 < weights["mp1_latch"] < 0.5


def test_the_offset_is_the_root_sum_square_of_weights_times_threshold_spreads():
    transistors, _, state = size_at(_circuit(*FULL_NMOS), _tech(), SPEC, 50e-6)
    decision, tech = state.decision, _tech()
    types = {ref: dev.type for ref, dev in _circuit(*FULL_NMOS).devices}
    total = 0.0
    for ref, weight in decision.offset_weights().items():
        rule = getattr(tech, types[ref]).mismatch
        # One device's spread is 1/√2 of a pair's difference.
        sigma = rule.sigma_delta_vth(transistors[ref].w_um, transistors[ref].l_um) / math.sqrt(2)
        total += (weight * sigma) ** 2
    assert decision.offset_sigma() == pytest.approx(math.sqrt(total))
    # Nearly all of it is the input pair's own mismatch.
    pair = tech.nmos.mismatch.sigma_delta_vth(transistors[PAIR[0]].w_um, 0.28)
    assert pair < decision.offset_sigma() < 1.2 * pair


def test_the_two_switch_reset_cancels_part_of_a_stacked_devices_threshold():
    """Without the internal-node reset the input pair's drains float up
    through the latch's stacked devices until those turn off, each to its own
    device's threshold.  So a stacked device's threshold error is already in
    its node when the decision starts, and counts for less."""
    wide_pair = replace(SPEC, offset_max_v=10e-3)
    two, four = (_decision(key, 5e-6, wide_pair).offset_weights()["mn1_latch"]
                 for key in (TWO_SWITCH, FOUR_SWITCH))
    assert two < 0.7 * four


def test_a_double_tails_tail_side_latch_devices_count_most_behind_the_pair():
    """They feed the outputs all the while those rise (#428's finding)."""
    weights = _decision(DOUBLE_TAIL, 30e-6, replace(SPEC, offset_max_v=10e-3)).offset_weights()
    assert weights["mp1_latch_stage"] > weights["mi1_latch_stage"] > weights["mn1_latch_stage"]


def test_the_reset_keeps_the_two_sides_equal():
    """The model has no memory of the last decision: every node and its
    mirror image start a decision at the same voltage."""
    decision = _decision(TWO_SWITCH)
    start = SPEC.vss
    reset, _ = decision._reset(np.full(len(decision.nodes), start))
    side = {net: reset[k] for k, net in enumerate(decision.nodes)}
    assert side["net_int1"] == side["net_int2"] and side["net_latch1"] == side["net_latch2"]
    # The outputs are reset to vdd; the unreset internal nodes float up to
    # about a threshold below it.
    assert side["net_latch1"] == pytest.approx(SPEC.vdd, abs=0.01)
    assert 0.3 < SPEC.vdd - side["net_int1"] < 1.2


def test_the_time_step_is_fine_enough():
    """Halving the step moves the delay and the offset by under 2 %."""
    from circuitgenome.sizer.comparator import decision as module
    coarse = _decision()
    reference = (coarse.delay(), coarse.offset_sigma())
    transistors, resistors, _ = size_at(_circuit(*FULL_NMOS), _tech(), SPEC, 50e-6)
    sizer = _sizer_for(_circuit(*FULL_NMOS), _tech(), SPEC)
    module.STEP_S = STEP_S / 2
    try:
        fine = Decision(_circuit(*FULL_NMOS), transistors, resistors, _tech(), SPEC,
                        sizer.iv, evaluates_high=True)
        assert (fine.delay(), fine.offset_sigma()) == pytest.approx(reference, rel=0.02)
    finally:
        module.STEP_S = STEP_S


def test_the_currents_slopes_are_the_currents_own():
    """The step is implicit, so it needs each current's slope against its
    three nets and its threshold: they must match a finite difference."""
    decision = _decision()
    rng = np.random.default_rng(0)
    nets = len(decision.nodes) + 6
    for _ in range(5):
        v = rng.uniform(0.3, 3.0, nets) + 0.0123        # off the table's grid lines
        i, di_dvd, di_dvg, di_dvs, _ = decision._currents(v)
        for terminal, slope in ((decision._drain, di_dvd), (decision._gate, di_dvg),
                                (decision._source, di_dvs)):
            for k in range(len(decision.refs)):
                if len({decision._drain[k], decision._gate[k], decision._source[k]}) < 3:
                    continue        # a shared net moves two terminals at once
                bumped = v.copy()
                bumped[terminal[k]] += 1e-7
                assert (decision._currents(bumped)[0][k] - i[k]) / 1e-7 == \
                    pytest.approx(slope[k], rel=1e-3, abs=1e-9)


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.parametrize("key", [FOUR_SWITCH, DOUBLE_TAIL])
def test_the_delay_is_within_a_third_of_ngspice(key):
    """The decision model leaves out the gate-drain capacitances and reads
    the delay short: 7–34 % on the benchmark."""
    circuit = _circuit(*key)
    spec = replace(SPEC, delay_max_s=1e-9, cl=5e-15)
    result = size_comparator(circuit, _tech(), spec)
    measured = simulate_comparator(to_flat_spice(circuit, name="dut"), result, _tech(), spec)
    assert measured["wrong_decisions"] == 0
    assert result.metrics["delay_s"] < measured["delay_s"] < 1.35 * result.metrics["delay_s"]
