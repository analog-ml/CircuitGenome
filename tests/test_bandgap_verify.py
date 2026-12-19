"""The bandgap's ngspice benches (issue #501):
:func:`~circuitgenome.sizer.bandgap.verify.simulate_bandgap`."""
from __future__ import annotations

import math

import numpy as np
import pytest

from circuitgenome.sizer.bandgap import BANDGAP_METRICS, simulate_bandgap, size_bandgap, verify
from circuitgenome.sizer.bandgap.core import drift_ppm_per_c
from circuitgenome.sizer.bandgap.verify import read_loop
from circuitgenome.sizer.models import SizingResult, TransistorSizing
from circuitgenome.synthesizer import to_flat_spice
from tests.test_bandgap_sizer import SPEC, TECH
from tests.test_bandgap_synthesizer import (
    NMOS_MIRROR,
    NMOS_TELESCOPIC,
    PMOS_FOLDED,
    PNP_RATIO,
    R1_OHM,
    R2_OHM,
    SOURCE_L_UM,
    SOURCE_W_UM,
    _circuit,
    ngspice,
)

KEYS = [m.key for m in BANDGAP_METRICS]

#: The proof of concept: the bandgap's core and current sources around an
#: ideal amplifier (``bamp``).  Its output stays between ground and 3.3 V,
#: as a real one's does, so a supply ramp cannot run it away; where the loop
#: rests its gain is about nine thousand.  ``rbias`` gives the bench's bias
#: current somewhere to go.
IDEAL = """.subckt ideal_bandgap ibias vref vdd! gnd!
rbias ibias gnd! 1k
bamp net_gate gnd! v = 1.65*(1 + tanh(6000*(v(net_group) - v(net_unit))))
mp1_current_sources net_unit net_gate vdd! vdd! pmos
mp2_current_sources net_group net_gate vdd! vdd! pmos
mp3_current_sources vref net_gate vdd! vdd! pmos
q1_pnp_core gnd! gnd! net_unit pnp
r1_pnp_core net_group e2 1k
q2_pnp_core gnd! gnd! e2 pnp
r2_pnp_core vref e3 1k
q3_pnp_core gnd! gnd! e3 pnp
.ends
"""
IDEAL_SIZING = SizingResult(
    {ref: TransistorSizing(ref, SOURCE_W_UM, SOURCE_L_UM, SPEC.ibias, 1.2, 0.2)
     for ref in (f"mp{k}_current_sources" for k in (1, 2, 3))},
    {"r1_pnp_core": R1_OHM, "r2_pnp_core": R2_OHM}, {}, {}, {}, "GMID",
    bjt_counts={"q2_pnp_core": PNP_RATIO})

#: A temperature sweep recorded from the wide-swing telescopic bandgap, sized
#: to ``SPEC``: −40 to 125 °C in steps of 15 °C, and the output in V.
RECORDED_TEMPS = np.arange(-40.0, 126.0, 15.0)
RECORDED_VREF = np.array([1.206565, 1.207007, 1.207273, 1.207378, 1.207334, 1.207151,
                          1.206839, 1.206409, 1.20587, 1.205235, 1.204515, 1.203728])


# --- the readers -------------------------------------------------------------

def test_the_drift_of_a_recorded_sweep():
    """The output peaks at 5 °C and is lowest at 125 °C: 3.65 mV in all,
    over a mean of 1.2063 V and 165 °C."""
    assert np.ptp(RECORDED_VREF) == pytest.approx(3.65e-3, abs=1e-6)
    assert drift_ppm_per_c(RECORDED_TEMPS, RECORDED_VREF) == pytest.approx(
        3.65e-3 / RECORDED_VREF.mean() / 165.0 * 1e6)
    assert drift_ppm_per_c(RECORDED_TEMPS, RECORDED_VREF) == pytest.approx(18.3, abs=0.1)


def _double_injection(freq_hz, gm, r_out, c_out, c_load, pole_hz):
    """The two readings a double injection makes of a known loop.

    A transconductance ``gm`` drives ``r_out`` and ``c_out`` on its own side
    of the cut and ``c_load`` on the other; the path back has one more pole.
    The loop gain is ``gm·H / (Ys + Yl)``.

    :returns: ``(voltage ratio, current ratio, loop gain)``, complex arrays.
    """
    s = 2j * math.pi * freq_hz
    forward = gm / (1.0 + s / (2 * math.pi * pole_hz))
    y_source, y_load = 1.0 / r_out + s * c_out, s * c_load
    return ((forward + y_load) / y_source, (forward + y_source) / y_load,
            forward / (y_source + y_load))


def test_a_double_injection_gives_the_loop_gain_neither_reading_gives_alone():
    """A loop whose main pole is the load on the far side of the cut: the
    combined reading has the true loop's margin, and the voltage reading
    alone, which does not see that load, never crosses 0 dB."""
    freq_hz = np.logspace(-2, 10, 12 * 50 + 1)
    tv, ti, true = _double_injection(freq_hz, gm=1e-4, r_out=1e7, c_out=20e-15,
                                     c_load=250e-15, pole_hz=50e6)
    loop_db, margin = read_loop(freq_hz, tv, ti)
    assert loop_db == pytest.approx(20 * math.log10(1e-4 * 1e7), abs=0.01)
    crossing = np.nonzero(np.diff(np.sign(np.abs(true) - 1.0)))[0][0]
    assert margin == pytest.approx(180.0 + np.degrees(np.angle(true[crossing])), abs=0.01)
    assert 30.0 < margin < 60.0
    assert np.all(np.abs(tv) > 1.0)


