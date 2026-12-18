"""The sample-and-hold circuit type in the synthesizer (issue #509).

``synthesize(circuit_type="sample_hold")`` builds a sampling switch, a hold
capacitor and an op-amp wired as a unity-gain follower: a one-stage op-amp,
or a two-stage one (issue #547).  The op-amp's devices keep the names they
have in that op-amp.  With the op-amp sized and the switch set by hand,
every circuit follows its input while its clock is high and keeps the
voltage once the clock falls.
"""
from __future__ import annotations

from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from circuitgenome.cli import main
from circuitgenome.sizer import SizingSpec, load_tech
from circuitgenome.sizer.models import TransistorSizing
from circuitgenome.sizer.opamp.embedded import (
    equivalent_opamp,
    recognize_embedded_opamp,
    size_embedded_opamp,
)
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import ngspice_available, run
from circuitgenome.sizer.spice.rig import iref_sink, supply_and_bias
from circuitgenome.synthesizer import synthesize, to_flat_spice
from circuitgenome.synthesizer.loader import load_builtin_template, load_circuit_type

TEMPLATE = "sample_hold_one_stage_buffer"
TWO_STAGE = "sample_hold_two_stage_buffer"
NMOS, PMOS, GATE = ("sampling_switch_nmos", "sampling_switch_pmos",
                    "sampling_switch_transmission_gate")
#: The slots the sample-and-hold adds to its op-amp.
OWN_SLOTS = ("sampling_switch", "hold_capacitor")


@cache
def _circuits(template: str = TEMPLATE):
    """Every sample-and-hold circuit of a template, built once.

    :param template: the template's name; the one-stage follower's by default.
    :returns: the circuits.
    """
    return tuple(synthesize({"topology": template}, circuit_type="sample_hold"))


def _with_switch(switch: str, template: str = TEMPLATE):
    """The circuits with one sampling switch.

    :param switch: the switch variant's name.
    :param template: the template's name.
    :returns: the circuits.
    """
    return tuple(c for c in _circuits(template)
                 if c.variant_map["sampling_switch"].name == switch)


def _opamp_variants(circuit) -> tuple[str, ...]:
    """The variants of a circuit's op-amp: every slot but the switch and the
    hold capacitor."""
    return tuple(v.name for slot, v in circuit.variant_map.items() if slot not in OWN_SLOTS)


def _devices(circuit, slot: str) -> dict:
    """The devices of one slot of a circuit, by their reference."""
    return {ref: d for ref, d in circuit.devices if ref.endswith(f"_{slot}")}


# --- what is built -----------------------------------------------------------

def test_sample_hold_modules_add_the_switch_and_the_capacitor_to_the_op_amp_pool():
    modules = load_circuit_type("sample_hold")[0]
    assert {v.name for v in modules["sampling_switch"]} == {NMOS, PMOS, GATE}
    assert [v.name for v in modules["hold_capacitor"]] == ["hold_capacitor"]
    assert {"input_pair", "load", "tail_current"} <= set(modules)


def test_one_circuit_per_switch_and_one_stage_op_amp():
    opamps = list(synthesize({"topology": "one_stage_opamp"}))
    assert len(opamps) == 54 and len(_circuits()) == 3 * 54
    for switch in (NMOS, PMOS, GATE):
        circuits = _with_switch(switch)
        assert len(circuits) == 54
        assert {tuple(c.variant_map[s].name for s in ("input_pair", "load", "tail_current"))
                for c in circuits} == \
            {tuple(o.variant_map[s].name for s in ("input_pair", "load", "tail_current"))
             for o in opamps}
    for circuit in _circuits():
        assert circuit.topology == TEMPLATE
        assert circuit.external_ports == ["ibias", "clk", "clkb", "in", "out", "vdd!", "gnd!"]


def test_the_op_amp_inside_is_the_op_amp_the_template_embeds():
    """Built from the circuit's variants, it is an op-amp the synthesizer
    builds, with the same device names as in the sample-and-hold."""
    assert load_builtin_template(TEMPLATE).embeds.name == "one_stage_opamp"
    circuit = _circuits()[0]
    topology, opamp = equivalent_opamp(circuit)
    assert opamp in synthesize({"topology": topology.name})
    assert {ref for ref, _ in opamp.devices} < {ref for ref, _ in circuit.devices}


