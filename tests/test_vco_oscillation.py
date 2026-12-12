"""The followed ring (``sizer/vco/oscillation.py``, issue #459).

``FollowedRing`` follows a sized current-starved ring step by step from the
I–V table and reads its frequency, its power and whether its output swings
rail to rail.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.sizer.vco import simulate_vco, size_vco
from circuitgenome.sizer.vco import oscillation
from circuitgenome.sizer.vco.oscillation import READ_CYCLES, SWING_BAND, FollowedRing, Oscillation
from circuitgenome.sizer.vco.ring import frequency, power
from circuitgenome.sizer.vco.sizer import _Sizer, size_at
from circuitgenome.sizer.vco.verify import SWING_BAND as BENCH_SWING_BAND
from circuitgenome.synthesizer import to_flat_spice
from tests.test_vco_sizer import BOTH, BOTH_5, NMOS_ONLY, SPEC, _tech, _vco


def _ring(variants=BOTH):
    """A ring sized by the rules at the shortest starving length, ready to be
    followed, with what the closed form reads of it at ``vctrl_max``."""
    circuit = _vco(*variants)
    transistors, high, _low = size_at(circuit, _tech(), SPEC, _tech().length.min)
    iv = _Sizer(circuit, _tech(), SPEC).iv
    return FollowedRing(circuit, transistors, _tech(), iv, SPEC.cl), high


def test_a_starved_ring_runs_at_about_two_thirds_of_the_closed_form():
    """Each stage's two branches conduct together while its input is between
    the rails, so every edge starts late."""
    ring, high = _ring()
    closed = frequency(high, SPEC.vdd)
    followed = ring.oscillate(SPEC.vctrl_max, SPEC.vdd, closed)
    assert 0.6 < followed.frequency_hz / closed < 0.8


def test_more_control_voltage_runs_the_ring_faster():
    ring, high = _ring()
    expected = frequency(high, SPEC.vdd)
    slow, fast = (ring.oscillate(vctrl, SPEC.vdd, expected).frequency_hz
                  for vctrl in (2.0, 3.0))
    assert slow < fast


def test_the_power_counts_the_current_straight_through_the_stages():
    """More than the bias branch and the nodes' charge at the followed
    frequency: both branches of a stage conduct while it switches."""
    ring, high = _ring()
    followed = ring.oscillate(SPEC.vctrl_max, SPEC.vdd, frequency(high, SPEC.vdd))
    charging = followed.frequency_hz * SPEC.vdd ** 2 * (sum(high.node_caps) + SPEC.cl)
    assert followed.power_w > 1.2 * (SPEC.vdd * high.i_bias + charging)
    # The closed form, at its own higher frequency, still reads less.
    assert followed.power_w > power(high, SPEC.vdd, SPEC.cl)


def test_the_expected_frequency_only_sets_the_time_step():
    """Told to expect a third more, the ring is followed in finer steps and
    reads within 2 % of the same."""
    ring, high = _ring()
    expected = frequency(high, SPEC.vdd)
    coarse = ring.oscillate(SPEC.vctrl_max, SPEC.vdd, expected)
    fine = ring.oscillate(SPEC.vctrl_max, SPEC.vdd, expected * 4 / 3)
    assert fine.frequency_hz == pytest.approx(coarse.frequency_hz, rel=0.02)
    assert fine.power_w == pytest.approx(coarse.power_w, rel=0.02)


def test_a_ring_whose_output_stays_far_from_a_rail_has_no_frequency():
    """The 3-stage NMOS-only ring's widened pull-ups beat its starved
    pull-down: its output never leaves the neighbourhood of ground."""
    ring, high = _ring(NMOS_ONLY)
    assert ring.oscillate(SPEC.vctrl_max, SPEC.vdd, frequency(high, SPEC.vdd)) == \
        Oscillation(None, None)
    # The model asks for less swing than the bench does: it reads the swing
    # less surely.
    assert SWING_BAND > BENCH_SWING_BAND


def test_a_stuck_ring_is_given_up(monkeypatch):
    """With no control voltage the starving devices are off and nothing
    moves: the ring is followed for MAX_PERIODS expected periods, no more."""
    ring, high = _ring()
    steps = []
    step = ring._network.step
    monkeypatch.setattr(ring._network, "step", lambda *args: steps.append(1) or step(*args))
    assert ring.oscillate(0.0, SPEC.vdd, frequency(high, SPEC.vdd)).frequency_hz is None
    assert len(steps) == oscillation.STEPS_PER_PERIOD * oscillation.MAX_PERIODS
    assert READ_CYCLES < oscillation.CYCLES


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_the_followed_frequency_is_within_a_tenth_of_ngspice():
    """The 5-stage ring starved on both rails, at both ends of the range."""
    circuit = _vco(*BOTH_5)
    result = size_vco(circuit, _tech(), SPEC)
    measured = simulate_vco(to_flat_spice(circuit, name="dut"), result, _tech(), SPEC)
    assert measured["not_oscillating"] == []
    assert measured["f_high_hz"] == pytest.approx(result.metrics["f_high_hz"], rel=0.1)
    assert measured["f_low_hz"] == pytest.approx(result.metrics["f_low_hz"], rel=0.15)
    assert 1.0 < measured["power_w"] / result.metrics["power_w"] < 1.4
