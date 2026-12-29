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
from circuitgenome.sizer.ldo import LDO_METRICS
from circuitgenome.sizer.opamp.models import OPAMP_METRICS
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


def _snapshot(name: str, metric_defs) -> tuple[list[dict], object]:
    """A profile's checked-in rows and its spec.

    Each row gains ``variant``, its slot → variant name, and ``missed_pred``
    and ``missed_meas``: the metrics whose bound its predicted and its
    measured values miss, a missing value counting as a miss.

    :param name: the profile's ``--type`` value.
    :param metric_defs: the circuit type's metric table.
    :returns: ``(rows, spec)``.
    """
    profile = pe.PROFILES[name]
    spec = profile.load_spec(pe.ROOT / profile.spec)
    rows = pe.load_rows(profile.data_dir / "results", profile.metrics)
    for row in rows:
        row["variant"] = dict(pair.split("=", 1) for pair in row["variants"].split(";"))
        for which in ("pred", "meas"):
            row[f"missed_{which}"] = [
                m.key for m in metric_defs
                if (bound := getattr(spec, m.spec_field)) is not None
                and ((value := row[f"{which}_{m.key}"]) is None
                     or (value < bound if m.is_min else value > bound))]
    return rows, spec


def _accepted(rows: list[dict]) -> dict[str, int]:
    """How many of each template's rows meet every bound on the bench.

    :param rows: snapshot rows from :func:`_snapshot`.
    :returns: template → accepted count, templates with none left out.
    """
    counts: dict[str, int] = {}
    for row in rows:
        if not row["missed_meas"]:
            counts[row["template"]] = counts.get(row["template"], 0) + 1
    return counts


def _median(values) -> float:
    """The median as the page's tables take it.

    :param values: the numbers.
    :returns: their median.
    """
    return pe.stats(list(values))["median"]


def _has_ringing_opamp(row: dict) -> bool:
    """Whether a filter's op-amp has both a resistor load and a resistor tail."""
    return ("resistor" in row["variant"]["load"]
            and "resistor" in row["variant"]["tail_current"])


def _has_cascoded_stage(row: dict) -> bool:
    """Whether a circuit's second stage is the cascoded common-source one."""
    return row["variant"].get("second_stage", "").startswith("cascode_")


def test_docs_the_filter_benchmark_accepts_1103_and_none_is_over_the_power_bound():
    """All 2,052 simulated; 1,103 meet the benchmark.  No filter measures
    over 2 mW (#564), so every two-stage multiple-feedback filter that fails
    misses the cutoff.  The predicted verdict differs on 84: 81 it passes
    and the bench fails, 53 of them two-stage multiple-feedback, and 3 the
    other way."""
    rows, spec = _snapshot("filter", FILTER_METRICS)
    assert [r["outcome"] for r in rows] == ["simulated"] * 2052
    accepted = _accepted(rows)
    assert accepted == {
        "sallen_key_lowpass_one_stage": 5, "sallen_key_lowpass_two_stage": 272,
        "sallen_key_lowpass_two_stage_buffered": 565, "mfb_lowpass_two_stage": 139,
        "mfb_lowpass_two_stage_buffered": 122}
    assert sum(accepted.values()) == 1103
    assert round(1e3 * max(r["meas_power_w"] for r in rows), 2) == 1.99 < 1e3 * spec.power_max_w
    failing = [r for r in rows if r["template"].startswith("mfb_lowpass_two_stage")
               and r["missed_meas"]]
    assert sum("buffered" not in r["template"] for r in failing) == 185
    assert sum("buffered" in r["template"] for r in failing) == 526
    assert all("f_cutoff_error" in r["missed_meas"] for r in failing)
    optimistic = [r for r in rows if not r["missed_pred"] and r["missed_meas"]]
    assert len(optimistic) == 81
    assert sum(r["template"] == "mfb_lowpass_two_stage" for r in optimistic) == 8
    assert sum(r["template"] == "mfb_lowpass_two_stage_buffered" for r in optimistic) == 45
    assert sum(1 for r in rows if r["missed_pred"] and not r["missed_meas"]) == 3


