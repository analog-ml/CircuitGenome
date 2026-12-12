"""The differential ring VCO (``ring_vco_diff_*``, issue #432).

Each stage is a differential pair with symmetric loads, biased by a replica
half-stage, and a buffer turns the ring's small swing into a rail-to-rail
output.  The first tests check the models on made-up numbers
(``sizer/vco/differential.py``); the next the sizing rules; the last run
ngspice.
"""
from __future__ import annotations

import math
from dataclasses import replace

import pytest

from circuitgenome.sizer.devices.thermal_noise import NOISE_GAMMA, THERMAL_ENERGY_J
from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.sizer.vco import simulate_vco, size_vco
from circuitgenome.sizer.vco import verify
from circuitgenome.sizer.vco.differential import (
    DifferentialRingState,
    frequency,
    period_jitter,
    power,
)
from circuitgenome.sizer.vco.ring import edge_jitter_variance, phase_noise
from circuitgenome.sizer.vco.sizer import (
    BUFFER_INPUT_SHARE,
    DIFF_F_MARGIN,
    DIFF_SWING_V,
    PAIR_OVERDRIVE_SHARE,
    _DifferentialSizer,
    _Sizer,
    _sizer_for,
)
from circuitgenome.synthesizer import to_flat_spice
from tests.test_vco_sizer import BOTH_5, SPEC, _tech, _vco, _vcos

DIFF_3, DIFF_4 = "ring_vco_diff_3", "ring_vco_diff_4"


def _ring(template):
    return next(c for c in _vcos() if c.topology == template)


def _states(template):
    """``(sizing result, state at vctrl_max, state at vctrl_min)``."""
    circuit = _ring(template)
    result = size_vco(circuit, _tech(), SPEC)
    sizer = _sizer_for(circuit, _tech(), SPEC)
    _t, high, low = sizer.size_states(result.transistors["mn1_stage1"].l_um)
    return result, high, low


# --- the models ---------------------------------------------------------------

STATE = DifferentialRingState(
    node_caps=(60e-15, 50e-15, 50e-15), i_tail=100e-6, swing_v=1.0, i_static=120e-6,
    noise_g_stage=1e-3, buffer_cap=1e-15, i_buffer=10e-6, noise_g_buffer=100e-6)


def test_a_stage_switches_as_a_resistor_charges_a_capacitor():
    """Each stage's delay is ln 2·R·C with R = V_sw/I, and a period sends
    every stage through both directions."""
    resistance = 1.0 / 100e-6                                  # 10 kΩ
    period = 2 * sum(math.log(2) * resistance * cap for cap in STATE.node_caps)
    assert frequency(STATE) == pytest.approx(1 / period)
    assert round(frequency(STATE) / 1e6) == 451
    # Twice the current on the same swing: half the resistance, twice the speed.
    assert frequency(replace(STATE, i_tail=200e-6)) == pytest.approx(2 * frequency(STATE))


def test_the_power_is_every_tail_the_bias_and_the_load():
    expected = 3.3 * (3 * 100e-6 + 120e-6) + frequency(STATE) * 3.3 ** 2 * 10e-15
    assert power(STATE, 3.3, 10e-15) == pytest.approx(expected)


def test_the_jitter_adds_every_stages_two_switchings_and_the_buffers_two_edges():
    ring = sum(2 * 2 * edge_jitter_variance(cap, 100e-6, 1e-3, 1.0) for cap in STATE.node_caps)
    buffer = 2 * edge_jitter_variance(1e-15, 10e-6, 100e-6, 3.3)
    assert period_jitter(STATE, 3.3) == pytest.approx(math.sqrt(ring + buffer))
    # A quiet buffer leaves the ring's alone.
    quiet = replace(STATE, noise_g_buffer=0.0, buffer_cap=0.0)
    assert period_jitter(quiet, 3.3) == pytest.approx(math.sqrt(ring))
    # The stage's noise conductance multiplies the load's kT/C: 1 + g·V_sw/I.
    alone = edge_jitter_variance(50e-15, 100e-6, 0.0, 1.0)
    assert alone == pytest.approx(THERMAL_ENERGY_J * 50e-15 / 100e-6 ** 2)
    assert edge_jitter_variance(50e-15, 100e-6, 1e-3, 1.0) == pytest.approx(11 * alone)


# --- the sizing rules -----------------------------------------------------------

def test_a_differential_ring_gets_the_differential_rules():
    assert isinstance(_sizer_for(_ring(DIFF_3), _tech(), SPEC), _DifferentialSizer)
    assert type(_sizer_for(_vco(*BOTH_5), _tech(), SPEC)) is _Sizer


