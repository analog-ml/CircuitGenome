"""Single-circuit mode (``sizer/opamp/optimize.py`` and
``designer/single_circuit.py``), with a fake sizer and a fake simulator.

The ranking is tested on made-up points.  The runs size a real two-stage
op-amp's knob settings with a fake sizer whose power follows the second
stage's current ratio, and measure them with a fake bench, so no test needs
ngspice.
"""
from __future__ import annotations

import json
import math
import sys
from dataclasses import asdict
from functools import partial

import pytest

pytest.importorskip("cma")

from circuitgenome.designer import optimize  # noqa: E402
from circuitgenome.designer import single_circuit  # noqa: E402
from circuitgenome.recognizer import assign_slots, parse, recognize  # noqa: E402
from circuitgenome.sizer import (  # noqa: E402
    BEST_CRITERIA,
    SizingResult,
    SizingSpec,
    TransistorSizing,
    load_tech,
    normalized_margins,
    sized_netlist,
    worst_margin,
)
from circuitgenome.sizer.opamp import knob_search as ks  # noqa: E402
from circuitgenome.sizer.opamp import optimize as opt  # noqa: E402
from circuitgenome.sizer.opamp.gmid import intent_for_tech  # noqa: E402
from circuitgenome.sizer.opamp.optimize import (  # noqa: E402
    OptimizePoint,
    objective_value,
    optimize_knobs,
    point_rank,
    require_pycma,
)
from circuitgenome.synthesizer.netlist import to_flat_spice  # noqa: E402
from tests.synthesized import TWO_STAGE_SE, make_circuit  # noqa: E402

#: A gain floor and a power ceiling: one additive metric and one log one.
SPEC = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                  gain_min_db=60.0, power_max_w=1.0e-3)


def _point(measured: dict | None = None, status: str = "measured",
           predicted: dict | None = None) -> OptimizePoint:
    """A made-up point of a run, judged against :data:`SPEC`.

    :param measured: its measurement; empty when its bench set did not run.
    :param status: its status.
    :param predicted: the sizer's prediction for it.
    :returns: the point.
    """
    measured = measured or {}
    return OptimizePoint(0, 0, {}, status, "", predicted or {}, measured,
                         normalized_margins(measured, SPEC),
                         worst_margin(measured, SPEC) if measured else -math.inf)


#: Points from best to worst, whatever the objective: two passes, two misses,
#: two whose bench could not read a constrained metric, two stopped before
#: their bench and two the sizer could not size, with their distance from
#: the start.
LADDER = [
    (_point({"gain_db": 70.0, "power_w": 0.5e-3}), 0.0),
    (_point({"gain_db": 60.6, "power_w": 0.9e-3}), 0.0),
    (_point({"gain_db": 59.9, "power_w": 0.5e-3}), 0.0),          # misses by 0.17 %
    (_point({"gain_db": 30.0, "power_w": 0.5e-3}), 0.0),
    (_point({"gain_db": 70.0, "power_w": None}), 0.0),
    (_point({"gain_db": None, "power_w": None}), 0.0),
    (_point(status=".op failed", predicted={"gain_db": 90.0, "power_w": 0.1e-3}), 0.0),
    (_point(status="analytic gain gate", predicted={"gain_db": 40.0, "power_w": 0.1e-3}), 0.0),
    (_point(status="sizing raised"), 0.1),
    (_point(status="sizing failed"), 0.9),
]


# --------------------------------------------------------------------------
# The objective
# --------------------------------------------------------------------------

@pytest.mark.parametrize("objective", list(BEST_CRITERIA))
def test_a_pass_beats_every_miss_and_a_miss_every_unmeasured_point(objective):
    """The tiers keep the spec a hard constraint under every objective: the
    ladder's order is the order of the numbers CMA-ES is given."""
    ranks = [point_rank(point, SPEC, objective, distance) for point, distance in LADDER]
    values = [objective_value(*rank) for rank in ranks]
    assert values == sorted(values) and len(set(values)) == len(values)
    assert [tier for tier, _ in ranks][2:] == [2, 2, 3, 3, 4, 4, 5, 5]


@pytest.mark.parametrize("objective, winner", [
    ("most_robust", 0), ("highest_gain", 0), ("lowest_power", 1),
    ("highest_gbw", 0), ("highest_phase_margin", 0)])
