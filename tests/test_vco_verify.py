"""The VCO's SPICE bench (``sizer/vco/verify.py``, issues #421 and #431).

``simulate_vco`` runs a kicked transient at each end of the control range,
reads the frequency and, at ``vctrl_max``, the power, and lists the control
voltages at which the ring does not oscillate rail to rail.  When the spec
bounds them it also reads the tuning curve along the range and the frequency
at two other supplies.
"""
from __future__ import annotations

import re
from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.sizer.vco import VCO_METRICS, size_vco
from circuitgenome.sizer.vco.ring import supply_sensitivity, tuning_gain, tuning_grid
from circuitgenome.sizer.vco import verify
from circuitgenome.sizer.vco.verify import _read, simulate_vco
from circuitgenome.synthesizer import to_flat_spice
from tests.test_vco_sizer import BOTH, BOTH_5, NMOS_ONLY, SPEC, _tech, _vco


def _square(t, f, low, high):
    return np.where((t * f) % 1.0 < 0.5, high, low)


def test_the_reader_takes_the_frequency_over_whole_periods():
    t = np.linspace(0, 1e-6, 200001)
    supply = np.full_like(t, -2e-4)
    f, i = _read(t, _square(t, 50e6, 0.0, 3.3), supply, SPEC, 1e-6)
    assert f == pytest.approx(50e6, rel=1e-3) and i == pytest.approx(2e-4)


@pytest.mark.parametrize("low, high, f", [
    (1.4, 3.3, 50e6),     # oscillates over part of the supply only
    (0.0, 3.3, 3e6),      # too few periods in the read window
])
def test_the_reader_refuses_what_is_not_a_rail_to_rail_oscillation(low, high, f):
    t = np.linspace(0, 1e-6, 200001)
    assert _read(t, _square(t, f, low, high), np.zeros_like(t), SPEC, 1e-6) is None


def test_a_failed_run_measures_nothing(monkeypatch):
    monkeypatch.setattr(verify, "run", lambda deck: None)
    circuit = _vco(*BOTH)
    measured = simulate_vco(to_flat_spice(circuit), size_vco(circuit, _tech(), SPEC),
                            _tech(), SPEC)
    assert all(measured[m.key] is None for m in VCO_METRICS)
    assert measured["not_oscillating"] == [SPEC.vctrl_max, SPEC.vctrl_min]


# --- the tuning sweep and the supply runs ----------------------------------------

#: Every bound of #431 set, loosely.
TUNING_SPEC = replace(SPEC, kvco_max_hz_per_v=1e9, kvco_linearity_min=0.1,
                      supply_pushing_max_hz_per_v=1e9)


def _fake_ring(vctrl, vdd):
    """A made-up ring's frequency: bends with vctrl and falls with the supply."""
    return 40e6 * vctrl ** 1.5 * (3.3 / vdd)


def _fake_runs(monkeypatch, stalls_at=None):
    """Make ``run`` return a rail-to-rail square wave at :func:`_fake_ring`'s
    frequency for the deck's control voltage and supply, and record them.

    :param stalls_at: a control voltage at which the output swings over part
        of the supply only.
    """
    runs = []

    def fake_run(deck):
        vctrl = float(re.search(r"Vc vctrl 0 dc (\S+)", deck).group(1))
        vdd = float(re.search(r"Vsup vdd 0 dc (\S+)", deck).group(1))
        stop = float(re.search(r"tran \S+ (\S+) ", deck).group(1))
        runs.append((vctrl, vdd))
        t = np.linspace(0, stop, 60001)
        low = 0.5 * vdd if vctrl == stalls_at else 0.0
        out = _square(t, _fake_ring(vctrl, vdd), low, vdd)
        return np.column_stack([t, out, t, np.full_like(t, -1e-4)])

    monkeypatch.setattr(verify, "run", fake_run)
    return runs


def _simulate(spec):
    circuit = _vco(*BOTH)
    return simulate_vco(to_flat_spice(circuit), size_vco(circuit, _tech(), spec), _tech(), spec)


def test_without_tuning_bounds_only_the_two_ends_are_run(monkeypatch):
    runs = _fake_runs(monkeypatch)
    measured = _simulate(SPEC)
    assert runs == [(3.0, 3.3), (1.0, 3.3)]
    assert measured["kvco_hz_per_v"] is None and measured["kvco_linearity"] is None
    assert measured["supply_pushing_hz_per_v"] is None and measured["notes"] == []


