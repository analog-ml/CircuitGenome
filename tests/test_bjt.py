"""The PNP as a device kind (issue #496): the unit PNP's table
(``sizer/devices/bjt_table.py``), and a bipolar transistor in the
synthesizer's netlist and the sizer's decks."""
import math

import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.devices.bjt_table import BjtTable, load_bjt_table
from circuitgenome.sizer.models import SizingResult
from circuitgenome.sizer.spice.netlist import (
    dut,
    has_bjt,
    inject_sizes,
    parse_subckt,
    pdk_netlist,
    sized_netlist,
)
from circuitgenome.sizer.spice.ngspice import PRECISE_OPTIONS, ngspice_available, run
from circuitgenome.synthesizer.models import Device, SynthesizedCircuit
from circuitgenome.synthesizer.netlist import to_flat_spice

TECH = load_tech("gf180mcu")
TABLE = BjtTable(TECH.bjt_table)

#: Boltzmann's constant over the electron charge, in V/K.
K_OVER_Q = 8.617333e-5

#: Two diode-connected PNPs, the second to be sized as eight in parallel.
PAIR = """.subckt pair a b gnd!
q1_core gnd! gnd! a pnp
q2_core gnd! gnd! b pnp
.ends
"""
#: A circuit without a bipolar transistor.
MOS_ONLY = """.subckt stage in out vdd! gnd!
m1 out in gnd! gnd! nmos
r1 vdd! out 1k
.ends
"""


def ngspice(test):
    """Mark ``test`` ``spice`` and skip it when ngspice is not on PATH."""
    skip = pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
    return pytest.mark.spice(skip(test))


def _counts(**counts) -> SizingResult:
    """A sizing that holds only bipolar counts.

    :param counts: device ref -> unit devices in parallel.
    :returns: the sizing.
    """
    return SizingResult({}, {}, {}, {}, {}, "OPTIMAL", bjt_counts=counts)


# --- the table ---------------------------------------------------------------

def test_only_gf180_has_a_unit_pnp():
    """Its vendored library holds bipolar models; sky130's holds MOSFETs
    only."""
    assert TECH.bjt_table.endswith("gf180mcu_bjt.npz")
    assert TECH.device_map["pnp"] == "vpnp_10x10"
    assert TECH.spice_lib.bjt_corners["typical"] == "bjt_typical"
    for name in ("sky130", "ptm45", "generic"):
        tech = load_tech(name)
        assert tech.bjt_table is None and "pnp" not in (tech.device_map or {})


def test_the_table_spans_a_references_currents_and_temperatures():
    assert (TABLE.i_axis[0], TABLE.i_axis[-1]) == (pytest.approx(1e-8), pytest.approx(1e-3))
    assert (TABLE.temp_axis[0], TABLE.temp_axis[-1]) == (-55.0, 150.0)
    assert load_bjt_table(TECH.bjt_table) is load_bjt_table(TECH.bjt_table)


def test_the_voltage_falls_as_the_pnp_warms():
    """About 1.8 mV per °C at 10 µA: 809 mV at −40 °C, 507 mV at 125 °C."""
    cold, hot = TABLE.veb(10e-6, -40.0), TABLE.veb(10e-6, 125.0)
    assert (cold, hot) == (pytest.approx(0.809, abs=1e-3), pytest.approx(0.507, abs=1e-3))
    assert (hot - cold) / 165.0 == pytest.approx(-1.83e-3, abs=0.02e-3)


@pytest.mark.parametrize("temp_c", [-40.0, 27.0, 125.0])
def test_two_current_densities_differ_by_a_voltage_that_rises_with_temperature(temp_c):
    """One PNP against eight in parallel at the same current:
    ``(kT/q)·ln 8``, to 1 %."""
    difference = TABLE.veb(10e-6, temp_c) - TABLE.veb(10e-6, temp_c, count=8)
    assert difference == pytest.approx(K_OVER_Q * (temp_c + 273.15) * math.log(8), rel=0.01)


def test_parallel_devices_share_the_current():
    assert TABLE.veb(80e-6, 27.0, count=8) == pytest.approx(TABLE.veb(10e-6, 27.0))


@pytest.mark.parametrize("current_a, temp_c, count, outside", [
    (9e-9, 27.0, 1, "9e-09 A a device at 27 °C"),
    (1.1e-3, 27.0, 1, "0.0011 A a device at 27 °C"),
    (50e-9, 27.0, 8, "6.25e-09 A a device at 27 °C"),       # each of eight carries 6.25 nA
    (10e-6, -60.0, 1, "1e-05 A a device at -60 °C"),
    (10e-6, 151.0, 1, "1e-05 A a device at 151 °C")])
def test_outside_the_table_is_refused(current_a, temp_c, count, outside):
    """A reading held at the table's edge would look like any other."""
    with pytest.raises(ValueError, match="The PNP table covers 1e-08 to 0.001 A a device "
                                         f"and -55 to 150 °C; {outside} is outside it"):
        TABLE.veb(current_a, temp_c, count)


def test_the_tables_edges_are_inside_it():
    """Rounding in the caller's arithmetic does not put an edge outside:
    three devices sharing 30 nA carry a hair under the table's 10 nA."""
    assert 3e-8 / 3 < TABLE.i_axis[0]
    assert TABLE.veb(3e-8, 27.0, count=3) == TABLE.veb(1e-8, 27.0)
    assert TABLE.veb(1e-3, -55.0) > TABLE.veb(1e-3, 150.0)


