"""The bandgap-reference circuit type in the synthesizer (issue #498).

``synthesize(circuit_type="bandgap")`` builds an op-amp steering three matched
PMOS current sources over a PNP core.  The op-amp's devices keep the names
they have in that op-amp.  Only an op-amp whose output reaches the current
sources' gate is built, and with the op-amp sized and the core set by hand,
the circuit holds 1.2 V over temperature in ngspice.
"""
from __future__ import annotations

from dataclasses import replace
from functools import cache

import numpy as np
import pytest

from circuitgenome.sizer import SizingSpec, load_tech
from circuitgenome.sizer.models import TransistorSizing
from circuitgenome.sizer.opamp.embedded import (
    equivalent_opamp,
    recognize_embedded_opamp,
    size_embedded_opamp,
)
from circuitgenome.sizer.spice.netlist import dut, inject_sizes, parse_subckt
from circuitgenome.sizer.spice.ngspice import PRECISE_OPTIONS, ngspice_available, run
from circuitgenome.sizer.spice.rig import iref_sink, supply_and_bias
from circuitgenome.sizer.spice.temperature import read_sweep, temperature_sweep
from circuitgenome.synthesizer import synthesize, synthesizer, to_flat_spice
from circuitgenome.synthesizer.compatibility import (
    is_source_gate_reachable,
    required_pair_type,
)
from circuitgenome.synthesizer.loader import (
    load_builtin_template,
    load_circuit_type,
    load_modules,
)

TEMPLATE = "bandgap_one_stage_ea"

#: Supply, bias current, and the level a PNP holds the op-amp's inputs at.
VDD, IBIAS, V_PNP = 3.3, 10e-6, 0.7
#: The current sources by hand: 8 µm over 2 µm carries about 10 µA with its
#: gate near 2.1 V, the level the op-amp's output is sized to rest at.
SOURCE_W_UM, SOURCE_L_UM, V_GATE = 8.0, 2.0, 2.1
#: The core by hand: with eight PNPs in the group, 5.4 kΩ sets about 10 µA a
#: branch, and 52 kΩ adds enough of the rising voltage to cancel the PNP's fall.
R1_OHM, R2_OHM, PNP_RATIO = 5.4e3, 52e3, 8

OPAMP_SPEC = SizingSpec(vdd=VDD, vss=0.0, ibias=IBIAS, cl=1e-12, vcm_v=V_PNP,
                        vout_level_v=V_GATE)

#: Three op-amps whose output reaches the gate, and one whose output cannot.
NMOS_TELESCOPIC = {"input_pair": "differential_pair_nmos",
                   "load": "telescopic_cascode_load_wideswing_nmos",
                   "tail_current": "current_mirror_tail_nmos"}
NMOS_MIRROR = {**NMOS_TELESCOPIC, "load": "active_load_pmos"}
PMOS_FOLDED = {"input_pair": "differential_pair_pmos",
               "load": "folded_cascode_load_pmos_input_single_output",
               "tail_current": "current_mirror_tail_pmos"}
PMOS_MIRROR = {**PMOS_FOLDED, "load": "active_load_nmos"}


@cache
def _circuits():
    """Every bandgap circuit, built once."""
    return tuple(synthesize(circuit_type="bandgap"))


def _circuit(variants: dict[str, str], circuits=None):
    """The bandgap with the given op-amp variants.

    :param variants: slot name -> variant name.
    :param circuits: the circuits to look in; every bandgap by default.
    :returns: the circuit.
    """
    return next(c for c in (circuits or _circuits())
                if all(c.variant_map[s].name == v for s, v in variants.items()))


def _device(circuit, ref: str):
    """One device of a circuit.

    :param circuit: the circuit.
    :param ref: the device's reference in the netlist.
    :returns: the device.
    """
    return next(d for r, d in circuit.devices if r == ref)


def _variants(names: dict[str, str]) -> dict:
    """A bandgap's variants by slot, from variant names.

    :param names: the op-amp's variant names by slot.
    :returns: the variants of those slots and of the bandgap's own two.
    """
    modules, _ = load_circuit_type("bandgap")
    by_name = {v.name: v for variants in modules.values() for v in variants}
    return {**{slot: by_name[name] for slot, name in names.items()},
            "current_sources": by_name["pmos_current_sources"],
            "pnp_core": by_name["pnp_core_voltage_mode"]}


# --- structure ---------------------------------------------------------------

def test_bandgap_modules_add_their_categories_to_the_op_amp_pool():
    modules, topologies = load_circuit_type("bandgap")
    assert [t.name for t in topologies] == [TEMPLATE]
    assert [v.name for v in modules["current_sources"]] == ["pmos_current_sources"]
    assert [v.name for v in modules["pnp_core"]] == ["pnp_core_voltage_mode"]
    assert [v.name for v in modules["input_pair"]] == \
        [v.name for v in load_modules()["input_pair"]]


