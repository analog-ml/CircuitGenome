"""The bandgap sizer (issue #500):
:func:`~circuitgenome.sizer.bandgap.sizer.size_bandgap`, its spec, the PNP
core's resistors, the op-amp spec it derives and the loop's readings."""
from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.bandgap import (
    BANDGAP_METRICS,
    BandgapSpec,
    load_bandgap_spec,
    size_bandgap,
)
from circuitgenome.sizer.bandgap.core import (
    ROOM_C,
    TEMP_STEP_C,
    branch_current,
    core_resistor,
    delta_veb,
    drift_ppm_per_c,
    output_resistor,
    reference,
)
from circuitgenome.sizer.bandgap.loop import pnp_resistance
from circuitgenome.sizer.bandgap.sizer import (
    GROUP_PNP_REF,
    OUTPUT_OFFSET_V,
    R1_REF,
    R2_REF,
    SOURCE_REFS,
    opamp_spec,
    size_core,
    size_sources,
    spec_temperatures,
)
from circuitgenome.sizer.devices.bjt_table import load_bjt_table
from circuitgenome.sizer.devices.gmid_lut import GmIdLut
from circuitgenome.sizer.devices.gmid_model import GmIdModel
from circuitgenome.sizer.models import UnsupportedTechError
from circuitgenome.sizer.opamp.gmid.intent import intent_for_tech
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import PRECISE_OPTIONS, run
from circuitgenome.sizer.spice.rig import iref_sink, supply_and_bias
from circuitgenome.synthesizer import to_flat_spice
from tests.test_bandgap_synthesizer import (
    NMOS_MIRROR,
    NMOS_TELESCOPIC,
    PMOS_FOLDED,
    _circuit,
    ngspice,
)

TECH = load_tech("gf180mcu")
TABLE = load_bjt_table(str(TECH.bjt_table))
MODEL = GmIdModel(TECH, GmIdLut(TECH.gmid_lut), intent_for_tech(TECH.name).role_policy())

#: A 3.3 V reference at 10 µA a branch, every metric bounded.
SPEC = BandgapSpec(vdd=3.3, ibias=10e-6, cl=1e-12, vref_error_max_v=0.02,
                   temp_drift_max_ppm_per_c=50.0, line_reg_max_v_per_v=0.005,
                   psrr_min_db=40.0, supply_current_max_a=200e-6,
                   phase_margin_min_deg=45.0)
#: Thermal voltage at 27 °C in V.
VT_ROOM = 8.617333e-5 * (ROOM_C + 273.15)


# --- the spec ----------------------------------------------------------------

def test_the_supply_range_defaults_to_a_tenth_either_side():
    assert (SPEC.supply_low, SPEC.supply_high) == pytest.approx((2.97, 3.63))
    ranged = replace(SPEC, vdd_min=3.0, vdd_max=3.6)
    assert (ranged.supply_low, ranged.supply_high) == (3.0, 3.6)
    assert (SPEC.vref, SPEC.pnp_ratio, SPEC.temp_min_c, SPEC.temp_max_c) == \
        (1.2, 8, -40.0, 125.0)


@pytest.mark.parametrize("change, message", [
    ({"pnp_ratio": 1}, "PNP group of at least 2"),
    ({"temp_min_c": 125.0}, "temp_max_c must be at least that far above temp_min_c"),
    ({"temp_min_c": 25.0, "temp_max_c": 28.0}, "drift is read every 5 °C"),
    ({"vdd_min": 3.4}, "vdd_min <= vdd <= vdd_max"),
    ({"vdd_min": 3.3, "vdd_max": 3.3}, "over a range"),
])
def test_a_spec_with_an_empty_range_is_refused(change, message):
    with pytest.raises(ValueError, match=message):
        replace(SPEC, **change)


@pytest.mark.parametrize("bound, unit", [("vref_error_max_v", "V"),
                                         ("line_reg_max_v_per_v", "V/V")])
def test_a_bound_the_op_amp_gain_is_sized_from_must_be_positive(bound, unit):
    """The op-amp's gain is one over each of these bounds, so a bound of zero
    is refused by name where the spec is made, not as a division by zero in
    the sizer."""
    for value in (0.0, -1e-3):
        with pytest.raises(ValueError, match=f"{bound} = {value} {unit} must be positive"):
            replace(SPEC, **{bound: value})


