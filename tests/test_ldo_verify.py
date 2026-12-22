"""The LDO's ngspice benches (issue #390), and the sizer's predictions against them.

Each bench is checked on two LDOs sized by ``size_ldo`` on GF180: an NMOS
pair into a resistor load, and into a PMOS mirror (whose bias current the
sizer raises to meet a 45° phase margin).
"""
from __future__ import annotations

import re
from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.devices.gmid_lut import GmIdLut
from circuitgenome.sizer.devices.gmid_model import GmIdModel
from circuitgenome.sizer.ldo import LDO_METRICS, load_ldo_spec, size_ldo
from circuitgenome.sizer.ldo.error_amp import gate_level
from circuitgenome.sizer.ldo.loop import loop_readings, quiescent_levels
from circuitgenome.sizer.devices.device_model import sized_transistor
from circuitgenome.sizer.ldo.pass_device import PASS_REF, at_load, pass_current
from circuitgenome.sizer.ldo.reach import resistor_load_reach
from circuitgenome.sizer.opamp.gmid.intent import intent_for_tech
from circuitgenome.sizer.models import normalized_margins
from circuitgenome.sizer.ldo import verify
from circuitgenome.sizer.ldo.verify import (
    DROPOUT_DROP,
    LOAD_STEP_EDGE_S,
    LOAD_STEP_EDGE_WINDOW_FRACTION,
    LOAD_STEP_WINDOWS,
    simulate_ldo,
)
from circuitgenome.sizer.spice.netlist import dev_prefix, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import ngspice_available, run, run_capture
from circuitgenome.synthesizer import synthesize, to_flat_spice
from tests.test_ldo_two_stage import MIRROR as TWO_STAGE_MIRROR
from tests.test_ldo_two_stage import WITH_RESISTOR
from tests.test_ldo_two_stage import _circuit as two_stage
from tests.test_ldo_sizer import (
    BUFFERED,
    MIRROR_EA,
    PMOS_CASCODE_EA,
    RESISTOR_EA,
    SPEC,
    _circuit,
    _tech,
)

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


def test_an_ldo_without_a_vin_port_is_benched_from_vdd_alone(monkeypatch):
    """A PMOS pass device draws from the one supply net.  Driven at ``vaux``,
    that net would give the pass device another input than the spec's."""
    with_vaux = replace(SPEC, vaux=SPEC.vdd + 1.0)
    result = size_ldo(_circuit(*MIRROR_EA), _tech(), with_vaux)
    decks: list[str] = []
    monkeypatch.setattr(verify, "run", lambda deck: decks.append(deck))
    monkeypatch.setattr(verify, "run_capture", lambda deck: decks.append(deck))
    simulate_ldo(to_flat_spice(_circuit(*MIRROR_EA)), result, _tech(), with_vaux)
    assert decks and all(f"Vsup vdd 0 dc {SPEC.vdd}" in deck and "Vin " not in deck
                         for deck in decks)


def _load_step_with(monkeypatch, vout_after):
    """The load-step bench's deck and reading when ngspice returns ``vout``
    at 1.8 V before the step and ``vout_after`` from the step on."""
    decks = []

    def fake_run(deck):
        decks.append(deck)
        t = np.linspace(0.0, 1.9e-3, 9501)                 # 0.2 µs apart
        return np.column_stack([t, np.where(t < 18.036e-6, 1.8, vout_after(t))])

    monkeypatch.setattr(verify, "run", fake_run)
    droop = verify._load_step(_tech(), "ldo", ["vout"], [], SPEC, SPEC.ibias, None)
    return decks[0], droop