def test_the_template_builds_thirty_bandgaps():
    """Of the 54 one-stage op-amps: the 24 with an NMOS pair, and the 6 with
    a PMOS pair into a folded cascode."""
    by_pair = {"nmos_input": [], "pmos_input": []}
    for circuit in _circuits():
        by_pair[circuit.variant_map["input_pair"].polarity].append(circuit)
    assert (len(_circuits()), len(by_pair["nmos_input"]), len(by_pair["pmos_input"])) == \
        (30, 24, 6)
    assert {c.variant_map["load"].name for c in by_pair["pmos_input"]} == \
        {"folded_cascode_load_pmos_input_single_output"}
    assert len(synthesize({"topology": "one_stage_opamp"})) == 54


def test_a_bandgap_has_a_bias_pin_and_one_output():
    assert _circuits()[0].external_ports == ["ibias", "vref", "vdd!", "gnd!"]


def test_the_op_amp_inside_is_the_op_amp_the_template_embeds():
    """Built from the bandgap's variants, it is an op-amp the synthesizer
    builds, with the same device names as in the bandgap."""
    bandgap = _circuits()[0]
    topology, opamp = equivalent_opamp(bandgap)
    assert topology.name == "one_stage_opamp"
    assert opamp in synthesize({"topology": "one_stage_opamp"})
    assert {ref for ref, _ in opamp.devices} < {ref for ref, _ in bandgap.devices}


def test_the_op_amp_holds_the_cores_two_nodes_by_the_sources_gate():
    """The node with the resistor drives the non-inverting input (``m1``): it
    rises faster with current, and the gate must then rise to turn the PMOS
    sources down."""
    for circuit in _circuits():
        assert _device(circuit, "m1_input_pair").terminals["g"] == "net_group"
        assert _device(circuit, "m2_input_pair").terminals["g"] == "net_unit"
        sources = [_device(circuit, f"mp{k}_current_sources") for k in (1, 2, 3)]
        assert [s.terminals["g"] for s in sources] == ["net_gate"] * 3
        assert [s.terminals["d"] for s in sources] == ["net_unit", "net_group", "vref"]
        assert _device(circuit, "m2_input_pair").terminals["d"] in ("net_gate", "net_fold2")


def test_every_pnp_is_diode_connected_with_a_resistor_over_the_group_and_the_output():
    circuit = _circuits()[0]
    emitters = {"q1": "net_unit", "q2": "pnp_core_e2", "q3": "pnp_core_e3"}
    for ref, emitter in emitters.items():
        assert _device(circuit, f"{ref}_pnp_core").terminals == \
            {"c": "gnd!", "b": "gnd!", "e": emitter}
    assert _device(circuit, "r1_pnp_core").terminals == {"t1": "net_group", "t2": "pnp_core_e2"}
    assert _device(circuit, "r2_pnp_core").terminals == {"t1": "vref", "t2": "pnp_core_e3"}
    assert "q2_pnp_core gnd! gnd! pnp_core_e2 pnp" in to_flat_spice(circuit)


# --- the current-source gate rule --------------------------------------------

@pytest.mark.parametrize("names, reachable", [
    (NMOS_TELESCOPIC, True),
    (NMOS_MIRROR, True),
    ({**NMOS_MIRROR, "load": "resistor_load_vdd"}, True),
    ({**NMOS_MIRROR, "load": "folded_cascode_load_nmos_input_single_output"}, True),
    (PMOS_FOLDED, True),
    (PMOS_MIRROR, False),
    ({**PMOS_MIRROR, "load": "resistor_load_gnd"}, False),
    ({**PMOS_MIRROR, "load": "telescopic_cascode_load_pmos"}, False),
    ({**PMOS_MIRROR, "load": "telescopic_cascode_load_wideswing_pmos"}, False),
])
def test_the_gate_is_reachable_from_an_nmos_pair_or_a_folded_cascode(names, reachable):
    template = load_builtin_template(TEMPLATE)
    assert is_source_gate_reachable(template, _variants(names)) is reachable


def test_a_pmos_gate_near_the_supply_suits_an_nmos_pair():
    sources = _variants(NMOS_MIRROR)["current_sources"]
    assert required_pair_type(sources, port="gate") == "nmos"
    assert required_pair_type(sources) is None          # nothing gates `in`


def test_the_rule_leaves_templates_without_current_sources_alone():
    """An LDO's PMOS-pair error amplifier still builds."""
    variants = _variants(PMOS_MIRROR)
    assert is_source_gate_reachable(load_builtin_template("ldo_one_stage_ea"), variants)
    assert is_source_gate_reachable(load_builtin_template("one_stage_opamp"), variants)


# --- simulation (requires ngspice) -------------------------------------------