@ngspice
@pytest.mark.parametrize("current_a, temp_c, count", [
    (3.3e-6, 37.5, 1), (47e-6, -12.0, 1), (10e-6, 88.0, 8), (0.25e-6, 141.0, 4)])
def test_the_table_reads_like_ngspice_between_its_grid_points(current_a, temp_c, count):
    """To a tenth of a millivolt."""
    name, ports, body = parse_subckt(PAIR)
    body = inject_sizes(body, _counts(q1_core=count))
    deck = (dut(TECH, name, body).replace("__PORTS__", " ".join(ports))
            + f"I1 0 a dc {current_a}\nI2 0 b dc 1u\nXdut a b 0 {name}\n" + PRECISE_OPTIONS
            + f".control\ndc temp {temp_c} {temp_c} 1\nwrdata __OUT__ v(a)\n.endc\n.end\n")
    measured = run(deck)[0, 1]
    assert TABLE.veb(current_a, temp_c, count) == pytest.approx(measured, abs=1e-4)


# --- the netlist -------------------------------------------------------------

def test_the_synthesizer_writes_a_pnp_as_collector_base_emitter():
    circuit = SynthesizedCircuit("ref", "none", {}, ["a", "gnd!"], [
        ("q1_core", Device("q1", "pnp", {"e": "a", "b": "gnd!", "c": "gnd!"}))])
    assert to_flat_spice(circuit).splitlines()[1] == "q1_core gnd! gnd! a pnp"


def test_a_pnps_size_is_a_count_of_unit_devices():
    """Written as ``m=``; a PNP the result leaves out stays a single device."""
    name, ports, body = parse_subckt(PAIR)
    assert has_bjt(body) and not has_bjt(parse_subckt(MOS_ONLY)[2])
    sized = inject_sizes(body, _counts(q2_core=8))
    assert sized == ["q1_core gnd! gnd! a pnp", "q2_core gnd! gnd! b pnp m=8"]
    assert "q2_core gnd! gnd! b pnp m=8" in sized_netlist(PAIR, _counts(q2_core=8))


def test_a_deck_instantiates_the_unit_pnp_and_loads_its_models():
    name, ports, body = parse_subckt(PAIR)
    deck = dut(TECH, name, inject_sizes(body, _counts(q2_core=8)))
    assert "xq1_core gnd! gnd! a vpnp_10x10\n" in deck
    assert "xq2_core gnd! gnd! b vpnp_10x10 m=8\n" in deck
    libs = [line.split()[-1] for line in deck.splitlines() if line.startswith(".lib")]
    assert libs == ["typical", "bjt_typical"]


@pytest.mark.parametrize("corner, section", [
    ("ss", "bjt_ss"), ("ff", "bjt_ff"), ("sf", "bjt_typical"), ("fs", "bjt_typical")])
def test_each_corner_loads_its_bipolar_section(corner, section):
    """The library has three bipolar sections; the two skewed MOSFET corners
    take the typical one."""
    name, ports, body = parse_subckt(PAIR)
    libs = [line.split()[-1] for line in dut(TECH, name, body, corner).splitlines()
            if line.startswith(".lib")]
    assert libs == [corner, section]


def test_a_deck_without_a_pnp_is_unchanged():
    """The bipolar models are loaded only for a circuit that has a bipolar
    transistor: every existing deck keeps its one ``.lib`` line."""
    name, ports, body = parse_subckt(MOS_ONLY)
    for corner in (None, "ss"):
        deck = dut(TECH, name, body, corner)
        assert sum(line.startswith(".lib") for line in deck.splitlines()) == 1
        assert "bjt" not in deck


def test_the_pdk_export_loads_the_bipolar_models_too():
    exported = pdk_netlist(sized_netlist(PAIR, _counts(q2_core=8)), TECH)
    assert [line.split()[-1] for line in exported.splitlines()
            if line.startswith(".lib")] == ["typical", "bjt_typical"]
    assert "xq2_core gnd! gnd! b vpnp_10x10 m=8" in exported
    assert "bjt" not in pdk_netlist(MOS_ONLY, TECH)


@pytest.mark.parametrize("name", ["sky130", "ptm45", "generic"])
def test_a_technology_without_a_pnp_refuses_one(name):
    subckt, ports, body = parse_subckt(PAIR)
    with pytest.raises(ValueError, match="has no PNP"):
        dut(load_tech(name), subckt, body)


@ngspice
def test_a_sized_pnp_pair_simulates_over_temperature():
    """Through the deck builder: one PNP against eight, 10 µA each, from −40
    to 125 °C.  The difference rises from 41.9 mV to 71.6 mV."""
    name, ports, body = parse_subckt(PAIR)
    deck = (dut(TECH, name, inject_sizes(body, _counts(q2_core=8)))
            .replace("__PORTS__", " ".join(ports))
            + f"I1 0 a dc 10u\nI2 0 b dc 10u\nXdut a b 0 {name}\n" + PRECISE_OPTIONS
            + ".control\ndc temp -40 125 165\nwrdata __OUT__ v(a) v(b)\n.endc\n.end\n")
    table = run(deck)
    difference = table[:, 1] - table[:, 3]
    assert difference == pytest.approx([41.9e-3, 71.6e-3], abs=0.1e-3)
