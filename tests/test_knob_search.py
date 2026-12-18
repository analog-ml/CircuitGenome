"""Tests for the knob search (``sizer/opamp/knob_search.py``, issue #373).

ngspice never runs.  Most tests give :func:`search_pool` a made-up pool of
two-knob settings and an ``evaluate`` that "measures" each one by a formula;
one runs :func:`knob_search` with a fake sizer and simulator.  The replay
benchmark at the end runs the search on the committed knob-search benchmark
(``examples/knob_search_benchmark/``), with the recorded measurements in place
of SPICE.
"""
from __future__ import annotations

import json
import math
import statistics
import zlib
from pathlib import Path

import pytest

pytest.importorskip("sklearn")

from circuitgenome.recognizer import assign_slots, parse, recognize  # noqa: E402
from circuitgenome.sizer import (  # noqa: E402
    OPAMP_METRICS,
    SizingResult,
    SizingSpec,
    TransistorSizing,
    load_tech,
    worst_margin,
)
from circuitgenome.sizer.opamp import knob_search as ks  # noqa: E402
from circuitgenome.sizer.opamp.gmid import intent_for_tech  # noqa: E402
from circuitgenome.sizer.opamp.knob_search import (  # noqa: E402
    EARLY_GIVE_UP_MARGIN,
    GIVE_UP_POINTS,
    OP_FAILURE_CAP,
    Candidate,
    knob_search,
    search_pool,
)
from circuitgenome.sizer.opamp.knob_space import Knob  # noqa: E402
from circuitgenome.synthesizer.netlist import to_flat_spice  # noqa: E402
from tests.synthesized import TWO_STAGE_SE, make_circuit  # noqa: E402

#: A gain floor and a power ceiling: one additive metric and one log one.
SPEC = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                  gain_min_db=60.0, power_max_w=1.0e-3)
#: The same, with a power ceiling no knob setting reaches, though close enough
#: (the pool's best forecast is about −0.2) that the search does not give up
#: before its first pick.
HOPELESS = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      gain_min_db=60.0, power_max_w=0.65e-3)


def _candidate(a: float, b: float) -> Candidate:
    """A made-up knob setting: predicted gain rises with knob ``a``, predicted
    power falls with knob ``b``.

    :param a: knob ``a``'s position, 0 to 1.
    :param b: knob ``b``'s position, 0 to 1.
    :returns: the candidate.
    """
    return Candidate({"a": a, "b": b}, (a, b),
                     {"gain_db": 52.0 + 16.0 * a, "power_w": 1.4e-3 * (1.0 - 0.5 * b)})


#: The start, at the middle of the knob box: it misses both specs.
START = _candidate(0.5, 0.5)
#: An 8 × 8 grid over the knob box.
POOL = [_candidate((i + 0.5) / 8, (j + 0.5) / 8) for i in range(8) for j in range(8)]


def _measure(candidate: Candidate) -> dict:
    """What the fake simulator measures: gain 2 dB (and more as knob ``b``
    rises) below the prediction, power 5 % above it.

    :param candidate: the knob setting.
    :returns: the measured metrics.
    """
    return {"gain_db": candidate.predicted["gain_db"] - 2.0 - candidate.position[1],
            "power_w": candidate.predicted["power_w"] * 1.05}


def _evaluator(pool=POOL, op_fails=lambda c: False, measure=_measure):
    """An ``evaluate`` for :func:`search_pool`, and the pool indices it was asked for.

    :param pool: the pool it measures.
    :param op_fails: which candidates fail the ``.op`` check.
    :param measure: the fake simulator.
    :returns: ``(evaluate, asked)``.
    """
    asked = []

    def evaluate(index):
        asked.append(index)
        if op_fails(pool[index]):
            return {}, "the operating point rails"
        return measure(pool[index]), ""
    return evaluate, asked


def _op_fails_top_left(candidate: Candidate) -> bool:
    """``.op`` fails where knob ``b`` is high and knob ``a`` low: right where
    the prediction rule looks first on the hopeless spec."""
    a, b = candidate.position
    return b > 0.8 and a < 0.3


