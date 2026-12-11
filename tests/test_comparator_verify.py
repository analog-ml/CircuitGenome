"""The comparator's SPICE bench (``sizer/comparator/verify.py``, issues #416
and #424).

``simulate_comparator`` clocks a sized StrongARM through the input signs
``+ + − −`` (after a discarded first decision) and measures the decision
delay, the energy per decision, the reset time and how many decisions went
the wrong way.  When the spec bounds the offset, it also measures the offset's
spread over mismatch draws, by a bisection on each draw's input.
"""
from __future__ import annotations

from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.comparator import COMPARATOR_METRICS, size_comparator
from circuitgenome.sizer.comparator import verify
from circuitgenome.sizer.comparator.verify import (
    DECISIONS,
    OFFSET_BRACKET_V,
    OFFSET_DRAWS,
    OFFSET_SEED,
    OFFSET_STEPS,
    _decides_high,
    _offset_sigma,
    _reset_time,
    simulate_comparator,
)
from circuitgenome.sizer.spice.netlist import inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.synthesizer import to_flat_spice
from tests.test_comparator_sizer import SPEC, _circuit

FULL = {"nmos": ("strongarm_comparator", "differential_pair_nmos",
                 "reset_outputs_and_internal_pmos"),
        "pmos": ("strongarm_comparator", "differential_pair_pmos",
                 "reset_outputs_and_internal_nmos")}
BUFFERED = ("strongarm_comparator_buffered", "differential_pair_nmos", "reset_outputs_pmos")
#: The NMOS-input StrongARM whose reset leaves the input pair's drains alone.
TWO_SWITCH = ("strongarm_comparator", "differential_pair_nmos", "reset_outputs_pmos")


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


# --- the offset's bisection ------------------------------------------------------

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
                            np.array([0.0, 0.01, -0.02]), None)
    assert decided.tolist() == [True, False, True]
    deck = decks[0]
    assert f".param sw_stat_mismatch=1\n.option seed={OFFSET_SEED}\n" in deck
    assert "Vinp1 inp1 0 dc 1.655\nVinn1 inn1 0 dc 1.645\n" in deck
    assert "Vinp2 inp2 0 dc 1.64\nVinn2 inn2 0 dc 1.66\n" in deck
    assert deck.count("\nXdut") == 3 and "Cp2 outp2 0 2e-14\nCn2 outn2 0 2e-14\n" in deck
    assert f"Xdut2 {' '.join({'vdd!': 'vdd', 'gnd!': '0', 'clk': 'clk'}.get(p, p + '2') for p in ports)}" in deck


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
    half = SPEC.half_period
    assert 0 < measured["delay_s"] < half and 0 < measured["reset_s"] < half
    assert measured["energy_j"] > SPEC.cl * SPEC.vdd ** 2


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
