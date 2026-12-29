"""The sample-and-hold sizer (issue #510):
:func:`~circuitgenome.sizer.sample_hold.sizer.size_sample_hold`, its spec,
the switch and capacitor choice, and the track phase it predicts."""
from __future__ import annotations

import math
from dataclasses import replace

import numpy as np
import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.models import UnsupportedTechError
from circuitgenome.sizer.sample_hold import (
    SAMPLE_HOLD_BEST_CRITERIA,
    SAMPLE_HOLD_METRICS,
    SampleHoldSpec,
    load_sample_hold_spec,
    simulate_sample_hold,
    size_sample_hold,
)
from circuitgenome.sizer.sample_hold.sizer import (
    FOLLOWER_PHASE_MARGIN_DEG,
    HOLD_FLOOR_F,
    HOLD_REF,
    SWITCH_SHARE,
    _Switch,
    follower_bandwidth_hz,
    opamp_spec,
    pedestal,
    size_switch_and_capacitor,
    switch_widths,
    worst_pedestal,
)
from circuitgenome.sizer.sample_hold.tracking import TrackingCircuit, step_times
from circuitgenome.sizer.spice.netlist import parse_subckt, unsized_mos_refs
from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.synthesizer import to_flat_spice
from tests.test_sample_hold_synthesizer import GATE, NMOS, PMOS, TWO_STAGE, _circuits, _devices

TECH = load_tech("gf180mcu")
#: A 0.7 V input range mid-supply, 1 µs to track and 1 µs to hold, 1 pF on
#: the output.
SPEC = SampleHoldSpec(vdd=3.3, ibias=20e-6, cl=1e-12, vin_min=1.3, vin_max=2.0,
                      t_track=1e-6, t_hold=1e-6, settle_tol=1e-3,
                      acquisition_time_max_s=300e-9, pedestal_max_v=5e-3,
                      tracking_error_max_v=5e-3, power_max_w=1e-3)
SWITCH = _Switch(TECH, SPEC)
#: Followers by load, with an NMOS input pair on a mirror tail.
MIRROR, FOLDED, TELESCOPIC, RESISTOR = (
    "active_load_pmos", "folded_cascode_load_nmos_input_single_output",
    "telescopic_cascode_load_wideswing_nmos", "resistor_load_vdd")


def _circuit(switch: str, load: str = FOLDED):
    """One sample-and-hold: an NMOS input pair on a mirror tail.

    :param switch: the sampling switch's variant.
    :param load: the follower's load variant.
    :returns: the circuit.
    """
    wanted = {"sampling_switch": switch, "load": load,
              "input_pair": "differential_pair_nmos",
              "tail_current": "current_mirror_tail_nmos"}
    return next(c for c in _circuits()
                if all(c.variant_map[slot].name == name for slot, name in wanted.items()))


def _two_stage(switch: str, load: str = MIRROR):
    """One sample-and-hold with a two-stage follower (#547): the same input
    pair and tail, a Miller capacitor and a PMOS common-source second stage.

    :param switch: the sampling switch's variant.
    :param load: the follower's first-stage load variant.
    :returns: the circuit.
    """
    wanted = {"sampling_switch": switch, "load": load,
              "input_pair": "differential_pair_nmos",
              "tail_current": "current_mirror_tail_nmos",
              "compensation": "miller_cap", "second_stage": "common_source_pmos"}
    return next(c for c in _circuits(TWO_STAGE)
                if all(c.variant_map[slot].name == name for slot, name in wanted.items()))


def _switch_devices(switch: str) -> list:
    """The transistors of one sampling switch."""
    return list(_devices(_circuit(switch), "sampling_switch").values())


@pytest.fixture(scope="module")
def sized():
    """One circuit per switch and per load, sized to :data:`SPEC`."""
    wanted = [(NMOS, FOLDED), (PMOS, FOLDED), (GATE, FOLDED), (GATE, MIRROR),
              (GATE, TELESCOPIC), (GATE, RESISTOR)]
    return {key: size_sample_hold(_circuit(*key), TECH, SPEC) for key in wanted}


@pytest.fixture(scope="module")
def sized_two_stage():
    """One two-stage follower per first-stage load, behind a transmission
    gate, sized to :data:`SPEC`."""
    return {load: size_sample_hold(_two_stage(GATE, load), TECH, SPEC)
            for load in (FOLDED, MIRROR, TELESCOPIC, RESISTOR)}