# --------------------------------------------------------------------------
# The rules of the search
# --------------------------------------------------------------------------

def test_the_start_misses_and_the_search_stops_at_the_first_pass():
    evaluate, asked = _evaluator()
    trace, best, stop = search_pool(START, _measure(START), POOL, SPEC, evaluate,
                                    budget=30, seed=0)
    assert trace[0].worst_margin < 0 and trace[0].chosen_by == "start"
    assert stop == "met"
    assert trace[-1].worst_margin >= 0 and best == len(trace) - 1
    assert all(r.worst_margin < 0 for r in trace[:-1])
    assert len(asked) == len(trace) - 1


def test_it_gives_up_once_there_are_enough_points_and_no_chance():
    evaluate, _ = _evaluator()
    trace, _, stop = search_pool(START, _measure(START), POOL, HOPELESS, evaluate,
                                 budget=40, seed=0)
    assert stop == "give up"
    # Not one point earlier: the rule waits for GIVE_UP_POINTS measured points.
    assert len(trace) == GIVE_UP_POINTS
    assert [r.chosen_by for r in trace[1:10]] == ["prediction"] * 9
    assert all(r.chosen_by == "model" and r.chance is not None for r in trace[10:])


def test_the_budget_counts_the_start():
    evaluate, asked = _evaluator()
    trace, _, stop = search_pool(START, _measure(START), POOL, HOPELESS, evaluate,
                                 budget=5, seed=0)
    assert stop == "budget"
    assert len(asked) == 4 and len(trace) == 5


def test_op_failures_cost_no_budget_but_are_capped():
    evaluate, asked = _evaluator(op_fails=lambda c: True)
    trace, best, stop = search_pool(START, _measure(START), POOL, SPEC, evaluate,
                                    budget=5, seed=0)
    assert stop == ".op cap"
    assert len(asked) == OP_FAILURE_CAP
    assert all(r.problem and r.worst_margin == -math.inf for r in trace[1:])
    assert best == 0


def test_op_failures_train_the_classifier_and_never_the_error_models(monkeypatch):
    import sklearn.gaussian_process as gp

    fitted_on = []          # every point an error model was fitted on
    real_model_data = ks._model_data

    def spy_model_data(metric, measured_points, direct):
        fitted_on.extend(c.position for c, _ in measured_points)
        return real_model_data(metric, measured_points, direct)

    labels = []

    class SpyClassifier(gp.GaussianProcessClassifier):
        def fit(self, X, y):
            labels.append(list(y))
            return super().fit(X, y)

    monkeypatch.setattr(ks, "_model_data", spy_model_data)
    monkeypatch.setattr(gp, "GaussianProcessClassifier", SpyClassifier)
    evaluate, _ = _evaluator(op_fails=_op_fails_top_left)
    trace, _, _ = search_pool(START, _measure(START), POOL, HOPELESS, evaluate,
                              budget=40, seed=0)
    failed = {POOL[r.pool_index].position for r in trace if r.problem}
    assert failed, "the scenario should hit the .op failure region"
    assert not failed & set(fitted_on)
    assert labels and all(0 in y and 1 in y for y in labels)
    assert len(labels[-1]) == len(trace)       # every point that reached SPICE


def test_it_never_returns_worse_than_the_start():
    def worse(candidate):
        return {"gain_db": 40.0, "power_w": 2.0e-3}
    evaluate, _ = _evaluator(measure=worse)
    trace, best, stop = search_pool(START, _measure(START), POOL, SPEC, evaluate,
                                    budget=4, seed=0)
    assert stop == "budget" and best == 0
    assert all(r.worst_margin < trace[0].worst_margin for r in trace[1:])


def test_a_fixed_seed_gives_the_same_search():
    runs = []
    for _ in range(2):
        evaluate, _ = _evaluator(op_fails=_op_fails_top_left)
        runs.append(search_pool(START, _measure(START), POOL, HOPELESS, evaluate,
                                budget=40, seed=7))
    assert runs[0] == runs[1]


