"""The sample-and-hold's ngspice bench (issue #511):
:func:`~circuitgenome.sizer.sample_hold.verify.simulate_sample_hold`, the
reader behind its waveform metrics, and a circuit of ideal parts whose
figures are known."""
from __future__ import annotations

import math

import numpy as np
import pytest

from circuitgenome.sizer import load_tech, simulate_sample_hold, size_sample_hold
from circuitgenome.sizer.models import SizingResult
from circuitgenome.sizer.sample_hold import SAMPLE_HOLD_METRICS
from circuitgenome.sizer.sample_hold import verify
from circuitgenome.sizer.sample_hold.verify import cycle_levels, read_cycles
from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.synthesizer import to_flat_spice
from tests.test_sample_hold_sizer import FOLDED, MIRROR, SPEC, TECH, _circuit
from tests.test_sample_hold_synthesizer import GATE, NMOS, PMOS

KEYS = [m.key for m in SAMPLE_HOLD_METRICS]
PERIOD = SPEC.t_track + SPEC.t_hold
#: The ideal circuit's switch resistance and hold capacitor: a 10 ns time
#: constant.
R_SWITCH, C_HOLD = 10e3, 1e-12
#: A switch that is a plain resistor while the clock is high, a capacitor,
#: and a follower that copies the held voltage exactly.
IDEAL = f""".subckt ideal_sample_hold ibias clk clkb in out vdd! gnd!
rbias ibias gnd! 1k
bswitch in hold i = v(in, hold) / {R_SWITCH} * (v(clk) > {SPEC.vdd / 2} ? 1 : 0)
chold hold gnd! {C_HOLD}
efollower out gnd! hold gnd! 1
.ends
"""
UNSIZED = SizingResult({}, {}, {}, {}, {}, "HAND")

spice = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")


# --- the run's layout --------------------------------------------------------

def test_the_input_crosses_its_whole_range_once_each_way():
    levels = cycle_levels(SPEC)
    assert levels == [SPEC.vin_mid, SPEC.vin_min, SPEC.vin_max, SPEC.vin_min, SPEC.vin_mid]
    steps = np.diff(levels)
    assert sorted(steps[np.abs(steps) > 0.5]) == pytest.approx([-0.7, 0.7])


def test_the_clock_tracks_first_and_the_input_moves_while_the_switch_is_open():
    clk, clkb, signal = (np.array([float(x) for x in text.split()]).reshape(-1, 2)
                         for text in verify._waveforms(SPEC))
    assert (clk[0, 1], clkb[0, 1]) == (SPEC.vdd, 0.0)
    assert np.allclose(clk[:, 1] + clkb[:, 1], SPEC.vdd)
    # every change of the input falls inside a hold phase
    for moves in signal[1::2, 0]:
        assert SPEC.t_track < moves % PERIOD < PERIOD
    assert list(signal[::2, 1]) == cycle_levels(SPEC)


# --- the reader, on a recorded waveform --------------------------------------

def _recorded(time_constant: float = 20e-9, jump: float = 0.0, offset: float = 0.0):
    """An output over the run: an exponential approach to each level while
    tracking, then a jump as the switch opens.

    :param time_constant: the approach's time constant in s.
    :param jump: what is added to the output when the switch opens, in V.
    :param offset: how far the output rests from the input, in V.
    :returns: ``(times in s, output in V)``.
    """
    levels = cycle_levels(SPEC)
    time = np.linspace(0.0, len(levels) * PERIOD, 100001)
    output, held = np.empty_like(time), levels[0] + offset
    for k, level in enumerate(levels):
        cycle = (time >= k * PERIOD) & (time <= (k + 1) * PERIOD)
        since = time[cycle] - k * PERIOD
        tracking = level + offset + (held - level - offset) * np.exp(-since / time_constant)
        end = level + offset + (held - level - offset) * math.exp(-SPEC.t_track / time_constant)
        output[cycle] = np.where(since <= SPEC.t_track, tracking, end + jump)
        held = end + jump
    return time, output