def test_a_spec_loads_from_yaml_and_refuses_another_types_fields(tmp_path):
    path = tmp_path / "bandgap.yaml"
    path.write_text("vdd: 3.3\nibias: 1.0e-5\ncl: 1.0e-12\ntemp_drift_max_ppm_per_c: 50\n",
                    encoding="utf-8")
    spec = load_bandgap_spec(path)
    assert (spec.vdd, spec.ibias, spec.temp_drift_max_ppm_per_c) == (3.3, 1e-5, 50)
    path.write_text("vdd: 3.3\nibias: 1.0e-5\ncl: 1.0e-12\ngbw_min_hz: 1.0e6\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Not bandgap spec fields: gbw_min_hz"):
        load_bandgap_spec(path)


def test_every_metric_reads_a_spec_field():
    assert [m.key for m in BANDGAP_METRICS] == [
        "vref_error_v", "temp_drift_ppm_per_c", "line_reg_v_per_v", "psrr_db",
        "supply_current_a", "phase_margin_deg"]
    for metric in BANDGAP_METRICS:
        assert getattr(SPEC, metric.spec_field) is not None


# --- the core ----------------------------------------------------------------

@pytest.mark.parametrize("ratio", [4, 8, 16])
def test_one_pnp_sits_a_thermal_voltage_per_factor_e_above_the_group(ratio):
    """Within a few percent of ``(kT/q)·ln(ratio)``: the PNP is close to an
    ideal diode."""
    assert delta_veb(TABLE, 10e-6, ROOM_C, ratio) == \
        pytest.approx(VT_ROOM * math.log(ratio), rel=0.05)


def test_the_core_resistor_sets_the_branch_current_at_room_temperature():
    r1 = core_resistor(TABLE, 10e-6, 8)
    assert branch_current(TABLE, r1, 8, ROOM_C) == pytest.approx(10e-6, rel=1e-6)
    assert branch_current(TABLE, r1, 8, 125.0) > branch_current(TABLE, r1, 8, -40.0) * 1.5


def test_the_output_is_flattest_at_the_chosen_output_resistor():
    temps = spec_temperatures(SPEC)
    r1 = core_resistor(TABLE, SPEC.ibias, SPEC.pnp_ratio)
    r2 = output_resistor(TABLE, r1, SPEC.pnp_ratio, temps)

    def drift(r2_ohm):
        return drift_ppm_per_c(temps, reference(TABLE, r1, r2_ohm, SPEC.pnp_ratio, temps))

    assert drift(r2) < 15.0
    for other in (0.99 * r2, 1.01 * r2):
        assert drift(other) > 1.5 * drift(r2)


def test_the_flattest_output_lands_near_the_bandgap_voltage():
    resistors = size_core(TABLE, SPEC)
    room = reference(TABLE, resistors[R1_REF], resistors[R2_REF], SPEC.pnp_ratio,
                     np.array([ROOM_C]))[0]
    assert room == pytest.approx(1.21, abs=0.01)


def test_drift_is_the_total_movement_over_the_mean_and_the_range():
    """1.2 V moving 1.2 mV in all over 100 °C: 1000 ppm over 100 °C."""
    temps = np.array([0.0, 50.0, 100.0])
    assert drift_ppm_per_c(temps, np.array([1.1994, 1.2006, 1.2])) == pytest.approx(10.0)


def test_a_pnps_small_signal_resistance_is_a_thermal_voltage_over_its_current():
    """Whatever the count: the group shares the current, and each device's
    resistance rises as its share falls."""
    for count in (1, 8):
        assert pnp_resistance(TABLE, 10e-6, ROOM_C, count) == \
            pytest.approx(VT_ROOM / 10e-6, rel=0.05)


# --- the current sources and the op-amp's spec -------------------------------

def test_the_three_sources_are_equal_and_carry_the_bias_current():
    sources = size_sources(MODEL, SPEC)
    assert set(sources) == set(SOURCE_REFS)
    assert len({(s.w_um, s.l_um, s.ids_a, s.vgs_v) for s in sources.values()}) == 1
    assert sources[SOURCE_REFS[0]].ids_a == SPEC.ibias


def test_the_op_amp_rests_between_the_pnp_and_the_sources_gate():
    sources, resistors = size_sources(MODEL, SPEC), size_core(TABLE, SPEC)
    source = sources[SOURCE_REFS[0]]
    v_pnp = TABLE.veb(SPEC.ibias, ROOM_C)
    derived = opamp_spec(MODEL, sources, resistors, v_pnp, SPEC)
    assert (derived.vdd, derived.ibias, derived.vcm_v) == (SPEC.vdd, SPEC.ibias, v_pnp)
    assert derived.vout_level_v == pytest.approx(SPEC.vdd - abs(source.vgs_v))
    assert derived.cl == pytest.approx(
        3 * sum(MODEL.gate_caps("pmos", source.w_um, source.l_um, source.ids_a)))