def test_the_op_amp_is_a_follower_on_the_held_node():
    """Its output is tied to its inverting input, and the other input reads
    the hold capacitor."""
    for circuit in _circuits():
        pair = _devices(circuit, "input_pair")
        assert pair["m1_input_pair"].terminals["g"] == "net_hold"
        assert pair["m2_input_pair"].terminals["g"] == "out"
        assert _devices(circuit, "hold_capacitor")["c1_hold_capacitor"].terminals == \
            {"p": "net_hold", "m": "gnd!"}


def test_each_switch_joins_the_input_to_the_held_node_on_its_own_clock_phase():
    """An NMOS conducts while its gate is high, so it reads ``clk``; a PMOS
    while low, so it reads ``clkb``; a transmission gate is both."""
    gates = {NMOS: {"nmos": "clk"}, PMOS: {"pmos": "clkb"},
             GATE: {"nmos": "clk", "pmos": "clkb"}}
    bulks = {"nmos": "gnd!", "pmos": "vdd!"}
    for switch, expected in gates.items():
        for circuit in _with_switch(switch):
            devices = list(_devices(circuit, "sampling_switch").values())
            assert {d.type: d.terminals["g"] for d in devices} == expected
            for d in devices:
                assert {d.terminals["d"], d.terminals["s"]} == {"in", "net_hold"}
                assert d.terminals["b"] == bulks[d.type]


def test_one_circuit_per_switch_and_two_stage_op_amp():
    """The two-stage follower (#547): three switches on each of the 324
    two-stage single-ended op-amps, 972 circuits, with the one-stage
    follower's ports."""
    opamps = list(synthesize({"topology": "two_stage_opamp_single_ended"}))
    assert len(opamps) == 324 and len(_circuits(TWO_STAGE)) == 3 * 324
    assert load_builtin_template(TWO_STAGE).embeds.name == "two_stage_opamp_single_ended"
    for switch in (NMOS, PMOS, GATE):
        circuits = _with_switch(switch, TWO_STAGE)
        assert {_opamp_variants(c) for c in circuits} == \
            {tuple(v.name for v in o.variant_map.values()) for o in opamps}
    for circuit in _circuits(TWO_STAGE):
        assert circuit.external_ports == ["ibias", "clk", "clkb", "in", "out", "vdd!", "gnd!"]
    assert len(synthesize(circuit_type="sample_hold")) == 162 + 972


def test_the_two_stage_op_amp_is_a_follower_on_the_held_node():
    """Its second stage inverts once more, so the output is tied to the
    other input device than in the one-stage follower, and the output is
    the second stage's."""
    for circuit in _circuits(TWO_STAGE):
        pair = _devices(circuit, "input_pair")
        assert pair["m1_input_pair"].terminals["g"] == "out"
        assert pair["m2_input_pair"].terminals["g"] == "net_hold"
        assert any(d.terminals.get("d") == "out"
                   for d in _devices(circuit, "second_stage").values())


def test_cli_synthesizes_the_sample_and_holds(capsys, tmp_path):
    main(["synthesize", "--type", "sample_hold", "--output-dir", str(tmp_path)])
    assert "Total: 1134 circuits written" in capsys.readouterr().out
    assert len(list((tmp_path / TWO_STAGE).glob("*_flat.ckt"))) == 972
    netlists = sorted((tmp_path / TEMPLATE).glob("*_flat.ckt"))
    assert len(netlists) == 162
    first = netlists[0].read_text(encoding="utf-8")
    assert ".subckt circuit_0001 ibias clk clkb in out vdd! gnd!" in first


# --- simulation (requires ngspice) -------------------------------------------

#: Supply, bias current, and the capacitor on the output.  A one-stage
#: op-amp needs its load: without it the cascode followers ring.
VDD, IBIAS, C_LOAD = 3.3, 20e-6, 1e-12
#: The level each follower is read at: inside every family's input range, an
#: NMOS pair's toward the supply and a PMOS pair's toward ground.
LEVEL = {"nmos": 2.0, "pmos": 1.4}
#: The clock: tracking for 2 µs, then holding.  The input steps down by
#: STEP_V while the circuit holds.
T_TRACK, T_END, STEP_V = 2e-6, 4e-6, 0.3
#: Hand sizes of the switch's devices, as (width, length) in µm.
SWITCH_SIZE = {"nmos": (2.0, 0.28), "pmos": (4.0, 0.28)}


