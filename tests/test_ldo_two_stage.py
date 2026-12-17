"""The LDO with a two-stage error amplifier (``ldo_two_stage_ea``, issue #398).

The second stage gives the loop more gain and needs a compensation network
sized for the LDO's loop (``sizer/ldo/compensation.py``).  The first tests
check that rule and the droop model's part for it on made-up numbers; the
next size benchmark circuits; the last run ngspice.
"""
from __future__ import annotations

import math
from dataclasses import replace

import pytest

from circuitgenome.designer.designer import _evaluate_ldo
from circuitgenome.sizer.devices.device_model import clamped_gm
from circuitgenome.sizer.ldo import LdoIntent, load_ldo_spec, simulate_ldo, size_ldo
from circuitgenome.sizer.ldo.compensation import (
    ESR_ZERO_FRACTION,
    STAGE_BANDWIDTH_RATIO,
    ZERO_RATIO,
    compensation_refs,
    second_stage_gm,
    size_compensation,
)
from circuitgenome.sizer.ldo.error_amp import (
    error_amp_spec,
    gate_level,
)
from circuitgenome.sizer.ldo.load_step import droop
from circuitgenome.sizer.ldo.loop import drive_node, loop_readings, node_drive
from circuitgenome.sizer.ldo.pass_device import PASS_REF, at_load, pass_current
from circuitgenome.sizer.opamp.embedded import recognize_embedded_opamp, size_embedded_opamp
from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.synthesizer import synthesize, to_flat_spice
from tests.test_ldo_sizer import BUFFERED, MIRROR_EA, PMOS_CASCODE_EA, SPEC, _model, _tech
from tests.test_ldo_sizer import _circuit as _one_stage

TWO_STAGE = "ldo_two_stage_ea"
#: An NMOS pair into a PMOS mirror, a PMOS common-source second stage, and
#: each compensation network.
MIRROR = ("differential_pair_nmos", "active_load_pmos", "current_mirror_tail_nmos",
          "common_source_pmos")
WITH_RESISTOR, PLAIN = "miller_cap_with_nulling_resistor", "miller_cap"
#: :data:`MIRROR` with the cascoded second stage (#544, in LDOs since #548).
CASCODED = (*MIRROR[:3], "cascode_common_source_pmos")
R_REF, C_REF = "r1_compensation", "c1_compensation"


def _circuit(input_pair, load, tail, second_stage, compensation):
    """The two-stage LDO built from its error amplifier's variants."""
    slots = ("input_pair", "load", "tail_current", "second_stage", "compensation")
    return next(c for c in synthesize({"topology": TWO_STAGE}, circuit_type="ldo")
                if tuple(c.variant_map[s].name for s in slots)
                == (input_pair, load, tail, second_stage, compensation))


def _benchmark():
    return load_ldo_spec("examples/ldo_specs/spec_gf180.yaml")


# --- the compensation rule ------------------------------------------------------

#: Made-up amplifier and pass device: round numbers the rule is easy to read on.
RULE = dict(gm1=50e-6, gm2=200e-6, c_mid=20e-15, c_gate=1e-12,
            gm_pass_light=0.4e-3, gm_pass_heavy=40e-3)


def _per_gain(spec, gm_pass):
    """The loop's crossover for each V/V of flat amplifier gain."""
    return spec.feedback_ratio * gm_pass / (2 * math.pi * spec.cl)


def test_the_heavy_load_crossover_sits_a_quarter_of_the_way_to_the_esr_zero():
    resistor, _ = size_compensation(SPEC, **RULE)
    gain = RULE["gm1"] * resistor
    esr_zero = 1 / (2 * math.pi * SPEC.esr * SPEC.cl)
    assert gain * _per_gain(SPEC, RULE["gm_pass_heavy"]) == \
        pytest.approx(ESR_ZERO_FRACTION * esr_zero)
    assert ESR_ZERO_FRACTION == 0.25
    # The loop gain above the ESR zero: 12 dB under 0 dB.
    assert gain * SPEC.feedback_ratio * RULE["gm_pass_heavy"] * SPEC.esr == pytest.approx(0.25)


