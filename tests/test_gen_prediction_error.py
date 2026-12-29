"""Tests for scripts/gen_prediction_error.py — the fast, SPICE-free parts.

The ``run`` command itself (hours of ngspice) is exercised by regenerating
the docs page, not here.
"""
import csv
import importlib.util
import json
import sys
from pathlib import Path

import pytest

from circuitgenome.sizer.bandgap import BANDGAP_METRICS
from circuitgenome.sizer.charge_pump import CHARGE_PUMP_METRICS
from circuitgenome.sizer.filter import FILTER_METRICS
from circuitgenome.sizer.sample_hold import SAMPLE_HOLD_METRICS

_TOOL = Path(__file__).resolve().parent.parent / "scripts" / "gen_prediction_error.py"
_spec = importlib.util.spec_from_file_location("gen_prediction_error", _TOOL)
pe = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = pe  # its dataclass looks its module up there
_spec.loader.exec_module(pe)


def _row(template="one_stage_opamp", index=1, outcome="simulated",
         open_loop_measurable=True, pred=None, meas=None):
    row = {"template": template, "index": index, "variants": "load=x;tail=y",
           "outcome": outcome, "open_loop_measurable": open_loop_measurable}
    for k in pe.METRICS:
        row[f"pred_{k}"] = (pred or {}).get(k)
        row[f"meas_{k}"] = (meas or {}).get(k)
    return row


def test_evaluate_reads_the_sizing_result_without_error(monkeypatch):
    """``_evaluate`` records any exception as an ``error`` row, so a renamed
    ``SizingResult`` field would silently empty the whole sample."""
    import circuitgenome.sizer as sizer
    from circuitgenome.synthesizer import enumerate_circuits, to_flat_spice
    from circuitgenome.synthesizer.loader import load_modules, load_topologies

    monkeypatch.setattr(sizer, "check_bias_soundness", lambda *a: (True, None))
    monkeypatch.setattr(sizer, "simulate_metrics", lambda *a: {})
    topology = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    circuit = next(enumerate_circuits(topology, load_modules()))
    row = pe._evaluate(topology.name, 1, to_flat_spice(circuit, name="c1"), {},
                       topology, sizer.load_tech(pe.TECH),
                       sizer.load_spec(pe.ROOT / pe.SPEC))
    assert row["outcome"] == "simulated", row["detail"]
    assert row["open_loop_measurable"] in (True, False)


def test_sample_is_deterministic_sorted_and_per_template():
    a = pe.sample_indices(1000, 10, seed=0, template="t1")
    assert a == pe.sample_indices(1000, 10, seed=0, template="t1")
    assert a == sorted(a) and len(set(a)) == 10
    assert all(1 <= i <= 1000 for i in a)
    assert a != pe.sample_indices(1000, 10, seed=0, template="t2")
    assert a != pe.sample_indices(1000, 10, seed=1, template="t1")


def test_small_template_is_taken_whole():
    assert pe.sample_indices(54, 100, seed=0, template="t") == list(range(1, 55))


def test_prediction_error_is_measured_minus_predicted():
    assert pe.prediction_error("gain_db", 80.0, 74.0) == pytest.approx(-6.0)
    assert pe.prediction_error("phase_margin_deg", 60.0, 65.0) == pytest.approx(5.0)
    # Decade-spanning metrics are relative, in percent of the prediction.
    assert pe.prediction_error("gbw_hz", 2e6, 1e6) == pytest.approx(-50.0)
    assert pe.prediction_error("power_w", 0.0, 1e-3) is None


def test_error_of_excludes_unsimulated_and_missing_pairs():
    pair = {"gain_db": 80.0}
    assert pe.error_of(_row(pred=pair, meas={"gain_db": 70.0}), "gain_db") == -10.0
    assert pe.error_of(_row(outcome="bias_infeasible_sizer", pred=pair,
                            meas={"gain_db": 70.0}), "gain_db") is None
    assert pe.error_of(_row(pred=pair), "gain_db") is None


def test_open_loop_ceiling_only_drops_gain_gbw_and_phase_margin():
    row = _row(open_loop_measurable=False,
               pred={"gain_db": 130.0, "gbw_hz": 1e6, "slew_rate_vps": 1e6},
               meas={"gain_db": 0.0, "gbw_hz": 1e3, "slew_rate_vps": 2e6})
    assert pe.error_of(row, "gain_db") is None
    assert pe.error_of(row, "gbw_hz") is None
    assert pe.error_of(row, "slew_rate_vps") == pytest.approx(100.0)


