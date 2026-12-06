"""Tests for the retarget-and-resize loop (``sizer/opamp/retarget.py``, issue #364).

The sizer and the simulator are fakes, so no circuit is sized and ngspice
never runs: the fake sizer predicts every steerable metric exactly at the
target it is given, and the fake simulator measures each prediction off by a
gap the test chooses.
"""
import math
from dataclasses import replace

import pytest

from circuitgenome.sizer import (
    OPAMP_METRIC,
    OPAMP_METRICS,
    SizingResult,
    SizingSpec,
    TransistorSizing,
)
from circuitgenome.sizer.opamp.retarget import GUARD_BAND, retarget_and_resize

#: The hard GF180 spec of the A/B run in issue #364.
SPEC = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                  gain_min_db=92.0, gbw_min_hz=5e6, phase_margin_min_deg=66.0,
                  slew_rate_min_vps=6e5, power_max_w=0.9e-3,
                  output_swing_max_v=2.95, output_swing_min_v=0.35)

#: What the fake sizer predicts for the one metric it cannot steer.
POWER_W = 0.5e-3


def _sizing(spec: SizingSpec) -> SizingResult:
    """A fake sizing that predicts every steerable metric at its target.

    :param spec: the spec the sizer was given.
    :returns: a sizing whose predicted metrics are the spec's steerable
        targets, and :data:`POWER_W`.  Its circuit is one resistor per
        target, valued at the target, so a moved target makes a new circuit.
    """
    predicted = {m.key: getattr(spec, m.spec_field) for m in OPAMP_METRICS
                 if m.retarget_scale and getattr(spec, m.spec_field) is not None}
    return SizingResult(transistors={},
                        resistors={f"r_{key}": value for key, value in predicted.items()},
                        capacitors={},
                        metrics={**predicted, "power_w": POWER_W}, margins={},
                        solver_status="GMID")


def _measuring(**gap):
    """A fake simulator that measures each prediction off by a constant gap.

    :param gap: metric key -> the gap on the metric's own scale: added for an
        additive metric, multiplied for a ratio one, and a function of the
        prediction when the gap is not constant.  A metric with no gap is
        measured as predicted.
    :returns: the simulator, with the signature of ``simulate_metrics``.
    """
    def simulate(netlist_text, sizing, tech, spec):
        measured = {}
        for key, value in sizing.metrics.items():
            shift = gap.get(key)
            if shift is None:
                measured[key] = value
            elif callable(shift):
                measured[key] = shift(value)
            elif OPAMP_METRIC[key].retarget_scale == "ratio":
                measured[key] = value * shift
            else:
                measured[key] = value + shift
        return measured
    return simulate


def _run(monkeypatch, simulate, rounds=3, check_bias=None, size=None, start=None):
    """Run the loop from the sizing at :data:`SPEC`.

    :param monkeypatch: pytest's fixture, to swap in the fake sizer.
    :param simulate: the fake simulator.
    :param rounds: the most rounds.
    :param check_bias: the fake bias gate; every circuit is sound if ``None``.
    :param size: the fake sizer; :func:`_sizing` if ``None``.
    :param start: the sizing the loop starts from; ``_sizing(SPEC)`` if
        ``None``.
    :returns: ``(result, start, specs)``: the loop's result, the sizing it
        started from and the spec of every re-sizing, in order.
    """
    specs = []

    def fake_size(parsed, sr_result, fbr_result, topology, tech, spec):
        specs.append(spec)
        return (size or _sizing)(spec)
    monkeypatch.setattr("circuitgenome.sizer.opamp.retarget.size_circuit", fake_size)
    start = start or _sizing(SPEC)
    result = retarget_and_resize(
        None, None, None, None, None, SPEC, "", start,
        simulate("", start, None, SPEC), rounds, simulate=simulate,
        check_bias=check_bias or (lambda *args: (True, "")))
    return result, start, specs


