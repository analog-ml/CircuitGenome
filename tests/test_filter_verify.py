"""The active filter's ngspice bench (issue #493):
:func:`~circuitgenome.sizer.filter.verify.simulate_filter`."""
from __future__ import annotations

from dataclasses import replace

import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.filter import FILTER_METRICS, simulate_filter, size_filter
from circuitgenome.sizer.filter import verify
from circuitgenome.sizer.filter.network import (
    MFB,
    SALLEN_KEY,
    ideal_attenuation_db,
    network_values,
)
from circuitgenome.sizer.models import SizingResult
from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.synthesizer import to_flat_spice
from tests.test_filter_sizer import HP_SPEC, SPEC, _circuit

#: A network around an ideal amplifier of a million gain (``e1``), by shape:
#: a follower for the Sallen-Key, inverting about ``vcm`` for the
#: multiple-feedback.  ``rbias`` gives the bench's bias current somewhere to go.
IDEAL = {
    SALLEN_KEY: """.subckt ideal_sallen_key ibias in out vdd! gnd!
rbias ibias gnd! 1k
r1_filter_network in mid 1k
r2_filter_network mid net_ampin 1k
c1_filter_network mid out 1p
c2_filter_network net_ampin gnd! 1p
e1 out gnd! net_ampin out 1e6
.ends
""",
    MFB: """.subckt ideal_mfb ibias in out vcm vdd! gnd!
rbias ibias gnd! 1k
r1_filter_network in mid 1k
r2_filter_network mid out 1k
r3_filter_network mid net_ampin 1k
c1_filter_network mid gnd! 1p
c2_filter_network net_ampin out 1p
e1 out gnd! vcm net_ampin 1e6
.ends
""",
}


#: The high-pass networks (#546) around the same ideal amplifier.  A
#: Sallen-Key high-pass has the ``vcm`` port its ``r2`` rests on.
IDEAL_HIGHPASS = {
    SALLEN_KEY: """.subckt ideal_sallen_key_highpass ibias in out vcm vdd! gnd!
rbias ibias gnd! 1k
c1_filter_network in mid 1p
c2_filter_network mid net_ampin 1p
r1_filter_network mid out 1k
r2_filter_network net_ampin vcm 1k
e1 out gnd! net_ampin out 1e6
.ends
""",
    MFB: """.subckt ideal_mfb_highpass ibias in out vcm vdd! gnd!
rbias ibias gnd! 1k
c1_filter_network in mid 1p
c2_filter_network mid out 1p
c3_filter_network mid net_ampin 1p
r1_filter_network mid gnd! 1k
r2_filter_network net_ampin out 1k
e1 out gnd! vcm net_ampin 1e6
.ends
""",
}


def ngspice(test):
    """Mark ``test`` ``spice`` and skip it when ngspice is not on PATH."""
    skip = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
    return pytest.mark.spice(skip(test))


def _network_only(shape: str, spec, r_ohm: float) -> SizingResult:
    """A sizing that holds only a network's values.

    :param shape: ``SALLEN_KEY`` or ``MFB``.
    :param spec: the filter spec.
    :param r_ohm: the network's resistance.
    :returns: the sizing.
    """
    resistors, capacitors = network_values(shape, spec, r_ohm)
    return SizingResult(transistors={}, resistors=resistors, capacitors=capacitors,
                        metrics={}, margins={}, solver_status="OPTIMAL")


@ngspice
@pytest.mark.parametrize("shape, q, gain", [
    (SALLEN_KEY, SPEC.q, 1.0), (SALLEN_KEY, 2.0, 1.0), (MFB, SPEC.q, 1.0), (MFB, 1.0, 4.0)])
def test_a_network_around_an_ideal_amplifier_measures_as_the_filter_asked_for(shape, q, gain):
    """The bench's self-test: no cutoff, gain or peaking error, the ideal
    response's attenuation a decade up, and no power drawn."""
    spec = replace(SPEC, q=q, gain=gain)
    measured = simulate_filter(IDEAL[shape], _network_only(shape, spec, 200e3),
                               load_tech("gf180mcu"), spec)
    assert measured["notes"] == []
    assert measured["f_cutoff_error"] == pytest.approx(0.0, abs=5e-3)
    assert measured["gain_error_db"] == pytest.approx(0.0, abs=1e-3)
    assert measured["peaking_db"] == pytest.approx(0.0, abs=0.05)
    assert measured["stopband_atten_db"] == pytest.approx(
        ideal_attenuation_db(spec.f_cutoff_hz, q, spec.stopband_hz), abs=0.05)
    assert measured["power_w"] == pytest.approx(0.0, abs=1e-9)


@ngspice
@pytest.mark.parametrize("shape, q, gain", [
    (SALLEN_KEY, HP_SPEC.q, 1.0), (SALLEN_KEY, 2.0, 1.0), (MFB, HP_SPEC.q, 1.0),
    (MFB, 1.0, 4.0)])