def test_the_load_steps_from_the_lightest_to_the_heaviest_and_stays_there(monkeypatch):
    """The window is five times cl·vout/Δiload = 1.8036 ms, and the step
    starts a hundredth of it in; the droop is the dip below the level before."""
    deck, droop = _load_step_with(   # a 12 mV dip, deepest 0.5 ms in
        monkeypatch, lambda t: 1.8 - 0.012 * np.exp(-((t - 5e-4) / 1e-4) ** 2))
    window = LOAD_STEP_WINDOWS * SPEC.cl * SPEC.vout / (SPEC.iload_max - SPEC.iload_min)
    assert window == pytest.approx(1.8036e-3, rel=1e-4)
    assert f"Iload vout 0 PULSE(1e-05 0.005 {window / 100:g} {LOAD_STEP_EDGE_S:g} " in deck
    assert "Iload vout 0 dc" not in deck
    assert f"tran {window / 4000:g} {1.01 * window:g} 0 {window / 4000:g}" in deck
    assert droop == pytest.approx(0.012, rel=1e-4)


@pytest.mark.parametrize("cl, edge_s", [(1e-6, 100e-9), (100e-12, 0.18036e-9),
                                        (10e-12, 0.018036e-9)])
def test_the_load_steps_edge_is_short_beside_the_window_on_any_capacitor(
        monkeypatch, cl, edge_s):
    """Against 1 µF the edge is 100 ns of a 1.8 ms window.  On 100 pF the
    window is 180 ns, and a 100 ns edge would have the load still rising for
    more than half of it; on 10 pF it would not fit the pulse at all.  There
    the edge is a thousandth of the window."""
    decks = []
    monkeypatch.setattr(verify, "run", lambda deck: decks.append(deck))
    spec = replace(SPEC, cl=cl)
    assert verify._load_step(_tech(), "ldo", ["vout"], [], spec, spec.ibias, None) is None
    window = LOAD_STEP_WINDOWS * cl * SPEC.vout / (SPEC.iload_max - SPEC.iload_min)
    edge = min(LOAD_STEP_EDGE_S, LOAD_STEP_EDGE_WINDOW_FRACTION * window)
    assert edge == pytest.approx(edge_s, rel=1e-4)
    assert f"PULSE(1e-05 0.005 {window / 100:g} {edge:g} {edge:g} " in decks[0]


def test_an_output_that_never_dips_has_no_droop(monkeypatch):
    assert _load_step_with(monkeypatch, lambda t: np.full_like(t, 1.801))[1] == 0.0


def test_a_run_that_stops_before_the_step_has_no_droop_reading(monkeypatch):
    """ngspice can give up early and still write what it had: a table that
    ends before the load steps says nothing about the droop."""
    early = np.linspace(0.0, 10e-6, 51)                 # the step starts at 18 µs
    monkeypatch.setattr(verify, "run", lambda deck: np.column_stack(
        [early, np.full_like(early, 1.8)]))
    assert verify._load_step(_tech(), "ldo", ["vout"], [], SPEC, SPEC.ibias, None) is None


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
def test_dropout_is_where_the_output_leaves_its_band(variants):
    """At ``vin = vout + dropout`` the output sits on the edge of its 1 % band
    around its value at ``vdd``: here the lower edge, as the pass device runs
    out of drive."""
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
    """The sizer's predictions against the measurement, metric by metric."""
    _, result, measured = _sized(variants)
    predicted = result.metrics
    assert predicted["loop_gain_db"] == pytest.approx(measured["loop_gain_db"], abs=2.0)
    assert predicted["phase_margin_deg"] == pytest.approx(measured["phase_margin_deg"], abs=2.0)
    assert predicted["psrr_db"] == pytest.approx(measured["psrr_db"], abs=2.0)
    for key in ("line_reg_v_per_v", "load_reg_v_per_a"):
        assert predicted[key] == pytest.approx(measured[key], rel=0.3), key
    assert predicted["iq_a"] == pytest.approx(measured["iq_a"], rel=0.05)
    assert predicted["droop_v"] == pytest.approx(measured["droop_v"], rel=0.25)
    assert predicted["dropout_v"] == pytest.approx(measured["dropout_v"], abs=0.03)