def test_passes_rank_by_the_objective(objective, winner):
    """Pass 0 has more gain and margin, pass 1 less power.  GBW and phase
    margin were not measured, so those objectives fall back on the margin."""
    passes = [_point({"gain_db": 70.0, "power_w": 0.8e-3}),
              _point({"gain_db": 61.0, "power_w": 0.3e-3})]
    values = [objective_value(*point_rank(p, SPEC, objective, 0.0)) for p in passes]
    assert values.index(min(values)) == winner


def test_the_scalar_keeps_the_rank_order_exactly():
    """Every tier fills its own half-interval, infinite goodness included,
    so no goodness can lift a point into a better tier."""
    goods = [-math.inf, -1e12, -3.0, -1e-9, 0.0, 1e-9, 3.0, 1e12, math.inf]
    ranks = [(tier, g) for tier in range(6) for g in goods]
    by_value = sorted(ranks, key=lambda rank: objective_value(*rank))
    assert by_value == sorted(ranks, key=lambda rank: (rank[0], -rank[1]))
    for tier in range(5):
        assert objective_value(tier, -math.inf) < objective_value(tier + 1, math.inf)


# --------------------------------------------------------------------------
# Runs, with a fake sizer and simulator
# --------------------------------------------------------------------------

#: The run's spec: the start (ratio 2) draws 0.198 mW and measures 0.202 mW,
#: just over the ceiling; a lower second-stage ratio passes.
RUN_SPEC = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      gain_min_db=65.0, power_max_w=0.2e-3)


def _fake_size(parsed, sr_result, fbr_result, topology, tech, spec, intent=None):
    """Gain rises with the input stage's channel length, power with the
    second stage's current ratio; a low bias-generator gm/Id is flagged for
    the fake ``.op`` check (:func:`_op_rails_at_low_bias_gm_id`)."""
    blocks = (intent or intent_for_tech(tech.name)).block_intents
    low_bias = blocks["bias_generator"].gm_id < 8.0
    return SizingResult(
        transistors={"m1": TransistorSizing("m1", 1.0, 1.0, 1e-5, 0.8, 0.2)},
        resistors={}, capacitors={}, margins={}, solver_status="GMID",
        metrics={"gain_db": 50.0 + 10.0 * blocks["input_stage"].l_mult,
                 "power_w": spec.ibias * spec.vdd * (1.0 + spec.second_stage_current_ratio)},
        bias_feasible=True, warnings=["low bias gm/Id"] if low_bias else [])


def _fake_simulate(netlist_text, sizing, tech, spec):
    """Gain 2 dB below the prediction, power 2 % above it."""
    return {**sizing.metrics, "gain_db": sizing.metrics["gain_db"] - 2.0,
            "power_w": sizing.metrics["power_w"] * 1.02, "notes": ["fake bench"]}


def _op_rails_at_low_bias_gm_id(netlist_text, sizing, tech, spec):
    """The fake ``.op`` check: it fails where the fake sizer flagged it."""
    if sizing.warnings:
        return False, "the operating point rails"
    return True, ""


def _op_always_rails(netlist_text, sizing, tech, spec):
    """A fake ``.op`` check that never passes."""
    return False, "the operating point rails"


@pytest.fixture(scope="module")
def two_stage():
    """A two-stage single-ended op-amp: ``(netlist, parsed, sr, fbr, topology, tech)``."""
    topology, circuit = make_circuit(TWO_STAGE_SE)
    netlist = to_flat_spice(circuit)
    parsed = parse(netlist)
    sr = recognize(parsed)
    return netlist, parsed, sr, assign_slots(sr, topology), topology, load_tech("gf180mcu")


def _run(two_stage, budget, check_bias=_op_rails_at_low_bias_gm_id, **options):
    """:func:`optimize_knobs` on the two-stage op-amp with the fake bench.

    :param two_stage: the fixture.
    :param budget: the budget.
    :param check_bias: the fake ``.op`` check.
    :param options: more keyword arguments, e.g. ``seed``.
    :returns: the result.
    """
    netlist, parsed, sr, fbr, topology, tech = two_stage
    options.setdefault("spec", RUN_SPEC)
    spec = options.pop("spec")
    return optimize_knobs(parsed, sr, fbr, topology, tech, spec, netlist,
                          budget=budget, simulate=_fake_simulate,
                          check_bias=check_bias, **options)


