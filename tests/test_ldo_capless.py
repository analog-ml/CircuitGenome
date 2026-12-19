"""The capacitor-less LDO (``ldo_one_stage_ea_capless``, issue #396).

With only a small on-chip capacitor on the output, the loop's dominant pole
is made inside it: a compensation network across the pass device
(``sizer/ldo/compensation.py``).  The first tests check that rule and the
droop's model on made-up numbers; the next size benchmark circuits; the last
run ngspice.
"""
from __future__ import annotations

import math
from dataclasses import replace

import pytest

from circuitgenome.designer.designer import _evaluate_ldo
from circuitgenome.sizer.devices.device_model import clamped_gm
from circuitgenome.sizer.ldo import LdoIntent, load_ldo_spec, simulate_ldo, size_ldo, verify
from circuitgenome.sizer.ldo.compensation import (
    MAX_ON_CHIP_F,
    PASS_CROSSOVER_RATIO,
    compensates_pass_device,
    compensation_refs,
    size_pass_compensation,
)
from circuitgenome.sizer.ldo.error_amp import gate_level
from circuitgenome.sizer.ldo.knob_search import ldo_knobs
from circuitgenome.sizer.ldo.load_step import coupled_droop
from circuitgenome.sizer.ldo.loop import loop_readings, node_drive
from circuitgenome.sizer.ldo.pass_device import PASS_REF, at_load, gate_capacitance, pass_current
from circuitgenome.sizer.ldo.verify import (
    LOAD_STEP_EDGE_S,
    LOAD_STEP_EDGE_WINDOW_FRACTION,
    LOAD_STEP_WINDOWS,
)
from circuitgenome.sizer.opamp.embedded import recognize_embedded_opamp
from circuitgenome.sizer.spice.ngspice import ngspice_available
from circuitgenome.synthesizer import synthesize, to_flat_spice
from tests.test_ldo_sizer import MIRROR_EA, SPEC, _model, _tech
from tests.test_ldo_sizer import _circuit as _one_stage
from tests.test_ldo_two_stage import MIRROR as TWO_STAGE_MIRROR
from tests.test_ldo_two_stage import _circuit as _two_stage

CAPLESS = "ldo_one_stage_ea_capless"
WITH_RESISTOR, PLAIN = "miller_cap_with_nulling_resistor", "miller_cap"
R_REF, C_REF = "r1_compensation", "c1_compensation"


def _circuit(compensation, error_amp=MIRROR_EA):
    """The capacitor-less LDO built from an error amplifier's variants and a
    compensation network."""
    slots = ("input_pair", "load", "tail_current")
    return next(c for c in synthesize({"topology": CAPLESS}, circuit_type="ldo")
                if tuple(c.variant_map[s].name for s in slots) == error_amp
                and c.variant_map["compensation"].name == compensation)


def _benchmark():
    return load_ldo_spec("examples/ldo_specs/spec_gf180_capless.yaml")


# --- the compensation rule ------------------------------------------------------

#: Made-up amplifier and pass device, on 100 pF of load.
RULE = dict(gm_ea=60e-6, c_gate=1e-12, gm_pass_light=0.4e-3)
LOADED = replace(SPEC, cl=100e-12, esr=0.0)


def test_the_crossover_sits_three_times_below_the_second_pole_at_light_load():
    resistor, cap = size_pass_compensation(LOADED, **RULE)
    crossover = RULE["gm_ea"] * LOADED.feedback_ratio / (2 * math.pi * cap)
    second_pole = RULE["gm_pass_light"] * cap / (
        2 * math.pi * (RULE["c_gate"] * LOADED.cl + cap * (RULE["c_gate"] + LOADED.cl)))
    assert second_pole / crossover == pytest.approx(PASS_CROSSOVER_RATIO)
    assert PASS_CROSSOVER_RATIO == 3.0
    # The resistor moves the feed-forward zero out of the way at light load.
    assert resistor == pytest.approx(1 / RULE["gm_pass_light"])


def test_more_load_capacitance_or_a_wider_margin_takes_more_compensation():
    _, cap = size_pass_compensation(LOADED, **RULE)
    assert size_pass_compensation(replace(LOADED, cl=1e-9), **RULE)[1] > 5 * cap
    assert size_pass_compensation(LOADED, **RULE, crossover_ratio=6.0)[1] > 1.5 * cap
    # A pass device with more gm at light load pushes the second pole out.
    assert size_pass_compensation(LOADED, **{**RULE, "gm_pass_light": 4e-3})[1] < cap / 5


def test_the_network_is_across_the_pass_device_only_on_a_capless_ldo():
    assert compensates_pass_device(_circuit(PLAIN))
    assert not compensates_pass_device(_two_stage(*TWO_STAGE_MIRROR, PLAIN))
    assert not compensates_pass_device(_one_stage(*MIRROR_EA))
    assert compensation_refs(_circuit(PLAIN)) == (None, C_REF)
    assert compensation_refs(_circuit(WITH_RESISTOR)) == (R_REF, C_REF)


