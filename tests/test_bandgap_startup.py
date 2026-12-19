"""The bandgap's start-up check (issue #499):
:func:`~circuitgenome.sizer.bandgap.startup.simulate_startup` ramps the
supply from 0 V, and
:func:`~circuitgenome.sizer.bandgap.startup.read_startup` reads whether the
output arrived."""
from __future__ import annotations

import numpy as np
import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.bandgap import BandgapSpec, simulate_startup, size_bandgap, startup
from circuitgenome.sizer.bandgap.startup import RAMP_S, WAIT_S, read_startup
from circuitgenome.sizer.models import SizingResult
from circuitgenome.sizer.spice.rig import ramped_supply_and_bias
from circuitgenome.synthesizer import to_flat_spice
from tests.test_bandgap_synthesizer import (
    IBIAS,
    NMOS_MIRROR,
    NMOS_TELESCOPIC,
    PMOS_FOLDED,
    VDD,
    _circuit,
    _hand_sized,
    ngspice,
)

TARGET = 1.2
TIME = np.linspace(0.0, RAMP_S + WAIT_S, 1001)

#: A subcircuit with a bandgap's ports whose output nothing drives.
DEAD = """.subckt dead ibias vref vdd! gnd!
rbias ibias gnd! 1k
rout vref gnd! 1meg
.ends
"""
UNSIZED = SizingResult({}, {}, {}, {}, {}, "GMID")


def _rising(level: float, tau_s: float) -> np.ndarray:
    """An output climbing to a level as a charging capacitor does.

    :param level: where it ends, in V.
    :param tau_s: its time constant in s.
    :returns: the output over ``TIME``.
    """
    return level * (1.0 - np.exp(-TIME / tau_s))


# --- the reader --------------------------------------------------------------

def test_an_output_that_arrives_has_started():
    """It settles to 1 % of its level 4.6 time constants in."""
    read = read_startup(TIME, _rising(1.21, 1e-3), TARGET)
    assert read["started"] and read["vref_v"] == pytest.approx(1.21)
    assert read["startup_time_s"] == pytest.approx(4.6e-3, rel=0.03)


def test_an_output_that_stays_down_has_not_started():
    read = read_startup(TIME, np.full_like(TIME, 0.03), TARGET)
    assert read == {"started": False, "vref_v": 0.03, "startup_time_s": None}


def test_an_output_at_the_wrong_level_has_not_started():
    """Settled, but half a volt up: more than a tenth off its target."""
    assert not read_startup(TIME, _rising(0.5, 1e-3), TARGET)["started"]
    assert read_startup(TIME, _rising(1.1, 1e-3), TARGET)["started"]


def test_an_output_still_climbing_at_the_end_has_not_started():
    """It ends inside the target's band, but had not settled a tenth of the
    run before the end."""
    climbing = _rising(1.35, 25e-3)
    assert abs(climbing[-1] - TARGET) < 0.1 * TARGET
    assert not read_startup(TIME, climbing, TARGET)["started"]


# --- the ramp ----------------------------------------------------------------

def test_the_supply_and_the_bias_current_rise_together():
    assert ramped_supply_and_bias(3.3, 1e-5, 1e-4) == (
        "Vsup vdd 0 pwl(0 0 0.0001 3.3)\nIref 0 ibias pwl(0 0 0.0001 1e-05)\n")
    assert "Iref ibias 0 pwl(" in ramped_supply_and_bias(3.3, 1e-5, 1e-4, sink=True)


# --- a run that gives no result ------------------------------------------------

def test_a_run_that_gives_no_result_leaves_start_up_unknown(monkeypatch):
    """ngspice that fails, times out or is missing says nothing about the
    circuit: ``started`` is ``None``, not ``False``."""
    monkeypatch.setattr(startup, "run", lambda deck: None)
    read = simulate_startup(DEAD, UNSIZED, load_tech("gf180mcu"), vdd=VDD, ibias=IBIAS,
                            vref=TARGET, cl=1e-12)
    assert read == {"started": None, "vref_v": None, "startup_time_s": None}


# --- simulation (requires ngspice) -------------------------------------------

def _startup(variants: dict[str, str], temp_c: float | None) -> dict:
    """Switch a hand-sized bandgap on.

    :param variants: the op-amp's variant names by slot.
    :param temp_c: the temperature in °C; ``None`` for 27 °C.
    :returns: :func:`simulate_startup`'s result.
    """
    netlist, sizing = _hand_sized(_circuit(variants))
    return simulate_startup(netlist, sizing, load_tech("gf180mcu"), vdd=VDD, ibias=IBIAS,
                            vref=TARGET, cl=1e-12, temp_c=temp_c)


@ngspice
@pytest.mark.parametrize("variants", [NMOS_TELESCOPIC, PMOS_FOLDED])
@pytest.mark.parametrize("temp_c", [None, -40.0])
def test_a_bandgap_starts_without_a_startup_circuit(variants, temp_c):
    """Warm and cold, well inside the wait."""
    read = _startup(variants, temp_c)
    assert read["started"] and read["vref_v"] == pytest.approx(TARGET, rel=0.01)
    assert read["startup_time_s"] < WAIT_S / 2


@ngspice
def test_a_settled_output_does_not_hop_between_two_values():
    """With ngspice's default integration this circuit's output, settled
    within a millisecond, hopped 15 mV every few milliseconds at −40 °C and
    read as not started.  Sized by the sizer, it starts."""
    circuit = _circuit({"input_pair": "differential_pair_nmos_degenerated",
                        "load": "active_load_pmos", "tail_current": "resistor_tail_gnd"})
    spec = BandgapSpec(vdd=VDD, ibias=IBIAS, cl=1e-12, vref_error_max_v=0.02,
                       line_reg_max_v_per_v=0.005)
    tech = load_tech("gf180mcu")
    read = simulate_startup(to_flat_spice(circuit), size_bandgap(circuit, tech, spec), tech,
                            vdd=VDD, ibias=IBIAS, vref=TARGET, cl=1e-12, temp_c=-40.0)
    assert read["started"] and read["vref_v"] == pytest.approx(TARGET, rel=0.01)


@ngspice
def test_the_slowest_start_is_a_resistor_tail_in_the_cold():
    """A resistor tail gives the NMOS pair no current until its inputs have
    risen, so the loop climbs on leakage first: milliseconds, not
    microseconds, and still well inside the wait."""
    read = _startup({**NMOS_MIRROR, "tail_current": "resistor_tail_gnd"}, -40.0)
    assert read["started"]
    assert 1e-3 < read["startup_time_s"] < WAIT_S / 2


@ngspice
def test_a_circuit_whose_output_nothing_drives_does_not_start():
    read = simulate_startup(DEAD, UNSIZED, load_tech("gf180mcu"), vdd=VDD, ibias=IBIAS,
                            vref=TARGET, cl=1e-12)
    assert read["started"] is False and read["vref_v"] == pytest.approx(0.0, abs=1e-3)


@ngspice
def test_a_resistor_load_op_amp_does_not_bring_the_output_up():
    """Its gain is too low to hold the loop: the output stays near ground."""
    read = _startup({**NMOS_MIRROR, "load": "resistor_load_vdd"}, None)
    assert not read["started"] and read["vref_v"] < 0.5