def test_a_run_starts_at_the_default_and_finds_a_robust_pass(two_stage, monkeypatch):
    monkeypatch.setattr(ks, "size_circuit", _fake_size)
    result = _run(two_stage, budget=60)
    start = result.trace[0]
    assert start.generation == 0 and start.status == "measured"
    assert {k.name: k.default for k in result.knobs} == start.knobs
    assert start.worst_margin < 0
    best = result.trace[result.best]
    assert result.met and best.worst_margin > 0
    assert best.knobs["second_stage_current_ratio"] < 2.0
    assert result.measured["notes"] == ["fake bench"]
    assert result.sizing.metrics["power_w"] < 0.2e-3 / 1.02


def test_the_budget_counts_bench_sets_and_is_never_exceeded(two_stage, monkeypatch):
    """Points that fail ``.op`` cost no bench set; the last generation is cut
    to what is left, so the budget holds exactly."""
    monkeypatch.setattr(ks, "size_circuit", _fake_size)
    result = _run(two_stage, budget=25)
    assert result.stop == "budget"
    assert any(p.status == ".op failed" for p in result.trace)
    assert result.bench_sets == sum(p.status == "measured" for p in result.trace)
    assert 25 - result.popsize < result.bench_sets <= 25
    assert len(result.trace) == result.bench_sets + result.unmeasured
    last = [p for p in result.trace if p.generation == result.trace[-1].generation]
    assert len(last) < result.popsize


def test_points_stopped_before_their_bench_are_capped_by_the_budget(two_stage, monkeypatch):
    monkeypatch.setattr(ks, "size_circuit", _fake_size)
    result = _run(two_stage, budget=15, check_bias=_op_always_rails)
    assert result.stop == "unmeasured cap"
    assert result.bench_sets == 0 and len(result.trace) == 15
    assert not result.met and result.measured == {}
    assert result.trace[result.best].status == ".op failed"


def test_the_same_seed_gives_the_same_run(two_stage, monkeypatch):
    monkeypatch.setattr(ks, "size_circuit", _fake_size)
    first, again = (_run(two_stage, budget=25, seed=7) for _ in range(2))
    other = _run(two_stage, budget=25, seed=8)
    assert [asdict(p) for p in first.trace] == [asdict(p) for p in again.trace]
    assert [p.knobs for p in first.trace[1:]] != [p.knobs for p in other.trace[1:]]


def _bench_from_prediction(netlist_text, sizing, tech, spec):
    """A fake bench for the real sizer: what it predicted, gain 2 dB lower."""
    gain = sizing.metrics.get("gain_db")
    return {**sizing.metrics, "gain_db": None if gain is None else gain - 2.0}


def _bias_sound(netlist_text, sizing, tech, spec):
    """A fake ``.op`` check that always passes."""
    return True, ""


@pytest.mark.slow
def test_workers_do_not_change_the_run(two_stage):
    """The real sizer, in this process and in two spawned workers, gives the
    same trace: the seed alone fixes a run."""
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=45.0,
                      gbw_min_hz=2e6, power_max_w=0.3e-3)
    netlist, parsed, sr, fbr, topology, tech = two_stage
    runs = [optimize_knobs(parsed, sr, fbr, topology, tech, spec, netlist, budget=21,
                           workers=workers, seed=3, simulate=_bench_from_prediction,
                           check_bias=_bias_sound)
            for workers in (1, 2)]
    assert runs[0].bench_sets > 1
    assert [asdict(p) for p in runs[0].trace] == [asdict(p) for p in runs[1].trace]


# --------------------------------------------------------------------------
# What a run refuses
# --------------------------------------------------------------------------

def test_without_pycma_a_run_says_how_to_install_it(two_stage, monkeypatch):
    monkeypatch.setitem(sys.modules, "cma", None)
    with pytest.raises(RuntimeError, match=r"circuitgenome\[optimize\]"):
        require_pycma()
    with pytest.raises(RuntimeError, match=r"circuitgenome\[optimize\]"):
        _run(two_stage, budget=10)