def test_a_tuning_bound_reads_the_curve_along_the_grid(monkeypatch):
    runs = _fake_runs(monkeypatch)
    measured = _simulate(replace(SPEC, kvco_linearity_min=0.1))
    grid = tuning_grid(SPEC)
    assert runs == [(3.0, 3.3), (1.0, 3.3)] + [(v, 3.3) for v in grid[1:-1]]
    kvco, linearity = tuning_gain(grid, [_fake_ring(v, 3.3) for v in grid])
    assert measured["kvco_hz_per_v"] == pytest.approx(kvco, rel=5e-3)
    assert measured["kvco_linearity"] == pytest.approx(linearity, rel=2e-2)
    assert measured["supply_pushing_hz_per_v"] is None


def test_a_supply_bound_reads_vctrl_max_either_side_of_the_supply(monkeypatch):
    runs = _fake_runs(monkeypatch)
    measured = _simulate(replace(SPEC, supply_pushing_max_hz_per_v=1e9))
    assert runs[2:] == [(3.0, pytest.approx(3.135)), (3.0, pytest.approx(3.465))]
    assert measured["supply_pushing_hz_per_v"] == pytest.approx(supply_sensitivity(
        _fake_ring(3.0, 3.135), _fake_ring(3.0, 3.465), 3.3), rel=2e-2)
    assert measured["kvco_hz_per_v"] is None and len(runs) == 4


def test_a_stall_inside_the_range_fails_the_ring_and_leaves_no_tuning_gain(monkeypatch):
    runs = _fake_runs(monkeypatch, stalls_at=2.0)
    measured = _simulate(TUNING_SPEC)
    assert len(runs) == 11 and measured["not_oscillating"] == [2.0]
    assert measured["kvco_hz_per_v"] is None and measured["kvco_linearity"] is None
    assert measured["notes"] == [
        "does not oscillate rail to rail at vctrl = 2.0 V",
        "Tuning gain not measured: the ring does not oscillate over the whole control range"]
    assert measured["supply_pushing_hz_per_v"] is not None


def test_a_dead_end_skips_the_sweep(monkeypatch):
    runs = _fake_runs(monkeypatch, stalls_at=1.0)
    measured = _simulate(replace(SPEC, kvco_max_hz_per_v=1e9))
    assert runs == [(3.0, 3.3), (1.0, 3.3)] and measured["not_oscillating"] == [1.0]
    assert measured["kvco_hz_per_v"] is None


spice = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")


@cache
def _measured(variants, vctrl_min=SPEC.vctrl_min):
    """The bench's reading of a VCO sized to ``SPEC``, run at ``vctrl_min``."""
    circuit = _vco(*variants)
    return simulate_vco(to_flat_spice(circuit), size_vco(circuit, _tech(), SPEC),
                        _tech(), replace(SPEC, vctrl_min=vctrl_min))


@pytest.mark.spice
@spice
def test_a_five_stage_ring_starved_on_both_rails_is_measured():
    """Both ends oscillate rail to rail, slower at vctrl_min, and the power
    is at least what charging the load alone takes."""
    measured = _measured(BOTH_5)
    assert measured["not_oscillating"] == [] and measured["notes"] == []
    assert 0 < measured["f_low_hz"] < measured["f_high_hz"]
    assert measured["power_w"] > measured["f_high_hz"] * SPEC.cl * SPEC.vdd ** 2


@pytest.mark.spice
@spice
def test_a_control_voltage_under_threshold_does_not_oscillate():
    measured = _measured(BOTH, vctrl_min=0.3)
    assert measured["not_oscillating"] == [0.3] and measured["f_low_hz"] is None
    assert measured["f_high_hz"] is not None


@pytest.mark.spice
@spice
def test_a_partial_swing_counts_as_not_oscillating():
    """The 3-stage NMOS-only ring, its inverters widened to slow it, swings
    over part of the supply only (docs/theory/vco_sizing.rst)."""
    assert _measured(NMOS_ONLY)["not_oscillating"] == [SPEC.vctrl_max, SPEC.vctrl_min]


@pytest.mark.spice
@spice
def test_docs_vco_sizing_tuning_curve_against_the_bench():
    """docs/theory/vco_sizing.rst: the 5-stage ring starved on both rails
    tunes 165 MHz/V at its steepest with a linearity of 0.73, and moves
    94 MHz per volt of supply; the model predicts 244 MHz/V, 0.80 and
    138 MHz/V."""
    circuit = _vco(*BOTH_5)
    result = size_vco(circuit, _tech(), TUNING_SPEC)
    measured = simulate_vco(to_flat_spice(circuit), result, _tech(), TUNING_SPEC)
    assert measured["not_oscillating"] == [] and measured["notes"] == []
    assert (round(measured["kvco_hz_per_v"] / 1e6), round(measured["kvco_linearity"], 2),
            round(measured["supply_pushing_hz_per_v"] / 1e6)) == (165, 0.73, 94)
    p = result.metrics
    assert (round(p["kvco_hz_per_v"] / 1e6), round(p["kvco_linearity"], 2),
            round(p["supply_pushing_hz_per_v"] / 1e6)) == (244, 0.80, 138)
