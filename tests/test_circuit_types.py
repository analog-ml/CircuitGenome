"""Circuit types in the designer and the CLI (issue #391).

A design run designs one circuit type, read from its templates or named; its
spec, metric table, best-point criteria and per-candidate evaluation come from
the type's record.  An LDO is sized from its synthesized circuit, so the
netlist commands (``size``, ``optimize``, ``recognize``) refuse its templates.
"""
from __future__ import annotations

import json
from dataclasses import replace

import pytest

from circuitgenome.cli import main
from circuitgenome.designer import design
from circuitgenome.designer import designer as designer_module
from circuitgenome.designer.circuit_types import (
    CIRCUIT_TYPES,
    require_opamp_template,
    type_of,
)
from circuitgenome.designer.designer import (
    _evaluate_bandgap,
    _evaluate_charge_pump,
    _evaluate_sample_hold,
    _evaluate_comparator,
    _evaluate_ldo,
    _evaluate_filter,
    _evaluate_vco,
    _select_templates,
)
from circuitgenome.sizer import SizingSpec
from circuitgenome.sizer.bandgap import (
    BANDGAP_BEST_CRITERIA,
    BANDGAP_METRICS,
    BandgapSpec,
    load_bandgap_spec,
)
from circuitgenome.sizer.charge_pump import (
    CHARGE_PUMP_BEST_CRITERIA,
    CHARGE_PUMP_METRICS,
    ChargePumpSpec,
    load_charge_pump_spec,
)
from circuitgenome.sizer.comparator import (
    COMPARATOR_BEST_CRITERIA,
    COMPARATOR_METRICS,
    ComparatorSpec,
)
from circuitgenome.sizer.ldo import LDO_BEST_CRITERIA, LDO_METRICS, LdoSpec
from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.synthesizer import to_flat_spice
from circuitgenome.synthesizer.loader import CIRCUIT_TYPE_FILES, load_circuit_type
from tests.test_comparator_sizer import SPEC as COMPARATOR_SPEC
from tests.test_comparator_sizer import _circuit as _comparator
from circuitgenome.sizer.filter import (
    FILTER_BEST_CRITERIA,
    FILTER_METRICS,
    FilterSpec,
    load_filter_spec,
)
from circuitgenome.sizer.sample_hold import (
    SAMPLE_HOLD_BEST_CRITERIA,
    SAMPLE_HOLD_METRICS,
    SampleHoldSpec,
    load_sample_hold_spec,
)
from circuitgenome.sizer.vco import VCO_BEST_CRITERIA, VCO_METRICS, VcoSpec
from tests.test_bandgap_sizer import SPEC as BANDGAP_SPEC
from tests.test_charge_pump_sizer import SPEC as PUMP_SPEC
from tests.test_charge_pump_synthesizer import DRAIN, SOURCE
from tests.test_charge_pump_synthesizer import _of as _pumps_of
from tests.test_sample_hold_sizer import FOLDED, MIRROR, RESISTOR, TELESCOPIC
from tests.test_sample_hold_sizer import SPEC as HOLD_SPEC
from tests.test_sample_hold_sizer import _circuit as _sample_hold
from tests.test_sample_hold_sizer import _two_stage as _two_stage_sample_hold
from tests.test_sample_hold_synthesizer import GATE, NMOS, PMOS
from tests.test_bandgap_synthesizer import NMOS_MIRROR, NMOS_TELESCOPIC
from tests.test_bandgap_synthesizer import _circuit as _bandgap
from tests.test_ldo_sizer import MIRROR_EA, PMOS_EA, SPEC, _circuit, _tech
from tests.test_filter_sizer import SPEC as FILTER_SPEC
from tests.test_filter_sizer import _circuit as _filter
from tests.test_vco_sizer import BOTH, BOTH_5, NMOS_ONLY
from tests.test_vco_sizer import SPEC as VCO_SPEC
from tests.test_vco_sizer import _vco

LDO = "ldo_one_stage_ea"
OPAMP_SPEC = SizingSpec(vdd=3.3, vss=0.0, ibias=2e-5, cl=2e-12, gain_min_db=40)
LDO_YAML = ("vdd: 3.3\nvref: 1.2\nvout: 1.8\niload_min: 1.0e-5\niload_max: 5.0e-3\n"
            "cl: 1.0e-6\nesr: 0.1\nibias: 2.0e-5\nloop_gain_min_db: 30\n")


# --- the registry ------------------------------------------------------------

def test_the_designer_knows_every_type_the_synthesizer_builds():
    assert CIRCUIT_TYPES.keys() == CIRCUIT_TYPE_FILES.keys()
    sample_hold = CIRCUIT_TYPES["sample_hold"]
    assert (sample_hold.spec_class, sample_hold.metrics, sample_hold.best_criteria) == \
        (SampleHoldSpec, SAMPLE_HOLD_METRICS, SAMPLE_HOLD_BEST_CRITERIA)
    pump = CIRCUIT_TYPES["charge_pump"]
    assert (pump.spec_class, pump.metrics, pump.best_criteria) == \
        (ChargePumpSpec, CHARGE_PUMP_METRICS, CHARGE_PUMP_BEST_CRITERIA)
    bandgap = CIRCUIT_TYPES["bandgap"]
    assert (bandgap.spec_class, bandgap.metrics, bandgap.best_criteria) == \
        (BandgapSpec, BANDGAP_METRICS, BANDGAP_BEST_CRITERIA)
    filt = CIRCUIT_TYPES["filter"]
    assert (filt.spec_class, filt.metrics, filt.best_criteria) == \
        (FilterSpec, FILTER_METRICS, FILTER_BEST_CRITERIA)
    vco = CIRCUIT_TYPES["vco"]
    assert (vco.spec_class, vco.metrics, vco.best_criteria) == \
        (VcoSpec, VCO_METRICS, VCO_BEST_CRITERIA)
    ldo, comparator = CIRCUIT_TYPES["ldo"], CIRCUIT_TYPES["comparator"]
    assert (ldo.spec_class, ldo.metrics, ldo.best_criteria) == \
        (LdoSpec, LDO_METRICS, LDO_BEST_CRITERIA)
    assert (comparator.spec_class, comparator.metrics, comparator.best_criteria) == \
        (ComparatorSpec, COMPARATOR_METRICS, COMPARATOR_BEST_CRITERIA)


