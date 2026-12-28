"""The active filter sizer (issue #492): the spec, the network's values, the
response reader and :func:`~circuitgenome.sizer.filter.sizer.size_filter`."""
from __future__ import annotations

import math
from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.filter import (
    FILTER_BEST_CRITERIA,
    FILTER_METRICS,
    FilterSpec,
    load_filter_spec,
    size_filter,
)
from circuitgenome.sizer.filter.network import (
    MFB,
    SALLEN_KEY,
    ideal_attenuation_db,
    ideal_cutoff_hz,
    ideal_peaking_db,
    is_highpass,
    network_values,
    shape_of,
)
from circuitgenome.sizer.filter.response import read_response, sweep_frequencies
from circuitgenome.sizer.devices.gmid_lut import GmIdLut
from circuitgenome.sizer.devices.gmid_model import GmIdModel
from circuitgenome.sizer.filter.sizer import (
    BIAS_STEP,
    CAP_FLOOR_F,
    OPAMP_GAIN_MARGIN_DB,
    R_GRID_OHM,
    _at_bias,
    opamp_spec,
    resistances,
    response_aims,
)
from circuitgenome.sizer.opamp.embedded import recognize_embedded_opamp, size_embedded_opamp
from circuitgenome.sizer.opamp.gmid.intent import intent_for_tech
from circuitgenome.sizer.models import UnsupportedTechError, worst_margin
from circuitgenome.sizer.network.frequency_response import driven_response
from circuitgenome.sizer.network.nodal import Network
from circuitgenome.synthesizer import synthesize

BUTTERWORTH = 1 / math.sqrt(2)

#: A 100 kHz Butterworth filter with every metric bounded.
SPEC = FilterSpec(vdd=3.3, f_cutoff_hz=100e3, ibias=20e-6, cl=5e-12,
                  f_cutoff_error_max=0.05, gain_error_max_db=0.5, peaking_max_db=1.0,
                  stopband_atten_min_db=35.0, power_max_w=2e-3)

#: The same filter as a high-pass (#546): it passes what is above 100 kHz, its
#: gain is read at 1 MHz and its stopband at 10 kHz.
HP_SPEC = replace(SPEC, response="highpass")

#: An op-amp with a mirror load, and its two-stage form.
MIRROR = {"input_pair": "differential_pair_nmos", "load": "active_load_pmos",
          "tail_current": "current_mirror_tail_nmos"}
TWO_STAGE_MIRROR = {**MIRROR, "compensation": "miller_cap",
                    "second_stage": "common_source_pmos"}

#: The follower a buffered two-stage template's circuit is taken with.
FOLLOWER = "common_drain_pmos"


@cache
def _tech():
    return load_tech("gf180mcu")


@cache
def _circuit(template: str, two_stage: bool = False):
    """The mirror-loaded circuit of a filter template.

    :param template: the template's name.
    :param two_stage: take the two-stage variants, with :data:`FOLLOWER` when
        the template is a buffered one.
    :returns: the circuit.
    """
    variants = dict(TWO_STAGE_MIRROR if two_stage else MIRROR)
    if template.endswith("_buffered"):
        variants["output_stage"] = FOLLOWER
    return next(c for c in synthesize({"topology": template}, circuit_type="filter")
                if all(c.variant_map[s].name == v for s, v in variants.items()))


