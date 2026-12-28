"""Tests for the Designer module (circuitgenome/designer)."""
from __future__ import annotations

import json
import sys
from itertools import islice

import pytest

from circuitgenome.designer import DesignSolution, design
from circuitgenome.designer.designer import _best_points, _evaluate_candidate, _write_report
from circuitgenome.designer.models import DesignReport
from circuitgenome.sizer import (
    BEST_CRITERIA,
    analytic_gain_gate,
    load_tech,
    ngspice_available,
    normalized_margins,
    SizingSpec,
    worst_margin,
)
from circuitgenome.synthesizer import enumerate_circuits, to_flat_spice
from circuitgenome.synthesizer.loader import load_modules, load_topologies


# ---------------------------------------------------------------------------
# Margin / acceptance logic (no ngspice needed)
# ---------------------------------------------------------------------------

def _spec(**kw):
    return SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, **kw)


def test_margins_min_and_max_specs():
    spec = _spec(gain_min_db=50, power_max_w=1e-3)
    m = normalized_margins({"gain_db": 60.0, "power_w": 5e-4}, spec)
    assert m["gain_db"] == pytest.approx(0.2)   # (60-50)/50
    assert m["power_w"] == pytest.approx(0.5)   # (1m-0.5m)/1m


def test_margins_failing_spec_is_negative():
    spec = _spec(gbw_min_hz=2e6)
    m = normalized_margins({"gbw_hz": 1e6}, spec)
    assert m["gbw_hz"] == pytest.approx(-0.5)


def test_margins_unmeasured_metric_is_skipped_not_failed():
    # A constrained metric ngspice returned None for must not appear (it is
    # unverified, not failed) — and unconstrained metrics never appear.
    spec = _spec(slew_rate_min_vps=1e6, gain_min_db=40)
    m = normalized_margins({"slew_rate_vps": None, "gain_db": 50.0, "gbw_hz": 1e6}, spec)
    assert "slew_rate_vps" not in m
    assert "gbw_hz" not in m
    assert m == {"gain_db": pytest.approx(0.25)}


def _fake_sizing(gain_db=None):
    """A sizing with one device and the given predicted gain.

    :param gain_db: the predicted gain, or ``None`` for no prediction.
    :returns: the sizing.
    """
    from circuitgenome.sizer import SizingResult, TransistorSizing
    return SizingResult(
        transistors={"m1": TransistorSizing("m1", 1.0, 1.0, 1e-5, 0.8, 0.2)},
        resistors={}, capacitors={}, margins={}, solver_status="GMID",
        metrics={} if gain_db is None else {"gain_db": gain_db})


_FAKE_SIZING = _fake_sizing()


def _first_netlist(topology):
    """The flat netlist of a template's first enumerated circuit.

    :param topology: the template.
    :returns: the netlist text.
    """
    circuit = next(enumerate_circuits(topology, load_modules()))
    return to_flat_spice(circuit, name="circuit_0001")


@pytest.mark.parametrize("measured, accepted", [
    ({"gain_db": 60.0, "power_w": 5e-4}, True),
    ({"gain_db": 60.0, "power_w": 1e-3}, True),          # exactly at the limit
    ({"gain_db": 45.0, "power_w": 5e-4}, False),         # a miss
    ({"gain_db": 60.0, "power_w": None}, False),         # unmeasured: unverified
    ({"gain_db": 60.0}, False),
])
def test_worst_margin_is_non_negative_exactly_when_the_designer_accepts(
        monkeypatch, measured, accepted):
    """The retarget loop and the knob search judge a point by
    ``worst_margin >= 0``; that must be the designer's own verdict."""
    spec = _spec(gain_min_db=50, power_max_w=1e-3)
    monkeypatch.setattr("circuitgenome.designer.designer.size_circuit",
                        lambda *a, **k: _FAKE_SIZING)
    monkeypatch.setattr("circuitgenome.designer.designer.bias_verdict",
                        lambda *a, **k: (True, ""))
    monkeypatch.setattr("circuitgenome.designer.designer.simulate_metrics",
                        lambda *a, **k: dict(measured))
    monkeypatch.setattr("circuitgenome.designer.designer.sized_netlist",
                        lambda *a, **k: "* sized")
    topology = next(t for t in load_topologies() if t.name == _TOPO)
    outcome = _evaluate_candidate((1, _first_netlist(topology), {}), topology,
                                  load_tech("gf180mcu"), spec)
    assert (worst_margin(measured, spec) >= 0) == accepted == (outcome.stage == "accepted")