def test_type_of_reads_the_template():
    assert type_of(LDO).name == "ldo"
    assert type_of("strongarm_comparator_buffered").name == "comparator"
    assert type_of("ring_vco_5").name == "vco"
    assert type_of("two_stage_opamp_single_ended").name == "opamp"
    with pytest.raises(ValueError, match="unknown template"):
        type_of("pll_charge_pump")


def test_a_run_designs_one_type():
    ctype, templates = _select_templates(None, "ldo")
    assert (ctype.name, [t.name for t in templates]) == \
        ("ldo", [LDO, "ldo_one_stage_ea_buffered", "ldo_two_stage_ea",
                 "ldo_one_stage_ea_capless", "ldo_one_stage_ea_nmos_pass",
                 "ldo_two_stage_ea_nmos_pass"])
    ctype, templates = _select_templates(None)
    assert ctype.name == "opamp" and len(templates) == len(load_circuit_type("opamp")[1])
    with pytest.raises(ValueError, match="more than one circuit type"):
        _select_templates([LDO, "one_stage_opamp"])
    with pytest.raises(ValueError, match="'ldo' template, not 'opamp'"):
        _select_templates([LDO], "opamp")


def test_a_run_takes_only_its_types_spec(tmp_path):
    ldo, opamp = CIRCUIT_TYPES["ldo"], CIRCUIT_TYPES["opamp"]
    path = tmp_path / "ldo.yaml"
    path.write_text(LDO_YAML, encoding="utf-8")
    assert ldo.spec_for(path).loop_gain_min_db == 30
    with pytest.raises(ValueError, match="needs a LdoSpec, not a SizingSpec"):
        ldo.spec_for(OPAMP_SPEC)
    with pytest.raises(ValueError, match="is not a 'opamp' spec"):
        opamp.spec_for(path)


def test_the_retarget_loop_and_the_knob_search_size_op_amps_and_ldos_only(
        tmp_path, monkeypatch):
    monkeypatch.setattr(designer_module, "ngspice_available", lambda: True)
    with pytest.raises(ValueError, match="the knob search sizes op-amps and LDOs only"):
        design(COMPARATOR_SPEC, tmp_path, templates=["strongarm_comparator"],
               knob_search_budget=10)
    with pytest.raises(ValueError, match="the retarget loop sizes op-amps and LDOs only"):
        design(COMPARATOR_SPEC, tmp_path, templates=["strongarm_comparator"],
               retarget_rounds=2)


def test_netlist_commands_refuse_an_ldo_template():
    with pytest.raises(ValueError, match="needs its recognizer, not yet built"):
        require_opamp_template(LDO)
    with pytest.raises(ValueError, match="is a 'comparator' template"):
        require_opamp_template("strongarm_comparator")
    with pytest.raises(ValueError, match="is a 'vco' template"):
        require_opamp_template("ring_vco_3")
    with pytest.raises(ValueError, match="is a 'filter' template"):
        require_opamp_template("mfb_lowpass_one_stage")
    require_opamp_template("one_stage_opamp")
    require_opamp_template("no_such_template")     # left to the caller's lookup


@pytest.mark.parametrize("argv", [
    ["size", "x.ckt", "--topology", LDO, "--spec", "s.yaml"],
    ["optimize", "x.ckt", "--topology", LDO, "--spec", "s.yaml", "-o", "out"],
    ["recognize", "x.ckt", "--topology", LDO],
], ids=["size", "optimize", "recognize"])
def test_cli_netlist_commands_point_to_design(argv, tmp_path, capsys, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "x.ckt").write_text(to_flat_spice(_circuit(*MIRROR_EA)), encoding="utf-8")
    (tmp_path / "s.yaml").write_text(LDO_YAML, encoding="utf-8")
    monkeypatch.setattr("circuitgenome.designer.single_circuit.ngspice_available",
                        lambda: True)
    with pytest.raises(SystemExit) as stop:
        main(argv)
    assert stop.value.code == 1
    assert "use `circuitgenome design --topology ldo_one_stage_ea`" in capsys.readouterr().err


# --- an LDO candidate --------------------------------------------------------

def _item(variants):
    circuit = _circuit(*variants)
    return 1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit


def test_an_ldo_whose_error_amplifier_cannot_reach_the_gate_is_rejected_before_spice():
    outcome = _evaluate_ldo(_item(PMOS_EA), None, _tech(), SPEC)
    assert outcome.stage == "bias_infeasible"
    assert "turns the pass device down to iload_min" in outcome.detail


def test_an_impossible_dropout_is_a_sizing_failure():
    outcome = _evaluate_ldo(_item(MIRROR_EA), None, _tech(), replace(SPEC, dropout_max_v=0.02))
    assert outcome.stage == "sizing_failed" and "below what" in outcome.detail


def ngspice(test):
    """Mark ``test`` ``spice`` and skip it when ngspice is not on PATH."""
    skip = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
    return pytest.mark.spice(skip(test))


@ngspice
def test_a_measured_ldo_is_judged_by_the_ldo_table():
    accepted = _evaluate_ldo(_item(MIRROR_EA), None, _tech(), SPEC)
    assert accepted.stage == "accepted", accepted.detail
    assert set(accepted.metrics) == {m.key for m in LDO_METRICS}
    assert accepted.ibias_a == SPEC.ibias
    assert accepted.netlist.lstrip().startswith(".subckt")
    missed = _evaluate_ldo(_item(MIRROR_EA), None, _tech(), replace(SPEC, iq_max_a=50e-6))
    assert missed.stage == "spec_failed" and "iq_a" in missed.detail


