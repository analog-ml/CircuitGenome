"""The VCO sizer (``sizer/vco/``, issues #420, #431 and #459).

``size_vco`` sizes a current-starved ring to reach a frequency at
``vctrl_max``, reads the frequency at ``vctrl_min`` from the same devices, and
lengthens the starving devices until that stays under its ceiling.  It also
predicts the tuning gain, its linearity and the supply sensitivity.  The
frequencies and the power are read from the sized ring followed step by step
(``tests/test_vco_oscillation.py``); the closed form sizes the devices.
"""
from __future__ import annotations

import math
from dataclasses import replace
from functools import cache

import pytest

from circuitgenome.sizer import UnsupportedTechError, load_tech
from circuitgenome.sizer.devices.thermal_noise import THERMAL_ENERGY_J
from circuitgenome.sizer.vco import VCO_METRICS, VcoSpec, load_vco_spec, size_vco
from circuitgenome.sizer.vco.ring import (
    SUPPLY_STEP,
    TUNING_POINTS,
    RingState,
    edge_jitter_variance,
    frequency,
    period_jitter,
    phase_noise,
    power,
    supply_sensitivity,
    tuning_gain,
    tuning_grid,
)
from circuitgenome.sizer.vco.sizer import (
    DIFF_F_MARGIN,
    F_MARGIN,
    F_TOLERANCE,
    INVERTER_RATIO,
    _Sizer,
    size_at,
)
from circuitgenome.synthesizer import synthesize

SPEC = VcoSpec(vdd=3.3, vctrl_min=1.0, vctrl_max=3.0, cl=10e-15, f_high_min_hz=300e6,
               f_low_max_hz=50e6, power_max_w=1e-3)


@cache
def _tech():
    return load_tech("gf180mcu")


@cache
def _vcos():
    return tuple(synthesize(circuit_type="vco"))


def _vco(template, cell):
    return next(c for c in _vcos() if c.topology == template
                and c.variant_map["stage1"].name == cell)


BOTH = ("ring_vco_3", "starved_inverter")
#: The ring that does not swing rail to rail at any starving length.
NMOS_ONLY = ("ring_vco_3", "starved_inverter_nmos")
BOTH_5 = ("ring_vco_5", "starved_inverter")
NMOS_ONLY_5 = ("ring_vco_5", "starved_inverter_nmos")


# --- the spec ----------------------------------------------------------------

@pytest.mark.parametrize("change, message", [
    ({"vctrl_min": 3.0}, "0 < vctrl_min < vctrl_max <= vdd"),
    ({"vctrl_max": 3.5}, "0 < vctrl_min < vctrl_max <= vdd"),
    ({"cl": 0.0}, "positive load"),
    ({"f_low_max_hz": 400e6}, "below f_high_min_hz"),
    ({"kvco_linearity_min": 1.2}, "must be above 0 and at most 1"),
    ({"period_jitter_max_s": 0.0}, "period_jitter_max_s = 0.0 s must be positive"),
    ({"phase_noise_offset_hz": 0.0}, "phase_noise_offset_hz = 0.0 Hz must be positive"),
])
def test_an_unworkable_operating_point_is_refused(change, message):
    with pytest.raises(ValueError, match=message):
        replace(SPEC, **change)


