"""The comparator circuit type in the synthesizer (issue #414).

``synthesize(circuit_type="comparator")`` builds StrongARM latches: a clocked
tail switch, the op-amp's input pair, a cross-coupled latch and reset
switches, with or without an output inverter pair.  Each one, hand-sized,
decides by its input's sign in a clocked ngspice transient and resets between
decisions.
"""
from __future__ import annotations

from functools import cache

import numpy as np
import pytest

from circuitgenome.cli import main
from circuitgenome.sizer import load_tech
from circuitgenome.sizer.models import SizingResult, TransistorSizing
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import ngspice_available, run
from circuitgenome.sizer.spice.waveform import pulse_source
from circuitgenome.synthesizer import synthesize, to_flat_spice
from circuitgenome.synthesizer.loader import load_circuit_type, load_modules

TEMPLATES = ("strongarm_comparator", "strongarm_comparator_buffered")
PORTS = ["clk", "inp", "inn", "outp", "outn", "vdd!", "gnd!"]


@cache
def _comparators():
    """Every comparator circuit, built once."""
    return tuple(synthesize(circuit_type="comparator"))


def test_comparator_modules_add_their_categories_to_the_op_amp_pool():
    modules, topologies = load_circuit_type("comparator")
    assert {"clocked_tail", "latch", "reset", "output_buffer"} <= modules.keys()
    assert modules["input_pair"] == load_modules()["input_pair"]
    assert [t.name for t in topologies] == list(TEMPLATES)


def test_eight_strongarms_per_template_one_polarity_each():
    """Two input pairs and two resets per polarity, each template: the tail,
    latch and reset follow the input pair's polarity."""
    circuits = _comparators()
    assert [sum(c.topology == t for c in circuits) for t in TEMPLATES] == [8, 8]
    for c in circuits:
        pair = c.variant_map["input_pair"].polarity
        assert {v.polarity for v in c.variant_map.values()} - {None} == {pair}, c.name
        assert c.external_ports == PORTS


def test_the_unbuffered_latch_drives_the_ports():
    """outn sits above inp's device, so it is the output that falls when inp
    is above inn."""
    c = next(c for c in _comparators() if c.name == (
        "strongarm_comparator__clocked_tail_nmos__differential_pair_nmos__"
        "cross_coupled_latch_nmos_input__reset_outputs_pmos"))
    assert parse_subckt(to_flat_spice(c))[2] == [
        "m1_clocked_tail net_tail clk gnd! gnd! nmos",
        "m1_input_pair net_int1 inp net_tail net_tail nmos",
        "m2_input_pair net_int2 inn net_tail net_tail nmos",
        "mn1_latch outn outp net_int1 gnd! nmos",
        "mn2_latch outp outn net_int2 gnd! nmos",
        "mp1_latch outn outp vdd! vdd! pmos",
        "mp2_latch outp outn vdd! vdd! pmos",
        "m1_reset outn clk vdd! vdd! pmos",
        "m2_reset outp clk vdd! vdd! pmos",
    ]


def test_cli_synthesizes_the_comparators(capsys, tmp_path):
    main(["synthesize", "--type", "comparator", "--dry-run"])
    assert "Total: 16 circuits" in capsys.readouterr().out
    main(["synthesize", "--type", "comparator", "--topology", TEMPLATES[0],
          "--output-dir", str(tmp_path)])
    netlists = sorted(tmp_path.glob("*_flat.ckt"))
    assert len(netlists) == 8
    assert ".subckt circuit_0001 clk inp inn outp outn vdd! gnd!" in netlists[0].read_text()


# --- simulation (requires ngspice) -----------------------------------------

#: Supply, input common mode, clock period and edge of the decision bench.
VDD, VCM, PERIOD, RISE = 3.3, 1.65, 10e-9, 100e-12
#: When the clock's first evaluation phase starts.
T_START = 1e-9


def _sized_body(circuit, tech):
    """The comparator's ``.subckt``, every MOSFET hand-sized at minimum
    length: NMOS 2 µm wide, PMOS 4 µm.

    :param circuit: a comparator circuit.
    :param tech: the technology.
    :returns: ``(name, ports, sized body lines)``.
    """
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    sizes = {}
    for line in body:
        ref, *_, model = line.split()[:6]
        if model in ("nmos", "pmos"):
            sizes[ref] = TransistorSizing(ref, 4.0 if model == "pmos" else 2.0,
                                          tech.length.min, 0.0, 0.0, 0.0)
    return name, ports, inject_sizes(body, SizingResult(sizes, {}, {}, {}, {}, "HAND"))


def _decision(circuit, tech, vdiff):
    """Clock the comparator through one decision and one reset.

    An NMOS-input StrongARM evaluates while ``clk`` is high, a PMOS-input
    one while it is low, so the clock starts in the reset phase either way.

    :param circuit: a comparator circuit.
    :param tech: the technology.
    :param vdiff: the differential input ``inp − inn`` in V.
    :returns: ``outp − outn`` at the end of the evaluation phase and at the
        end of the reset phase that follows it.
    """
    name, ports, body = _sized_body(circuit, tech)
    evaluates_high = circuit.variant_map["clocked_tail"].polarity == "nmos_input"
    reset_level, evaluate_level = (0.0, VDD) if evaluates_high else (VDD, 0.0)
    netmap = {"clk": "clk", "inp": "inp", "inn": "inn", "outp": "outp",
              "outn": "outn", "vdd!": "vdd", "gnd!": "0"}
    deck = (dut(tech, name, body).replace("__PORTS__", " ".join(ports))
            + f"Vsup vdd 0 dc {VDD}\n"
            + pulse_source("Vclk", "clk", reset_level, evaluate_level, PERIOD, RISE, T_START)
            + f"\nVp inp 0 dc {VCM + vdiff / 2}\nVn inn 0 dc {VCM - vdiff / 2}\n"
            + "Cp outp 0 20f\nCn outn 0 20f\n"
            + f"Xdut {' '.join(netmap[p] for p in ports)} {name}\n"
            + ".control\ntran 10p 12n\nwrdata __OUT__ v(outp) v(outn)\n.endc\n.end\n")
    table = run(deck)
    t, diff = table[:, 0], table[:, 1] - table[:, 3]
    margin = 0.2e-9   # read just before each phase ends
    return tuple(float(np.interp(T_START + end - margin, t, diff))
                 for end in (PERIOD / 2, PERIOD))


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_every_comparator_decides_by_the_input_sign_and_resets():
    """±50 mV in: the outputs split to the rails the input's way, then return
    together in reset."""
    tech = load_tech("gf180mcu")
    for circuit in _comparators():
        for sign in (+1, -1):
            decided, reset = _decision(circuit, tech, sign * 0.05)
            assert sign * decided > 0.9 * VDD, (circuit.name, sign, decided)
            assert abs(reset) < 0.1, (circuit.name, sign, reset)