def test_docs_the_filter_snapshot_reads_the_response_and_the_power_as_the_page_says():
    """The cutoff error is measured 0.32 points over its prediction at the
    median and is the larger of the two in 1,935 filters; the power is read
    1.7 % low; the 72 Sallen-Key filters whose op-amp rings are predicted to
    peak by 4–11 dB and measured by 4–24 dB; 124 filters are far off, all
    two-stage with a resistor load, and none changes its verdict."""
    rows, _ = _snapshot("filter", FILTER_METRICS)
    metrics = pe.PROFILES["filter"].metrics
    errors = {k: [pe.error_of(r, k, metrics) for r in rows] for k in metrics}
    cutoff = pe.stats(errors["f_cutoff_error"])
    assert [round(cutoff[k], 2) for k in ("median", "p10", "p90")] == [0.32, 0.05, 0.96]
    assert sum(r["meas_f_cutoff_error"] > r["pred_f_cutoff_error"] for r in rows) == 1935
    stopband = pe.stats(errors["stopband_atten_db"])
    assert -0.35 < stopband["p10"] and stopband["p90"] < 0.35
    for key in ("gain_error_db", "peaking_db"):
        assert -0.02 < pe.stats(errors[key])["p10"] and pe.stats(errors[key])["p90"] < 0.02
    power = pe.stats(errors["power_w"])
    assert [round(power[k], 1) for k in ("median", "p10", "p90")] == [1.7, 0.4, 2.9]
    assert round(power["worst"]) == -10

    fit = [r for r in rows if r["template"].startswith("mfb_lowpass_two_stage")
           and not r["missed_pred"]]
    assert len(fit) == 314
    assert round(100 * _median(r["pred_f_cutoff_error"] for r in fit), 1) == 4.4
    assert round(100 * _median(r["meas_f_cutoff_error"] for r in fit), 1) == 4.6
    one_stage_sk = [r for r in rows if r["template"] == "sallen_key_lowpass_one_stage"]
    leak = pe.stats([pe.error_of(r, "stopband_atten_db", metrics) for r in one_stage_sk])
    assert (round(leak["median"], 1), round(leak["worst"])) == (-0.2, -2)

    ringing = [r for r in rows if r["template"].startswith("sallen_key_lowpass_two_stage")
               and _has_ringing_opamp(r)]
    assert (len(ringing), sum("buffered" in r["template"] for r in ringing)) == (72, 48)
    assert 4 < min(r["pred_peaking_db"] for r in ringing) and \
        max(r["pred_peaking_db"] for r in ringing) < 11.5
    assert 4 < min(r["meas_peaking_db"] for r in ringing) and \
        23.5 < max(r["meas_peaking_db"] for r in ringing) < 24
    assert sum(r["meas_peaking_db"] > r["pred_peaking_db"] for r in ringing) == 57

    def far_off(row):
        error = {k: abs(pe.error_of(row, k, metrics)) for k in metrics}
        return (error["f_cutoff_error"] > 2 or error["gain_error_db"] > 0.5
                or error["peaking_db"] > 0.5)

    far = [r for r in rows if far_off(r)]
    assert len(far) == 124
    assert all("two_stage" in r["template"] and "resistor" in r["variant"]["load"] for r in far)
    assert all(bool(r["missed_pred"]) == bool(r["missed_meas"]) for r in far)
    assert sum(1 for r in far if not r["missed_meas"]) == 5


