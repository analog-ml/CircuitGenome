"""The comparator's SPICE bench (``sizer/comparator/verify.py``, issues #416,
#424, #425, #426 and #428).

``simulate_comparator`` clocks a sized StrongARM through the input signs
``+ + − −`` (after a discarded first decision) and measures the decision
delay, the energy per decision, the reset time, the kickback charge and how
many decisions went the wrong way.  A double-tail comparator is clocked on
``clk`` and its inverse ``clkb``.  When the spec bounds the offset, it also measures the offset's
spread over mismatch draws, by a bisection on each draw's input; when it
bounds the noise, the same over noise realisations.
"""
from __future__ import annotations

from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.comparator import COMPARATOR_METRICS, load_comparator_spec, size_comparator
from circuitgenome.sizer.comparator import verify
from circuitgenome.sizer.comparator.verify import (
    DECISIONS,
    INPUT_CM_STEPS,
    NOISE_BRACKET_V,
    NOISE_DRAWS,
    NOISE_LEAD_PERIODS,
    NOISE_POINTS_PER_PERIOD,
    NOISE_STEPS,
    SIGNS,
    START_S,
    _input_cm_range,
    _kickback_charge,
    _works_at,
    OFFSET_BRACKET_V,
    OFFSET_DRAWS,
    OFFSET_SEED,
    OFFSET_STEPS,
    _decides_high,
    _flip_sigma,
    _noise_sigma,
    _noise_sources,
    _reset_time,
    _supply_and_clock,
    simulate_comparator,
)
from circuitgenome.sizer.devices.thermal_noise import (
    NOISE_GAMMA,
    THERMAL_ENERGY_J,
    channel_noise_density,
)
from circuitgenome.sizer.spice.noise import mosfets, noise_source, white_noise_current
from circuitgenome.sizer.spice.netlist import inject_sizes, parse_subckt
from circuitgenome.sizer.models import normalized_margins
from circuitgenome.sizer.spice import netlist
from circuitgenome.sizer.spice.ngspice import ngspice_available, run
from circuitgenome.synthesizer import to_flat_spice
from tests.test_comparator_sizer import SPEC, _circuit

FULL = {"nmos": ("strongarm_comparator", "differential_pair_nmos",
                 "reset_outputs_and_internal_pmos"),
        "pmos": ("strongarm_comparator", "differential_pair_pmos",
                 "reset_outputs_and_internal_nmos")}
BUFFERED = ("strongarm_comparator_buffered", "differential_pair_nmos", "reset_outputs_pmos")
#: The NMOS-input StrongARM whose reset leaves the input pair's drains alone.
TWO_SWITCH = ("strongarm_comparator", "differential_pair_nmos", "reset_outputs_pmos")
DOUBLE_TAIL = {"nmos": ("double_tail_comparator", "differential_pair_nmos",
                        "reset_outputs_pmos"),
               "pmos": ("double_tail_comparator", "differential_pair_pmos",
                        "reset_outputs_nmos"),
               "buffered": ("double_tail_comparator_buffered", "differential_pair_nmos",
                            "reset_outputs_pmos")}


@cache
def _tech():
    return load_tech("gf180mcu")


@cache
def _measured(variants, swap_inputs=False):
    """The bench's reading of a comparator sized to ``SPEC``.

    :param variants: ``(template, input pair, reset)``.
    :param swap_inputs: wire ``inp`` and ``inn`` the other way round.
    """
    circuit = _circuit(*variants)
    text = to_flat_spice(circuit)
    if swap_inputs:   # the input devices' gates trade nets
        text = text.replace(" inp ", " _in_ ").replace(" inn ", " inp ").replace(" _in_ ", " inn ")
    return simulate_comparator(text, size_comparator(circuit, _tech(), SPEC), _tech(), SPEC)