@pytest.mark.parametrize("template", [DIFF_3, DIFF_4])
def test_every_stage_the_replica_and_the_buffer_are_sized(template):
    circuit = _ring(template)
    result = size_vco(circuit, _tech(), SPEC)
    assert set(result.transistors) == {ref for ref, _ in circuit.devices}
    t = result.transistors
    for slot in (s for s in circuit.variant_map if s.startswith("stage")):
        assert t[f"mn1_{slot}"] == replace(t["mn1_stage1"], ref=f"mn1_{slot}")
        assert {t[f"{ref}_{slot}"].w_um for ref in ("mp1", "mp2", "mp3", "mp4")} == \
            {t["mp1_stage1"].w_um}
        assert t[f"mn2_{slot}"].w_um == t[f"mn3_{slot}"].w_um
    # The replica copies a stage's tail, input and load devices.
    assert (t["mn1_bias"].w_um, t["mn1_bias"].l_um) == \
        (t["mn1_stage1"].w_um, t["mn1_stage1"].l_um)
    assert t["mn2_bias"].w_um == t["mn2_stage1"].w_um
    assert t["mp1_bias"].w_um == t["mp2_bias"].w_um == t["mp1_stage1"].w_um


def test_the_loads_set_the_swing_at_the_tail_current():
    """Each load PMOS passes half the tail current at the swing, so the two
    of a load pass all of it."""
    result, high, low = _states(DIFF_3)
    sizer = _sizer_for(_ring(DIFF_3), _tech(), SPEC)
    load = result.transistors["mp1_stage1"]
    assert high.swing_v == pytest.approx(DIFF_SWING_V, abs=0.01) and DIFF_SWING_V == 1.0
    assert 2 * load.w_um * sizer._load_current(high.swing_v) == pytest.approx(
        high.i_tail, rel=0.01)
    # Less current drops less across the same load.
    assert low.i_tail < high.i_tail / 5 and low.swing_v < high.swing_v


def test_a_slow_target_widens_the_input_devices_behind_the_narrowest_tail():
    """A minimum-width tail passes more than a minimum-size stage needs at
    the benchmark's frequency; a fast target sizes the tail up instead."""
    slow = size_vco(_ring(DIFF_3), _tech(), SPEC).transistors
    fast = size_vco(_ring(DIFF_3), _tech(),
                    replace(SPEC, f_high_min_hz=3e9, f_low_max_hz=None)).transistors
    assert slow["mn1_stage1"].w_um == _tech().width.min < fast["mn1_stage1"].w_um
    # Unwidened, the input device carries the tail current at half the swing
    # above its threshold; widened, it is far wider than that.
    assert PAIR_OVERDRIVE_SHARE == 0.5
    assert slow["mn2_stage1"].w_um > 5 * fast["mn2_stage1"].w_um * (
        slow["mn1_stage1"].ids_a / fast["mn1_stage1"].ids_a)


def test_more_stages_need_less_capacitance_each_for_the_same_frequency():
    three, four = _states(DIFF_3), _states(DIFF_4)
    assert sum(three[1].node_caps) == pytest.approx(sum(four[1].node_caps), rel=1e-3)
    assert three[0].transistors["mn2_stage1"].w_um > four[0].transistors["mn2_stage1"].w_um
    # Four stages burn a quarter more current in their tails.
    assert four[0].metrics["power_w"] > three[0].metrics["power_w"]


def test_the_supply_only_reaches_the_frequency_through_the_tail():
    """The swing is counted down from vdd and the tail current is set
    against ground, so the model's frequency hardly moves with the supply:
    far less than the current-starved ring's."""
    differential = size_vco(_ring(DIFF_3), _tech(), SPEC).metrics
    starved = size_vco(_vco(*BOTH_5), _tech(), SPEC).metrics
    assert differential["supply_pushing_hz_per_v"] < starved["supply_pushing_hz_per_v"] / 5