@pytest.mark.parametrize("objective, spec, budget, message", [
    ("best_looking", RUN_SPEC, 10, "unknown objective"),
    ("most_robust", SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12), 10,
     "constrains no metric"),
    ("most_robust", RUN_SPEC, 0, "at least 1"),
])
def test_a_run_refuses_what_it_cannot_rank(two_stage, objective, spec, budget, message):
    with pytest.raises(ValueError, match=message):
        _run(two_stage, budget=budget, objective=objective, spec=spec)


def test_a_metric_objective_runs_on_a_spec_that_constrains_nothing(two_stage, monkeypatch):
    monkeypatch.setattr(ks, "size_circuit", _fake_size)
    result = _run(two_stage, budget=12, objective="lowest_power",
                  spec=SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12))
    assert result.met
    powers = [p.measured["power_w"] for p in result.trace if p.measured]
    assert result.trace[result.best].measured["power_w"] == min(powers)


# --------------------------------------------------------------------------
# optimize(): from a netlist file to the exported design
# --------------------------------------------------------------------------

def _fake_designer_run(monkeypatch):
    """Make :func:`optimize` run without ngspice: the real sizer, a fake
    bench and ``.op`` check."""
    monkeypatch.setattr(single_circuit, "ngspice_available", lambda: True)
    monkeypatch.setattr(single_circuit, "optimize_knobs",
                        partial(opt.optimize_knobs, simulate=_bench_from_prediction,
                                check_bias=_bias_sound))


@pytest.fixture()
def netlist_file(two_stage, tmp_path):
    """The two-stage op-amp's netlist, written to a file."""
    path = tmp_path / "circuit.ckt"
    path.write_text(two_stage[0], encoding="utf-8")
    return path


def test_optimize_writes_the_best_netlist_and_the_trace(netlist_file, two_stage,
                                                        monkeypatch, tmp_path):
    _fake_designer_run(monkeypatch)
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=45.0,
                      power_max_w=0.3e-3)
    lines = []
    result = optimize(netlist_file, TWO_STAGE_SE, spec, tmp_path / "out", budget=12,
                      progress=lines.append)
    out = tmp_path / "out"
    # Named after the netlist file: the .subckt name can be too long for a file.
    sized = (out / "circuit_sized.ckt").read_text(encoding="utf-8")
    assert sized == sized_netlist(two_stage[0], result.sizing)
    assert (out / "circuit_sized.gf180mcu_3v3.spice").exists()
    trace = json.loads((out / "circuit_trace.json").read_text(encoding="utf-8"))
    assert trace["objective"] == "most_robust" and trace["budget"] == 12
    assert trace["met"] == result.met and trace["best"] == result.best
    assert trace["bench_sets"] == result.bench_sets
    assert len(trace["evaluations"]) == len(result.trace)
    assert trace["evaluations"][0]["knobs"] == {k.name: k.default for k in result.knobs}
    assert lines[0].startswith(f"{two_stage[1].name} ({TWO_STAGE_SE}") and "start:" in lines[1]


def test_optimize_writes_the_closest_miss_when_nothing_passes(netlist_file, monkeypatch,
                                                              tmp_path):
    _fake_designer_run(monkeypatch)
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=45.0,
                      power_max_w=1e-6)
    result = optimize(netlist_file, TWO_STAGE_SE, spec, tmp_path, budget=12)
    assert not result.met and result.sizing is not None
    assert (tmp_path / "circuit_sized.ckt").exists()
    trace = (tmp_path / "circuit_trace.json").read_text(encoding="utf-8")
    assert json.loads(trace)["met"] is False


def test_optimize_needs_ngspice_and_pycma(netlist_file, monkeypatch, tmp_path):
    monkeypatch.setattr(single_circuit, "ngspice_available", lambda: False)
    with pytest.raises(RuntimeError, match="ngspice"):
        optimize(netlist_file, TWO_STAGE_SE, RUN_SPEC, tmp_path)
    monkeypatch.setattr(single_circuit, "ngspice_available", lambda: True)
    monkeypatch.setitem(sys.modules, "cma", None)
    with pytest.raises(RuntimeError, match=r"circuitgenome\[optimize\]"):
        optimize(netlist_file, TWO_STAGE_SE, RUN_SPEC, tmp_path)


# --------------------------------------------------------------------------
# The command line
# --------------------------------------------------------------------------

