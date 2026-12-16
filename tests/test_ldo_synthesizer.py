"""The LDO circuit type in the synthesizer (issues #388, #396, #397 and #398).

``synthesize(circuit_type="ldo")`` builds the ``ldo_one_stage_ea`` circuits:
a one-stage error amplifier copied from ``one_stage_opamp``, a PMOS pass
device and a resistor divider.  The error amplifier's devices keep the names
they have in the equivalent op-amp, its feedback is negative, and every
circuit reaches a DC operating point in ngspice.
``ldo_one_stage_ea_buffered`` adds a source follower between the error
amplifier and the pass gate, ``ldo_two_stage_ea`` copies
``two_stage_opamp_single_ended`` instead, and ``ldo_one_stage_ea_capless``
puts a compensation network across the pass device.
"""
from __future__ import annotations

import math
import re
from dataclasses import replace
from functools import cache

import pytest

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.sizer import SizingSpec, load_tech, size_circuit
from circuitgenome.sizer.models import TransistorSizing
from circuitgenome.sizer.spice.rig import iref_sink, supply_and_bias
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import ngspice_available, run_capture
from circuitgenome.synthesizer import synthesize, to_flat_spice
from circuitgenome.synthesizer.compatibility import (
    is_error_amplifier_stage_supported,
    is_pass_gate_buffer_compatible,
)
from circuitgenome.synthesizer.compatibility.error_amplifier import is_cascoded
from circuitgenome.synthesizer.loader import (
    load_circuit_type,
    load_modules,
    load_topologies,
)
from circuitgenome.synthesizer.synthesizer import build_circuit

LDO = "ldo_one_stage_ea"
BUFFERED = "ldo_one_stage_ea_buffered"
TWO_STAGE = "ldo_two_stage_ea"
CAPLESS = "ldo_one_stage_ea_capless"
NMOS_PASS = "ldo_one_stage_ea_nmos_pass"
TWO_STAGE_NMOS_PASS = "ldo_two_stage_ea_nmos_pass"

#: Supply, reference and divider of the hand-sized test LDO: vout = 1.8 V.
VDD, VREF, R1, R2 = 3.3, 1.2, 100e3, 200e3

#: The error amplifier's spec: its inputs sit at vref.
EA_SPEC = SizingSpec(vdd=VDD, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=30,
                     vcm_v=VREF)

#: A pass device wide enough for 1 mA at a few hundred mV of overdrive.
PASS_W_UM, PASS_L_UM, ILOAD_A = 1000.0, 0.5, 1e-3


@cache
def _ldo_circuits():
    """Every circuit of the LDO template, built once."""
    return tuple(synthesize({"topology": LDO}, circuit_type="ldo"))


@cache
def _opamp_template():
    """The op-amp template the LDO's template embeds, loaded once."""
    return next(t for t in load_circuit_type("ldo")[1] if t.name == LDO).embeds


def _error_amp(circuit):
    """The op-amp the LDO's template embeds, built from its variants.

    :param circuit: an LDO circuit.
    :returns: ``(op-amp template, op-amp circuit)``.
    """
    opamp = _opamp_template()
    variants = {s.name: circuit.variant_map[s.name] for s in opamp.slots}
    return opamp, build_circuit(opamp, variants)


def test_default_circuit_type_is_the_op_amp():
    """``synthesize()`` without a type keeps loading exactly the op-amp files."""
    modules, topologies = load_circuit_type()
    assert [t.name for t in topologies] == [t.name for t in load_topologies()]
    assert {c: [v.name for v in vs] for c, vs in modules.items()} == \
        {c: [v.name for v in vs] for c, vs in load_modules().items()}


def test_unknown_circuit_type_is_refused():
    with pytest.raises(ValueError, match="Unknown circuit type 'pll'"):
        synthesize(circuit_type="pll")


def test_ldo_modules_add_their_categories_to_the_op_amp_pool():
    modules, topologies = load_circuit_type("ldo")
    assert [t.name for t in topologies] == [LDO, BUFFERED, TWO_STAGE, CAPLESS, NMOS_PASS,
                                            TWO_STAGE_NMOS_PASS]
    assert [v.name for v in modules["pass_device"]] == ["pmos_common_source_pass"]
    assert [v.name for v in modules["follower_pass_device"]] == ["nmos_source_follower_pass"]
    assert [v.name for v in modules["feedback_network"]] == ["resistor_divider"]
    assert [v.name for v in modules["input_pair"]] == \
        [v.name for v in load_modules()["input_pair"]]