# --- the droop ------------------------------------------------------------------

def test_the_output_falls_until_the_capacitor_has_pulled_the_gate_over():
    """The gate must move 0.4 V; the gate's own 1 pF takes a fortieth of what
    a 40 pF capacitor couples onto it."""
    spec = replace(SPEC, cl=100e-12, esr=0.0)
    assert coupled_droop(spec, 0.4, 1e-12, 40e-12) == pytest.approx(0.4 * (1 + 1 / 40))
    assert coupled_droop(spec, 0.4, 1e-12, 4e-12) == pytest.approx(0.5)
    with_esr = replace(spec, esr=10.0)
    assert coupled_droop(with_esr, 0.4, 1e-12, 40e-12) == pytest.approx(
        0.41 + (spec.iload_max - spec.iload_min) * 10.0)


# --- sizing a capacitor-less LDO --------------------------------------------------

@pytest.mark.parametrize("compensation", [PLAIN, WITH_RESISTOR, "indirect_compensation"])
def test_every_network_is_sized_and_stable_on_100_pf(compensation):
    spec, circuit = _benchmark(), _circuit(compensation)
    sizing = size_ldo(circuit, _tech(), spec)
    assert sizing.bias_feasible and sizing.metrics["phase_margin_deg"] > 60
    assert 10e-12 < sizing.capacitors[C_REF] < MAX_ON_CHIP_F
    assert (R_REF in sizing.resistors) == (compensation != PLAIN)
    assert {ref for ref, _ in circuit.devices} == \
        set(sizing.transistors) | set(sizing.resistors) | set(sizing.capacitors)


def test_without_the_capacitor_the_same_ldo_has_no_margin_on_100_pf():
    """The plain LDO's margin is far short, and a higher bias current does not
    buy it any, so its bias loop leaves the current alone; the capacitor-less
    one meets the margin at the spec's bias."""
    spec = _benchmark()
    capless = size_ldo(_circuit(PLAIN), _tech(), spec)
    plain = size_ldo(_one_stage(*MIRROR_EA), _tech(), spec)
    assert capless.ibias_a == plain.ibias_a == spec.ibias
    assert plain.metrics["phase_margin_deg"] < 20 < 60 < capless.metrics["phase_margin_deg"]
    assert set(capless.transistors) == set(plain.transistors)


def test_a_large_output_capacitor_is_no_capless_ldo():
    """At the LDO benchmark's 1 µF the rule would ask for hundreds of nF
    across the pass device: the sizer turns the circuit away."""
    spec = load_ldo_spec("examples/ldo_specs/spec_gf180.yaml")
    sizing = size_ldo(_circuit(WITH_RESISTOR), _tech(), spec)
    assert not sizing.bias_feasible
    assert sizing.capacitors[C_REF] > 1000 * MAX_ON_CHIP_F
    assert sizing.warnings[-1].startswith(
        "the 1000 nF output capacitor is too large for a capacitor-less loop: it needs ")
    assert sizing.warnings[-1].endswith("more than the 200 pF that counts as integrated")


def test_the_crossover_ratio_is_a_knob():
    def knobs(circuit):
        return {k.name: (k.low, k.default, k.high) for k in ldo_knobs(
            circuit, recognize_embedded_opamp(circuit), _tech(), SPEC)}

    found = knobs(_circuit(WITH_RESISTOR))
    assert found["compensation.pass_crossover_ratio"] == (1.5, PASS_CROSSOVER_RATIO, 6.0)
    # The two-stage network's placements are not this network's.
    assert "compensation.zero_ratio" not in found
    assert "compensation.pass_crossover_ratio" not in knobs(
        _two_stage(*TWO_STAGE_MIRROR, WITH_RESISTOR))
    spec, circuit = _benchmark(), _circuit(PLAIN)
    default = size_ldo(circuit, _tech(), spec)
    wider = size_ldo(circuit, _tech(), spec,
                     intent=LdoIntent(compensation_pass_crossover_ratio=6.0))
    assert wider.capacitors[C_REF] > 1.5 * default.capacitors[C_REF]
    assert wider.metrics["phase_margin_deg"] > default.metrics["phase_margin_deg"]


# --- on the capacitor-less benchmark, in ngspice ------------------------------------

spice = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")


