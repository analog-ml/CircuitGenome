"""The VCO's SPICE bench (``sizer/vco/verify.py``, issues #421, #430 and #431).

``simulate_vco`` runs a kicked transient at each end of the control range,
reads the frequency and, at ``vctrl_max``, the power, and lists the control
voltages at which the ring does not oscillate rail to rail.  When the spec
bounds them it also reads the tuning curve along the range, the frequency
at two other supplies, and the period jitter under injected device noise.
"""
from __future__ import annotations

import re
from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.sizer import load_tech
from circuitgenome.sizer.models import normalized_margins
from circuitgenome.sizer.vco import VCO_METRICS, load_vco_spec, size_vco
from circuitgenome.sizer.spice.noise import mosfets
from circuitgenome.sizer.spice.netlist import parse_subckt
from circuitgenome.sizer.vco.ring import (
    phase_noise,
    supply_sensitivity,
    tuning_gain,
    tuning_grid,
)
from circuitgenome.sizer.vco import verify
from circuitgenome.sizer.vco.verify import (
    JITTER_CYCLES,
    JITTER_RUNS,
    MEASURED_FRACTION,
    NOISE_POINTS_PER_PERIOD,
    _period_scatter,
    _read,
    simulate_vco,
)
from circuitgenome.synthesizer import to_flat_spice
from tests.test_vco_sizer import BOTH, BOTH_5, NMOS_ONLY, NMOS_ONLY_5, SPEC, _tech, _vco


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


# --- the period jitter --------------------------------------------------------------

def _jittery(t, period, sigma, rng):
    """A rail-to-rail square wave whose rising edges are ``period`` apart,
    each shifted by a Gaussian of standard deviation ``sigma``."""
    count = int(t[-1] / period) + 2
    rises = period * np.arange(count) + sigma * rng.standard_normal(count)
    since = t - rises[np.clip(np.searchsorted(rises, t) - 1, 0, count - 1)]
    return np.where((since >= 0) & (since < period / 2), 3.3, 0.0)


def test_the_period_scatter_is_read_over_the_runs_last_two_thirds():
    t = np.linspace(0, 300e-9, 600001)
    rng = np.random.default_rng(0)
    scatter = _period_scatter(t, _jittery(t, 5e-9, 20e-12, rng), SPEC, 300e-9)
    # Two independent edge shifts per period: √2 times one edge's.
    assert scatter == pytest.approx(20e-12 * np.sqrt(2), rel=0.25)
    assert MEASURED_FRACTION == 2 / 3
    assert _period_scatter(t, np.full_like(t, 1.0), SPEC, 300e-9) is None