@ngspice
def test_docs_ldo_sizing_dropout_against_the_bench():
    """Step 7 of docs/theory/ldo_sizing.rst: the mirror-load error amplifier
    holds the output to 65 mV, predicted 63 mV, well below the pass device's
    236 mV ``Vdsat``: a 13 Ω switch at 5 mA; the resistor-load one, at 38 dB
    of loop gain and 0.017 V/V of line regulation, is 1 % low by about
    0.6 V, as predicted."""
    mirror, resistor = _sized(MIRROR_EA), _sized(RESISTOR_EA)
    assert round(mirror[2]["dropout_v"] * 1e3) == 65
    assert round(mirror[2]["dropout_v"] / SPEC.iload_max) == 13
    assert round(mirror[1].metrics["dropout_v"] * 1e3) == 63
    assert round(abs(mirror[1].transistors[PASS_REF].vds_sat_v) * 1e3) == 236
    assert round(resistor[2]["dropout_v"], 1) == round(resistor[1].metrics["dropout_v"], 1) == 0.6
    assert round(resistor[2]["line_reg_v_per_v"], 3) == 0.017
    assert round(resistor[1].metrics["loop_gain_db"]) == 39 and \
        round(resistor[2]["loop_gain_db"]) == 38


@ngspice
def test_docs_ldo_sizing_load_step_against_the_bench():
    """Step 6 of docs/theory/ldo_sizing.rst: ngspice's droop for the
    mirror-load and the resistor-load error amplifier, and the bench's
    window."""
    assert round(_sized(MIRROR_EA)[2]["droop_v"] * 1e3, 1) == 9.7
    assert round(_sized(RESISTOR_EA)[2]["droop_v"] * 1e3) == 187
    assert (LOAD_STEP_WINDOWS, LOAD_STEP_EDGE_S) == (5.0, 100e-9)
    assert round(LOAD_STEP_WINDOWS * SPEC.cl * SPEC.vout
                 / (SPEC.iload_max - SPEC.iload_min) * 1e3, 1) == 1.8


@ngspice
def test_docs_ldo_sizing_buffered_cascode_against_the_bench():
    """"The buffered pass gate" in docs/theory/ldo_sizing.rst: behind the
    buffer a cascode error amplifier keeps its loop gain and gains 30° of
    phase margin over the unbuffered cascode's 6°, still short of 45°; the
    model reads the margin 1° high."""
    circuit = _circuit(*PMOS_CASCODE_EA, BUFFERED)
    result = size_ldo(circuit, _tech(), SPEC)
    measured = simulate_ldo(to_flat_spice(circuit), result, _tech(), SPEC)
    assert measured["notes"] == []
    assert (round(measured["loop_gain_db"]), round(measured["phase_margin_deg"]),
            round(measured["droop_v"] * 1e3, 1)) == (107, 38, 0.9)
    assert round(result.metrics["phase_margin_deg"] - measured["phase_margin_deg"]) == 1
    assert result.metrics["loop_gain_db"] == pytest.approx(measured["loop_gain_db"], abs=2.0)
    assert result.metrics["iq_a"] == pytest.approx(measured["iq_a"], rel=0.05)
    plain = _circuit("differential_pair_nmos",
                     "folded_cascode_load_nmos_input_single_output",
                     "current_mirror_tail_nmos")
    unbuffered = simulate_ldo(to_flat_spice(plain), size_ldo(plain, _tech(), SPEC),
                              _tech(), SPEC)
    assert round(unbuffered["phase_margin_deg"], 1) == 6.3


@ngspice
def test_docs_ldo_sizing_sky130_example():
    """docs/theory/ldo_sizing.rst, "On sky130": the two-stage LDO with an
    NMOS pair into a PMOS mirror, a PMOS second stage and a nulling resistor,
    on the sky130 benchmark."""
    tech, spec = load_tech("sky130"), load_ldo_spec("examples/ldo_specs/spec_sky130.yaml")
    assert (spec.vdd, spec.vref, spec.vout) == (1.8, 0.9, 1.2)
    circuit = two_stage(*TWO_STAGE_MIRROR, WITH_RESISTOR)
    result = size_ldo(circuit, tech, spec)
    measured = simulate_ldo(to_flat_spice(circuit), result, tech, spec)
    p = result.metrics
    assert (round(p["phase_margin_deg"], 1), round(p["loop_gain_db"], 1),
            round(p["droop_v"] * 1e3, 1), round(p["iq_a"] * 1e6), round(p["dropout_v"] * 1e3)) == \
        (72.3, 67.7, 6.4, 165, 200)
    assert (round(measured["phase_margin_deg"], 1), round(measured["loop_gain_db"], 1),
            round(measured["droop_v"] * 1e3, 1), round(measured["iq_a"] * 1e6),
            round(measured["dropout_v"] * 1e3)) == (66.7, 68.3, 9.7, 156, 172)
    assert all(m >= 0 for m in normalized_margins(measured, spec, LDO_METRICS).values())