def test_the_op_amps_gain_follows_from_the_two_bounds_that_need_it():
    sources, resistors = size_sources(MODEL, SPEC), size_core(TABLE, SPEC)
    ratio = resistors[R2_REF] / resistors[R1_REF]

    def gain_db(**bounds):
        spec = replace(SPEC, **{"vref_error_max_v": None, "line_reg_max_v_per_v": None,
                                **bounds})
        return opamp_spec(MODEL, sources, resistors, 0.7, spec).gain_min_db

    assert gain_db() is None
    assert gain_db(vref_error_max_v=0.02) == pytest.approx(
        20 * math.log10(ratio * OUTPUT_OFFSET_V / 0.02))
    assert gain_db(line_reg_max_v_per_v=0.005) == pytest.approx(
        20 * math.log10(ratio / 0.005))
    assert gain_db(vref_error_max_v=0.02, line_reg_max_v_per_v=0.005) == \
        gain_db(line_reg_max_v_per_v=0.005)           # the larger of the two


# --- the sizing --------------------------------------------------------------

def test_a_sizing_has_every_device_and_every_metric():
    circuit = _circuit(NMOS_TELESCOPIC)
    result = size_bandgap(circuit, TECH, SPEC)
    mosfets = {ref for ref, d in circuit.devices if d.type in ("nmos", "pmos")}
    assert set(result.transistors) == mosfets
    assert {R1_REF, R2_REF} <= set(result.resistors)
    assert result.bjt_counts == {GROUP_PNP_REF: SPEC.pnp_ratio}
    assert set(result.metrics) == {m.key for m in BANDGAP_METRICS}
    assert set(result.margins) == set(result.metrics)
    assert result.ibias_a is None


def test_the_predicted_metrics_of_a_cascode_bandgap():
    """The output and the drift are the PNP's alone; the line regulation and
    the PSRR are one reading in two units; the supply current is the three
    branches and the op-amp; the loop is stable."""
    metrics = size_bandgap(_circuit(NMOS_TELESCOPIC), TECH, SPEC).metrics
    assert metrics["vref_error_v"] == pytest.approx(0.0104, abs=0.001)
    assert metrics["temp_drift_ppm_per_c"] == pytest.approx(8.7, abs=1.0)
    assert metrics["line_reg_v_per_v"] < 0.002
    assert metrics["psrr_db"] == pytest.approx(-20 * math.log10(metrics["line_reg_v_per_v"]))
    assert 3 * SPEC.ibias < metrics["supply_current_a"] < 200e-6
    assert 30.0 < metrics["phase_margin_deg"] < 90.0


def test_a_bounded_metric_has_a_margin_and_an_unbounded_one_has_none():
    spec = replace(SPEC, psrr_min_db=None, temp_drift_max_ppm_per_c=5.0)
    result = size_bandgap(_circuit(NMOS_TELESCOPIC), TECH, spec)
    assert "psrr_db" not in result.margins
    assert result.margins["temp_drift_ppm_per_c"] < 0 < result.margins["phase_margin_deg"]


def test_the_shortest_temperature_range_has_a_drift():
    """One step of the sweep, two temperatures: the drift is a number, and
    ``r2`` is still the one that flattens the output between them."""
    short = replace(SPEC, temp_min_c=25.0, temp_max_c=30.0)
    assert list(spec_temperatures(short)) == [25.0, 30.0]
    result = size_bandgap(_circuit(NMOS_TELESCOPIC), TECH, short)
    assert 0.0 <= result.metrics["temp_drift_ppm_per_c"] < 1.0
    assert result.resistors[R2_REF] == pytest.approx(size_core(TABLE, SPEC)[R2_REF], rel=0.01)


@pytest.mark.parametrize("change, outside", [
    ({"ibias": 50e-9}, "6.25e-09 A a device at 27 °C"),      # a group of eight shares 50 nA
    ({"ibias": 100e-9}, "A a device at -40 °C"),             # in at 27 °C, under 10 nA cold
    ({"ibias": 2e-3}, "0.002 A a device at 27 °C"),
    ({"temp_min_c": -60.0}, "A a device at -60 °C"),
    ({"temp_max_c": 155.0}, "A a device at 155 °C")])