def test_fully_differential_cmrr_and_psrr_count():
    """Since #261 the FD bench measures CMRR/PSRR from PDK device mismatch,
    so an FD row's rejection is a real measurement, like a single-ended one."""
    pair = dict(pred={"cmrr_db": 40.0, "gain_db": 80.0},
                meas={"cmrr_db": 95.0, "gain_db": 78.0})
    fd = _row(template="two_stage_opamp_fully_differential", **pair)
    se = _row(template="two_stage_opamp_single_ended", **pair)
    assert pe.error_of(fd, "cmrr_db") == pytest.approx(55.0)
    assert pe.error_of(fd, "gain_db") == pytest.approx(-2.0)
    assert pe.error_of(se, "cmrr_db") == pytest.approx(55.0)


def test_stats_median_spread_and_signed_worst():
    st = pe.stats([-10.0, 1.0, 2.0, 3.0, 4.0])
    assert st["n"] == 5
    assert st["median"] == 2.0
    assert st["p10"] == pytest.approx(-5.6)
    assert st["p90"] == pytest.approx(3.6)
    assert st["worst"] == -10.0
    assert pe.stats([]) is None


def test_coverage_counts_every_outcome():
    rows = [_row(pred={"gain_db": 1.0}), _row(open_loop_measurable=False),
            _row(outcome="sizing_failed"), _row(outcome="bias_infeasible_spice")]
    c = pe.coverage(rows)
    assert c["sampled"] == 4 and c["simulated"] == 2
    assert c["sizing_failed"] == 1 and c["bias_infeasible_spice"] == 1
    assert c["no_predicted_gain"] == 1 and c["above_ceiling"] == 1


def test_render_round_trips_csv_into_tables_figures_and_explorer(tmp_path):
    pytest.importorskip("matplotlib")
    results = tmp_path / "prediction_error" / "results"
    results.mkdir(parents=True)
    rows = [_row(index=i, pred={"gain_db": 80.0, "gbw_hz": 1e6},
                 meas={"gain_db": 80.0 - i, "gbw_hz": 1.1e6})
            for i in (1, 2, 3)]
    rows.append(_row(index=4, outcome="sizing_failed"))
    with (results / "one_stage_opamp.csv").open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=pe.COLUMNS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    info = {"tech": "gf180mcu", "spec": "spec.yaml", "n_per_template": 4,
            "seed": 0, "commit": "abc1234", "ngspice": "ngspice-44.2",
            "date": "2026-10-07"}
    run_info = tmp_path / "prediction_error" / "run.json"
    run_info.write_text(json.dumps(info), encoding="utf-8")
    tables = tmp_path / "prediction_error" / "tables.inc"
    explorer = tmp_path / "_extra" / "explorer" / "index.html"

    pe.render(results, tables, explorer, run_info, docs=tmp_path)

    text = tables.read_text(encoding="utf-8")
    assert text.startswith(".. DO NOT EDIT")
    assert "commit ``abc1234``" in text
    assert ".. image:: prediction_error/gain_db.svg" in text
    # gain errors -1, -2, -3 dB → median -2.0, worst -3.0; GBW +10 %.
    assert "     - -2.0\n" in text and "     - -3.0\n" in text
    assert "     - +10.0\n" in text
    for k in pe.METRICS:
        assert (tmp_path / "prediction_error" / f"{k}.svg").exists()
    html = explorer.read_text(encoding="utf-8")
    data = json.loads(html.split("const D = ", 1)[1].split(";\n", 1)[0])
    assert len(data["points"]["gain_db"]) == 3
    assert data["points"]["gain_db"][0][:2] == ["one_stage_opamp", 1]


def test_a_fractions_error_is_in_percentage_points():
    """The filter's cutoff error is a fraction of the cutoff: 0.047 predicted
    and 0.050 measured differ by 0.3 points, shown to two decimals."""
    metrics = pe.FILTER_METRICS
    assert pe.prediction_error("f_cutoff_error", 0.047, 0.050, metrics) == pytest.approx(0.3)
    assert pe._fmt("f_cutoff_error", 0.3, metrics) == "+0.30"
    assert pe.prediction_error("stopband_atten_db", 40.0, 39.2, metrics) == pytest.approx(-0.8)
    assert pe.prediction_error("power_w", 1e-3, 1.02e-3, metrics) == pytest.approx(2.0)


