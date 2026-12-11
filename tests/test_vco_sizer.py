"""The VCO sizer (``sizer/vco/``, issues #420 and #431).

``size_vco`` sizes a current-starved ring to reach a frequency at
``vctrl_max``, reads the frequency at ``vctrl_min`` from the same devices, and
lengthens the starving devices until that stays under its ceiling.  It also
predicts the tuning gain, its linearity and the supply sensitivity.
"""
from __future__ import annotations

from dataclasses import replace
from functools import cache

import pytest

from circuitgenome.sizer import UnsupportedTechError, load_tech
from circuitgenome.sizer.vco import VCO_METRICS, VcoSpec, load_vco_spec, size_vco
from circuitgenome.sizer.vco.ring import (
    SUPPLY_STEP,
    TUNING_POINTS,
    RingState,
    frequency,
    power,
    supply_sensitivity,
    tuning_gain,
    tuning_grid,
)
from circuitgenome.sizer.vco.sizer import F_MARGIN, INVERTER_RATIO, _Sizer, size_at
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
NMOS_ONLY = ("ring_vco_3", "starved_inverter_nmos")
#: The ring that swings rail to rail at both ends of the benchmark's range.
BOTH_5 = ("ring_vco_5", "starved_inverter")


# --- the spec ----------------------------------------------------------------

@pytest.mark.parametrize("change, message", [
    ({"vctrl_min": 3.0}, "0 < vctrl_min < vctrl_max <= vdd"),
    ({"vctrl_max": 3.5}, "0 < vctrl_min < vctrl_max <= vdd"),
    ({"cl": 0.0}, "positive load"),
    ({"f_low_max_hz": 400e6}, "below f_high_min_hz"),
    ({"kvco_linearity_min": 1.2}, "must be above 0 and at most 1"),
])
def test_an_unworkable_operating_point_is_refused(change, message):
    with pytest.raises(ValueError, match=message):
        replace(SPEC, **change)


def test_the_spec_loads_from_yaml(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("vdd: 3.3\nvctrl_min: 1.0\nvctrl_max: 3.0\ncl: 1.0e-14\n"
                    "f_high_min_hz: 3.0e8\nf_low_max_hz: 5.0e7\npower_max_w: 1.0e-3\n")
    assert load_vco_spec(path) == SPEC
    path.write_text(path.read_text() + "delay_max_s: 1.0e-9\n")
    with pytest.raises(ValueError, match="Not VCO spec fields: delay_max_s"):
        load_vco_spec(path)


def test_the_metrics_bound_the_tuning_range_the_power_and_the_tuning_curve():
    assert [(m.key, m.spec_field, m.is_min) for m in VCO_METRICS] == [
        ("f_low_hz", "f_low_max_hz", False), ("f_high_hz", "f_high_min_hz", True),
        ("power_w", "power_max_w", False),
        ("kvco_hz_per_v", "kvco_max_hz_per_v", False),
        ("kvco_linearity", "kvco_linearity_min", True),
        ("supply_pushing_hz_per_v", "supply_pushing_max_hz_per_v", False)]
    assert {m.spec_field for m in VCO_METRICS} <= set(VcoSpec.__dataclass_fields__)


# --- sizing ------------------------------------------------------------------

def test_it_needs_both_tables():
    with pytest.raises(UnsupportedTechError, match="I–V table"):
        size_vco(_vco(*BOTH), load_tech("sky130"), SPEC)


def test_every_vco_reaches_its_target_and_stays_under_its_ceiling():
    for circuit in _vcos():
        result = size_vco(circuit, _tech(), SPEC)
        m = result.metrics
        assert m["f_high_hz"] == pytest.approx(SPEC.f_high_min_hz * (1 + F_MARGIN), rel=1e-3)
        assert m["f_low_hz"] <= SPEC.f_low_max_hz, circuit.name
        assert set(result.margins) == {"f_low_hz", "f_high_hz", "power_w"}


def test_a_slow_target_widens_the_inverters_behind_the_narrowest_starving_device():
    """At 330 MHz a minimum-width starving device passes more current than
    minimum-size inverters need; a fast target sizes the starving device up."""
    slow = size_vco(_vco(*BOTH), _tech(), SPEC).transistors
    assert slow["mn1_stage1"].w_um == _tech().width.min
    fast = size_vco(_vco(*BOTH), _tech(), replace(SPEC, f_high_min_hz=3e9,
                                                  f_low_max_hz=None)).transistors
    assert fast["mn1_stage1"].w_um > _tech().width.min


def test_a_low_ceiling_lengthens_the_starving_devices():
    tight = replace(SPEC, f_low_max_hz=25e6)
    result = size_vco(_vco(*BOTH), _tech(), tight)
    assert result.transistors["mn1_stage1"].l_um > _tech().length.min
    assert result.metrics["f_low_hz"] <= 25e6
    with pytest.raises(ValueError, match="No starving length keeps the frequency"):
        size_vco(_vco(*BOTH), _tech(), replace(SPEC, f_low_max_hz=1e6))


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
                      i_bias=10e-6)
    period = 70e-15 * 1.65 * (1 / 50e-6 + 1 / 100e-6)
    assert frequency(state, 3.3) == pytest.approx(1 / period)
    assert power(state, 3.3, 10e-15) == pytest.approx(
        3.3 ** 2 * 80e-15 / period + 3.3 * 10e-6)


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


