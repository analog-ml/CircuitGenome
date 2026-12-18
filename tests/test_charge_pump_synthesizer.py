"""The charge-pump circuit type in the synthesizer (issue #504).

``synthesize(circuit_type="charge_pump")`` builds a PMOS current source from
``vdd`` and an NMOS current sink to ``gnd``, each with a switch, on one
output.  The switch sits at the source's drain in one template and at its
source in the other.  Hand-sized, every pump pushes its current into the
output while UP is active, pulls it out while DOWN is active, and passes
nothing while neither is.
"""
from __future__ import annotations

from functools import cache
from math import prod

import numpy as np
import pytest

from circuitgenome.cli import main
from circuitgenome.sizer import load_tech
from circuitgenome.sizer.models import SizingResult, TransistorSizing
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import ngspice_available, run
from circuitgenome.synthesizer import synthesize, to_flat_spice
from circuitgenome.synthesizer.compatibility import is_pump_branch_valid
from circuitgenome.synthesizer.loader import load_builtin_template, load_circuit_type

DRAIN, SOURCE = "charge_pump_drain_switched", "charge_pump_source_switched"
#: The up source and the down sink of each template: a mirror and a cascode
#: mirror, PMOS from ``vdd`` and NMOS to ``gnd``.
UP = {DRAIN: {"current_mirror_tail_pmos", "cascode_current_mirror_tail_pmos"},
      SOURCE: {"switched_mirror_pmos", "switched_cascode_mirror_pmos"}}
DOWN = {DRAIN: {"current_mirror_tail_nmos", "cascode_current_mirror_tail_nmos"},
        SOURCE: {"switched_mirror_nmos", "switched_cascode_mirror_nmos"}}

#: Supply, reference current (the pump's current, mirrored one to one) and
#: the output level the pumps are read at.
VDD, IBIAS, V_OUT = 3.3, 10e-6, 1.65


@cache
def _pumps():
    """Every charge pump, built once."""
    return tuple(synthesize(circuit_type="charge_pump"))


def _of(template: str):
    """The charge pumps of one template.

    :param template: the template's name.
    :returns: its circuits.
    """
    return tuple(c for c in _pumps() if c.topology == template)


def _devices(circuit, slot: str) -> dict:
    """The devices of one slot of a circuit.

    :param circuit: the circuit.
    :param slot: the slot's name.
    :returns: the slot's devices by their reference in the netlist.
    """
    return {ref: d for ref, d in circuit.devices if ref.endswith(f"_{slot}")}


def _variants(template: str, **names: str) -> dict:
    """A charge pump's variants by slot, from variant names.

    :param template: the template whose slots are filled.
    :param names: the variant name of each slot to change from the first
        circuit's.
    :returns: the variants by slot name.
    """
    modules = load_circuit_type("charge_pump")[0]
    by_name = {v.name: v for variants in modules.values() for v in variants}
    return {**_of(template)[0].variant_map, **{slot: by_name[n] for slot, n in names.items()}}


# --- what is built -----------------------------------------------------------

def test_charge_pump_modules_add_switches_and_switched_sources():
    modules = load_circuit_type("charge_pump")[0]
    assert {v.name for v in modules["switch"]} == {"switch_pmos", "switch_nmos"}
    assert {v.name for v in modules["switched_current_source"]} == UP[SOURCE] | DOWN[SOURCE]
    assert "tail_current" in modules


@pytest.mark.parametrize("template", (DRAIN, SOURCE))
def test_four_pumps_per_template_one_per_pair_of_sources(template):
    pumps = _of(template)
    assert len(pumps) == 4 and len(_pumps()) == 8
    assert {(c.variant_map["up_source"].name, c.variant_map["down_sink"].name)
            for c in pumps} == {(up, down) for up in UP[template] for down in DOWN[template]}
    for circuit in pumps:
        assert circuit.external_ports == ["ibias", "upb", "dn", "out", "vdd!", "gnd!"]
        assert circuit.variant_map["up_switch"].name == "switch_pmos"
        assert circuit.variant_map["down_switch"].name == "switch_nmos"