# --- the spec ----------------------------------------------------------------

def test_a_spec_loads_from_yaml_and_refuses_other_types_fields(tmp_path):
    path = tmp_path / "spec.yaml"
    text = ("vdd: 3.3\nibias: 2.0e-5\ncl: 1.0e-12\nvin_min: 1.3\nvin_max: 2.0\n"
            "t_track: 1.0e-6\nt_hold: 1.0e-6\nsettle_tol: 1.0e-3\n")
    path.write_text(text + "pedestal_max_v: 5.0e-3\n", encoding="utf-8")
    spec = load_sample_hold_spec(path)
    assert (spec.vin_mid, spec.levels, spec.pedestal_max_v) == (1.65, (1.3, 1.65, 2.0), 5e-3)
    assert spec.acquisition_time_max_s is None
    path.write_text(text + "gbw_min_hz: 1.0e7\n", encoding="utf-8")
    with pytest.raises(ValueError, match="gbw_min_hz"):
        load_sample_hold_spec(path)


@pytest.mark.parametrize("change", [{"vin_min": 2.1}, {"vin_max": 3.3}, {"vin_min": 0.0},
                                    {"cl": 0.0}, {"settle_tol": -1e-3},
                                    {"acquisition_time_max_s": 2e-6}])
def test_a_spec_needs_a_range_inside_the_rails_and_a_bound_the_track_phase_fits(change):
    with pytest.raises(ValueError):
        replace(SPEC, **change)


def test_a_pedestal_bound_must_be_positive():
    """The hold capacitor is sized as one over the pedestal bound, so a bound
    of zero is refused by name where the spec is made, not as a division by
    zero in the sizer."""
    for value in (0.0, -1e-3):
        with pytest.raises(ValueError, match=f"pedestal_max_v = {value} V must be positive"):
            replace(SPEC, pedestal_max_v=value)


def test_every_metric_is_a_ceiling_on_a_spec_field():
    fields = SampleHoldSpec.__dataclass_fields__
    assert [m.key for m in SAMPLE_HOLD_METRICS] == [
        "acquisition_time_s", "pedestal_v", "tracking_error_v", "power_w"]
    assert all(m.spec_field in fields and not m.is_min for m in SAMPLE_HOLD_METRICS)
    keys = {m.key for m in SAMPLE_HOLD_METRICS}
    assert all(key is None or key in keys for key, _ in SAMPLE_HOLD_BEST_CRITERIA.values())


def test_the_follower_is_sized_to_rest_mid_range_on_the_specs_load():
    opamp = opamp_spec(SPEC)
    assert (opamp.vcm_v, opamp.vout_level_v, opamp.cl, opamp.ibias) == \
        (SPEC.vin_mid, SPEC.vin_mid, SPEC.cl, SPEC.ibias)
    assert opamp.gain_min_db is None and opamp.gbw_min_hz is None


def test_docs_sample_hold_sizing_follower_bandwidth():
    """The page's worked number: 0.75 of the 300 ns bound is 225 ns, a
    0.7 V step settles to 1 mV in ln(700) = 6.55 time constants, so the time
    constant is 34 ns and the bandwidth 4.6 MHz."""
    assert math.log(700) == pytest.approx(6.55, abs=0.01)
    assert 1.0 / (2 * math.pi * follower_bandwidth_hz(SPEC)) == pytest.approx(34.3e-9, rel=0.01)
    assert follower_bandwidth_hz(SPEC) == pytest.approx(4.63e6, rel=0.01)
    unbounded = replace(SPEC, acquisition_time_max_s=None)
    assert follower_bandwidth_hz(unbounded) == pytest.approx(
        follower_bandwidth_hz(SPEC) * 300e-9 / SPEC.t_track)


def test_a_two_stage_follower_is_asked_for_a_bandwidth_and_a_phase_margin():
    """Its compensation is planned for them; everything else is the
    one-stage follower's spec."""
    opamp = opamp_spec(SPEC, two_stage=True)
    assert opamp.gbw_min_hz == follower_bandwidth_hz(SPEC)
    assert opamp.phase_margin_min_deg == FOLLOWER_PHASE_MARGIN_DEG == 60.0
    assert replace(opamp, gbw_min_hz=None, phase_margin_min_deg=None) == opamp_spec(SPEC)


# --- the switch --------------------------------------------------------------