def test_the_filter_profile_reads_the_filter_benchmark():
    profile = pe.PROFILES["filter"]
    assert list(profile.metrics) == [m.key for m in FILTER_METRICS]
    assert [label for label, _, _ in profile.metrics.values()] == \
        [m.label for m in FILTER_METRICS]
    spec = profile.load_spec(pe.ROOT / profile.spec)
    assert (spec.f_cutoff_hz, spec.power_max_w) == (1e6, 2e-3)
    assert profile.data_dir == pe.DATA_DIR / "filter"


def test_the_filter_profiles_split_the_templates_by_response():
    """The low-pass benchmark samples the low-pass templates and the
    high-pass benchmark (#546) the high-pass ones: the sizer turns away a
    template of the other response."""
    from circuitgenome.synthesizer.loader import load_circuit_type
    templates = load_circuit_type("filter")[1]
    names = [t.name for t in templates]
    low, high = pe.PROFILES["filter"], pe.PROFILES["filter-highpass"]
    in_low = [t.name for t in templates if low.templates(t)]
    in_high = [t.name for t in templates if high.templates(t)]
    assert in_low == [n for n in names if "lowpass" in n]
    assert in_high == [n for n in names if "highpass" in n]
    assert len(in_low) == 6 == len(in_high)
    spec = high.load_spec(pe.ROOT / high.spec)
    assert (spec.response, spec.f_cutoff_hz, spec.passband_hz, spec.stopband_hz) == \
        ("highpass", 3e5, 3e6, pytest.approx(3e4))
    assert high.data_dir == pe.DATA_DIR / "filter_highpass"
    assert pe.PROFILES["opamp"].templates(load_circuit_type("opamp")[1][0])


def test_the_bandgap_profile_reads_the_bandgap_benchmark():
    """Its six metrics under the sizer's own labels, and a bandgap that does
    not start up as an outcome of its own, counted but never paired."""
    profile = pe.PROFILES["bandgap"]
    assert list(profile.metrics) == [m.key for m in BANDGAP_METRICS]
    assert [label for label, _, _ in profile.metrics.values()] == \
        [m.label for m in BANDGAP_METRICS]
    assert profile.spec == "examples/bandgap_specs/spec_gf180.yaml"
    assert profile.load_spec(pe.ROOT / profile.spec).temp_drift_max_ppm_per_c == 50
    assert profile.data_dir == pe.DATA_DIR / "bandgap"
    assert "no_startup" in profile.outcomes
    assert ("no_startup", "Did not start") in profile.coverage_columns


def test_the_bandgap_snapshot_has_thirty_rows_and_six_that_did_not_start():
    profile = pe.PROFILES["bandgap"]
    rows = pe.load_rows(profile.data_dir / "results", profile.metrics)
    outcomes = [r["outcome"] for r in rows]
    assert (len(rows), outcomes.count("simulated"), outcomes.count("no_startup")) == \
        (30, 24, 6)


@pytest.mark.parametrize("started, notes, outcome", [
    (False, ["does not start up"], "no_startup"),
    (None, ["start-up not simulated: ngspice gave no result"], "error")])
def test_a_failed_start_up_run_is_an_error_row_not_a_bandgap_that_did_not_start(
        monkeypatch, started, notes, outcome):
    """``no_startup`` is a finding about the circuit; a run that gave no
    result is not one, and must not be counted with it."""
    import circuitgenome.sizer.bandgap as bandgap
    from circuitgenome.synthesizer import to_flat_spice
    from tests.test_bandgap_sizer import SPEC, TECH
    from tests.test_bandgap_synthesizer import NMOS_TELESCOPIC, _circuit

    monkeypatch.setattr(bandgap, "simulate_bandgap",
                        lambda *a: {"started": started, "notes": notes})
    circuit = _circuit(NMOS_TELESCOPIC)
    row = pe._evaluate_bandgap("bandgap_one_stage_ea", 1, to_flat_spice(circuit), {},
                               circuit, TECH, SPEC)
    assert (row["outcome"], row["detail"]) == (outcome, notes[0])


def test_the_charge_pump_profile_reads_the_three_metrics_the_sizer_predicts():
    """The two pulse-charge metrics are measured only, so the profile has no
    error to take for them."""
    profile = pe.PROFILES["charge_pump"]
    labels = {m.key: m.label for m in CHARGE_PUMP_METRICS}
    assert list(profile.metrics) == ["current_error", "current_mismatch", "power_w"]
    assert [label for label, _, _ in profile.metrics.values()] == \
        [labels[key] for key in profile.metrics]
    assert profile.spec == "examples/charge_pump_specs/spec_gf180.yaml"
    assert profile.load_spec(pe.ROOT / profile.spec).pulse_charge_error_max == 0.08
    assert profile.data_dir == pe.DATA_DIR / "charge_pump"