def test_reset_time_is_the_last_node_to_settle():
    """Two nodes reset to vdd: one is already there, the other ramps from 0 V
    over 1 ns and enters the 10 % band 0.9 ns after the edge.  A node that
    never gets there has no reset time."""
    t = np.linspace(0, 2e-9, 2001)
    ramp = np.clip((t - 1e-9) / 1e-9, 0, 1) * 3.3          # 0 V → 3.3 V over 1 ns
    flat = np.full_like(t, 3.3)
    settle = _reset_time(t, [(ramp, 3.3), (flat, 3.3)], 1e-9, 2e-9 + 1e-12, SPEC)
    assert settle == pytest.approx(0.9e-9, abs=2e-12)
    assert _reset_time(t, [(ramp * 0.5, 3.3)], 1e-9, 2e-9 + 1e-12, SPEC) is None


def test_a_failed_run_measures_nothing(monkeypatch):
    monkeypatch.setattr(verify, "run", lambda deck: None)
    circuit = _circuit(*FULL["nmos"])
    measured = simulate_comparator(to_flat_spice(circuit),
                                   size_comparator(circuit, _tech(), SPEC), _tech(), SPEC)
    assert all(measured[m.key] is None for m in COMPARATOR_METRICS)
    assert measured["wrong_decisions"] is None
    assert measured["notes"] == ["the clocked transient did not finish"]


# --- the clocks ------------------------------------------------------------------

def test_a_double_tail_gets_the_inverted_clock_too():
    """clkb is clk with its two levels swapped, on the same edges; a
    comparator without the port gets no such source."""
    strongarm = _supply_and_clock(SPEC, True, ["clk", "inp", "inn", "outp", "outn"])
    double_tail = _supply_and_clock(SPEC, True, ["clk", "clkb", "inp", "inn", "outp", "outn"])
    assert "clkb" not in strongarm and double_tail.startswith(strongarm)
    clk, clkb = double_tail.splitlines()[1:]
    assert clk.startswith("Vclk clk 0 PULSE(0 3.3 ") and clkb.startswith(
        "Vclkb clkb 0 PULSE(3.3 0 ")
    assert clk.split("PULSE(0 3.3 ")[1] == clkb.split("PULSE(3.3 0 ")[1]


# --- the kickback charge ---------------------------------------------------------

def test_the_kickback_is_the_most_charge_an_input_takes_in_one_evaluation():
    """Two inputs' currents as 1 ns pulses in each evaluation phase, 2 µA and
    −3 µA, and 5 µA pulses in the resets and the discarded first decision:
    the reading is the larger evaluation charge, 3 fC, as a magnitude."""
    period = 1.0 / SPEC.f_clk
    t = np.linspace(0, START_S + (DECISIONS + 1) * period, 60001)
    phase = (t - (START_S + period)) % period          # time since a measured evaluation edge
    measured = t >= START_S + period
    pulse = measured & (phase >= 1e-9) & (phase < 2e-9)
    in_reset = (phase >= 6e-9) & (phase < 7e-9)
    first = (t >= 2e-9) & (t < 3e-9)
    inp = 2e-6 * pulse + 5e-6 * in_reset + 5e-6 * first
    inn = -3e-6 * pulse - 5e-6 * in_reset
    assert _kickback_charge(t, [inp, inn], SPEC) == pytest.approx(3e-15, rel=1e-3)
    assert _kickback_charge(t, [inp], SPEC) == pytest.approx(2e-15, rel=1e-3)


# --- the offset's bisection ------------------------------------------------------

def _offset_sigma(decides_high):
    """The bisection as the offset's bench runs it."""
    return _flip_sigma(decides_high, OFFSET_DRAWS, OFFSET_BRACKET_V, OFFSET_STEPS,
                       "Offset", "mismatch draws")


def test_the_bisection_finds_where_each_draw_flips():
    """Draws that decide high above their own offset: the bisection finds each
    offset to the last bracket's width, so their spread too."""
    offsets = np.linspace(-0.04, 0.05, OFFSET_DRAWS)
    calls = []

    def decides_high(inputs):
        calls.append(inputs)
        return inputs > offsets

    sigma, note = _offset_sigma(decides_high)
    resolution = 2 * OFFSET_BRACKET_V / 2 ** OFFSET_STEPS
    assert note is None and len(calls) == OFFSET_STEPS
    assert sigma == pytest.approx(np.std(offsets, ddof=1), abs=resolution)
    assert np.all(calls[0] == 0.0)          # every bracket starts centred