@ngspice
def test_the_design_margin_covers_the_models_optimism():
    """At a 45° floor the sizer raises the bias until it predicts 45° plus its
    5° design margin; ngspice measures less than predicted, but above 45°, so
    the design is accepted on its measurement."""
    outcome = _evaluate_ldo(_item(MIRROR_EA), None, _tech(),
                            replace(SPEC, phase_margin_min_deg=45))
    assert outcome.stage == "accepted", outcome.detail
    assert 45 <= outcome.metrics["phase_margin_deg"] < 50


@ngspice
def test_design_runs_an_ldo_template(tmp_path):
    """The first two LDOs have PMOS-input error amplifiers, which cannot turn
    the pass device off: both rejected before SPICE, and the report says it
    designed LDOs."""
    report = design(SPEC, tmp_path, templates=[LDO], limit=2)
    stats = report.stats[LDO]
    assert (report.circuit_type, stats.enumerated, stats.bias_infeasible) == ("ldo", 2, 2)
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert data["circuit_type"] == "ldo"


@ngspice
def test_cli_designs_an_ldo(tmp_path, capsys):
    spec = tmp_path / "ldo.yaml"
    spec.write_text(LDO_YAML, encoding="utf-8")
    main(["design", "--all", "--type", "ldo", "--spec", str(spec),
          "-o", str(tmp_path / "out"), "--limit", "2"])
    out = capsys.readouterr().out
    assert "circuit type: ldo" in out and LDO in out


# --- a comparator candidate ---------------------------------------------------

FULL_STRONGARM = ("strongarm_comparator", "differential_pair_nmos",
                  "reset_outputs_and_internal_pmos")
COMPARATOR_YAML = ("vdd: 3.3\nvcm: 1.65\noverdrive_v: 1.0e-3\nf_clk: 1.0e8\n"
                   "t_rise: 1.0e-10\ncl: 2.0e-14\ndelay_max_s: 1.0e-9\nreset_max_s: 1.0e-9\n")


def _comparator_item(variants):
    circuit = _comparator(*variants)
    return 1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit


def test_a_comparator_without_tail_headroom_is_rejected_before_spice():
    outcome = _evaluate_comparator(_comparator_item(FULL_STRONGARM), None, _tech(),
                                   replace(COMPARATOR_SPEC, vcm=0.7))
    assert outcome.stage == "bias_infeasible" and "tail switch" in outcome.detail


def test_an_unreachable_delay_is_a_comparator_sizing_failure():
    outcome = _evaluate_comparator(_comparator_item(FULL_STRONGARM), None, _tech(),
                                   replace(COMPARATOR_SPEC, delay_max_s=50e-12))
    assert outcome.stage == "sizing_failed" and "No tail current" in outcome.detail


@ngspice
def test_a_measured_comparator_is_judged_by_the_comparator_table():
    accepted = _evaluate_comparator(_comparator_item(FULL_STRONGARM), None, _tech(),
                                    replace(COMPARATOR_SPEC, delay_max_s=2e-9,
                                            reset_max_s=2e-9))
    assert accepted.stage == "accepted", accepted.detail
    assert set(accepted.metrics) == {m.key for m in COMPARATOR_METRICS}
    assert accepted.netlist.lstrip().startswith(".subckt")


@ngspice
def test_a_comparator_that_decides_the_wrong_way_fails_whatever_its_metrics():
    """The two-switch reset remembers its last decision: two of four wrong."""
    variants = ("strongarm_comparator", "differential_pair_nmos", "reset_outputs_pmos")
    outcome = _evaluate_comparator(_comparator_item(variants), None, _tech(),
                                   replace(COMPARATOR_SPEC, delay_max_s=2e-9,
                                           reset_max_s=4e-9))
    assert outcome.stage == "spec_failed"
    assert outcome.detail == "decided 2 of 4 decisions the wrong way at ±1 mV"
    assert set(outcome.metrics) == {m.key for m in COMPARATOR_METRICS}


@ngspice
def test_cli_designs_comparators(tmp_path, capsys):
    spec = tmp_path / "comparator.yaml"
    spec.write_text(COMPARATOR_YAML, encoding="utf-8")
    main(["design", "--all", "--type", "comparator", "--spec", str(spec),
          "-o", str(tmp_path / "out"), "--limit", "2"])
    out = capsys.readouterr().out
    assert "circuit type: comparator" in out and "strongarm_comparator" in out
    data = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))
    assert data["circuit_type"] == "comparator"
    assert data["templates"]["strongarm_comparator"]["enumerated"] == 2


# --- a VCO candidate ------------------------------------------------------------

VCO_YAML = ("vdd: 3.3\nvctrl_min: 1.0\nvctrl_max: 3.0\ncl: 1.0e-14\n"
            "f_high_min_hz: 3.0e8\nf_low_max_hz: 5.0e7\n")


def _vco_item(variants):
    circuit = _vco(*variants)
    return 1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit


def test_a_vco_whose_vctrl_min_is_under_threshold_is_rejected_before_spice():
    outcome = _evaluate_vco(_vco_item(BOTH), None, _tech(), replace(VCO_SPEC, vctrl_min=0.5))
    assert outcome.stage == "bias_infeasible" and "starving NMOS" in outcome.detail


def test_an_unreachable_f_low_is_a_vco_sizing_failure():
    outcome = _evaluate_vco(_vco_item(BOTH), None, _tech(), replace(VCO_SPEC, f_low_max_hz=1e6))
    assert outcome.stage == "sizing_failed" and "No starving length" in outcome.detail


def test_a_vco_that_meets_its_spec_is_accepted(monkeypatch):
    """The wiring alone: a measurement that meets the spec is accepted and
    exported."""
    monkeypatch.setattr(designer_module, "simulate_vco", lambda *a: {
        "f_low_hz": 30e6, "f_high_hz": 320e6, "power_w": 8e-4, "not_oscillating": [],
        "notes": []})
    outcome = _evaluate_vco(_vco_item(BOTH), None, _tech(), VCO_SPEC)
    assert outcome.stage == "accepted" and outcome.netlist.lstrip().startswith(".subckt")


