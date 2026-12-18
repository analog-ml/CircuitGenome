"""The VCO circuit type in the synthesizer (issue #419).

``synthesize(circuit_type="vco")`` builds current-starved ring oscillators
of three and five stages.  Every stage holds the same delay cell, an
NMOS-only ring has no bias branch, and each VCO, hand-sized and kicked, runs
in ngspice.
"""
from __future__ import annotations

from functools import cache

import pytest

from circuitgenome.cli import main
from circuitgenome.sizer import load_tech
from circuitgenome.sizer.models import SizingResult, TransistorSizing
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import ngspice_available, run
from circuitgenome.sizer.spice.waveform import crossings
from circuitgenome.synthesizer import synthesize, to_flat_spice
from circuitgenome.synthesizer.compatibility import is_ring_uniform, prune_vctrl_bias
from circuitgenome.synthesizer.loader import load_circuit_type

TEMPLATES = ("ring_vco_3", "ring_vco_5")
#: The differential rings (#432): symmetric-load stages on two nets each.
DIFFERENTIAL = ("ring_vco_diff_3", "ring_vco_diff_4")


@cache
def _every_vco():
    """Every VCO circuit, built once."""
    return tuple(synthesize(circuit_type="vco"))


def _vcos():
    """The current-starved rings."""
    return tuple(c for c in _every_vco() if c.topology in TEMPLATES)


def _differential():
    """The differential rings."""
    return tuple(c for c in _every_vco() if c.topology in DIFFERENTIAL)


def test_vco_modules_hold_the_rings_categories():
    modules, topologies = load_circuit_type("vco")
    assert {"delay_cell", "vctrl_bias", "output_inverter"} <= modules.keys()
    assert {"differential_delay_cell", "replica_bias",
            "differential_output_buffer"} <= modules.keys()
    assert [t.name for t in topologies] == list(TEMPLATES + DIFFERENTIAL)


def test_two_rings_per_template_with_one_delay_cell_each():
    circuits = _vcos()
    assert [sum(c.topology == t for c in circuits) for t in TEMPLATES] == [2, 2]
    for c in circuits:
        cells = {v.name for slot, v in c.variant_map.items() if slot.startswith("stage")}
        assert len(cells) == 1, c.name
        assert c.external_ports == ["vctrl", "out", "vdd!", "gnd!"]


def test_the_stages_close_a_ring():
    """Stage k drives stage k+1, and the last drives the first: every ring
    node is one inverter's output and the next one's input."""
    for c in _vcos():
        n = int(c.topology[-1])
        gates = {}
        drains = {}
        for ref, dev in c.devices:
            if ref.startswith("mn2_stage"):
                gates[ref] = dev.terminals["g"]
                drains[ref] = dev.terminals["d"]
        for k in range(1, n + 1):
            assert drains[f"mn2_stage{k}"] == gates[f"mn2_stage{k % n + 1}"], c.name


def test_an_nmos_only_ring_has_no_bias_branch():
    for c in _vcos():
        bias = [ref for ref, _ in c.devices if ref.endswith("_bias")]
        if c.variant_map["stage1"].name == "starved_inverter_nmos":
            assert c.variant_map["bias"].name == "vctrl_bias_absent" and not bias
        else:
            assert bias == ["mn1_bias", "mp1_bias"]


def test_the_ring_rules_leave_other_templates_alone():
    modules = load_circuit_type("vco")[0]
    both, nmos = modules["delay_cell"]
    assert not is_ring_uniform({"stage1": both, "stage2": nmos})
    assert is_ring_uniform({"input_pair": both})
    bias = modules["vctrl_bias"][0]
    assert prune_vctrl_bias(bias, {"stage1": both}) is bias
    assert prune_vctrl_bias(bias, {"stage1": nmos}).devices == []


def test_cli_synthesizes_the_vcos(capsys, tmp_path):
    main(["synthesize", "--type", "vco", "--output-dir", str(tmp_path)])
    assert "Total: 6 circuits written" in capsys.readouterr().out
    for template in TEMPLATES:
        netlists = sorted((tmp_path / template).glob("*_flat.ckt"))
        assert len(netlists) == 2
        assert ".subckt circuit_0001 vctrl out vdd! gnd!" in netlists[0].read_text(encoding="utf-8")


# --- the differential rings (#432) -------------------------------------------

def test_one_differential_ring_per_template():
    circuits = _differential()
    assert [c.topology for c in circuits] == list(DIFFERENTIAL)
    for c in circuits:
        n = int(c.topology[-1])
        assert c.external_ports == ["vctrl", "out", "vdd!", "gnd!"]
        assert {v.name for s, v in c.variant_map.items() if s.startswith("stage")} == \
            {"symmetric_load_cell"}
        # Seven devices a stage, four in the replica, six in the buffer.
        assert len(c.devices) == 7 * n + 4 + 6