def test_a_draw_that_never_flips_leaves_the_offset_unmeasured():
    stuck = np.arange(OFFSET_DRAWS) < 3      # three draws decide high whatever the input
    sigma, note = _offset_sigma(lambda inputs: stuck | (inputs > 0.01))
    assert sigma is None
    assert note == (f"Offset not measured: 3 of {OFFSET_DRAWS} mismatch draws did not flip "
                    f"within ±{OFFSET_BRACKET_V * 1e3:.0f} mV")


def test_a_failed_offset_run_leaves_the_offset_unmeasured():
    assert _offset_sigma(lambda inputs: None) == (
        None, "Offset not measured: a clocked transient did not finish")


def test_each_draw_is_a_mismatched_copy_with_its_own_input(monkeypatch):
    """One deck: the PDK's mismatch on with a fixed seed, and per copy a
    constant input around vcm, loads and outputs of its own."""
    decks = []

    def fake_run(deck):
        decks.append(deck)
        t = np.linspace(0, 22e-9, 23)
        # Copy k's outp − outn: positive for even k.
        return np.column_stack([c for k in range(3) for c in (t, np.full(23, (-1.0) ** k))])

    monkeypatch.setattr(verify, "run", fake_run)
    circuit = _circuit(*FULL["nmos"])
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    body = inject_sizes(body, size_comparator(circuit, _tech(), SPEC))
    decided = _decides_high(_tech(), name, ports, body, SPEC, True,
                            np.array([0.0, 0.01, -0.02]), None, mismatch_seed=OFFSET_SEED)
    assert decided.tolist() == [True, False, True]
    deck = decks[0]
    assert f".param sw_stat_mismatch=1\n.option seed={OFFSET_SEED}\n" in deck
    # Without a seed the copies are identical: the noise bench's.
    _decides_high(_tech(), name, ports, body, SPEC, True, np.array([0.0]), None,
                  noise="Inoise0_m1 a b PWL(0 0)\n")
    assert "sw_stat_mismatch=1" not in decks[1] and "Inoise0_m1 a b PWL(0 0)\n" in decks[1]
    assert "Vinp1 inp1 0 dc 1.655\nVinn1 inn1 0 dc 1.645\n" in deck
    assert "Vinp2 inp2 0 dc 1.64\nVinn2 inn2 0 dc 1.66\n" in deck
    assert deck.count("\nXdut") == 3 and "Cp2 outp2 0 2e-14\nCn2 outn2 0 2e-14\n" in deck
    assert f"Xdut2 {' '.join({'vdd!': 'vdd', 'gnd!': '0', 'clk': 'clk'}.get(p, p + '2') for p in ports)}" in deck


# --- the noise --------------------------------------------------------------------

def test_a_channels_noise_density_follows_it_from_saturation_to_triode():
    """4kT·γ·gm while it amplifies, a resistor's 4kT·gds while it conducts."""
    assert channel_noise_density(1e-3, 0.0) == pytest.approx(
        4 * THERMAL_ENERGY_J * NOISE_GAMMA * 1e-3)
    assert channel_noise_density(0.0, 1e-3) == pytest.approx(4 * THERMAL_ENERGY_J * 1e-3)
    both = channel_noise_density(np.array([1e-3, 0.0]), np.array([1e-4, 2e-3]))
    assert both == pytest.approx(4 * THERMAL_ENERGY_J * np.array([2e-3 / 3 + 1e-4, 2e-3]))


def test_noise_samples_have_the_spectral_density_asked_for():
    """Samples Δt apart with a variance of S/(2Δt) have a density of S below
    1/Δt; a density that changes scales them as its root."""
    times = np.arange(200_000) * 5e-12
    density = channel_noise_density(0.0, 1e-4)
    current = white_noise_current(times, np.full(len(times), density),
                                  np.random.default_rng(0))
    assert np.var(current) == pytest.approx(density / (2 * 5e-12), rel=0.02)
    assert abs(np.mean(current)) < 0.01 * np.std(current)
    quiet = white_noise_current(times, np.where(times < 0.5e-6, density, 0.0),
                                np.random.default_rng(0))
    assert np.all(quiet[times >= 0.5e-6] == 0) and np.all(quiet[:10] == current[:10])
    line = noise_source("Inoise", "a", "b", times[:3], current[:3])
    assert line.startswith("Inoise a b PWL(-5.000000e-12 0 0.000000e+00 ")
    assert line.endswith(" 1.500000e-11 0)\n")