def test_a_spec_the_pnp_table_does_not_cover_is_refused(change, outside):
    """The table spans 10 nA to 1 mA a device and −55 to 150 °C.  Outside it
    the resistors would come from readings held at its edge."""
    with pytest.raises(ValueError, match=f"The PNP table covers .*; .*{outside} is outside"):
        size_bandgap(_circuit(NMOS_TELESCOPIC), TECH, replace(SPEC, **change))


def test_a_large_pnp_group_is_not_refused_for_where_the_search_starts():
    """The branch current's search starts mid-table, at 3.2 µA, where each
    of 400 PNPs would carry 7.9 nA, off the table.  At 100 µA they carry
    250 nA, and that is what counts."""
    r1 = core_resistor(TABLE, 100e-6, 400)
    assert branch_current(TABLE, r1, 400, ROOM_C) == pytest.approx(100e-6, rel=1e-6)
    assert branch_current(TABLE, r1, 400, -40.0) < 100e-6 < branch_current(TABLE, r1, 400, 125.0)


@pytest.mark.parametrize("name", ["sky130", "generic"])
def test_a_technology_without_a_pnp_table_is_refused(name):
    with pytest.raises(UnsupportedTechError, match="gm/Id table and a PNP table"):
        size_bandgap(_circuit(NMOS_TELESCOPIC), load_tech(name), SPEC)


# --- the numbers docs/theory/bandgap_sizing.rst quotes -------------------------

def test_docs_bandgap_sizing_the_two_voltages():
    """One PNP at 10 µA falls from 0.809 V to 0.507 V between −40 and
    125 °C, 302 mV; its lead over a group of eight rises from 42 mV through
    54 mV to 72 mV."""
    cold, hot = TABLE.veb(10e-6, -40.0), TABLE.veb(10e-6, 125.0)
    assert (cold, hot, cold - hot) == pytest.approx((0.809, 0.507, 0.302), abs=5e-4)
    leads = [delta_veb(TABLE, 10e-6, t, 8) for t in (-40.0, ROOM_C, 125.0)]
    assert leads == pytest.approx([0.042, 0.054, 0.072], abs=5e-4)
    assert leads[2] - leads[0] == pytest.approx(0.030, abs=5e-4)


def test_docs_bandgap_sizing_what_the_table_covers():
    """10 nA to 1 mA a PNP and −55 to 150 °C, in steps of the 5 °C a drift
    is read at.  A group of eight shares 50 nA at 6.25 nA each; at 100 nA
    it is 12.5 nA each at 27 °C, and under the table's 10 nA at −40 °C."""
    assert (TABLE.i_axis[0], TABLE.i_axis[-1]) == pytest.approx((10e-9, 1e-3))
    assert (TABLE.temp_axis[0], TABLE.temp_axis[-1]) == (-55.0, 150.0)
    assert set(np.diff(TABLE.temp_axis)) == {TEMP_STEP_C} == {5.0}
    assert (50e-9 / 8, 100e-9 / 8) == (6.25e-9, 12.5e-9)
    r1 = core_resistor(TABLE, 100e-9, 8)
    assert branch_current(TABLE, r1, 8, ROOM_C) == pytest.approx(100e-9, rel=1e-6)
    with pytest.raises(ValueError, match="e-09 A a device at -40 °C is outside it"):
        branch_current(TABLE, r1, 8, -40.0)


def test_docs_bandgap_sizing_core_example():
    """10 µA and a group of eight: 53.96 mV across 5.40 kΩ, a current from
    7.8 to 13.3 µA, 52.1 kΩ (9.66 times), and the table's three rows."""
    resistors = size_core(TABLE, SPEC)
    r1, r2 = resistors[R1_REF], resistors[R2_REF]
    assert delta_veb(TABLE, 10e-6, ROOM_C, 8) == pytest.approx(53.96e-3, abs=0.01e-3)
    assert (r1, r2, r2 / r1) == pytest.approx((5.40e3, 52.1e3, 9.66), rel=1e-3)
    rows = {-40.0: (7.8e-6, 0.804, 0.405, 1.2087), ROOM_C: (10e-6, 0.689, 0.521, 1.2104),
            125.0: (13.3e-6, 0.517, 0.692, 1.2087)}
    for temp, (current, veb, drop, out) in rows.items():
        i = branch_current(TABLE, r1, 8, temp)
        assert i == pytest.approx(current, rel=0.01)
        assert (TABLE.veb(i, temp), i * r2) == pytest.approx((veb, drop), abs=6e-4)
        assert TABLE.veb(i, temp) + i * r2 == pytest.approx(out, abs=6e-5)


