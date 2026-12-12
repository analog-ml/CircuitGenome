"""The double-tail comparator's sizer (issue #428).

``size_comparator`` sizes a double-tail comparator from its preamp's tail
current, as it sizes a StrongARM from its one tail current, and predicts its
metrics with the two-stage models of ``sizer/comparator/double_tail.py``.
"""
from __future__ import annotations

import math
from dataclasses import replace

import pytest

from circuitgenome.sizer.comparator import COMPARATOR_METRICS, size_comparator
from circuitgenome.sizer.comparator import double_tail
from circuitgenome.sizer.comparator.double_tail import (
    DoubleTailState,
    latch_stage_gain,
    preamp_gain,
)
from circuitgenome.sizer.comparator.sizer import (
    LATCH_CURRENT_RATIO,
    LATCH_OFFSET_SHARE,
    LATCH_STAGE_INPUTS,
    LATCH_STAGE_TAIL,
    LATCH_TAIL_VDS,
    PRECHARGE_SHARE,
    PREAMP_GM_ID,
    TAIL,
    _sizer_for,
    size_at,
)
from circuitgenome.sizer.comparator.timing import integration_noise_sigma
from circuitgenome.sizer.devices.thermal_noise import NOISE_GAMMA, THERMAL_ENERGY_J
from tests.test_comparator_sizer import SPEC, _circuit, _comparators, _tech

TEMPLATES = ("double_tail_comparator", "double_tail_comparator_buffered")
NMOS = (TEMPLATES[0], "differential_pair_nmos", "reset_outputs_pmos")
PMOS = (TEMPLATES[0], "differential_pair_pmos", "reset_outputs_nmos")
BUFFERED = (TEMPLATES[1], "differential_pair_nmos", "reset_outputs_pmos")


def _double_tails():
    return [c for c in _comparators() if c.topology in TEMPLATES]


# --- sizing ------------------------------------------------------------------

def test_every_double_tail_is_sized_to_the_delay_bound():
    """All eight size, with every metric predicted and the delay at the bound."""
    assert len(_double_tails()) == 8
    for circuit in _double_tails():
        result = size_comparator(circuit, _tech(), SPEC)
        assert result.bias_feasible, circuit.name
        assert set(result.metrics) == {m.key for m in COMPARATOR_METRICS}
        assert result.metrics["delay_s"] == pytest.approx(SPEC.delay_max_s, rel=2e-3)
        assert set(result.transistors) == {ref for ref, d in circuit.devices
                                           if d.type in ("nmos", "pmos")}


def test_both_tails_carry_the_one_current_the_search_finds():
    """The preamp's tail current is the one searched for; the latch stage's is
    LATCH_CURRENT_RATIO times it, half through each of its input devices."""
    t = size_comparator(_circuit(*NMOS), _tech(), SPEC).transistors
    i_peak = t[TAIL].ids_a
    assert t[LATCH_STAGE_TAIL].ids_a == pytest.approx(LATCH_CURRENT_RATIO * i_peak)
    assert t[LATCH_STAGE_INPUTS[0]].ids_a == pytest.approx(LATCH_CURRENT_RATIO * i_peak / 2)
    assert t["m1_input_pair"].ids_a == pytest.approx(i_peak / 2)


def test_the_input_pair_sits_in_strong_inversion():
    """At PREAMP_GM_ID, so its Vgs is the table's at that gm/Id and the tail
    switch has the rest of vcm across it."""
    circuit = _circuit(*NMOS)
    sizer = _sizer_for(circuit, _tech(), SPEC)
    pair = size_comparator(circuit, _tech(), SPEC).transistors["m1_input_pair"]
    vgs = sizer.model.lut.vgs("nmos", PREAMP_GM_ID, sizer.l_um)
    assert pair.vgs_v == pytest.approx(vgs, rel=0.02)
    assert sizer.tail_vds(1e-5) == pytest.approx(SPEC.vcm - vgs, abs=1e-6)


