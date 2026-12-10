"""The comparator sizer (``sizer/comparator/``, issue #415).

``size_comparator`` sizes a StrongARM from one tail current, ``I_peak``,
bisected for the smallest that meets the delay bound.  Every device follows
from it by a rule; the timing models predict the delay, the energy per
decision and the reset time.
"""
from __future__ import annotations

import math
from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from circuitgenome.sizer import UnsupportedTechError, load_tech
from circuitgenome.sizer.comparator import (
    COMPARATOR_METRICS,
    ComparatorSpec,
    load_comparator_spec,
    size_comparator,
)
from circuitgenome.sizer.comparator.sizer import (
    DEGENERATION,
    PAIR_GM_ID,
    TAIL,
    TAIL_VDS_MIN,
    _Sizer,
    size_at,
)
from circuitgenome.sizer.comparator.timing import LatchState, delay, energy, reset_time
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import ngspice_available, run
from circuitgenome.sizer.spice.waveform import pulse_source
from circuitgenome.synthesizer import synthesize, to_flat_spice

SPEC = ComparatorSpec(vdd=3.3, vcm=1.65, overdrive_v=1e-3, f_clk=100e6, t_rise=100e-12,
                      cl=20e-15, delay_max_s=1e-9, reset_max_s=1e-9)

#: The full StrongARM: NMOS input, outputs and internal nodes reset, no buffer.
FULL_NMOS = ("strongarm_comparator", "differential_pair_nmos", "reset_outputs_and_internal_pmos")


@cache
def _tech():
    return load_tech("gf180mcu")


@cache
def _comparators():
    return tuple(synthesize(circuit_type="comparator"))


def _circuit(template, pair, reset):
    return next(c for c in _comparators() if c.topology == template
                and c.variant_map["input_pair"].name == pair
                and c.variant_map["reset"].name == reset)


# --- the spec ----------------------------------------------------------------

@pytest.mark.parametrize("change, message", [
    ({"vcm": 3.4}, "0 < vcm < vdd"),
    ({"overdrive_v": 0.0}, "positive overdrive"),
    ({"t_rise": 6e-9}, "do not fit"),
    ({"delay_max_s": 6e-9}, "must be positive and fit"),
    ({"reset_max_s": -1e-9}, "must be positive and fit"),
])
def test_an_unworkable_operating_point_is_refused(change, message):
    with pytest.raises(ValueError, match=message):
        replace(SPEC, **change)


def test_the_spec_loads_from_yaml(tmp_path):
    path = tmp_path / "spec.yaml"
    path.write_text("vdd: 3.3\nvcm: 1.65\noverdrive_v: 1.0e-3\nf_clk: 1.0e8\n"
                    "t_rise: 1.0e-10\ncl: 2.0e-14\ndelay_max_s: 1.0e-9\n")
    assert load_comparator_spec(path) == replace(SPEC, reset_max_s=None)
    path.write_text(path.read_text() + "gbw_min_hz: 1.0e6\n")
    with pytest.raises(ValueError, match="Not comparator spec fields: gbw_min_hz"):
        load_comparator_spec(path)


def test_every_metric_is_a_ceiling_on_a_spec_field():
    fields = set(ComparatorSpec.__dataclass_fields__)
    assert [(m.key, m.spec_field, m.is_min) for m in COMPARATOR_METRICS] == [
        ("delay_s", "delay_max_s", False), ("energy_j", "energy_max_j", False),
        ("reset_s", "reset_max_s", False)]
    assert {m.spec_field for m in COMPARATOR_METRICS} <= fields


# --- sizing ------------------------------------------------------------------

def test_it_needs_both_tables():
    with pytest.raises(UnsupportedTechError, match="I–V table"):
        size_comparator(_circuit(*FULL_NMOS), load_tech("sky130"), SPEC)


def test_every_comparator_meets_the_delay_and_reset_bounds():
    for circuit in _comparators():
        result = size_comparator(circuit, _tech(), SPEC)
        assert result.bias_feasible, circuit.name
        assert result.metrics["delay_s"] <= SPEC.delay_max_s, circuit.name
        assert result.metrics["reset_s"] <= SPEC.reset_max_s, circuit.name
        assert set(result.margins) == {"delay_s", "reset_s"}


def test_the_bisection_finds_the_smallest_current_fast_enough():
    circuit = _circuit(*FULL_NMOS)
    i_peak = size_comparator(circuit, _tech(), SPEC).transistors[TAIL].ids_a
    assert delay(size_at(circuit, _tech(), SPEC, i_peak)[2], SPEC) <= SPEC.delay_max_s
    assert delay(size_at(circuit, _tech(), SPEC, i_peak * 0.99)[2], SPEC) > SPEC.delay_max_s