def _ideal_response(shape: str, spec: FilterSpec, r_ohm: float):
    """The response of a network around an op-amp of ten million gain.

    :param shape: ``SALLEN_KEY`` or ``MFB``.
    :param spec: the filter spec; a high-pass one builds the high-pass network.
    :param r_ohm: the network's resistance.
    :returns: ``(frequencies in Hz, gain in dB)``.
    """
    r, c = ({k.split("_")[0]: v for k, v in values.items()}
            for values in network_values(shape, spec, r_ohm))
    net, gain = Network(), 1e7
    mid, amp_in, out = net.node(), net.node(), net.node()
    net.conductance(out, None, 1.0)
    if shape == SALLEN_KEY:
        net.vccs(out, amp_in, -gain)          # a follower: out = amp_in
        net.vccs(out, out, gain)
    else:
        net.vccs(out, amp_in, gain)           # inverting: amp_in held at ground
    if spec.highpass and shape == SALLEN_KEY:
        net.cap("in", mid, c["c1"])
        net.cap(mid, amp_in, c["c2"])
        net.conductance(mid, out, 1 / r["r1"])
        net.conductance(amp_in, None, 1 / r["r2"])
    elif spec.highpass:
        net.cap("in", mid, c["c1"])
        net.cap(mid, out, c["c2"])
        net.cap(mid, amp_in, c["c3"])
        net.conductance(mid, None, 1 / r["r1"])
        net.conductance(amp_in, out, 1 / r["r2"])
    elif shape == SALLEN_KEY:
        net.conductance("in", mid, 1 / r["r1"])
        net.conductance(mid, amp_in, 1 / r["r2"])
        net.cap(mid, out, c["c1"])
        net.cap(amp_in, None, c["c2"])
    else:
        net.conductance("in", mid, 1 / r["r1"])
        net.conductance(mid, out, 1 / r["r2"])
        net.conductance(mid, amp_in, 1 / r["r3"])
        net.cap(mid, None, c["c1"])
        net.cap(amp_in, out, c["c2"])
    drive = ({"in": 1.0},)
    G, C, b = net.matrices(drive)
    freq = sweep_frequencies(spec)
    response = driven_response(G, C, b[:, 0], net.capacitive_stimulus(drive)[:, 0], out,
                               2 * math.pi * freq)
    return freq, 20 * np.log10(np.abs(response))


# --- the spec ----------------------------------------------------------------

