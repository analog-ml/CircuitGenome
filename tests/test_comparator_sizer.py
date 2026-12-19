"""The comparator sizer (``sizer/comparator/``, issues #415, #424 and #459).

``size_comparator`` sizes a StrongARM from one tail current, ``I_peak``: the
smallest whose sizing meets the delay bound and, when there is one, the
offset bound.  Every device follows from it by a rule.  The delay and the
offset are read from the sized comparator's decision
(``tests/test_comparator_decision.py``); the closed-form models predict the
energy per decision, the reset time and the noise.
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
    DELAY_MARGIN,
    I_PEAK_RANGE,
    LATCH_OFFSET_SHARE,
    OFFSET_MARGIN,
    PAIR_GM_ID,
    TAIL,
    TAIL_VDS_MIN,
    _Sizer,
    size_at,
)
from circuitgenome.sizer.comparator.timing import (
    LatchState,
    energy,
    integration_noise_sigma,
    integration_time,
    noise_sigma,
    reset_time,
)
from circuitgenome.sizer.devices.thermal_noise import NOISE_GAMMA, THERMAL_ENERGY_J
from circuitgenome.sizer.models import MosfetParams
from circuitgenome.synthesizer import synthesize

SPEC = ComparatorSpec(vdd=3.3, vcm=1.65, overdrive_v=1e-3, f_clk=100e6, t_rise=100e-12,
                      cl=20e-15, delay_max_s=2e-9, reset_max_s=1e-9)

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
                    "t_rise: 1.0e-10\ncl: 2.0e-14\ndelay_max_s: 2.0e-9\n", encoding="utf-8")
    assert load_comparator_spec(path) == replace(SPEC, reset_max_s=None)
    path.write_text(path.read_text(encoding="utf-8") + "gbw_min_hz: 1.0e6\n", encoding="utf-8")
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
        size_comparator(_circuit(*FULL_NMOS), replace(_tech(), iv_table=None), SPEC)


def test_it_needs_mismatch_coefficients():
    unmatched = replace(_tech(), nmos=MosfetParams())
    with pytest.raises(UnsupportedTechError, match="mismatch coefficients"):
        size_comparator(_circuit(*FULL_NMOS), unmatched, SPEC)


@pytest.mark.slow
def test_every_comparator_meets_the_delay_and_reset_bounds():
    """The delay with DELAY_MARGIN to spare: the decision model reads it short."""
    for circuit in _comparators():
        result = size_comparator(circuit, _tech(), SPEC)
        assert result.bias_feasible, circuit.name
        assert result.metrics["delay_s"] <= DELAY_MARGIN * SPEC.delay_max_s, circuit.name
        assert result.metrics["reset_s"] <= SPEC.reset_max_s, circuit.name
        assert set(result.margins) == {"delay_s", "reset_s"}


def test_the_search_finds_the_smallest_current_fast_enough():
    circuit = _circuit(*FULL_NMOS)
    sizer = _Sizer(circuit, _tech(), SPEC)
    i_peak = size_comparator(circuit, _tech(), SPEC).transistors[TAIL].ids_a
    assert I_PEAK_RANGE[0] < i_peak < I_PEAK_RANGE[1]
    assert sizer.delay(i_peak) <= DELAY_MARGIN * SPEC.delay_max_s < sizer.delay(i_peak * 0.99)


def test_a_delay_the_smallest_current_meets_gets_the_smallest_current():
    slow_clock = replace(SPEC, f_clk=100e3, delay_max_s=100e-9, reset_max_s=None)
    result = size_comparator(_circuit(*FULL_NMOS), _tech(), slow_clock)
    assert result.transistors[TAIL].ids_a == I_PEAK_RANGE[0]
    assert result.metrics["delay_s"] <= slow_clock.delay_max_s


def test_a_tighter_delay_costs_current_and_energy():
    circuit = _circuit(*FULL_NMOS)
    slow = size_comparator(circuit, _tech(), SPEC)
    fast = size_comparator(circuit, _tech(), replace(SPEC, delay_max_s=1.5e-9))
    assert fast.transistors[TAIL].ids_a > slow.transistors[TAIL].ids_a
    assert fast.metrics["energy_j"] > slow.metrics["energy_j"]


def test_an_unreachable_delay_is_a_sizing_failure():
    with pytest.raises(ValueError, match="No tail current up to 10 mA meets the 50 ps delay"):
        size_comparator(_circuit(*FULL_NMOS), _tech(), replace(SPEC, delay_max_s=50e-12))


def test_larger_devices_stop_helping_once_they_load_themselves():
    """The delay does not keep falling with the current: past the point where
    the comparator's own capacitance outweighs its load, a larger sizing is
    no faster.  The search therefore walks up the range instead of bisecting
    all of it."""
    sizer = _Sizer(_circuit(*FULL_NMOS), _tech(), SPEC)
    small, large, larger = (sizer.delay(i) for i in (10e-6, 1e-3, 4e-3))
    assert large < 0.6 * small
    assert larger > 0.9 * large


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
    """``R = DEGENERATION / gm₁``, with gm₁ at the current the tail switch
    passes at the width it is built at."""
    circuit = _circuit("strongarm_comparator", "differential_pair_nmos_degenerated",
                       "reset_outputs_pmos")
    sizer = _Sizer(circuit, _tech(), SPEC)
    result = size_comparator(circuit, _tech(), SPEC)
    tail, pair = result.transistors[TAIL], result.transistors["m1_input_pair"]
    built = tail.w_um * sizer.iv.id_per_w("nmos", sizer.l_um, SPEC.vdd, sizer.tail_vds())
    r = DEGENERATION / sizer.model.gm("nmos", pair.w_um, sizer.l_um, built / 2)
    assert result.resistors == pytest.approx({"r1_input_pair": r, "r2_input_pair": r})
    # The degeneration's drop comes out of the tail switch's headroom.
    plain = _Sizer(_circuit("strongarm_comparator", "differential_pair_nmos",
                            "reset_outputs_pmos"), _tech(), SPEC)
    assert plain.tail_vds() - sizer.tail_vds() == pytest.approx(DEGENERATION / PAIR_GM_ID)


def test_a_minimum_width_tail_switch_does_not_inflate_the_degeneration():
    """Sized for 1 µA the switch is at the minimum width and passes far more.
    A resistor sized from the 1 µA would be tens of kΩ."""
    circuit = _circuit("strongarm_comparator_buffered", "differential_pair_nmos_degenerated",
                       "reset_outputs_pmos")
    transistors, resistors, _ = size_at(circuit, _tech(), SPEC, I_PEAK_RANGE[0])
    assert transistors[TAIL].w_um == _tech().width.min
    assert resistors["r1_input_pair"] < 0.1 * DEGENERATION / (PAIR_GM_ID * I_PEAK_RANGE[0] / 2)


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


@pytest.mark.slow
def test_a_comparator_sized_to_an_offset_bound_meets_it_and_still_the_delay():
    """The search looks for a sizing that meets both, each with its margin.
    Where none does, the sizing fails and says which bounds were in the way."""
    sized = 0
    for circuit in _comparators():
        try:
            result = size_comparator(circuit, _tech(), OFFSET_SPEC)
        except ValueError as error:
            assert "meets both the 2000 ps delay and the 5 mV offset, each with its margin" \
                in str(error), circuit.name
            continue
        sized += 1
        assert result.metrics["offset_sigma_v"] <= OFFSET_MARGIN * OFFSET_SPEC.offset_max_v
        assert result.metrics["delay_s"] <= DELAY_MARGIN * SPEC.delay_max_s, circuit.name
        assert result.margins["offset_sigma_v"] > 0
    assert sized >= 20


def test_an_offset_bound_widens_the_input_pair_to_its_share():
    """The pair's own mismatch may take 1 − LATCH_OFFSET_SHARE of the variance
    of the offset the sizer aims at, the bound less OFFSET_MARGIN: it is as
    wide as that needs, rounded up to the grid, unless the rules already make
    it wider.  The devices behind it grow with the current the search then
    settles on."""
    circuit = _circuit("strongarm_comparator_buffered", "differential_pair_nmos",
                       "reset_outputs_and_internal_pmos")
    tech, step = _tech(), _tech().width.step
    target = OFFSET_MARGIN * OFFSET_SPEC.offset_max_v
    free = size_comparator(circuit, tech, SPEC)
    bounded = size_comparator(circuit, tech, OFFSET_SPEC)
    for_share = math.ceil(tech.nmos.mismatch.width_for_sigma(
        target * math.sqrt(1 - LATCH_OFFSET_SHARE), 0.28) / step) * step
    assert bounded.transistors["m1_input_pair"].w_um == pytest.approx(for_share)
    assert for_share > 4 * free.transistors["m1_input_pair"].w_um
    assert tech.nmos.mismatch.sigma_delta_vth(for_share, 0.28) <= \
        target * math.sqrt(1 - LATCH_OFFSET_SHARE)
    assert free.metrics["offset_sigma_v"] > target >= bounded.metrics["offset_sigma_v"]
    assert bounded.transistors[TAIL].ids_a > free.transistors[TAIL].ids_a
    assert bounded.transistors["mn1_latch"].w_um > free.transistors["mn1_latch"].w_um


def test_a_bound_the_rules_already_meet_changes_nothing():
    circuit = _circuit(*FULL_NMOS)
    by_rule = size_comparator(circuit, _tech(), SPEC)
    loose = replace(SPEC, offset_max_v=4 * by_rule.metrics["offset_sigma_v"])
    assert size_comparator(circuit, _tech(), loose).transistors == by_rule.transistors


def test_a_tighter_offset_costs_energy():
    circuit = _circuit(*FULL_NMOS)
    loose = size_comparator(circuit, _tech(), OFFSET_SPEC)
    tight = size_comparator(circuit, _tech(), replace(SPEC, offset_max_v=4e-3))
    assert tight.metrics["energy_j"] > loose.metrics["energy_j"]


# --- the input common-mode range -------------------------------------------------

def test_the_headroom_stack_bounds_the_common_mode_on_the_tails_side():
    """The tail switch needs TAIL_VDS_MIN: an NMOS pair's input may fall until
    that is all the switch has left, and rise to vdd; a PMOS pair's is the
    mirror image."""
    nmos = _circuit(*FULL_NMOS)
    result = size_comparator(nmos, _tech(), SPEC)
    slack = _Sizer(nmos, _tech(), SPEC).tail_vds() - TAIL_VDS_MIN
    assert slack > 0
    assert (result.metrics["input_cm_min_v"], result.metrics["input_cm_max_v"]) == \
        pytest.approx((SPEC.vcm - slack, SPEC.vdd))
    pmos = _circuit("strongarm_comparator", "differential_pair_pmos",
                    "reset_outputs_and_internal_nmos")
    result = size_comparator(pmos, _tech(), SPEC)
    slack = _Sizer(pmos, _tech(), SPEC).tail_vds() - TAIL_VDS_MIN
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
    tight = size_comparator(circuit, _tech(), replace(SPEC, offset_max_v=4e-3))
    assert tight.metrics["noise_sigma_v"] < loose.metrics["noise_sigma_v"]


def test_an_offset_bound_costs_kickback():
    """A wider input pair matches better and has more gate to charge."""
    circuit = _circuit(*FULL_NMOS)
    loose = size_comparator(circuit, _tech(), SPEC)
    tight = size_comparator(circuit, _tech(), replace(SPEC, offset_max_v=4e-3))
    assert tight.metrics["kickback_c"] > loose.metrics["kickback_c"]


# --- the closed-form models ------------------------------------------------------

STATE = LatchState(i_peak=100e-6, c_p=10e-15, c_x=30e-15, gm_pair=700e-6,
                   vth_stack=0.5, vth_top=0.7, resets_internal=True, r_reset_x=10e3,
                   r_reset_p=20e3, buffer_on_current=None)


def test_the_energy_is_what_the_reset_puts_back():
    """In fJ, with 30 fF on each output and 10 fF on each internal node: one
    output falls the whole way and the other dips a threshold; both internal
    nodes fall the whole way, and come back to ``vdd`` or a threshold short."""
    vdd = SPEC.vdd
    outputs = 30 * vdd * (vdd + 0.7)
    assert energy(STATE, SPEC) * 1e15 == pytest.approx(outputs + 2 * 10 * vdd * vdd)
    assert energy(replace(STATE, resets_internal=False), SPEC) * 1e15 == pytest.approx(
        outputs + 2 * 10 * vdd * (vdd - 0.5))


def test_the_reset_time_is_the_slowest_node():
    ln10 = math.log(10)
    assert reset_time(STATE, SPEC) == pytest.approx(max(10e3 * 30e-15, 20e3 * 10e-15) * ln10)
    buffered = replace(STATE, r_reset_p=None, buffer_on_current=200e-6)
    assert reset_time(buffered, SPEC) == pytest.approx(
        10e3 * 30e-15 * math.log(2) + 20e-15 * 0.9 * SPEC.vdd / 200e-6)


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


def test_docs_comparator_sizing_worked_example():
    """Every number ``docs/theory/comparator_sizing.rst`` quotes."""
    circuit = _circuit(*FULL_NMOS)
    tech = _tech()
    sizer = _Sizer(circuit, tech, SPEC)
    assert (round(sizer.vth_stack, 3), round(sizer.vth_top, 3),
            round(sizer.model.lut.vgs("nmos", PAIR_GM_ID, sizer.l_um), 3),
            round(sizer.tail_vds(), 1)) == (0.485, 0.705, 0.652, 1.0)
    # The search: 2 ns less the margin, and the delay on the way up.
    assert round(DELAY_MARGIN * SPEC.delay_max_s * 1e9, 1) == 1.6
    assert [round(sizer.delay(i) * 1e9, 2) for i in (4e-6, 8e-6, 16e-6)] == [3.27, 2.45, 1.61]
    result = size_comparator(circuit, tech, SPEC)
    t = result.transistors
    i_peak = t[TAIL].ids_a
    assert round(i_peak * 1e6, 1) == 16.2
    assert (round(t["m1_input_pair"].w_um, 3), round(t["mn1_latch"].w_um, 3),
            round(t["mp1_latch"].w_um, 3), t[TAIL].w_um, t["m3_reset"].w_um,
            round(t["m1_reset"].w_um, 3)) == (3.045, 0.43, 1.125, 0.22, 0.22, 0.23)
    # What the switch really passes, against the width its rule asks for.
    state = size_at(circuit, tech, SPEC, i_peak)[2]
    rule_width = i_peak / sizer.iv.id_per_w("nmos", sizer.l_um, SPEC.vdd, sizer.tail_vds())
    assert (round(rule_width, 2), round(state.i_peak * 1e6), round(state.i_peak / i_peak, 1)) == \
        (0.04, 90, 5.6)
    half = state.i_peak / 2
    assert (round(half * 1e6), round(state.gm_pair * 1e6), round(state.gm_pair / half, 1)) == \
        (45, 310, 6.9)
    assert (round(state.c_p * 1e15, 1), round(state.c_x * 1e15, 1)) == (1.9, 22.0)
    m = result.metrics
    assert (round(m["delay_s"] * 1e9, 2), round(m["energy_j"] * 1e15),
            round(m["reset_s"] * 1e12)) == (1.6, 331, 986)
    # The input common-mode range the stack allows.
    assert (TAIL_VDS_MIN, round(m["input_cm_min_v"], 2), m["input_cm_max_v"]) == \
        (0.1, 0.75, 3.3)
    # The kickback: the input device's gate oxide, charged to vcm.
    c_ox = t["m1_input_pair"].w_um * t["m1_input_pair"].l_um * tech.nmos.cox
    assert (round(c_ox * 1e15, 1), round(m["kickback_c"] * 1e15, 1)) == (3.7, 6.1)
    # The noise: the pair's, integrated over t₁ + t₂, and the reset's.
    time = integration_time(state)
    charge_per_volt = state.gm_pair * time
    assert (round(state.c_p * state.vth_stack / half * 1e12),
            round(state.c_x * state.vth_top / half * 1e12),
            round(charge_per_volt * 1e15)) == (20, 345, 113)
    assert [round(x * 1e6) for x in (
        math.sqrt(4 * THERMAL_ENERGY_J * NOISE_GAMMA / charge_per_volt),
        math.sqrt(2 * THERMAL_ENERGY_J * state.c_x) / charge_per_volt,
        m["noise_sigma_v"])] == [312, 119, 334]
    # The offset: each pair's mismatch, times its weight.
    weights = state.decision.offset_weights()
    sigma = {ref: rule.sigma_delta_vth(t[ref].w_um, sizer.l_um) for ref, rule in (
        ("m1_input_pair", tech.nmos.mismatch), ("mn1_latch", tech.nmos.mismatch),
        ("mp1_latch", tech.pmos.mismatch))}
    assert (round(sigma["m1_input_pair"] * 1e3, 2), round(sigma["mn1_latch"] * 1e3, 1),
            round(sigma["mp1_latch"] * 1e3, 1)) == (11.18, 27.2, 16.7)
    assert (round(weights["mn1_latch"], 2), round(weights["mp1_latch"], 2)) == (0.13, 0.08)
    assert [round(x * 1e3, 2) for x in (
        sigma["mn1_latch"] * weights["mn1_latch"], sigma["mp1_latch"] * weights["mp1_latch"],
        m["offset_sigma_v"])] == [3.54, 1.29, 11.8]
    # The matching length at minimum length, and what it costs.
    rule = tech.nmos.mismatch
    assert round(sizer.l_um + rule.dl_um, 2) == 0.13
    assert round(math.sqrt(sizer.l_um / (sizer.l_um + rule.dl_um)), 1) == 1.5
    # The same comparator to a 4 mV bound.
    bounded = size_comparator(circuit, tech, replace(SPEC, offset_max_v=4e-3))
    b = bounded.transistors
    assert (round(4 * OFFSET_MARGIN, 1),
            round(4 * OFFSET_MARGIN * math.sqrt(1 - LATCH_OFFSET_SHARE), 2)) == (3.6, 3.12)
    assert (round(b["m1_input_pair"].w_um, 1), round(b["mn1_latch"].w_um, 2),
            round(b["mp1_latch"].w_um, 2)) == (40.3, 0.85, 2.23)
    assert (round(b[TAIL].ids_a * 1e6, 1), round(bounded.metrics["energy_j"] * 1e15),
            round(bounded.metrics["offset_sigma_v"] * 1e3, 2)) == (32.1, 703, 3.38)
    assert round(bounded.metrics["kickback_c"] * 1e15) == 80
    assert round(bounded.metrics["noise_sigma_v"] * 1e6) == 164


@pytest.mark.slow
def test_docs_comparator_sizing_benchmark_numbers():
    """``docs/theory/comparator_sizing.rst``: how small the rules leave the
    buffered StrongARMs' input pairs on the benchmark, and their offset; what
    a minimum-width NMOS tail switch passes; and how much the StrongARMs'
    latch devices count at the input."""
    tech = _tech()
    bench = load_comparator_spec("examples/comparator_specs/spec_gf180.yaml")
    spec = replace(bench, offset_max_v=None)
    buffered = [size_comparator(c, tech, spec) for c in _comparators()
                if c.topology == "strongarm_comparator_buffered"]
    widths = [r.transistors["m1_input_pair"].w_um for r in buffered]
    offsets = [r.metrics["offset_sigma_v"] * 1e3 for r in buffered]
    assert (tech.width.min, min(widths), round(max(widths), 2)) == (0.22, 0.22, 0.48)
    assert (round(min(offsets)), round(max(offsets))) == (26, 37)
    passes, latch_weights = [], []
    for circuit in _comparators():
        if not circuit.topology.startswith("strongarm"):
            continue
        try:
            i_peak = size_comparator(circuit, tech, bench).transistors[TAIL].ids_a
        except ValueError:
            continue
        transistors, _, state = size_at(circuit, tech, bench, i_peak)
        weights = state.decision.offset_weights()
        latch_weights += [weights["mn1_latch"], weights["mp1_latch"]]
        if circuit.variant_map["input_pair"].polarity == "nmos_input":
            assert transistors[TAIL].w_um == tech.width.min
            passes.append(state.i_peak * 1e6)
    assert 85 < min(passes) and max(passes) < 100          # "about 90 µA"
    assert round(max(latch_weights), 2) == 0.16