@ngspice
def test_a_measured_vco_is_judged_by_the_vco_table():
    """The 5-stage ring starved on both rails meets the spec on its
    measurement, and misses a power bound it exceeds."""
    accepted = _evaluate_vco(_vco_item(BOTH_5), None, _tech(),
                             replace(VCO_SPEC, power_max_w=1.5e-3))
    assert accepted.stage == "accepted", accepted.detail
    assert set(accepted.metrics) == {m.key for m in VCO_METRICS}
    missed = _evaluate_vco(_vco_item(BOTH_5), None, _tech(),
                           replace(VCO_SPEC, power_max_w=5e-4))
    assert missed.stage == "spec_failed" and "power_w" in missed.detail


@ngspice
def test_a_ring_that_does_not_swing_fails_whatever_its_metrics():
    """The 3-stage ring starved on both rails stops short of a rail at
    vctrl_min in ngspice.  The 3-stage NMOS-only ring swings rail to rail at
    no starving length, and the sizer turns it away before the bench."""
    outcome = _evaluate_vco(_vco_item(BOTH), None, _tech(), VCO_SPEC)
    assert outcome.stage == "spec_failed"
    assert outcome.detail == "does not oscillate rail to rail at vctrl = 1 V"
    unsized = _evaluate_vco(_vco_item(NMOS_ONLY), None, _tech(), VCO_SPEC)
    assert unsized.stage == "sizing_failed" and "swing rail to rail" in unsized.detail


@ngspice
def test_cli_designs_vcos(tmp_path, capsys):
    spec = tmp_path / "vco.yaml"
    spec.write_text(VCO_YAML, encoding="utf-8")
    main(["design", "--all", "--type", "vco", "--spec", str(spec),
          "-o", str(tmp_path / "out"), "--limit", "2"])
    out = capsys.readouterr().out
    assert "circuit type: vco" in out and "ring_vco_3" in out
    data = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))
    assert data["circuit_type"] == "vco" and data["templates"]["ring_vco_3"]["enumerated"] == 2


# --- a filter candidate -------------------------------------------------------

FILTER_YAML = ("vdd: 3.3\nf_cutoff_hz: 1.0e+5\nibias: 2.0e-5\ncl: 5.0e-12\n"
               "f_cutoff_error_max: 0.05\nstopband_atten_min_db: 35\n")


def _filter_item(template, two_stage=False):
    circuit = _filter(template, two_stage)
    return 1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit


def test_a_cutoff_no_network_fits_is_a_filter_sizing_failure():
    outcome = _evaluate_filter(_filter_item("sallen_key_lowpass_one_stage"), None, _tech(),
                               replace(FILTER_SPEC, f_cutoff_hz=10.0))
    assert outcome.stage == "sizing_failed" and "makes a 10 Hz cutoff" in outcome.detail


def test_a_filter_that_meets_its_spec_is_accepted_at_the_bias_current_the_sizer_kept(
        monkeypatch):
    """The wiring alone: a measurement that meets the spec is accepted and
    exported, with the bias current the netlist must be run at."""
    monkeypatch.setattr(designer_module, "simulate_filter", lambda *a: {
        "f_cutoff_error": 0.01, "gain_error_db": 0.1, "peaking_db": 0.0,
        "stopband_atten_db": 40.0, "power_w": 5e-4, "notes": []})
    fast = replace(FILTER_SPEC, f_cutoff_hz=1e6, power_max_w=None)
    outcome = _evaluate_filter(_filter_item("sallen_key_lowpass_one_stage"), None, _tech(),
                               fast)
    assert outcome.stage == "accepted" and outcome.netlist.lstrip().startswith(".subckt")
    assert outcome.ibias_a > fast.ibias


def test_the_retarget_loop_and_the_knob_search_refuse_a_filter_run(tmp_path, monkeypatch):
    monkeypatch.setattr(designer_module, "ngspice_available", lambda: True)
    with pytest.raises(ValueError, match="the retarget loop sizes op-amps and LDOs only"):
        design(FILTER_SPEC, tmp_path, templates=["mfb_lowpass_two_stage"], retarget_rounds=2)


@ngspice
def test_a_measured_filter_is_judged_by_the_filter_table():
    """A two-stage Sallen-Key meets the spec on its measurement, and misses a
    power bound it exceeds."""
    item = _filter_item("sallen_key_lowpass_two_stage", True)
    accepted = _evaluate_filter(item, None, _tech(), FILTER_SPEC)
    assert accepted.stage == "accepted", accepted.detail
    assert set(accepted.metrics) == {m.key for m in FILTER_METRICS}
    missed = _evaluate_filter(item, None, _tech(), replace(FILTER_SPEC, power_max_w=1e-4))
    assert missed.stage == "spec_failed" and "power_w" in missed.detail


@ngspice
def test_cli_designs_filters(tmp_path, capsys):
    spec = tmp_path / "filter.yaml"
    spec.write_text(FILTER_YAML, encoding="utf-8")
    main(["design", "--topology", "sallen_key_lowpass_two_stage", "--spec", str(spec),
          "-o", str(tmp_path / "out"), "--limit", "2"])
    out = capsys.readouterr().out
    assert "circuit type: filter" in out and "sallen_key_lowpass_two_stage" in out
    data = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))
    assert data["circuit_type"] == "filter"
    assert data["templates"]["sallen_key_lowpass_two_stage"]["enumerated"] == 2


@ngspice
def test_the_filter_benchmark_accepts_a_two_stage_filter_and_rejects_a_one_stage_one():
    """At 1 MHz within 2 mW a two-stage Sallen-Key filter meets the spec on
    its measurement; a one-stage multiple-feedback filter's op-amp cannot be
    made fast enough inside the power bound."""
    spec = load_filter_spec("examples/filter_specs/spec_gf180.yaml")
    accepted = _evaluate_filter(_filter_item("sallen_key_lowpass_two_stage", True), None,
                                _tech(), spec)
    assert accepted.stage == "accepted", accepted.detail
    missed = _evaluate_filter(_filter_item("mfb_lowpass_one_stage"), None, _tech(), spec)
    assert missed.stage == "spec_failed" and "f_cutoff_error" in missed.detail