@ngspice
def test_docs_ldo_sizing_dropout_where_the_error_amp_runs_out():
    """docs/theory/ldo_sizing.rst, "The buffered pass gate": as the one supply
    falls, the PMOS-input folded cascode loses its headroom before the pass
    device runs out of drive, and the output rises out of its band (#483)."""
    circuit = _circuit(*PMOS_CASCODE_EA, BUFFERED)
    spec = load_ldo_spec("examples/ldo_specs/spec_gf180.yaml")
    result = size_ldo(circuit, _tech(), spec)
    measured = simulate_ldo(to_flat_spice(circuit), result, _tech(), spec)
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    body = inject_sizes(body, result)

    def vout(vdd):
        deck = verify._deck(_tech(), name, ports, body, replace(spec, vdd=vdd),
                            result.ibias_a, spec.iload_max, "op\nwrdata __OUT__ v(vout)", None)
        return float(run(deck)[0, -1])

    nominal = vout(spec.vdd)
    edge = (1 + DROPOUT_DROP) * nominal
    assert vout(edge + measured["dropout_v"]) == pytest.approx(edge, abs=1e-3)
    assert (round(result.metrics["dropout_v"] * 1e3), round(measured["dropout_v"] * 1e3)) == \
        (606, 646)


@ngspice
def test_docs_ldo_sizing_output_error_against_the_bench():
    """docs/theory/ldo_sizing.rst, "The output's DC level": the two-stage LDO
    with a PMOS mirror and with a resistor load in its first stage, predicted
    and measured on the LDO benchmark (#482)."""
    spec = load_ldo_spec("examples/ldo_specs/spec_gf180.yaml")
    resistor_load = ("differential_pair_nmos", "resistor_load_vdd", "current_mirror_tail_nmos",
                     "common_source_pmos")
    rows = []
    for variants in (TWO_STAGE_MIRROR, resistor_load):
        circuit = two_stage(*variants, WITH_RESISTOR)
        result = size_ldo(circuit, _tech(), spec)
        measured = simulate_ldo(to_flat_spice(circuit), result, _tech(), spec)
        rows.append((round(result.metrics["vout_error_v"] * 1e3, 1),
                     round(measured["vout_error_v"] * 1e3, 1)))
    assert spec.vout_error_max_v == 0.018
    assert rows == [(2.7, 3.1), (180.0, 164.4)]


@ngspice
def test_docs_ldo_sizing_sky130_light_load_gate():
    """docs/theory/ldo_sizing.rst, "On sky130": the pass gate's light-load
    level on the two-stage example.  Read from the gm/Id table it is 0.24 V
    off, across the PMOS table's subthreshold hump; read from the I–V table
    it is within 10 mV of ngspice (#476)."""
    tech, spec = load_tech("sky130"), load_ldo_spec("examples/ldo_specs/spec_sky130.yaml")
    circuit = two_stage(*TWO_STAGE_MIRROR, WITH_RESISTOR)
    result = size_ldo(circuit, tech, spec)
    model = GmIdModel(tech, GmIdLut(tech.gmid_lut), intent_for_tech(tech.name).role_policy())
    p = result.transistors[PASS_REF]
    hump = [model.lut.id_per_w("pmos", gm_id, p.l_um) * 1e9 for gm_id in (15.0, 15.5)]
    light_density = pass_current(spec, spec.iload_min) / p.w_um * 1e9
    assert (round(hump[0]), round(light_density), round(hump[1], 1)) == (748, 37, 1.4)
    from_gm_id_table = spec.vdd - abs(at_load(model, p, pass_current(spec, spec.iload_min)).vgs_v)
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    out = run_capture(verify._deck(tech, name, ports, inject_sizes(body, result), spec,
                                   result.ibias_a, spec.iload_min, "op\nprint v(xdut.net_gate)",
                                   None))
    measured = float(re.search(r"v\(xdut\.net_gate\) = ([-\d.e+]+)", out).group(1))
    assert (round(from_gm_id_table, 2), round(gate_level(model, p, spec.vdd, spec.iload_min, spec), 2),
            round(measured, 2)) == (1.52, 1.28, 1.27)


