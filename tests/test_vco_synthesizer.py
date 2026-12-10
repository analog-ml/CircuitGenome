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


@cache
def _vcos():
    """Every VCO circuit, built once."""
    return tuple(synthesize(circuit_type="vco"))


def test_vco_modules_hold_the_rings_categories():
    modules, topologies = load_circuit_type("vco")
    assert {"delay_cell", "vctrl_bias", "output_inverter"} <= modules.keys()
    assert [t.name for t in topologies] == list(TEMPLATES)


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
    assert "Total: 4 circuits written" in capsys.readouterr().out
    for template in TEMPLATES:
        netlists = sorted((tmp_path / template).glob("*_flat.ckt"))
        assert len(netlists) == 2
        assert ".subckt circuit_0001 vctrl out vdd! gnd!" in netlists[0].read_text()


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