def test_one_ldo_per_one_stage_error_amp():
    """The pass device and the divider have one variant each, so the LDO
    template builds exactly one circuit per one-stage op-amp."""
    circuits = _ldo_circuits()
    one_stage = synthesize({"topology": "one_stage_opamp"})
    assert len(circuits) == len(one_stage) == 54
    assert all(c.external_ports == ["ibias", "vref", "vout", "vdd!", "gnd!"]
               for c in circuits)


def test_error_amp_devices_carry_the_op_amp_names():
    """Each error-amplifier device has the same name, type and role as in the
    equivalent op-amp: only the nets it reaches outside the amplifier differ
    (fb, vref and the pass gate for in1, in2 and out)."""
    nets = {"fb": "in1", "vref": "in2", "net_gate": "out"}
    for circuit in _ldo_circuits():
        _, opamp = _error_amp(circuit)
        ldo_devices = {ref: d for ref, d in circuit.devices
                       if not ref.endswith(("_pass_device", "_feedback_network"))}
        assert ldo_devices.keys() == dict(opamp.devices).keys()
        for ref, d in opamp.devices:
            renamed = {t: nets.get(n, n) for t, n in ldo_devices[ref].terminals.items()}
            assert (ldo_devices[ref].type, renamed) == (d.type, d.terminals), ref


def test_feedback_reaches_the_non_inverting_input():
    """fb gates the input device whose drain does not reach the pass gate;
    vref gates the one whose drain (or cascode) does."""
    for circuit in _ldo_circuits():
        devices = dict(circuit.devices)
        assert devices["m1_input_pair"].terminals["g"] == "fb"
        assert devices["m2_input_pair"].terminals["g"] == "vref"
        assert devices["mp1_pass_device"].terminals == \
            {"d": "vout", "g": "net_gate", "s": "vdd!", "b": "vdd!"}
        assert {devices["r1_feedback_network"].terminals["t1"],
                devices["r2_feedback_network"].terminals["t1"]} == {"vout", "fb"}


# --- the NMOS pass device (#399) ---------------------------------------------

def test_the_nmos_pass_device_follows_from_its_own_supply():
    """One LDO per one-stage error amplifier: the follower's drain is on vin,
    its source on vout, its bulk on ground; it does not invert, so fb gates
    the input device whose drain reaches the pass gate."""
    circuits = tuple(synthesize({"topology": NMOS_PASS}, circuit_type="ldo"))
    assert len(circuits) == len(_ldo_circuits()) == 54
    for circuit in circuits:
        devices = dict(circuit.devices)
        assert devices["mn1_pass_device"].terminals == \
            {"d": "vin", "g": "net_gate", "s": "vout", "b": "gnd!"}
        assert devices["m2_input_pair"].terminals["g"] == "fb"
        assert devices["m1_input_pair"].terminals["g"] == "vref"
        assert circuit.external_ports == ["ibias", "vref", "vout", "vin", "vdd!", "gnd!"]


def test_a_two_stage_error_amp_drives_the_nmos_follower_from_its_other_input():
    """#478: the second stage inverts and the follower does not, so fb drives
    in1, as in the one-stage PMOS templates; one LDO per two-stage op-amp."""
    circuits = tuple(synthesize({"topology": TWO_STAGE_NMOS_PASS}, circuit_type="ldo"))
    assert len(circuits) == 162
    for circuit in circuits:
        devices = dict(circuit.devices)
        assert devices["mn1_pass_device"].terminals == \
            {"d": "vin", "g": "net_gate", "s": "vout", "b": "gnd!"}
        assert devices["m1_input_pair"].terminals["g"] == "fb"
        assert devices["m2_input_pair"].terminals["g"] == "vref"
        assert circuit.external_ports == ["ibias", "vref", "vout", "vin", "vdd!", "gnd!"]


# --- the buffered pass gate (#397) -------------------------------------------

@cache
def _buffered_circuits():
    """Every circuit of the buffered LDO template, built once."""
    return tuple(synthesize({"topology": BUFFERED}, circuit_type="ldo"))