@pytest.mark.parametrize("variants", [BOTH, NMOS_ONLY])
def test_the_predictions_read_the_frequency_model_along_the_grid(variants):
    circuit = _vco(*variants)
    result = size_vco(circuit, _tech(), SPEC)
    sizer = _Sizer(circuit, _tech(), SPEC)
    transistors, high, low = sizer.size_states(result.transistors["mn1_stage1"].l_um)

    def f(vctrl, vdd=SPEC.vdd):
        return frequency(sizer._state(transistors, high.node_caps, vctrl, vdd), vdd)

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
            round(m["supply_pushing_hz_per_v"] / 1e6)) == (244, 0.80, 138)
    assert round((m["f_high_hz"] - m["f_low_hz"]) / 2.0 / 1e6) == 233   # the average slope
    assert round(m["f_high_hz"] / SPEC.vdd / 1e6) == 155               # f/vdd


def test_docs_vco_sizing_worked_example():
    """Every number ``docs/theory/vco_sizing.rst`` quotes."""
    circuit = _vco(*BOTH)
    l_min = _tech().length.min
    sizer = _Sizer(circuit, _tech(), SPEC)
    assert round(_tech().width.min * sizer._on("nmos", l_min, 3.0) * 1e6, 1) == 92.5
    transistors, high, low = size_at(circuit, _tech(), SPEC, l_min)
    assert round(SPEC.f_high_min_hz * (1 + F_MARGIN) / 1e6) == 510
    assert (transistors["mn1_stage1"].w_um, round(transistors["mn2_stage1"].w_um + 1e-9, 2),
            round(transistors["mp2_stage1"].w_um + 1e-9, 2)) == (0.22, 4.76, 10.49)
    assert [round(c * 1e15) for c in high.node_caps] == [19, 18, 18]
    assert round(sum(high.node_caps) * 1e15, 1) == 54.9
    assert round(low.i_fall * 1e6, 1) == 8.1
    m = size_vco(circuit, _tech(), SPEC).metrics
    assert (round(m["f_high_hz"] / 1e6), round(m["f_low_hz"] / 1e6, 1),
            round(m["power_w"] * 1e6)) == (510, 44.6, 666)
    switching = frequency(high, 3.3) * 3.3 ** 2 * (sum(high.node_caps) + SPEC.cl)
    assert (round(switching * 1e6), round(3.3 * high.i_bias * 1e6)) == (361, 305)