def test_every_copy_gets_its_own_noise_across_every_mosfet():
    circuit = _circuit(*FULL["nmos"])
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    devices = mosfets(body)
    assert ("m1_input_pair", "net_int1", "net_tail", "nmos") in devices
    times = 11e-9 + np.arange(4) * 5e-12
    densities = {ref: np.full(4, 1e-24) for ref, *_ in devices}
    lines = _noise_sources(body, ports, times, densities, 3).splitlines()
    assert len(lines) == 3 * len(devices)
    by_name = {line.split()[0]: line for line in lines}
    # An internal net is the copy's own; a port is the copy's input or
    # output, or the shared supply and clock.
    assert by_name["Inoise1_m1_input_pair"].startswith(
        "Inoise1_m1_input_pair xdut1.net_int1 xdut1.net_tail PWL(")
    assert by_name["Inoise2_m1_clocked_tail"].split()[1:3] == ["xdut2.net_tail", "0"]
    assert by_name["Inoise0_m1_reset"].split()[1:3] == ["outn0", "vdd"]
    # Zero just outside the window, and a different realisation per copy.
    points = by_name["Inoise0_m1_input_pair"].split("PWL(")[1].rstrip(")").split()
    assert (points[:2], points[-2:]) == (["1.099500e-08", "0"], ["1.102000e-08", "0"])
    assert by_name["Inoise0_m1_input_pair"].split("PWL(")[1] != \
        by_name["Inoise1_m1_input_pair"].split("PWL(")[1]
    assert _noise_sources(body, ports, times, densities, 3).splitlines() == lines


def test_the_noise_runs_from_the_end_of_the_reset_to_twice_the_delay_bound(monkeypatch):
    seen = {}

    def densities(tech, name, ports, body, spec, nmos_input, times, corner):
        seen["times"] = times
        return {ref: np.zeros(len(times)) for ref, *_ in mosfets(body)}

    def decides_high(tech, name, ports, body, spec, nmos_input, inputs, corner,
                     mismatch_seed=None, noise=""):
        seen["mismatch"], seen["copies"] = mismatch_seed, len(inputs)
        return inputs > 1e-3 * np.linspace(-1, 1, len(inputs))

    monkeypatch.setattr(verify, "_noise_densities", densities)
    monkeypatch.setattr(verify, "_decides_high", decides_high)
    circuit = _circuit(*FULL["nmos"])
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    sigma, note = _noise_sigma(_tech(), name, ports, body, SPEC, True, None)
    period = 1 / SPEC.f_clk
    edge = START_S + period
    assert seen["times"][0] == pytest.approx(edge - NOISE_LEAD_PERIODS * period)
    assert seen["times"][-1] == pytest.approx(edge + 2 * SPEC.delay_max_s, abs=period / 1000)
    assert np.diff(seen["times"]) == pytest.approx(period / NOISE_POINTS_PER_PERIOD)
    assert (seen["mismatch"], seen["copies"], note) == (None, NOISE_DRAWS, None)
    assert sigma == pytest.approx(np.std(1e-3 * np.linspace(-1, 1, NOISE_DRAWS), ddof=1),
                                  abs=2 * NOISE_BRACKET_V / 2 ** NOISE_STEPS)


def test_a_failed_noise_run_leaves_the_noise_unmeasured(monkeypatch):
    monkeypatch.setattr(verify, "run", lambda deck: None)
    circuit = _circuit(*FULL["nmos"])
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    body = inject_sizes(body, size_comparator(circuit, _tech(), SPEC))
    assert _noise_sigma(_tech(), name, ports, body, SPEC, True, None) == (
        None, "Noise not measured: a clocked transient did not finish")


def test_docs_comparator_sizing_noise_bench_numbers():
    """``docs/theory/comparator_sizing.rst``: 12 runs narrow ±20 mV to about
    10 µV, the noise is sampled every 5 ps on the benchmark's clock, and it
    starts 1 ns before the edge."""
    assert (NOISE_STEPS, NOISE_DRAWS, NOISE_BRACKET_V) == (12, 32, 0.02)
    assert round(2 * NOISE_BRACKET_V / 2 ** NOISE_STEPS * 1e6) == 10
    period = 1 / SPEC.f_clk
    assert (round(period / NOISE_POINTS_PER_PERIOD * 1e12), NOISE_LEAD_PERIODS * period) == \
        (5, pytest.approx(1e-9))