def test_converges_on_a_constant_offset(monkeypatch):
    """With a constant gap, one round lands every missed metric exactly
    :data:`GUARD_BAND` past its limit, on both sides: a floor is raised and
    the low swing edge, a ceiling, is lowered."""
    result, _, specs = _run(monkeypatch, _measuring(
        gain_db=-1.5, gbw_hz=0.95, output_swing_min_v=0.05))
    assert (result.stop, result.round, len(specs)) == ("met", 1, 1)
    assert specs[0].gain_min_db > SPEC.gain_min_db
    assert specs[0].gbw_min_hz > SPEC.gbw_min_hz
    assert specs[0].output_swing_min_v < SPEC.output_swing_min_v
    final = result.trace[-1].margins
    for key in ("gain_db", "gbw_hz", "output_swing_min_v"):
        assert final[key] == pytest.approx(GUARD_BAND)


def test_never_returns_worse_than_the_start(monkeypatch):
    """A circuit that gets worse the harder it is pushed comes back as it
    started, measurement and all."""
    result, start, specs = _run(monkeypatch, _measuring(gain_db=lambda g: 180.5 - g))
    assert (result.stop, result.round, len(specs)) == ("no improvement", 0, 1)
    assert result.sizing is start
    assert result.trace[1].worst_margin < result.trace[0].worst_margin


def test_stops_when_the_resized_circuit_is_not_bias_sound(monkeypatch):
    """The unsound round is recorded with the gate's reason and not
    simulated; the start comes back."""
    simulated = []
    measure = _measuring(gain_db=-1.5)

    def counting(*args):
        simulated.append(args)
        return measure(*args)
    result, start, _ = _run(monkeypatch, counting,
                            check_bias=lambda *args: (False, "starved: m1"))
    assert (result.stop, result.round, result.sizing) == ("not bias-sound", 0, start)
    assert result.trace[1].problem == "starved: m1"
    assert result.trace[1].worst_margin == -math.inf
    assert len(simulated) == 1                  # the start's measurement only


def test_a_resizing_that_raises_stops_like_an_unsound_one(monkeypatch):
    def refuse(spec):
        raise ValueError("no such phase margin")
    result, start, _ = _run(monkeypatch, _measuring(gain_db=-1.5), size=refuse)
    assert (result.stop, result.sizing) == ("not bias-sound", start)
    assert result.trace[1].problem == "re-sizing failed: ValueError: no such phase margin"


def test_corrections_accumulate_until_the_round_limit(monkeypatch):
    """A sizer that delivers a quarter of each raise needs more rounds than
    allowed.  Each round's target is the last one plus the last shortfall,
    and the best round comes back."""
    result, _, specs = _run(monkeypatch, _measuring(
        gain_db=lambda g: 88.0 + 0.25 * (g - 92.0)))
    assert (result.stop, result.round, len(specs)) == ("round limit", 3, 3)
    aim = SPEC.gain_min_db * (1 + GUARD_BAND)
    target = SPEC.gain_min_db
    for before, after in zip(result.trace, result.trace[1:]):
        target += aim - before.measured["gain_db"]
        assert after.targets["gain_min_db"] == pytest.approx(target)
    assert [r.measured["gain_db"] for r in result.trace] == pytest.approx(
        [88.0, 89.46, 90.555, 91.37625])


def test_a_met_target_is_never_loosened(monkeypatch):
    """Phase margin is met after round 1 with room to spare.  Round 2 keeps
    its round-1 target and only moves gain."""
    result, _, specs = _run(monkeypatch, _measuring(
        phase_margin_deg=-3.0, gain_db=lambda g: 88.0 + 0.25 * (g - 92.0)))
    first, second = specs[0], specs[1]
    assert result.trace[1].margins["phase_margin_deg"] >= 0
    assert second.phase_margin_min_deg == first.phase_margin_min_deg > SPEC.phase_margin_min_deg
    assert second.gain_min_db > first.gain_min_db
    assert second.gbw_min_hz == SPEC.gbw_min_hz       # met from the start