def test_a_spec_loads_from_yaml(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("vdd: 3.3\nf_cutoff_hz: 1.0e+5\nibias: 2.0e-5\ncl: 5.0e-12\n"
                    "peaking_max_db: 1.0\n", encoding="utf-8")
    spec = load_filter_spec(path)
    assert (spec.f_cutoff_hz, spec.peaking_max_db, spec.power_max_w) == (1e5, 1.0, None)
    assert spec.q == pytest.approx(BUTTERWORTH) and spec.gain == 1.0


def test_another_types_spec_is_refused(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("vdd: 3.3\nf_cutoff_hz: 1.0e+5\nibias: 2.0e-5\ncl: 5.0e-12\n"
                    "gbw_min_hz: 1.0e+6\n", encoding="utf-8")
    with pytest.raises(ValueError, match="Not filter spec fields: gbw_min_hz"):
        load_filter_spec(path)


@pytest.mark.parametrize("field", ["f_cutoff_hz", "q", "gain"])
def test_a_spec_that_asks_for_no_filter_is_refused(field):
    with pytest.raises(ValueError, match=f"{field} > 0"):
        replace(SPEC, **{field: 0.0})
    with pytest.raises(ValueError, match="above the cutoff"):
        replace(SPEC, stopband_freq_hz=SPEC.f_cutoff_hz)


def test_a_gain_error_bound_must_be_positive():
    """The op-amp's gain is one over the gain-error bound, so a bound of zero
    is refused by name where the spec is made, not as a division by zero in
    the sizer."""
    for value in (0.0, -0.1):
        with pytest.raises(ValueError, match=f"gain_error_max_db = {value} dB must be positive"):
            replace(SPEC, gain_error_max_db=value)


def test_a_high_pass_spec_reads_its_stopband_below_and_its_passband_above():
    """A decade each way unless the spec names the frequencies; each must be
    on its own side of the cutoff, and a low-pass spec takes no passband
    frequency."""
    assert (SPEC.response, SPEC.highpass, HP_SPEC.highpass) == ("lowpass", False, True)
    assert (HP_SPEC.stopband_hz, HP_SPEC.passband_hz) == (pytest.approx(1e4), 1e6)
    moved = replace(HP_SPEC, stopband_freq_hz=3e4, passband_freq_hz=4e5)
    assert (moved.stopband_hz, moved.passband_hz) == (3e4, 4e5)
    with pytest.raises(ValueError, match="below the cutoff"):
        replace(HP_SPEC, stopband_freq_hz=1e6)
    with pytest.raises(ValueError, match="passband frequency must be above"):
        replace(HP_SPEC, passband_freq_hz=5e4)
    with pytest.raises(ValueError, match="passband_freq_hz is for a high-pass"):
        replace(SPEC, passband_freq_hz=1e6)
    with pytest.raises(ValueError, match="'lowpass' or 'highpass'"):
        replace(SPEC, response="bandpass")


def test_the_spec_rests_at_mid_supply_and_reads_the_stopband_a_decade_up():
    assert (SPEC.vcm_v, SPEC.stopband_hz, SPEC.vss) == (1.65, 1e6, 0.0)
    moved = replace(SPEC, vcm=1.2, stopband_freq_hz=3e5)
    assert (moved.vcm_v, moved.stopband_hz) == (1.2, 3e5)


def test_the_metric_table_names_spec_fields_and_the_criteria_name_metrics():
    assert [m.key for m in FILTER_METRICS] == [
        "f_cutoff_error", "gain_error_db", "peaking_db", "stopband_atten_db", "power_w"]
    assert all(m.spec_field in FilterSpec.__dataclass_fields__ for m in FILTER_METRICS)
    assert [m.key for m in FILTER_METRICS if m.is_min] == ["stopband_atten_db"]
    keys = {m.key for m in FILTER_METRICS}
    assert all(key is None or key in keys for key, _ in FILTER_BEST_CRITERIA.values())


# --- the ideal response and the network --------------------------------------

def test_the_ideal_response_is_the_textbook_one():
    """A Butterworth corner is 3 dB down at its natural frequency, without a
    bump, and 40 dB down a decade above; a sharper corner moves out and
    rises."""
    assert ideal_cutoff_hz(1e5, BUTTERWORTH) == pytest.approx(1e5)
    assert ideal_peaking_db(BUTTERWORTH) == 0.0 == ideal_peaking_db(0.5)
    assert ideal_attenuation_db(1e5, BUTTERWORTH, 1e6) == pytest.approx(40.0, abs=0.01)
    assert ideal_attenuation_db(1e5, BUTTERWORTH, 1e5) == pytest.approx(3.01, abs=0.01)
    assert ideal_cutoff_hz(1e5, 1.0) == pytest.approx(1.272e5, rel=1e-3)
    assert ideal_peaking_db(2.0) == pytest.approx(6.30, abs=0.01)


def test_the_ideal_high_pass_response_mirrors_the_low_pass_one():
    """About ``f0``: the two cutoffs multiply to ``f0²``, and what the
    low-pass does a decade above, the high-pass does a decade below."""
    assert ideal_cutoff_hz(1e5, BUTTERWORTH, highpass=True) == pytest.approx(1e5)
    assert ideal_cutoff_hz(1e5, 1.0, highpass=True) * ideal_cutoff_hz(1e5, 1.0) == \
        pytest.approx(1e10)
    assert ideal_attenuation_db(1e5, BUTTERWORTH, 1e4, highpass=True) == \
        pytest.approx(ideal_attenuation_db(1e5, BUTTERWORTH, 1e6))
    assert ideal_attenuation_db(1e5, 0.5, 1e6, highpass=True) == pytest.approx(0.086, abs=1e-3)


@pytest.mark.parametrize("base", [SPEC, HP_SPEC], ids=["lowpass", "highpass"])
@pytest.mark.parametrize("shape, q, gain", [
    (SALLEN_KEY, BUTTERWORTH, 1.0), (SALLEN_KEY, 2.0, 1.0),
    (MFB, BUTTERWORTH, 1.0), (MFB, 1.0, 4.0), (MFB, 0.5, 0.5)])
def test_the_networks_values_make_the_filter_asked_for(base, shape, q, gain):
    """Around an ideal op-amp, the network gives the spec's cutoff, corner
    and gain, at any resistance, as a low-pass and as a high-pass.  The
    cutoff is read between two sweep points, which is good to half a percent
    on the softest corner."""
    spec = replace(base, q=q, gain=gain)
    for r_ohm in (20e3, 1e6):
        read = read_response(*_ideal_response(shape, spec, r_ohm), spec)
        assert read["f_cutoff_error"] == pytest.approx(0.0, abs=5e-3)
        assert read["gain_error_db"] == pytest.approx(0.0, abs=1e-3)
        assert read["peaking_db"] == pytest.approx(0.0, abs=0.02)
        assert read["stopband_atten_db"] == pytest.approx(
            ideal_attenuation_db(spec.f_cutoff_hz, q, spec.stopband_hz, spec.highpass),
            abs=0.01)


def test_the_capacitors_scale_against_the_resistance():
    for shape in (SALLEN_KEY, MFB):
        (_, small), (_, large) = (network_values(shape, SPEC, r) for r in (1e6, 1e5))
        assert {k: large[k] / small[k] for k in small} == \
            {k: pytest.approx(10.0) for k in small}


def test_a_sallen_key_network_ignores_the_gain_and_a_multiple_feedback_one_sets_it():
    spec = replace(SPEC, gain=4.0)
    assert network_values(SALLEN_KEY, spec, 1e5)[0] == network_values(SALLEN_KEY, SPEC, 1e5)[0]
    resistors = network_values(MFB, spec, 1e5)[0]
    assert resistors["r2_filter_network"] / resistors["r1_filter_network"] == pytest.approx(4.0)


def test_a_circuits_shape_is_its_networks_category():
    assert shape_of(_circuit("sallen_key_lowpass_one_stage")) == SALLEN_KEY
    assert shape_of(_circuit("mfb_lowpass_two_stage", two_stage=True)) == MFB


def test_a_high_pass_circuit_has_its_low_pass_twins_shape():
    low, high = _circuit("mfb_lowpass_one_stage"), _circuit("mfb_highpass_one_stage")
    assert (shape_of(high), is_highpass(high), is_highpass(low)) == (MFB, True, False)
    assert shape_of(_circuit("sallen_key_highpass_two_stage", two_stage=True)) == SALLEN_KEY


def test_a_high_pass_network_has_equal_capacitors_and_spread_resistors():
    """At 100 kHz and 100 kΩ every capacitor is 15.9 pF; a Butterworth
    Sallen-Key spreads its two resistors by 2 (2·Q each way, squared), and a
    multiple-feedback one of gain 1 by 4.5."""
    resistors, capacitors = network_values(SALLEN_KEY, HP_SPEC, 100e3)
    assert [round(c * 1e12, 1) for c in capacitors.values()] == [15.9, 15.9]
    assert resistors["r2_filter_network"] / resistors["r1_filter_network"] == pytest.approx(2.0)
    resistors, capacitors = network_values(MFB, replace(HP_SPEC, gain=4.0), 100e3)
    assert [round(c * 1e12, 1) for c in capacitors.values()] == [63.7, 15.9, 15.9]
    resistors, _ = network_values(MFB, HP_SPEC, 100e3)
    assert resistors["r2_filter_network"] / resistors["r1_filter_network"] == pytest.approx(4.5)


# --- the response reader -----------------------------------------------------

def _curve(spec: FilterSpec, f0_hz: float, q: float, gain_db: float = 0.0):
    """An ideal response at another natural frequency, corner or level.

    :returns: ``(frequencies in Hz, gain in dB)`` on the spec's sweep, as
        the spec's response: a low-pass or a high-pass.
    """
    freq = sweep_frequencies(spec)
    return freq, gain_db - np.array([ideal_attenuation_db(f0_hz, q, f, spec.highpass)
                                     for f in freq])


def test_the_sweep_runs_from_two_decades_below_the_cutoff_to_four_above():
    freq = sweep_frequencies(SPEC)
    assert (freq[0], freq[-1], len(freq)) == (pytest.approx(1e3), pytest.approx(1e9), 301)
    assert sweep_frequencies(replace(SPEC, stopband_freq_hz=1e9))[-1] == pytest.approx(1e10)


def test_the_reader_finds_no_error_on_the_ideal_response():
    """To the sweep's resolution: half a percent on the cutoff."""
    read = read_response(*_curve(SPEC, SPEC.f_cutoff_hz, SPEC.q), SPEC)
    assert read == {"f_cutoff_error": pytest.approx(0.0, abs=5e-3),
                    "gain_error_db": pytest.approx(0.0, abs=1e-3),
                    "peaking_db": pytest.approx(0.0, abs=1e-3),
                    "stopband_atten_db": pytest.approx(40.0, abs=0.01)}


def test_the_reader_measures_a_moved_cutoff_a_lost_gain_and_a_bump():
    assert read_response(*_curve(SPEC, 1.1e5, SPEC.q), SPEC)["f_cutoff_error"] == \
        pytest.approx(0.10, abs=5e-3)
    assert read_response(*_curve(SPEC, 1e5, SPEC.q, -0.7), SPEC)["gain_error_db"] == \
        pytest.approx(0.7, abs=1e-3)
    # A sharp bump's top can fall between two sweep points.
    assert read_response(*_curve(SPEC, 1e5, 2.0), SPEC)["peaking_db"] == \
        pytest.approx(ideal_peaking_db(2.0), abs=0.05)


def test_a_bump_the_spec_asks_for_is_not_peaking():
    sharp = replace(SPEC, q=2.0)
    read = read_response(*_curve(sharp, 1e5, 2.0), sharp)
    assert read["peaking_db"] == pytest.approx(0.0, abs=0.02)
    assert read["f_cutoff_error"] == pytest.approx(0.0, abs=5e-3)


def test_a_high_pass_sweep_reaches_below_its_stopband_and_above_its_passband():
    freq = sweep_frequencies(HP_SPEC)
    assert (freq[0], freq[-1]) == (pytest.approx(1e3), pytest.approx(1e9))
    wide = sweep_frequencies(replace(HP_SPEC, stopband_freq_hz=1e2, passband_freq_hz=1e9))
    assert (wide[0], wide[-1]) == (pytest.approx(1e1), pytest.approx(1e10))


def test_the_reader_finds_no_error_on_the_ideal_high_pass_response():
    read = read_response(*_curve(HP_SPEC, HP_SPEC.f_cutoff_hz, HP_SPEC.q), HP_SPEC)
    assert read == {"f_cutoff_error": pytest.approx(0.0, abs=5e-3),
                    "gain_error_db": pytest.approx(0.0, abs=1e-3),
                    "peaking_db": pytest.approx(0.0, abs=1e-3),
                    "stopband_atten_db": pytest.approx(40.0, abs=0.01)}


def test_the_reader_measures_a_high_pass_filters_moved_cutoff_lost_gain_and_bump():
    assert read_response(*_curve(HP_SPEC, 1.1e5, HP_SPEC.q), HP_SPEC)["f_cutoff_error"] == \
        pytest.approx(0.10, abs=5e-3)
    assert read_response(*_curve(HP_SPEC, 1e5, HP_SPEC.q, -0.7), HP_SPEC)["gain_error_db"] == \
        pytest.approx(0.7, abs=1e-3)
    # The sharp corner's tail still lifts the gain 0.08 dB at the passband
    # frequency, a decade up, so the bump reads that much lower.
    assert read_response(*_curve(HP_SPEC, 1e5, 2.0), HP_SPEC)["peaking_db"] == \
        pytest.approx(ideal_peaking_db(2.0) - 0.08, abs=0.05)
    sharp = replace(HP_SPEC, q=2.0)
    assert read_response(*_curve(sharp, 1e5, 2.0), sharp)["peaking_db"] == \
        pytest.approx(0.0, abs=0.02)


def test_a_high_pass_filters_level_is_read_at_its_passband_frequency():
    """An op-amp stops amplifying somewhere above the cutoff.  A response
    that rolls off again from 30 MHz reads as the ideal filter at the default
    1 MHz, and a passband frequency of 100 MHz sees the 10.8 dB it has lost
    there, and so no cutoff 3 dB under that level."""
    freq, gain_db = _curve(HP_SPEC, 1e5, HP_SPEC.q)
    rolled = gain_db - 10 * np.log10(1 + (freq / 3e7) ** 2)
    read = read_response(freq, rolled, HP_SPEC)
    assert read["gain_error_db"] == pytest.approx(0.0, abs=0.01)
    assert read["f_cutoff_error"] == pytest.approx(0.0, abs=5e-3)
    late = read_response(freq, rolled, replace(HP_SPEC, passband_freq_hz=1e8))
    assert late["gain_error_db"] == pytest.approx(10.8, abs=0.1)
    assert late["peaking_db"] == pytest.approx(10.8, abs=0.1)


def test_a_response_that_never_falls_has_no_cutoff():
    freq = sweep_frequencies(SPEC)
    assert read_response(freq, np.zeros_like(freq), SPEC)["f_cutoff_error"] is None
    assert worst_margin({"f_cutoff_error": None}, SPEC, FILTER_METRICS[:1]) == -math.inf


# --- the sizer's choices -----------------------------------------------------

def test_the_sizer_aims_where_the_spec_gives_no_bound():
    bare = FilterSpec(vdd=3.3, f_cutoff_hz=1e5, ibias=20e-6, cl=5e-12, peaking_max_db=0.2)
    aims = response_aims(bare)
    assert (aims.f_cutoff_error_max, aims.gain_error_max_db, aims.peaking_max_db) == \
        (0.05, 0.5, 0.2)
    assert aims.stopband_atten_min_db == pytest.approx(35.0, abs=0.01)
    assert aims.power_max_w is None


def test_the_op_amp_is_asked_for_the_gain_the_gain_error_needs():
    """0.5 dB is 5.9 %: a follower needs a gain of 1/0.059, 24.5 dB, and a
    multiple-feedback filter of gain 1 twice that, 6 dB more."""
    follower = opamp_spec(SPEC, SALLEN_KEY, 30e-6)
    assert follower.gain_min_db == pytest.approx(24.5 + OPAMP_GAIN_MARGIN_DB, abs=0.1)
    assert opamp_spec(SPEC, MFB, 30e-6).gain_min_db == \
        pytest.approx(follower.gain_min_db + 6.02, abs=0.01)
    assert (follower.ibias, follower.vcm_v, follower.vout_level_v, follower.cl) == \
        (30e-6, 1.65, 1.65, SPEC.cl)


def test_only_resistances_whose_capacitors_fit_a_chip_are_tried():
    """At 100 kHz a Sallen-Key's larger capacitor passes the technology's
    20 pF below 113 kΩ, and its smaller one falls under the floor above
    2.25 MΩ."""
    tech = _tech()
    grid = resistances(tech, SALLEN_KEY, SPEC)
    assert grid == [r for r in R_GRID_OHM if 113e3 < r < 2.25e6]
    for r_ohm in grid:
        capacitors = network_values(SALLEN_KEY, SPEC, r_ohm)[1].values()
        assert CAP_FLOOR_F <= min(capacitors) and max(capacitors) <= tech.cap.max * 1e-12


def test_a_cutoff_no_network_fits_is_refused():
    with pytest.raises(ValueError, match="makes a 10 Hz cutoff"):
        resistances(_tech(), SALLEN_KEY, replace(SPEC, f_cutoff_hz=10.0))


# --- size_filter -------------------------------------------------------------

@pytest.mark.parametrize("template, two_stage", [
    ("sallen_key_lowpass_one_stage", False), ("sallen_key_lowpass_two_stage", True),
    ("mfb_lowpass_one_stage", False), ("mfb_lowpass_two_stage", True),
    ("sallen_key_lowpass_two_stage_buffered", True),
    ("mfb_lowpass_two_stage_buffered", True)])
def test_a_sized_filter_is_predicted_to_meet_the_spec(template, two_stage):
    circuit = _circuit(template, two_stage)
    result = size_filter(circuit, _tech(), SPEC)
    assert set(result.metrics) == {m.key for m in FILTER_METRICS}
    assert set(result.margins) == set(result.metrics)
    assert min(result.margins.values()) >= 0.0 and not result.warnings
    sized = set(result.transistors) | set(result.resistors) | set(result.capacitors)
    assert {ref for ref, _ in circuit.devices} <= sized
    assert result.ibias_a >= SPEC.ibias


@pytest.mark.parametrize("template, two_stage", [
    ("sallen_key_highpass_one_stage", False), ("sallen_key_highpass_two_stage", True),
    ("mfb_highpass_one_stage", False), ("mfb_highpass_two_stage", True),
    ("mfb_highpass_two_stage_buffered", True)])
def test_a_sized_high_pass_filter_is_predicted_to_meet_the_spec(template, two_stage):
    circuit = _circuit(template, two_stage)
    result = size_filter(circuit, _tech(), HP_SPEC)
    assert set(result.metrics) == {m.key for m in FILTER_METRICS}
    assert min(result.margins.values()) >= 0.0 and not result.warnings
    sized = set(result.transistors) | set(result.resistors) | set(result.capacitors)
    assert {ref for ref, _ in circuit.devices} <= sized


def test_a_high_pass_filter_shows_its_op_amps_own_peak():
    """A high-pass passes everything up to the op-amp's bandwidth, so the
    bump an op-amp makes in feedback near that bandwidth is in the filter's
    response: the buffered Sallen-Key's op-amp peaks by 1.1 dB, over the
    1 dB bound, where the same op-amp in the low-pass meets every bound."""
    high = size_filter(_circuit("sallen_key_highpass_two_stage_buffered", True),
                       _tech(), HP_SPEC)
    assert high.metrics["peaking_db"] == pytest.approx(1.1, abs=0.1)
    assert high.margins["peaking_db"] < 0.0 < min(
        v for k, v in high.margins.items() if k != "peaking_db")
    low = size_filter(_circuit("sallen_key_lowpass_two_stage_buffered", True),
                      _tech(), SPEC)
    assert low.metrics["peaking_db"] < 0.1


def test_a_spec_for_the_other_response_is_refused():
    with pytest.raises(ValueError, match="is a low-pass filter; the spec asks for a "
                                         "high-pass"):
        size_filter(_circuit("sallen_key_lowpass_one_stage"), _tech(), HP_SPEC)
    with pytest.raises(ValueError, match="is a high-pass filter; the spec asks for a "
                                         "low-pass"):
        size_filter(_circuit("mfb_highpass_one_stage"), _tech(), SPEC)


def test_a_one_stage_op_amp_gets_larger_resistors_than_a_two_stage_one():
    """Its output resistance is high, so a small network would load it and
    let the signal leak past it; a two-stage op-amp takes the smallest
    network whose capacitors fit."""
    one = size_filter(_circuit("sallen_key_lowpass_one_stage"), _tech(), SPEC)
    two = size_filter(_circuit("sallen_key_lowpass_two_stage", True), _tech(), SPEC)
    assert one.resistors["r1_filter_network"] > 3 * two.resistors["r1_filter_network"]
    assert two.resistors["r1_filter_network"] == resistances(_tech(), SALLEN_KEY, SPEC)[0]


def test_a_cutoff_too_fast_for_the_bias_current_raises_it():
    """At 20 µA a one-stage op-amp is a few MHz fast: enough for 100 kHz,
    not for 1 MHz."""
    circuit = _circuit("sallen_key_lowpass_one_stage")
    fast = replace(SPEC, f_cutoff_hz=1e6, power_max_w=None)
    assert size_filter(circuit, _tech(), SPEC).ibias_a == SPEC.ibias
    result = size_filter(circuit, _tech(), fast)
    assert result.ibias_a > SPEC.ibias
    assert result.metrics["power_w"] > size_filter(circuit, _tech(), SPEC).metrics["power_w"]


@pytest.mark.parametrize("power_max_w, raises_kept", [(0.4e-3, 0), (1.0e-3, 2)])
def test_the_bias_current_is_not_raised_past_the_power_bound(power_max_w, raises_kept):
    """At 1 MHz the response still misses at every current the bound allows.
    The op-amp draws 0.33 mW at 20 µA and half as much again at each raise:
    0.495, 0.74 and 1.11 mW.  The raise that would cross the bound is not
    kept, though its response is the closer one."""
    circuit = _circuit("sallen_key_lowpass_one_stage")
    tight = replace(SPEC, f_cutoff_hz=1e6, power_max_w=power_max_w)
    result = size_filter(circuit, _tech(), tight)
    assert result.ibias_a == pytest.approx(SPEC.ibias * BIAS_STEP ** raises_kept)
    assert result.metrics["power_w"] == pytest.approx(0.33e-3 * BIAS_STEP ** raises_kept)
    assert result.margins["power_w"] > 0.0
    assert result.metrics["power_w"] * BIAS_STEP > power_max_w
    assert result.warnings == ["the predicted response misses the spec at every network "
                               "resistance and bias current tried"]


def test_a_starting_bias_current_already_past_the_power_bound_is_kept_and_not_raised():
    circuit = _circuit("sallen_key_lowpass_one_stage")
    result = size_filter(circuit, _tech(), replace(SPEC, f_cutoff_hz=1e6, power_max_w=0.2e-3))
    assert result.ibias_a == SPEC.ibias
    assert result.margins["power_w"] < 0.0


def test_a_gain_a_follower_cannot_make_shows_as_a_gain_error():
    result = size_filter(_circuit("sallen_key_lowpass_two_stage", True), _tech(),
                         replace(SPEC, gain=2.0))
    assert result.metrics["gain_error_db"] == pytest.approx(6.02, abs=0.05)
    assert result.margins["gain_error_db"] < 0.0


def test_a_technology_without_a_gm_id_table_is_refused():
    with pytest.raises(UnsupportedTechError, match="needs a gm/Id table"):
        size_filter(_circuit("sallen_key_lowpass_one_stage"), load_tech("generic"), SPEC)


# --- docs/theory/filter_sizing.rst ---------------------------------------------

def test_docs_filter_sizing_network_example():
    """The page's two networks for 100 kHz: a Sallen-Key at 178 kΩ, and a
    multiple-feedback one of gain 1 at 316 kΩ."""
    r_sk, r_mfb = R_GRID_OHM[5], R_GRID_OHM[6]
    assert (r_sk, r_mfb) == (pytest.approx(178e3, rel=2e-3), pytest.approx(316e3, rel=2e-3))
    capacitors = network_values(SALLEN_KEY, SPEC, r_sk)[1]
    assert [round(c * 1e12, 1) for c in capacitors.values()] == [12.7, 6.3]
    resistors, capacitors = network_values(MFB, SPEC, r_mfb)
    assert [round(r / 1e3) for r in resistors.values()] == [316, 316, 158]
    assert [round(c * 1e12, 1) for c in capacitors.values()] == [14.2, 3.6]


def test_docs_filter_sizing_highpass_network_example():
    """The page's two high-pass networks for 100 kHz at 100 kΩ: every
    capacitor 15.9 pF, a Sallen-Key's resistors 71 kΩ and 141 kΩ, and a
    multiple-feedback one's of gain 1 47 kΩ and 212 kΩ."""
    resistors, capacitors = network_values(SALLEN_KEY, HP_SPEC, 100e3)
    assert [round(r / 1e3) for r in resistors.values()] == [71, 141]
    assert [round(c * 1e12, 1) for c in capacitors.values()] == [15.9, 15.9]
    resistors, capacitors = network_values(MFB, HP_SPEC, 100e3)
    assert [round(r / 1e3) for r in resistors.values()] == [47, 212]
    assert [round(c * 1e12, 1) for c in capacitors.values()] == [15.9, 15.9, 15.9]


def test_docs_filter_sizing_resistance_and_bias_table():
    """The page's table: a one-stage Sallen-Key's predicted cutoff error and
    stopband attenuation at three resistances and two bias currents, and
    which of them meet the spec."""
    circuit, tech = _circuit("sallen_key_lowpass_one_stage"), _tech()
    amp = recognize_embedded_opamp(circuit)
    model = GmIdModel(tech, GmIdLut(tech.gmid_lut), intent_for_tech(tech.name).role_policy())
    rows = [(20e-6, 5, 15.8, 24.2, False), (20e-6, 7, 6.9, 35.9, False),
            (20e-6, 8, 4.7, 44.7, True), (30e-6, 7, 5.0, 41.0, False),
            (30e-6, 8, 3.5, 55.3, True)]
    for ibias, index, cutoff_pct, stopband_db, meets in rows:
        sized = size_embedded_opamp(amp, tech, opamp_spec(SPEC, SALLEN_KEY, ibias))
        candidate = _at_bias(circuit, model, sized, SALLEN_KEY, SPEC, ibias,
                             [R_GRID_OHM[index]])
        assert candidate.metrics["f_cutoff_error"] * 100 == pytest.approx(cutoff_pct, abs=0.05)
        assert candidate.metrics["stopband_atten_db"] == pytest.approx(stopband_db, abs=0.05)
        assert (candidate.worst >= 0.0) == meets
    at_20 = size_embedded_opamp(amp, tech, opamp_spec(SPEC, SALLEN_KEY, 20e-6))
    assert at_20.metrics["gbw_hz"] == pytest.approx(1.9e6, rel=0.02)


def test_docs_filter_sizing_two_stage_is_close_to_ideal_at_every_resistance():
    circuit, tech = _circuit("sallen_key_lowpass_two_stage", True), _tech()
    amp = recognize_embedded_opamp(circuit)
    model = GmIdModel(tech, GmIdLut(tech.gmid_lut), intent_for_tech(tech.name).role_policy())
    sized = size_embedded_opamp(amp, tech, opamp_spec(SPEC, SALLEN_KEY, SPEC.ibias))
    assert sized.metrics["gain_db"] == pytest.approx(83.0, abs=0.5)
    for r_ohm in resistances(tech, SALLEN_KEY, SPEC):
        metrics = _at_bias(circuit, model, sized, SALLEN_KEY, SPEC, SPEC.ibias, [r_ohm]).metrics
        assert metrics["f_cutoff_error"] < 0.002
        assert abs(metrics["stopband_atten_db"] - 40.0) < 0.4


def test_docs_filter_sizing_grid_example():
    """The page: five resistances fit a 100 kHz Sallen-Key on GF180, 178 kΩ
    to 1.78 MΩ."""
    grid = resistances(_tech(), SALLEN_KEY, SPEC)
    assert (len(grid), round(grid[0] / 1e3), round(grid[-1] / 1e6, 2)) == (5, 178, 1.78)