def test_the_start_records_the_pools_best_shifted_prediction():
    """The start's ``predicted_margin`` is the best worst margin any candidate's
    prediction reaches once shifted by the start's own prediction error; the
    first prediction pick is that candidate."""
    evaluate, _ = _evaluator()
    trace, _, _ = search_pool(START, _measure(START), POOL, SPEC, evaluate,
                              budget=30, seed=0)
    assert trace[0].predicted_margin == trace[1].predicted_margin
    a, b = trace[1].knobs["a"], trace[1].knobs["b"]
    gain = 52.0 + 16.0 * a - 2.5               # the start read 2.5 dB low
    power = 1.4e-3 * (1.0 - 0.5 * b) * 1.05    # and 5 % high
    assert trace[0].predicted_margin == pytest.approx(
        min((gain - 60.0) / 60.0, (1.0e-3 - power) / 1.0e-3))


def _spec_with_forecast(margin: float) -> SizingSpec:
    """The gain-and-power spec, with the power ceiling that puts the pool's
    best forecast at ``margin``.

    The pool's lowest predicted power, shifted by the start's 5 % prediction
    error, is the best power any candidate forecasts, and the gain margin of
    the best such candidate is positive, so the power margin is the forecast.

    :param margin: the forecast wanted, below 0.
    :returns: the spec.
    """
    lowest_power = min(c.predicted["power_w"] for c in POOL) * 1.05
    return SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      gain_min_db=60.0, power_max_w=lowest_power / (1.0 - margin))


def test_it_gives_up_before_its_first_pick_when_the_forecast_is_too_low():
    """Below EARLY_GIVE_UP_MARGIN the search stops at the start: nothing is
    picked, so no ``.op`` check and no bench set runs, and the stop says why."""
    evaluate, asked = _evaluator()
    spec = _spec_with_forecast(EARLY_GIVE_UP_MARGIN - 0.01)
    trace, best, stop = search_pool(START, _measure(START), POOL, spec, evaluate,
                                    budget=30, seed=0)
    assert trace[0].predicted_margin == pytest.approx(EARLY_GIVE_UP_MARGIN - 0.01)
    assert stop == "forecast"
    assert asked == [] and len(trace) == 1 and best == 0


def test_a_forecast_just_above_the_threshold_runs_the_search():
    evaluate, asked = _evaluator()
    spec = _spec_with_forecast(EARLY_GIVE_UP_MARGIN + 0.01)
    trace, _, stop = search_pool(START, _measure(START), POOL, spec, evaluate,
                                 budget=5, seed=0)
    assert trace[0].predicted_margin == pytest.approx(EARLY_GIVE_UP_MARGIN + 0.01)
    assert stop == "budget" and len(asked) == 4
    assert [r.chosen_by for r in trace[1:]] == ["prediction"] * 4


# --------------------------------------------------------------------------
# The models
# --------------------------------------------------------------------------

def _swing_spec() -> SizingSpec:
    """A spec that constrains only the high output swing edge.

    :returns: the spec.
    """
    return SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, output_swing_max_v=3.2)


def test_a_metric_the_sizer_does_not_predict_is_modelled_on_its_measurement():
    """No candidate predicts the swing, so its model learns the measured swing
    itself (2.5 V + 1 V × knob a): a candidate where it measures high gets the
    better chance."""
    spec = _swing_spec()
    def unpredicted(a):
        return Candidate({"a": a}, (a,), {"output_swing_max_v": None})
    points = [(unpredicted(a / 10), {"output_swing_max_v": 2.5 + a / 10}) for a in range(10)]
    low, high = unpredicted(0.05), unpredicted(0.95)
    chances = ks._log_chances([low, high], unpredicted(0.5), points,
                              [(c.position, True) for c, _ in points], spec, seed=0)
    assert chances[1] > math.log(0.5) > chances[0]


def test_a_metric_with_fewer_than_three_points_has_no_say():
    spec = _swing_spec()
    def unpredicted(a):
        return Candidate({"a": a}, (a,), {"output_swing_max_v": None})
    points = [(unpredicted(a), {"output_swing_max_v": 2.0}) for a in (0.1, 0.9)]
    chances = ks._log_chances([unpredicted(0.3), unpredicted(0.7)], unpredicted(0.5),
                              points, [(c.position, True) for c, _ in points], spec, seed=0)
    assert chances == [0.0, 0.0]