def test_the_zero_sits_three_times_below_the_light_load_crossover():
    resistor, capacitor = size_compensation(SPEC, **RULE)
    zero = 1 / (2 * math.pi * resistor * capacitor)
    light = RULE["gm1"] * resistor * _per_gain(SPEC, RULE["gm_pass_light"])
    assert light / zero == pytest.approx(ZERO_RATIO) and ZERO_RATIO == 3.0
    assert math.degrees(math.atan(1 / ZERO_RATIO)) == pytest.approx(18.4, abs=0.05)


def test_without_an_esr_the_second_stages_bandwidth_bounds_the_crossover():
    spec = replace(SPEC, esr=0.0)
    resistor, _ = size_compensation(spec, **RULE)
    gain = RULE["gm1"] * resistor
    stage_hz = math.sqrt(RULE["gm2"] / (resistor * RULE["c_mid"] * RULE["c_gate"])) / (2 * math.pi)
    assert gain * _per_gain(spec, RULE["gm_pass_heavy"]) == \
        pytest.approx(stage_hz / STAGE_BANDWIDTH_RATIO)
    # With the benchmark's 0.1 Ω the ESR zero binds first.
    assert size_compensation(SPEC, **RULE)[0] < resistor


def test_the_two_placements_are_design_choices():
    resistor, capacitor = size_compensation(SPEC, **RULE)
    lower, _ = size_compensation(SPEC, **RULE, esr_zero_fraction=ESR_ZERO_FRACTION / 2)
    assert lower == pytest.approx(resistor / 2)
    _, larger = size_compensation(SPEC, **RULE, zero_ratio=2 * ZERO_RATIO)
    assert larger == pytest.approx(2 * capacitor)


def test_only_a_two_stage_error_amplifier_has_a_compensation_network():
    assert compensation_refs(_one_stage(*MIRROR_EA)) == (None, None)
    assert compensation_refs(_circuit(*MIRROR, PLAIN)) == (None, C_REF)
    assert compensation_refs(_circuit(*MIRROR, WITH_RESISTOR)) == (R_REF, C_REF)
    assert compensation_refs(_circuit(*MIRROR, "indirect_compensation")) == (R_REF, C_REF)


# --- the droop behind a compensation network --------------------------------------

def test_a_series_resistor_moves_the_gate_at_once():
    """Without the resistor the first stage's current has to charge the
    capacitor; with it the same current moves the gate straight away."""
    spec = replace(SPEC, esr=0.0)
    swing, gm1, gain, cap = 0.4, 50e-6, 5000.0, 50e-12
    race = droop(spec, swing, gm1, gain / gm1, cap)
    assert race == pytest.approx(math.hypot(
        math.sqrt(2 * (spec.iload_max - spec.iload_min) * cap * swing
                  / (gm1 * spec.feedback_ratio * spec.cl)),
        swing / (gain * spec.feedback_ratio)))
    at_once = droop(spec, swing, gm1, gain / gm1, cap, series_ohm=2e6)
    assert at_once == pytest.approx(math.hypot(
        swing / (gm1 * 2e6 * spec.feedback_ratio), swing / (gain * spec.feedback_ratio)))
    assert at_once < race / 5
    # A small resistor is the slower path, and the race still sets the dip.
    assert droop(spec, swing, gm1, gain / gm1, cap, series_ohm=1e3) == race


# --- sizing a two-stage LDO -------------------------------------------------------

def test_the_error_amplifier_is_read_at_its_first_stages_output():
    two_stage = [d for _, d in _circuit(*MIRROR, WITH_RESISTOR).devices]
    assert drive_node(two_stage) == "net_mid"
    assert drive_node([d for _, d in _one_stage(*MIRROR_EA).devices]) == "net_gate"
    assert drive_node([d for _, d in _one_stage(*PMOS_CASCODE_EA, BUFFERED).devices]) == \
        "net_ampout"


