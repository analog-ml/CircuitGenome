"""The VCO's SPICE bench (``sizer/vco/verify.py``, issue #421).

``simulate_vco`` runs a kicked transient at each end of the control range,
reads the frequency and, at ``vctrl_max``, the power, and lists the control
voltages at which the ring does not oscillate rail to rail.
"""
from __future__ import annotations

from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.sizer.vco import VCO_METRICS, size_vco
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
