"""The LDO's ngspice benches (issue #390), and the sizer's predictions against them.

Each bench is checked on two LDOs sized by ``size_ldo`` on GF180: an NMOS
pair into a resistor load, and into a PMOS mirror (whose bias current the
sizer raises to meet a 45° phase margin).
"""
from __future__ import annotations

from dataclasses import replace
from functools import cache

import pytest

from circuitgenome.sizer.ldo import size_ldo
from circuitgenome.sizer.ldo import verify
from circuitgenome.sizer.ldo.verify import DROPOUT_DROP, simulate_ldo
from circuitgenome.sizer.spice.netlist import inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import ngspice_available, run
from circuitgenome.synthesizer import to_flat_spice
from tests.test_ldo_sizer import MIRROR_EA, RESISTOR_EA, SPEC, _circuit, _tech

#: The LDO benchmark's operating point with a phase-margin floor, so the
#: mirror-load error amplifier's bias is raised.
PM_SPEC = replace(SPEC, phase_margin_min_deg=45)


def test_the_loop_is_broken_at_the_error_amplifiers_fb_input():
    """Only the transistor gated by ``fb`` moves to ``ea_in``; an inductor
    still closes the loop at DC and a capacitor drives the input."""
    body = ["m1_input_pair net_diff1 fb net_tail net_tail nmos W=1u L=1u",
            "m2_input_pair net_gate vref net_tail net_tail nmos W=1u L=1u",
            "r2_feedback_network fb gnd! 240000"]
    assert verify._opened(body) == [
        "m1_input_pair net_diff1 ea_in net_tail net_tail nmos W=1u L=1u",
        body[1], body[2],
        f"Lbrk fb ea_in {verify._BREAK_L_H}", f"Cinj ea_in inj {verify._INJECT_C_F}",
        "Vinj inj 0 dc 0 ac 1"]


def test_benches_bias_at_the_current_the_sizer_chose(monkeypatch):
    result = size_ldo(_circuit(*MIRROR_EA), _tech(), PM_SPEC)
    assert result.ibias_a > SPEC.ibias
    decks: list[str] = []
    monkeypatch.setattr(verify, "run", lambda deck: decks.append(deck))
    simulate_ldo(to_flat_spice(_circuit(*MIRROR_EA)), result, _tech(), PM_SPEC)
    assert decks and all(f"ibias dc {result.ibias_a}" in deck for deck in decks)


# --- the benches in ngspice --------------------------------------------------

def ngspice(test):
    """Mark ``test`` ``spice`` and skip it when ngspice is not on PATH."""
    skip = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
    return pytest.mark.spice(skip(test))


@cache
def _sized(variants):
    """An LDO sized to :data:`PM_SPEC`, and its measured metrics."""
    circuit = _circuit(*variants)
    result = size_ldo(circuit, _tech(), PM_SPEC)
    return circuit, result, simulate_ldo(to_flat_spice(circuit), result, _tech(), PM_SPEC)


@ngspice
@pytest.mark.parametrize("variants", [RESISTOR_EA, MIRROR_EA], ids=["resistor", "mirror"])
def test_every_bench_measures(variants):
    _, _, measured = _sized(variants)
    assert measured["notes"] == []
    assert all(measured[k] is not None for k in measured if k != "notes")


@ngspice
@pytest.mark.parametrize("variants", [RESISTOR_EA, MIRROR_EA], ids=["resistor", "mirror"])
def test_dropout_is_where_the_output_falls_one_percent(variants):
    """At ``vin = vout + dropout`` the output sits 1 % below its value at ``vdd``."""
    circuit, result, measured = _sized(variants)
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    body = inject_sizes(body, result)

    def vout(vdd):
        deck = verify._deck(_tech(), name, ports, body, replace(PM_SPEC, vdd=vdd),
                            result.ibias_a, SPEC.iload_max, "op\nwrdata __OUT__ v(vout)", None)
        return float(run(deck)[0, -1])

    nominal = vout(SPEC.vdd)
    edge = (1 - DROPOUT_DROP) * nominal
    assert vout(edge + measured["dropout_v"]) == pytest.approx(edge, abs=1e-3)


@ngspice
@pytest.mark.parametrize("variants", [RESISTOR_EA, MIRROR_EA], ids=["resistor", "mirror"])
def test_predictions_match_the_benches(variants):
    """The sizer's predictions against the measurement, metric by metric.

    Dropout is left out: the prediction is the pass device's Vdsat at the
    design point, while a strong error amplifier pulls the gate far lower at
    dropout and regulates into triode (#392).
    """
    _, result, measured = _sized(variants)
    predicted = result.metrics
    assert predicted["loop_gain_db"] == pytest.approx(measured["loop_gain_db"], abs=2.0)
    assert predicted["phase_margin_deg"] == pytest.approx(measured["phase_margin_deg"], abs=5.0)
    assert predicted["psrr_db"] == pytest.approx(measured["psrr_db"], abs=2.0)
    for key in ("line_reg_v_per_v", "load_reg_v_per_a"):
        assert predicted[key] == pytest.approx(measured[key], rel=0.3), key
    assert predicted["iq_a"] == pytest.approx(measured["iq_a"], rel=0.05)


@ngspice
def test_docs_ldo_sizing_dropout_against_the_bench():
    """Step 6 of docs/theory/ldo_sizing.rst: the mirror-load error amplifier
    holds the output to 66 mV, below the predicted 236 mV, a 13 Ω switch at
    5 mA; the resistor-load one, at 38 dB of loop gain and 0.017 V/V of line
    regulation, is 1 % low by about 0.6 V."""
    mirror, resistor = _sized(MIRROR_EA), _sized(RESISTOR_EA)
    assert round(mirror[2]["dropout_v"] * 1e3) == 66
    assert round(mirror[2]["dropout_v"] / SPEC.iload_max) == 13
    assert round(mirror[1].metrics["dropout_v"] * 1e3) == 236
    assert round(resistor[2]["dropout_v"], 1) == 0.6
    assert round(resistor[2]["line_reg_v_per_v"], 3) == 0.017
    assert round(resistor[1].metrics["loop_gain_db"]) == 39 and \
        round(resistor[2]["loop_gain_db"]) == 38