def test_the_jitter_is_the_noisy_runs_scatter_less_the_noiseless_runs(monkeypatch):
    """One noiseless run reads gm and gds; each noisy run has a source across
    every MOSFET, with noise of its own."""
    decks = []
    rng = np.random.default_rng(0)

    def fake_run(deck):
        decks.append(deck)
        stop = float(re.search(r"tran \S+ (\S+) ", deck).group(1))
        probes = re.search(r"wrdata __OUT__ (.*)", deck).group(1).split()
        t = np.linspace(0, stop, 600001)
        if "v(out)" != probes[0] or "i(Vsup)" in probes:       # a frequency run
            out = _square(t, 200e6, 0.0, 3.3)
            return np.column_stack([t, out, t, np.full_like(t, -1e-4)])
        out = _jittery(t, 5e-9, 5e-12 if "Inoise_" in deck else 1e-12, rng)
        return np.column_stack([t, out] + [c for _ in probes[1:]
                                           for c in (t, np.full_like(t, 1e-4))])

    monkeypatch.setattr(verify, "run", fake_run)
    spec = replace(SPEC, phase_noise_max_dbc_hz=-90.0)
    circuit = _vco(*BOTH)
    result = size_vco(circuit, _tech(), spec)
    measured = simulate_vco(to_flat_spice(circuit), result, _tech(), spec)
    assert measured["notes"] == [] and len(decks) == 2 + 1 + JITTER_RUNS
    quiet, noisy = decks[2], decks[3:]
    f_pred = result.metrics["f_high_hz"]
    assert f"tran {1 / (f_pred * 200):g} {JITTER_CYCLES / f_pred:g} " in quiet
    devices = mosfets(parse_subckt(to_flat_spice(circuit))[2])
    assert "Inoise_" not in quiet and quiet.count("[gm]") == 2 * len(devices)
    for deck in noisy:
        assert deck.count("\nInoise_") == len(devices)
    # The starving NMOS sits between a net inside the ring and ground.
    source = re.search(r"Inoise_mn1_stage1 (\S+) (\S+) PWL\((.*)\)", noisy[0])
    assert source.group(1).startswith("xdut.") and source.group(2) == "0"
    samples = source.group(3).split()
    assert float(samples[4]) - float(samples[2]) == pytest.approx(
        1 / (f_pred * NOISE_POINTS_PER_PERIOD))
    assert noisy[0] != noisy[1]                                # each run its own noise
    # √2 per period from the two edges: √(50 − 2) ps.
    assert measured["period_jitter_s"] == pytest.approx(np.sqrt(48) * 1e-12, rel=0.25)
    assert measured["phase_noise_dbc_hz"] == pytest.approx(phase_noise(
        measured["period_jitter_s"], measured["f_high_hz"], 1e6))


def test_without_a_noise_bound_the_jitter_is_not_measured(monkeypatch):
    runs = _fake_runs(monkeypatch)
    measured = _simulate(SPEC)
    assert len(runs) == 2
    assert measured["period_jitter_s"] is None and measured["phase_noise_dbc_hz"] is None


def test_a_noisy_run_that_does_not_finish_leaves_the_jitter_unmeasured(monkeypatch):
    def fake_run(deck):
        if "Inoise_" in deck:
            return None
        stop = float(re.search(r"tran \S+ (\S+) ", deck).group(1))
        columns = len(re.search(r"wrdata __OUT__ (.*)", deck).group(1).split())
        t = np.linspace(0, stop, 60001)
        return np.column_stack([t, _square(t, 200e6, 0.0, 3.3)]
                               + [c for _ in range(columns - 1)
                                  for c in (t, np.full_like(t, 1e-4))])

    monkeypatch.setattr(verify, "run", fake_run)
    measured = _simulate(replace(SPEC, period_jitter_max_s=1e-12))
    assert measured["period_jitter_s"] is None and measured["phase_noise_dbc_hz"] is None
    assert measured["notes"] == ["Period jitter not measured: a noisy run did not finish"]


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
    """The 3-stage ring starved on both rails stops short of a rail at
    vctrl_min, where the followed ring lets it through
    (docs/theory/vco_sizing.rst)."""
    assert _measured(BOTH)["not_oscillating"] == [SPEC.vctrl_min]


@pytest.mark.spice
@spice
def test_docs_vco_sizing_tuning_curve_against_the_bench():
    """docs/theory/vco_sizing.rst: the 5-stage ring starved on both rails
    tunes 172 MHz/V at its steepest with a linearity of 0.73, and moves
    96 MHz per volt of supply; the followed ring predicts 180 MHz/V, 0.71 and
    101 MHz/V."""
    circuit = _vco(*BOTH_5)
    result = size_vco(circuit, _tech(), TUNING_SPEC)
    measured = simulate_vco(to_flat_spice(circuit), result, _tech(), TUNING_SPEC)
    assert measured["not_oscillating"] == [] and measured["notes"] == []
    assert (round(measured["kvco_hz_per_v"] / 1e6), round(measured["kvco_linearity"], 2),
            round(measured["supply_pushing_hz_per_v"] / 1e6)) == (172, 0.73, 96)
    p = result.metrics
    assert (round(p["kvco_hz_per_v"] / 1e6), round(p["kvco_linearity"], 2),
            round(p["supply_pushing_hz_per_v"] / 1e6)) == (180, 0.71, 101)
    # The two ends and the power the page quotes next to them.
    assert (round(measured["f_high_hz"] / 1e6), round(measured["f_low_hz"] / 1e6, 1),
            round(measured["power_w"] * 1e6)) == (350, 32.5, 962)