def test_docs_bandgap_sizing_the_output_bows_and_the_choice_is_sharp():
    """Highest near 35 °C, 1.7 mV of movement, 8.7 ppm/°C, 10.4 mV from
    1.2 V; 5 % off in ``r2`` gives over 70 ppm/°C and 1.184 V or 1.236 V."""
    temps = spec_temperatures(SPEC)
    resistors = size_core(TABLE, SPEC)
    r1, r2 = resistors[R1_REF], resistors[R2_REF]
    out = reference(TABLE, r1, r2, 8, temps)
    assert temps[np.argmax(out)] == 35.0
    assert np.ptp(out) == pytest.approx(1.7e-3, abs=0.05e-3)
    assert drift_ppm_per_c(temps, out) == pytest.approx(8.7, abs=0.05)
    room = reference(TABLE, r1, r2, 8, np.array([ROOM_C]))[0]
    assert abs(room - SPEC.vref) == pytest.approx(10.4e-3, abs=0.05e-3)
    for scale, level in ((0.95, 1.184), (1.05, 1.236)):
        assert drift_ppm_per_c(temps, reference(TABLE, r1, scale * r2, 8, temps)) > 70.0
        assert reference(TABLE, r1, scale * r2, 8, np.array([ROOM_C]))[0] == \
            pytest.approx(level, abs=5e-4)


def test_docs_bandgap_sizing_sources_gains_and_pnp_resistance():
    """The gate rests 0.94 V below 3.3 V, at 2.36 V; a 20 mV error bound
    asks for 47.7 dB and a 5 mV/V line bound for 65.7 dB; a PNP at 10 µA
    shows 2.6 kΩ."""
    sources, resistors = size_sources(MODEL, SPEC), size_core(TABLE, SPEC)
    drop = abs(sources[SOURCE_REFS[0]].vgs_v)
    assert (drop, SPEC.vdd - drop) == pytest.approx((0.94, 2.36), abs=5e-3)
    v_pnp = TABLE.veb(SPEC.ibias, ROOM_C)
    assert v_pnp == pytest.approx(0.69, abs=5e-3)
    error_only = replace(SPEC, line_reg_max_v_per_v=None)
    assert opamp_spec(MODEL, sources, resistors, v_pnp, error_only).gain_min_db == \
        pytest.approx(47.7, abs=0.05)
    assert opamp_spec(MODEL, sources, resistors, v_pnp, SPEC).gain_min_db == \
        pytest.approx(65.7, abs=0.05)
    assert pnp_resistance(TABLE, 10e-6, ROOM_C) == pytest.approx(2.6e3, rel=0.01)


# --- against ngspice ---------------------------------------------------------

def _measured(circuit, result) -> tuple[float, float, float]:
    """A sized bandgap's output, supply current and line regulation in ngspice.

    :param circuit: the bandgap circuit.
    :param result: its sizing.
    :returns: ``(vref in V at vdd, supply current in A at vdd, |Δvref/Δvdd|
        between the spec's lowest and highest supply)``.
    """
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    body = inject_sizes(body, result)
    low, high = SPEC.supply_low, SPEC.supply_high
    deck = (dut(TECH, name, body).replace("__PORTS__", " ".join(ports)) + PRECISE_OPTIONS
            + supply_and_bias(SPEC.vdd, SPEC.ibias, sink=iref_sink(body))
            + f"Xdut ibias vref vdd 0 {name}\n"
            + f".control\ndc Vsup {low} {high + 1e-6} {(high - low) / 2}\n"
            + "wrdata __OUT__ v(vref) i(Vsup)\n.endc\n.end\n")
    table = run(deck)
    vref, current = table[:, 1], -table[:, 3]
    return float(vref[1]), float(current[1]), abs(float(vref[2] - vref[0])) / (high - low)


@ngspice
@pytest.mark.parametrize("names", [NMOS_TELESCOPIC, NMOS_MIRROR, PMOS_FOLDED])
def test_a_sized_bandgap_measures_close_to_its_prediction(names):
    """The output within 5 mV, the supply current within 5 %, and the line
    regulation within a factor of two and inside its bound."""
    circuit = _circuit(names)
    result = size_bandgap(circuit, TECH, SPEC)
    vref, current, line = _measured(circuit, result)
    predicted = result.metrics
    assert abs(vref - SPEC.vref) == pytest.approx(predicted["vref_error_v"], abs=5e-3)
    assert current == pytest.approx(predicted["supply_current_a"], rel=0.05)
    assert 0.5 < line / predicted["line_reg_v_per_v"] < 2.0
    assert line < SPEC.line_reg_max_v_per_v