def test_the_latch_tail_passes_its_current_with_half_a_volt_across_it():
    circuit = _circuit(*NMOS)
    sizer = _sizer_for(circuit, _tech(), SPEC)
    tail = size_comparator(circuit, _tech(), SPEC).transistors[LATCH_STAGE_TAIL]
    passes = tail.w_um * sizer.iv.id_per_w("pmos", sizer.l_um, SPEC.vdd, LATCH_TAIL_VDS)
    assert tail.ids_a <= passes < tail.ids_a * 1.02        # rounded up to the width grid


def test_the_pmos_input_double_tail_is_the_mirror_image():
    """PMOS preamp and latch-stage input devices, an NMOS latch tail and NMOS
    precharge switches."""
    circuit = _circuit(*PMOS)
    types = {ref: d.type for ref, d in circuit.devices}
    assert (types["m1_input_pair"], types["mi1_latch_stage"], types["mt_latch_stage"],
            types["m1_reset"]) == ("pmos", "pmos", "nmos", "nmos")
    result = size_comparator(circuit, _tech(), SPEC)
    assert result.transistors["m1_input_pair"].vgs_v < 0
    assert (result.metrics["input_cm_min_v"], result.metrics["input_cm_max_v"] < SPEC.vdd) == \
        (0.0, True)


def test_the_precharge_switches_get_their_share_of_the_reset_bound():
    """Their R·C·ln 10 on the input pair's drains is PRECHARGE_SHARE of the
    bound, or less where the minimum width is already faster."""
    circuit = _circuit(*NMOS)
    for spec in (SPEC, replace(SPEC, reset_max_s=50e-12)):
        result = size_comparator(circuit, _tech(), spec)
        state = size_at(circuit, _tech(), spec, result.transistors[TAIL].ids_a)[2]
        precharge = state.r_precharge * state.c_p * math.log(10.0)
        at_minimum = result.transistors["m1_reset"].w_um == _tech().width.min
        if at_minimum:
            assert precharge < PRECHARGE_SHARE * spec.reset_max_s
        else:
            assert precharge == pytest.approx(PRECHARGE_SHARE * spec.reset_max_s, rel=0.03)
    assert not at_minimum       # the tight bound widened them


def test_the_buffered_template_keeps_the_load_off_the_latch():
    plain = size_at(_circuit(*NMOS), _tech(), SPEC, 5e-5)[2]
    buffered = size_at(_circuit(*BUFFERED), _tech(), SPEC, 5e-5)[2]
    assert buffered.buffer_on_current and plain.buffer_on_current is None
    assert buffered.c_x < plain.c_x - 0.5 * SPEC.cl


def test_an_offset_bound_widens_each_pair_to_its_share():
    """The pair to √(1 − share) of the bound; the latch stage's input devices
    and its cross-coupled devices to theirs, referred through the gains."""
    circuit, bound = _circuit(*NMOS), 3e-3
    spec = replace(SPEC, offset_max_v=bound)
    result = size_comparator(circuit, _tech(), spec)
    state = size_at(circuit, _tech(), spec, result.transistors[TAIL].ids_a)[2]
    assert result.metrics["offset_sigma_v"] <= bound
    assert state.sigma_pair <= bound * math.sqrt(1 - LATCH_OFFSET_SHARE) * 1.001
    assert state.sigma_input / preamp_gain(state, spec) <= \
        bound * math.sqrt(LATCH_OFFSET_SHARE / 2) * 1.001
    free = size_comparator(circuit, _tech(), SPEC)
    assert result.transistors["m1_input_pair"].w_um > free.transistors["m1_input_pair"].w_um
    assert result.metrics["energy_j"] > free.metrics["energy_j"]


# --- the two-stage models ------------------------------------------------------