def test_an_exponential_approach_is_read_at_its_own_settling_time():
    """0.7 V to within 1 mV takes ln(700) time constants."""
    read = read_cycles(*_recorded(time_constant=20e-9), SPEC)
    assert read["acquisition_time_s"] == pytest.approx(20e-9 * math.log(700.0), rel=0.01)
    assert read["pedestal_v"] == pytest.approx(0.0, abs=1e-6)
    assert read["tracking_error_v"] == pytest.approx(0.0, abs=1e-6)


def test_the_jump_at_the_switchs_opening_is_the_pedestal_whichever_way_it_goes():
    for jump in (3e-3, -3e-3):
        read = read_cycles(*_recorded(jump=jump), SPEC)
        assert read["pedestal_v"] == pytest.approx(3e-3, rel=1e-3)
        assert read["tracking_error_v"] == pytest.approx(0.0, abs=1e-6)


def test_a_steady_offset_is_the_tracking_error_and_not_a_pedestal():
    read = read_cycles(*_recorded(offset=-4e-3), SPEC)
    assert read["tracking_error_v"] == pytest.approx(4e-3, rel=1e-3)
    assert read["pedestal_v"] == pytest.approx(0.0, abs=1e-6)


def test_an_output_still_moving_as_the_track_phase_ends_has_no_acquisition_time():
    """With a time constant a third of the track phase, the output comes
    within 1 mV of where it ends only in the phase's last moments."""
    read = read_cycles(*_recorded(time_constant=SPEC.t_track / 3), SPEC)
    assert read["acquisition_time_s"] is None


# --- a failed run ------------------------------------------------------------

def test_a_run_that_fails_leaves_every_metric_unmeasured_and_says_so(monkeypatch):
    monkeypatch.setattr(verify, "run", lambda deck: None)
    measured = simulate_sample_hold(IDEAL, UNSIZED, TECH, SPEC)
    assert [measured[key] for key in KEYS] == [None] * len(KEYS)
    assert measured["notes"] == [f"{m.label} not measured" for m in SAMPLE_HOLD_METRICS]


# --- in ngspice --------------------------------------------------------------

@pytest.mark.spice
@spice
def test_a_circuit_of_ideal_parts_measures_its_time_constant_and_no_pedestal():
    """The bench's self-test: a 10 kΩ switch on 1 pF settles 0.7 V to 1 mV
    in ln(700) × 10 ns = 65.5 ns, and nothing else is the bench's doing."""
    measured = simulate_sample_hold(IDEAL, UNSIZED, TECH, SPEC)
    assert measured["notes"] == []
    assert measured["acquisition_time_s"] == pytest.approx(
        R_SWITCH * C_HOLD * math.log(700.0), rel=0.03)
    assert measured["pedestal_v"] == pytest.approx(0.0, abs=2e-5)
    assert measured["tracking_error_v"] == pytest.approx(0.0, abs=1e-6)
    assert measured["power_w"] == pytest.approx(0.0, abs=1e-9)


@pytest.mark.spice
@spice
def test_a_sized_circuit_completes_the_bench_at_every_corner():
    corners = load_tech("gf180mcu").spice_lib.corners
    assert len(corners) == 5
    for switch, load in ((NMOS, FOLDED), (PMOS, FOLDED), (GATE, MIRROR)):
        circuit = _circuit(switch, load)
        result, netlist = size_sample_hold(circuit, TECH, SPEC), to_flat_spice(circuit)
        for corner in corners:
            measured = simulate_sample_hold(netlist, result, TECH, SPEC, corner)
            assert measured["notes"] == [], (switch, load, corner)
            assert measured["acquisition_time_s"] < SPEC.t_track / 2
            assert measured["power_w"] == pytest.approx(result.metrics["power_w"], rel=0.25)