def test_a_switch_device_conducts_worse_toward_the_rail_its_gate_swings_to():
    """An NMOS's gate is at the supply, so a high signal leaves it little
    drive; a PMOS's is at ground, so a low signal does."""
    nmos = [SWITCH.conductance_per_um("nmos", v) for v in SPEC.levels]
    pmos = [SWITCH.conductance_per_um("pmos", v) for v in SPEC.levels]
    assert nmos[0] > nmos[1] > nmos[2] > 0
    assert 0 < pmos[0] < pmos[1] < pmos[2]
    assert SWITCH.conductance_per_um("nmos", 3.0) == 0.0
    assert SWITCH.overdrive("nmos", 3.0)[1] == 0.0


def test_the_body_effect_raises_a_switch_devices_threshold_with_the_signal():
    low, _ = SWITCH.overdrive("nmos", 0.5)
    high, _ = SWITCH.overdrive("nmos", 2.0)
    assert SWITCH.iv.vth("nmos", SWITCH.l_um) < low < high


def test_an_nmos_takes_charge_from_the_hold_node_and_a_pmos_adds_it():
    for vin in SPEC.levels:
        assert SWITCH.charge_per_um("nmos", vin) < 0 < SWITCH.charge_per_um("pmos", vin)
    # a device that conducts harder holds more charge in its channel
    assert abs(SWITCH.charge_per_um("nmos", SPEC.vin_min)) > \
        abs(SWITCH.charge_per_um("nmos", SPEC.vin_max))


def test_the_switch_is_as_wide_as_its_share_of_the_acquisition_asks():
    """At the input where it conducts worst, the switch and the capacitor
    settle a full-range step to the tolerance in the switch's share."""
    devices = _switch_devices(PMOS)
    widths = switch_widths(SWITCH, devices, HOLD_FLOOR_F)
    worst = min(SWITCH.conductance_per_um("pmos", v) for v in SPEC.levels)
    time_constants = np.log((SPEC.vin_max - SPEC.vin_min) / SPEC.settle_tol)
    settles_in = HOLD_FLOOR_F / (widths["mp1_sampling_switch"] * worst) * time_constants
    assert settles_in == pytest.approx(SWITCH_SHARE * SPEC.acquisition_time_max_s, rel=0.01)
    doubled = switch_widths(SWITCH, devices, 2 * HOLD_FLOOR_F)
    assert doubled["mp1_sampling_switch"] == pytest.approx(
        2 * widths["mp1_sampling_switch"], abs=TECH.width.step)


def test_docs_sample_hold_sizing_switch_widths():
    """The page's figures at 0.5 pF: a 0.275 µm NMOS, a 3.385 µm PMOS, and a
    transmission gate at the narrowest device, 0.22 µm, with a wider PMOS."""
    widths = {switch: switch_widths(SWITCH, _switch_devices(switch), HOLD_FLOOR_F)
              for switch in (NMOS, PMOS, GATE)}
    assert widths[NMOS] == pytest.approx({"mn1_sampling_switch": 0.275})
    assert widths[PMOS] == pytest.approx({"mp1_sampling_switch": 3.385})
    assert widths[GATE]["mn1_sampling_switch"] == TECH.width.min == 0.22
    assert widths[GATE]["mp1_sampling_switch"] == pytest.approx(0.42, abs=0.005)
    # and the pedestal each leaves on that capacitor, in mV
    jumps = {switch: 1e3 * worst_pedestal(SWITCH, _switch_devices(switch), widths[switch],
                                          HOLD_FLOOR_F) for switch in (NMOS, PMOS, GATE)}
    assert jumps == pytest.approx({NMOS: 0.72, PMOS: 6.12, GATE: 0.30}, abs=0.01)


def test_a_transmission_gates_two_charges_partly_cancel():
    devices = _switch_devices(GATE)
    widths = switch_widths(SWITCH, devices, HOLD_FLOOR_F)
    both = pedestal(SWITCH, devices, widths, HOLD_FLOOR_F, SPEC.vin_mid)
    alone = [widths[d.ref] * SWITCH.charge_per_um(d.type, SPEC.vin_mid) / HOLD_FLOOR_F
             for d in devices]
    assert both == pytest.approx(sum(alone)) and abs(both) < max(abs(a) for a in alone)