def test_the_sizer_replaces_the_op_amps_compensation_when_it_has_a_resistor():
    spec, circuit = _benchmark(), _circuit(*MIRROR, WITH_RESISTOR)
    sizing = size_ldo(circuit, _tech(), spec)
    own = size_embedded_opamp(recognize_embedded_opamp(circuit), _tech(),
                         error_amp_spec(_model(), sizing.transistors[PASS_REF], spec))
    assert sizing.resistors[R_REF] > 50 * own.resistors[R_REF]
    assert sizing.capacitors[C_REF] > 100 * own.capacitors[C_REF]
    assert sizing.bias_feasible and sizing.metrics["phase_margin_deg"] > 60
    # The second stage's devices and the network's two parts are all sized.
    assert {ref for ref, _ in circuit.devices} == \
        set(sizing.transistors) | set(sizing.resistors) | set(sizing.capacitors)


def test_a_plain_miller_capacitor_keeps_the_op_amps_value():
    """With no resistor there is no zero to place: the loop keeps two
    integrations and the sizer warns that the margin is short."""
    spec, circuit = _benchmark(), _circuit(*MIRROR, PLAIN)
    sizing = size_ldo(circuit, _tech(), spec)
    own = size_embedded_opamp(
        recognize_embedded_opamp(circuit), _tech(),
        error_amp_spec(_model(), sizing.transistors[PASS_REF],
                       replace(spec, ibias=sizing.ibias_a)))
    assert sizing.capacitors == own.capacitors
    assert sizing.metrics["phase_margin_deg"] < 45
    assert "predicted phase margin" in sizing.warnings[-1]


def test_the_loop_model_reads_the_compensation_capacitor():
    spec, circuit = _benchmark(), _circuit(*MIRROR, WITH_RESISTOR)
    sizing, model = size_ldo(circuit, _tech(), spec), _model()
    pass_sizing = sizing.transistors[PASS_REF]
    heavy = {**sizing.transistors,
             PASS_REF: at_load(model, pass_sizing, pass_current(spec, spec.iload_max))}
    gate = gate_level(model, pass_sizing, spec.vdd, spec.iload_max, spec)
    with_cap = loop_readings(circuit, model, heavy, sizing.resistors, spec, gate,
                             sizing.capacitors)
    without = loop_readings(circuit, model, heavy, sizing.resistors, spec, gate)
    assert with_cap["loop_gain"] == pytest.approx(without["loop_gain"])   # DC: no capacitor
    assert with_cap["phase_margin_deg"] > without["phase_margin_deg"] + 30


def test_the_two_stage_error_amplifier_reaches_the_pass_gate():
    """A common-source second stage swings nearly rail to rail, so the reach
    check that stops most one-stage LDOs passes here, with the cascoded
    second stage (#548) as with the plain one."""
    spec = _benchmark()
    sized = [size_ldo(c, _tech(), spec)
             for c in synthesize({"topology": TWO_STAGE}, circuit_type="ldo")[::9]]
    # The only thing that stops one is a cascode tail with no headroom.
    assert all("cascode tail current source" in r.warnings[0]
               for r in sized if not r.bias_feasible)
    assert sum(r.bias_feasible for r in sized) >= 28 and len(sized) == 36


def test_a_cascoded_second_stage_keeps_the_compensation_and_adds_loop_gain():
    """Issue #548.  The compensation rule reads the stage's transconductance
    and the capacitances beside it, which the cascode leaves as they were,
    so the network is the plain stage's.  The loop model has the cascode's
    node in it: it reads 13 dB more loop gain at the same phase margin.  The
    two cascode bias legs draw 20 µA each."""
    spec = _benchmark()
    plain, cascoded = (size_ldo(_circuit(*variants, WITH_RESISTOR), _tech(), spec)
                       for variants in (MIRROR, CASCODED))
    assert {"mp2_second_stage", "mn2_second_stage"} <= set(cascoded.transistors)
    assert cascoded.resistors[R_REF] == pytest.approx(plain.resistors[R_REF], rel=1e-3)
    assert cascoded.capacitors[C_REF] == pytest.approx(plain.capacitors[C_REF], rel=1e-3)
    assert cascoded.metrics["loop_gain_db"] - plain.metrics["loop_gain_db"] == \
        pytest.approx(12.8, abs=0.5)
    assert cascoded.metrics["phase_margin_deg"] == pytest.approx(
        plain.metrics["phase_margin_deg"], abs=0.5)
    assert cascoded.metrics["iq_a"] - plain.metrics["iq_a"] == pytest.approx(40e-6, rel=0.01)
    assert cascoded.bias_feasible and plain.bias_feasible


