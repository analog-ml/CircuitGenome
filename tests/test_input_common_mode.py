"""An input common mode other than mid-supply (``SizingSpec.vcm_v``, issue #385),
and an output level other than the input common mode (``vout_level_v``, #389).

An LDO's error amplifier is a one-stage op-amp whose inputs sit at the
reference voltage, not at mid-supply, and whose output sits at the pass
device's gate.  Single-ended amplifiers follow ``vcm_v`` in the sizer and in
the benches; fully-differential ones refuse it.  ``vout_level_v`` moves the
output level the sizer assumes.
"""
from __future__ import annotations

from dataclasses import replace

import pytest

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.sizer import SizingSpec, load_tech, size_circuit
from circuitgenome.sizer.opamp.verify import op, simulate
from circuitgenome.synthesizer.netlist import to_flat_spice
from tests.synthesized import make_circuit

#: A one-stage op-amp whose resistor loads carry the output's quiescent level:
#: unity feedback holds the output at the input common mode, so each load is
#: sized to drop ``vcm`` at its half of the tail current.
RESISTOR_LOAD_ONE_STAGE = {"input_pair": "differential_pair_pmos",
                           "load": "resistor_load_gnd",
                           "tail_current": "current_mirror_tail_pmos"}

SPEC = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=2e-12, gain_min_db=20)


def _size_one_stage(spec: SizingSpec):
    """Size the resistor-load one-stage op-amp at GF180.

    :param spec: the spec to size it to.
    :returns: ``(netlist text, sizing result, tech)``.
    """
    topology, circuit = make_circuit("one_stage_opamp", RESISTOR_LOAD_ONE_STAGE)
    netlist_text = to_flat_spice(circuit)
    parsed = parse(netlist_text)
    sr = recognize(parsed)
    tech = load_tech("gf180mcu")
    result = size_circuit(parsed, sr, assign_slots(sr, topology), topology, tech, spec)
    return netlist_text, result, tech


def test_vcm_is_mid_supply_unless_set():
    assert SPEC.vcm == pytest.approx(1.65)
    assert replace(SPEC, vcm_v=1.2).vcm == 1.2


def test_one_stage_load_resistors_follow_the_input_common_mode():
    """Each load resistor drops the output level, ``vcm``, at ``ibias/2``."""
    for vcm in (None, 1.2):
        spec = replace(SPEC, vcm_v=vcm)
        _, result, _ = _size_one_stage(spec)
        assert result.solver_status == "GMID"
        assert result.resistors == pytest.approx(
            {"r1_load": spec.vcm / 10e-6, "r2_load": spec.vcm / 10e-6})


def test_output_level_is_the_input_common_mode_unless_set():
    assert replace(SPEC, vcm_v=1.2).vout_level == 1.2
    assert replace(SPEC, vcm_v=1.2, vout_level_v=2.4).vout_level == 2.4


def test_one_stage_load_resistors_follow_the_output_level():
    """The resistor loads drop the output level, not the inputs' level."""
    spec = replace(SPEC, vcm_v=1.2, vout_level_v=2.0)
    _, result, _ = _size_one_stage(spec)
    assert result.resistors == pytest.approx(
        {"r1_load": 2.0 / 10e-6, "r2_load": 2.0 / 10e-6})


def test_fully_differential_refuses_an_off_midpoint_input_common_mode():
    topology, circuit = make_circuit("two_stage_opamp_fully_differential")
    parsed = parse(to_flat_spice(circuit))
    sr = recognize(parsed)
    with pytest.raises(ValueError, match="single-ended amplifiers only"):
        size_circuit(parsed, sr, assign_slots(sr, topology), topology,
                     load_tech("gf180mcu"), replace(SPEC, vcm_v=1.2))


def test_operating_point_bench_biases_the_inputs_at_vcm(monkeypatch):
    """The single-ended ``.op`` rig puts its common-mode source at ``vcm_v``."""
    spec = replace(SPEC, vcm_v=1.2)
    netlist_text, result, tech = _size_one_stage(spec)
    decks: list[str] = []
    monkeypatch.setattr(op, "ngspice_available", lambda: True)
    monkeypatch.setattr(op, "run_capture", lambda deck: decks.append(deck))
    op.read_op_operating_point(netlist_text, result, tech, spec)
    assert decks and all("Vcm cm 0 1.2\n" in deck for deck in decks)


def test_metric_benches_bias_the_inputs_at_vcm(monkeypatch):
    """``simulate_metrics`` hands every bench ``vcm_v`` as the input common mode."""
    spec = replace(SPEC, vcm_v=1.2)
    netlist_text, result, tech = _size_one_stage(spec)
    built: dict = {}

    class _Stop(Exception):
        pass

    def record(*args, **kwargs):
        built.update(kwargs)
        raise _Stop

    monkeypatch.setattr(simulate, "Bench", record)
    with pytest.raises(_Stop):
        simulate.simulate_metrics(netlist_text, result, tech, spec)
    assert built["vcm"] == 1.2