def test_the_capacitor_stays_at_its_floor_when_the_pedestal_fits():
    widths, hold_f = size_switch_and_capacitor(SWITCH, _switch_devices(NMOS))
    assert hold_f == HOLD_FLOOR_F
    assert worst_pedestal(SWITCH, _switch_devices(NMOS), widths, hold_f) < SPEC.pedestal_max_v


def test_a_larger_capacitor_cannot_help_a_switch_that_scales_with_it():
    """The PMOS switch is as wide as the acquisition needs: doubling the
    capacitor doubles it, and the pedestal stays.  The capacitor is left at
    its floor and the pedestal over its bound."""
    devices = _switch_devices(PMOS)
    widths, hold_f = size_switch_and_capacitor(SWITCH, devices)
    assert hold_f == HOLD_FLOOR_F
    at_floor = worst_pedestal(SWITCH, devices, widths, hold_f)
    doubled = worst_pedestal(SWITCH, devices, switch_widths(SWITCH, devices, 2 * hold_f),
                             2 * hold_f)
    assert at_floor > SPEC.pedestal_max_v and doubled == pytest.approx(at_floor, rel=0.01)


def test_the_capacitor_is_raised_when_the_switch_is_already_at_its_narrowest():
    """With all of the track phase to settle in, an NMOS switch needs less
    than the narrowest device and is built at it.  A larger capacitor then
    does dilute its charge, and is chosen when the pedestal bound asks."""
    devices = _switch_devices(NMOS)
    relaxed = replace(SPEC, acquisition_time_max_s=None, pedestal_max_v=None)
    narrowest = {"mn1_sampling_switch": TECH.width.min}
    assert switch_widths(_Switch(TECH, relaxed), devices, HOLD_FLOOR_F) == narrowest
    at_floor = worst_pedestal(_Switch(TECH, relaxed), devices, narrowest, HOLD_FLOOR_F)
    tight = _Switch(TECH, replace(relaxed, pedestal_max_v=0.8 * at_floor))
    widths, hold_f = size_switch_and_capacitor(tight, devices)
    assert widths == narrowest
    assert hold_f == pytest.approx(HOLD_FLOOR_F / 0.8, rel=1e-6, abs=0.0)
    assert worst_pedestal(tight, devices, widths, hold_f) == pytest.approx(0.8 * at_floor)


# --- a sized circuit ---------------------------------------------------------

def test_every_device_is_sized_and_the_hold_capacitor_chosen(sized):
    for (switch, load), result in sized.items():
        _, _, body = parse_subckt(to_flat_spice(_circuit(switch, load)))
        assert unsized_mos_refs(body, result) == [], (switch, load)
        assert result.capacitors[HOLD_REF] == HOLD_FLOOR_F
        assert set(result.metrics) == {m.key for m in SAMPLE_HOLD_METRICS}
        assert result.solver_status == "GMID"


def test_the_margins_are_the_bounds_less_the_predictions(sized):
    result = sized[GATE, FOLDED]
    assert set(result.margins) == set(result.metrics)
    for metric in SAMPLE_HOLD_METRICS:
        assert result.margins[metric.key] == pytest.approx(
            getattr(SPEC, metric.spec_field) - result.metrics[metric.key])


def test_docs_sample_hold_sizing_followers_differ_by_their_load(sized):
    """The page's table: a folded cascode settles in about 80 ns and rests
    on its input; a mirror load rests 8 mV off; a telescopic load is slow, a
    few mV off; a resistor load is slow and 51 mV off."""
    by_load = {load: sized[GATE, load].metrics for load in (FOLDED, MIRROR, TELESCOPIC, RESISTOR)}
    acquisition = {load: m["acquisition_time_s"] * 1e9 for load, m in by_load.items()}
    error = {load: m["tracking_error_v"] * 1e3 for load, m in by_load.items()}
    assert acquisition[FOLDED] == pytest.approx(78, abs=3) and error[FOLDED] < 0.1
    assert acquisition[MIRROR] == pytest.approx(79, abs=3)
    assert error[MIRROR] == pytest.approx(8.0, abs=0.3)
    assert acquisition[TELESCOPIC] == pytest.approx(318, abs=10)
    assert error[TELESCOPIC] == pytest.approx(2.8, abs=0.3)
    assert acquisition[RESISTOR] == pytest.approx(314, abs=10)
    assert error[RESISTOR] == pytest.approx(51.4, abs=1.0)