STATE = DoubleTailState(
    i_preamp=100e-6, i_latch=200e-6, c_p=5e-15, c_x=30e-15, gm_pair=600e-6, gm_input=500e-6,
    gm_source=400e-6, gm_latch=1e-3, v_let=0.8, vth_latch=0.5, r_precharge=10e3, r_input=1e3,
    buffer_on_current=None, sigma_pair=4e-3, sigma_input=12e-3, sigma_source=10e-3,
    sigma_rail=15e-3)


def test_the_two_gains():
    """A₁ = (gm₁/(I₁/2))·(vdd − V_let); A₂ = (gm_in/(I₂/2))·Vth."""
    assert preamp_gain(STATE, SPEC) == pytest.approx(600e-6 / 50e-6 * (3.3 - 0.8))
    assert latch_stage_gain(STATE) == pytest.approx(500e-6 / 100e-6 * 0.5)


def test_the_delay_is_the_four_steps():
    t1 = 5e-15 * 2.5 / 50e-6
    t2 = 30e-15 * 0.5 / 100e-6
    t3 = 30e-15 / 1e-3 * math.log(1.65 / (30.0 * 2.5 * 1e-3))
    assert double_tail.delay(STATE, SPEC) == pytest.approx(t1 + t2 + t3)
    buffered = replace(STATE, buffer_on_current=200e-6)
    assert double_tail.delay(buffered, SPEC) - double_tail.delay(STATE, SPEC) == \
        pytest.approx(SPEC.cl * 1.65 / 200e-6)


def test_the_energy_counts_both_drains_the_outputs_and_the_shorted_tail():
    t1 = 5e-15 * 2.5 / 50e-6
    expected = 2 * 5e-15 * 3.3 ** 2 + 30e-15 * 3.3 * (3.3 + 0.5) + 200e-6 * 3.3 * t1
    assert double_tail.energy(STATE, SPEC) == pytest.approx(expected)
    buffered = replace(STATE, buffer_on_current=200e-6)
    assert double_tail.energy(buffered, SPEC) == pytest.approx(expected + SPEC.cl * 3.3 ** 2)


def test_the_reset_is_the_slower_of_the_drains_and_the_outputs():
    """The outputs wait for the drains to turn the input devices on."""
    turn_on = 10e3 * 5e-15 * math.log(3.3 / 2.5)
    outputs = turn_on + 1e3 * 30e-15 * math.log(10.0)
    assert double_tail.reset_time(STATE, SPEC) == pytest.approx(
        max(10e3 * 5e-15 * math.log(10.0), outputs))
    slow_precharge = replace(STATE, r_precharge=100e3, r_input=10.0)
    assert double_tail.reset_time(slow_precharge, SPEC) == pytest.approx(
        100e3 * 5e-15 * math.log(10.0))


def test_the_noise_adds_the_latch_stages_behind_the_preamps_gain():
    a1, a2 = double_tail.preamp_gain(STATE, SPEC), double_tail.latch_stage_gain(STATE)
    preamp = integration_noise_sigma(a1 * STATE.c_p, STATE.c_p)
    latch_stage = integration_noise_sigma(a2 * STATE.c_x, STATE.c_x, 1.0 + 400 / 500)
    assert double_tail.noise_sigma(STATE, SPEC) == pytest.approx(
        math.hypot(preamp, latch_stage / a1))
    assert (round(preamp * 1e6), round(latch_stage * 1e6),
            round(double_tail.noise_sigma(STATE, SPEC) * 1e6)) == (275, 556, 275)


def test_the_offset_refers_each_pair_through_the_gain_in_front_of_it():
    a1, a2 = preamp_gain(STATE, SPEC), latch_stage_gain(STATE)
    source = 10e-3 * 400e-6 / 500e-6
    expected = math.sqrt(4e-3 ** 2 + (12e-3 ** 2 + source ** 2) / a1 ** 2
                         + (15e-3 / (a1 * a2)) ** 2)
    assert double_tail.offset_sigma(STATE, SPEC) == pytest.approx(expected)