def test_a_tighter_delay_costs_current_and_energy():
    circuit = _circuit(*FULL_NMOS)
    slow = size_comparator(circuit, _tech(), SPEC)
    fast = size_comparator(circuit, _tech(), replace(SPEC, delay_max_s=0.6e-9))
    assert fast.transistors[TAIL].ids_a > slow.transistors[TAIL].ids_a
    assert fast.metrics["energy_j"] > slow.metrics["energy_j"]


def test_an_unreachable_delay_is_a_sizing_failure():
    with pytest.raises(ValueError, match="No tail current up to 10 mA meets the 50 ps delay"):
        size_comparator(_circuit(*FULL_NMOS), _tech(), replace(SPEC, delay_max_s=50e-12))


@pytest.mark.parametrize("pair, reset, vcm", [
    ("differential_pair_nmos", "reset_outputs_pmos", 0.7),
    ("differential_pair_pmos", "reset_outputs_nmos", 2.5),
])
def test_no_headroom_for_the_tail_switch_is_bias_infeasible(pair, reset, vcm):
    """An NMOS pair needs vcm above its Vgs, a PMOS pair vcm below vdd − Vgs."""
    result = size_comparator(_circuit("strongarm_comparator", pair, reset), _tech(),
                             replace(SPEC, vcm=vcm))
    assert not result.bias_feasible and not result.transistors
    assert f"under the {TAIL_VDS_MIN * 1e3:.0f} mV it needs" in result.warnings[0]


def test_the_pmos_input_strongarm_is_the_mirror_image():
    circuit = _circuit("strongarm_comparator", "differential_pair_pmos",
                       "reset_outputs_and_internal_nmos")
    sizer = _Sizer(circuit, _tech(), SPEC)
    assert (sizer.pair_type, sizer.top_type) == ("pmos", "nmos")
    assert sizer.stack == ("mp1_latch", "mp2_latch") and sizer.top == ("mn1_latch", "mn2_latch")
    tail = size_comparator(circuit, _tech(), SPEC).transistors[TAIL]
    assert tail.vgs_v == -SPEC.vdd


def test_a_degenerated_pair_gets_its_resistors():
    circuit = _circuit("strongarm_comparator", "differential_pair_nmos_degenerated",
                       "reset_outputs_pmos")
    result = size_comparator(circuit, _tech(), SPEC)
    i_peak = result.transistors[TAIL].ids_a
    r = DEGENERATION / (PAIR_GM_ID * i_peak / 2)
    assert result.resistors == pytest.approx({"r1_input_pair": r, "r2_input_pair": r})


def test_without_a_reset_bound_the_reset_takes_a_tenth_of_the_half_period():
    result = size_comparator(_circuit(*FULL_NMOS), _tech(), replace(SPEC, reset_max_s=None))
    assert result.metrics["reset_s"] <= 0.1 * SPEC.half_period
    assert "reset_s" not in result.margins


def test_the_buffered_template_sizes_its_inverters():
    circuit = _circuit("strongarm_comparator_buffered", "differential_pair_nmos",
                       "reset_outputs_pmos")
    transistors = size_comparator(circuit, _tech(), SPEC).transistors
    assert {"mp1_output_buffer", "mn1_output_buffer", "mp2_output_buffer",
            "mn2_output_buffer"} <= transistors.keys()
    # Holes are slower: the PMOS is wider for the same on-current.
    assert transistors["mp1_output_buffer"].w_um > 2 * transistors["mn1_output_buffer"].w_um


# --- the timing models ---------------------------------------------------------

STATE = LatchState(i_peak=100e-6, c_p=10e-15, c_x=30e-15, gm_pair=700e-6, gm_latch=600e-6,
                   vth_stack=0.5, vth_top=0.7, resets_internal=True, r_reset_x=10e3,
                   r_reset_p=20e3, buffer_on_current=None)


def test_the_delay_is_the_four_steps():
    t1, t2 = 10e-15 * 0.5 / 50e-6, 30e-15 * 0.7 / 50e-6
    dv0 = (700e-6 / 50e-6) * 0.7 * 1e-3
    t3 = 30e-15 / 600e-6 * math.log(1.65 / dv0)
    assert delay(STATE, SPEC) == pytest.approx(t1 + t2 + t3)
    no_internal = replace(STATE, resets_internal=False)
    assert delay(no_internal, SPEC) == pytest.approx(t2 + t3)
    buffered = replace(STATE, buffer_on_current=200e-6)
    assert delay(buffered, SPEC) == pytest.approx(t1 + t2 + t3 + 20e-15 * 1.65 / 200e-6)


def test_the_energy_is_what_the_reset_puts_back():
    vdd = SPEC.vdd
    assert energy(STATE, SPEC) == pytest.approx(
        30e-15 * vdd * (vdd + 0.7) + 10e-15 * vdd * (vdd + 0.5))
    assert energy(replace(STATE, resets_internal=False), SPEC) == pytest.approx(
        30e-15 * vdd * (vdd + 0.7) + 10e-15 * vdd * (vdd - 0.5))