def test_one_buffered_ldo_per_one_stage_error_amp():
    """Two followers are on offer, but only the PMOS one can turn the PMOS
    pass device off, so the template builds one circuit per error amplifier."""
    circuits = _buffered_circuits()
    assert len(circuits) == len(_ldo_circuits()) == 54
    assert {c.variant_map["output_stage"].name for c in circuits} == {"common_drain_pmos"}


def test_the_follower_sits_between_the_error_amplifier_and_the_pass_gate():
    for circuit in _buffered_circuits():
        devices = dict(circuit.devices)
        # The error amplifier's output is the follower's gate, not the pass gate.
        assert devices["m2_input_pair"].terminals["g"] == "vref"
        assert devices["mp1_output_stage"].terminals == \
            {"d": "gnd!", "g": "net_ampout", "s": "net_gate", "b": "net_gate"}
        assert devices["mp2_output_stage"].terminals == \
            {"d": "net_gate", "g": "net_bias6", "s": "vdd!", "b": "vdd!"}
        assert devices["mp1_pass_device"].terminals["g"] == "net_gate"
        # The bias generator grows a leg for the follower's current source.
        assert devices["mp6_bias_gen"].terminals["g"] == "net_bias6"
        assert devices["mn6_bias_gen"].terminals == \
            {"d": "net_bias6", "g": "ibias", "s": "gnd!", "b": "gnd!"}


def test_a_buffered_error_amp_is_the_op_amp_plus_the_follower_and_its_leg():
    """The error amplifier's own devices still carry the op-amp's names."""
    added = ("_pass_device", "_feedback_network", "_output_stage")
    for circuit in _buffered_circuits():
        _, opamp = _error_amp(circuit)
        own = {ref for ref, _ in circuit.devices
               if not ref.endswith(added) and ref not in ("mn6_bias_gen", "mp6_bias_gen")}
        assert own == dict(opamp.devices).keys()


def test_a_follower_must_be_of_the_pass_devices_type():
    """An NMOS follower's input sits a Vgs above the pass gate: above vdd when
    a PMOS pass device is off.  The rule only reads a follower on a pass gate."""
    modules, topologies = load_circuit_type("ldo")
    buffered = next(t for t in topologies if t.name == BUFFERED)
    variants = {"pass_device": modules["pass_device"][0]}
    followers = {v.name: v for v in modules["output_stage"]}
    assert is_pass_gate_buffer_compatible(
        buffered, {**variants, "output_stage": followers["common_drain_pmos"]})
    assert not is_pass_gate_buffer_compatible(
        buffered, {**variants, "output_stage": followers["common_drain_nmos"]})
    plain = next(t for t in topologies if t.name == LDO)
    assert is_pass_gate_buffer_compatible(plain, variants)
    opamp = next(t for t in load_topologies()
                 if t.name == "two_stage_opamp_buffered_single_ended")
    assert is_pass_gate_buffer_compatible(
        opamp, {"output_stage": followers["common_drain_nmos"]})


# --- the two-stage error amplifier (#398) --------------------------------------

@cache
def _two_stage_circuits():
    """Every circuit of the two-stage LDO template, built once."""
    return tuple(synthesize({"topology": TWO_STAGE}, circuit_type="ldo"))


def test_one_two_stage_ldo_per_two_stage_error_amp():
    """One per two-stage op-amp with a plain second stage: the cascoded
    stage is held back from an LDO's error amplifier (#548)."""
    circuits = _two_stage_circuits()
    opamps = [c for c in synthesize({"topology": "two_stage_opamp_single_ended"})
              if not is_cascoded(c.variant_map["second_stage"])]
    assert len(circuits) == len(opamps) == 162
    assert {c.variant_map["compensation"].name for c in circuits} == {
        "miller_cap", "miller_cap_with_nulling_resistor", "indirect_compensation"}
    # Every second stage inverts: a Miller network around one that does not
    # is positive feedback, which the op-amp's own filter already drops.
    assert {c.variant_map["second_stage"].name for c in circuits} == {
        "common_source_nmos", "common_source_pmos"}