def test_a_two_stage_follower_is_sized_with_its_compensation_capacitor(sized_two_stage):
    for load, result in sized_two_stage.items():
        _, _, body = parse_subckt(to_flat_spice(_two_stage(GATE, load)))
        assert unsized_mos_refs(body, result) == [], load
        assert set(result.capacitors) == {HOLD_REF, "c1_compensation"}
        assert set(result.metrics) == {m.key for m in SAMPLE_HOLD_METRICS}


def test_docs_sample_hold_sizing_two_stage_followers(sized, sized_two_stage):
    """The page's second table.  The second stage's gain brings a mirror
    load's 8 mV down to 0.1 mV and a telescopic load's 2.8 mV to under
    0.1 mV, and the telescopic follower settles in 90 ns, not 318 ns.  It
    costs 0.2 mW.  A resistor load is left 97 mV off: its fixed voltage drop
    does not match what the second stage's gate needs."""
    error = {load: r.metrics["tracking_error_v"] * 1e3 for load, r in sized_two_stage.items()}
    acquisition = {load: r.metrics["acquisition_time_s"] * 1e9
                   for load, r in sized_two_stage.items()}
    assert error[MIRROR] == pytest.approx(0.11, abs=0.03)
    assert error[TELESCOPIC] < 0.1 and error[FOLDED] < 0.1
    assert error[RESISTOR] == pytest.approx(97, abs=3)
    assert acquisition[MIRROR] == pytest.approx(86, abs=3)
    assert acquisition[TELESCOPIC] == pytest.approx(90, abs=3)
    assert acquisition[FOLDED] == pytest.approx(107, abs=4)
    assert acquisition[RESISTOR] == pytest.approx(70, abs=3)
    for load in (FOLDED, MIRROR, TELESCOPIC, RESISTOR):
        extra_w = sized_two_stage[load].metrics["power_w"] - sized[GATE, load].metrics["power_w"]
        assert extra_w == pytest.approx(0.2e-3, abs=0.01e-3)
    for load in (FOLDED, MIRROR, TELESCOPIC):
        assert min(sized_two_stage[load].margins.values()) >= 0.0
    # the resistor load's fixed drop against the second stage's gate voltage
    resistor = sized_two_stage[RESISTOR]
    drop = resistor.resistors["r2_load"] * SPEC.ibias / 2.0
    gate = abs(resistor.transistors["mp1_second_stage"].vgs_v)
    assert gate - drop == pytest.approx(0.2, abs=0.03)


def test_the_compensation_capacitor_is_in_the_followed_circuit(sized_two_stage):
    """Without it the two-stage follower's model rings on with nothing to
    damp it and never settles; with it, it settles in 86 ns."""
    result, circuit = sized_two_stage[MIRROR], _two_stage(GATE, MIRROR)
    compensation = {"c1_compensation": result.capacitors["c1_compensation"]}
    with_cap, without = (
        TrackingCircuit(circuit, result.transistors, result.resistors, caps,
                        result.capacitors[HOLD_REF], TECH, SPEC).acquisition_time()
        for caps in (compensation, {}))
    assert with_cap == pytest.approx(result.metrics["acquisition_time_s"])
    assert without is None or without > 1.5 * with_cap


def test_docs_sample_hold_sizing_time_steps_do_not_depend_on_the_track_phase():
    """They start at 0.1 ns, a tenth of the input's edge, and each is 0.25 %
    longer than the one before; a longer track phase only adds steps."""
    short, long = step_times(1e-6) * 1e9, step_times(50e-6) * 1e9       # in ns
    assert (short[0], short[1]) == (0.0, pytest.approx(0.1))
    assert (short[-1], long[-1]) == (pytest.approx(1e3), pytest.approx(50e3))
    steps = np.diff(short[:-1])
    assert steps[1:] / steps[:-1] == pytest.approx(1.0025)
    assert long[:len(short) - 1] == pytest.approx(short[:-1])
    assert (len(short), len(long)) == (1306, 2857)


@pytest.mark.parametrize("follower", ["one-stage", "two-stage"])
def test_the_acquisition_time_is_the_circuits_not_the_track_phases(
        follower, sized, sized_two_stage):
    """The same sized circuit settles in the same time whether its track
    phase lasts 1 µs or 50 µs.  Followed in a fixed number of steps over the
    phase, the one-stage follower read 79 ns and 132 ns."""
    circuit, result = ((_circuit(GATE, FOLDED), sized[GATE, FOLDED]) if follower == "one-stage"
                       else (_two_stage(GATE, MIRROR), sized_two_stage[MIRROR]))
    compensation = {ref: farads for ref, farads in result.capacitors.items() if ref != HOLD_REF}
    long_phase = TrackingCircuit(circuit, result.transistors, result.resistors, compensation,
                                 result.capacitors[HOLD_REF], TECH, replace(SPEC, t_track=50e-6))
    assert long_phase.acquisition_time() == pytest.approx(
        result.metrics["acquisition_time_s"], rel=1e-3)


