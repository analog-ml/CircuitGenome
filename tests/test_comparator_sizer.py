"""The comparator sizer (``sizer/comparator/``, issues #415 and #424).

``size_comparator`` sizes a StrongARM from one tail current, ``I_peak``,
bisected for the smallest that meets the delay bound.  Every device follows
from it by a rule; the timing models predict the delay, the energy per
decision and the reset time, and the offset model the spread of the
input-referred offset over device mismatch.
"""
from __future__ import annotations

import math
from dataclasses import replace
from functools import cache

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
    I_PEAK_RANGE,
    LATCH_OFFSET_SHARE,
    PAIR_GM_ID,
    TAIL,
    TAIL_VDS_MIN,
    _Sizer,
    size_at,
)
from circuitgenome.sizer.comparator.timing import (
    LatchState,
    delay,
    energy,
    integration_gain,
    integration_noise_sigma,
    integration_time,
    latch_offset_sigma,
    noise_sigma,
    offset_sigma,
    reset_time,
)
from circuitgenome.sizer.devices.thermal_noise import NOISE_GAMMA, THERMAL_ENERGY_J
from circuitgenome.sizer.models import MosfetParams
from circuitgenome.synthesizer import synthesize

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
    ({"offset_max_v": 0.0}, "offset_max_v = 0.0 V must be positive"),
    ({"input_cm_min_v": 1.8}, "range 1.8 V to 1.65 V must hold vcm = 1.65 V"),
    ({"input_cm_max_v": 1.5}, "range 1.65 V to 1.5 V must hold vcm = 1.65 V"),
    ({"kickback_max_c": 0.0}, "kickback_max_c = 0.0 C must be positive"),
    ({"noise_max_v": 0.0}, "noise_max_v = 0.0 V must be positive"),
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


def test_every_metric_names_its_spec_field_and_which_way_it_bounds():
    """All ceilings but the highest input common mode, which is a floor."""
    fields = set(ComparatorSpec.__dataclass_fields__)
    assert [(m.key, m.spec_field, m.is_min) for m in COMPARATOR_METRICS] == [
        ("delay_s", "delay_max_s", False), ("energy_j", "energy_max_j", False),
        ("reset_s", "reset_max_s", False), ("offset_sigma_v", "offset_max_v", False),
        ("input_cm_min_v", "input_cm_min_v", False),
        ("input_cm_max_v", "input_cm_max_v", True),
        ("kickback_c", "kickback_max_c", False),
        ("noise_sigma_v", "noise_max_v", False)]
    assert {m.spec_field for m in COMPARATOR_METRICS} <= fields


# --- sizing ------------------------------------------------------------------

def test_it_needs_both_tables():
    with pytest.raises(UnsupportedTechError, match="I–V table"):
        size_comparator(_circuit(*FULL_NMOS), load_tech("sky130"), SPEC)


def test_it_needs_mismatch_coefficients():
    unmatched = replace(_tech(), nmos=MosfetParams())
    with pytest.raises(UnsupportedTechError, match="mismatch coefficients"):
        size_comparator(_circuit(*FULL_NMOS), unmatched, SPEC)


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


def test_a_delay_the_smallest_current_meets_gets_the_smallest_current():
    slow_clock = replace(SPEC, f_clk=100e3, delay_max_s=100e-9, reset_max_s=None)
    result = size_comparator(_circuit(*FULL_NMOS), _tech(), slow_clock)
    assert result.transistors[TAIL].ids_a == I_PEAK_RANGE[0]
    assert result.metrics["delay_s"] <= slow_clock.delay_max_s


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


# --- sizing to an offset bound -------------------------------------------------

OFFSET_SPEC = replace(SPEC, offset_max_v=5e-3)


def test_every_comparator_meets_an_offset_bound_and_still_the_delay():
    for circuit in _comparators():
        result = size_comparator(circuit, _tech(), OFFSET_SPEC)
        assert result.metrics["offset_sigma_v"] <= OFFSET_SPEC.offset_max_v, circuit.name
        assert result.metrics["delay_s"] <= SPEC.delay_max_s, circuit.name
        assert result.margins["offset_sigma_v"] >= 0