@ngspice
@pytest.mark.parametrize("template", ["sallen_key_lowpass_two_stage_buffered",
                                      "mfb_lowpass_two_stage_buffered"])
def test_the_filter_benchmark_accepts_a_buffered_two_stage_filter(template):
    """A filter around a buffered two-stage op-amp (#545) goes through the
    same size, simulate and judge steps, and meets the benchmark."""
    spec = load_filter_spec("examples/filter_specs/spec_gf180.yaml")
    accepted = _evaluate_filter(_filter_item(template, True), None, _tech(), spec)
    assert accepted.stage == "accepted", accepted.detail


def test_a_filter_of_the_other_response_is_a_sizing_failure():
    """A template is a low-pass or a high-pass (#546); a spec for the other
    one turns it away before any sizing."""
    low_pass_spec = FILTER_SPEC
    high_pass_spec = replace(FILTER_SPEC, response="highpass")
    outcome = _evaluate_filter(_filter_item("mfb_highpass_one_stage"), None, _tech(),
                               low_pass_spec)
    assert (outcome.stage, outcome.detail) == (
        "sizing_failed",
        "'mfb_highpass_one_stage' is a high-pass filter; the spec asks for a low-pass.")
    outcome = _evaluate_filter(_filter_item("mfb_lowpass_one_stage"), None, _tech(),
                               high_pass_spec)
    assert outcome.stage == "sizing_failed" and "is a low-pass filter" in outcome.detail
    assert type_of("sallen_key_highpass_two_stage_buffered").name == "filter"


def test_a_run_over_every_filter_template_keeps_the_specs_response():
    """``design --all --type filter`` designs the low-pass templates to a
    low-pass spec and the high-pass ones to a high-pass spec; every other
    type's templates suit any of its specs."""
    filters = CIRCUIT_TYPES["filter"]
    templates = load_circuit_type("filter")[1]
    high_pass_spec = replace(FILTER_SPEC, response="highpass")
    low = [t.name for t in templates if filters.suits(t, FILTER_SPEC)]
    high = [t.name for t in templates if filters.suits(t, high_pass_spec)]
    assert len(low) == len(high) == 6 and not set(low) & set(high)
    assert all("lowpass" in name for name in low)
    assert all("highpass" in name for name in high)
    ldo = load_circuit_type("ldo")[1][0]
    assert CIRCUIT_TYPES["ldo"].suits(ldo, None)


@ngspice
def test_the_high_pass_benchmark_accepts_a_two_stage_filter_and_rejects_a_one_stage_one():
    """At 300 kHz within 2 mW a two-stage multiple-feedback high-pass meets
    the spec on its measurement; a one-stage op-amp cannot be made fast
    enough for the passband inside the power bound, so it is sized inside
    the bound and misses the response."""
    spec = load_filter_spec("examples/filter_specs/spec_gf180_highpass.yaml")
    accepted = _evaluate_filter(_filter_item("mfb_highpass_two_stage", True), None,
                                _tech(), spec)
    assert accepted.stage == "accepted", accepted.detail
    missed = _evaluate_filter(_filter_item("mfb_highpass_one_stage"), None, _tech(), spec)
    assert missed.stage == "spec_failed" and "f_cutoff_error" in missed.detail
    assert "power_w" not in missed.detail and missed.metrics["power_w"] <= spec.power_max_w


# --- a bandgap candidate ------------------------------------------------------

BANDGAP_YAML = ("vdd: 3.3\nibias: 1.0e-5\ncl: 1.0e-12\nvref_error_max_v: 0.02\n"
                "temp_drift_max_ppm_per_c: 50\nline_reg_max_v_per_v: 0.005\n")
BANDGAP_MEASURED = {"vref_error_v": 0.008, "temp_drift_ppm_per_c": 20.0,
                    "line_reg_v_per_v": 0.001, "psrr_db": 60.0, "supply_current_a": 1e-4,
                    "phase_margin_deg": 55.0, "started": True, "notes": []}


def _bandgap_item(variants):
    circuit = _bandgap(variants)
    return 1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit


def test_a_bandgap_that_meets_its_spec_is_accepted_with_its_pnp_count(monkeypatch):
    """The wiring alone: a measurement that meets the spec is accepted, and
    the exported netlist carries the PNP group's count."""
    monkeypatch.setattr(designer_module, "simulate_bandgap", lambda *a: BANDGAP_MEASURED)
    outcome = _evaluate_bandgap(_bandgap_item(NMOS_TELESCOPIC), None, _tech(), BANDGAP_SPEC)
    assert outcome.stage == "accepted" and outcome.netlist.lstrip().startswith(".subckt")
    assert "q2_pnp_core gnd! gnd! pnp_core_e2 pnp m=8" in outcome.netlist
    assert set(outcome.metrics) == {m.key for m in BANDGAP_METRICS}


def test_a_spec_the_pnp_table_does_not_cover_is_a_bandgap_sizing_failure():
    outcome = _evaluate_bandgap(_bandgap_item(NMOS_TELESCOPIC), None, _tech(),
                                replace(BANDGAP_SPEC, ibias=50e-9))
    assert outcome.stage == "sizing_failed"
    assert "6.25e-09 A a device at 27 °C is outside it" in outcome.detail


def test_a_bandgap_that_does_not_start_up_fails_whatever_else_was_read(monkeypatch):
    monkeypatch.setattr(designer_module, "simulate_bandgap", lambda *a: {
        **dict.fromkeys(BANDGAP_MEASURED), "started": False, "notes": ["does not start up"]})
    outcome = _evaluate_bandgap(_bandgap_item(NMOS_TELESCOPIC), None, _tech(), BANDGAP_SPEC)
    assert (outcome.stage, outcome.detail) == ("spec_failed", "does not start up")
    assert outcome.netlist == ""