def test_docs_the_filter_benchmark_counts_by_op_amp_as_the_page_says():
    """The one-stage filters stop at a median 1.4 mW with 10 % and 17 % of
    cutoff error; a follower adds current and takes the multiple-feedback
    median from 6.4 % to 7.5 %; 96 PMOS and 26 NMOS followers are accepted
    there; 507 of the 972 filters with the cascoded stage are accepted,
    against 596 of the 1,080 without."""
    rows, spec = _snapshot("filter", FILTER_METRICS)
    by = {t: [r for r in rows if r["template"] == t] for t in {r["template"] for r in rows}}

    def median_of(template, key, scale):
        return round(scale * _median(r[key] for r in by[template]), 1)

    one_stage = by["sallen_key_lowpass_one_stage"] + by["mfb_lowpass_one_stage"]
    assert round(1e3 * _median(r["meas_power_w"] for r in one_stage), 1) == 1.4
    assert median_of("sallen_key_lowpass_one_stage", "meas_f_cutoff_error", 100) == 9.8
    assert median_of("mfb_lowpass_one_stage", "meas_f_cutoff_error", 100) == 17.2
    assert median_of("sallen_key_lowpass_two_stage", "meas_power_w", 1e3) == 0.8
    assert median_of("sallen_key_lowpass_two_stage_buffered", "meas_power_w", 1e3) == 1.0
    assert median_of("mfb_lowpass_two_stage", "meas_power_w", 1e3) == 1.5
    assert median_of("mfb_lowpass_two_stage_buffered", "meas_power_w", 1e3) == 1.7
    assert median_of("mfb_lowpass_two_stage", "meas_f_cutoff_error", 100) == 6.4
    assert median_of("mfb_lowpass_two_stage_buffered", "meas_f_cutoff_error", 100) == 7.5
    assert sum(r["meas_f_cutoff_error"] <= spec.f_cutoff_error_max
               for r in by["sallen_key_lowpass_two_stage_buffered"]) == 577

    buffered_mfb = [r for r in by["mfb_lowpass_two_stage_buffered"] if not r["missed_meas"]]
    assert sum(r["variant"]["output_stage"] == "common_drain_pmos" for r in buffered_mfb) == 96
    assert sum(r["variant"]["output_stage"] == "common_drain_nmos" for r in buffered_mfb) == 26

    cascoded = [r for r in rows if _has_cascoded_stage(r)]
    plain = [r for r in rows if not _has_cascoded_stage(r)]
    assert (len(cascoded), sum(1 for r in cascoded if not r["missed_meas"])) == (972, 507)
    assert (len(plain), sum(1 for r in plain if not r["missed_meas"])) == (1080, 596)

    def accepted_with_and_without(template):
        return tuple(sum(1 for r in by[template]
                         if _has_cascoded_stage(r) is with_it and not r["missed_meas"])
                     for with_it in (True, False))

    assert accepted_with_and_without("sallen_key_lowpass_two_stage") == (128, 144)
    assert accepted_with_and_without("sallen_key_lowpass_two_stage_buffered") == (282, 283)
    assert accepted_with_and_without("mfb_lowpass_two_stage") == (57, 82)
    assert accepted_with_and_without("mfb_lowpass_two_stage_buffered") == (40, 82)