def test_a_loop_that_never_crosses_has_no_margin():
    freq_hz = np.logspace(-2, 10, 601)
    tv, ti, _ = _double_injection(freq_hz, gm=1e-9, r_out=1e7, c_out=20e-15,
                                  c_load=250e-15, pole_hz=50e6)
    assert read_loop(freq_hz, tv, ti)[1] is None


# --- the start-up check's two ways of not passing ------------------------------

@pytest.mark.parametrize("started, note", [
    (False, "does not start up"),
    (None, "start-up not simulated: ngspice gave no result")])
def test_a_failed_start_up_run_is_not_reported_as_a_bandgap_that_stays_down(
        monkeypatch, started, note):
    """Either way no other bench runs and every metric is unmeasured; the
    note and ``started`` say which of the two it was."""
    monkeypatch.setattr(verify, "simulate_startup", lambda *a, **k: {
        "started": started, "vref_v": None, "startup_time_s": None})
    monkeypatch.setattr(verify, "run", lambda deck: pytest.fail("a bench ran"))
    measured = simulate_bandgap(IDEAL, IDEAL_SIZING, TECH, SPEC)
    assert measured == {**dict.fromkeys(KEYS), "started": started, "notes": [note]}
    assert verify.STARTUP_NOT_SIMULATED == "start-up not simulated: ngspice gave no result"


# --- simulation (requires ngspice) -------------------------------------------

@ngspice
def test_the_proof_of_concept_measures_its_known_output_and_drift():
    """An ideal amplifier over GF180 current sources and PNPs, 5.4 kΩ and
    52 kΩ, eight PNPs in the group: 1.208 V, about 16 ppm/°C, under 2 mV per
    volt of supply and 10 µA in each of three branches.  The PNP alone
    would give 1.209 V and 11 ppm/°C; the rest is the current sources'.  An
    amplifier without a delay of its own has no 0 dB crossing to read a
    phase margin at."""
    measured = simulate_bandgap(IDEAL, IDEAL_SIZING, TECH, SPEC)
    assert SPEC.vref + measured["vref_error_v"] == pytest.approx(1.208, abs=0.002)
    assert measured["temp_drift_ppm_per_c"] == pytest.approx(16.0, abs=3.0)
    assert measured["line_reg_v_per_v"] < 0.002
    assert measured["psrr_db"] > 50.0
    assert measured["supply_current_a"] == pytest.approx(3 * 10e-6, rel=0.02)
    assert measured["notes"] == ["Phase margin not measured"]


@ngspice
@pytest.mark.parametrize("names", [NMOS_TELESCOPIC, NMOS_MIRROR, PMOS_FOLDED])
def test_a_sized_bandgap_measures_every_metric_near_its_prediction(names):
    """The output error within 5 mV of the prediction, the supply current
    within 5 %, the line regulation within a factor of two, and the PSRR
    within 5 dB.  The drift is above the PNP's own, which is all the
    prediction has, and the phase margin up to 20° below the model's, which
    lacks the PNPs' capacitance."""
    circuit = _circuit(names)
    result = size_bandgap(circuit, TECH, SPEC)
    measured, predicted = simulate_bandgap(to_flat_spice(circuit), result, TECH, SPEC), \
        result.metrics
    assert measured["notes"] == [] and set(measured) == {*KEYS, "started", "notes"}
    assert measured["started"] is True
    assert measured["vref_error_v"] == pytest.approx(predicted["vref_error_v"], abs=5e-3)
    assert measured["supply_current_a"] == pytest.approx(predicted["supply_current_a"],
                                                         rel=0.05)
    assert 0.5 < measured["line_reg_v_per_v"] / predicted["line_reg_v_per_v"] < 2.0
    assert measured["psrr_db"] == pytest.approx(predicted["psrr_db"], abs=5.0)
    assert predicted["temp_drift_ppm_per_c"] < measured["temp_drift_ppm_per_c"] < 70.0
    assert 0.0 < predicted["phase_margin_deg"] - measured["phase_margin_deg"] < 20.0


@ngspice
def test_a_bandgap_that_does_not_start_has_no_metrics():
    """A resistor-load op-amp cannot hold the loop: the start-up check fails
    and the other benches are not run."""
    circuit = _circuit({**NMOS_MIRROR, "load": "resistor_load_vdd"})
    measured = simulate_bandgap(to_flat_spice(circuit), size_bandgap(circuit, TECH, SPEC),
                                TECH, SPEC)
    assert measured == {**dict.fromkeys(KEYS), "started": False,
                        "notes": ["does not start up"]}


@ngspice
@pytest.mark.parametrize("names", [NMOS_TELESCOPIC, PMOS_FOLDED])
def test_a_bandgap_measures_at_every_corner(names):
    """Every bench completes at each corner, and the output stays within
    25 mV of its target."""
    circuit = _circuit(names)
    result = size_bandgap(circuit, TECH, SPEC)
    for corner in TECH.spice_lib.corners:
        measured = simulate_bandgap(to_flat_spice(circuit), result, TECH, SPEC, corner)
        assert measured["notes"] == [], corner
        assert measured["vref_error_v"] < 0.025, corner
