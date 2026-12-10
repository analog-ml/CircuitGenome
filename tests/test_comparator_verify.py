"""The comparator's SPICE bench (``sizer/comparator/verify.py``, issue #416).

``simulate_comparator`` clocks a sized StrongARM through the input signs
``+ + − −`` (after a discarded first decision) and measures the decision
delay, the energy per decision, the reset time and how many decisions went
the wrong way.
"""
from __future__ import annotations

from functools import cache

import numpy as np
import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.comparator import COMPARATOR_METRICS, size_comparator
from circuitgenome.sizer.comparator import verify
from circuitgenome.sizer.comparator.verify import DECISIONS, _reset_time, simulate_comparator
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
