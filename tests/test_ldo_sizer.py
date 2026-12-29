"""The LDO sizer (issues #389, #395 and #397).

The pass device is sized to stay saturated at dropout, the divider to set
``vout``, and the error amplifier by the op-amp sizer, its bias current
raised until the loop's phase margin is met.  The load-step model predicts
the droop.  A buffered template adds a follower in front of the pass gate.
``tests/test_ldo_verify.py`` checks the predictions against ngspice.
"""
from __future__ import annotations

import math
import re
from dataclasses import replace
from functools import cache

import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.devices.gmid_lut import GmIdLut
from circuitgenome.sizer.devices.gmid_model import GmIdModel
from circuitgenome.sizer.ldo import LDO_METRICS, LdoIntent, LdoSpec, load_ldo_spec, size_ldo
from circuitgenome.sizer.ldo.buffer import (
    BUFFER_CURRENT_RATIO,
    FOLLOWER_GM_ID,
    FOLLOWER_REF,
    LEG_DIODE_REF,
    LEG_MIRROR_REF,
    REFERENCE_REF,
    SOURCE_REF,
    buffer_current,
    has_buffer,
    size_buffer_bias,
    size_follower,
)
from circuitgenome.sizer.ldo.error_amp import (
    error_amp_spec,
    gate_level,
    gate_range,
    output_range,
    output_window,
)
from circuitgenome.sizer.ldo.load_step import droop
from circuitgenome.sizer.ldo.loop import input_supply, loop_readings
from circuitgenome.sizer.ldo.reach import output_error, resistor_load_reach
from circuitgenome.sizer.ldo.sizer import (
    PM_AIM_DEG,
    PM_MAX_STEP,
    PM_MIN_GAIN,
    PM_MODEL_MARGIN_DEG,
    RAIL_SLACK_V,
    bias_step,
    raise_pays,
)
from circuitgenome.sizer.ldo.pass_device import (
    PASS_REF,
    VDSAT_FRACTION,
    at_load,
    gate_capacitance,
    pass_current,
    pass_device,
    pass_type,
    size_divider,
    size_pass_device,
)
from circuitgenome.sizer.opamp.embedded import recognize_embedded_opamp, size_embedded_opamp
from circuitgenome.sizer.opamp.gmid.intent import intent_for_tech
from circuitgenome.synthesizer import synthesize

#: The LDO benchmark's operating point (#384): 3.3 V in, 1.8 V out.
SPEC = LdoSpec(vdd=3.3, vref=1.2, vout=1.8, iload_min=10e-6, iload_max=5e-3,
               cl=1e-6, esr=0.1, ibias=20e-6, dropout_max_v=0.3,
               loop_gain_min_db=40)


@cache
def _tech():
    return load_tech("gf180mcu")


@cache
def _model():
    tech = _tech()
    return GmIdModel(tech, GmIdLut(tech.gmid_lut), intent_for_tech(tech.name).role_policy())


@cache
def _circuit(input_pair, load, tail, template="ldo_one_stage_ea"):
    """The LDO built from an error amplifier's three variants.

    :param template: the LDO template, buffered or not.
    """
    return next(c for c in synthesize({"topology": template}, circuit_type="ldo")
                if (c.variant_map["input_pair"].name, c.variant_map["load"].name,
                    c.variant_map["tail_current"].name) == (input_pair, load, tail))


MIRROR_EA = ("differential_pair_nmos", "active_load_pmos", "current_mirror_tail_nmos")
RESISTOR_EA = ("differential_pair_nmos", "resistor_load_vdd", "current_mirror_tail_nmos")
PMOS_EA = ("differential_pair_pmos", "active_load_nmos", "current_mirror_tail_pmos")
#: A PMOS-input folded cascode: high gain, and an output that reaches low.
PMOS_CASCODE_EA = ("differential_pair_pmos", "folded_cascode_load_pmos_input_single_output",
                   "current_mirror_tail_pmos")
BUFFERED = "ldo_one_stage_ea_buffered"


# --- the spec ---------------------------------------------------------------

def test_spec_refuses_an_operating_point_it_cannot_regulate():
    with pytest.raises(ValueError, match="vref < vout < vdd"):
        replace(SPEC, vout=1.0)
    with pytest.raises(ValueError, match="iload_min < iload_max"):
        replace(SPEC, iload_min=1e-2)


