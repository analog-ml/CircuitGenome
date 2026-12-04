"""Tests for scripts/gen_knob_search_benchmark.py — the fast, SPICE-free parts.

The ``run`` command (about half an hour of ngspice on 20 processes) is
exercised by regenerating the dataset in ``examples/knob_search_benchmark/``,
not here.
"""
import importlib.util
import json
import math
import sys
from pathlib import Path

import pytest

_TOOL = Path(__file__).resolve().parent.parent / "scripts" / "gen_knob_search_benchmark.py"
_spec = importlib.util.spec_from_file_location("gen_knob_search_benchmark", _TOOL)
tg = importlib.util.module_from_spec(_spec)
sys.modules["gen_knob_search_benchmark"] = tg  # its dataclass looks its module up
_spec.loader.exec_module(tg)


def _pool_entry(circuit_id):
    pool = json.loads(tg.POOL.read_text())
    entry = next(c for c in pool["circuits"] if c["id"] == circuit_id)
    return entry, pool["specs"][entry["spec"]]


def test_latin_hypercube_is_seeded_and_puts_one_point_in_each_stratum():
    points = tg.latin_hypercube(10, 3, "0:c01")
    assert points == tg.latin_hypercube(10, 3, "0:c01")
    assert points != tg.latin_hypercube(10, 3, "0:c02")
    for axis in range(3):
        assert sorted(int(p[axis] * 10) for p in points) == list(range(10))


def test_knob_space_gives_gm_id_knobs_only_to_fixed_gm_id_blocks():
    from circuitgenome.sizer import SizingSpec

    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12)
    knobs = tg.knob_space({"input_stage", "tail_current", "cascode"},
                          ["second_stage_current_ratio"], spec,
                          l_mult_max=14.0, gm_id_min=6.0, gm_id_max=24.0)
    got = {k.name: (k.default, k.low, k.high) for k in knobs}
    # The signal block's gm/Id is solved by the sizer, so it has no gm_id knob;
    # ranges are default ÷ 2 to default × 2, clipped to the table.
    assert got == {
        "input_stage.l_mult": (2.0, 1.0, 4.0),
        "tail_current.l_mult": (4.0, 2.0, 8.0),
        "tail_current.gm_id": (10.0, 6.0, 20.0),
        "cascode.l_mult": (3.0, 1.5, 6.0),
        "cascode.gm_id": (8.0, 6.0, 16.0),
        "second_stage_current_ratio": (2.0, 1.0, 4.0),
    }


def test_knob_value_and_position_are_inverse_on_a_log_scale():
    knob = tg.Knob("tail_current.gm_id", 10.0, 5.0, 20.0)
    assert knob.value_at(0.0) == 5.0 and knob.value_at(1.0) == 20.0
    assert knob.value_at(0.5) == 10.0
    assert knob.unit_of(knob.value_at(0.3)) == pytest.approx(0.3, abs=1e-3)


def test_knob_vectors_start_at_the_defaults():
    knobs = [tg.Knob("a.l_mult", 2.0, 1.0, 4.0), tg.Knob("b.gm_id", 10.0, 6.0, 20.0)]
    vectors = tg.knob_vectors(knobs, 5, seed=0, circuit_id="c01")
    assert len(vectors) == 6 and vectors[0] == [2.0, 10.0]
    assert all(1.0 <= a <= 4.0 and 6.0 <= b <= 20.0 for a, b in vectors[1:])


def test_apply_knobs_replaces_only_the_knobbed_blocks_and_ratios():
    from circuitgenome.sizer import SizingSpec
    from circuitgenome.sizer.opamp.gmid import DEFAULT_BLOCK_INTENTS

    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12)
    knobs = [tg.Knob("tail_current.l_mult", 4.0, 2.0, 8.0),
             tg.Knob("tail_current.gm_id", 10.0, 6.0, 20.0),
             tg.Knob("second_stage_current_ratio", 2.0, 1.0, 4.0)]
    intent, new_spec = tg.apply_knobs(knobs, [6.5, 14.0, 3.0], spec)
    tail = intent.block_intents["tail_current"]
    assert (tail.l_mult, tail.gm_id) == (6.5, 14.0)
    assert tail.role == DEFAULT_BLOCK_INTENTS["tail_current"].role
    assert all(intent.block_intents[b] == bi for b, bi in DEFAULT_BLOCK_INTENTS.items()
               if b != "tail_current")
    assert new_spec.second_stage_current_ratio == 3.0
    assert new_spec.ibias == spec.ibias and spec.second_stage_current_ratio == 2.0