def test_an_offset_bound_widens_the_input_pair_and_the_latch_to_their_shares():
    """The pair may take √(1 − share) of the bound; each latch pair
    A_v·√(share/2) of it, with A_v read before widening.  A device is as wide
    as its share needs, rounded up to the grid, unless the rules already make
    it wider."""
    circuit = _circuit("strongarm_comparator_buffered", "differential_pair_nmos",
                       "reset_outputs_and_internal_pmos")
    tech = _tech()
    i_peak = size_comparator(circuit, tech, OFFSET_SPEC).transistors[TAIL].ids_a
    free = size_at(circuit, tech, SPEC, i_peak)
    bounded = size_at(circuit, tech, OFFSET_SPEC, i_peak)
    bound, step = OFFSET_SPEC.offset_max_v, tech.width.step
    latch_sigma = bound * integration_gain(free[2]) * math.sqrt(LATCH_OFFSET_SHARE / 2)
    for ref, rule, sigma in (
            ("m1_input_pair", tech.nmos.mismatch, bound * math.sqrt(1 - LATCH_OFFSET_SHARE)),
            ("mn1_latch", tech.nmos.mismatch, latch_sigma),
            ("mp1_latch", tech.pmos.mismatch, latch_sigma)):
        for_share = math.ceil(rule.width_for_sigma(sigma, 0.28) / step) * step
        assert bounded[0][ref].w_um == pytest.approx(max(free[0][ref].w_um, for_share))
    assert bounded[0]["m1_input_pair"].w_um > 4 * free[0]["m1_input_pair"].w_um
    assert bounded[0]["mn1_latch"].w_um > free[0]["mn1_latch"].w_um
    assert bounded[2].sigma_pair == pytest.approx(
        tech.nmos.mismatch.sigma_delta_vth(bounded[0]["m1_input_pair"].w_um, 0.28))
    assert integration_gain(bounded[2]) >= integration_gain(free[2])
    assert offset_sigma(bounded[2]) <= bound < offset_sigma(free[2])


def test_a_bound_the_rules_already_meet_changes_nothing():
    circuit = _circuit(*FULL_NMOS)
    by_rule = size_comparator(circuit, _tech(), SPEC)
    loose = replace(SPEC, offset_max_v=4 * by_rule.metrics["offset_sigma_v"])
    assert size_comparator(circuit, _tech(), loose).transistors == by_rule.transistors


def test_a_tighter_offset_costs_energy():
    circuit = _circuit(*FULL_NMOS)
    loose = size_comparator(circuit, _tech(), OFFSET_SPEC)
    tight = size_comparator(circuit, _tech(), replace(SPEC, offset_max_v=2e-3))
    assert tight.metrics["energy_j"] > loose.metrics["energy_j"]


# --- the input common-mode range -------------------------------------------------

def test_the_headroom_stack_bounds_the_common_mode_on_the_tails_side():
    """The tail switch needs TAIL_VDS_MIN: an NMOS pair's input may fall until
    that is all the switch has left, and rise to vdd; a PMOS pair's is the
    mirror image."""
    nmos = _circuit(*FULL_NMOS)
    result = size_comparator(nmos, _tech(), SPEC)
    slack = _Sizer(nmos, _tech(), SPEC).tail_vds(result.transistors[TAIL].ids_a) - TAIL_VDS_MIN
    assert slack > 0
    assert (result.metrics["input_cm_min_v"], result.metrics["input_cm_max_v"]) == \
        pytest.approx((SPEC.vcm - slack, SPEC.vdd))
    pmos = _circuit("strongarm_comparator", "differential_pair_pmos",
                    "reset_outputs_and_internal_nmos")
    result = size_comparator(pmos, _tech(), SPEC)
    slack = _Sizer(pmos, _tech(), SPEC).tail_vds(result.transistors[TAIL].ids_a) - TAIL_VDS_MIN
    assert (result.metrics["input_cm_min_v"], result.metrics["input_cm_max_v"]) == \
        pytest.approx((0.0, SPEC.vcm + slack))


def test_common_mode_bounds_are_judged_not_sized_to():
    circuit = _circuit(*FULL_NMOS)
    free = size_comparator(circuit, _tech(), SPEC)
    bounded = size_comparator(circuit, _tech(),
                              replace(SPEC, input_cm_min_v=1.0, input_cm_max_v=2.0))
    assert bounded.transistors == free.transistors
    assert "input_cm_min_v" not in free.margins
    assert bounded.margins["input_cm_min_v"] == pytest.approx(
        1.0 - free.metrics["input_cm_min_v"])
    assert bounded.margins["input_cm_max_v"] == pytest.approx(SPEC.vdd - 2.0)


# --- the kickback charge ---------------------------------------------------------