def test_worst_margin_with_nothing_constrained_is_infinite():
    assert worst_margin({"gain_db": 60.0}, _spec()) == float("inf")


def test_analytic_gain_gate_rejects_only_far_below_the_floor():
    spec = _spec(gain_min_db=60)
    assert analytic_gain_gate({"gain_db": 57.5}, spec) == ""
    assert analytic_gain_gate({"gain_db": None}, spec) == ""
    assert analytic_gain_gate({"gain_db": 10.0}, _spec()) == ""
    assert analytic_gain_gate({"gain_db": 56.9}, spec) == (
        "analytic gain_db 56.9 < spec 60.0 - 3 tolerance — SPICE skipped")


# ---------------------------------------------------------------------------
# Analytic gain gate (issue #125) — no ngspice needed
# ---------------------------------------------------------------------------

def _sizeable_item(topo, spec, tech, require_gain=False):
    """First enumerated candidate that sizes GMID-feasible, as a worker item.

    ``require_gain`` additionally skips candidates whose analytic ``gain_db`` is
    gated to ``None`` (a resistor-loaded output the model reports as railed,
    issue #148). Those never exercise the analytic-gain gate, which fires only
    on a *computed* gain below spec (issue #125, defect 2)."""
    from circuitgenome.recognizer import assign_slots, parse, recognize
    from circuitgenome.sizer import size_circuit
    modules = load_modules()
    for i, circuit in enumerate(islice(enumerate_circuits(topo, modules), 60), 1):
        text = to_flat_spice(circuit, name=f"circuit_{i:04d}")
        parsed = parse(text)
        fbr = assign_slots(recognize(parsed), topo)
        result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
        if result.solver_status == "GMID" and result.bias_feasible:
            if require_gain and result.metrics.get("gain_db") is None:
                continue
            variants = {s: v.name for s, v in circuit.variant_map.items() if v}
            return (i, text, variants)
    return None


def test_analytic_gain_gate_skips_spice(monkeypatch):
    """A candidate whose analytic gain is hopeless against the spec is
    rejected as spec_failed before any SPICE call (issue #125, defect 2)."""
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_single_ended")
    tech = load_tech("gf180mcu")
    spec = _spec(second_stage_current_ratio=2.0, gain_min_db=200)
    item = _sizeable_item(topo, spec, tech, require_gain=True)
    if item is None:
        pytest.skip("no GMID-feasible candidate with a computed gain in the first 60")

    monkeypatch.setattr("circuitgenome.designer.designer.bias_verdict",
                        lambda *a, **k: (True, ""))

    def _no_spice(*a, **k):
        raise AssertionError("simulate_metrics must not run for a "
                             "gate-rejected candidate")
    monkeypatch.setattr("circuitgenome.designer.designer.simulate_metrics",
                        _no_spice)

    out = _evaluate_candidate(item, topo, tech, spec)
    assert out.stage == "spec_failed"
    assert out.detail.startswith("analytic gain_db")