def test_a_bandgap_whose_start_up_run_gave_no_result_is_unverified(monkeypatch):
    """Nothing is known about it, so it is neither failed nor accepted, even
    under a spec that bounds no metric."""
    note = "start-up not simulated: ngspice gave no result"
    monkeypatch.setattr(designer_module, "simulate_bandgap", lambda *a: {
        **dict.fromkeys(BANDGAP_MEASURED), "started": None, "notes": [note]})
    unbounded = BandgapSpec(vdd=3.3, ibias=10e-6, cl=1e-12)
    for spec in (BANDGAP_SPEC, unbounded):
        outcome = _evaluate_bandgap(_bandgap_item(NMOS_TELESCOPIC), None, _tech(), spec)
        assert (outcome.stage, outcome.detail, outcome.netlist) == ("unverified", note, "")


def test_a_bandgaps_measurement_decides_where_the_op_amps_bias_check_doubts(monkeypatch):
    """An NMOS pair on a cascode tail fails the op-amp sizer's own headroom
    check at a PNP's voltage; the bandgap is measured all the same."""
    monkeypatch.setattr(designer_module, "simulate_bandgap", lambda *a: BANDGAP_MEASURED)
    cascode_tail = {**NMOS_TELESCOPIC, "tail_current": "cascode_current_mirror_tail_nmos"}
    assert not designer_module.size_bandgap(_bandgap(cascode_tail), _tech(),
                                            BANDGAP_SPEC).bias_feasible
    assert _evaluate_bandgap(_bandgap_item(cascode_tail), None, _tech(),
                             BANDGAP_SPEC).stage == "accepted"


def test_the_retarget_loop_and_the_knob_search_refuse_a_bandgap_run(tmp_path, monkeypatch):
    monkeypatch.setattr(designer_module, "ngspice_available", lambda: True)
    with pytest.raises(ValueError, match="the retarget loop sizes op-amps and LDOs only"):
        design(BANDGAP_SPEC, tmp_path, templates=["bandgap_one_stage_ea"], retarget_rounds=2)


@ngspice
def test_a_measured_bandgap_is_judged_by_the_bandgap_table():
    """A wide-swing telescopic bandgap meets the spec on its measurement, and
    misses a drift bound below what it measures; a resistor-load one does
    not start up."""
    item = _bandgap_item(NMOS_TELESCOPIC)
    accepted = _evaluate_bandgap(item, None, _tech(), BANDGAP_SPEC)
    assert accepted.stage == "accepted", accepted.detail
    missed = _evaluate_bandgap(item, None, _tech(),
                               replace(BANDGAP_SPEC, temp_drift_max_ppm_per_c=10.0))
    assert missed.stage == "spec_failed" and "temp_drift_ppm_per_c" in missed.detail
    dead = _evaluate_bandgap(_bandgap_item({**NMOS_MIRROR, "load": "resistor_load_vdd"}),
                             None, _tech(), BANDGAP_SPEC)
    assert (dead.stage, dead.detail) == ("spec_failed", "does not start up")


@ngspice
def test_cli_designs_bandgaps(tmp_path, capsys):
    spec = tmp_path / "bandgap.yaml"
    spec.write_text(BANDGAP_YAML, encoding="utf-8")
    main(["design", "--all", "--type", "bandgap", "--spec", str(spec),
          "-o", str(tmp_path / "out"), "--limit", "2"])
    out = capsys.readouterr().out
    assert "circuit type: bandgap" in out and "bandgap_one_stage_ea" in out
    data = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))
    assert data["circuit_type"] == "bandgap"
    assert data["templates"]["bandgap_one_stage_ea"]["enumerated"] == 2


@ngspice
def test_the_bandgap_benchmark_accepts_a_cascode_bandgap_and_rejects_a_mirror_one():
    """At 50 ppm/°C a wide-swing telescopic op-amp's bandgap meets the spec
    on its measurement (18 ppm/°C); a plain mirror's drifts 61 ppm/°C, which
    the prediction, the PNP's 8.7 alone, does not see."""
    spec = load_bandgap_spec("examples/bandgap_specs/spec_gf180.yaml")
    degenerated = {"input_pair": "differential_pair_nmos_degenerated"}
    accepted = _evaluate_bandgap(_bandgap_item({**NMOS_TELESCOPIC, **degenerated}), None,
                                 _tech(), spec)
    assert accepted.stage == "accepted", accepted.detail
    mirror = {**NMOS_MIRROR, **degenerated,
              "tail_current": "cascode_current_mirror_tail_nmos"}
    missed = _evaluate_bandgap(_bandgap_item(mirror), None, _tech(), spec)
    assert missed.stage == "spec_failed" and "temp_drift_ppm_per_c" in missed.detail
    assert missed.metrics["temp_drift_ppm_per_c"] == pytest.approx(61.0, abs=5.0)



# --- a charge pump candidate --------------------------------------------------

PUMP_YAML = ("vdd: 3.3\nibias: 1.0e-5\nicp: 5.0e-5\nvout_min: 0.5\nvout_max: 2.8\n"
             "t_pulse: 1.0e-7\ncurrent_error_max: 0.05\npulse_charge_error_max: 0.08\n")
PUMP_MEASURED = {"current_error": 0.02, "current_mismatch": 0.01, "pulse_charge_error": 0.04,
                 "net_charge_c": 1e-13, "power_w": 2.3e-4, "notes": []}


def _pump_item(template: str, cascodes: int = 2):
    """One charge pump as the designer hands it to its evaluate function.

    :param template: the pump's template.
    :param cascodes: how many of its two current sources have a cascode.
    """
    circuit = next(c for c in _pumps_of(template)
                   if sum("cascode" in c.variant_map[s].name
                          for s in ("up_source", "down_sink")) == cascodes)
    return 1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit


def test_a_charge_pump_that_meets_its_spec_is_accepted(monkeypatch):
    """The wiring alone: a measurement that meets the spec is accepted, and
    the exported netlist is sized."""
    monkeypatch.setattr(designer_module, "simulate_charge_pump", lambda *a: PUMP_MEASURED)
    outcome = _evaluate_charge_pump(_pump_item(SOURCE), None, _tech(), PUMP_SPEC)
    assert outcome.stage == "accepted" and outcome.netlist.lstrip().startswith(".subckt")
    assert "W=5.00000u L=0.28000u" in outcome.netlist           # a switch
    assert set(outcome.metrics) == {m.key for m in CHARGE_PUMP_METRICS}


