"""Tests for the time-domain stimuli and waveform readers
(``sizer/spice/waveform.py``, issue #413), on synthetic waveforms and one
ngspice run of the pulse source."""
import numpy as np
import pytest

from circuitgenome.sizer.spice.ngspice import ngspice_available, run
from circuitgenome.sizer.spice.waveform import (
    crossings,
    pulse_source,
    settled_at,
    window_average,
)


def test_pulse_source_has_a_50_percent_duty_cycle():
    line = pulse_source("Vclk", "clk", 0, 3.3, period=10e-9, rise=100e-12, delay=1e-9)
    assert line == "Vclk clk 0 PULSE(0 3.3 1e-09 1e-10 1e-10 4.9e-09 1e-08)"


def test_pulse_source_refuses_edges_longer_than_half_a_period():
    with pytest.raises(ValueError, match="does not fit"):
        pulse_source("Vclk", "clk", 0, 1, period=1e-9, rise=0.6e-9)


def test_crossings_interpolate_between_samples():
    t = np.array([0.0, 1.0, 2.0, 3.0])
    v = np.array([0.0, 2.0, 2.0, 0.0])
    assert crossings(t, v, 0.5).tolist() == [0.25, 2.75]
    assert crossings(t, v, 0.5, "rising").tolist() == [0.25]
    assert crossings(t, v, 0.5, "falling").tolist() == [2.75]


def test_crossings_of_a_sine_find_every_period():
    t = np.linspace(0, 3, 3001)
    v = np.sin(2 * np.pi * t)
    assert np.allclose(np.diff(crossings(t, v, 0.0, "rising")), 1.0, atol=1e-6)


def test_no_crossing_is_empty():
    assert crossings([0, 1, 2], [0, 0.4, 0.2], 0.5).size == 0


def test_a_touch_counts_as_a_crossing_both_ways():
    assert crossings([0, 1, 2], [0, 1, 0], 1.0).tolist() == [1.0, 1.0]


def test_crossings_refuse_an_unknown_direction():
    with pytest.raises(ValueError, match="direction must be one of"):
        crossings([0, 1], [0, 1], 0.5, "up")


def test_window_average_of_a_ramp_cut_between_samples():
    """The average of y = t over [0.5, 2.5] is 1.5, the samples being at
    whole seconds."""
    t = np.arange(4.0)
    assert window_average(t, t, 0.5, 2.5) == pytest.approx(1.5)


def test_window_average_of_a_square_wave_is_its_duty_cycle():
    t = np.linspace(0, 4, 4001)
    y = (np.floor(2 * t) % 2 == 0).astype(float)
    assert window_average(t, y, 0, 4) == pytest.approx(0.5, abs=1e-3)


def test_window_average_refuses_a_window_outside_the_waveform():
    with pytest.raises(ValueError, match="empty or outside"):
        window_average([0, 1], [0, 1], 0.5, 1.5)
    with pytest.raises(ValueError, match="empty or outside"):
        window_average([0, 1], [0, 1], 0.5, 0.5)


def test_an_exponential_settles_where_its_formula_says():
    """1 V approaching 0 with a 10 ns time constant is within 1 mV after
    ln(1000) time constants; the reader interpolates between samples."""
    t = np.linspace(0.0, 200e-9, 401)
    v = np.exp(-t / 10e-9)
    assert settled_at(t, v, 0.0, 1e-3) == pytest.approx(10e-9 * np.log(1000.0), rel=2e-3)


def test_only_the_last_entry_into_the_band_counts():
    """A waveform that rings back out of the band has not settled yet."""
    t = np.arange(8.0)
    v = np.array([1.0, 0.05, 0.3, 0.05, -0.2, 0.05, 0.0, 0.0])
    assert settled_at(t, v, 0.0, 0.1) == pytest.approx(4.0 + (0.2 - 0.1) / (0.2 - 0.05))


def test_a_waveform_inside_from_the_start_settles_at_its_first_sample():
    assert settled_at(np.array([3.0, 4.0, 5.0]), np.array([0.01, -0.02, 0.0]), 0.0, 0.1) == 3.0


def test_a_waveform_that_ends_outside_has_not_settled():
    assert settled_at(np.arange(4.0), np.array([1.0, 0.0, 0.0, 0.5]), 0.0, 0.1) is None


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_ngspice_draws_the_pulse_with_its_edges_where_expected():
    """The midpoint crossings land at delay + rise/2 and half a period later."""
    period, rise, delay = 10e-9, 100e-12, 1e-9
    deck = ("* pulse\n" + pulse_source("Vclk", "clk", 0, 3.3, period, rise, delay)
            + "\nR1 clk 0 1k\n.control\ntran 10p 25n\nwrdata __OUT__ v(clk)\n.endc\n.end\n")
    table = run(deck)
    t, v = table[:, 0], table[:, 1]
    expected_up = [delay + rise / 2 + k * period for k in range(3)]
    expected_down = [u + period / 2 for u in expected_up[:2]]
    assert crossings(t, v, 1.65, "rising") == pytest.approx(expected_up, abs=1e-12)
    assert crossings(t, v, 1.65, "falling") == pytest.approx(expected_down, abs=1e-12)