# --- the input common-mode range's search ----------------------------------------

def test_a_comparator_that_works_at_both_rails_is_not_searched():
    calls = []

    def works(vcms):
        calls.append(vcms.tolist())
        return np.full(len(vcms), True)

    assert _input_cm_range(works, SPEC) == (0.0, SPEC.vdd, None)
    assert calls == [[0.0, SPEC.vcm, SPEC.vdd]]


def test_the_search_finds_where_it_stops_working_towards_each_rail():
    """Working between 1.0 V and 2.5 V: each end is the last common mode found
    working, within the last bracket's width of the true edge."""
    calls = []

    def works(vcms):
        calls.append(len(vcms))
        return (vcms >= 1.0) & (vcms <= 2.5)

    low, high, note = _input_cm_range(works, SPEC)
    resolution = SPEC.vcm / 2 ** INPUT_CM_STEPS
    assert note is None and calls == [3] + [2] * INPUT_CM_STEPS
    assert 1.0 <= low < 1.0 + resolution and 2.5 - resolution < high <= 2.5


def test_only_the_side_that_fails_at_its_rail_is_searched():
    calls = []

    def works(vcms):
        calls.append(len(vcms))
        return vcms >= 1.0

    low, high, _ = _input_cm_range(works, SPEC)
    assert high == SPEC.vdd and 1.0 <= low < 1.01 and calls == [3] + [1] * INPUT_CM_STEPS


def test_no_range_when_it_does_not_work_at_vcm_or_a_run_fails():
    assert _input_cm_range(lambda vcms: vcms > 2.0, SPEC) == (
        None, None,
        "Input common-mode range not measured: the comparator does not decide right "
        "and in time at vcm")
    failed = "Input common-mode range not measured: a clocked transient did not finish"
    assert _input_cm_range(lambda vcms: None, SPEC) == (None, None, failed)
    runs = iter([np.array([False, True, True]), None])
    assert _input_cm_range(lambda vcms: next(runs), SPEC) == (None, None, failed)


def _decisions_waveform(t, delays, signs=SIGNS[1:]):
    """``outp − outn`` of a comparator that decides ``signs`` after ``delays``
    and resets to zero in between."""
    diff = np.zeros_like(t)
    period = 1.0 / SPEC.f_clk
    for k, (sign, delay) in enumerate(zip(signs, delays), start=1):
        edge = START_S + SPEC.t_rise / 2 + k * period
        diff[(t >= edge + delay) & (t < edge + period / 2)] = sign * SPEC.vdd
    return diff


def test_a_copy_works_when_every_decision_is_right_and_in_time(monkeypatch):
    """Three copies at three common modes: one in time, one whose last decision
    is late, one that decides one the wrong way."""
    decks = []

    def fake_run(deck):
        decks.append(deck)
        t = np.linspace(0, 52e-9, 52001)                       # 1 ps apart
        late = [0.5e-9, 0.5e-9, 0.5e-9, 2.4e-9]
        return np.column_stack([
            t, _decisions_waveform(t, [0.5e-9] * 4),
            t, _decisions_waveform(t, late),
            t, _decisions_waveform(t, [0.5e-9] * 4, signs=(+1, +1, -1, +1))])

    monkeypatch.setattr(verify, "run", fake_run)
    circuit = _circuit(*FULL["nmos"])
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    body = inject_sizes(body, size_comparator(circuit, _tech(), SPEC))
    working = _works_at(_tech(), name, ports, body, SPEC, True,
                        np.array([1.0, 1.65, 2.5]), None)
    assert working.tolist() == [True, False, False]
    deck = decks[0]
    assert "sw_stat_mismatch=1" not in deck and deck.count("\nXdut") == 3
    # Each copy's inputs carry the bench's pattern around its own common mode.
    assert "Vinp0 inp0 0 PULSE(1.0005 0.9995 " in deck
    assert "Vinn2 inn2 0 PULSE(2.4995 2.5005 " in deck