@pytest.mark.spice
@spice
def test_docs_vco_sizing_jitter_against_the_bench():
    """docs/theory/vco_sizing.rst: under injected device noise the 5-stage
    ring starved on both rails shows about 903 fs of period jitter at
    350 MHz, −104.6 dBc/Hz at 1 MHz; the model predicts 971 fs at 359 MHz,
    −103.6 dBc/Hz."""
    spec = replace(SPEC, phase_noise_max_dbc_hz=-100.0)
    circuit = _vco(*BOTH_5)
    result = size_vco(circuit, _tech(), spec)
    measured = simulate_vco(to_flat_spice(circuit), result, _tech(), spec)
    assert measured["not_oscillating"] == [] and measured["notes"] == []
    assert round(measured["f_high_hz"] / 1e6) == 350
    assert measured["period_jitter_s"] == pytest.approx(903e-15, rel=0.05)
    assert measured["phase_noise_dbc_hz"] == pytest.approx(-104.6, abs=0.5)
    p = result.metrics
    assert (round(p["period_jitter_s"] * 1e15), round(p["f_high_hz"] / 1e6),
            round(p["phase_noise_dbc_hz"], 1)) == (971, 359, -103.6)


SKY130_SPEC = load_vco_spec("examples/vco_specs/spec_sky130.yaml")


@pytest.mark.spice
@pytest.mark.slow
@spice
def test_docs_vco_sizing_sky130_benchmark():
    """docs/theory/vco_sizing.rst, "On sky130": each ring's top frequency in
    ngspice against the followed ring's, and the 5-stage ring starved on both
    rails, the one that meets the benchmark."""
    tech = load_tech("sky130")
    assert (tech.nmos.cdb, tech.pmos.cdb) == (1.40e-16, 1.52e-16)
    spec = replace(SKY130_SPEC, kvco_max_hz_per_v=None, kvco_linearity_min=None,
                   supply_pushing_max_hz_per_v=None, phase_noise_max_dbc_hz=None)
    tops = {}
    for template, cell in (BOTH, BOTH_5, NMOS_ONLY_5, ("ring_vco_diff_3", "symmetric_load_cell"),
                           ("ring_vco_diff_4", "symmetric_load_cell")):
        circuit = _vco(template, cell)
        result = size_vco(circuit, tech, spec)
        measured = simulate_vco(to_flat_spice(circuit), result, tech, spec)
        tops[template, cell] = (round(measured["f_high_hz"] / 1e6),
                                round(measured["f_high_hz"] / result.metrics["f_high_hz"], 2))
    assert list(tops.values()) == [(523, 0.87), (521, 0.87), (496, 0.83), (509, 0.85), (374, 0.62)]
    nmos_only = _vco(*NMOS_ONLY)
    stalled = simulate_vco(to_flat_spice(nmos_only), size_vco(nmos_only, tech, spec), tech, spec)
    assert sorted(stalled["not_oscillating"]) == [spec.vctrl_min, spec.vctrl_max]

    circuit = _vco(*BOTH_5)
    result = size_vco(circuit, tech, SKY130_SPEC)
    measured = simulate_vco(to_flat_spice(circuit), result, tech, SKY130_SPEC)
    assert measured["notes"] == []
    assert (round(measured["power_w"] * 1e6), round(result.metrics["power_w"] * 1e6),
            round(measured["kvco_hz_per_v"] / 1e6), round(measured["kvco_linearity"], 2),
            round(measured["supply_pushing_hz_per_v"] / 1e6),
            round(measured["phase_noise_dbc_hz"], 1)) == (572, 600, 572, 0.58, 106, -100.4)
    assert all(m >= 0 for m in normalized_margins(measured, SKY130_SPEC, VCO_METRICS).values())