def test_a_high_pass_network_around_an_ideal_amplifier_measures_as_asked_for(shape, q, gain):
    """The bench's self-test for a high-pass: no cutoff, gain or peaking
    error, and the ideal response's attenuation a decade down."""
    spec = replace(HP_SPEC, q=q, gain=gain)
    measured = simulate_filter(IDEAL_HIGHPASS[shape], _network_only(shape, spec, 200e3),
                               load_tech("gf180mcu"), spec)
    assert measured["notes"] == []
    assert measured["f_cutoff_error"] == pytest.approx(0.0, abs=5e-3)
    assert measured["gain_error_db"] == pytest.approx(0.0, abs=1e-3)
    assert measured["peaking_db"] == pytest.approx(0.0, abs=0.05)
    assert measured["stopband_atten_db"] == pytest.approx(
        ideal_attenuation_db(spec.f_cutoff_hz, q, spec.stopband_hz, highpass=True), abs=0.05)
    assert measured["power_w"] == pytest.approx(0.0, abs=1e-9)


@ngspice
@pytest.mark.parametrize("template, two_stage", [
    ("sallen_key_highpass_one_stage", False), ("sallen_key_highpass_two_stage", True),
    ("mfb_highpass_one_stage", False), ("mfb_highpass_two_stage", True),
    ("sallen_key_highpass_two_stage_buffered", True),
    ("mfb_highpass_two_stage_buffered", True)])
def test_a_sized_high_pass_filter_measures_close_to_its_prediction(template, two_stage):
    """On these six the prediction and the bench agree to half a point of
    cutoff error, 0.05 dB of passband gain, 0.3 dB of peaking (the height of
    the op-amp's own bump near its bandwidth, which the model reads high),
    0.1 dB of stopband attenuation and 5 % of power."""
    circuit, tech = _circuit(template, two_stage), load_tech("gf180mcu")
    result = size_filter(circuit, tech, HP_SPEC)
    measured = simulate_filter(to_flat_spice(circuit), result, tech, HP_SPEC)
    assert measured["notes"] == []
    predicted = result.metrics
    assert measured["f_cutoff_error"] == pytest.approx(predicted["f_cutoff_error"], abs=5e-3)
    assert measured["gain_error_db"] == pytest.approx(predicted["gain_error_db"], abs=0.05)
    assert measured["peaking_db"] == pytest.approx(predicted["peaking_db"], abs=0.3)
    assert measured["stopband_atten_db"] == pytest.approx(predicted["stopband_atten_db"],
                                                          abs=0.1)
    assert measured["power_w"] == pytest.approx(predicted["power_w"], rel=0.05)


@ngspice
@pytest.mark.parametrize("template, two_stage", [
    ("sallen_key_lowpass_one_stage", False), ("sallen_key_lowpass_two_stage", True),
    ("mfb_lowpass_one_stage", False), ("mfb_lowpass_two_stage", True),
    ("sallen_key_lowpass_two_stage_buffered", True),
    ("mfb_lowpass_two_stage_buffered", True)])
def test_a_sized_filter_measures_close_to_its_prediction(template, two_stage):
    """The prediction and the bench read the same metrics off the same
    frequencies; on these six they agree to half a point of cutoff error,
    1.5 dB of stopband attenuation and 5 % of power."""
    circuit, tech = _circuit(template, two_stage), load_tech("gf180mcu")
    result = size_filter(circuit, tech, SPEC)
    measured = simulate_filter(to_flat_spice(circuit), result, tech, SPEC)
    assert measured["notes"] == []
    assert set(measured) == {m.key for m in FILTER_METRICS} | {"notes"}
    predicted = result.metrics
    assert measured["f_cutoff_error"] == pytest.approx(predicted["f_cutoff_error"], abs=5e-3)
    assert measured["gain_error_db"] == pytest.approx(predicted["gain_error_db"], abs=0.05)
    assert measured["peaking_db"] == pytest.approx(predicted["peaking_db"], abs=0.05)
    assert measured["stopband_atten_db"] == pytest.approx(predicted["stopband_atten_db"],
                                                          abs=1.5)
    assert measured["power_w"] == pytest.approx(predicted["power_w"], rel=0.05)


@ngspice
def test_the_bench_supplies_the_bias_current_the_sizer_kept():
    """A filter sized at a raised bias current is measured at it: the power
    follows."""
    circuit, tech = _circuit("sallen_key_lowpass_one_stage"), load_tech("gf180mcu")
    result = size_filter(circuit, tech, replace(SPEC, f_cutoff_hz=1e6, power_max_w=None))
    assert result.ibias_a > SPEC.ibias
    measured = simulate_filter(to_flat_spice(circuit), result, tech,
                               replace(SPEC, f_cutoff_hz=1e6, power_max_w=None))
    assert measured["power_w"] == pytest.approx(result.metrics["power_w"], rel=0.05)


@ngspice
def test_a_filter_measures_at_every_corner():
    circuit, tech = _circuit("sallen_key_lowpass_two_stage", True), load_tech("gf180mcu")
    result = size_filter(circuit, tech, SPEC)
    for corner in tech.spice_lib.corners:
        measured = simulate_filter(to_flat_spice(circuit), result, tech, SPEC, corner)
        assert measured["notes"] == [], corner
        assert measured["f_cutoff_error"] < 0.05, corner


def test_a_run_that_does_not_finish_leaves_its_metrics_missing_with_a_note(monkeypatch):
    monkeypatch.setattr(verify, "run", lambda deck: None)
    measured = simulate_filter(IDEAL[SALLEN_KEY], _network_only(SALLEN_KEY, SPEC, 200e3),
                               load_tech("gf180mcu"), SPEC)
    assert all(measured[m.key] is None for m in FILTER_METRICS)
    assert measured["notes"] == ["the AC sweep did not finish",
                                 "the operating point did not converge"]