def test_skips_when_a_metric_it_cannot_steer_is_missed(monkeypatch):
    """Power is among the misses, so the loop does not size anything."""
    result, start, specs = _run(monkeypatch, _measuring(gain_db=-1.5, power_w=lambda p: 1e-3))
    assert (result.stop, result.round, result.sizing, specs) == ("skipped", 0, start, [])
    assert len(result.trace) == 1


def test_skips_when_nothing_was_missed(monkeypatch):
    result, start, specs = _run(monkeypatch, _measuring())
    assert (result.stop, result.sizing, specs) == ("skipped", start, [])


def test_a_round_that_loses_a_measurement_is_not_chosen(monkeypatch):
    """A constrained metric that goes unmeasured counts as the worst miss:
    the designer cannot accept the circuit while it is unmeasured."""
    measure = _measuring(gain_db=-1.5)

    def simulate(netlist_text, sizing, tech, spec):
        measured = measure(netlist_text, sizing, tech, spec)
        if sizing.metrics["gain_db"] > SPEC.gain_min_db:    # every re-sized circuit
            measured["gbw_hz"] = None
        return measured
    result, start, _ = _run(monkeypatch, simulate)
    assert result.trace[1].margins["gain_db"] >= 0
    assert result.trace[1].worst_margin == -math.inf
    assert (result.stop, result.sizing) == ("no improvement", start)


def _counted(simulate, calls):
    """A simulator that records each call, then measures as ``simulate`` does.

    :param simulate: the simulator to wrap.
    :param calls: the list each call's arguments are appended to.
    :returns: the wrapped simulator.
    """
    def counting(*args):
        calls.append(args)
        return simulate(*args)
    return counting


def _gate(checked):
    """A fake bias gate that, like the real one, rejects a sizing the sizer
    flagged as not bias-feasible, and records each sizing it checks.

    :param checked: the list each checked sizing is appended to.
    :returns: the gate, with the signature of ``bias_verdict``.
    """
    def check_bias(netlist_text, sizing, tech, spec):
        checked.append(sizing)
        return sizing.bias_feasible, "" if sizing.bias_feasible else "swing: output stage"
    return check_bias


def _without_the_check(monkeypatch):
    """Turn the unchanged-circuit check off: every re-sized circuit counts as
    new, as in the loop before issue #371.

    :param monkeypatch: pytest's fixture.
    """
    monkeypatch.setattr("circuitgenome.sizer.opamp.retarget._netlist_values",
                        lambda sizing: object())


def test_an_unchanged_circuit_reuses_the_last_measurement(monkeypatch):
    """A sizer that ignores the moved targets gives back the start's circuit.
    The round reuses the start's measurement instead of checking its bias and
    running the bench again, and the loop ends exactly as it does when both
    run: only the round's ``unchanged`` mark differs."""
    measure = _measuring(gain_db=-1.5)

    def ignore_targets(spec):
        return _sizing(SPEC)
    calls, checked = [], []
    result, start, _ = _run(monkeypatch, _counted(measure, calls),
                            check_bias=_gate(checked), size=ignore_targets)
    assert (len(calls), checked) == (1, [])     # the start's measurement only
    assert (result.stop, result.round, result.sizing) == ("no improvement", 0, start)
    assert [r.unchanged for r in result.trace] == [False, True]

    _without_the_check(monkeypatch)
    calls.clear()
    benched, _, _ = _run(monkeypatch, _counted(measure, calls),
                         check_bias=_gate(checked), size=ignore_targets)
    assert (len(calls), len(checked)) == (2, 1)
    assert (result.stop, result.round, result.sizing, result.measured) == \
        (benched.stop, benched.round, benched.sizing, benched.measured)
    assert result.trace == [benched.trace[0], replace(benched.trace[1], unchanged=True)]


