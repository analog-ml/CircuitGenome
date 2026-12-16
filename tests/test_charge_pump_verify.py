"""The charge pump's ngspice bench (issue #506):
:func:`~circuitgenome.sizer.charge_pump.verify.simulate_charge_pump`, the
readers behind its two pulse metrics, and a pump of ideal parts that must
measure no error at all."""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from circuitgenome.sizer import load_tech, simulate_charge_pump, size_charge_pump
from circuitgenome.sizer.charge_pump import CHARGE_PUMP_METRICS
from circuitgenome.sizer.charge_pump import verify
from circuitgenome.sizer.charge_pump.verify import (
    EDGE_FRACTION,
    PULSES,
    SETTLE_PULSES,
    charge_metrics,
    pulse_times,
    read_charges,
)
from circuitgenome.sizer.models import SizingResult
from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.synthesizer import to_flat_spice
from tests.test_charge_pump_sizer import SPEC, TECH
from tests.test_charge_pump_synthesizer import _pumps

KEYS = [m.key for m in CHARGE_PUMP_METRICS]
T_PULSE = SPEC.t_pulse
#: A pump of ideal parts: each branch a current source that follows its logic
#: input in a straight line, from nothing to the pump current.
IDEAL = f""".subckt ideal_pump ibias upb dn out vdd! gnd!
rbias ibias gnd! 1k
bup vdd! out i = {SPEC.icp} * (1 - v(upb) / {SPEC.vdd})
bdn out gnd! i = {SPEC.icp} * v(dn) / {SPEC.vdd}
.ends
"""
UNSIZED = SizingResult({}, {}, {}, {}, {}, "HAND")

spice = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")


# --- the run in time's layout ------------------------------------------------

def test_the_three_pulses_are_spaced_a_settling_time_apart():
    starts, end = pulse_times(T_PULSE)
    window = (1 + SETTLE_PULSES) * T_PULSE
    assert len(starts) == len(PULSES) == 3
    assert starts == pytest.approx([T_PULSE, T_PULSE + window, T_PULSE + 2 * window])
    assert end == pytest.approx(starts[-1] + window)


def test_a_logic_input_pulses_only_where_it_is_active():
    """UP pulses first and third, each one pulse long between the middles of
    its edges, and is back at rest in between."""
    points = [float(x) for x in verify._logic(T_PULSE, 3.3, 0.0, [True, False, True]).split()]
    times, levels = points[0::2], points[1::2]
    starts, _ = pulse_times(T_PULSE)
    edge = EDGE_FRACTION * T_PULSE
    assert levels == [3.3, 3.3, 0.0, 0.0, 3.3, 3.3, 0.0, 0.0, 3.3]
    assert times[1:5] == pytest.approx([starts[0], starts[0] + edge, starts[0] + T_PULSE,
                                        starts[0] + T_PULSE + edge])
    assert times[5] == pytest.approx(starts[2])
    assert (times[3] + times[4]) / 2 - (times[1] + times[2]) / 2 == pytest.approx(T_PULSE)


# --- the readers, on a recorded waveform -------------------------------------

def _recorded(up_tail_c: float = 0.0):
    """An output current over the run in time: 50 µA while UP pulses, −48 µA
    while DOWN does, 2 µA while both do, and a slow tail after the UP pulse.

    :param up_tail_c: the charge in C that trickles out after the UP pulse.
    :returns: ``(times in s, current in A)``.
    """
    starts, end = pulse_times(T_PULSE)
    t = np.linspace(0.0, end, 60001)
    current = np.zeros_like(t)
    for start, level in zip(starts, (50e-6, -48e-6, 2e-6)):
        current[(t >= start) & (t < start + T_PULSE)] = level
    tail = (t >= starts[0] + T_PULSE) & (t < starts[0] + 6 * T_PULSE)
    current[tail] += up_tail_c / (5 * T_PULSE)
    return t, current


def test_each_pulses_charge_is_its_current_added_up_to_the_next_pulse():
    charges = read_charges(*_recorded(), T_PULSE)
    assert charges == pytest.approx([500e-15, -480e-15, 20e-15], rel=2e-3)


def test_charge_that_trickles_out_after_a_pulse_counts_with_it():
    charges = read_charges(*_recorded(up_tail_c=60e-15), T_PULSE)
    assert charges == pytest.approx([560e-15, -480e-15, 20e-15], rel=2e-3)


def test_the_pulse_metrics_are_the_worse_branch_and_the_net_of_both():
    metrics = charge_metrics([560e-15, -480e-15, -20e-15], SPEC)
    assert metrics["pulse_charge_error"] == pytest.approx(0.12)     # 560 against 500
    assert metrics["net_charge_c"] == pytest.approx(20e-15)
    assert charge_metrics([500e-15, -430e-15, 0.0], SPEC)["pulse_charge_error"] == \
        pytest.approx(0.14)                                         # 430 against 500


# --- a failed run ------------------------------------------------------------

def test_a_run_that_fails_leaves_its_metrics_unmeasured_and_says_so(monkeypatch):
    monkeypatch.setattr(verify, "run", lambda deck: None)
    measured = simulate_charge_pump(IDEAL, UNSIZED, TECH, SPEC)
    assert [measured[key] for key in KEYS] == [None] * len(KEYS)
    assert measured["notes"] == [f"{m.label} not measured" for m in CHARGE_PUMP_METRICS]


# --- in ngspice --------------------------------------------------------------

@pytest.mark.spice
@spice
def test_a_pump_of_ideal_parts_measures_no_error():
    """The bench's self-test: nothing it reads is the bench's own doing."""
    measured = simulate_charge_pump(IDEAL, UNSIZED, TECH, SPEC)
    assert measured["notes"] == []
    assert measured["current_error"] == pytest.approx(0.0, abs=1e-6)
    assert measured["current_mismatch"] == pytest.approx(0.0, abs=1e-6)
    assert measured["pulse_charge_error"] == pytest.approx(0.0, abs=1e-4)
    assert measured["net_charge_c"] == pytest.approx(0.0, abs=1e-19)
    assert measured["power_w"] == pytest.approx(0.0, abs=1e-12)


@pytest.mark.spice
@spice
def test_every_sized_pump_completes_the_bench_at_every_corner():
    corners = load_tech("gf180mcu").spice_lib.corners
    assert len(corners) == 5
    for circuit in _pumps():
        result, netlist = size_charge_pump(circuit, TECH, SPEC), to_flat_spice(circuit)
        for corner in corners:
            measured = simulate_charge_pump(netlist, result, TECH, SPEC, corner)
            assert measured["notes"] == [], (circuit.name, corner)
            assert measured["current_error"] < 0.04, (circuit.name, corner)
            assert measured["power_w"] == pytest.approx(result.metrics["power_w"], rel=0.02)


@pytest.mark.spice
@spice
def test_a_short_pulses_charge_is_far_from_the_ideal_and_a_long_ones_near():
    """What moves on the pump's inner nodes at each switching does not grow
    with the pulse, so it weighs less on a longer one."""
    circuit = _pumps()[0]
    result, netlist = size_charge_pump(circuit, TECH, SPEC), to_flat_spice(circuit)
    short = simulate_charge_pump(netlist, result, TECH, SPEC)["pulse_charge_error"]
    long = simulate_charge_pump(netlist, result, TECH,
                                replace(SPEC, t_pulse=100 * T_PULSE))["pulse_charge_error"]
    assert short > 0.3 and long < 0.03