def _pair_type(circuit) -> str:
    """``"nmos"`` or ``"pmos"``: the type of the follower's input pair."""
    return "nmos" if "nmos" in circuit.variant_map["input_pair"].name else "pmos"


#: What a two-stage follower's compensation is planned for.
TWO_STAGE_TARGETS = {"gbw_min_hz": 10e6, "phase_margin_min_deg": 60.0}


@cache
def _follower_sizing(template: str, opamp_variants: tuple[str, ...]):
    """The op-amp sizer's sizing of one follower, at its pair's level.

    The three circuits that differ only in their switch share it.

    :param template: the sample-and-hold template.
    :param opamp_variants: the op-amp's variants (:func:`_opamp_variants`).
    :returns: the sizing.
    """
    circuit = next(c for c in _circuits(template) if _opamp_variants(c) == opamp_variants)
    level = LEVEL[_pair_type(circuit)]
    targets = TWO_STAGE_TARGETS if template == TWO_STAGE else {}
    return size_embedded_opamp(
        recognize_embedded_opamp(circuit), load_tech("gf180mcu"),
        SizingSpec(vdd=VDD, vss=0.0, ibias=IBIAS, cl=C_LOAD, vcm_v=level, vout_level_v=level,
                   **targets))


def _tracked_and_held(circuit) -> tuple[float, float]:
    """One track-and-hold cycle of a circuit in ngspice.

    :param circuit: the circuit, its follower sized by the op-amp sizer and
        its switch by hand.
    :returns: ``(output − input at the end of tracking, output at the end of
        holding − output at the end of tracking)``, in V.
    """
    level = LEVEL[_pair_type(circuit)]
    sizing = _follower_sizing(circuit.topology, _opamp_variants(circuit))
    switch = {ref: TransistorSizing(ref, *SWITCH_SIZE[d.type], 0.0, 0.0, 0.0)
              for ref, d in _devices(circuit, "sampling_switch").items()}
    sizing = replace(sizing, transistors={**sizing.transistors, **switch})
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    netmap = {"vdd!": "vdd", "gnd!": "0"}
    deck = (dut(load_tech("gf180mcu"), name, inject_sizes(body, sizing))
            .replace("__PORTS__", " ".join(ports))
            + supply_and_bias(VDD, IBIAS, sink=iref_sink(body))
            + f"Vclk clk 0 PWL(0 {VDD} {T_TRACK} {VDD} {T_TRACK + 1e-9} 0)\n"
            + f"Vclkb clkb 0 PWL(0 0 {T_TRACK} 0 {T_TRACK + 1e-9} {VDD})\n"
            + f"Vin in 0 PWL(0 {level} {T_TRACK + 0.2e-6} {level} "
            + f"{T_TRACK + 0.21e-6} {level - STEP_V})\n"
            + f"Cl out 0 {C_LOAD}\n"
            + f"Xdut {' '.join(netmap.get(p, p) for p in ports)} {name}\n"
            + f".control\ntran 5n {T_END}\nwrdata __OUT__ v(out)\n.endc\n.end\n")
    table = run(deck)
    tracked = float(np.interp(T_TRACK - 10e-9, table[:, 0], table[:, 1]))
    return tracked - level, float(table[-1, 1]) - tracked


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.parametrize("switch", (NMOS, PMOS, GATE))
def test_every_circuit_tracks_its_input_and_holds_it(switch):
    """While tracking the output is within 15 mV of the input, the resistor
    loads' low gain included.  Once the clock has fallen it stays within
    6 mV of that, though the input steps away by 0.3 V."""
    for circuit in _with_switch(switch):
        track_error, moved = _tracked_and_held(circuit)
        assert abs(track_error) < 0.015, circuit.name
        assert abs(moved) < 0.006, circuit.name


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.parametrize("switch", (NMOS, PMOS, GATE))
def test_two_stage_followers_track_their_input_and_hold_it(switch):
    """One circuit in twelve of the 324 behind each switch (all 972 were run
    once for #547).  A two-stage follower with a mirror or a cascode load
    rests within 3 mV of its input; one with a resistor load has too little
    gain in its first stage for that and is left out here."""
    for circuit in _with_switch(switch, TWO_STAGE)[::12]:
        if "resistor_load" in circuit.variant_map["load"].name:
            continue
        track_error, moved = _tracked_and_held(circuit)
        assert abs(track_error) < 0.003, circuit.name
        assert abs(moved) < 0.006, circuit.name