def test_a_cascoded_stages_block_is_a_knob_of_the_ldo():
    """The knob search turns the error amplifier's own block knobs, so the
    cascoded stage's block (``stage_cascode``) comes with it."""
    from circuitgenome.sizer.ldo.knob_search import ldo_knobs

    def names(variants):
        circuit = _circuit(*variants, WITH_RESISTOR)
        return {k.name for k in ldo_knobs(circuit, recognize_embedded_opamp(circuit),
                                          _tech(), SPEC)}

    assert names(CASCODED) - names(MIRROR) == {"stage_cascode.l_mult", "stage_cascode.gm_id"}


def test_the_compensations_placements_are_knobs():
    from circuitgenome.sizer.ldo.knob_search import ldo_knobs

    def knobs(circuit):
        return {k.name: (k.low, k.default, k.high) for k in ldo_knobs(
            circuit, recognize_embedded_opamp(circuit), _tech(), SPEC)}

    found = knobs(_circuit(*MIRROR, WITH_RESISTOR))
    assert found["compensation.zero_ratio"] == (1.5, ZERO_RATIO, 6.0)
    assert found["compensation.esr_zero_fraction"] == (0.125, ESR_ZERO_FRACTION, 0.5)
    assert not any(name.startswith("compensation.") for name in knobs(_circuit(*MIRROR, PLAIN)))
    spec, circuit = _benchmark(), _circuit(*MIRROR, WITH_RESISTOR)
    default = size_ldo(circuit, _tech(), spec)
    moved = size_ldo(circuit, _tech(), spec, intent=LdoIntent(compensation_zero_ratio=6.0))
    assert moved.capacitors[C_REF] == pytest.approx(2 * default.capacitors[C_REF])
    assert moved.resistors[R_REF] == pytest.approx(default.resistors[R_REF])


# --- on the LDO benchmark, in ngspice ---------------------------------------------

spice = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")


@pytest.mark.spice
@spice
def test_docs_ldo_sizing_two_stage_example():
    """``docs/theory/ldo_sizing.rst``, the two-stage error amplifier: the
    numbers of the compensation rule on the benchmark, and ngspice's."""
    spec, circuit, model = _benchmark(), _circuit(*MIRROR, WITH_RESISTOR), _model()
    sizing = size_ldo(circuit, _tech(), spec)
    pass_sizing = sizing.transistors[PASS_REF]
    light, heavy = (at_load(model, pass_sizing, pass_current(spec, iload))
                    for iload in (spec.iload_min, spec.iload_max))
    gate = gate_level(model, pass_sizing, spec.vdd, spec.iload_max, spec)
    gm1, _, c_mid = node_drive(circuit, model, {**sizing.transistors, PASS_REF: heavy},
                               sizing.resistors, spec, gate)
    gm2 = second_stage_gm(circuit, model, sizing.transistors)
    assert (round(gm1 * 1e6, 1), round(gm2 * 1e6), round(c_mid * 1e15, 1)) == (59.9, 240, 31.2)
    per_gain = [_per_gain(spec, clamped_gm(model, "pmos", at)) for at in (light, heavy)]
    assert (round(per_gain[0], 1), round(per_gain[1])) == (37.7, 3983)
    esr_zero = 1 / (2 * math.pi * spec.esr * spec.cl)
    assert (round(esr_zero / 1e6, 2), round(ESR_ZERO_FRACTION * esr_zero / 1e3)) == (1.59, 398)
    resistor, capacitor = sizing.resistors[R_REF], sizing.capacitors[C_REF]
    gain = gm1 * resistor
    assert (round(gain), round(resistor / 1e6, 2)) == (100, 1.67)
    assert (round(gain * per_gain[0] / 1e3, 2), round(gain * per_gain[0] / ZERO_RATIO / 1e3, 2),
            round(capacitor * 1e12, 1)) == (3.77, 1.26, 75.9)
    margins = [loop_readings(circuit, model, {**sizing.transistors, PASS_REF: at},
                             sizing.resistors, spec,
                             gate_level(model, pass_sizing, spec.vdd, iload, spec),
                             sizing.capacitors)["phase_margin_deg"]
               for iload, at in ((spec.iload_min, light), (spec.iload_max, heavy))]
    assert [round(m, 1) for m in margins] == [72.2, 101.7]
    swing = gate_level(model, pass_sizing, spec.vdd, spec.iload_min, spec) - gate
    assert (round(swing, 3), round(swing / (gain * spec.feedback_ratio) * 1e3, 1)) == (0.362, 5.4)
    assert (round(sizing.metrics["loop_gain_db"], 1), round(sizing.metrics["phase_margin_deg"], 1),
            round(sizing.metrics["droop_v"] * 1e3, 1)) == (103.3, 72.2, 5.9)

    text = to_flat_spice(circuit)
    measured = simulate_ldo(text, sizing, _tech(), spec)
    assert (round(measured["loop_gain_db"], 1), round(measured["phase_margin_deg"], 1),
            round(measured["droop_v"] * 1e3, 1)) == (101.2, 70.6, 6.0)
    # The op-amp sizer's own network, sized for the amplifier alone.
    own = size_embedded_opamp(recognize_embedded_opamp(circuit), _tech(),
                         error_amp_spec(model, pass_sizing, spec))
    assert (round(own.resistors[R_REF] / 1e3, 1), round(own.capacitors[C_REF] * 1e12, 2)) == \
        (20.8, 0.32)
    as_op_amp = replace(sizing, resistors={**sizing.resistors, **own.resistors},
                        capacitors=dict(own.capacitors))
    assert round(simulate_ldo(text, as_op_amp, _tech(), spec)["phase_margin_deg"], 1) == 11.9