def test_a_drain_switch_sits_between_its_source_and_the_output():
    for circuit in _of(DRAIN):
        up, down = _devices(circuit, "up_switch"), _devices(circuit, "down_switch")
        assert up["msw_up_switch"].terminals == \
            {"d": "out", "g": "upb", "s": "net_up", "b": "vdd!"}
        assert down["msw_down_switch"].terminals == \
            {"d": "out", "g": "dn", "s": "net_dn", "b": "gnd!"}
        drains = {d.terminals["d"] for d in _devices(circuit, "up_source").values()}
        assert "net_up" in drains and "out" not in drains


def test_a_drain_switched_pump_uses_the_op_amps_tail_currents_unchanged():
    modules = load_circuit_type("opamp")[0]
    tails = {v.name: v for v in modules["tail_current"]}
    for circuit in _of(DRAIN):
        for slot in ("up_source", "down_sink"):
            assert circuit.variant_map[slot].devices == tails[circuit.variant_map[slot].name].devices


def test_a_source_switch_cuts_the_output_device_and_leaves_the_reference_on():
    """The switch joins the rail to the output device's source.  The
    reference device (its gate on its own drain) sits on a copy of the switch
    whose gate is tied to the rail that keeps it on."""
    for circuit in _of(SOURCE):
        assert _devices(circuit, "up_switch")["msw_up_switch"].terminals == \
            {"d": "net_up", "g": "upb", "s": "vdd!", "b": "vdd!"}
        assert _devices(circuit, "down_switch")["msw_down_switch"].terminals == \
            {"d": "net_dn", "g": "dn", "s": "gnd!", "b": "gnd!"}
        for slot, switched, rail, on in (("up_source", "net_up", "vdd!", "gnd!"),
                                         ("down_sink", "net_dn", "gnd!", "vdd!")):
            devices = list(_devices(circuit, slot).values())
            reference = next(d for d in devices if d.terminals["d"] == d.terminals["g"])
            copy = next(d for d in devices if d.terminals["d"] == reference.terminals["s"])
            assert (copy.terminals["s"], copy.terminals["g"]) == (rail, on)
            assert [d.terminals["s"] for d in devices
                    if d.terminals["g"] == reference.terminals["g"] and d is not reference] == [switched]
            assert sum(d.terminals["d"] == "out" for d in devices) == 1


@pytest.mark.parametrize("template", (DRAIN, SOURCE))
def test_the_bias_generator_feeds_each_source_and_a_cascode_its_level(template):
    """Rails 1 and 3 are the mirrors' references; rails 2 and 4 exist only for
    a cascode's gate."""
    for circuit in _of(template):
        rails = {p.name for p in circuit.variant_map["bias_gen"].ports} - {"ibias", "vdd", "gnd"}
        expected = {"out1", "out3"}
        if "cascode" in circuit.variant_map["up_source"].name:
            expected.add("out2")
        if "cascode" in circuit.variant_map["down_sink"].name:
            expected.add("out4")
        assert rails == expected, circuit.name


# --- the branch rule ---------------------------------------------------------

def test_a_resistor_cannot_be_a_pumps_current_source():
    template = load_builtin_template(DRAIN)
    assert is_pump_branch_valid(template, _variants(DRAIN))
    assert not is_pump_branch_valid(template, _variants(DRAIN, up_source="resistor_tail_vdd"))
    assert not is_pump_branch_valid(template, _variants(DRAIN, down_sink="resistor_tail_gnd"))


@pytest.mark.parametrize("template, slot, wrong", [
    (DRAIN, "up_source", "current_mirror_tail_nmos"),
    (DRAIN, "down_sink", "cascode_current_mirror_tail_pmos"),
    (DRAIN, "up_switch", "switch_nmos"),
    (SOURCE, "up_source", "switched_mirror_nmos"),
    (SOURCE, "down_switch", "switch_pmos"),
])
def test_each_branch_takes_only_its_rails_transistor_type(template, slot, wrong):
    assert not is_pump_branch_valid(load_builtin_template(template),
                                    _variants(template, **{slot: wrong}))