def test_the_kickback_is_the_gate_oxides_charge_at_the_inputs_distance_from_the_tails_rail():
    """W·L·Cox times vcm for an NMOS pair, whose tail is on ground, and times
    vdd − vcm for a PMOS pair."""
    low_input = replace(SPEC, vcm=1.2)
    for pair, reset, dtype, to_rail in (
            ("differential_pair_nmos", "reset_outputs_and_internal_pmos", "nmos", 1.2),
            ("differential_pair_pmos", "reset_outputs_and_internal_nmos", "pmos", 2.1)):
        result = size_comparator(_circuit("strongarm_comparator", pair, reset), _tech(),
                                 low_input)
        device = result.transistors["m1_input_pair"]
        cox = getattr(_tech(), dtype).cox
        assert result.metrics["kickback_c"] == pytest.approx(
            device.w_um * device.l_um * cox * to_rail)


def test_a_kickback_bound_is_judged_not_sized_to():
    circuit = _circuit(*FULL_NMOS)
    free = size_comparator(circuit, _tech(), SPEC)
    bounded = size_comparator(circuit, _tech(), replace(SPEC, kickback_max_c=20e-15))
    assert bounded.transistors == free.transistors
    assert "kickback_c" not in free.margins
    assert bounded.margins["kickback_c"] == pytest.approx(20e-15 - free.metrics["kickback_c"])


def test_a_noise_bound_is_judged_not_sized_to():
    circuit = _circuit(*FULL_NMOS)
    free = size_comparator(circuit, _tech(), SPEC)
    bounded = size_comparator(circuit, _tech(), replace(SPEC, noise_max_v=2e-3))
    assert bounded.transistors == free.transistors
    assert "noise_sigma_v" not in free.margins
    assert bounded.margins["noise_sigma_v"] == pytest.approx(
        2e-3 - free.metrics["noise_sigma_v"])


def test_an_offset_bound_lowers_the_noise():
    """Wider devices put more capacitance on the nodes the noise charges."""
    circuit = _circuit(*FULL_NMOS)
    loose = size_comparator(circuit, _tech(), SPEC)
    tight = size_comparator(circuit, _tech(), replace(SPEC, offset_max_v=3e-3))
    assert tight.metrics["noise_sigma_v"] < loose.metrics["noise_sigma_v"]


def test_an_offset_bound_costs_kickback():
    """A wider input pair matches better and has more gate to charge."""
    circuit = _circuit(*FULL_NMOS)
    loose = size_comparator(circuit, _tech(), SPEC)
    tight = size_comparator(circuit, _tech(), replace(SPEC, offset_max_v=3e-3))
    assert tight.metrics["kickback_c"] > loose.metrics["kickback_c"]


# --- the timing and offset models ----------------------------------------------

STATE = LatchState(i_peak=100e-6, c_p=10e-15, c_x=30e-15, gm_pair=700e-6, gm_latch=600e-6,
                   vth_stack=0.5, vth_top=0.7, resets_internal=True, r_reset_x=10e3,
                   r_reset_p=20e3, buffer_on_current=None, sigma_pair=4e-3,
                   sigma_stack=12e-3, sigma_top=9e-3)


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


def test_the_offset_is_the_pair_plus_the_latch_over_the_gain():
    gain = (700e-6 / 50e-6) * 0.7                       # 9.8
    assert integration_gain(STATE) == pytest.approx(gain)
    assert latch_offset_sigma(STATE) == pytest.approx(15e-3 / gain)     # hypot(12, 9) = 15
    assert offset_sigma(STATE) == pytest.approx(math.hypot(4e-3, 15e-3 / gain))


def test_an_integrating_stages_noise_is_its_noise_charge_over_its_signal_charge():
    """``σ² = 4kT·γ·(Σgm/gm_in)/Q_v + 2kT·C/Q_v²``."""
    kt, charge_per_volt, cap = THERMAL_ENERGY_J, 200e-15, 20e-15
    assert (round(kt * 1e21, 2), NOISE_GAMMA) == (4.14, 2 / 3)
    integrated, sampled = 4 * kt * NOISE_GAMMA / charge_per_volt, 2 * kt * cap / charge_per_volt ** 2
    alone = integration_noise_sigma(charge_per_volt, cap)
    assert alone ** 2 == pytest.approx(integrated + sampled)
    assert round(alone * 1e6) == 244
    # A second device carrying the current adds its noise; four times the
    # signal charge per volt halves the integrated part.
    assert integration_noise_sigma(charge_per_volt, cap, 2.0) ** 2 == \
        pytest.approx(2 * integrated + sampled)
    assert integration_noise_sigma(4 * charge_per_volt, 0.0) == \
        pytest.approx(math.sqrt(integrated) / 2)