def test_spec_loader_refuses_an_op_amp_spec(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("vdd: 3.3\nvref: 1.2\nvout: 1.8\niload_min: 1.0e-5\n"
                    "iload_max: 5.0e-3\ncl: 1.0e-6\nesr: 0.1\nibias: 2.0e-5\n", encoding="utf-8")
    assert load_ldo_spec(path) == replace(SPEC, dropout_max_v=None, loop_gain_min_db=None)
    path.write_text(path.read_text(encoding="utf-8") + "gain_min_db: 60\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Not LDO spec fields: gain_min_db"):
        load_ldo_spec(path)


def test_every_metric_names_a_spec_bound():
    assert all(hasattr(SPEC, m.spec_field) for m in LDO_METRICS)


# --- the pass device and the divider ---------------------------------------

def test_pass_device_stays_saturated_at_dropout():
    """At iload_max its Vdsat fits under the dropout budget's fraction, at the
    strongest inversion that does, and it carries the load and the bleed."""
    model, s = _model(), size_pass_device(_model(), SPEC)
    lut, l_um = model.lut, model.tech.length.min
    assert abs(s.vds_sat_v) <= VDSAT_FRACTION * SPEC.dropout_max_v
    assert s.ids_a == pytest.approx(SPEC.iload_max + SPEC.i_bleed)
    gm_id = lut.min_gm_id_for_vdsat("pmos", l_um, VDSAT_FRACTION * SPEC.dropout_max_v)
    assert s.w_um == pytest.approx(s.ids_a / lut.id_per_w("pmos", gm_id, l_um), rel=1e-3)
    assert s.fingers == math.ceil(s.w_um / model.tech.width.max)


def test_pass_device_refuses_a_dropout_below_the_table():
    with pytest.raises(ValueError, match="below what"):
        size_pass_device(_model(), replace(SPEC, dropout_max_v=0.02))


def test_divider_sets_vout_at_the_bleed_current():
    r = size_divider(SPEC)
    r1, r2 = r["r1_feedback_network"], r["r2_feedback_network"]
    assert SPEC.vref * (1 + r1 / r2) == pytest.approx(SPEC.vout)
    assert SPEC.vout / (r1 + r2) == pytest.approx(SPEC.i_bleed)


# --- the error amplifier's spec and swing ----------------------------------

def test_error_amp_spec_sits_between_vref_and_the_pass_gate():
    model = _model()
    pass_sizing = size_pass_device(model, SPEC)
    ea = error_amp_spec(model, pass_sizing, SPEC)
    assert ea.vcm == SPEC.vref
    assert ea.vout_level == gate_level(model, pass_sizing, SPEC.vdd, SPEC.iload_max, SPEC)
    assert ea.cl == gate_capacitance(model, pass_sizing)
    assert ea.output_swing_max_v == gate_range(model, pass_sizing, SPEC)[1]
    # The error amplifier makes up what the pass device and divider lack.
    assert 0 < ea.gain_min_db < SPEC.loop_gain_min_db


def test_gate_range_spans_fully_on_at_dropout_to_nearly_off_at_light_load():
    low, high = gate_range(_model(), size_pass_device(_model(), SPEC), SPEC)
    assert 0 < low < SPEC.vout + SPEC.dropout_max_v
    assert low < high < SPEC.vdd


def test_a_pmos_input_error_amp_cannot_turn_the_pass_device_off():
    """A PMOS pair's output tops out about one Vgs above vref, short of the
    gate level that turns the pass device down to iload_min."""
    result = size_ldo(_circuit(*PMOS_EA), _tech(), SPEC)
    assert not result.bias_feasible
    assert any("turns the pass device down to iload_min" in w for w in result.warnings)


def test_an_nmos_input_error_amp_reaches_the_pass_gate():
    result = size_ldo(_circuit(*MIRROR_EA), _tech(), SPEC)
    assert result.bias_feasible, result.warnings
    assert set(result.transistors) >= {PASS_REF, "m1_input_pair", "m2_load"}
    assert set(result.resistors) >= {"r1_feedback_network", "r2_feedback_network"}
    assert result.margins["loop_gain_db"] == pytest.approx(
        result.metrics["loop_gain_db"] - SPEC.loop_gain_min_db)


# --- the phase margin and the bias-current loop ----------------------------

def test_bias_step_is_the_two_pole_ratio_aimed_past_the_target():
    """The target is the floor plus the model's design margin."""
    spec = replace(SPEC, phase_margin_min_deg=45)
    target = 45.0 + PM_MODEL_MARGIN_DEG
    tan = lambda deg: math.tan(math.radians(deg))  # noqa: E731
    assert bias_step({"phase_margin_deg": 40.0}, spec) == pytest.approx(
        tan(50.0) / tan(90.0 - target - PM_AIM_DEG))
    assert bias_step({"phase_margin_deg": -10.0}, spec) == PM_MAX_STEP
    assert bias_step({"phase_margin_deg": 46.0}, spec) is not None   # inside the margin
    assert bias_step({"phase_margin_deg": target}, spec) is None
    assert bias_step({"phase_margin_deg": 40.0}, SPEC) is None      # unconstrained


def test_bias_step_stays_inside_the_quiescent_current_budget():
    """Above the divider's bleed, the quiescent current scales with the bias."""
    spec = replace(SPEC, phase_margin_min_deg=45, iq_max_a=105e-6)
    assert bias_step({"phase_margin_deg": 10.0, "iq_a": 55e-6}, spec) == pytest.approx(2.0)
    assert bias_step({"phase_margin_deg": 10.0, "iq_a": 105e-6}, spec) is None


def test_loop_raises_the_bias_until_the_margin_is_met():
    spec = replace(SPEC, phase_margin_min_deg=45)
    result = size_ldo(_circuit(*MIRROR_EA), _tech(), spec)
    assert result.ibias_a > SPEC.ibias
    assert result.metrics["phase_margin_deg"] >= 45 + PM_MODEL_MARGIN_DEG
    assert not any("phase margin" in w for w in result.warnings)


def test_loop_stops_at_the_budget_and_says_so():
    spec = replace(SPEC, phase_margin_min_deg=45, iq_max_a=120e-6)
    result = size_ldo(_circuit(*MIRROR_EA), _tech(), spec)
    assert result.metrics["iq_a"] == pytest.approx(120e-6, rel=1e-3)
    assert result.metrics["phase_margin_deg"] < 45
    assert any("phase margin" in w and "short of 45.0°" in w for w in result.warnings)


def test_a_raise_pays_when_it_gains_half_of_what_the_two_pole_estimate_promised():
    """From 40°, 1.5 times the current promises 90° − atan(tan 50° / 1.5) = 51.5°."""
    promised = 90.0 - math.degrees(math.atan(math.tan(math.radians(50.0)) / 1.5))
    assert promised == pytest.approx(51.5, abs=0.05)
    half = 40.0 + PM_MIN_GAIN * (promised - 40.0)
    assert raise_pays(40.0, half + 0.01, 1.5) and not raise_pays(40.0, half - 0.01, 1.5)
    assert not raise_pays(40.0, 39.0, 1.5)          # a raise can also cost margin
    assert not raise_pays(40.0, None, 1.5)          # or leave no margin to read
    # Below zero the estimate promises nothing: any gain is kept.
    assert raise_pays(-5.0, -4.0, 2.0) and not raise_pays(-5.0, -5.0, 2.0)


def test_loop_gives_up_a_raise_that_buys_no_margin():
    """Behind a pass-gate buffer the margin's pole is at the cascode error
    amplifier's own output and does not follow its bias.  The loop used to
    spend the whole quiescent-current budget on it (#459)."""
    spec = replace(SPEC, phase_margin_min_deg=45, iq_max_a=200e-6)
    result = size_ldo(_circuit(*PMOS_CASCODE_EA, template=BUFFERED), _tech(), spec)
    assert result.ibias_a == SPEC.ibias
    assert result.metrics["iq_a"] < 0.98 * spec.iq_max_a
    assert any("phase margin" in w and "short of 45.0°" in w for w in result.warnings)


def test_loop_leaves_a_met_margin_alone():
    spec = replace(SPEC, phase_margin_min_deg=45)
    assert size_ldo(_circuit(*RESISTOR_EA), _tech(), spec).ibias_a == SPEC.ibias


# --- the pass-gate buffer ---------------------------------------------------

#: Numbers docs/theory/ldo_sizing.rst quotes for the buffer: the follower's
#: gate capacitance in fF, and the predicted phase margin of the cascode
#: error amplifier without a buffer (NMOS input) and with one (PMOS input).
DOCS_FOLLOWER_GATE_FF, DOCS_BUFFER_MARGINS = 14, (6.6, 39.1)


def test_the_follower_runs_at_a_share_of_the_bias_current():
    model = _model()
    follower = size_follower(model, 20e-6)
    assert (follower.ref, follower.ids_a) == (FOLLOWER_REF, BUFFER_CURRENT_RATIO * 20e-6)
    assert follower.l_um == model.tech.length.min
    gm = model.gm("pmos", follower.w_um, follower.l_um, follower.ids_a)
    assert gm / follower.ids_a == pytest.approx(FOLLOWER_GM_ID, rel=0.02)


def test_the_buffers_bias_leg_copies_the_reference_and_scales_the_source():
    model = _model()
    reference = replace(size_follower(model, 20e-6), ref=REFERENCE_REF, w_um=3.0)
    bias = size_buffer_bias(model, reference, 20e-6)
    assert bias[LEG_MIRROR_REF] == replace(reference, ref=LEG_MIRROR_REF)
    diode, source = bias[LEG_DIODE_REF], bias[SOURCE_REF]
    assert (diode.ids_a, source.ids_a) == (20e-6, BUFFER_CURRENT_RATIO * 20e-6)
    assert source.l_um == diode.l_um
    assert source.w_um == pytest.approx(BUFFER_CURRENT_RATIO * diode.w_um,
                                        abs=model.tech.width.step)
    assert buffer_current(20e-6) == pytest.approx(30e-6)


def test_behind_a_buffer_the_error_amp_drives_the_follower_one_vgs_lower():
    model, p = _model(), size_pass_device(_model(), SPEC)
    follower = size_follower(model, SPEC.ibias)
    shift = abs(follower.vgs_v)
    plain, buffered = error_amp_spec(model, p, SPEC), error_amp_spec(model, p, SPEC, follower)
    assert buffered.cl == gate_capacitance(model, follower)
    assert buffered.cl < plain.cl / 50
    assert buffered.vout_level == pytest.approx(plain.vout_level - shift)
    assert buffered.output_swing_max_v == pytest.approx(plain.output_swing_max_v - shift)
    low, high = gate_range(model, p, SPEC)
    assert output_range(model, p, SPEC, follower) == pytest.approx((low - shift, high - shift))
    assert output_range(model, p, SPEC) == (low, high)


def test_a_buffered_ldo_sizes_its_follower_and_counts_its_current():
    plain = size_ldo(_circuit(*PMOS_CASCODE_EA), _tech(), SPEC)
    circuit = _circuit(*PMOS_CASCODE_EA, BUFFERED)
    assert has_buffer(circuit) and not has_buffer(_circuit(*PMOS_CASCODE_EA))
    buffered = size_ldo(circuit, _tech(), SPEC)
    added = {FOLLOWER_REF, SOURCE_REF, LEG_MIRROR_REF, LEG_DIODE_REF}
    assert buffered.transistors.keys() - plain.transistors.keys() == added
    assert buffered.transistors[LEG_MIRROR_REF].w_um == buffered.transistors[REFERENCE_REF].w_um
    assert {ref for ref, d in circuit.devices if d.type in ("nmos", "pmos")} == \
        buffered.transistors.keys()
    assert buffered.metrics["iq_a"] == pytest.approx(
        plain.metrics["iq_a"] + buffer_current(SPEC.ibias), rel=0.02)


def test_the_buffer_lets_a_pmos_input_error_amp_turn_the_pass_device_off():
    """Its output tops out near vref + |Vgs|, short of the pass gate's off
    level but not of the follower's input, one |Vgs| lower."""
    plain = size_ldo(_circuit(*PMOS_CASCODE_EA), _tech(), SPEC)
    buffered = size_ldo(_circuit(*PMOS_CASCODE_EA, BUFFERED), _tech(), SPEC)
    assert not plain.bias_feasible and "below the" in plain.warnings[-1]
    assert buffered.bias_feasible


def test_behind_the_buffer_an_nmos_input_error_amp_cannot_go_low_enough():
    result = size_ldo(_circuit(*MIRROR_EA, BUFFERED), _tech(), SPEC)
    assert not result.bias_feasible
    assert "that turns the pass device fully on at dropout" in result.warnings[-1]


def test_the_phase_margin_peaks_at_the_buffers_current_ratio():
    """A smaller follower is too slow for the pass gate, a larger one loads
    the error amplifier's output: the predicted margin is highest at the
    ratio the sizer uses."""
    def margin(ratio):
        return size_ldo(_circuit(*PMOS_CASCODE_EA, BUFFERED), _tech(), SPEC,
                        intent=LdoIntent(buffer_current_ratio=ratio)
                        ).metrics["phase_margin_deg"]

    at_rule = margin(BUFFER_CURRENT_RATIO)
    assert at_rule > margin(BUFFER_CURRENT_RATIO / 5) + 10
    assert at_rule > margin(BUFFER_CURRENT_RATIO * 8) + 5


def test_docs_ldo_sizing_buffer_example():
    """"The buffered pass gate" in docs/theory/ldo_sizing.rst: the follower on
    the benchmark, and what it does to the cascode error amplifier's loop."""
    model, p = _model(), size_pass_device(_model(), SPEC)
    follower = size_follower(model, SPEC.ibias)
    assert (round(follower.ids_a * 1e6), round(abs(follower.vgs_v), 2)) == (10, 0.78)
    assert tuple(round(v, 2) for v in output_range(model, p, SPEC, follower)) == (0.37, 1.94)
    assert (round(gate_capacitance(model, p) * 1e12, 2),
            round(gate_capacitance(model, follower) * 1e15)) == (1.29, DOCS_FOLLOWER_GATE_FF)
    nmos_cascode = ("differential_pair_nmos", "folded_cascode_load_nmos_input_single_output",
                    "current_mirror_tail_nmos")
    margins = (size_ldo(_circuit(*nmos_cascode), _tech(), SPEC).metrics["phase_margin_deg"],
               size_ldo(_circuit(*PMOS_CASCODE_EA, BUFFERED), _tech(),
                        SPEC).metrics["phase_margin_deg"])
    assert tuple(round(m, 1) for m in margins) == DOCS_BUFFER_MARGINS
    sized = [(c, size_ldo(c, _tech(), SPEC))
             for c in synthesize({"topology": BUFFERED}, circuit_type="ldo")]
    feasible = [c.variant_map["input_pair"].polarity for c, r in sized if r.bias_feasible]
    assert (len(feasible), len(sized), set(feasible)) == (18, 54, {"pmos_input"})
    # The windows that decide it: this page's step 3 quotes both ends.
    ea = error_amp_spec(model, p, SPEC)
    nmos, pmos = (recognize_embedded_opamp(_circuit(*v)) for v in (MIRROR_EA, PMOS_EA))
    sized = [size_embedded_opamp(amp, _tech(), ea).transistors for amp in (nmos, pmos)]
    assert round(output_window(nmos.circuit, sized[0], ea)[0], 2) == 0.49
    assert round(output_window(pmos.circuit, sized[1], ea)[1], 1) == 2.0


# --- the load step ----------------------------------------------------------

def test_droop_is_the_esr_step_plus_the_race_and_the_hold():
    """A 4.99 mA step into 1 µF behind 0.1 Ω; the gate moves 0.3 V on 1 pF,
    driven by 100 µS behind the divider's 2/3, with 1 MΩ at the gate."""
    drive = 100e-6 * 2 / 3
    race = math.sqrt(2 * 4.99e-3 * 1e-12 * 0.3 / (drive * 1e-6))
    hold = 0.3 / (drive * 1e6)
    assert (round(race * 1e3, 2), round(hold * 1e3, 2)) == (6.70, 4.50)
    assert droop(SPEC, 0.3, 100e-6, 1e6, 1e-12) == pytest.approx(
        0.499e-3 + math.hypot(race, hold))
    # Much gain: the race alone.  Little gain: the output just settles lower.
    assert droop(SPEC, 0.3, 100e-6, 1e9, 1e-12) == pytest.approx(0.499e-3 + race, rel=1e-4)
    assert droop(SPEC, 0.3, 100e-6, 1e4, 1e-12) == pytest.approx(0.499e-3 + 0.45, rel=1e-3)


def _gate_drive(variants, spec):
    """``(result, gate swing, loop readings at iload_max)`` of an LDO sized to
    ``spec``."""
    circuit, model = _circuit(*variants), _model()
    result = size_ldo(circuit, _tech(), spec)
    biased = replace(spec, ibias=result.ibias_a)
    p = result.transistors[PASS_REF]
    light, heavy = (gate_level(model, p, spec.vdd, i, spec)
                    for i in (spec.iload_min, spec.iload_max))
    readings = loop_readings(
        circuit, model, {**result.transistors,
                         PASS_REF: at_load(model, p, pass_current(spec, spec.iload_max))},
        result.resistors, biased, heavy)
    return result, light - heavy, readings


def test_the_predicted_droop_reads_the_error_amplifiers_drive_of_the_gate():
    result, swing, readings = _gate_drive(MIRROR_EA, SPEC)
    assert result.metrics["droop_v"] == pytest.approx(droop(
        SPEC, swing, readings["ea_gm"], readings["ea_out_ohm"], readings["ea_out_cap_f"]))
    assert "droop_v" not in result.margins
    bounded = size_ldo(_circuit(*MIRROR_EA), _tech(), replace(SPEC, droop_max_v=0.05))
    assert bounded.margins["droop_v"] == pytest.approx(0.05 - result.metrics["droop_v"])


def test_docs_ldo_sizing_load_step_example():
    """Step 6 of docs/theory/ldo_sizing.rst: the droop's parts on the
    benchmark, sized to a 45° phase margin."""
    spec = replace(SPEC, phase_margin_min_deg=45)
    delta_i = spec.iload_max - spec.iload_min
    rows = {}
    for variants in (MIRROR_EA, RESISTOR_EA):
        result, swing, r = _gate_drive(variants, spec)
        drive = r["ea_gm"] * spec.feedback_ratio
        t_star = math.sqrt(2 * r["ea_out_cap_f"] * swing * spec.cl / (drive * delta_i))
        rows[variants] = (
            round(swing * 1e3), round(r["ea_out_cap_f"] * 1e12, 1),
            round(r["ea_gm"] * 1e6, 1), round(r["ea_gm"] * r["ea_out_ohm"], 1),
            round(delta_i * t_star / spec.cl * 1e3, 1),
            float(f"{swing / (drive * r['ea_out_ohm']) * 1e3:.2g}"),
            float(f"{result.metrics['droop_v'] * 1e3:.3g}"), round(t_star * 1e6, 1))
    assert rows[MIRROR_EA] == (362, 1.3, 113.6, 80.0, 7.9, 6.8, 10.9, 1.6)
    assert rows[RESISTOR_EA][:7] == (362, 1.3, 33.7, 3.1, 14.4, 170.0, 175.0)
    assert round(delta_i * spec.esr * 1e3, 1) == 0.5


# --- the theory page's worked example (docs/theory/ldo_sizing.rst) ---------

def test_docs_ldo_sizing_worked_example():
    """Every number the page quotes for the LDO benchmark on GF180."""
    model, lut = _model(), _model().lut
    l_um = model.tech.length.min
    gm_id = lut.min_gm_id_for_vdsat("pmos", l_um, VDSAT_FRACTION * SPEC.dropout_max_v)
    assert (gm_id, round(lut.id_per_w("pmos", gm_id, l_um) * 1e6, 2)) == (7.5, 4.77)
    p = size_pass_device(model, SPEC)
    assert (round(p.w_um), p.fingers, round(p.vds_sat_v * 1e3), round(abs(p.vgs_v), 3)) == \
        (1050, 11, 236, 0.945)
    assert {k: round(v / 1e3) for k, v in size_divider(SPEC).items()} == \
        {"r1_feedback_network": 120, "r2_feedback_network": 240}
    ea = error_amp_spec(model, p, SPEC)
    assert (round(ea.vout_level, 3), round(ea.cl * 1e12, 2), round(ea.gain_min_db, 1)) == \
        (2.355, 1.29, 9.8)
    gm = model.gm("pmos", p.w_um, p.l_um, p.ids_a)
    g_out = model.gds("pmos", p.w_um, p.l_um, p.ids_a, vds=SPEC.vdd - SPEC.vout) \
        + SPEC.i_bleed / SPEC.vout
    assert (round(gm * 1e3, 1), round(g_out * 1e3, 3), round(gm / g_out, 1),
            round(20 * math.log10(gm / g_out), 1)) == (37.5, 0.775, 48.4, 33.7)
    assert tuple(round(v, 2) for v in gate_range(model, p, SPEC)) == (1.16, 2.72)
    windows = {}
    for variants in (MIRROR_EA, PMOS_EA):
        amp = recognize_embedded_opamp(_circuit(*variants))
        windows[variants] = tuple(round(v, 2) for v in output_window(
            amp.circuit, size_embedded_opamp(amp, _tech(), ea).transistors, ea))
    assert windows[MIRROR_EA] == (0.49, 3.13)
    assert windows[PMOS_EA][1] == 2.01


def test_docs_ldo_sizing_phase_margin_example():
    """The phase-margin numbers the page quotes for the benchmark."""
    model, p = _model(), size_pass_device(_model(), SPEC)
    cgs, cgd = model.gate_caps("pmos", p.w_um, p.l_um, p.ids_a)
    assert (round(cgs * 1e12, 2), round(cgd * 1e12, 2)) == (1.15, 0.14)
    intrinsic = model.cgg("pmos", p.w_um, p.l_um, p.ids_a)
    assert round(intrinsic * 1e12, 2) == 0.97
    folded = ("differential_pair_nmos", "folded_cascode_load_nmos_input_single_output",
              "current_mirror_tail_nmos")
    at_spec_bias = {v: round(size_ldo(_circuit(*v), _tech(), SPEC).metrics["phase_margin_deg"], 1)
                    for v in (RESISTOR_EA, MIRROR_EA, folded)}
    assert at_spec_bias == {RESISTOR_EA: 90.5, MIRROR_EA: 35.8, folded: 6.6}
    spec = replace(SPEC, phase_margin_min_deg=45)
    mirror = size_ldo(_circuit(*MIRROR_EA), _tech(), spec)
    assert (round(mirror.ibias_a * 1e6, 1), round(mirror.metrics["phase_margin_deg"], 1)) == \
        (38.0, 47.6)
    # The cascode's first raise, four times the current, gains 6° of the 18°
    # the estimate promised, so the loop leaves the current where it was.
    cascode = size_ldo(_circuit(*folded), _tech(), spec)
    assert cascode.ibias_a == SPEC.ibias
    raised = size_ldo(_circuit(*folded), _tech(), replace(SPEC, ibias=4 * SPEC.ibias))
    assert round(raised.metrics["phase_margin_deg"] - 6.6) == 6
    promised = 90.0 - math.degrees(math.atan(math.tan(math.radians(90.0 - 6.6)) / PM_MAX_STEP))
    assert (PM_MAX_STEP, round(promised - 6.6), PM_MIN_GAIN) == (4.0, 18, 0.5)


@pytest.mark.slow
def test_docs_ldo_sizing_sky130_reach():
    """docs/theory/ldo_sizing.rst, "On sky130": how many LDOs of each
    template with an output capacitor pass the sizer's checks on the sky130
    benchmark."""
    tech = load_tech("sky130")
    spec = load_ldo_spec("examples/ldo_specs/spec_sky130.yaml")
    feasible, cascoded = {}, 0
    for template in ("ldo_one_stage_ea", "ldo_one_stage_ea_buffered", "ldo_two_stage_ea"):
        circuits = synthesize({"topology": template}, circuit_type="ldo")
        passing = [c for c in circuits if size_ldo(c, tech, spec).bias_feasible]
        feasible[template] = len(passing)
        cascoded += sum(c.variant_map["second_stage"].name.startswith("cascode_")
                        for c in passing if "second_stage" in c.variant_map)
    # 158 of the 432; 72 of the two-stage ones have the cascoded second
    # stage (#548).
    assert feasible == {"ldo_one_stage_ea": 16, "ldo_one_stage_ea_buffered": 0,
                        "ldo_two_stage_ea": 142}
    assert cascoded == 72


def test_the_output_error_follows_the_first_stages_gain():
    """A resistor load's gain of a few leaves the output far from its
    target; a mirror load's holds it within millivolts (#482)."""
    resistor = size_ldo(_circuit(*RESISTOR_EA), _tech(), SPEC)
    mirror = size_ldo(_circuit(*MIRROR_EA), _tech(), SPEC)
    assert (round(resistor.metrics["vout_error_v"] * 1e3), round(mirror.metrics["vout_error_v"] * 1e3, 1)) \
        == (151, 7.5)
    assert "vout_error_v" not in mirror.margins
    bounded = size_ldo(_circuit(*MIRROR_EA), _tech(), replace(SPEC, vout_error_max_v=0.018))
    assert bounded.margins["vout_error_v"] == pytest.approx(0.018 - mirror.metrics["vout_error_v"])


def test_the_output_error_needs_an_iv_table():
    result = size_ldo(_circuit(*MIRROR_EA), _tech(), SPEC)
    assert output_error(_circuit(*MIRROR_EA), result.transistors, result.resistors, SPEC,
                        replace(_tech(), iv_table=None), [1.0, 2.0]) is None


def test_an_ldo_with_a_net_past_a_rail_is_turned_away():
    """#472: a sky130 PMOS-input pair at a 0.9 V reference whose gate drive
    would put its tail above the supply."""
    tech = load_tech("sky130")
    spec = load_ldo_spec("examples/ldo_specs/spec_sky130.yaml")
    circuit = _circuit("differential_pair_pmos", "active_load_nmos", "resistor_tail_vdd")
    result = size_ldo(circuit, tech, spec)
    assert not result.bias_feasible
    assert re.fullmatch(r"the net_tail net would sit at 2\.\d\d V, 0\.\d\d V past a rail: "
                        r"a device on it has no headroom", result.warnings[-1])
    assert RAIL_SLACK_V == 0.1


# --- the NMOS pass device (#399) ----------------------------------------------

NMOS_SPEC = load_ldo_spec("examples/ldo_specs/spec_gf180_nmos.yaml")
NMOS_PASS = "ldo_one_stage_ea_nmos_pass"


def test_an_auxiliary_rail_must_be_above_the_input_supply():
    assert (NMOS_SPEC.vdd, NMOS_SPEC.vaux, NMOS_SPEC.ea_vdd) == (1.8, 3.3, 3.3)
    assert SPEC.vaux is None and SPEC.ea_vdd == SPEC.vdd
    with pytest.raises(ValueError, match="auxiliary rail must be above"):
        replace(NMOS_SPEC, vaux=1.5)


def test_an_ldo_without_a_vin_net_leaves_the_auxiliary_rail_out():
    """A PMOS pass device draws from the one supply net, so the whole LDO
    runs from ``vdd``: a spec's ``vaux`` changes nothing about its sizing."""
    without_vaux = replace(NMOS_SPEC, vaux=None)
    pmos_pass = _circuit(*MIRROR_EA)
    sized, expected = (size_ldo(pmos_pass, _tech(), spec) for spec in (NMOS_SPEC, without_vaux))
    assert sized.bias_feasible
    assert (sized.transistors, sized.metrics) == (expected.transistors, expected.metrics)
    assert NMOS_SPEC.without_unused_vaux(has_vin=True) is NMOS_SPEC
    assert NMOS_SPEC.without_unused_vaux(has_vin=False) == without_vaux
    assert SPEC.without_unused_vaux(has_vin=False) is SPEC


def test_an_nmos_follower_sits_one_vgs_above_the_output():
    """Its gate is vout + Vgs, the threshold raised by the body effect, and
    rises with the load; the error amplifier runs from the auxiliary rail."""
    model, circuit = _model(), _circuit(*MIRROR_EA, NMOS_PASS)
    device = pass_device(circuit)
    assert (device.ref, device.type) == ("mn1_pass_device", "nmos")
    p = size_pass_device(model, NMOS_SPEC, device=device)
    assert pass_type(p) == "nmos" and p.vds_sat_v <= VDSAT_FRACTION * NMOS_SPEC.dropout_max_v
    heavy = at_load(model, p, pass_current(NMOS_SPEC, NMOS_SPEC.iload_max))
    expected = (NMOS_SPEC.vout + heavy.vgs_v
                + model.body_vth_shift("nmos", NMOS_SPEC.vout))
    assert gate_level(model, p, NMOS_SPEC.vdd, NMOS_SPEC.iload_max, NMOS_SPEC) == \
        pytest.approx(expected)
    low, high = gate_range(model, p, NMOS_SPEC)
    assert low < high == pytest.approx(expected)
    ea = error_amp_spec(model, p, NMOS_SPEC)
    assert (ea.vdd, ea.vout_level) == (3.3, pytest.approx(expected))


def test_an_nmos_pass_ldo_reads_its_line_regulation_on_vin():
    result = size_ldo(_circuit(*MIRROR_EA, NMOS_PASS), _tech(), NMOS_SPEC)
    assert result.bias_feasible
    assert "mn1_pass_device" in result.transistors and PASS_REF not in result.transistors
    assert input_supply([d for _, d in _circuit(*MIRROR_EA, NMOS_PASS).devices]) == "vin"
    assert input_supply([d for _, d in _circuit(*MIRROR_EA).devices]) == "vdd!"


def test_the_resistor_load_reach_applies_only_where_it_can_be_settled():
    """#476: a PMOS pass device behind a resistor load, on a technology with an
    I–V table.  A GF180 resistor load lifts its output to the rail."""
    resistor = _circuit(*RESISTOR_EA)
    result = size_ldo(resistor, _tech(), SPEC)
    assert round(resistor_load_reach(resistor, result.transistors, result.resistors, SPEC,
                                     _tech()), 2) == 3.3
    mirror = _circuit(*MIRROR_EA)
    result = size_ldo(mirror, _tech(), SPEC)
    assert resistor_load_reach(mirror, result.transistors, result.resistors, SPEC, _tech()) is None
    nmos = _circuit(*RESISTOR_EA, NMOS_PASS)
    result = size_ldo(nmos, _tech(), NMOS_SPEC)
    assert resistor_load_reach(nmos, result.transistors, result.resistors, NMOS_SPEC,
                               _tech()) is None
    assert resistor_load_reach(resistor, result.transistors, result.resistors, SPEC,
                               replace(_tech(), iv_table=None)) is None