def test_geometry_changes_counts_every_component_that_moved():
    from circuitgenome.sizer import SizingResult, TransistorSizing

    def result(w, r, c):
        return SizingResult(
            transistors={"m1": TransistorSizing("m1", w, 0.56, 1e-5, 0.8, 0.1),
                         "m2": TransistorSizing("m2", 2.0, 0.56, 1e-5, 0.8, 0.1)},
            resistors={"r1": r}, capacitors={"c1": c}, metrics={}, margins={},
            solver_status="GMID")

    reference = result(1.0, 1e5, 1e-12)
    assert tg.geometry_changes(reference, reference) == 0
    assert tg.geometry_changes(result(1.5, 1e5, 1e-12), reference) == 1
    assert tg.geometry_changes(result(1.5, 2e5, 2e-12), reference) == 3


def test_gap_is_additive_or_a_log_ratio():
    assert tg.gap("gain_db", 80.0, 77.5) == pytest.approx(-2.5)
    assert tg.gap("phase_margin_deg", 60.0, 58.0) == pytest.approx(-2.0)
    assert tg.gap("gbw_hz", 2e6, 1e6) == pytest.approx(math.log(0.5))
    assert tg.gap("power_w", 1e-3, None) is None
    assert tg.gap("gbw_hz", 0.0, 1e6) is None


def test_gap_data_keeps_simulated_readable_latin_hypercube_rows():
    knobs = [tg.Knob("a.l_mult", 2.0, 1.0, 4.0)]

    def row(i, status="simulated", measurable=True, meas=79.0):
        return {"i": i, "status": status, "open_loop_measurable": measurable,
                "x": [2.0], "pred_gain_db": 80.0, "meas_gain_db": meas,
                "pred_power_w": 1e-3, "meas_power_w": 1.1e-3}

    rows = [row(0), row(1), row(2, status="bias_infeasible_spice"),
            row(3, measurable=False), row(4, meas=None)]
    xs, ys = tg.gap_data(knobs, rows, "gain_db")
    assert ys == [pytest.approx(-1.0)] and xs == [[pytest.approx(0.5)]]
    # The open-loop ceiling only drops gain, GBW and phase margin.
    _, ys = tg.gap_data(knobs, rows, "power_w")
    assert len(ys) == 3


def test_a_flat_cell_scores_one():
    assert tg.ratio({"rmse_const": 0.0, "rmse_gp": 0.0}, "gain_db") == (1.0, True)
    assert tg.ratio({"rmse_const": 2.0, "rmse_gp": 1.0}, "gain_db") == (0.5, False)


def test_constant_gaps_give_a_zero_offset_error():
    cell = tg.score_cell([[0.1 * i] for i in range(30)], [-1.5] * 30, n=20,
                         seed_text="t", repeats=3, models=())
    assert cell == {"rmse_const": pytest.approx(0.0)}


def test_the_gp_learns_a_smooth_gap_the_offset_cannot():
    pytest.importorskip("sklearn")
    xs = [[i / 39, (i * 7 % 40) / 39] for i in range(40)]
    ys = [math.sin(3 * x[0]) for x in xs]
    cell = tg.score_cell(xs, ys, n=20, seed_text="t", repeats=2)
    assert cell["rmse_gp"] < 0.3 * cell["rmse_const"]


def test_circuit_score_is_the_geometric_mean_over_the_missed_metrics():
    cells = {("gain_db", 20): {"rmse_const": 1.0, "rmse_gp": 0.5},
             ("power_w", 20): {"rmse_const": 1.0, "rmse_gp": 0.8},
             ("gbw_hz", 20): {"rmse_const": 1.0, "rmse_gp": 0.1}}
    assert tg.circuit_score(cells, ["gain_db", "power_w"], 20) == pytest.approx(0.4 ** 0.5)
    # A missed metric without a cell (too few samples with a prediction error)
    # is skipped.
    assert tg.circuit_score(cells, ["gain_db", "output_swing_max_v"], 20) == 0.5
    assert tg.circuit_score(cells, ["output_swing_max_v"], 20) is None