def test_the_strongarms_noise_integrates_through_both_discharges():
    """The pair's noise is integrated while P/Q and then X/Y fall; the reset
    leaves its noise on X/Y."""
    half = STATE.i_peak / 2
    time = STATE.c_p * 0.5 / half + STATE.c_x * 0.7 / half          # t₁ + t₂ = 520 ps
    assert integration_time(STATE) == pytest.approx(time) and round(time * 1e12) == 520
    assert noise_sigma(STATE) == pytest.approx(
        integration_noise_sigma(STATE.gm_pair * time, STATE.c_x))
    assert round(noise_sigma(STATE) * 1e6) == 180
    # Without the internal-node reset only X/Y's discharge integrates.
    two_switch = replace(STATE, resets_internal=False, r_reset_p=None)
    assert integration_time(two_switch) == pytest.approx(STATE.c_x * 0.7 / half)
    assert noise_sigma(two_switch) > noise_sigma(STATE)
    # The delay starts with the same two steps.
    assert delay(STATE, SPEC) > integration_time(STATE)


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
    # The input common-mode range the stack allows.
    assert (TAIL_VDS_MIN, round(m["input_cm_min_v"], 2), m["input_cm_max_v"]) == \
        (0.1, 0.75, 3.3)
    # The kickback: the input device's gate oxide, charged to vcm.
    c_ox = t["m1_input_pair"].w_um * t["m1_input_pair"].l_um * _tech().nmos.cox
    assert (round(c_ox * 1e15, 1), round(m["kickback_c"] * 1e15, 1)) == (16.6, 27.3)
    # The noise: the pair's, integrated over t₁ + t₂, and the reset's.
    time = integration_time(state)
    charge_per_volt = state.gm_pair * time
    assert (round(state.gm_pair * 1e6), round(time * 1e12), round(charge_per_volt * 1e15)) == \
        (510, 664, 339)
    assert [round(x * 1e6) for x in (
        math.sqrt(4 * THERMAL_ENERGY_J * NOISE_GAMMA / charge_per_volt),
        math.sqrt(2 * THERMAL_ENERGY_J * state.c_x) / charge_per_volt,
        m["noise_sigma_v"])] == [181, 46, 186]
    # The offset, by the rules.
    assert [round(x * 1e3, 2) for x in (
        state.sigma_pair, state.sigma_stack, state.sigma_top, latch_offset_sigma(state),
        m["offset_sigma_v"])] == [5.33, 13.9, 8.13, 1.63, 5.58]
    # The matching length at minimum length, and what it costs.
    rule = _tech().nmos.mismatch
    assert round(sizer.l_um + rule.dl_um, 2) == 0.13
    assert round(math.sqrt(sizer.l_um / (sizer.l_um + rule.dl_um)), 1) == 1.5
    # The same comparator to a 3 mV bound.
    bounded = size_comparator(circuit, _tech(), replace(SPEC, offset_max_v=3e-3))
    b = bounded.transistors
    b_state = size_at(circuit, _tech(), replace(SPEC, offset_max_v=3e-3), b[TAIL].ids_a)[2]
    assert (round(3 * math.sqrt(1 - LATCH_OFFSET_SHARE), 2),
            round(3 * a_v * math.sqrt(LATCH_OFFSET_SHARE / 2), 1)) == (2.60, 10.5)
    assert (round(b["m1_input_pair"].w_um, 1), round(b["mn1_latch"].w_um, 2),
            round(b["mp1_latch"].w_um, 2)) == (58.1, 3.49, 6.78)
    assert (round(b[TAIL].ids_a * 1e6, 1), round(bounded.metrics["energy_j"] * 1e15),
            round(integration_gain(b_state), 1),
            round(bounded.metrics["offset_sigma_v"] * 1e3, 2)) == (97.6, 785, 12.9, 2.78)
    assert round(bounded.metrics["kickback_c"] * 1e15) == 116
    assert round(bounded.metrics["noise_sigma_v"] * 1e6) == 130


def test_docs_comparator_sizing_offset_by_the_rules_on_the_benchmark():
    """``docs/theory/comparator_sizing.rst``: how small the rules leave the
    buffered StrongARMs' input pairs on the benchmark, and their offset."""
    spec = replace(load_comparator_spec("examples/comparator_specs/spec_gf180.yaml"),
                   offset_max_v=None)
    buffered = [size_comparator(c, _tech(), spec) for c in _comparators()
                if c.topology == "strongarm_comparator_buffered"]
    widths = [r.transistors["m1_input_pair"].w_um for r in buffered]
    offsets = [r.metrics["offset_sigma_v"] * 1e3 for r in buffered]
    assert (round(min(widths), 1), round(max(widths))) == (0.4, 2)
    assert (round(min(offsets)), round(max(offsets))) == (15, 28)