def test_an_open_loop_reading_past_the_bench_ceiling_is_not_an_error_point():
    """Gain, GBW and phase margin of a sizing the open-loop bench cannot read
    say nothing about the prediction error (#370's rule)."""
    gain = next(m for m in OPAMP_METRICS if m.key == "gain_db")
    readable = Candidate({}, (0.1,), {"gain_db": 80.0}, open_loop_measurable=True)
    unreadable = Candidate({}, (0.9,), {"gain_db": 250.0}, open_loop_measurable=False)
    points = [(readable, {"gain_db": 78.0}), (unreadable, {"gain_db": 120.0})]
    assert ks._model_data(gain, points, direct=False) == ([(0.1,)], [-2.0])


# --------------------------------------------------------------------------
# The live search, with a fake sizer and simulator
# --------------------------------------------------------------------------

def test_knob_search_sizes_a_pool_screens_it_and_measures_its_picks(monkeypatch):
    """Power falls with the second stage's current ratio, one of the knobs; a
    long tail-source channel is not bias-feasible and a short input channel
    trips the analytic gain gate, so both are screened out before SPICE."""
    topology, circuit = make_circuit(TWO_STAGE_SE)
    netlist = to_flat_spice(circuit)
    parsed = parse(netlist)
    sr = recognize(parsed)
    fbr = assign_slots(sr, topology)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      gain_min_db=60.0, power_max_w=0.17e-3)

    def fake_size(parsed, sr_result, fbr_result, topology, tech, spec, intent=None):
        blocks = (intent or intent_for_tech(tech.name)).block_intents
        power = spec.ibias * spec.vdd * (1.0 + spec.second_stage_current_ratio)
        return SizingResult(
            transistors={"m1": TransistorSizing("m1", 1.0, 1.0, 1e-5, 0.8, 0.2)},
            resistors={}, capacitors={}, margins={}, solver_status="GMID",
            metrics={"gain_db": 70.0 if blocks["input_stage"].l_mult > 1.2 else 50.0,
                     "power_w": power},
            bias_feasible=blocks["tail_current"].l_mult < 7.0)

    def fake_simulate(netlist_text, sizing, tech, spec):
        return {**sizing.metrics, "power_w": sizing.metrics["power_w"] * 1.02,
                "notes": ["fake bench"]}

    monkeypatch.setattr(ks, "size_circuit", fake_size)
    start = fake_size(parsed, sr, fbr, topology, tech, spec)
    result = knob_search(parsed, sr, fbr, topology, tech, spec, netlist, start,
                         fake_simulate(netlist, start, tech, spec), budget=30,
                         simulate=fake_simulate, check_bias=lambda *a: (True, ""))
    assert result.stop == "met" and result.round == len(result.trace) - 1
    assert result.trace[0].knobs["second_stage_current_ratio"] == 2.0
    assert result.trace[-1].knobs["second_stage_current_ratio"] < 1.6
    assert result.measured["notes"] == ["fake bench"]
    assert worst_margin(result.measured, spec) >= 0
    assert result.sizing.metrics["power_w"] < start.metrics["power_w"]
    assert result.screened_out["not bias-feasible"] > 0
    assert result.screened_out["analytic gain gate"] > 0
    assert result.bench_sets == len(result.trace) - 1 and result.op_failures == 0


# --------------------------------------------------------------------------
# The replay benchmark (#373 decision 12)
# --------------------------------------------------------------------------

BENCHMARK = Path(__file__).resolve().parents[1] / "examples" / "knob_search_benchmark"
#: A replay that has not reached its target after this many picks scores it.
CAP = 30


class _TargetReached(Exception):
    """Raised by the replay's ``evaluate`` once a target row is picked."""