def test_the_branch_rule_leaves_other_templates_alone():
    opamp = load_builtin_template("one_stage_opamp")
    modules = load_circuit_type("opamp")[0]
    resistor_tail = next(v for v in modules["tail_current"] if v.name == "resistor_tail_vdd")
    assert is_pump_branch_valid(opamp, {s.name: resistor_tail for s in opamp.slots})


def test_docs_the_branch_rule_keeps_4_of_144_drain_switched_combinations():
    """Six tail currents and two switches are offered to each branch."""
    modules = load_circuit_type("charge_pump")[0]
    offered = [[v for v in modules[slot.category] if v.bias_infeasible is None]
               for slot in load_builtin_template(DRAIN).slots
               if slot.category != "bias_generation"]
    assert [len(variants) for variants in offered] == [6, 2, 6, 2]
    assert prod(len(variants) for variants in offered) == 144 and len(_of(DRAIN)) == 4


def test_cli_synthesizes_the_charge_pumps(capsys, tmp_path):
    main(["synthesize", "--type", "charge_pump", "--output-dir", str(tmp_path)])
    assert "Total: 8 circuits written" in capsys.readouterr().out
    for template in (DRAIN, SOURCE):
        netlists = sorted((tmp_path / template).glob("*_flat.ckt"))
        assert len(netlists) == 4
        assert ".subckt circuit_0001 ibias upb dn out vdd! gnd!" in netlists[0].read_text(encoding="utf-8")


# --- simulation (requires ngspice) -------------------------------------------

def _hand_size(ref: str, model: str, device) -> tuple[float, float]:
    """A hand size for one transistor, as (width, length) in µm.

    Current sources and the bias generator: 1 µm long, NMOS 4 µm wide and
    PMOS 12 µm, about 0.2 V of overdrive at 10 µA.  Switches and their
    always-on copies: minimum length.  A diode that sets a cascode's gate
    level: narrow and long, so its gate sits about two overdrives up.

    :param ref: the transistor's reference in the netlist.
    :param model: ``nmos`` or ``pmos``.
    :param device: the transistor.
    :returns: its width and length.
    """
    pmos = model == "pmos"
    if ref.startswith(("msw", "mrep", "mprep", "mnrep")):
        return (4.0, 0.28) if pmos else (2.0, 0.28)
    terminals = device.terminals
    level_diode = terminals["d"] == terminals["g"] and (
        "mid" in terminals["s"] or "ncasc" in terminals["d"])
    if ref.endswith("_bias_gen") and level_diode:
        return (3.0, 2.0) if pmos else (1.0, 2.0)
    return (12.0, 1.0) if pmos else (4.0, 1.0)


def _sized(circuit):
    """The pump's ``.subckt`` with every transistor hand-sized.

    :param circuit: the circuit.
    :returns: the subcircuit's name, its ports and its sized body lines.
    """
    name, ports, body = parse_subckt(to_flat_spice(circuit))
    devices = dict(circuit.devices)
    sizes = {}
    for line in body:
        ref, *_, model = line.split()[:6]
        if model in ("nmos", "pmos"):
            width, length = _hand_size(ref, model, devices[ref])
            sizes[ref] = TransistorSizing(ref, width, length, 0.0, 0.0, 0.0)
    return name, ports, inject_sizes(body, SizingResult(sizes, {}, {}, {}, {}, "HAND"))


def _moved(body: list[str], nets: dict[str, str]) -> list[str]:
    """A pump's body with the reference devices moved to other nets.

    The always-on copies of the switches stay where they are, so a net moved
    away from one leaves it with nothing to carry.

    :param body: the sized body lines.
    :param nets: the net each renamed net becomes.
    :returns: the body lines, with those nets renamed on every other device.
    """
    def moved(line: str) -> str:
        tokens = line.split()
        if tokens[0].startswith(("mrep", "mprep", "mnrep")):
            return line
        return " ".join([tokens[0], *(nets.get(t, t) for t in tokens[1:5]), *tokens[5:]])

    return [moved(line) for line in body]