def test_analytic_gain_gate_within_band_reaches_spice(monkeypatch):
    """A candidate inside the tolerance band still goes to SPICE — the
    analytic model is never the authority on accepts."""
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_single_ended")
    tech = load_tech("gf180mcu")
    spec = _spec(second_stage_current_ratio=2.0, gain_min_db=10)
    item = _sizeable_item(topo, spec, tech)
    if item is None:
        pytest.skip("no GMID-feasible candidate in the first 60")

    monkeypatch.setattr("circuitgenome.designer.designer.bias_verdict",
                        lambda *a, **k: (True, ""))
    calls = []

    def _fake_sim(*a, **k):
        calls.append(1)
        return {"gain_db": 60.0, "notes": []}
    monkeypatch.setattr("circuitgenome.designer.designer.simulate_metrics",
                        _fake_sim)
    monkeypatch.setattr("circuitgenome.designer.designer.sized_netlist",
                        lambda *a, **k: "* sized")

    out = _evaluate_candidate(item, topo, tech, spec)
    assert calls, "simulate_metrics should have run"
    assert out.stage == "accepted"


# ---------------------------------------------------------------------------
# Retarget loop wiring (issue #364) — no ngspice needed
# ---------------------------------------------------------------------------

def _fake_pipeline(monkeypatch):
    """Swap the designer's sizing, bias, SPICE and retarget steps for fakes.

    Every circuit sizes, biases and first measures a 40 dB gain; the fake
    loop brings it to 60 dB in two rounds.

    :param monkeypatch: pytest's fixture.
    :returns: the ``rounds`` argument of every call the fake loop received.
    """
    from circuitgenome.designer import designer as designer_module
    from circuitgenome.sizer import SizingResult, TransistorSizing
    from circuitgenome.sizer.opamp.retarget import RetargetResult

    sizing = SizingResult(
        transistors={"m1": TransistorSizing("m1", 1.0, 1.0, 1e-5, 0.8, 0.2)},
        resistors={}, capacitors={}, metrics={}, margins={}, solver_status="GMID")
    calls = []

    def fake_loop(*args):
        calls.append(args[-1])
        return RetargetResult(sizing, {"gain_db": 60.0}, 2, "met", [])
    for name, fake in (("ngspice_available", lambda: True),
                       ("size_circuit", lambda *a, **k: sizing),
                       ("bias_verdict", lambda *a, **k: (True, "")),
                       ("simulate_metrics", lambda *a, **k: {"gain_db": 40.0}),
                       ("sized_netlist", lambda *a, **k: "* sized"),
                       ("pdk_netlist", lambda *a, **k: "* sized"),
                       ("retarget_and_resize", fake_loop)):
        monkeypatch.setattr(designer_module, name, fake)
    return calls


def test_design_counts_circuits_accepted_only_after_retargeting(monkeypatch, tmp_path):
    calls = _fake_pipeline(monkeypatch)
    report = design(_spec(gain_min_db=50), tmp_path, templates=[_TOPO], limit=2,
                    retarget_rounds=3)
    st = report.stats[_TOPO]
    assert (st.accepted, st.accepted_by_retarget, calls) == (2, 2, [3, 3])
    assert [s.retarget_rounds for s in report.solutions] == [2, 2]
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert data["templates"][_TOPO]["accepted_by_retarget"] == 2
    assert [s["retarget_rounds"] for s in data["solutions"]] == [2, 2]


def test_design_without_retarget_rounds_never_enters_the_loop(monkeypatch, tmp_path):
    calls = _fake_pipeline(monkeypatch)
    report = design(_spec(gain_min_db=50), tmp_path, templates=[_TOPO], limit=2)
    st = report.stats[_TOPO]
    assert (calls, st.spec_failed, st.accepted, st.accepted_by_retarget) == ([], 2, 0, 0)


# ---------------------------------------------------------------------------
# Knob search wiring (issue #373) — no ngspice needed
# ---------------------------------------------------------------------------