def test_verdict_is_bo_only_when_the_median_circuit_clears_the_bar():
    assert tg.verdict([0.6, 0.7, 0.9], 3) == ("BO", 0.7)
    assert tg.verdict([0.6, 0.75, 0.9], 3) == ("CMA-ES only", 0.75)
    # Fewer than half of the circuits scored: the data cannot support BO.
    assert tg.verdict([0.1, None, None], 3) == ("CMA-ES only", None)


def test_samples_file_round_trips(tmp_path):
    knobs = [tg.Knob("a.l_mult", 2.0, 1.0, 4.0)]
    rows = [{"i": 0, "status": "simulated", "detail": "", "changed": 0,
             "knob_a.l_mult": 2.0, "pred_gain_db": 80.0, "meas_gain_db": 79.0},
            {"i": 1, "status": "error", "detail": "ValueError: x",
             "knob_a.l_mult": 3.1}]
    path = tmp_path / "c01.json"
    tg.write_samples(path, "c01", knobs, rows)
    got_knobs, got_rows = tg.load_samples(path)
    assert got_knobs == knobs
    assert got_rows[0]["x"] == [2.0] and got_rows[0]["meas_gain_db"] == 79.0
    assert got_rows[1]["status"] == "error" and got_rows[1]["pred_gain_db"] is None


def test_committed_samples_were_drawn_by_this_generator():
    """Every committed samples file holds the default row and the seeded Latin
    hypercube this code draws, so the dataset is the benchmark it claims to be."""
    pool = json.loads(tg.POOL.read_text())
    for entry in pool["circuits"]:
        knobs, rows = tg.load_samples(tg.SAMPLES_DIR / f"{entry['id']}.json")
        vectors = tg.knob_vectors(knobs, tg.N_SAMPLES, tg.SEED, entry["id"])
        assert [r["x"] for r in rows] == vectors, entry["id"]
        assert [r["i"] for r in rows] == list(range(len(vectors)))
        assert {r["status"] for r in rows} <= set(tg.STATUSES)


def test_readme_tables_match_the_committed_results():
    pool = json.loads(tg.POOL.read_text())
    results = json.loads(tg.RESULTS.read_text())
    block = tg.README.read_text().split(tg.BEGIN_MARK, 1)[1].split(tg.END_MARK, 1)[0]
    assert block == f"\n\n{tg.render_tables(pool, results)}\n"


def test_evaluate_reads_the_sizing_result_without_error(monkeypatch):
    """``evaluate`` records any exception as an ``error`` row, so a renamed
    ``SizingResult`` field would silently empty the whole dataset."""
    import circuitgenome.sizer as sizer
    from circuitgenome.synthesizer.loader import load_topologies

    monkeypatch.setattr(sizer, "check_bias_soundness", lambda *a: (True, None))
    monkeypatch.setattr(sizer, "simulate_metrics", lambda *a: {"gain_db": 100.0})
    entry, spec_fields = _pool_entry("c04")
    topology = next(t for t in load_topologies() if t.name == entry["template"])
    tech, spec = sizer.load_tech(tg.TECH), sizer.SizingSpec(**spec_fields)
    knobs = tg.circuit_knobs(entry["netlist"], topology, tech, spec)
    assert "second_stage_current_ratio" in [k.name for k in knobs]
    assert "third_stage_current_ratio" not in [k.name for k in knobs]
    vectors = tg.knob_vectors(knobs, 1, tg.SEED, entry["id"])
    rows = []
    for values in vectors:
        intent, sample_spec = tg.apply_knobs(knobs, values, spec)
        rows.append(tg.evaluate(entry["netlist"], topology, tech, sample_spec, intent))
    (default, reference), (sample, result) = rows
    assert default["status"] == "simulated", default["detail"]
    assert default["pred_phase_margin_deg"] is not None
    assert default["meas_gain_db"] == 100.0
    assert tg.geometry_changes(result, reference) > 0