def test_docs_the_highpass_benchmark_accepts_1002():
    """All 2,052 simulated; 1,002 meet the high-pass benchmark and none
    measures over 2 mW (#564).  The sizer cannot fit 504 of the 972 two-stage
    Sallen-Key filters inside the bound and 143 of the multiple-feedback
    ones.  The predicted verdict differs on 314: 308 it passes and the bench
    fails, 6 the other way."""
    rows, spec = _snapshot("filter-highpass", FILTER_METRICS)
    assert [r["outcome"] for r in rows] == ["simulated"] * 2052
    accepted = _accepted(rows)
    assert accepted == {
        "sallen_key_highpass_one_stage": 8, "sallen_key_highpass_two_stage": 144,
        "sallen_key_highpass_two_stage_buffered": 212, "mfb_highpass_two_stage": 219,
        "mfb_highpass_two_stage_buffered": 419}
    assert sum(accepted.values()) == 1002
    assert max(r["meas_power_w"] for r in rows) < spec.power_max_w

    def predicted_to_miss(shape):
        return sum(1 for r in rows
                   if r["template"].startswith(f"{shape}_highpass_two_stage") and r["missed_pred"])

    assert (predicted_to_miss("sallen_key"), predicted_to_miss("mfb")) == (504, 143)
    optimistic = [tuple(r["missed_meas"]) for r in rows
                  if not r["missed_pred"] and r["missed_meas"]]
    assert len(optimistic) == 308
    assert optimistic.count(("f_cutoff_error",)) == 259
    assert optimistic.count(("f_cutoff_error", "gain_error_db")) == 48
    assert optimistic.count(("gain_error_db",)) == 1
    assert sum(1 for r in rows if r["missed_pred"] and not r["missed_meas"]) == 6

    resistor_both = [r for r in rows if "two_stage" in r["template"] and _has_ringing_opamp(r)]
    assert len(resistor_both) == 144
    assert [r["template"] for r in resistor_both if not r["missed_meas"]] == \
        ["mfb_highpass_two_stage_buffered"]

    def accepted_where(template, slot, variant_test):
        return sum(1 for r in rows if r["template"] == template
                   and variant_test(r["variant"].get(slot, "")) and not r["missed_meas"])

    def is_pmos_follower(variant): return variant == "common_drain_pmos"
    def is_nmos_follower(variant): return variant == "common_drain_nmos"
    def is_cascoded(variant): return variant.startswith("cascode_")
    def is_plain(variant): return not variant.startswith("cascode_")

    sk, mfb = "sallen_key_highpass_two_stage", "mfb_highpass_two_stage"
    assert accepted_where(f"{sk}_buffered", "output_stage", is_pmos_follower) == 122
    assert accepted_where(f"{sk}_buffered", "output_stage", is_nmos_follower) == 90
    assert accepted_where(f"{mfb}_buffered", "output_stage", is_pmos_follower) == 202
    assert accepted_where(f"{mfb}_buffered", "output_stage", is_nmos_follower) == 217
    with_stage = [accepted_where(t, "second_stage", is_cascoded)
                  for t in (sk, f"{sk}_buffered", mfb, f"{mfb}_buffered")]
    without = [accepted_where(t, "second_stage", is_plain)
               for t in (sk, f"{sk}_buffered", mfb, f"{mfb}_buffered")]
    assert (with_stage, sum(with_stage)) == ([59, 81, 99, 211], 450)
    assert (without, sum(without)) == ([85, 131, 120, 208], 544)


def test_docs_the_highpass_snapshot_reads_the_cutoff_as_the_page_says():
    """The cutoff error is measured 0.7 points over its prediction at the
    median and 3.5 at the 90th percentile, 1.9 and 4.7 on the buffered
    multiple-feedback filters, and moves with the passband gain's error in
    four of the six templates.  The 72 ringing Sallen-Key op-amps are
    predicted to peak by 4–18 dB and measured by 1–19 dB."""
    import statistics

    rows, _ = _snapshot("filter-highpass", FILTER_METRICS)
    metrics = pe.PROFILES["filter-highpass"].metrics

    def errors(key, subset=rows):
        return [pe.error_of(r, key, metrics) for r in subset]

    cutoff = pe.stats(errors("f_cutoff_error"))
    assert (round(cutoff["median"], 1), round(cutoff["p90"], 1)) == (0.7, 3.5)
    templates = sorted({r["template"] for r in rows})
    by = {t: [r for r in rows if r["template"] == t] for t in templates}
    worst = pe.stats(errors("f_cutoff_error", by["mfb_highpass_two_stage_buffered"]))
    assert (round(worst["median"], 1), round(worst["p90"], 1)) == (1.9, 4.7)
    correlation = {t: statistics.correlation(errors("f_cutoff_error", by[t]),
                                             errors("gain_error_db", by[t]))
                   for t in templates}
    together = sorted(c for c in correlation.values() if c > 0.55)
    assert len(together) == 4 and together[0] > 0.55 and together[-1] < 0.85
    assert all(c < 0.3 for c in correlation.values() if c <= 0.55)
    gain = pe.stats(errors("gain_error_db"))
    assert -0.3 < gain["p10"] and gain["p90"] < 0.3
    assert round(pe.stats(errors("stopband_atten_db"))["median"], 2) == -0.09
    peaking = pe.stats(errors("peaking_db"))
    assert -0.13 < peaking["p10"] and peaking["p90"] < 0.13
    power = pe.stats(errors("power_w"))
    assert [round(power[k], 1) for k in ("median", "p10", "p90")] == [1.7, 0.5, 2.8]

    ringing = [r for r in rows if r["template"].startswith("sallen_key_highpass_two_stage")
               and _has_ringing_opamp(r)]
    assert (len(ringing), sum("buffered" in r["template"] for r in ringing)) == (72, 48)
    assert 3.9 < min(r["pred_peaking_db"] for r in ringing) and \
        17.5 < max(r["pred_peaking_db"] for r in ringing) < 18
    assert 1 < min(r["meas_peaking_db"] for r in ringing) and \
        18.5 < max(r["meas_peaking_db"] for r in ringing) < 19
    assert sum(r["meas_peaking_db"] > r["pred_peaking_db"] for r in ringing) == 54
    assert all(r["missed_pred"] and r["missed_meas"] for r in ringing)