def _knob_search_pipeline(monkeypatch, *, first=None, retarget=None, search=None,
                          sizing=None, bias=(True, "")):
    """Swap the designer's sizing, bias, SPICE, retarget and knob-search steps
    for fakes.

    :param monkeypatch: pytest's fixture.
    :param first: what the first measurement returns; a 40 dB gain if ``None``.
    :param retarget: what the retarget loop ends with; it changes nothing if
        ``None``.
    :param search: what the knob search finds; a 60 dB gain after 3 bench sets
        if ``None``.
    :param sizing: the first sizing; one with no predicted gain if ``None``.
    :param bias: the bias gate's verdict.
    :returns: the knob search's calls, as ``(start sizing, start measurement,
        budget)``.
    """
    from types import SimpleNamespace

    from circuitgenome.designer import designer as designer_module
    from circuitgenome.sizer.opamp.retarget import RetargetResult

    first_sizing = sizing or _fake_sizing()
    found = _fake_sizing()
    calls = []

    def fake_retarget(parsed, sr, fbr, topology, tech, spec, netlist, start, measured, rounds):
        if retarget is None:
            return RetargetResult(start, measured, 0, "skipped", [])
        return RetargetResult(_fake_sizing(), retarget, 1, "met", [])

    def fake_search(parsed, sr, fbr, topology, tech, spec, netlist, start, measured, budget):
        calls.append((start, measured, budget))
        return SimpleNamespace(sizing=found, bench_sets=3,
                               measured=search if search is not None else {"gain_db": 60.0})
    for name, fake in (("ngspice_available", lambda: True),
                       ("size_circuit", lambda *a, **k: first_sizing),
                       ("bias_verdict", lambda *a, **k: bias),
                       ("simulate_metrics",
                        lambda *a, **k: dict(first if first is not None else {"gain_db": 40.0})),
                       ("sized_netlist", lambda *a, **k: "* sized"),
                       ("pdk_netlist", lambda *a, **k: "* sized"),
                       ("retarget_and_resize", fake_retarget),
                       ("knob_search", fake_search)):
        monkeypatch.setattr(designer_module, name, fake)
    return calls


def test_design_counts_circuits_accepted_only_after_the_knob_search(monkeypatch, tmp_path):
    calls = _knob_search_pipeline(monkeypatch)
    report = design(_spec(gain_min_db=50), tmp_path, templates=[_TOPO], limit=2,
                    knob_search_budget=30)
    st = report.stats[_TOPO]
    assert (st.accepted, st.accepted_by_knob_search, st.accepted_by_retarget) == (2, 2, 0)
    assert [budget for *_, budget in calls] == [30, 30]
    assert [(s.knob_search_sims, s.retarget_rounds) for s in report.solutions] == [(3, 0), (3, 0)]
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert data["templates"][_TOPO]["accepted_by_knob_search"] == 2
    assert [s["knob_search_sims"] for s in data["solutions"]] == [3, 3]


def test_the_knob_search_starts_from_the_first_sizing_after_the_retarget_loop_fails(
        monkeypatch, tmp_path):
    """The retarget loop ran and did not fix the circuit: the search starts
    from the first sizing and its measurement, not the loop's last round."""
    first = _fake_sizing()
    calls = _knob_search_pipeline(monkeypatch, retarget={"gain_db": 45.0}, sizing=first)
    report = design(_spec(gain_min_db=50), tmp_path, templates=[_TOPO], limit=1,
                    retarget_rounds=3, knob_search_budget=30)
    (start, measured, _), = calls
    assert start is first
    assert measured == {"gain_db": 40.0}
    assert report.stats[_TOPO].accepted_by_knob_search == 1


@pytest.mark.parametrize("case, setup", [
    ("the first sizing met the spec", {"first": {"gain_db": 60.0}}),
    ("the retarget loop fixed it", {"retarget": {"gain_db": 55.0}}),
    ("nothing missed, a spec unmeasured", {"first": {"gain_db": None}}),
    ("the analytic gain gate stopped it", {"sizing": _fake_sizing(gain_db=20.0)}),
    ("the bias gate stopped it", {"bias": (False, "rails")}),
])
def test_the_knob_search_runs_only_on_a_simulated_miss(monkeypatch, tmp_path, case, setup):
    calls = _knob_search_pipeline(monkeypatch, **setup)
    report = design(_spec(gain_min_db=50), tmp_path, templates=[_TOPO], limit=1,
                    retarget_rounds=3, knob_search_budget=30)
    assert calls == [], case
    assert report.stats[_TOPO].accepted_by_knob_search == 0