def test_docs_comparator_sizing_offset_bench_numbers():
    """``docs/theory/comparator_sizing.rst``: 12 runs narrow ±300 mV to about
    0.15 mV, and 32 draws leave the spread uncertain by about 13 %."""
    assert (OFFSET_STEPS, OFFSET_DRAWS, OFFSET_BRACKET_V) == (12, 32, 0.3)
    assert round(2 * OFFSET_BRACKET_V / 2 ** OFFSET_STEPS * 1e3, 2) == 0.15
    assert round(100 / np.sqrt(2 * (OFFSET_DRAWS - 1))) == 13


spice = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")


@pytest.mark.spice
@spice
@pytest.mark.parametrize("polarity", ["nmos", "pmos"])
def test_a_full_strongarm_is_measured(polarity):
    """Every metric read, every decision right, and the readings sane: a
    decision and a reset inside their half-period, and at least the energy the
    loads alone take."""
    measured = _measured(FULL[polarity])
    assert measured["wrong_decisions"] == 0 and measured["notes"] == []
    assert measured["offset_sigma_v"] is None      # the spec does not bound it
    assert measured["input_cm_min_v"] is None and measured["input_cm_max_v"] is None
    half = SPEC.half_period
    assert 0 < measured["delay_s"] < half and 0 < measured["reset_s"] < half
    assert measured["energy_j"] > SPEC.cl * SPEC.vdd ** 2


@pytest.mark.spice
@spice
@pytest.mark.parametrize("polarity", ["nmos", "pmos"])
def test_the_kickback_charge_is_about_the_gate_oxides(polarity):
    """An input takes the charge its gate oxide holds at vcm, and up to half as
    much again: the model leaves out the drain's swing across the gate-drain
    overlap, and a tail node that floats past the input's level after a reset."""
    predicted = size_comparator(_circuit(*FULL[polarity]), _tech(), SPEC).metrics["kickback_c"]
    assert 0.9 < _measured(FULL[polarity])["kickback_c"] / predicted < 1.5


@pytest.mark.spice
@spice
@pytest.mark.parametrize("kind", ["nmos", "pmos", "buffered"])
def test_a_double_tail_is_measured(kind):
    """Every decision right and every metric read.  Its latch outputs rest at
    the rail opposite the one its drains are precharged to, a buffer inverting
    that again; the bench reads each as reset."""
    measured = _measured(DOUBLE_TAIL[kind])
    assert measured["wrong_decisions"] == 0 and measured["notes"] == []
    half = SPEC.half_period
    assert 0 < measured["delay_s"] < half and 0 < measured["reset_s"] < half
    assert measured["energy_j"] > SPEC.cl * SPEC.vdd ** 2
    predicted = size_comparator(_circuit(*DOUBLE_TAIL[kind]), _tech(), SPEC).metrics
    assert 0.5 < measured["delay_s"] / predicted["delay_s"] < 1.5
    assert 0.9 < measured["kickback_c"] / predicted["kickback_c"] < 1.6


@pytest.mark.spice
@spice
def test_a_double_tails_offset_is_measured_over_mismatch_draws():
    """The PMOS-input one's offset spreads about as predicted."""
    spec = replace(SPEC, offset_max_v=10e-3)
    circuit = _circuit(*DOUBLE_TAIL["pmos"])
    result = size_comparator(circuit, _tech(), spec)
    measured = simulate_comparator(to_flat_spice(circuit), result, _tech(), spec)
    assert measured["notes"] == []
    assert 0.7 < measured["offset_sigma_v"] / result.metrics["offset_sigma_v"] < 1.5


@pytest.mark.spice
@spice
def test_a_buffered_strongarm_resets_its_outputs_to_ground():
    """The inverters turn the latch's reset to vdd into outputs at 0 V; the
    bench reads that as reset, not as never reaching vdd."""
    measured = _measured(BUFFERED)
    assert measured["wrong_decisions"] == 0 and 0 < measured["reset_s"] < SPEC.half_period


@pytest.mark.spice
@spice
def test_swapped_inputs_decide_every_time_the_wrong_way():
    assert _measured(FULL["nmos"], swap_inputs=True)["wrong_decisions"] == DECISIONS