def test_a_cascoded_gain_stage_is_held_back_from_an_ldo():
    """Issue #548: the LDO's loop model reads the error amplifier's second
    stage as one node, so the cascoded stage (#544) is not built into either
    two-stage template; the op-amp it comes from keeps it."""
    modules, topologies = load_circuit_type("ldo")
    by_name = {v.name: v for v in modules["amplification_stage"]}
    assert [name for name, v in by_name.items() if is_cascoded(v)] == [
        "cascode_common_source_nmos", "cascode_common_source_pmos"]
    assert not any(is_cascoded(v) for v in modules["output_stage"])
    for template in (TWO_STAGE, TWO_STAGE_NMOS_PASS):
        ldo = next(t for t in topologies if t.name == template)
        plain = {"second_stage": by_name["common_source_nmos"]}
        cascoded = {"second_stage": by_name["cascode_common_source_nmos"]}
        assert is_error_amplifier_stage_supported(ldo, plain)
        assert not is_error_amplifier_stage_supported(ldo, cascoded)
        assert is_error_amplifier_stage_supported(ldo.embeds, cascoded)
        assert not any(is_cascoded(c.variant_map["second_stage"])
                       for c in synthesize({"topology": template}, circuit_type="ldo"))


def test_the_second_stage_swaps_the_feedback_input():
    """The second stage inverts once more, so fb gates the input device whose
    drain reaches the first stage's output, and vref the other."""
    for circuit in _two_stage_circuits():
        devices = dict(circuit.devices)
        assert devices["m1_input_pair"].terminals["g"] == "vref"
        assert devices["m2_input_pair"].terminals["g"] == "fb"
        stage = [d for ref, d in circuit.devices if ref.endswith("_second_stage")]
        assert [d.terminals["d"] for d in stage] == ["net_gate", "net_gate"]
        assert sum(d.terminals["g"] == "net_mid" for d in stage) == 1
        network = {n for ref, d in circuit.devices if ref.endswith("_compensation")
                   for n in d.terminals.values()}
        assert {"net_mid", "net_gate"} <= network
        assert devices["mp1_pass_device"].terminals["g"] == "net_gate"


def test_a_two_stage_error_amp_is_the_two_stage_op_amp():
    """The error amplifier's devices carry the op-amp's names, with fb, vref
    and the pass gate for in2, in1 and out."""
    opamp = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    nets = {"fb": "in2", "vref": "in1", "net_gate": "out"}
    for circuit in _two_stage_circuits():
        built = build_circuit(opamp, {s.name: circuit.variant_map[s.name]
                                      for s in opamp.slots})
        own = {ref: d for ref, d in circuit.devices
               if not ref.endswith(("_pass_device", "_feedback_network"))}
        assert own.keys() == dict(built.devices).keys()
        for ref, d in built.devices:
            renamed = {t: nets.get(n, n) for t, n in own[ref].terminals.items()}
            assert (own[ref].type, renamed) == (d.type, d.terminals), ref


# --- the capacitor-less LDO (#396) ---------------------------------------------

@cache
def _capless_circuits():
    """Every circuit of the capacitor-less LDO template, built once."""
    return tuple(synthesize({"topology": CAPLESS}, circuit_type="ldo"))


def test_three_capless_ldos_per_one_stage_error_amp():
    """One per compensation network, across each of the 54 error amplifiers."""
    circuits = _capless_circuits()
    assert len(circuits) == 3 * len(_ldo_circuits()) == 162
    assert {c.variant_map["compensation"].name for c in circuits} == {
        "miller_cap", "miller_cap_with_nulling_resistor", "indirect_compensation"}


def test_the_compensation_sits_across_the_pass_device():
    """From the pass gate to vout, and the rest is the plain LDO: the same
    error amplifier, the same feedback sign."""
    plain = {tuple(sorted((s, v.name) for s, v in c.variant_map.items())): c
             for c in _ldo_circuits()}
    for circuit in _capless_circuits():
        network = [d for ref, d in circuit.devices if ref.endswith("_compensation")]
        ends = [n for d in network for n in d.terminals.values()]
        assert "net_gate" in ends and "vout" in ends
        assert not any(ref.endswith("_second_stage") for ref, _ in circuit.devices)
        twin = plain[tuple(sorted((s, v.name) for s, v in circuit.variant_map.items()
                                  if s != "compensation"))]
        rest = [(ref, d.type, d.terminals) for ref, d in circuit.devices
                if not ref.endswith("_compensation")]
        assert rest == [(ref, d.type, d.terminals) for ref, d in twin.devices]


# --- simulation (requires ngspice) -----------------------------------------

def ngspice(test):
    """Mark ``test`` ``spice`` and skip it when ngspice is not on PATH."""
    skip = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
    return pytest.mark.spice(skip(test))