def test_docs_the_capless_benchmark_accepts_24_capless_and_44_nmos_pass_ldos():
    """616 of the 972 LDOs reach SPICE at the capacitor-less benchmark.  It
    accepts 24 capacitor-less LDOs and, behind an NMOS pass device and a
    two-stage error amplifier, 40 with the plain second stage and 4 with the
    cascoded one; none of the other templates'."""
    rows, _ = _snapshot("ldo-capless", LDO_METRICS)
    simulated = {t: sum(r["template"] == t and r["outcome"] == "simulated" for r in rows)
                 for t in {r["template"] for r in rows}}
    assert simulated == {
        "ldo_one_stage_ea": 16, "ldo_one_stage_ea_buffered": 18,
        "ldo_one_stage_ea_capless": 48, "ldo_one_stage_ea_nmos_pass": 24,
        "ldo_two_stage_ea": 276, "ldo_two_stage_ea_nmos_pass": 234}
    assert (len(rows), sum(simulated.values())) == (972, 616)
    assert _accepted(rows) == {"ldo_one_stage_ea_capless": 24,
                               "ldo_two_stage_ea_nmos_pass": 44}
    nmos_pass = [r for r in rows if r["template"] == "ldo_two_stage_ea_nmos_pass"
                 and not r["missed_meas"]]
    assert sum(_has_cascoded_stage(r) for r in nmos_pass) == 4


def test_docs_the_capless_snapshot_reads_the_droop_as_the_page_says():
    """With the load stepping in a thousandth of the bench's window (#564)
    the 48 capacitor-less LDOs dip 365–447 mV, 0.96–1.09 times the
    prediction: 0.96–0.99 with the capacitor alone and 1.07–1.09 with a
    resistor in series.  The one-stage and the PMOS-pass two-stage LDOs all
    miss the 0.45 V bound; the NMOS-pass two-stage ones all meet it."""
    rows, spec = _snapshot("ldo-capless", LDO_METRICS)
    simulated = [r for r in rows if r["outcome"] == "simulated"]

    def of(template):
        return [r for r in simulated if r["template"] == template]

    def span(values, digits):
        values = list(values)
        return round(min(values), digits), round(max(values), digits)

    def ratio(row):
        return row["meas_droop_v"] / row["pred_droop_v"]

    capless = of("ldo_one_stage_ea_capless")
    assert span((r["meas_droop_v"] for r in capless), 3) == (0.365, 0.447)
    assert all(r["meas_droop_v"] < spec.droop_max_v for r in capless)
    assert span(map(ratio, capless), 2) == (0.96, 1.09)
    assert round(_median(map(ratio, capless)), 2) == 1.08
    alone = [r for r in capless if r["variant"]["compensation"] == "miller_cap"]
    in_series = [r for r in capless if r["variant"]["compensation"] != "miller_cap"]
    assert (len(alone), span(map(ratio, alone), 2)) == (16, (0.96, 0.99))
    assert (len(in_series), span(map(ratio, in_series), 2)) == (32, (1.07, 1.09))
    accepted = [r for r in capless if not r["missed_meas"]]
    assert span((r["meas_droop_v"] for r in accepted), 3) == (0.365, 0.419)

    one_stage = of("ldo_one_stage_ea")
    assert span((r["meas_droop_v"] for r in one_stage), 2) == (0.88, 1.76)
    two_stage = [r for r in of("ldo_two_stage_ea") if not _has_cascoded_stage(r)]
    assert len(two_stage) == 138 and all("droop_v" in r["missed_meas"] for r in two_stage)
    assert round(min(r["meas_droop_v"] for r in two_stage), 2) == 0.93
    assert span(map(ratio, two_stage), 1) == (1.3, 7.1)
    nmos_pass = of("ldo_two_stage_ea_nmos_pass")
    assert all(r["meas_droop_v"] < spec.droop_max_v for r in nmos_pass)
    with_resistor = [r for r in nmos_pass if not _has_cascoded_stage(r)
                     and r["variant"]["compensation"] == "miller_cap_with_nulling_resistor"]
    assert span((r["meas_droop_v"] for r in with_resistor), 2) == (0.23, 0.29)