def _output_current(circuit, up: bool, down: bool, nets: dict[str, str] | None = None) -> np.ndarray:
    """The current a pump pushes into its output, held from 0.5 V to 2.8 V.

    :param circuit: the circuit.
    :param up: whether UP is active (``upb`` low).
    :param down: whether DOWN is active (``dn`` high).
    :param nets: nets to rename first (:func:`_moved`); none by default.
    :returns: the current in A at each output level; positive into the
        output.
    """
    name, ports, body = _sized(circuit)
    body = _moved(body, nets or {})
    deck = (dut(load_tech("gf180mcu"), name, body).replace("__PORTS__", " ".join(ports))
            + f"Vsup vdd 0 dc {VDD}\nIref 0 ibias dc {IBIAS}\n"
            + f"Vupb upb 0 dc {0 if up else VDD}\nVdn dn 0 dc {VDD if down else 0}\n"
            + f"Vout out 0 dc {V_OUT}\nXdut ibias upb dn out vdd 0 {name}\n"
            + ".control\ndc Vout 0.5 2.8 0.05\nwrdata __OUT__ i(Vout)\n.endc\n.end\n")
    return run(deck)[:, 1]


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_every_pump_sources_on_up_sinks_on_down_and_is_off_otherwise():
    """Within 10 % of the reference current across the output range, and
    under 1 nA with both switches off."""
    for circuit in _pumps():
        assert np.allclose(_output_current(circuit, True, False), IBIAS, rtol=0.1), circuit.name
        assert np.allclose(_output_current(circuit, False, True), -IBIAS, rtol=0.1), circuit.name
        assert np.abs(_output_current(circuit, False, False)).max() < 1e-9, circuit.name


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_a_cascode_source_holds_its_current_flatter_than_a_mirror():
    def spread(circuit):
        current = _output_current(circuit, True, False)
        return current.max() - current.min()

    for template in (DRAIN, SOURCE):
        by_up = {c.variant_map["up_source"].name: c for c in _of(template)}
        mirror = next(c for n, c in by_up.items() if "cascode" not in n)
        cascode = next(c for n, c in by_up.items() if "cascode" in n)
        assert spread(cascode) < spread(mirror) / 5


#: The source-switched pump's reference devices, moved off the always-on copy
#: of the switch: onto the rail, and onto the switched node.
ON_THE_RAIL = {"up_source_internal_ref": "vdd!", "down_sink_internal_ref": "gnd!"}
ON_THE_SWITCH = {"up_source_internal_ref": "net_up", "down_sink_internal_ref": "net_dn"}


def _plain_source_switched():
    """The source-switched pump with a plain mirror in both branches."""
    return next(c for c in _of(SOURCE)
                if "cascode" not in c.variant_map["up_source"].name
                and "cascode" not in c.variant_map["down_sink"].name)


def _at_mid_range(current: np.ndarray) -> float:
    """A swept output current's value at the middle of the range."""
    return float(current[len(current) // 2])


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_docs_without_the_switchs_copy_the_current_reads_9_to_12_percent_low():
    for circuit in _of(SOURCE):
        for up, down in ((True, False), (False, True)):
            built = _at_mid_range(_output_current(circuit, up, down))
            bare = _at_mid_range(_output_current(circuit, up, down, ON_THE_RAIL))
            assert 0.875 < bare / built < 0.915, circuit.name


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_docs_a_switch_that_cuts_the_reference_doubles_the_current_and_leaks():
    """Why the source-switched template has variants of its own: 20 µA from a
    10 µA pump at mid-range, and 4 µA with both switches off."""
    circuit = _plain_source_switched()
    pushing = _at_mid_range(_output_current(circuit, True, False, ON_THE_SWITCH))
    leaking = _at_mid_range(_output_current(circuit, False, False, ON_THE_SWITCH))
    assert pushing == pytest.approx(20e-6, rel=0.05)
    assert abs(leaking) == pytest.approx(4e-6, rel=0.1)