def _sized_body(circuit, tech):
    """The LDO's ``.subckt`` with the error amplifier sized by the op-amp
    sizer and the pass device and divider sized by hand.

    :param circuit: an LDO circuit.
    :param tech: the technology.
    :returns: ``(name, ports, sized body lines)``.
    """
    opamp, ea = _error_amp(circuit)
    parsed = parse(to_flat_spice(ea))
    sr = recognize(parsed)
    result = size_circuit(parsed, sr, assign_slots(sr, opamp), opamp, tech, EA_SPEC)
    fingers = math.ceil(PASS_W_UM / tech.width.max)
    result = replace(
        result,
        transistors={**result.transistors, "mp1_pass_device": TransistorSizing(
            "mp1_pass_device", PASS_W_UM, PASS_L_UM, ILOAD_A, 0.0, 0.0, fingers)},
        resistors={**result.resistors, "r1_feedback_network": R1,
                   "r2_feedback_network": R2})
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    return name, ports, inject_sizes(body, result)


def _op(name, ports, body, tech, probes, sources=""):
    """Run a DC operating point of the sized LDO at 1 mA of load.

    :param name: the subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param tech: the technology.
    :param probes: the nets to print, inside the LDO (``xdut.<net>``).
    :param sources: extra deck lines.
    :returns: net -> level in V; empty when ngspice prints nothing.
    """
    netmap = {"ibias": "ibias", "vref": "vref", "vout": "vout",
              "vdd!": "vdd", "gnd!": "0"}
    deck = (dut(tech, name, body).replace("__PORTS__", " ".join(ports))
            + supply_and_bias(VDD, EA_SPEC.ibias, sink=iref_sink(body))
            + f"Vref vref 0 dc {VREF}\nIload vout 0 dc {ILOAD_A}\n" + sources
            + f"Xdut {' '.join(netmap[p] for p in ports)} {name}\n"
            + ".control\nop\n"
            + "".join(f"print v({p})\n" for p in probes) + ".endc\n.end\n")
    text = run_capture(deck) or ""
    return {m.group(1): float(m.group(2))
            for m in re.finditer(r"^v\(([\w.]+)\)\s*=\s*([-\d.eE+]+)", text, re.M)}


#: An error amplifier that can swing the pass gate near the supply: an NMOS
#: pair into a PMOS mirror.
NMOS_EA = {"input_pair": "differential_pair_nmos", "load": "active_load_pmos",
           "tail_current": "current_mirror_tail_nmos"}


def _circuit(variants):
    return next(c for c in _ldo_circuits()
                if all(c.variant_map[s].name == v for s, v in variants.items()))


@ngspice
def test_pass_gate_rises_with_fb():
    """The loop is negative feedback.  With the loop opened at the error
    amplifier's fb input, raising fb raises the pass gate: the PMOS pass
    device then passes less current, which pulls vout and fb back down."""
    tech = load_tech("gf180mcu")
    name, ports, body = _sized_body(_circuit(NMOS_EA), tech)
    opened = [line.replace(" fb ", " ea_in ", 1) if line.startswith("m1_input_pair")
              else line for line in body]
    gate = {}
    for step in (-5e-3, 5e-3):
        # The divider still loads vout; the error amplifier reads ea_in.
        levels = _op(name, ports, opened + [f"Vin ea_in 0 dc {VREF + step}"],
                     tech, ["xdut.net_gate"])
        gate[step] = levels["xdut.net_gate"]
    assert gate[5e-3] > gate[-5e-3] + 0.05


@ngspice
def test_closed_loop_regulates_to_the_divider_level():
    tech = load_tech("gf180mcu")
    levels = _op(*_sized_body(_circuit(NMOS_EA), tech), tech, ["vout", "xdut.fb"])
    assert levels["vout"] == pytest.approx(VREF * (1 + R1 / R2), abs=0.02)
    assert levels["xdut.fb"] == pytest.approx(VREF, abs=0.01)


@ngspice
def test_every_ldo_reaches_a_dc_operating_point():
    """Each circuit simulates: ngspice finds an operating point with vout
    inside the rails.  Whether it regulates depends on its error amplifier's
    swing, which the sizer enforces (#389)."""
    tech = load_tech("gf180mcu")
    for circuit in _ldo_circuits():
        levels = _op(*_sized_body(circuit, tech), tech, ["vout"])
        assert 0.0 <= levels.get("vout", -1.0) <= VDD, circuit.name