def _opamp_snapshot() -> list[dict]:
    """The op-amp snapshot's rows, each with ``variant`` (slot → variant
    name), ``fully_differential`` and which stages are the cascoded one.

    :returns: the rows of ``docs/prediction_error/results``.
    """
    rows, _ = _snapshot("opamp", OPAMP_METRICS)
    for row in rows:
        row["fully_differential"] = "fully_differential" in row["template"]
        for stage in ("second", "third"):
            row[f"cascoded_{stage}"] = any(
                variant.startswith("cascode_common_source")
                for slot, variant in row["variant"].items() if slot.startswith(f"{stage}_stage"))
    return rows


def test_docs_the_opamp_snapshot_counts_as_the_page_says():
    """1,254 circuits, 910 simulated.  The sizer turns away all 311
    difference-difference CMFB designs and the 29 cascoded-stage sizings it
    predicts to oscillate; 4 fail the SPICE bias check.  Of the 616 circuits
    with the cascoded stage 423 are simulated, and 27 of those have no slew
    rate; 898 simulated circuits have a phase-margin pair."""
    rows = _opamp_snapshot()
    simulated = [r for r in rows if r["outcome"] == "simulated"]
    assert (len(rows), len(simulated)) == (1254, 910)
    rejected = [r for r in rows if r["outcome"] == "bias_infeasible_sizer"]
    assert sum(r["detail"].startswith("cmfb:") for r in rejected) == 311
    assert sum(r["variant"].get("cmfb", "").startswith("dda") for r in rows) == 311
    oscillating = [r for r in rejected if "right-half-plane" in r["detail"]]
    assert len(oscillating) == 29 == len(rejected) - 311
    assert all("buffered" in r["template"] and "three_stage" in r["template"]
               and (r["cascoded_second"] or r["cascoded_third"]) for r in oscillating)
    assert sum(r["outcome"] == "bias_infeasible_spice" for r in rows) == 4

    multi_stage = [r for r in rows if r["template"] != "one_stage_opamp"]
    cascoded = [r for r in multi_stage if r["cascoded_second"] or r["cascoded_third"]]
    plain = [r for r in multi_stage if not (r["cascoded_second"] or r["cascoded_third"])]
    assert (len(cascoded), sum(r["outcome"] == "simulated" for r in cascoded)) == (616, 423)
    assert (len(plain), sum(r["outcome"] == "simulated" for r in plain)) == (584, 433)
    no_slew = [r for r in simulated if r["meas_slew_rate_vps"] is None]
    assert len(no_slew) == 31
    assert sum(r["template"] == "one_stage_opamp" for r in no_slew) == 4
    assert sum(r["cascoded_second"] or r["cascoded_third"] for r in no_slew) == 27
    assert sum("buffered" in r["template"] for r in no_slew) == 16
    assert sum(pe.error_of(r, "phase_margin_deg") is not None for r in simulated) == 898