def test_an_unchanged_circuit_skips_the_bias_check(monkeypatch):
    """The sizer judges its own bias verdict against the moved targets (its
    swing check reads the moved swing target), so it can flag the start's
    very circuit as not bias-feasible.  The circuit is unchanged, so no
    ``.op`` check runs and the round is marked ``unchanged``.  The loop keeps
    the start, as it did when the gate rejected the circuit; only the stop
    reason and the round's record differ."""
    measure = _measuring(gain_db=-1.5)

    def flag_infeasible(spec):
        return replace(_sizing(SPEC), bias_feasible=False)
    calls, checked = [], []
    result, start, _ = _run(monkeypatch, _counted(measure, calls),
                            check_bias=_gate(checked), size=flag_infeasible)
    assert (len(calls), checked) == (1, [])
    assert (result.stop, result.round, result.sizing) == ("no improvement", 0, start)
    assert result.trace[1].unchanged

    _without_the_check(monkeypatch)
    rejected, _, _ = _run(monkeypatch, measure, check_bias=_gate(checked),
                          size=flag_infeasible)
    assert (rejected.stop, rejected.trace[1].problem) == ("not bias-sound", "swing: output stage")
    assert (result.round, result.sizing, result.measured) == \
        (rejected.round, rejected.sizing, rejected.measured)


#: The one transistor of the circuit the next test changes one value of.
DEVICE = TransistorSizing("m1", w_um=10.0, l_um=1.0, ids_a=1e-5, vgs_v=0.9, vds_sat_v=0.2)


@pytest.mark.parametrize("change", [
    {"transistors": {"m1": replace(DEVICE, w_um=12.0)}},
    {"transistors": {"m1": replace(DEVICE, l_um=1.2)}},
    {"transistors": {"m1": replace(DEVICE, fingers=2)}},
    {"resistors": {"r1": 2e5}},
    {"capacitors": {"c1": 3e-12}},
], ids=["width", "length", "fingers", "resistor", "capacitor"])
def test_a_changed_circuit_is_measured(monkeypatch, change):
    """A re-sizing that changes any value the netlist is built from runs the
    bench, even when the sizer's predictions did not move."""
    start = replace(_sizing(SPEC), transistors={"m1": DEVICE},
                    resistors={"r1": 1e5}, capacitors={"c1": 2e-12})
    calls = []
    result, _, _ = _run(monkeypatch, _counted(_measuring(gain_db=-1.5), calls),
                        size=lambda spec: replace(start, **change), start=start)
    assert len(calls) == 2                      # the start's, and round 1's
    assert not result.trace[1].unchanged


def test_docs_retarget_loop(monkeypatch):
    """The worked example on ``docs/theory/retarget_loop.rst``: gain 1.5 dB
    low, GBW 5 % low and the low swing edge 50 mV high, each by a constant
    gap."""
    result, _, specs = _run(monkeypatch, _measuring(
        gain_db=-1.5, gbw_hz=0.95, output_swing_min_v=0.05))
    start, final = result.trace
    keys = ("gain_db", "gbw_hz", "output_swing_min_v")
    assert [start.measured[k] for k in keys] == pytest.approx([90.5, 4.75e6, 0.40])
    assert [start.margins[k] for k in keys] == pytest.approx(
        [-0.0163, -0.05, -0.1429], abs=5e-5)
    assert [OPAMP_METRIC[k].value_at_margin(GUARD_BAND, SPEC) for k in keys] == \
        pytest.approx([93.84, 5.1e6, 0.343])
    assert [specs[0].gain_min_db, specs[0].gbw_min_hz, specs[0].output_swing_min_v] == \
        pytest.approx([95.34, 5.368e6, 0.293], rel=1e-4)
    assert [final.measured[k] for k in keys] == pytest.approx([93.84, 5.1e6, 0.343])