def test_a_knob_search_that_finds_nothing_better_changes_nothing(monkeypatch, tmp_path):
    calls = _knob_search_pipeline(monkeypatch, search={"gain_db": 40.0})
    report = design(_spec(gain_min_db=50), tmp_path, templates=[_TOPO], limit=1,
                    knob_search_budget=30)
    st = report.stats[_TOPO]
    assert len(calls) == 1
    assert (st.spec_failed, st.accepted, st.accepted_by_knob_search) == (1, 0, 0)


def test_design_without_a_knob_search_budget_never_searches(monkeypatch, tmp_path):
    calls = _knob_search_pipeline(monkeypatch)
    report = design(_spec(gain_min_db=50), tmp_path, templates=[_TOPO], limit=2)
    st = report.stats[_TOPO]
    assert (calls, st.spec_failed, st.accepted_by_knob_search) == ([], 2, 0)
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert data["templates"][_TOPO]["accepted_by_knob_search"] == 0


def test_design_with_a_knob_search_budget_needs_scikit_learn(monkeypatch, tmp_path):
    monkeypatch.setattr("circuitgenome.designer.designer.ngspice_available",
                        lambda: True)
    monkeypatch.setitem(sys.modules, "sklearn", None)
    with pytest.raises(RuntimeError, match=r"circuitgenome\[optimize\]"):
        design(_spec(), tmp_path, templates=[_TOPO], knob_search_budget=30)


# ---------------------------------------------------------------------------
# Best design points
# ---------------------------------------------------------------------------

def test_best_points_follow_the_best_criteria():
    """Each criterion of BEST_CRITERIA picks its best design, in the table's
    order; most_robust skips a design no measured spec constrains, and a
    metric criterion one that did not measure the metric."""
    def solution(name, worst, **metrics):
        return DesignSolution(name=name, topology=_TOPO, variants={}, metrics=metrics,
                              margins={}, worst_margin=worst, netlist_path="")

    best = _best_points([
        solution("a", 0.1, gain_db=80.0, gbw_hz=1e6, power_w=1e-3),
        solution("b", 0.3, gain_db=70.0, gbw_hz=2e6, phase_margin_deg=60.0, power_w=2e-3),
        solution("c", float("inf"), gain_db=90.0, power_w=0.5e-3),
    ], BEST_CRITERIA)
    assert list(best) == list(BEST_CRITERIA)
    assert {crit: s.name for crit, s in best.items()} == {
        "highest_gain": "c", "highest_gbw": "b", "highest_phase_margin": "b",
        "lowest_power": "c", "most_robust": "b"}


def test_report_json_names_each_best_point_by_its_template_and_circuit(tmp_path):
    """Two templates each number their circuits from circuit_0001, so the
    name alone does not say which design won: report.json gives the
    template too, as the folder its netlist is written in."""
    def solution(topology, gain_db):
        return DesignSolution(name="circuit_0003", topology=topology, variants={},
                              metrics={"gain_db": gain_db}, margins={"gain_db": 0.1},
                              worst_margin=0.1, netlist_path="")

    one_stage, two_stage = solution("one_stage_opamp", 40.0), solution(_TOPO, 80.0)
    report = DesignReport(spec={}, tech="gf180mcu_3v3", solutions=[one_stage, two_stage],
                          best_points={"highest_gain": two_stage, "most_robust": one_stage})
    _write_report(report, tmp_path)
    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert data["best_points"] == {"highest_gain": f"{_TOPO}/circuit_0003",
                                   "most_robust": "one_stage_opamp/circuit_0003"}


# ---------------------------------------------------------------------------
# Input validation
# ---------------------------------------------------------------------------