def test_a_differential_stage_does_not_invert_and_the_ring_is_crossed_once():
    """inp gates the device on outn, so a stage's outp follows its inp.
    Stage k drives stage k+1 straight; the last drives the first crossed,
    which is the ring's one inversion."""
    for c in _differential():
        n = int(c.topology[-1])
        devices = dict(c.devices)
        for k in range(1, n + 1):
            on_outn, on_outp = devices[f"mn2_stage{k}"], devices[f"mn3_stage{k}"]
            assert (on_outn.terminals["g"], on_outp.terminals["g"]) == \
                (f"net_p{k}", f"net_n{k}")
            nxt = k % n + 1
            straight = (f"net_n{nxt}", f"net_p{nxt}")
            crossed = (f"net_p{nxt}", f"net_n{nxt}")
            assert (on_outn.terminals["d"], on_outp.terminals["d"]) == \
                (crossed if k == n else straight), (c.name, k)
            assert on_outn.terminals["s"] == on_outp.terminals["s"] == \
                devices[f"mn1_stage{k}"].terminals["d"]


def test_each_output_has_a_symmetric_load_and_vctrl_gates_every_tail():
    for c in _differential():
        devices = dict(c.devices)
        for slot in (s for s in c.variant_map if s.startswith("stage")):
            assert devices[f"mn1_{slot}"].terminals["g"] == "vctrl"
            for diode, gated in (("mp1", "mp2"), ("mp3", "mp4")):
                d, g = devices[f"{diode}_{slot}"].terminals, devices[f"{gated}_{slot}"].terminals
                assert d["g"] == d["d"] == g["d"] and g["g"] == "net_vbp"
                assert d["s"] == g["s"] == "vdd!"


def test_the_replica_is_half_a_stage_with_its_load_diode_connected():
    for c in _differential():
        devices = dict(c.devices)
        assert devices["mn1_bias"].terminals["g"] == "vctrl"
        assert devices["mn2_bias"].terminals == \
            {"d": "net_vbp", "g": "vdd!", "s": devices["mn1_bias"].terminals["d"], "b": "gnd!"}
        for ref in ("mp1_bias", "mp2_bias"):
            assert devices[ref].terminals == \
                {"d": "net_vbp", "g": "net_vbp", "s": "vdd!", "b": "vdd!"}


def test_the_buffer_reads_both_outputs_of_the_first_stages_input():
    for c in _differential():
        devices = dict(c.devices)
        assert (devices["mp1_buffer"].terminals["g"], devices["mp2_buffer"].terminals["g"]) == \
            ("net_p1", "net_n1")
        assert devices["mp3_buffer"].terminals["d"] == devices["mn3_buffer"].terminals["d"] == "out"


# --- simulation (requires ngspice) -----------------------------------------

def _sized_body(circuit):
    """The VCO's ``.subckt``, every MOSFET hand-sized at minimum length:
    NMOS 1 µm wide, PMOS 2 µm."""
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    sizes = {}
    for line in body:
        ref, *_, model = line.split()[:6]
        sizes[ref] = TransistorSizing(ref, 2.0 if model == "pmos" else 1.0, 0.28, 0.0, 0.0, 0.0)
    return name, ports, inject_sizes(body, SizingResult(sizes, {}, {}, {}, {}, "HAND"))


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_every_vco_oscillates_once_kicked():
    """At vctrl = 2 V, with one ring node started at 0 V: the output swings
    rail to rail, periodically, for the second half of a 100 ns run."""
    tech = load_tech("gf180mcu")
    for circuit in _vcos():
        name, ports, body = _sized_body(circuit)
        deck = (dut(tech, name, body).replace("__PORTS__", " ".join(ports))
                + "Vsup vdd 0 dc 3.3\nVc vctrl 0 dc 2.0\nCl out 0 10f\n"
                + f"Xdut vctrl out vdd 0 {name}\n.ic v(xdut.net_n1)=0\n"
                + ".control\ntran 5p 100n 0 5p uic\nwrdata __OUT__ v(out)\n.endc\n.end\n")
        table = run(deck)
        t, v = table[:, 0], table[:, 1]
        late = t > 50e-9
        assert v[late].min() < 0.3 and v[late].max() > 3.0, circuit.name
        rising = crossings(t[late], v[late], 1.65, "rising")
        assert len(rising) > 10, circuit.name