def test_a_charge_pump_is_judged_on_the_metrics_its_sizer_does_not_predict(monkeypatch):
    monkeypatch.setattr(designer_module, "simulate_charge_pump",
                        lambda *a: {**PUMP_MEASURED, "pulse_charge_error": 0.6})
    spec = replace(PUMP_SPEC, pulse_charge_error_max=0.1)
    outcome = _evaluate_charge_pump(_pump_item(DRAIN), None, _tech(), spec)
    assert outcome.stage == "spec_failed" and "pulse_charge_error" in outcome.detail


def test_a_charge_pump_with_no_room_for_a_branch_fails_sizing_and_says_which(monkeypatch):
    monkeypatch.setattr(designer_module, "simulate_charge_pump",
                        lambda *a: pytest.fail("an unsized pump was simulated"))
    outcome = _evaluate_charge_pump(_pump_item(DRAIN), None, _tech(),
                                    replace(PUMP_SPEC, vout_max=3.15))
    assert outcome.stage == "sizing_failed" and outcome.detail.startswith("up_source: 0.15 V")


def test_the_retarget_loop_and_the_knob_search_refuse_a_charge_pump_run(tmp_path, monkeypatch):
    monkeypatch.setattr(designer_module, "ngspice_available", lambda: True)
    with pytest.raises(ValueError, match="the retarget loop sizes op-amps and LDOs only"):
        design(PUMP_SPEC, tmp_path, templates=[DRAIN], retarget_rounds=2)


@ngspice
def test_a_measured_charge_pump_is_judged_by_the_charge_pump_table():
    """A cascode pump meets a 5 % mismatch bound on its measurement and misses
    a pulse charge bound at 10 ns, where its inner nodes' charge is a large
    share of the pulse's."""
    item = _pump_item(SOURCE)
    accepted = _evaluate_charge_pump(item, None, _tech(), PUMP_SPEC)
    assert accepted.stage == "accepted", accepted.detail
    missed = _evaluate_charge_pump(item, None, _tech(),
                                   replace(PUMP_SPEC, pulse_charge_error_max=0.1))
    assert missed.stage == "spec_failed" and missed.detail.endswith("pulse_charge_error")


@ngspice
def test_cli_designs_charge_pumps(tmp_path, capsys):
    spec = tmp_path / "pump.yaml"
    spec.write_text(PUMP_YAML, encoding="utf-8")
    main(["design", "--all", "--type", "charge_pump", "--spec", str(spec),
          "-o", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert "circuit type: charge_pump" in out and SOURCE in out
    data = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))
    assert data["circuit_type"] == "charge_pump"
    assert {t: data["templates"][t]["enumerated"] for t in (DRAIN, SOURCE)} == \
        {DRAIN: 4, SOURCE: 4}
    assert data["templates"][SOURCE]["accepted"] >= 1


@ngspice
def test_docs_the_charge_pump_benchmark_accepts_four_of_eight():
    """The page's account of the benchmark: the two pumps with a plain mirror
    in both branches miss the mismatch bound, the two drain-switched pumps
    with a cascode up source miss the pulse charge and the net charge, and
    the pulse charge error is 6.9 / 10.6 % drain-switched and 3.6 / 5.3 %
    source-switched."""
    spec = load_charge_pump_spec("examples/charge_pump_specs/spec_gf180.yaml")
    outcomes = {}
    for template in (DRAIN, SOURCE):
        for circuit in _pumps_of(template):
            item = 1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit
            cascodes = tuple("cascode" in circuit.variant_map[s].name
                             for s in ("up_source", "down_sink"))
            outcomes[template, cascodes] = _evaluate_charge_pump(item, None, _tech(), spec)
    accepted = {key for key, outcome in outcomes.items() if outcome.stage == "accepted"}
    assert accepted == {(DRAIN, (False, True)), (SOURCE, (False, True)),
                        (SOURCE, (True, False)), (SOURCE, (True, True))}
    for template in (DRAIN, SOURCE):
        assert outcomes[template, (False, False)].detail == "missed spec(s): current_mismatch"
    for down in (False, True):
        assert outcomes[DRAIN, (True, down)].detail == \
            "missed spec(s): net_charge_c, pulse_charge_error"
    pulse = {key: round(100 * outcome.metrics["pulse_charge_error"], 1)
             for key, outcome in outcomes.items()}
    assert {pulse[DRAIN, (False, False)], pulse[DRAIN, (True, False)]} == {6.9, 10.6}
    assert {pulse[SOURCE, (False, False)], pulse[SOURCE, (True, False)]} == {3.6, 5.3}
    net = [outcome.metrics["net_charge_c"] for outcome in outcomes.values()]
    assert (round(min(net) * 1e15), round(max(net) * 1e15)) == (160, 382)


# --- a sample-and-hold candidate ----------------------------------------------

HOLD_YAML = ("vdd: 3.3\nibias: 2.0e-5\ncl: 1.0e-12\nvin_min: 1.3\nvin_max: 2.0\n"
             "t_track: 1.0e-6\nt_hold: 1.0e-6\nsettle_tol: 1.0e-3\n"
             "acquisition_time_max_s: 3.0e-7\ntracking_error_max_v: 5.0e-3\n")
HOLD_MEASURED = {"acquisition_time_s": 8e-8, "pedestal_v": 7e-4, "tracking_error_v": 1e-4,
                 "power_w": 5.4e-4, "notes": []}
SAMPLE_HOLD = "sample_hold_one_stage_buffer"


def _sample_hold_item(switch: str = GATE, load: str = FOLDED):
    """One sample-and-hold as the designer hands it to its evaluate function."""
    circuit = _sample_hold(switch, load)
    return 1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit


def test_a_sample_hold_that_meets_its_spec_is_accepted_with_its_hold_capacitor(monkeypatch):
    """The wiring alone: a measurement that meets the spec is accepted, and
    the exported netlist carries the hold capacitor the sizer chose."""
    monkeypatch.setattr(designer_module, "simulate_sample_hold", lambda *a: HOLD_MEASURED)
    outcome = _evaluate_sample_hold(_sample_hold_item(), None, _tech(), HOLD_SPEC)
    assert outcome.stage == "accepted" and outcome.netlist.lstrip().startswith(".subckt")
    assert "c1_hold_capacitor net_hold gnd! 0.5000p" in outcome.netlist
    assert set(outcome.metrics) == {m.key for m in SAMPLE_HOLD_METRICS}


def test_a_sample_hold_that_does_not_settle_fails_whatever_else_was_read(monkeypatch):
    """An output still moving as the track phase ends has no acquisition
    time; that is a failure, with or without an acquisition bound."""
    monkeypatch.setattr(designer_module, "simulate_sample_hold", lambda *a: {
        **HOLD_MEASURED, "acquisition_time_s": None,
        "notes": ["Acquisition time not measured"]})
    for spec in (HOLD_SPEC, replace(HOLD_SPEC, acquisition_time_max_s=None)):
        outcome = _evaluate_sample_hold(_sample_hold_item(), None, _tech(), spec)
        assert (outcome.stage, outcome.detail) == \
            ("spec_failed", "does not settle within the track phase")
        assert outcome.netlist == ""


def test_a_run_that_fails_is_unverified_and_not_a_failure_to_settle(monkeypatch):
    monkeypatch.setattr(designer_module, "simulate_sample_hold", lambda *a: {
        **dict.fromkeys(HOLD_MEASURED), "notes": ["not measured"]})
    outcome = _evaluate_sample_hold(_sample_hold_item(), None, _tech(), HOLD_SPEC)
    assert outcome.stage == "unverified"


def test_the_retarget_loop_and_the_knob_search_refuse_a_sample_hold_run(tmp_path, monkeypatch):
    monkeypatch.setattr(designer_module, "ngspice_available", lambda: True)
    with pytest.raises(ValueError, match="the retarget loop sizes op-amps and LDOs only"):
        design(HOLD_SPEC, tmp_path, templates=[SAMPLE_HOLD], retarget_rounds=2)


@ngspice
def test_a_measured_sample_hold_is_judged_by_the_sample_hold_table():
    """A folded-cascode follower behind an NMOS switch meets the spec on its
    measurement; a resistor-load follower rests 51 mV off its input."""
    accepted = _evaluate_sample_hold(_sample_hold_item(NMOS, FOLDED), None, _tech(), HOLD_SPEC)
    assert accepted.stage == "accepted", accepted.detail
    missed = _evaluate_sample_hold(_sample_hold_item(GATE, RESISTOR), None, _tech(), HOLD_SPEC)
    assert missed.stage == "spec_failed" and "tracking_error_v" in missed.detail
    assert missed.metrics["tracking_error_v"] == pytest.approx(51e-3, abs=2e-3)


@ngspice
def test_cli_designs_sample_holds(tmp_path, capsys):
    spec = tmp_path / "sample_hold.yaml"
    spec.write_text(HOLD_YAML, encoding="utf-8")
    main(["design", "--all", "--type", "sample_hold", "--spec", str(spec),
          "-o", str(tmp_path / "out"), "--limit", "4"])
    out = capsys.readouterr().out
    assert "circuit type: sample_hold" in out and SAMPLE_HOLD in out
    data = json.loads((tmp_path / "out" / "report.json").read_text(encoding="utf-8"))
    assert data["circuit_type"] == "sample_hold"
    assert data["templates"][SAMPLE_HOLD]["enumerated"] == 4


@ngspice
def test_the_sample_hold_benchmark_separates_followers_and_switches():
    """At the benchmark a folded-cascode and a mirror-load follower pass
    behind an NMOS switch or a transmission gate; a PMOS switch misses the
    pedestal, a telescopic follower the acquisition time, and a
    resistor-load one the tracking error as well."""
    spec = load_sample_hold_spec("examples/sample_hold_specs/spec_gf180.yaml")

    def outcome(switch, load):
        return _evaluate_sample_hold(_sample_hold_item(switch, load), None, _tech(), spec)

    for switch, load in ((NMOS, FOLDED), (GATE, FOLDED), (GATE, MIRROR)):
        accepted = outcome(switch, load)
        assert accepted.stage == "accepted", (switch, load, accepted.detail)
    assert outcome(PMOS, FOLDED).detail == "missed spec(s): pedestal_v"
    assert outcome(GATE, TELESCOPIC).detail == "missed spec(s): acquisition_time_s"
    assert outcome(GATE, RESISTOR).detail == \
        "missed spec(s): acquisition_time_s, tracking_error_v"


@ngspice
def test_the_sample_hold_benchmark_takes_two_stage_followers_within_its_power():
    """A two-stage follower (#547) with a mirror load passes behind an NMOS
    switch or a transmission gate.  A cascode first stage adds 0.13 mW of
    bias legs and misses the 0.6 mW bound, a PMOS switch misses the
    pedestal, and a resistor load rests 0.1 V off its input."""
    spec = load_sample_hold_spec("examples/sample_hold_specs/spec_gf180.yaml")

    def outcome(switch, load):
        circuit = _two_stage_sample_hold(switch, load)
        item = 1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit
        return _evaluate_sample_hold(item, None, _tech(), spec)

    for switch in (NMOS, GATE):
        accepted = outcome(switch, MIRROR)
        assert accepted.stage == "accepted", (switch, accepted.detail)
        assert "c1_compensation " in accepted.netlist
    assert outcome(GATE, TELESCOPIC).detail == "missed spec(s): power_w"
    assert outcome(PMOS, MIRROR).detail == "missed spec(s): pedestal_v"
    assert outcome(GATE, RESISTOR).detail == "missed spec(s): tracking_error_v"