def test_the_spec_loads_from_yaml(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("vdd: 3.3\nvctrl_min: 1.0\nvctrl_max: 3.0\ncl: 1.0e-14\n"
                    "f_high_min_hz: 3.0e8\nf_low_max_hz: 5.0e7\npower_max_w: 1.0e-3\n",
                    encoding="utf-8")
    assert load_vco_spec(path) == SPEC
    path.write_text(path.read_text(encoding="utf-8") + "delay_max_s: 1.0e-9\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Not VCO spec fields: delay_max_s"):
        load_vco_spec(path)


def test_the_metrics_bound_the_tuning_range_the_power_and_the_tuning_curve():
    assert [(m.key, m.spec_field, m.is_min) for m in VCO_METRICS] == [
        ("f_low_hz", "f_low_max_hz", False), ("f_high_hz", "f_high_min_hz", True),
        ("power_w", "power_max_w", False),
        ("kvco_hz_per_v", "kvco_max_hz_per_v", False),
        ("kvco_linearity", "kvco_linearity_min", True),
        ("supply_pushing_hz_per_v", "supply_pushing_max_hz_per_v", False),
        ("period_jitter_s", "period_jitter_max_s", False),
        ("phase_noise_dbc_hz", "phase_noise_max_dbc_hz", False)]
    assert SPEC.phase_noise_offset_hz == 1e6
    assert {m.spec_field for m in VCO_METRICS} <= set(VcoSpec.__dataclass_fields__)


# --- sizing ------------------------------------------------------------------

def test_it_needs_both_tables():
    with pytest.raises(UnsupportedTechError, match="I–V table"):
        size_vco(_vco(*BOTH), replace(_tech(), iv_table=None), SPEC)


def test_every_vco_reaches_its_target_and_stays_under_its_ceiling():
    """Every ring but the 3-stage NMOS-only one, which does not swing rail to
    rail.  A current-starved ring's target is met by the followed ring, to
    F_TOLERANCE; a differential ring's by its closed form."""
    for circuit in _vcos():
        if (circuit.topology, circuit.variant_map["stage1"].name) == NMOS_ONLY:
            continue
        result = size_vco(circuit, _tech(), SPEC)
        m = result.metrics
        differential = "diff" in circuit.topology
        target = SPEC.f_high_min_hz * (1 + (DIFF_F_MARGIN if differential else F_MARGIN))
        assert m["f_high_hz"] == pytest.approx(target, rel=1e-3 if differential else F_TOLERANCE)
        assert m["f_low_hz"] <= SPEC.f_low_max_hz, circuit.name
        assert set(result.margins) == {"f_low_hz", "f_high_hz", "power_w"}


@pytest.mark.slow
def test_a_ring_that_swings_rail_to_rail_at_no_length_does_not_size():
    """On the 3-stage NMOS-only ring the widened pull-ups beat the starved
    pull-down, and the output never comes near ground (#459)."""
    with pytest.raises(ValueError, match="At no starving length does the ring swing rail"):
        size_vco(_vco(*NMOS_ONLY), _tech(), SPEC)


def test_the_rules_target_is_corrected_until_the_followed_ring_lands():
    """The closed form reads the sized ring well above what the followed ring
    does, so the rules end up aiming it that much higher."""
    _transistors, high, _low = size_at(_vco(*BOTH), _tech(), SPEC, _tech().length.min)
    goal = SPEC.f_high_min_hz * (1 + F_MARGIN)
    assert high.followed.frequency_hz == pytest.approx(goal, rel=F_TOLERANCE)
    assert 1.3 * goal < frequency(high, SPEC.vdd) < 1.5 * goal


def test_a_slow_target_widens_the_inverters_behind_the_narrowest_starving_device():
    """At 360 MHz a minimum-width starving device passes more current than
    minimum-size inverters need; a fast target sizes the starving device up."""
    slow = size_vco(_vco(*BOTH), _tech(), SPEC).transistors
    assert slow["mn1_stage1"].w_um == _tech().width.min
    fast = size_vco(_vco(*BOTH), _tech(), replace(SPEC, f_high_min_hz=2e9,
                                                  f_low_max_hz=None)).transistors
    assert fast["mn1_stage1"].w_um > _tech().width.min
    assert fast["mn2_stage1"].w_um < slow["mn2_stage1"].w_um


def test_a_low_ceiling_lengthens_the_starving_devices():
    tight = replace(SPEC, f_low_max_hz=25e6)
    result = size_vco(_vco(*BOTH), _tech(), tight)
    assert result.transistors["mn1_stage1"].l_um > _tech().length.min
    assert result.metrics["f_low_hz"] <= 25e6
    with pytest.raises(ValueError, match="No starving length keeps the frequency"):
        size_vco(_vco(*BOTH), _tech(), replace(SPEC, f_low_max_hz=1e6))


@pytest.mark.parametrize("f_low_max_hz", [None, 250e6])
def test_a_ring_that_swings_only_at_the_ends_of_the_range_does_not_size(monkeypatch, f_low_max_hz):
    """A ring with a frequency at both ends of the control range and none
    somewhere between is refused for its swing, with or without a ceiling on
    the frequency at ``vctrl_min``.  One starving length keeps the test short."""
    every_length = _Sizer.starving_lengths
    monkeypatch.setattr(_Sizer, "starving_lengths", lambda self: every_length(self)[:1])
    monkeypatch.setattr(_Sizer, "tuning", lambda self, l_um: None)
    with pytest.raises(ValueError, match="At no starving length does the ring swing rail"):
        size_vco(_vco(*BOTH), _tech(), replace(SPEC, f_low_max_hz=f_low_max_hz))


def test_a_vctrl_min_under_threshold_is_bias_infeasible():
    result = size_vco(_vco(*BOTH), _tech(), replace(SPEC, vctrl_min=0.5))
    assert not result.bias_feasible and not result.transistors
    assert "does not turn the starving NMOS on" in result.warnings[0]


def test_an_nmos_only_ring_pulls_up_through_its_inverters():
    transistors, high, _ = size_at(_vco(*NMOS_ONLY), _tech(), SPEC, _tech().length.min)
    assert not any(ref.endswith("_bias") or ref.startswith("mp1_stage") for ref in transistors)
    assert high.i_bias == 0.0 and high.i_rise > INVERTER_RATIO * 0.99 * high.i_fall


def test_a_both_rails_ring_mirrors_its_starving_current():
    transistors, high, _ = size_at(_vco(*BOTH), _tech(), SPEC, _tech().length.min)
    assert transistors["mn1_bias"].w_um == transistors["mn1_stage1"].w_um
    assert transistors["mp1_bias"].w_um == transistors["mp1_stage1"].w_um
    assert high.i_rise == high.i_fall == high.i_bias


# --- the models ----------------------------------------------------------------

def test_the_frequency_and_power_models():
    state = RingState(node_caps=(30e-15, 20e-15, 20e-15), i_fall=50e-6, i_rise=100e-6,
                      i_bias=10e-6, noise_g_fall=0.0, noise_g_rise=0.0)
    period = 70e-15 * 1.65 * (1 / 50e-6 + 1 / 100e-6)
    assert frequency(state, 3.3) == pytest.approx(1 / period)
    assert power(state, 3.3, 10e-15) == pytest.approx(
        3.3 ** 2 * 80e-15 / period + 3.3 * 10e-6)


# --- the jitter and the phase noise ----------------------------------------------

def test_an_edges_jitter_is_the_nodes_noise_over_its_slope():
    """``σ_t² = (kT·C/I²)·(1 + (g_n/I)·vdd)``: the rail's kT/C, and the
    current-setting device's noise integrated over the edge."""
    cap, current, vdd = 20e-15, 100e-6, 3.3
    from_rail = THERMAL_ENERGY_J * cap / current ** 2
    assert edge_jitter_variance(cap, current, 0.0, vdd) == pytest.approx(from_rail)
    assert round(math.sqrt(from_rail) * 1e15) == 91
    # A device with g_n = I/vdd doubles it: its noise over the edge equals kT/C.
    assert edge_jitter_variance(cap, current, current / vdd, vdd) == pytest.approx(2 * from_rail)
    # Twice the current: half the edge time and twice the slope.
    assert edge_jitter_variance(cap, 2 * current, 0.0, vdd) == pytest.approx(from_rail / 4)


def test_the_period_jitter_adds_every_nodes_two_edges():
    state = RingState(node_caps=(30e-15, 20e-15), i_fall=50e-6, i_rise=100e-6, i_bias=0.0,
                      noise_g_fall=40e-6, noise_g_rise=300e-6)
    expected = sum(edge_jitter_variance(cap, 50e-6, 40e-6, 3.3)
                   + edge_jitter_variance(cap, 100e-6, 300e-6, 3.3)
                   for cap in (30e-15, 20e-15))
    assert period_jitter(state, 3.3) == pytest.approx(math.sqrt(expected))


def test_white_period_jitter_reads_as_phase_noise_falling_with_the_offset():
    """``L = σ_T²·f³/Δf²``: 1 ps at 100 MHz is −120 dBc/Hz at 1 MHz, and
    20 dB less a decade further out."""
    assert phase_noise(1e-12, 100e6, 1e6) == pytest.approx(-120.0)
    assert phase_noise(1e-12, 100e6, 10e6) == pytest.approx(-140.0)
    assert phase_noise(2e-12, 100e6, 1e6) == pytest.approx(-120.0 + 20 * math.log10(2))


@pytest.mark.parametrize("variants", [BOTH, NMOS_ONLY_5])
def test_the_jitter_is_predicted_at_vctrl_max_from_the_devices_setting_the_currents(variants):
    """The closed form's jitter, as a share of the closed form's own period,
    of the followed ring's period."""
    circuit = _vco(*variants)
    result = size_vco(circuit, _tech(), SPEC)
    sizer = _Sizer(circuit, _tech(), SPEC)
    _transistors, high, low = sizer.size_states(result.transistors["mn1_stage1"].l_um)
    m = result.metrics
    share = period_jitter(high, SPEC.vdd) * frequency(high, SPEC.vdd)
    assert m["period_jitter_s"] == pytest.approx(share / m["f_high_hz"])
    assert m["period_jitter_s"] > period_jitter(high, SPEC.vdd)     # the ring runs slower
    assert m["phase_noise_dbc_hz"] == pytest.approx(
        phase_noise(m["period_jitter_s"], m["f_high_hz"], SPEC.phase_noise_offset_hz))
    # A device set by vctrl_min carries less current and is noisier for it.
    assert low.noise_g_fall < high.noise_g_fall
    assert period_jitter(low, SPEC.vdd) > period_jitter(high, SPEC.vdd)


def test_the_noise_bounds_are_judged_not_sized_to():
    circuit = _vco(*BOTH)
    free = size_vco(circuit, _tech(), SPEC)
    bounded = size_vco(circuit, _tech(), replace(
        SPEC, period_jitter_max_s=1e-12, phase_noise_max_dbc_hz=-100.0))
    assert bounded.transistors == free.transistors
    assert "phase_noise_dbc_hz" not in free.margins
    assert bounded.margins["phase_noise_dbc_hz"] == pytest.approx(
        -100.0 - free.metrics["phase_noise_dbc_hz"])
    assert bounded.margins["period_jitter_s"] == pytest.approx(
        1e-12 - free.metrics["period_jitter_s"])


def test_docs_vco_sizing_jitter_example():
    """The jitter numbers ``docs/theory/vco_sizing.rst`` quotes for the
    3-stage ring starved on both rails, and the 5-stage ring's being the
    same."""
    circuit = _vco(*BOTH)
    result = size_vco(circuit, _tech(), SPEC)
    sizer = _Sizer(circuit, _tech(), SPEC)
    _t, high, _low = sizer.size_states(result.transistors["mn1_stage1"].l_um)
    cap = high.node_caps[1]
    assert (round(cap * 1e15, 1), round(high.i_fall * 1e6, 1), round(high.i_rise * 1e6, 1)) == \
        (18.7, 92.5, 92.5)
    assert (round(high.noise_g_fall * 1e6), round(high.noise_g_rise * 1e6)) == (35, 382)
    assert round(math.sqrt(THERMAL_ENERGY_J * cap) / high.i_fall * 1e15) == 95
    assert (round(1 + high.noise_g_fall / high.i_fall * SPEC.vdd, 1),
            round(1 + high.noise_g_rise / high.i_rise * SPEC.vdd, 1)) == (2.2, 14.6)
    edges = [math.sqrt(edge_jitter_variance(cap, i, g, SPEC.vdd)) * 1e15
             for i, g in ((high.i_fall, high.noise_g_fall), (high.i_rise, high.noise_g_rise))]
    assert [round(e) for e in edges] == [142, 364]
    # The closed form's jitter, and its share of the closed form's period.
    closed = period_jitter(high, SPEC.vdd)
    assert (round(closed * 1e15), round(closed * frequency(high, SPEC.vdd) * 1e4, 1)) == (679, 3.4)
    m = result.metrics
    assert (round(m["period_jitter_s"] * 1e15), round(m["f_high_hz"] / 1e6),
            round(m["phase_noise_dbc_hz"], 1)) == (940, 359, -103.9)
    five = size_vco(_vco(*BOTH_5), _tech(), SPEC).metrics
    assert (round(five["period_jitter_s"] * 1e15), round(five["phase_noise_dbc_hz"], 1)) == \
        (971, -103.6)


# --- the tuning curve and the supply sensitivity --------------------------------

def test_the_tuning_grid_spans_the_control_range_evenly():
    grid = tuning_grid(SPEC)
    assert len(grid) == TUNING_POINTS == 9
    assert grid == pytest.approx([1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 2.5, 2.75, 3.0])


def test_the_tuning_gain_is_the_steepest_slope_and_the_linearity_its_spread():
    """Slopes of 100, 200 and 50 MHz/V: the gain is the 200, the linearity
    50 over 200."""
    kvco, linearity = tuning_gain([1.0, 1.5, 2.0, 3.0], [10e6, 60e6, 160e6, 210e6])
    assert (kvco, linearity) == pytest.approx((200e6, 0.25))
    assert tuning_gain([1.0, 2.0, 3.0], [10e6, 20e6, 30e6]) == pytest.approx((10e6, 1.0))


def test_the_supply_sensitivity_is_the_frequencys_move_per_volt():
    """3 MHz across ±5 % of 3.3 V, 0.33 V: about 9.1 MHz/V, whichever way."""
    assert SUPPLY_STEP == 0.05
    assert supply_sensitivity(101e6, 98e6, 3.3) == pytest.approx(3e6 / 0.33)
    assert supply_sensitivity(98e6, 101e6, 3.3) == pytest.approx(3e6 / 0.33)


@pytest.mark.parametrize("variants", [BOTH, NMOS_ONLY_5])
def test_the_predictions_read_the_followed_ring_along_the_grid(variants):
    circuit = _vco(*variants)
    result = size_vco(circuit, _tech(), SPEC)
    sizer = _Sizer(circuit, _tech(), SPEC)
    transistors, high, low = sizer.size_states(result.transistors["mn1_stage1"].l_um)

    def f(vctrl, vdd=SPEC.vdd):
        return sizer._state(transistors, high.node_caps, vctrl, vdd).followed.frequency_hz

    # The grid's ends are the two frequencies the sizer already reports.
    assert (f(SPEC.vctrl_min), f(SPEC.vctrl_max)) == pytest.approx(
        (result.metrics["f_low_hz"], result.metrics["f_high_hz"]))
    kvco, linearity = tuning_gain(tuning_grid(SPEC), [f(v) for v in tuning_grid(SPEC)])
    m = result.metrics
    assert (m["kvco_hz_per_v"], m["kvco_linearity"]) == pytest.approx((kvco, linearity))
    assert 0 < linearity <= 1
    # The steepest slope is at least the average one across the range.
    assert kvco >= (m["f_high_hz"] - m["f_low_hz"]) / (SPEC.vctrl_max - SPEC.vctrl_min)
    assert m["supply_pushing_hz_per_v"] == pytest.approx(supply_sensitivity(
        f(SPEC.vctrl_max, SPEC.vdd * 0.95), f(SPEC.vctrl_max, SPEC.vdd * 1.05), SPEC.vdd))


def test_the_tuning_bounds_are_judged_not_sized_to():
    circuit = _vco(*BOTH)
    free = size_vco(circuit, _tech(), SPEC)
    bounded = size_vco(circuit, _tech(), replace(
        SPEC, kvco_max_hz_per_v=300e6, kvco_linearity_min=0.5,
        supply_pushing_max_hz_per_v=100e6))
    assert bounded.transistors == free.transistors
    assert "kvco_hz_per_v" not in free.margins
    assert bounded.margins["kvco_hz_per_v"] == pytest.approx(
        300e6 - free.metrics["kvco_hz_per_v"])
    assert bounded.margins["kvco_linearity"] == pytest.approx(
        free.metrics["kvco_linearity"] - 0.5)
    assert bounded.margins["supply_pushing_hz_per_v"] < 0      # predicted over the bound


def test_docs_vco_sizing_tuning_example():
    """The tuning-curve numbers ``docs/theory/vco_sizing.rst`` quotes."""
    m = size_vco(_vco(*BOTH), _tech(), SPEC).metrics
    assert (round(m["kvco_hz_per_v"] / 1e6), round(m["kvco_linearity"], 2),
            round(m["supply_pushing_hz_per_v"] / 1e6)) == (185, 0.64, 134)
    assert round((m["f_high_hz"] - m["f_low_hz"]) / 2.0 / 1e6) == 166   # the average slope
    assert round(m["f_high_hz"] / SPEC.vdd / 1e6) == 109               # f/vdd
    five = size_vco(_vco(*BOTH_5), _tech(), SPEC).metrics
    assert (round(five["f_high_hz"] / 1e6), round(five["f_low_hz"] / 1e6, 1),
            round(five["power_w"] * 1e6), round(five["kvco_hz_per_v"] / 1e6),
            round(five["kvco_linearity"], 2), round(five["supply_pushing_hz_per_v"] / 1e6)) == \
        (359, 28.9, 754, 180, 0.71, 101)


def test_docs_vco_sizing_worked_example():
    """Every number ``docs/theory/vco_sizing.rst`` quotes."""
    circuit = _vco(*BOTH)
    l_min = _tech().length.min
    sizer = _Sizer(circuit, _tech(), SPEC)
    assert round(_tech().width.min * sizer._on("nmos", l_min, 3.0) * 1e6, 1) == 92.5
    transistors, high, low = size_at(circuit, _tech(), SPEC, l_min)
    assert round(SPEC.f_high_min_hz * (1 + F_MARGIN) / 1e6) == 360
    assert (transistors["mn1_stage1"].w_um, round(transistors["mn2_stage1"].w_um, 3),
            round(transistors["mp2_stage1"].w_um, 3)) == (0.22, 4.885, 10.775)
    assert [round(c * 1e15) for c in high.node_caps] == [19, 19, 19]
    assert round(sum(high.node_caps) * 1e15, 1) == 56.4
    assert round(low.i_fall * 1e6, 1) == 8.1
    # What the closed form reads of this ring, and what the followed ring does.
    assert (round(frequency(high, 3.3) / 1e6), round(frequency(low, 3.3) / 1e6, 1)) == (497, 43.4)
    assert round(high.followed.frequency_hz / frequency(high, 3.3), 2) == 0.72
    m = size_vco(circuit, _tech(), SPEC).metrics
    assert (round(m["f_high_hz"] / 1e6), round(m["f_low_hz"] / 1e6, 1),
            round(m["power_w"] * 1e6)) == (359, 27.1, 764)
    # The power's parts: the bias branch, the nodes and the load charged once
    # a period, and what flows straight through the stages.
    bias = 3.3 * high.i_bias
    charging = m["f_high_hz"] * 3.3 ** 2 * (sum(high.node_caps) + SPEC.cl)
    assert (round(bias * 1e6), round(charging * 1e6, -1),
            round((m["power_w"] - bias - charging) * 1e6, -2)) == (305, 260, 200)