@pytest.mark.spice
@spice
def test_docs_ldo_sizing_capless_example(monkeypatch):
    """``docs/theory/ldo_sizing.rst``, the capacitor-less LDO: the rule's
    numbers on the benchmark, and ngspice's."""
    spec, circuit, model = _benchmark(), _circuit(WITH_RESISTOR), _model()
    assert (spec.cl, spec.esr, spec.droop_max_v) == (100e-12, 0.0, 0.45)
    sizing = size_ldo(circuit, _tech(), spec)
    pass_sizing = sizing.transistors[PASS_REF]
    light, heavy = (at_load(model, pass_sizing, pass_current(spec, iload))
                    for iload in (spec.iload_min, spec.iload_max))
    gate = gate_level(model, pass_sizing, spec.vdd, spec.iload_max, spec)
    gm_ea, _, _ = node_drive(circuit, model, {**sizing.transistors, PASS_REF: heavy},
                             sizing.resistors, spec, gate)
    c_gate = gate_capacitance(model, pass_sizing)
    gm_light, gm_heavy = clamped_gm(model, "pmos", light), clamped_gm(model, "pmos", heavy)
    assert (round(gm_ea * 1e6, 1), round(c_gate * 1e12, 2), round(gm_light * 1e3, 3),
            round(gm_heavy * 1e3, 1)) == (59.9, 1.29, 0.356, 37.5)
    resistor, cap = sizing.resistors[R_REF], sizing.capacitors[C_REF]
    assert (round(cap * 1e12, 1), round(resistor), round(1 / gm_light)) == (35.3, 2812, 2812)

    def second_pole(gm_pass):
        return gm_pass * cap / (2 * math.pi * (c_gate * spec.cl + cap * (c_gate + spec.cl)))

    crossover = gm_ea * spec.feedback_ratio / (2 * math.pi * cap)
    assert (round(crossover / 1e3), round(second_pole(gm_light) / 1e3),
            round(second_pole(gm_heavy) / 1e6, 1)) == (180, 539, 56.9)
    margins = [loop_readings(circuit, model, {**sizing.transistors, PASS_REF: at},
                             sizing.resistors, spec,
                             gate_level(model, pass_sizing, spec.vdd, iload, spec),
                             sizing.capacitors)["phase_margin_deg"]
               for iload, at in ((spec.iload_min, light), (spec.iload_max, heavy))]
    assert [round(m, 1) for m in margins] == [73.5, 96.0]
    swing = gate_level(model, pass_sizing, spec.vdd, spec.iload_min, spec) - gate
    assert (round(swing, 3), round(swing * c_gate / cap * 1e3)) == (0.362, 13)
    assert (round(sizing.metrics["loop_gain_db"], 1), round(sizing.metrics["phase_margin_deg"], 1),
            round(sizing.metrics["droop_v"] * 1e3)) == (64.9, 73.5, 376)

    measured = simulate_ldo(to_flat_spice(circuit), sizing, _tech(), spec)
    assert (round(measured["loop_gain_db"], 1), round(measured["phase_margin_deg"], 1),
            round(measured["droop_v"] * 1e3)) == (64.1, 74.9, 404)
    assert round(measured["droop_v"] / sizing.metrics["droop_v"], 2) == 1.08
    assert round((spec.iload_max - spec.iload_min) / spec.cl / 1e6) == 50       # V/µs
    # The bench's edge: a thousandth of the window, where 100 ns is over half of it.
    window = LOAD_STEP_WINDOWS * spec.cl * spec.vout / (spec.iload_max - spec.iload_min)
    assert (round(window * 1e9), round(LOAD_STEP_EDGE_WINDOW_FRACTION * window * 1e9, 2)) == \
        (180, 0.18)
    monkeypatch.setattr(verify, "LOAD_STEP_EDGE_WINDOW_FRACTION", LOAD_STEP_EDGE_S / window)
    assert LOAD_STEP_EDGE_S / window > 0.5
    assert round(simulate_ldo(to_flat_spice(circuit), sizing, _tech(), spec)["droop_v"]
                 * 1e3) == 323
    monkeypatch.undo()
    # The same LDO with the capacitor alone in its network.
    no_resistor = _circuit(PLAIN)
    alone = size_ldo(no_resistor, _tech(), spec)
    alone_droop = simulate_ldo(to_flat_spice(no_resistor), alone, _tech(), spec)["droop_v"]
    assert (round(alone.metrics["droop_v"] * 1e3), round(alone_droop * 1e3),
            round(alone_droop / alone.metrics["droop_v"], 2)) == (376, 365, 0.97)
    # The plain LDO with the same error amplifier, on the same 100 pF.
    plain = _one_stage(*MIRROR_EA)
    unstable = simulate_ldo(to_flat_spice(plain), size_ldo(plain, _tech(), spec), _tech(), spec)
    assert unstable["phase_margin_deg"] < 15


@pytest.mark.spice
@spice
def test_the_designer_accepts_a_capless_ldo_on_its_benchmark():
    spec, circuit = _benchmark(), _circuit(WITH_RESISTOR)
    item = (1, to_flat_spice(circuit, name="circuit_0001"), {}, circuit)
    assert _evaluate_ldo(item, None, _tech(), spec).stage == "accepted"
    at_one_microfarad = _evaluate_ldo(
        item, None, _tech(), load_ldo_spec("examples/ldo_specs/spec_gf180.yaml"))
    assert at_one_microfarad.stage == "bias_infeasible"
    assert "too large for a capacitor-less loop" in at_one_microfarad.detail