def test_docs_vco_sizing_differential_example():
    """The numbers ``docs/theory/vco_sizing.rst`` quotes for the 3-stage
    differential ring."""
    result, high, low = _states(DIFF_3)
    t, m = result.transistors, result.metrics
    assert (DIFF_F_MARGIN, round(SPEC.f_high_min_hz * (1 + DIFF_F_MARGIN) / 1e6)) == (0.2, 360)
    assert (t["mn1_stage1"].w_um, t["mn1_stage1"].l_um, round(high.i_tail * 1e6, 1)) == \
        (0.22, 0.28, 92.5)
    assert (round(t["mp1_stage1"].w_um, 2), round(t["mn2_stage1"].w_um, 1)) == (7.33, 41.1)
    assert (round(high.swing_v, 2), round(high.swing_v / high.i_tail / 1e3, 1)) == (1.0, 10.8)
    assert ([round(c * 1e15, 1) for c in high.node_caps], round(sum(high.node_caps) * 1e15)) == \
        ([62.5, 61.4, 61.4], 185)
    assert round(math.log(2) * high.node_caps[1] * high.swing_v / high.i_tail * 1e12) == 460
    assert (round(m["f_high_hz"] / 1e6), round(m["f_low_hz"] / 1e6, 1)) == (360, 40.7)
    assert (round(low.i_tail * 1e6, 1), round(low.swing_v, 2)) == (8.1, 0.77)
    # The power's three parts.
    assert (round(SPEC.vdd * 3 * high.i_tail * 1e6), round(SPEC.vdd * high.i_static * 1e6),
            round(m["f_high_hz"] * SPEC.vdd ** 2 * SPEC.cl * 1e6),
            round(m["power_w"] * 1e3, 2)) == (915, 333, 39, 1.29)
    assert (round(m["kvco_hz_per_v"] / 1e6), round(m["kvco_linearity"], 2),
            round(m["supply_pushing_hz_per_v"] / 1e6)) == (170, 0.86, 10)
    # The jitter: the stages', the buffer's, and both.
    ring = math.sqrt(sum(4 * edge_jitter_variance(c, high.i_tail, high.noise_g_stage,
                                                  high.swing_v) for c in high.node_caps))
    buffer = math.sqrt(2 * edge_jitter_variance(high.buffer_cap, high.i_buffer,
                                                high.noise_g_buffer, SPEC.vdd))
    assert (round(high.noise_g_stage * 1e6),
            round(1 + high.noise_g_stage / high.i_tail * high.swing_v, 1)) == (1102, 12.9)
    assert (round(ring * 1e12, 2), round(buffer * 1e12, 2),
            round(m["period_jitter_s"] * 1e12, 2), round(m["phase_noise_dbc_hz"], 1)) == \
        (2.15, 1.51, 2.63, -94.9)
    assert m["phase_noise_dbc_hz"] == pytest.approx(
        phase_noise(m["period_jitter_s"], m["f_high_hz"], 1e6))
    assert (BUFFER_INPUT_SHARE, NOISE_GAMMA) == (0.1, 2 / 3)


# --- the bench ------------------------------------------------------------------

def test_a_differential_ring_is_kicked_on_both_nets_of_its_first_stage():
    circuit = _ring(DIFF_3)
    from circuitgenome.sizer.spice.netlist import inject_sizes, parse_subckt
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    body = inject_sizes(body, size_vco(circuit, _tech(), SPEC))
    deck = verify._deck(_tech(), name, ports, body, SPEC, 3.0, 360e6, None)
    assert ".ic v(xdut.net_n1)=0\n.ic v(xdut.net_p1)=3.3\n" in deck
    starved = _vco(*BOTH_5)
    name, ports, body = parse_subckt(to_flat_spice(starved))
    body = inject_sizes(body, size_vco(starved, _tech(), SPEC))
    assert "net_p1" not in verify._deck(_tech(), name, ports, body, SPEC, 3.0, 510e6, None)


spice = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")


@pytest.mark.spice
@spice
def test_docs_vco_sizing_differential_against_the_bench():
    """docs/theory/vco_sizing.rst: the 3-stage differential ring measures
    370 MHz and 48 MHz at the ends, 1.64 mW, 167 MHz/V with a linearity of
    0.92, and 30.5 MHz per volt of supply."""
    spec = replace(SPEC, kvco_max_hz_per_v=1e9, kvco_linearity_min=0.1,
                   supply_pushing_max_hz_per_v=1e9)
    circuit = _ring(DIFF_3)
    result = size_vco(circuit, _tech(), spec)
    measured = simulate_vco(to_flat_spice(circuit), result, _tech(), spec)
    assert measured["not_oscillating"] == [] and measured["notes"] == []
    assert (round(measured["f_high_hz"] / 1e6), round(measured["f_low_hz"] / 1e6),
            round(measured["power_w"] * 1e3, 2)) == (370, 48, 1.64)
    assert (round(measured["kvco_hz_per_v"] / 1e6), round(measured["kvco_linearity"], 2),
            round(measured["supply_pushing_hz_per_v"] / 1e6, 1)) == (167, 0.92, 30.5)
    assert round(370 / 360, 2) == 1.03


@pytest.mark.spice
@spice
def test_the_four_stage_differential_ring_oscillates_rail_to_rail():
    circuit = _ring(DIFF_4)
    result = size_vco(circuit, _tech(), SPEC)
    measured = simulate_vco(to_flat_spice(circuit), result, _tech(), SPEC)
    assert measured["not_oscillating"] == [] and measured["notes"] == []
    assert measured["f_high_hz"] == pytest.approx(result.metrics["f_high_hz"], rel=0.2)
    assert measured["f_low_hz"] < SPEC.f_low_max_hz
