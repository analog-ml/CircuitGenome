"""The charge pump sizer (issue #505):
:func:`~circuitgenome.sizer.charge_pump.sizer.size_charge_pump`, its spec,
the headroom choice, the switches and the currents it predicts."""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.charge_pump import (
    CHARGE_PUMP_BEST_CRITERIA,
    CHARGE_PUMP_METRICS,
    ChargePumpSpec,
    load_charge_pump_spec,
    size_charge_pump,
)
from circuitgenome.sizer.charge_pump import sizer as sizer_module
from circuitgenome.sizer.charge_pump.held_pump import (
    OUTPUT_LEVELS,
    HeldPump,
    current_error,
    current_mismatch,
    diode_vgs,
    output_levels,
)
from circuitgenome.sizer.charge_pump.sizer import (
    COPY_MIN_W_UM,
    HEADROOM_MARGIN_V,
    SWITCH_DROP_V,
    slot_devices,
    source_roles,
    switch_width,
    unit_geometry,
)
from circuitgenome.sizer.devices.device_model import CURRENT_SOURCE
from circuitgenome.sizer.devices.gmid_lut import GmIdLut
from circuitgenome.sizer.devices.gmid_model import GmIdModel
from circuitgenome.sizer.devices.iv_table import IvTable
from circuitgenome.sizer.models import UnsupportedTechError
from circuitgenome.sizer.opamp.gmid.intent import intent_for_tech
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt, unsized_mos_refs
from circuitgenome.sizer.spice.ngspice import ngspice_available, run
from circuitgenome.synthesizer import to_flat_spice
from tests.test_charge_pump_synthesizer import DRAIN, SOURCE, _of, _pumps

TECH = load_tech("gf180mcu")
MODEL = GmIdModel(TECH, GmIdLut(TECH.gmid_lut), intent_for_tech(TECH.name).role_policy())
IV = IvTable(TECH.iv_table)
#: A 50 µA pump from a 10 µA reference, working from 0.5 V to 2.8 V.
SPEC = ChargePumpSpec(vdd=3.3, ibias=10e-6, icp=50e-6, vout_min=0.5, vout_max=2.8,
                      t_pulse=10e-9, current_error_max=0.05, current_mismatch_max=0.05,
                      power_max_w=300e-6)
RATIO = SPEC.icp / SPEC.ibias


def _cascodes(circuit) -> int:
    """How many of a pump's two current sources have a cascode."""
    return sum("cascode" in circuit.variant_map[slot].name
               for slot in ("up_source", "down_sink"))


def _all_cascode(template: str):
    """The pump of a template with a cascode in both branches."""
    return next(c for c in _of(template) if _cascodes(c) == 2)


@pytest.fixture(scope="module")
def sized():
    """Every pump sized to :data:`SPEC`, by circuit name."""
    return {c.name: size_charge_pump(c, TECH, SPEC) for c in _pumps()}


# --- the spec ----------------------------------------------------------------