def test_docs_the_charge_pump_snapshot_reads_currents_and_power_as_the_page_says():
    """Eight rows, all simulated; the current error read 1.5 to 1.6 points too
    well, the mismatch within 1.6 points, the power within 0.1 %."""
    profile = pe.PROFILES["charge_pump"]
    rows = pe.load_rows(profile.data_dir / "results", profile.metrics)
    assert [r["outcome"] for r in rows] == ["simulated"] * 8
    errors = {k: [pe.error_of(r, k, profile.metrics) for r in rows] for k in profile.metrics}
    assert 1.45 < min(errors["current_error"]) and max(errors["current_error"]) < 1.65
    assert max(abs(e) for e in errors["current_mismatch"]) < 1.65
    assert max(abs(e) for e in errors["power_w"]) < 0.15
    measured = sorted(r["meas_current_mismatch"] for r in rows)
    assert (round(100 * measured[0], 1), round(100 * measured[-1], 1)) == (0.7, 5.0)


def test_the_sample_hold_profile_reads_the_sample_hold_benchmark():
    """Its four metrics under the sizer's own labels, every error relative."""
    profile = pe.PROFILES["sample_hold"]
    assert list(profile.metrics) == [m.key for m in SAMPLE_HOLD_METRICS]
    assert [label for label, _, _ in profile.metrics.values()] == \
        [m.label for m in SAMPLE_HOLD_METRICS]
    assert {form for _, _, form in profile.metrics.values()} == {"rel"}
    assert profile.spec == "examples/sample_hold_specs/spec_gf180.yaml"
    assert profile.load_spec(pe.ROOT / profile.spec).tracking_error_max_v == 0.015
    assert profile.data_dir == pe.DATA_DIR / "sample_hold"


def _sample_hold_snapshot(template: str = "sample_hold_one_stage_buffer"):
    """One template's rows of the sample-and-hold snapshot, its spec and its
    metric table.

    :param template: the template; the one-stage follower's by default.
    :returns: ``(rows, spec, metrics)``.
    """
    profile = pe.PROFILES["sample_hold"]
    rows = [r for r in pe.load_rows(profile.data_dir / "results", profile.metrics)
            if r["template"] == template]
    return rows, profile.load_spec(pe.ROOT / profile.spec), profile.metrics


def _meets(row: dict, spec, which: str) -> bool:
    """Whether a row's predicted or measured metrics meet every bound."""
    return all(row[f"{which}_{m.key}"] is not None
               and row[f"{which}_{m.key}"] <= getattr(spec, m.spec_field)
               for m in SAMPLE_HOLD_METRICS)