def test_the_reset_time_is_the_slowest_node():
    ln10 = math.log(10)
    assert reset_time(STATE, SPEC) == pytest.approx(max(10e3 * 30e-15, 20e3 * 10e-15) * ln10)
    buffered = replace(STATE, r_reset_p=None, buffer_on_current=200e-6)
    assert reset_time(buffered, SPEC) == pytest.approx(
        10e3 * 30e-15 * math.log(2) + 20e-15 * 0.9 * SPEC.vdd / 200e-6)


def test_docs_comparator_sizing_worked_example():
    """Every number ``docs/theory/comparator_sizing.rst`` quotes."""
    circuit = _circuit(*FULL_NMOS)
    sizer = _Sizer(circuit, _tech(), SPEC)
    assert (round(sizer.vth_stack, 3), round(sizer.vth_top, 3),
            round(sizer.model.lut.vgs("nmos", PAIR_GM_ID, sizer.l_um), 3),
            round(sizer.tail_vds(1e-5), 1)) == (0.485, 0.705, 0.652, 1.0)
    result = size_comparator(circuit, _tech(), SPEC)
    t = result.transistors
    i_peak = t[TAIL].ids_a
    assert round(i_peak * 1e6, 1) == 72.9
    assert (round(t["m1_input_pair"].w_um, 1), round(t["mn1_latch"].w_um, 2),
            round(t["mp1_latch"].w_um, 2), t[TAIL].w_um, t["m3_reset"].w_um,
            round(t["m1_reset"].w_um, 2)) == (13.7, 1.94, 5.06, 0.22, 0.22, 0.30)
    state = size_at(circuit, _tech(), SPEC, i_peak)[2]
    half = i_peak / 2
    a_v = state.gm_pair / half * state.vth_top
    tau = state.c_x / state.gm_latch
    assert (round(state.c_p * 1e15, 1), round(state.c_x * 1e15, 1)) == (8.1, 28.7)
    assert (round(state.c_p * state.vth_stack / half * 1e12),
            round(state.c_x * state.vth_top / half * 1e12), round(a_v, 1),
            round(tau * 1e12, 1), round(tau * math.log(1.65 / (a_v * 1e-3)) * 1e12)) == \
        (108, 556, 9.9, 65.7, 336)
    m = result.metrics
    assert (round(m["delay_s"] * 1e9, 2), round(m["energy_j"] * 1e15),
            round(m["reset_s"] * 1e12)) == (1.0, 481, 988)


# --- in ngspice ----------------------------------------------------------------

@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.parametrize("pair, reset", [
    ("differential_pair_nmos", "reset_outputs_and_internal_pmos"),
    ("differential_pair_pmos", "reset_outputs_and_internal_nmos"),
])
def test_a_sized_full_strongarm_decides_by_the_input_sign(pair, reset):
    """At the spec's 1 mV overdrive, both signs: the outputs split the input's
    way by the end of the evaluation phase.  (The benches come in #416.)"""
    circuit = _circuit("strongarm_comparator", pair, reset)
    result = size_comparator(circuit, _tech(), SPEC)
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    body = inject_sizes(body, result)
    evaluates_high = pair == "differential_pair_nmos"
    low, high = (0.0, SPEC.vdd) if evaluates_high else (SPEC.vdd, 0.0)
    period, start = 1 / SPEC.f_clk, 1e-9
    netmap = {"clk": "clk", "inp": "inp", "inn": "inn", "outp": "outp", "outn": "outn",
              "vdd!": "vdd", "gnd!": "0"}
    for sign in (+1, -1):
        vdiff = sign * SPEC.overdrive_v
        deck = (dut(_tech(), name, body).replace("__PORTS__", " ".join(ports))
                + f"Vsup vdd 0 dc {SPEC.vdd}\n"
                + pulse_source("Vclk", "clk", low, high, period, SPEC.t_rise, start)
                + f"\nVp inp 0 dc {SPEC.vcm + vdiff / 2}\nVn inn 0 dc {SPEC.vcm - vdiff / 2}\n"
                + f"Cp outp 0 {SPEC.cl}\nCn outn 0 {SPEC.cl}\n"
                + f"Xdut {' '.join(netmap[p] for p in ports)} {name}\n"
                + f".options reltol=1e-4\n.control\ntran 5p {start + period}\n"
                + "wrdata __OUT__ v(outp) v(outn)\n.endc\n.end\n")
        table = run(deck)
        decided = float(np.interp(start + period / 2 - 0.2e-9, table[:, 0],
                                  table[:, 1] - table[:, 3]))
        assert sign * decided > 0.9 * SPEC.vdd, (sign, decided)