def ngspice(test):
    """Mark ``test`` ``spice`` and skip it when ngspice is not on PATH."""
    skip = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
    return pytest.mark.spice(skip(test))


def _hand_sized(circuit):
    """A bandgap's netlist and a sizing set by hand.

    The op-amp is sized by the op-amp sizer to ``OPAMP_SPEC``; the current
    sources, the resistors and the PNP count are the constants above.

    :param circuit: a bandgap circuit.
    :returns: ``(flat netlist text, sizing)``.
    """
    tech = load_tech("gf180mcu")
    sizing = size_embedded_opamp(recognize_embedded_opamp(circuit), tech, OPAMP_SPEC)
    sources = {ref: TransistorSizing(ref, SOURCE_W_UM, SOURCE_L_UM, IBIAS, VDD - V_GATE, 0.2)
               for ref in (f"mp{k}_current_sources" for k in (1, 2, 3))}
    return to_flat_spice(circuit), replace(
        sizing, transistors={**sizing.transistors, **sources},
        resistors={**sizing.resistors, "r1_pnp_core": R1_OHM, "r2_pnp_core": R2_OHM},
        bjt_counts={"q2_pnp_core": PNP_RATIO})


def _over_temperature(circuit, temps: tuple[float, float, float] = (-40.0, 125.0, 55.0)):
    """Size a bandgap by hand (:func:`_hand_sized`) and solve it over
    temperature.

    The solver is pointed at the working state (``.nodeset``); whether a
    circuit gets there by itself is the start-up check's question (#499).

    :param circuit: a bandgap circuit.
    :param temps: the sweep's first temperature, last temperature and step,
        in °C.
    :returns: ``(vref, unit, group)``, each an array over the temperatures,
        in V; ``None`` when ngspice gives no result.
    """
    tech = load_tech("gf180mcu")
    netlist, sizing = _hand_sized(circuit)
    name, ports, body = parse_subckt(netlist)
    body = inject_sizes(body, sizing)
    vectors = ["v(vref)", "v(xdut.net_unit)", "v(xdut.net_group)"]
    deck = (dut(tech, name, body).replace("__PORTS__", " ".join(ports)) + PRECISE_OPTIONS
            + supply_and_bias(VDD, IBIAS, sink=iref_sink(body))
            + f"Xdut ibias vref vdd 0 {name}\n"
            + f".nodeset v(vref)=1.2 v(xdut.net_unit)={V_PNP} v(xdut.net_group)={V_PNP}\n"
            + f".control\n{temperature_sweep(*temps, vectors)}\n.endc\n.end\n")
    table = run(deck)
    return None if table is None else read_sweep(table, len(vectors))[1]


@ngspice
@pytest.mark.parametrize("names, split_mv", [(NMOS_TELESCOPIC, 0.5), (PMOS_FOLDED, 0.5),
                                             (NMOS_MIRROR, 5.0)])
def test_a_sized_bandgap_holds_its_output_over_temperature(names, split_mv):
    """From −40 to 125 °C the output stays near 1.2 V and the op-amp holds
    the core's two nodes together.  A cascode op-amp, with over 80 dB of
    gain, keeps the output within 1 %; a plain mirror's 44 dB leaves the
    nodes a few millivolts apart and the output within 3 %."""
    vref, unit, group = _over_temperature(_circuit(names))
    assert np.abs(unit - group).max() < split_mv * 1e-3
    assert vref == pytest.approx(1.2, rel=0.01 if split_mv < 1.0 else 0.03)
    assert unit[0] > unit[-1] + 0.2                     # a PNP's voltage falls as it warms


@ngspice
def test_a_pmos_pair_into_a_mirror_cannot_hold_the_gate(monkeypatch):
    """The combination the rule drops, built with the rule switched off: the
    op-amp's output stops below the level the sources' gate needs, so the
    core's nodes sit tens of millivolts apart and the output is far from
    1.2 V."""
    monkeypatch.setattr(synthesizer, "is_source_gate_reachable", lambda *_: True)
    unruled = synthesize(circuit_type="bandgap")
    assert len(unruled) == 54
    vref, unit, group = _over_temperature(_circuit(PMOS_MIRROR, unruled))
    assert np.abs(unit - group).min() > 50e-3
    assert np.abs(vref - 1.2).min() > 0.5


@ngspice
def test_every_bandgap_simulates():
    """Each circuit reaches an operating point with its output inside the
    rails.  Whether it meets a reference's spec depends on its op-amp, which
    the bandgap sizer checks (#500): a resistor load's gain is too low to
    hold the loop."""
    regulating = 0
    for circuit in _circuits():
        solved = _over_temperature(circuit, (27.0, 27.0, 1.0))
        assert solved is not None, circuit.name
        vref = solved[0][0]
        assert 0.0 <= vref <= VDD, circuit.name
        regulating += abs(vref - 1.2) < 0.05
    assert regulating == 24