def test_docs_the_sample_hold_snapshot_reads_its_metrics_as_the_page_says():
    """All 162 simulated; the acquisition time within 11 % (within 7 % from
    the 10th to the 90th percentile, median +2 %), the tracking error within
    1.9 mV, the power within 10 %, and the pedestal measured at 0.4 to 1.5
    times its prediction."""
    rows, _, metrics = _sample_hold_snapshot()
    assert [r["outcome"] for r in rows] == ["simulated"] * 162
    errors = {k: [pe.error_of(r, k, metrics) for r in rows] for k in metrics}
    assert max(abs(e) for e in errors["acquisition_time_s"]) < 11.0
    acquisition = sorted(errors["acquisition_time_s"])
    assert -7.0 < acquisition[len(acquisition) // 10] and acquisition[9 * len(acquisition) // 10] < 7.0
    assert round(acquisition[len(acquisition) // 2]) == 2
    assert max(abs(e) for e in errors["power_w"]) < 10.0
    assert max(abs(r["meas_tracking_error_v"] - r["pred_tracking_error_v"]) for r in rows) < 1.9e-3
    ratios = [r["meas_pedestal_v"] / r["pred_pedestal_v"] for r in rows]
    assert 0.40 < min(ratios) and max(ratios) < 1.55
    measured_mv = {switch: sorted(1e3 * r["meas_pedestal_v"] for r in rows
                                  if f"sampling_switch_{switch}" in r["variants"])
                   for switch in ("nmos", "pmos", "transmission_gate")}
    assert {switch: (round(values[0], 2), round(values[-1], 2))
            for switch, values in measured_mv.items()} == \
        {"nmos": (0.61, 1.30), "pmos": (6.85, 14.84), "transmission_gate": (0.66, 1.63)}


def test_docs_the_sample_hold_benchmark_accepts_40_and_the_prediction_agrees_on_all():
    """On the snapshot's measurements 40 of 162 meet the benchmark, on its
    predictions the same 40; of the others 90 miss the acquisition time, 54
    the pedestal, 36 the tracking error and 12 the power."""
    rows, spec, _ = _sample_hold_snapshot()
    measured = [_meets(r, spec, "meas") for r in rows]
    predicted = [_meets(r, spec, "pred") for r in rows]
    assert sum(measured) == 40 and measured == predicted
    missed = {m.key: sum(r[f"meas_{m.key}"] > getattr(spec, m.spec_field) for r in rows)
              for m in SAMPLE_HOLD_METRICS}
    assert missed == {"acquisition_time_s": 90, "pedestal_v": 54, "tracking_error_v": 36,
                      "power_w": 12}
    accepted_loads = {("folded" if "folded" in r["variants"] else "mirror")
                      for r, ok in zip(rows, measured) if ok}
    assert accepted_loads == {"folded", "mirror"}
    assert not any("sampling_switch_pmos" in r["variants"] for r, ok in zip(rows, measured) if ok)


def test_docs_the_sample_hold_snapshot_reads_the_two_stage_followers_as_the_page_says():
    """All 972 simulated (#547).  Without a resistor load the tracking error
    is under 2.4 mV and predicted within 0.25 mV; with one it is at least
    0.1 V and predicted within 12 mV.  The acquisition time is read 2 % low
    at the median, between 3 % high and 8 % low from the 10th to the 90th
    percentile and between 20 % high and 22 % low at worst, one circuit
    being off by more than 20 %; the power is read within 12 %.  Behind each
    switch the pedestal is the one-stage follower's, the resistor loads
    aside."""
    rows, _, metrics = _sample_hold_snapshot("sample_hold_two_stage_buffer")
    assert [r["outcome"] for r in rows] == ["simulated"] * 972
    resistor = [r for r in rows if "resistor_load" in r["variants"]]
    others = [r for r in rows if "resistor_load" not in r["variants"]]
    assert (len(resistor), len(others)) == (216, 756)

    def misread(r):
        return abs(r["meas_tracking_error_v"] - r["pred_tracking_error_v"])

    assert max(r["meas_tracking_error_v"] for r in others) < 2.4e-3
    assert max(misread(r) for r in others) < 0.25e-3
    assert min(r["meas_tracking_error_v"] for r in resistor) > 0.1
    assert max(misread(r) for r in resistor) < 12e-3
    errors = sorted(pe.error_of(r, "acquisition_time_s", metrics) for r in rows
                    if r["meas_acquisition_time_s"] is not None)
    assert len(errors) == 963
    assert round(errors[len(errors) // 2]) == 2
    assert (round(errors[len(errors) // 10]), round(errors[9 * len(errors) // 10])) == (-3, 8)
    assert (round(errors[0]), round(errors[-1])) == (-20, 22)
    assert sum(abs(e) > 20 for e in errors) == 1
    assert max(abs(pe.error_of(r, "power_w", metrics)) for r in rows) < 12.0
    measured_mv = {switch: sorted(1e3 * r["meas_pedestal_v"] for r in others
                                  if f"sampling_switch_{switch}" in r["variants"])
                   for switch in ("nmos", "pmos", "transmission_gate")}
    assert {switch: (round(values[0], 2), round(values[-1], 2))
            for switch, values in measured_mv.items()} == \
        {"nmos": (1.28, 1.30), "pmos": (14.75, 14.85), "transmission_gate": (1.62, 1.63)}


def test_docs_the_sample_hold_benchmark_accepts_120_two_stage_followers():
    """72 mirror loads and 48 telescopic ones, none behind a PMOS switch, 12
    with the cascoded second stage; 657 of the 972 are over the power bound.
    The prediction's verdict differs on 12."""
    rows, spec, _ = _sample_hold_snapshot("sample_hold_two_stage_buffer")
    accepted = [r for r in rows if _meets(r, spec, "meas")]
    assert len(accepted) == 120
    assert sum("load=active_load" in r["variants"] for r in accepted) == 72
    assert sum("load=telescopic" in r["variants"] for r in accepted) == 48
    assert not any("sampling_switch_pmos" in r["variants"] for r in accepted)
    assert sum("second_stage=cascode" in r["variants"] for r in accepted) == 12
    assert sum(r["meas_power_w"] > spec.power_max_w for r in rows) == 657
    assert sum(_meets(r, spec, "meas") != _meets(r, spec, "pred") for r in rows) == 12


def _comparator_snapshot():
    """The comparator snapshot's rows, its spec and its metric table.

    :returns: ``(rows, spec, metrics)``.
    """
    profile = pe.PROFILES["comparator"]
    return (pe.load_rows(profile.data_dir / "results", profile.metrics),
            profile.load_spec(pe.ROOT / profile.spec), profile.metrics)


def _comparator_ratios(rows: list[dict], key: str) -> tuple[float, float]:
    """The lowest and highest measured-over-predicted ratio of one metric.

    :param rows: the comparators to read.
    :param key: the metric's key.
    :returns: ``(lowest, highest)``, each rounded to two decimals.
    """
    ratios = [r[f"meas_{key}"] / r[f"pred_{key}"] for r in rows]
    return round(min(ratios), 2), round(max(ratios), 2)


def test_docs_the_comparator_snapshot_counts_17_of_24():
    """Five comparators do not size and two decide the wrong way; the 17
    others, 11 StrongARMs and 6 double-tails, are simulated."""
    rows, _, _ = _comparator_snapshot()
    outcomes = [r["outcome"] for r in rows]
    assert len(rows) == 24
    assert {o: outcomes.count(o) for o in set(outcomes)} == \
        {"simulated": 17, "sizing_failed": 5, "wrong_decisions": 2}
    counted = [r for r in rows if r["outcome"] == "simulated"]
    assert sum("strongarm" in r["template"] for r in counted) == 11


def test_docs_the_comparator_snapshot_reads_its_metrics_as_the_page_says():
    """The counted StrongARMs draw 1.57–1.81 times their predicted energy
    and the double-tails 1.65–1.87 times; the delay, the offset and the
    kickback charge are read as the notes say."""
    rows, _, _ = _comparator_snapshot()
    counted = [r for r in rows if r["outcome"] == "simulated"]
    strongarm = [r for r in counted if "strongarm" in r["template"]]
    double_tail = [r for r in counted if "double_tail" in r["template"]]
    assert _comparator_ratios(strongarm, "energy_j") == (1.57, 1.81)
    assert _comparator_ratios(double_tail, "energy_j") == (1.65, 1.87)
    assert _comparator_ratios(strongarm, "delay_s") == (1.07, 1.27)
    assert _comparator_ratios(double_tail, "delay_s") == (1.23, 1.35)
    assert _comparator_ratios(counted, "offset_sigma_v") == (0.85, 1.06)
    assert _comparator_ratios(strongarm, "kickback_c") == (0.97, 1.24)
    assert _comparator_ratios(double_tail, "kickback_c") == (1.12, 1.25)
    energy = sorted(r["meas_energy_j"] / r["pred_energy_j"] for r in strongarm)
    assert round(1 / energy[len(energy) // 2], 1) == 0.6  # read at 60 % of its value


def test_docs_the_comparator_benchmark_accepts_1_of_24():
    """On the snapshot's measurements one comparator meets every bound, a
    buffered StrongARM at 186 fJ; all six double-tails miss the energy bound,
    and the four unbuffered NMOS-input StrongARMs miss it at 248–271 fJ."""
    from circuitgenome.sizer.comparator import COMPARATOR_METRICS

    rows, spec, _ = _comparator_snapshot()
    counted = [r for r in rows if r["outcome"] == "simulated"]

    def missed(row):
        return [m.key for m in COMPARATOR_METRICS
                if row[f"meas_{m.key}"] is None
                or (row[f"meas_{m.key}"] < getattr(spec, m.spec_field) if m.is_min
                    else row[f"meas_{m.key}"] > getattr(spec, m.spec_field))]

    accepted = [r for r in counted if not missed(r)]
    assert [r["template"] for r in accepted] == ["strongarm_comparator_buffered"]
    assert round(1e15 * accepted[0]["meas_energy_j"]) == 186
    assert all("energy_j" in missed(r) for r in counted if "double_tail" in r["template"])
    unbuffered = [1e15 * r["meas_energy_j"] for r in counted
                  if r["template"] == "strongarm_comparator"]
    assert (round(min(unbuffered)), round(max(unbuffered))) == (248, 271)