def test_a_follower_still_moving_when_the_track_phase_ends_has_no_acquisition_time():
    result = size_sample_hold(_circuit(GATE, FOLDED), TECH,
                              replace(SPEC, t_track=50e-9, acquisition_time_max_s=None))
    assert result.metrics["acquisition_time_s"] is None
    assert "acquisition_time_s" not in result.margins


def test_a_technology_without_the_tables_is_refused():
    with pytest.raises(UnsupportedTechError, match="I–V table"):
        size_sample_hold(_circuit(GATE), replace(TECH, iv_table=None), SPEC)


def test_the_tracking_circuit_rests_on_its_input_and_draws_the_followers_current(sized):
    result = sized[GATE, FOLDED]
    tracking = TrackingCircuit(_circuit(GATE, FOLDED), result.transistors, result.resistors,
                               {}, result.capacitors[HOLD_REF], TECH, SPEC)
    for vin in SPEC.levels:
        assert abs(tracking.tracking_error(vin)) < 1e-4
    assert SPEC.vdd * tracking.supply_current() == pytest.approx(result.metrics["power_w"])
    times, output = tracking.step_response(SPEC.vin_min, SPEC.vin_max)
    assert (times[0], times[-1]) == (0.0, pytest.approx(SPEC.t_track))
    assert output[0] == pytest.approx(SPEC.vin_min, abs=1e-3)
    assert output[-1] == pytest.approx(SPEC.vin_max, abs=1e-3)


# --- against ngspice ---------------------------------------------------------

def _measured(circuit, result) -> dict:
    """One sized circuit's four metrics, read in ngspice.

    :param circuit: the circuit.
    :param result: its sizing.
    :returns: the bench's reading.
    """
    return simulate_sample_hold(to_flat_spice(circuit), result, TECH, SPEC)


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_docs_sample_hold_sizing_predictions_hold_in_ngspice(sized):
    """The theory page's comparison: the acquisition time within 10 %, the
    tracking error within 1.5 mV, the power within 1 %, and the pedestal
    within 1.6 mV of the measured one."""
    for (switch, load), result in sized.items():
        predicted, measured = result.metrics, _measured(_circuit(switch, load), result)
        assert predicted["acquisition_time_s"] == pytest.approx(
            measured["acquisition_time_s"], rel=0.10), (switch, load)
        assert abs(predicted["tracking_error_v"] - measured["tracking_error_v"]) < 1.5e-3
        assert predicted["power_w"] == pytest.approx(measured["power_w"], rel=0.01)
        assert abs(predicted["pedestal_v"] - measured["pedestal_v"]) < 1.6e-3, (switch, load)
        # a single device's pedestal is read within 20 %; a transmission
        # gate's, where two charges partly cancel, at 0.45 to 0.66 mV
        if switch == GATE:
            assert 0.40e-3 < measured["pedestal_v"] < 0.70e-3, load
        else:
            assert predicted["pedestal_v"] == pytest.approx(measured["pedestal_v"], rel=0.25)


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_docs_sample_hold_sizing_two_stage_predictions_hold_in_ngspice(sized_two_stage):
    """The two-stage followers against ngspice: the acquisition time within
    12 % (read low: 107 ns against 119 ns for the folded cascode, 86 ns
    against 89 ns for the mirror load), the tracking error within 0.05 mV,
    or 6 mV for the resistor load's 0.1 V, and the power within 1 %."""
    for load, result in sized_two_stage.items():
        predicted, measured = result.metrics, _measured(_two_stage(GATE, load), result)
        assert predicted["acquisition_time_s"] == pytest.approx(
            measured["acquisition_time_s"], rel=0.12), load
        assert abs(predicted["tracking_error_v"] - measured["tracking_error_v"]) < \
            (6e-3 if load == RESISTOR else 0.05e-3), load
        assert predicted["power_w"] == pytest.approx(measured["power_w"], rel=0.01)
