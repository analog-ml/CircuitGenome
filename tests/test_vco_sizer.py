"""The VCO sizer (``sizer/vco/``, issue #420).

``size_vco`` sizes a current-starved ring to reach a frequency at
``vctrl_max``, reads the frequency at ``vctrl_min`` from the same devices, and
lengthens the starving devices until that stays under its ceiling.
"""
from __future__ import annotations

from dataclasses import replace
from functools import cache

import pytest

from circuitgenome.sizer import UnsupportedTechError, load_tech
from circuitgenome.sizer.vco import VCO_METRICS, VcoSpec, load_vco_spec, size_vco
from circuitgenome.sizer.vco.ring import RingState, frequency, power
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


def test_the_metrics_bound_the_tuning_range_and_the_power():
    assert [(m.key, m.spec_field, m.is_min) for m in VCO_METRICS] == [
        ("f_low_hz", "f_low_max_hz", False), ("f_high_hz", "f_high_min_hz", True),
        ("power_w", "power_max_w", False)]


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