def test_design_requires_ngspice(monkeypatch, tmp_path):
    monkeypatch.setattr("circuitgenome.designer.designer.ngspice_available",
                        lambda: False)
    with pytest.raises(RuntimeError, match="ngspice"):
        design(_spec(), tmp_path, templates=["one_stage_opamp"])


@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.spice
def test_design_rejects_unknown_template(tmp_path):
    with pytest.raises(ValueError, match="unknown template"):
        design(_spec(), tmp_path, templates=["no_such_template"])


@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.spice
def test_design_rejects_tech_without_gmid_lut(tmp_path):
    with pytest.raises(ValueError, match="gm/Id LUT"):
        design(_spec(), tmp_path, templates=["one_stage_opamp"], tech="generic")


# ---------------------------------------------------------------------------
# End-to-end (gf180mcu + ngspice)
# ---------------------------------------------------------------------------

# The first 18 circuits the two-stage SE template enumerates are
# resistor-load variants; the next 18 are the active-load variants that bias
# on gf180mcu. A small limit stays in the resistor-load range, which is
# enough to exercise the full reject/accept machinery.
_TOPO = "two_stage_opamp_single_ended"


@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.slow
@pytest.mark.spice
def test_design_end_to_end_loose_spec(tmp_path):
    # Loose spec: metrics only need to exist and clear trivial bars.  The
    # limit reaches the active-load variants (circuits 19-36), which measure a
    # healthy CMRR — the resistor-tail ones before them are now correctly
    # rejected on the measured-CMRR gate (a resistor tail rejects poorly).
    spec = _spec(second_stage_current_ratio=2.5, gain_min_db=40,
                 gbw_min_hz=5e5, phase_margin_min_deg=45, power_max_w=2e-3,
                 cmrr_min_db=20)
    report = design(spec, tmp_path, templates=[_TOPO], limit=100, workers=2)

    st = report.stats[_TOPO]
    assert st.enumerated == 100
    assert st.enumerated == (st.accepted + st.sizing_failed
                             + st.bias_infeasible + st.spec_failed
                             + st.unverified + st.errors)
    assert st.errors == 0
    # Every rejection carries a (normalized) reason in the histogram.
    assert sum(st.rejection_reasons.values()) == st.enumerated - st.accepted
    # Acceptance is strict: constrained specs are measured on every solution.
    for sol in report.solutions:
        assert sol.metrics.get("gain_db") is not None
        assert sol.metrics.get("cmrr_db") is not None
        assert isinstance(sol.notes, list)
    # The CMRR bench is exercised and gated: some accepted circuit measured
    # it, and every measured CMRR margin is non-negative.
    measured = [s for s in report.solutions
                if s.metrics.get("cmrr_db") is not None]
    assert measured
    assert all(s.margins["cmrr_db"] >= 0 for s in measured)
    assert report.runtime_s > 0

    assert len(report.solutions) == st.accepted
    for sol in report.solutions:
        assert sol.topology == _TOPO
        assert all(m >= 0 for m in sol.margins.values())
        path = tmp_path / _TOPO / f"{sol.name}_sized.ckt"
        assert str(path) == sol.netlist_path and path.exists()
        text = path.read_text(encoding="utf-8")
        assert text.lstrip().startswith(".subckt") and "W=" in text

    if report.solutions:  # best points exist iff there are solutions
        assert "most_robust" in report.best_points
        robust = report.best_points["most_robust"]
        assert robust.worst_margin == max(s.worst_margin for s in report.solutions)

    data = json.loads((tmp_path / "report.json").read_text(encoding="utf-8"))
    assert set(data) == {"spec", "tech", "circuit_type", "unverified_specs", "runtime_s",
                         "templates", "best_points", "solutions"}
    assert (data["tech"], data["circuit_type"]) == ("gf180mcu_3v3", "opamp")
    assert len(data["solutions"]) == st.accepted