@pytest.mark.spice
@spice
def test_the_two_switch_reset_remembers_the_last_decision():
    """Its input pair's drains keep the previous decision's charge: at 1 mV the
    two decisions after one the same way go wrong, the two after one the
    other way are right."""
    assert _measured(TWO_SWITCH)["wrong_decisions"] == 2


@pytest.mark.spice
@spice
def test_the_offset_is_measured_when_the_spec_bounds_it():
    """Sized to a 10 mV bound, the full StrongARM's offset spreads about as
    predicted over the bench's mismatch draws: the spread of 32 draws is
    itself uncertain by about 13 %, and the model reads the latch's share
    roughly."""
    spec = replace(SPEC, offset_max_v=10e-3)
    circuit = _circuit(*FULL["nmos"])
    result = size_comparator(circuit, _tech(), spec)
    measured = simulate_comparator(to_flat_spice(circuit), result, _tech(), spec)
    assert measured["notes"] == [] and measured["wrong_decisions"] == 0
    assert measured["offset_sigma_v"] == pytest.approx(result.metrics["offset_sigma_v"],
                                                       rel=0.3)


@pytest.mark.spice
@spice
def test_the_injected_noise_leaves_kt_over_c_on_a_capacitor():
    """The bench's noise sources, checked on a circuit with a known answer:
    a resistor's noise across a capacitor settles at a variance of kT/C."""
    ohms, farads, copies = 100e3, 10e-15, 64            # RC = 1 ns
    times = np.arange(0.0, 10e-9, 20e-12)
    rng = np.random.default_rng(0)
    lines = ""
    for k in range(copies):
        current = white_noise_current(
            times, np.full(len(times), channel_noise_density(0.0, 1 / ohms)), rng)
        lines += (f"R{k} n{k} 0 {ohms}\nC{k} n{k} 0 {farads}\n"
                  + noise_source(f"I{k}", "0", f"n{k}", times, current))
    probes = " ".join(f"v(n{k})" for k in range(copies))
    table = verify.run(f"* kT/C\n{lines}.control\ntran 20p 10n 0 20p\n"
                       f"wrdata __OUT__ {probes}\n.endc\n.end\n")
    # Every copy's level over the last five time constants.
    settled = table[table[:, 0] > 5e-9][:, 1::2]
    expected = np.sqrt(THERMAL_ENERGY_J / farads)       # 644 µV
    assert round(expected * 1e6) == 644
    assert np.std(settled) == pytest.approx(expected, rel=0.1)


@pytest.mark.spice
@spice
def test_docs_comparator_sizing_noise_example():
    """``docs/theory/comparator_sizing.rst``: the worked example's noise,
    334 µV predicted, measures about 326 µV when the spec bounds it, and its
    delay, 1.60 ns predicted, 1.57 ns."""
    spec = replace(SPEC, noise_max_v=1e-3)
    circuit = _circuit(*FULL["nmos"])
    result = size_comparator(circuit, _tech(), spec)
    assert round(result.metrics["noise_sigma_v"] * 1e6) == 334
    measured = simulate_comparator(to_flat_spice(circuit), result, _tech(), spec)
    assert measured["notes"] == [] and measured["wrong_decisions"] == 0
    assert measured["noise_sigma_v"] == pytest.approx(326e-6, rel=0.05)
    assert round(326 / 334, 2) == 0.98
    assert measured["delay_s"] == pytest.approx(1.57e-9, rel=0.02)
    # Without the bound the noise is not measured.
    assert _measured(FULL["nmos"])["noise_sigma_v"] is None


@pytest.mark.spice
@spice
def test_the_common_mode_range_is_measured_when_the_spec_bounds_it():
    """A buffered NMOS-input StrongARM works up to vdd.  Towards ground it
    stops above the level the headroom stack allows: it gets too slow before
    the tail switch runs out of headroom."""
    spec = replace(SPEC, input_cm_min_v=1.5)
    circuit = _circuit(*BUFFERED)
    result = size_comparator(circuit, _tech(), spec)
    measured = simulate_comparator(to_flat_spice(circuit), result, _tech(), spec)
    assert measured["notes"] == [] and measured["input_cm_max_v"] == SPEC.vdd
    assert result.metrics["input_cm_min_v"] < measured["input_cm_min_v"] < SPEC.vcm