def _replay(entry: dict, spec_fields: dict) -> tuple[int | None, float, bool]:
    """Replay the knob search on one benchmark circuit's committed samples.

    The menu is the circuit's Latin hypercube rows the live search could pick:
    those that reached SPICE (measured, or failed ``.op``) and that the
    analytic gain gate would not stop.  The targets are the rows that pass the
    spec; when none does, the rows with the menu's best worst margin.

    :param entry: the circuit's ``pool.json`` entry.
    :param spec_fields: its spec.
    :returns: ``(search, random order, can pass)``: the picks the search took
        to reach a target (:data:`CAP` when it stopped first, ``None`` when
        it gave up before its first pick on the forecast), the exact expected
        picks of a random order, capped the same way, and whether some row
        passes.
    """
    spec = SizingSpec(**spec_fields)
    data = json.loads((BENCHMARK / "samples" / f"{entry['id']}.json").read_text(encoding="utf-8"))
    knobs = [Knob(**k) for k in data["knobs"]]
    rows = [dict(zip(data["columns"], values)) for values in data["rows"]]

    def candidate(row):
        return Candidate({k.name: row[f"knob_{k.name}"] for k in knobs},
                         tuple(k.unit_of(row[f"knob_{k.name}"]) for k in knobs),
                         {m.key: row[f"pred_{m.key}"] for m in OPAMP_METRICS},
                         bool(row["open_loop_measurable"]))

    def measured(row):
        return {m.key: row[f"meas_{m.key}"] for m in OPAMP_METRICS}

    menu = [r for r in rows[1:] if r["status"] in ("simulated", "bias_infeasible_spice")
            and not r["gain_gated"]]
    worst = [worst_margin(measured(r), spec) if r["status"] == "simulated" else -math.inf
             for r in menu]
    best = max(worst)
    targets = {i for i, w in enumerate(worst) if (w >= 0 if best >= 0 else w == best)}
    picks = 0

    def evaluate(index):
        nonlocal picks
        picks += 1
        if index in targets:
            raise _TargetReached
        if menu[index]["status"] != "simulated":
            return {}, menu[index]["detail"] or ".op failed"
        return measured(menu[index]), ""

    try:
        _, _, stop = search_pool(candidate(rows[0]), measured(rows[0]),
                                 [candidate(r) for r in menu], spec, evaluate,
                                 budget=CAP, seed=zlib.crc32(entry["netlist"].encode()))
        search = None if stop == "forecast" else CAP
    except _TargetReached:
        search = min(picks, CAP)
    n, k = len(menu), len(targets)
    random_order = sum(math.comb(n - k, t) / math.comb(n, t) for t in range(CAP))
    return search, random_order, best >= 0


def test_docs_knob_search_replay_beats_random_order():
    """On the committed benchmark's circuits that can pass, the search finds a
    pass in fewer picks than random order, as the median over those circuits.

    The rule since the early give-up: a circuit no menu row passes may give
    up before its first pick on the forecast (``EARLY_GIVE_UP_MARGIN``).  That
    stop is right, so it is counted and reported, not scored as a miss.  A
    circuit some row passes must never give up that way.  The theory page
    quotes both medians, the number of circuits that cannot pass, how many of
    them give up on the forecast, and how many circuits that can pass the
    prediction picks alone settle within 2 picks."""
    pool = json.loads((BENCHMARK / "pool.json").read_text(encoding="utf-8"))
    scores = [_replay(c, pool["specs"][c["spec"]]) for c in pool["circuits"]]
    passing = [(s, r) for s, r, can_pass in scores if can_pass]
    hopeless = [s for s, _, can_pass in scores if not can_pass]
    gave_up_early = sum(s is None for s in hopeless)
    assert all(s is not None for s, _ in passing)
    search = statistics.median(s for s, _ in passing)
    random_order = statistics.median(r for _, r in passing)
    print(f"replay on the {len(passing)} circuits that can pass: median picks "
          f"search {search}, random order {random_order:.2f}; {gave_up_early} of "
          f"the {len(hopeless)} that cannot gave up on the forecast")
    assert search < random_order
    assert (search, round(random_order, 1)) == (1, 3.6)
    assert (len(hopeless), gave_up_early) == (9, 6)
    assert sum(s <= 2 for s, _ in passing) == 11