@pytest.mark.spice
@spice
def test_the_designer_accepts_a_two_stage_ldo():
    spec, circuit = _benchmark(), _circuit(*MIRROR, WITH_RESISTOR)
    item = (1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit)
    outcome = _evaluate_ldo(item, None, _tech(), spec)
    assert (outcome.stage, outcome.retarget_rounds) == ("accepted", 0)
    plain = _circuit(*MIRROR, PLAIN)
    missed = _evaluate_ldo((1, to_flat_spice(plain, name="circuit_0001"), {}, plain),
                           None, _tech(), spec)
    assert missed.stage == "spec_failed" and "phase_margin_deg" in missed.detail


@pytest.mark.spice
@spice
def test_a_cascoded_two_stage_ldo_measures_close_to_its_prediction():
    """Issue #548, on the benchmark: 71.2° measured against 72.4° predicted,
    and 110.4 dB of loop gain against 116.1 dB (the model reads a cascoded
    stage's gain high, as it does in the op-amp).  It draws 206 µA, over the
    200 µA bound its plain twin meets at 168 µA."""
    spec, circuit = _benchmark(), _circuit(*CASCODED, WITH_RESISTOR)
    sizing = size_ldo(circuit, _tech(), spec)
    measured = simulate_ldo(to_flat_spice(circuit), sizing, _tech(), spec)
    assert measured["notes"] == []
    assert measured["phase_margin_deg"] == pytest.approx(
        sizing.metrics["phase_margin_deg"], abs=2.0)
    assert sizing.metrics["loop_gain_db"] - measured["loop_gain_db"] == \
        pytest.approx(5.7, abs=1.0)
    assert measured["iq_a"] == pytest.approx(sizing.metrics["iq_a"], rel=0.02)
    item = (1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit)
    outcome = _evaluate_ldo(item, None, _tech(), spec)
    assert (outcome.stage, outcome.detail) == ("spec_failed", "missed spec(s): iq_a")


@pytest.mark.spice
@spice
def test_the_designer_accepts_a_cascoded_two_stage_ldo_on_a_resistor_tail():
    """A resistor tail has no bias leg of its own, which leaves room under
    the quiescent-current bound for the cascoded stage's two."""
    spec = _benchmark()
    circuit = _circuit("differential_pair_nmos", "active_load_pmos", "resistor_tail_gnd",
                       "cascode_common_source_pmos", WITH_RESISTOR)
    item = (1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit)
    outcome = _evaluate_ldo(item, None, _tech(), spec)
    assert outcome.stage == "accepted", outcome.detail
    assert outcome.metrics["iq_a"] == pytest.approx(186e-6, rel=0.02)