def test_cli_optimize_defaults():
    from circuitgenome.cli import _parse_args
    args = _parse_args(["optimize", "c.ckt", "--topology", TWO_STAGE_SE,
                        "--spec", "s.yaml", "-o", "out"])
    assert (args.objective, args.budget, args.workers, args.seed, args.tech) == (
        "most_robust", 300, 1, 0, "gf180mcu")
    with pytest.raises(SystemExit):
        _parse_args(["optimize", "c.ckt", "--topology", TWO_STAGE_SE,
                     "--spec", "s.yaml", "-o", "out", "--objective", "best_looking"])


def test_cli_optimize_prints_the_best_point_and_writes_it(netlist_file, monkeypatch,
                                                          tmp_path, capsys):
    from circuitgenome.cli import main
    _fake_designer_run(monkeypatch)
    spec = tmp_path / "spec.yaml"
    spec.write_text("vdd: 3.3\nvss: 0.0\nibias: 2.0e-5\ncl: 5.0e-12\n"
                    "gain_min_db: 45.0\npower_max_w: 3.0e-4\n", encoding="utf-8")
    main(["optimize", str(netlist_file), "--topology", TWO_STAGE_SE, "--spec", str(spec),
          "-o", str(tmp_path / "out"), "--budget", "25"])
    out = capsys.readouterr().out
    assert "  start: misses the spec" in out and "generation   1:" in out
    assert "Stopped (budget): 25 bench sets" in out
    assert "Best point: #" in out and "meets the spec" in out
    assert "Open-loop gain" in out and "[spec ≥ 45.00 dB]" in out
    assert "knobs moved: " in out
    assert f"Best sized netlist + trace written to {tmp_path / 'out'}/" in out
    assert (tmp_path / "out" / "circuit_sized.ckt").exists()


def test_cli_optimize_errors_without_pycma(netlist_file, monkeypatch, tmp_path, capsys):
    from circuitgenome.cli import main
    monkeypatch.setattr(single_circuit, "ngspice_available", lambda: True)
    monkeypatch.setitem(sys.modules, "cma", None)
    spec = tmp_path / "spec.yaml"
    spec.write_text("vdd: 3.3\nvss: 0.0\nibias: 2.0e-5\ncl: 5.0e-12\ngain_min_db: 45.0\n",
                    encoding="utf-8")
    with pytest.raises(SystemExit) as exc:
        main(["optimize", str(netlist_file), "--topology", TWO_STAGE_SE,
              "--spec", str(spec), "-o", str(tmp_path / "out")])
    assert exc.value.code == 1
    assert "pycma" in capsys.readouterr().err


# --------------------------------------------------------------------------
# The numbers docs/theory/single_circuit_mode.rst quotes
# --------------------------------------------------------------------------

def _knob_count(template: str) -> int:
    """How many knobs the first circuit of a template has on GF180.

    :param template: the template's name.
    :returns: the count.
    """
    topology, circuit = make_circuit(template)
    sr = recognize(parse(to_flat_spice(circuit)))
    return len(ks.circuit_knobs(assign_slots(sr, topology), topology, load_tech("gf180mcu"),
                                RUN_SPEC))


def test_docs_single_circuit_mode_generations():
    """pycma's population for 5, 9 and 16 knobs, the generations a default
    budget leaves, and the reach of three first steps from mid-range."""
    cma = require_pycma()
    popsize = {d: cma.CMAEvolutionStrategy([0.5] * d, opt.SIGMA0,
                                           {"verbose": -9, "verb_log": 0}).popsize
               for d in (5, 9, 16)}
    assert popsize == {5: 8, 9: 10, 16: 12}
    budget = 300
    assert (budget // popsize[16], budget // popsize[5]) == (25, 37)
    assert 0.5 + 3 * opt.SIGMA0 >= 1.0 and 0.5 - 3 * opt.SIGMA0 <= 0.0
    assert _knob_count("one_stage_opamp") == 5
    assert _knob_count(TWO_STAGE_SE) == 9


@pytest.mark.slow
def test_docs_single_circuit_mode_most_knobs():
    """A buffered three-stage fully-differential op-amp has the most knobs."""
    assert _knob_count("three_stage_opamp_nmc_buffered_fully_differential") == 16