def test_docs_the_opamp_snapshot_reads_the_pooled_errors_as_the_page_says():
    """Gain −0.5 dB, GBW −5 %, phase margin −0.4°, slew +3 %, power +1.8 % and
    swing +0.15 V / −0.16 V at the median over all simulated circuits; every
    template's median gain within 2.4 dB and swing within 0.22 V; the five
    swing errors over 0.3 V are on nested-Miller single-ended designs."""
    rows = _opamp_snapshot()
    pooled = {k: pe.stats([e for r in rows if (e := pe.error_of(r, k)) is not None])
              for k in pe.METRICS}
    assert round(pooled["gain_db"]["median"], 1) == -0.5
    assert round(pooled["gain_db"]["p10"], 1) == -4.1
    assert round(pooled["gbw_hz"]["median"]) == -5
    assert [round(pooled["phase_margin_deg"][k], 1) for k in ("median", "p10", "p90")] == \
        [-0.4, -2.6, 1.2]
    assert [round(pooled["slew_rate_vps"][k]) for k in ("median", "p90", "worst")] == [3, 10, 57]
    assert [round(pooled["power_w"][k], 1) for k in ("median", "p10", "p90", "worst")] == \
        [1.8, 0.6, 3.5, 5.3]
    assert round(pooled["output_swing_max_v"]["median"], 2) == 0.15
    assert round(pooled["output_swing_min_v"]["median"], 2) == -0.16

    def template_medians(key):
        by_template: dict[str, list[float]] = {}
        for row in rows:
            if (error := pe.error_of(row, key)) is not None:
                by_template.setdefault(row["template"], []).append(error)
        return {t: _median(errors) for t, errors in by_template.items()}

    gain = template_medians("gain_db")
    assert round(min(gain.values()), 1) == -2.4 and round(max(gain.values()), 1) == 1.4
    for key in ("output_swing_max_v", "output_swing_min_v"):
        assert max(abs(m) for m in template_medians(key).values()) < 0.22
    far = [r for r in rows for key in ("output_swing_max_v", "output_swing_min_v")
           if (e := pe.error_of(r, key)) is not None and abs(e) > 0.3]
    assert len(far) == 5
    assert all("nmc" in r["template"] and "rnmc" not in r["template"]
               and not r["fully_differential"] for r in far)
    assert sum("buffered" in r["template"] for r in far) == 2
    errors = sorted(abs(pe.error_of(r, key)) for r in far
                    for key in ("output_swing_max_v", "output_swing_min_v")
                    if abs(pe.error_of(r, key)) > 0.3)
    assert (round(errors[0], 2), round(errors[-1], 2)) == (0.37, 0.50)


def test_docs_the_opamp_snapshot_reads_a_cascoded_second_stages_psrr_too_high():
    """The closed-form PSRR+ of a cascoded second stage (#561) is 103–120 dB
    on the 164 simulated designs it applies to.  The 69 telescopic
    single-ended ones are over-predicted by 24 dB at the median; all 95
    fully-differential ones are, by 22–88 dB.  With a plain second stage the
    closed form stays under: 41 dB (148 telescopic) and 21 dB (182
    fully-differential) at the median."""
    simulated = [r for r in _opamp_snapshot() if r["outcome"] == "simulated"]

    def group(fully_differential, cascoded_second):
        return [r for r in simulated
                if r["fully_differential"] is fully_differential
                and r["cascoded_second"] is cascoded_second
                and (fully_differential or "telescopic" in r["variant"]["load"])]

    def psrr_errors(rows):
        return pe.stats([pe.error_of(r, "psrr_db") for r in rows])

    telescopic, differential = group(False, True), group(True, True)
    assert (len(telescopic), len(differential)) == (69, 95)
    predicted = [r["pred_psrr_db"] for r in telescopic + differential]
    assert (round(min(predicted)), round(max(predicted))) == (103, 120)
    measured = [r["meas_psrr_db"] for r in telescopic]
    assert (round(min(measured)), round(_median(measured)), round(max(measured))) == (67, 93, 133)
    measured = [r["meas_psrr_db"] for r in differential]
    assert (round(min(measured)), round(_median(measured)), round(max(measured))) == (31, 70, 82)
    error = psrr_errors(telescopic)
    assert (round(error["median"]), round(error["p10"])) == (-24, -46)
    error = [pe.error_of(r, "psrr_db") for r in differential]
    assert (round(max(error)), round(_median(error)), round(min(error))) == (-22, -43, -88)

    telescopic_plain, differential_plain = group(False, False), group(True, False)
    assert (len(telescopic_plain), len(differential_plain)) == (148, 182)
    assert round(psrr_errors(telescopic_plain)["median"]) == 41
    assert round(psrr_errors(differential_plain)["median"]) == 21
    cmrr = pe.stats([pe.error_of(r, "cmrr_db") for r in group(False, True) + group(False, False)])
    assert round(cmrr["median"]) == 40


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