@ngspice
def test_docs_ldo_sizing_sky130_light_load():
    """docs/theory/ldo_sizing.rst, "On sky130": the PMOS-input LDO with a
    resistor load and a mirror tail cannot lift the pass gate to its
    light-load level.  The sizer's settled reach and ngspice agree on how far
    it gets, and the sizer turns it away (#476)."""
    tech, spec = load_tech("sky130"), load_ldo_spec("examples/ldo_specs/spec_sky130.yaml")
    circuit = _circuit("differential_pair_pmos", "resistor_load_gnd", "current_mirror_tail_pmos")
    result = size_ldo(circuit, tech, spec)
    assert not result.bias_feasible
    assert result.warnings[-1] == ("the error amplifier's output reaches only 1.05 V, below the "
                                   "1.28 V that turns the pass device down to iload_min")
    reach = resistor_load_reach(circuit, result.transistors, result.resistors, spec, tech)
    model = GmIdModel(tech, GmIdLut(tech.gmid_lut), intent_for_tech(tech.name).role_policy())
    p = result.transistors[PASS_REF]
    light = {**result.transistors, PASS_REF: at_load(model, p, pass_current(spec, spec.iload_min))}
    gate = gate_level(model, p, spec.vdd, spec.iload_min, spec)
    tail = quiescent_levels(circuit, model, light, result.resistors, spec, gate)["net_tail"]
    tail_sat = abs(result.transistors["m1_tail_current"].vds_sat_v)
    assert (round((spec.vdd - tail - tail_sat) * 1e3), round(gate, 2), round(reach, 2)) == \
        (9, 1.28, 1.05)
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    body = inject_sizes(body, result)
    out = run_capture(verify._deck(tech, name, ports, body, spec, result.ibias_a,
                                   spec.iload_min, "op\nprint v(xdut.net_tail) v(xdut.net_gate) v(vout)",
                                   None))
    measured = dict(re.findall(r"v\((?:xdut\.)?(\w+)\) = ([-\d.e+]+)", out))
    assert (round((float(measured["net_tail"]) - tail) * 1e3), round(float(measured["net_gate"]), 2),
            round(float(measured["vout"]), 2)) == (44, 1.05, 1.79)


@ngspice
def test_docs_ldo_sizing_nmos_pass_against_the_bench():
    """docs/theory/ldo_sizing.rst, "The NMOS pass device": three error
    amplifiers in front of an NMOS follower, predicted and measured."""
    spec = load_ldo_spec("examples/ldo_specs/spec_gf180_nmos.yaml")
    folded = ("differential_pair_nmos", "folded_cascode_load_nmos_input_single_output",
              "current_mirror_tail_nmos")
    rows = []
    for variants in (MIRROR_EA, RESISTOR_EA, folded):
        circuit = _circuit(*variants, "ldo_one_stage_ea_nmos_pass")
        result = size_ldo(circuit, _tech(), spec)
        measured = simulate_ldo(to_flat_spice(circuit), result, _tech(), spec)
        assert measured["notes"] == []
        rows.append(tuple((round(m["loop_gain_db"], 1), round(m["phase_margin_deg"], 1),
                           round(m["iq_a"] * 1e6)) for m in (result.metrics, measured)))
    assert rows == [((38.2, 69.8, 105), (37.7, 70.0, 106)),
                    ((13.6, 101.3, 105), (12.4, 103.6, 107)),
                    ((75.8, 6.8, 165), (72.9, 6.6, 168))]