@pytest.mark.spice
@spice
def test_no_common_mode_range_for_a_comparator_too_slow_at_vcm():
    """Sized for 2 ns and held to 1 ns, the unbuffered full StrongARM misses
    the delay at vcm with 20 fF on its outputs, so it has no range to report."""
    circuit = _circuit(*FULL["nmos"])
    spec = replace(SPEC, input_cm_min_v=1.5, delay_max_s=1e-9)
    measured = simulate_comparator(to_flat_spice(circuit),
                                   size_comparator(circuit, _tech(), SPEC), _tech(), spec)
    assert measured["delay_s"] > spec.delay_max_s
    assert measured["input_cm_min_v"] is None and measured["notes"] == [
        "Input common-mode range not measured: the comparator does not decide right "
        "and in time at vcm"]


SKY130 = load_tech("sky130")
SKY130_SPEC = load_comparator_spec("examples/comparator_specs/spec_sky130.yaml")


@pytest.mark.spice
@spice
@pytest.mark.parametrize("dtype, w_um, l_um", [("nmos", 2.0, 0.5), ("pmos", 2.0, 0.5)])
def test_sky130_mismatch_coefficients_match_the_library(dtype, w_um, l_um):
    """docs/theory/comparator_sizing.rst, "On sky130": with the library's
    mismatch on, 300 diode-connected devices at one size spread their Vgs as
    the tech's ``a_vt`` says, within 15 % (the spread of 300 draws is about
    4 %, and the coefficient is a mean over five sizes)."""
    count, current = 100, 2e-6 * w_um / l_um * (1.0 if dtype == "nmos" else 0.4)
    gates = []
    for seed in (1, 2, 3):
        lines = [netlist._emit_model(SKY130, mismatch_seed=seed), f"Vdd vdd 0 {SKY130_SPEC.vdd}"]
        for k in range(count):
            if dtype == "nmos":
                lines += [f"I{k} vdd g{k} {current}",
                          f"X{k} g{k} g{k} 0 0 {SKY130.device_map['nmos']} w={w_um} l={l_um}"]
            else:
                lines += [f"I{k} g{k} 0 {current}",
                          f"X{k} g{k} g{k} vdd vdd {SKY130.device_map['pmos']} w={w_um} l={l_um}"]
        lines += [".control", "op",
                  "wrdata __OUT__ " + " ".join(f"v(g{k})" for k in range(count)), ".endc", ".end"]
        table = run("\n".join(["* sky130 mismatch"] + lines) + "\n")
        gates.extend(table[0, 1::2])
    pair_sigma = np.sqrt(2.0) * np.std(gates, ddof=1)
    params = SKY130.nmos if dtype == "nmos" else SKY130.pmos
    assert params.mismatch.a_vt == {"nmos": 7.3e-3, "pmos": 10.2e-3}[dtype]
    assert pair_sigma == pytest.approx(params.mismatch.sigma_delta_vth(w_um, l_um), rel=0.15)


@pytest.mark.spice
@pytest.mark.slow
@spice
def test_docs_comparator_sizing_sky130_example():
    """docs/theory/comparator_sizing.rst, "On sky130": the NMOS-input
    buffered StrongARM with the two-switch reset on the sky130 benchmark."""
    circuit = _circuit(*BUFFERED)
    result = size_comparator(circuit, SKY130, SKY130_SPEC)
    measured = simulate_comparator(to_flat_spice(circuit, name="circuit_0001"), result,
                                   SKY130, SKY130_SPEC)
    p = result.metrics
    assert (round(p["delay_s"] * 1e12), round(p["energy_j"] * 1e15, 1),
            round(p["offset_sigma_v"] * 1e3, 2)) == (218, 25.2, 8.40)
    assert (round(measured["delay_s"] * 1e12), round(measured["energy_j"] * 1e15, 1),
            round(measured["offset_sigma_v"] * 1e3, 2)) == (294, 46.1, 8.79)
    assert all(m >= 0 for m in normalized_margins(measured, SKY130_SPEC, COMPARATOR_METRICS).values())