def test_a_spec_loads_from_yaml_and_refuses_other_types_fields(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("vdd: 3.3\nibias: 1.0e-5\nicp: 5.0e-5\nvout_min: 0.5\nvout_max: 2.8\n"
                    "t_pulse: 1.0e-8\ncurrent_mismatch_max: 0.05\n")
    spec = load_charge_pump_spec(path)
    assert (spec.icp, spec.vout_mid, spec.current_mismatch_max) == (5e-5, 1.65, 0.05)
    assert spec.current_error_max is None
    path.write_text("vdd: 3.3\nibias: 1.0e-5\nicp: 5.0e-5\nvout_min: 0.5\nvout_max: 2.8\n"
                    "t_pulse: 1.0e-8\ngain_min_db: 60\n")
    with pytest.raises(ValueError, match="gain_min_db"):
        load_charge_pump_spec(path)


@pytest.mark.parametrize("change", [{"vout_min": 2.9}, {"vout_max": 3.3}, {"vout_min": 0.0},
                                    {"icp": 0.0}, {"t_pulse": -1e-9}])
def test_a_spec_needs_an_output_range_inside_the_rails_and_positive_figures(change):
    with pytest.raises(ValueError):
        replace(SPEC, **change)


def test_every_metric_is_a_ceiling_on_a_spec_field():
    fields = ChargePumpSpec.__dataclass_fields__
    assert [m.key for m in CHARGE_PUMP_METRICS] == [
        "current_error", "current_mismatch", "pulse_charge_error", "net_charge_c", "power_w"]
    assert all(m.spec_field in fields and not m.is_min for m in CHARGE_PUMP_METRICS)
    keys = {m.key for m in CHARGE_PUMP_METRICS}
    assert all(key is None or key in keys for key, _ in CHARGE_PUMP_BEST_CRITERIA.values())


# --- the headroom choice -----------------------------------------------------

def _vdsat(dtype: str, gm_id: float) -> float:
    """A current-source device's saturation voltage at a gm/Id, in V."""
    return MODEL.lut.vdsat(dtype, gm_id, MODEL.role_length(CURRENT_SOURCE))


@pytest.mark.parametrize("dtype", ("pmos", "nmos"))
def test_with_room_the_unit_runs_at_the_current_sources_own_gm_id(dtype):
    policy = MODEL.geometry_for(dtype, SPEC.ibias, CURRENT_SOURCE)
    for stacked in (1, 2):
        unit = unit_geometry(MODEL, dtype, SPEC.ibias, 0.5, stacked)
        assert (unit.gm_id, unit.w_um, unit.l_um) == (policy.gm_id, policy.w_um, policy.l_um)


@pytest.mark.parametrize("dtype", ("pmos", "nmos"))
def test_a_tight_range_moves_the_unit_to_a_lower_saturation_voltage(dtype):
    """0.3 V of headroom fits one device as it is, and two only at a higher
    gm/Id: each then saturates within its half of what the switch and the
    margin leave."""
    policy = MODEL.geometry_for(dtype, SPEC.ibias, CURRENT_SOURCE)
    assert unit_geometry(MODEL, dtype, SPEC.ibias, 0.3, 1).gm_id == policy.gm_id
    unit = unit_geometry(MODEL, dtype, SPEC.ibias, 0.3, 2)
    budget = (0.3 - SWITCH_DROP_V - HEADROOM_MARGIN_V) / 2
    assert unit.gm_id > policy.gm_id and unit.w_um > policy.w_um
    assert _vdsat(dtype, unit.gm_id) <= budget < _vdsat(dtype, policy.gm_id)


def test_docs_charge_pump_sizing_headroom_example():
    """The page's figures: the technology's gm/Id and the saturation voltages
    there, and the gm/Id two stacked devices move to in 0.3 V."""
    units = {dtype: unit_geometry(MODEL, dtype, SPEC.ibias, 0.5, 2) for dtype in ("pmos", "nmos")}
    assert {dtype: unit.gm_id for dtype, unit in units.items()} == {"pmos": 10.0, "nmos": 10.0}
    assert _vdsat("pmos", 10.0) == pytest.approx(0.15, abs=0.005)
    assert _vdsat("nmos", 10.0) == pytest.approx(0.17, abs=0.005)
    assert unit_geometry(MODEL, "pmos", SPEC.ibias, 0.3, 2).gm_id == 14.5
    assert unit_geometry(MODEL, "nmos", SPEC.ibias, 0.3, 2).gm_id == 16.0


@pytest.mark.parametrize("dtype", ("pmos", "nmos"))
def test_no_unit_fits_a_range_that_reaches_too_near_the_rail(dtype):
    assert unit_geometry(MODEL, dtype, SPEC.ibias, 0.15, 2) is None
    assert unit_geometry(MODEL, dtype, SPEC.ibias, 0.12, 1) is None


def test_a_pump_whose_range_leaves_no_room_is_not_sized():
    result = size_charge_pump(_all_cascode(DRAIN), TECH, replace(SPEC, vout_max=3.15))
    assert not result.transistors and not result.metrics and not result.bias_feasible
    assert result.warnings[0].startswith("up_source: 0.15 V")
    result = size_charge_pump(_all_cascode(DRAIN), TECH, replace(SPEC, vout_min=0.15))
    assert result.warnings[0].startswith("down_sink: 0.15 V")


# --- the switches ------------------------------------------------------------

@pytest.mark.parametrize("dtype", ("pmos", "nmos"))
def test_a_switch_drops_what_it_was_sized_for(dtype):
    l_um = TECH.length.snap(TECH.length.min)
    w_um = switch_width(IV, dtype, l_um, SPEC.vdd, SPEC.icp)
    assert IV.id_per_w(dtype, l_um, SPEC.vdd, SWITCH_DROP_V) * w_um == pytest.approx(SPEC.icp)
    assert switch_width(IV, dtype, l_um, SPEC.vdd, 2 * SPEC.icp) == pytest.approx(2 * w_um)


def test_a_drain_switch_is_as_wide_as_its_drop_asks(sized):
    l_um = TECH.length.snap(TECH.length.min)
    for circuit in _of(DRAIN):
        for slot, dtype in (("up_switch", "pmos"), ("down_switch", "nmos")):
            switch = sized[circuit.name].transistors[f"msw_{slot}"]
            asked = switch_width(IV, dtype, l_um, SPEC.vdd, SPEC.icp)
            assert switch.l_um == l_um and switch.w_um == pytest.approx(asked, abs=TECH.width.step)
            assert (switch.vgs_v, switch.vds_sat_v, switch.ids_a) == (SPEC.vdd, SWITCH_DROP_V, SPEC.icp)


def test_docs_charge_pump_sizing_switch_widths(sized):
    """The page's figures for a 50 µA pump: 4.48 µm and 1.6 µm drain
    switches, and a 5 µm source switch over a 1 µm copy."""
    drain, source = (sized[_all_cascode(t).name].transistors for t in (DRAIN, SOURCE))
    assert (drain["msw_up_switch"].w_um, drain["msw_down_switch"].w_um) == (4.48, 1.6)
    assert (source["msw_up_switch"].w_um, source["msw_down_switch"].w_um) == (5.0, 5.0)
    assert (source["mprep_up_source"].w_um, source["mnrep_down_sink"].w_um) == (1.0, 1.0)


def test_a_source_switch_and_its_copy_keep_the_ratio_of_their_currents(sized):
    """The copy is never narrower than COPY_MIN_W_UM; the switch is widened
    to keep the ratio."""
    for circuit in _of(SOURCE):
        transistors = sized[circuit.name].transistors
        for source, switch in (("up_source", "up_switch"), ("down_sink", "down_switch")):
            copy = source_roles(slot_devices(circuit)[source])["copy"]
            assert transistors[copy.ref].w_um == COPY_MIN_W_UM
            assert transistors[copy.ref].ids_a == SPEC.ibias
            assert transistors[f"msw_{switch}"].w_um == pytest.approx(RATIO * COPY_MIN_W_UM)


# --- a sized pump ------------------------------------------------------------

def test_a_sources_devices_are_told_apart_by_their_wiring():
    for template in (DRAIN, SOURCE):
        circuit = _all_cascode(template)
        for source in ("up_source", "down_sink"):
            roles = source_roles(slot_devices(circuit)[source])
            assert roles["reference"].terminals["d"] == roles["reference"].terminals["g"]
            assert roles["output"].terminals["g"] == roles["reference"].terminals["g"]
            assert roles["cascode"].terminals["s"] == roles["output"].terminals["d"]
            assert (roles["copy"] is None) == (template == DRAIN)
        plain = next(c for c in _of(template) if _cascodes(c) == 0)
        assert source_roles(slot_devices(plain)["up_source"])["cascode"] is None


def test_every_device_of_every_pump_is_sized(sized):
    for circuit in _pumps():
        result = sized[circuit.name]
        _, _, body = parse_subckt(to_flat_spice(circuit))
        assert unsized_mos_refs(body, result) == [], circuit.name
        assert result.bias_feasible and result.solver_status == "GMID"
        assert set(result.resistors) == {f"r{rail}_bias_gen" for rail, slot in
                                         ((2, "up_source"), (4, "down_sink"))
                                         if "cascode" in circuit.variant_map[slot].name}


def test_an_output_device_is_the_reference_device_times_the_current_ratio(sized):
    """Within the trim, which moves it a few percent; a cascode is as wide as
    the device under it."""
    for circuit in _pumps():
        transistors = sized[circuit.name].transistors
        for source in ("up_source", "down_sink"):
            roles = source_roles(slot_devices(circuit)[source])
            reference, output = (transistors[roles[k].ref] for k in ("reference", "output"))
            assert output.w_um / reference.w_um == pytest.approx(RATIO, rel=0.1)
            assert (output.l_um, output.ids_a) == (reference.l_um, SPEC.icp)
            if roles["cascode"] is not None:
                assert transistors[roles["cascode"].ref].w_um == output.w_um


def test_a_device_wider_than_the_widest_single_device_is_built_from_fingers(sized):
    for result in sized.values():
        for s in result.transistors.values():
            assert s.w_um / s.fingers <= TECH.width.max


def test_the_predicted_metrics_are_the_three_the_held_pump_gives(sized):
    for circuit in _pumps():
        result = sized[circuit.name]
        assert set(result.metrics) == {"current_error", "current_mismatch", "power_w"}
        assert set(result.margins) == set(result.metrics)
        assert result.margins["power_w"] == pytest.approx(SPEC.power_max_w - result.metrics["power_w"])
        # five branches of the bias generator draw ibias each, and one more
        # per cascode's level
        branches = 5 + _cascodes(circuit)
        assert result.metrics["power_w"] == pytest.approx(SPEC.vdd * SPEC.ibias * branches, rel=0.05)


def test_docs_charge_pump_sizing_trim_brings_2_to_5_percent_under_1(sized, monkeypatch):
    for result in sized.values():
        assert result.metrics["current_error"] < 0.01
    monkeypatch.setattr(sizer_module, "TRIM_ROUNDS", 0)
    for circuit in _pumps():
        untrimmed = size_charge_pump(circuit, TECH, SPEC).metrics["current_error"]
        assert 0.02 < untrimmed < 0.06, circuit.name


def test_a_cascode_in_both_branches_predicts_the_least_mismatch(sized):
    for template in (DRAIN, SOURCE):
        by_cascodes = {_cascodes(c): sized[c.name].metrics["current_mismatch"]
                       for c in _of(template)}
        assert by_cascodes[2] < 0.01 < by_cascodes[0]


def test_a_technology_without_the_tables_is_refused():
    with pytest.raises(UnsupportedTechError, match="I–V table"):
        size_charge_pump(_pumps()[0], replace(TECH, iv_table=None), SPEC)


# --- the held pump -----------------------------------------------------------

def test_the_metrics_read_a_sweep_at_its_middle_and_over_its_whole():
    up, down = np.array([48e-6, 51e-6, 52e-6]), np.array([50e-6, 49e-6, 47e-6])
    assert current_error(up, down, 50e-6) == pytest.approx(0.02)
    assert current_mismatch(up, down, 50e-6) == pytest.approx(0.10)
    levels = output_levels(SPEC)
    assert len(levels) == OUTPUT_LEVELS and levels[OUTPUT_LEVELS // 2] == pytest.approx(SPEC.vout_mid)
    assert (levels[0], levels[-1]) == (SPEC.vout_min, SPEC.vout_max)


def test_a_held_pump_pushes_pulls_and_rests(sized):
    circuit = _all_cascode(SOURCE)
    result = sized[circuit.name]
    pump = HeldPump(circuit, result.transistors, result.resistors, TECH, SPEC)
    assert pump.output_current(True, False, SPEC.vout_mid) == pytest.approx(SPEC.icp, rel=0.01)
    assert pump.output_current(False, True, SPEC.vout_mid) == pytest.approx(-SPEC.icp, rel=0.01)
    assert abs(pump.output_current(False, False, SPEC.vout_mid)) < 1e-9
    assert pump.supply_current(SPEC.vout_mid) == pytest.approx(result.metrics["power_w"] / SPEC.vdd)


def test_a_diodes_gate_voltage_carries_its_current():
    sizing = sizer_module.sized_transistor(MODEL, "m", "nmos", 5.0, 1.12, SPEC.ibias)
    vgs = diode_vgs(IV, "nmos", sizing, SPEC.ibias)
    assert IV.id_per_w("nmos", 1.12, vgs, vgs) * 5.0 == pytest.approx(SPEC.ibias, rel=1e-3)


# --- against ngspice ---------------------------------------------------------

def _measured(circuit, result) -> dict:
    """A sized pump's three direct-current metrics, read in ngspice.

    :param circuit: the circuit.
    :param result: its sizing.
    :returns: the metrics under the sizer's keys.
    """
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    levels = output_levels(SPEC)
    step = levels[1] - levels[0]

    def swept(upb: float, dn: float) -> np.ndarray:
        deck = (dut(TECH, name, inject_sizes(body, result)).replace("__PORTS__", " ".join(ports))
                + f"Vsup vdd 0 dc {SPEC.vdd}\nIref 0 ibias dc {SPEC.ibias}\n"
                + f"Vupb upb 0 dc {upb}\nVdn dn 0 dc {dn}\nVout out 0 dc {SPEC.vout_mid}\n"
                + f"Xdut ibias upb dn out vdd 0 {name}\n.control\n"
                + f"dc Vout {SPEC.vout_min} {SPEC.vout_max} {step}\n"
                + "wrdata __OUT__ i(Vout) i(Vsup)\n.endc\n.end\n")
        return run(deck)

    up, down, off = swept(0.0, 0.0)[:, 1], -swept(SPEC.vdd, SPEC.vdd)[:, 1], swept(SPEC.vdd, 0.0)
    return {"current_error": current_error(up, down, SPEC.icp),
            "current_mismatch": current_mismatch(up, down, SPEC.icp),
            "power_w": -off[len(off) // 2, 3] * SPEC.vdd}


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_docs_charge_pump_sizing_predictions_hold_in_ngspice(sized):
    """The theory page's comparison: every sized pump measures within 2.5 %
    of the pump current, its mismatch within 2 points of the prediction and
    its power within 1 %."""
    for circuit in _pumps():
        predicted, measured = sized[circuit.name].metrics, _measured(circuit, sized[circuit.name])
        assert measured["current_error"] < 0.025, circuit.name
        assert abs(measured["current_mismatch"] - predicted["current_mismatch"]) < 0.02, circuit.name
        assert measured["power_w"] == pytest.approx(predicted["power_w"], rel=0.01), circuit.name


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_docs_charge_pump_sizing_a_narrow_copy_puts_the_down_current_off(monkeypatch):
    """Why the copy has a least width: left at its 0.32 µm, the sized pump's
    down current measures about 5 % from the pump current."""
    monkeypatch.setattr(sizer_module, "COPY_MIN_W_UM", 0.0)
    circuit = _all_cascode(SOURCE)
    result = size_charge_pump(circuit, TECH, SPEC)
    assert result.transistors["mnrep_down_sink"].w_um == pytest.approx(0.32)
    assert 0.035 < _measured(circuit, result)["current_error"] < 0.07