@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.spice
def test_design_impossible_spec_yields_no_solutions(tmp_path):
    spec = _spec(gain_min_db=200)  # physically impossible
    report = design(spec, tmp_path, templates=[_TOPO], limit=5)
    assert report.solutions == []
    assert report.best_points == {}
    st = report.stats[_TOPO]
    assert st.enumerated == 5 and st.accepted == 0
    assert (tmp_path / "report.json").exists()
    assert not (tmp_path / _TOPO).exists()  # no solutions → no netlist folder


@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.spice
def test_design_counts_candidate_exception_as_error(tmp_path, monkeypatch):
    # A candidate that raises is counted in ``errors``, not a run crash.
    def boom(*args, **kwargs):
        raise RuntimeError("boom")
    monkeypatch.setattr("circuitgenome.designer.designer.size_circuit", boom)
    report = design(_spec(), tmp_path, templates=[_TOPO], limit=2, workers=1)
    st = report.stats[_TOPO]
    assert st.enumerated == 2 and st.errors == 2 and st.accepted == 0
    assert st.rejection_reasons == {"RuntimeError: boom": 2}


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def test_cli_design_retarget_rounds_defaults_to_off():
    from circuitgenome.cli import _parse_args
    args = ["design", "--spec", "spec.yaml", "--all", "-o", "out"]
    assert _parse_args(args).retarget_rounds == 0
    assert _parse_args(args + ["--retarget-rounds", "3"]).retarget_rounds == 3


def test_cli_design_knob_search_budget_defaults_to_off():
    from circuitgenome.cli import _parse_args
    args = ["design", "--spec", "spec.yaml", "--all", "-o", "out"]
    assert _parse_args(args).knob_search_budget == 0
    assert _parse_args(args + ["--knob-search-budget", "30"]).knob_search_budget == 30


def test_cli_design_errors_without_scikit_learn(tmp_path, monkeypatch, capsys):
    from circuitgenome.cli import main
    spec = tmp_path / "spec.yaml"
    spec.write_text("vdd: 3.3\nvss: 0.0\nibias: 2.0e-5\ncl: 5.0e-12\n", encoding="utf-8")
    monkeypatch.setattr("circuitgenome.designer.designer.ngspice_available",
                        lambda: True)
    monkeypatch.setitem(sys.modules, "sklearn", None)
    with pytest.raises(SystemExit) as exc:
        main(["design", "--spec", str(spec), "--topology", "one_stage_opamp",
              "-o", str(tmp_path / "out"), "--knob-search-budget", "30"])
    assert exc.value.code == 1
    assert "scikit-learn" in capsys.readouterr().err


def test_cli_design_requires_topology_or_all(tmp_path, capsys):
    from circuitgenome.cli import main
    with pytest.raises(SystemExit):
        main(["design", "--spec", "spec.yaml", "-o", str(tmp_path)])


def test_cli_design_errors_without_ngspice(tmp_path, monkeypatch, capsys):
    from circuitgenome.cli import main
    spec = tmp_path / "spec.yaml"
    spec.write_text("vdd: 3.3\nvss: 0.0\nibias: 2.0e-5\ncl: 5.0e-12\n", encoding="utf-8")
    monkeypatch.setattr("circuitgenome.designer.designer.ngspice_available",
                        lambda: False)
    with pytest.raises(SystemExit) as exc:
        main(["design", "--spec", str(spec), "--topology", "one_stage_opamp",
              "-o", str(tmp_path / "out")])
    assert exc.value.code == 1
    assert "ngspice" in capsys.readouterr().err


@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.spice
def test_cli_design_summary_output(tmp_path, capsys):
    from circuitgenome.cli import main
    spec = tmp_path / "spec.yaml"
    spec.write_text("vdd: 3.3\nvss: 0.0\nibias: 2.0e-5\ncl: 5.0e-12\n"
                    "gain_min_db: 200\n", encoding="utf-8")
    main(["design", "--spec", str(spec), "--topology", _TOPO,
          "--limit", "3", "-o", str(tmp_path / "out")])
    out = capsys.readouterr().out
    assert "Design summary" in out
    assert _TOPO in out
    assert "0/3 circuits meet the spec" in out
    assert "report.json" in out