@ngspice
def test_docs_ldo_sizing_sky130_starved_tail():
    """docs/theory/ldo_sizing.rst, "On sky130": the worked two-stage LDO's
    tail source has 53 mV across it and delivers 72 % of its current; read at
    that current, the model's phase margin falls from 72.3° to 70.0°, and the
    0.46 µm-wide input pair's gm is still read 14 % high (#481)."""
    tech, spec = load_tech("sky130"), load_ldo_spec("examples/ldo_specs/spec_sky130.yaml")
    circuit = two_stage(*TWO_STAGE_MIRROR, WITH_RESISTOR)
    result = size_ldo(circuit, tech, spec)
    tail, pair = result.transistors["m2_tail_current"], ("m1_input_pair", "m2_input_pair")
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    body = inject_sizes(body, result)
    probes = [f"{dev_prefix(tech, 'm2_tail_current', 'nmos')}[vds]",
              *(f"{dev_prefix(tech, ref, 'nmos')}[id]" for ref in pair),
              f"{dev_prefix(tech, pair[0], 'nmos')}[gm]"]
    out = run_capture(verify._deck(tech, name, ports, body, spec, result.ibias_a,
                                   spec.iload_max, "op\nprint " + " ".join(probes), None))
    values = [float(v) for v in re.findall(r"= ([-\d.e+]+)", out)][-4:]
    gm_measured = values.pop()
    delivered = sum(abs(i) * result.transistors[ref].fingers
                    for ref, i in zip(pair, values[1:])) / tail.ids_a
    assert (round(values[0] * 1e3), round(delivered, 2)) == (53, 0.72)
    model = GmIdModel(tech, GmIdLut(tech.gmid_lut), intent_for_tech(tech.name).role_policy())
    devices = dict(circuit.devices)
    p = result.transistors[PASS_REF]
    margins = []
    for iload in (spec.iload_min, spec.iload_max):
        sizing = {**result.transistors, PASS_REF: at_load(model, p, pass_current(spec, iload))}
        for ref, s in result.transistors.items():
            if ref.endswith(("_input_pair", "_load")):
                sizing[ref] = replace(sized_transistor(model, ref, devices[ref].type, s.w_um,
                                                       s.l_um, s.ids_a * delivered),
                                      fingers=s.fingers)
        margins.append(loop_readings(circuit, model, sizing, result.resistors, spec,
                                     gate_level(model, p, spec.vdd, iload, spec),
                                     result.capacitors)["phase_margin_deg"])
    assert (round(result.metrics["phase_margin_deg"], 1), round(min(margins), 1)) == (72.3, 70.0)
    m1 = result.transistors[pair[0]]
    pair_current = abs(values[1])
    gm_read = model.lut.gm_id_from_idw("nmos", pair_current / m1.w_um * m1.fingers, m1.l_um) * pair_current
    assert (round(m1.w_um / m1.fingers, 2), round(gm_read / gm_measured, 2)) == (0.46, 1.14)


@ngspice
def test_docs_ldo_sizing_two_stage_nmos_pass_against_the_bench():
    """docs/theory/ldo_sizing.rst, "The NMOS pass device": the two-stage
    error amplifier in front of the follower (#478)."""
    spec = load_ldo_spec("examples/ldo_specs/spec_gf180_nmos.yaml")
    slots = ("input_pair", "load", "tail_current", "second_stage", "compensation")
    circuit = next(c for c in synthesize({"topology": "ldo_two_stage_ea_nmos_pass"},
                                         circuit_type="ldo")
                   if tuple(c.variant_map[s].name for s in slots)
                   == (*TWO_STAGE_MIRROR, WITH_RESISTOR))
    result = size_ldo(circuit, _tech(), spec)
    measured = simulate_ldo(to_flat_spice(circuit), result, _tech(), spec)
    assert measured["notes"] == []
    rows = [(round(m["phase_margin_deg"], 1), round(m["loop_gain_db"], 1),
             round(m["droop_v"] * 1e3, 1), round(m["iq_a"] * 1e6))
            for m in (result.metrics, measured)]
    assert rows == [(73.1, 72.2, 4.8, 165), (72.9, 69.5, 5.3, 168)]
    assert all(m >= 0 for m in normalized_margins(measured, spec, LDO_METRICS).values())

