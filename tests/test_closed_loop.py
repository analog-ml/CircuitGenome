"""Tests for the retarget-and-resize loop (``sizer/closed_loop.py``, issue #364).

The sizer and the simulator are fakes, so no circuit is sized and ngspice
never runs: the fake sizer predicts every steerable metric exactly at the
target it is given, and the fake simulator measures each prediction off by a
gap the test chooses.
"""
import math

import pytest

from circuitgenome.sizer import OPAMP_METRIC, OPAMP_METRICS, SizingResult, SizingSpec
from circuitgenome.sizer.closed_loop import GUARD_BAND, retarget_and_resize

#: The hard GF180 spec of the A/B run (``spec_03_hard.yaml``).
SPEC = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                  gain_min_db=92.0, gbw_min_hz=5e6, phase_margin_min_deg=66.0,
                  slew_rate_min_vps=6e5, power_max_w=0.9e-3,
                  output_swing_max_v=2.95, output_swing_min_v=0.35)

#: What the fake sizer predicts for the one metric it cannot steer.
POWER_W = 0.5e-3


def _sizing(spec: SizingSpec) -> SizingResult:
    """A fake sizing that predicts every steerable metric at its target.

    :param spec: the spec the sizer was given.
    :returns: a sizing with no devices; its predicted metrics are the spec's
        steerable targets, and :data:`POWER_W`.
    """
    predicted = {m.key: getattr(spec, m.spec_field) for m in OPAMP_METRICS
                 if m.retarget_scale and getattr(spec, m.spec_field) is not None}
    return SizingResult(transistors={}, resistors={}, capacitors={},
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


def _run(monkeypatch, simulate, rounds=3, check_bias=None, size=None):
    """Run the loop from the sizing at :data:`SPEC`.

    :param monkeypatch: pytest's fixture, to swap in the fake sizer.
    :param simulate: the fake simulator.
    :param rounds: the most rounds.
    :param check_bias: the fake bias gate; every circuit is sound if ``None``.
    :param size: the fake sizer; :func:`_sizing` if ``None``.
    :returns: ``(result, start, specs)``: the loop's result, the sizing it
        started from and the spec of every re-sizing, in order.
    """
    specs = []

    def fake_size(parsed, sr_result, fbr_result, topology, tech, spec):
        specs.append(spec)
        return (size or _sizing)(spec)
    monkeypatch.setattr("circuitgenome.sizer.closed_loop.size_circuit", fake_size)
    start = _sizing(SPEC)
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