def test_docs_comparator_sizing_double_tail_example():
    """Every number the double-tail example of
    ``docs/theory/comparator_sizing.rst`` quotes."""
    circuit = _circuit(*NMOS)
    sizer = _sizer_for(circuit, _tech(), SPEC)
    assert (round(sizer.model.lut.vgs("nmos", PREAMP_GM_ID, sizer.l_um), 2),
            round(sizer.tail_vds(1e-5), 2)) == (0.86, 0.79)
    # An eighth of the bound's variance for the input devices, a sixteenth for
    # each cross-coupled pair.
    assert (LATCH_OFFSET_SHARE / 2, LATCH_OFFSET_SHARE / 4) == (1 / 8, 1 / 16)
    result = size_comparator(circuit, _tech(), SPEC)
    t = result.transistors
    i_peak = t[TAIL].ids_a
    assert (round(i_peak * 1e6, 1), round(t[LATCH_STAGE_TAIL].ids_a * 1e6, 1)) == (48.6, 48.6)
    assert (round(t["m1_input_pair"].w_um, 2), round(t["mi1_latch_stage"].w_um, 2),
            round(t["mn1_latch_stage"].w_um, 2), round(t["mp1_latch_stage"].w_um, 2),
            t[TAIL].w_um, t[LATCH_STAGE_TAIL].w_um, t["m1_reset"].w_um) == \
        (1.29, 1.29, 1.29, 3.38, 0.22, 0.5, 0.22)
    state = size_at(circuit, _tech(), SPEC, i_peak)[2]
    a1, a2 = preamp_gain(state, SPEC), latch_stage_gain(state)
    tau = state.c_x / state.gm_latch
    assert (round(state.c_p * 1e15, 1), round(state.c_x * 1e15, 1), round(state.v_let, 2)) == \
        (1.5, 26.3, 0.86)
    assert (round(state.c_p * (SPEC.vdd - state.v_let) / (i_peak / 2) * 1e12),
            round(state.c_x * state.vth_latch / (state.i_latch / 2) * 1e12),
            round(a1, 1), round(a2, 1), round(a1 * a2), round(tau * 1e12),
            round(tau * math.log(1.65 / (a1 * a2 * 1e-3)) * 1e12)) == \
        (146, 525, 14.6, 2.9, 43, 90, 329)
    m = result.metrics
    assert (round(m["delay_s"] * 1e9, 2), round(m["energy_j"] * 1e15),
            round(m["reset_s"] * 1e12), round(m["kickback_c"] * 1e15, 1)) == (1.0, 383, 84, 2.6)
    # The energy's three parts.
    assert (round(2 * state.c_p * SPEC.vdd ** 2 * 1e15),
            round(state.c_x * SPEC.vdd * (SPEC.vdd + state.vth_latch) * 1e15),
            round(state.i_latch * SPEC.vdd * 146e-12 * 1e15)) == (32, 328, 23)
    # The offset: the pair, and the latch stage's three pairs referred to the input.
    source = state.sigma_source * state.gm_source / state.gm_input
    assert [round(x * 1e3, 2) for x in (
        state.sigma_pair, state.sigma_input / a1, source / a1,
        state.sigma_rail / (a1 * a2), m["offset_sigma_v"])] == [16.82, 1.15, 0.68, 0.39, 16.87]
    # The noise: the preamp's two parts, and the latch stage's behind A₁.
    preamp_charge = a1 * state.c_p
    latch_stage = integration_noise_sigma(a2 * state.c_x, state.c_x,
                                          1 + state.gm_source / state.gm_input)
    assert round(preamp_charge * 1e15, 1) == 21.3
    assert [round(x * 1e6) for x in (
        math.sqrt(4 * THERMAL_ENERGY_J * NOISE_GAMMA / preamp_charge),
        math.sqrt(2 * THERMAL_ENERGY_J * state.c_p) / preamp_charge,
        integration_noise_sigma(preamp_charge, state.c_p), latch_stage, latch_stage / a1,
        m["noise_sigma_v"])] == [720, 163, 738, 571, 39, 739]
