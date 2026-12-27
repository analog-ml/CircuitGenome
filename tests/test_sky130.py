"""Tests for the SKY130 PDK integration (corner-library + subckt tech).

Like GF180, sky130 selects devices via a corner ``.lib`` and instantiates PDK
subcircuits — but its subckts take ``w=``/``l=`` in microns (the library sets
``.option scale=1.0u``) and name the internal BSIM4 instance after the cell
(``msky130_fd_pr__nfet_01v8``) instead of GF180's ``m0``, exercising the
``wl_units``/``device_handle`` tech fields.  All pure — none require ngspice.
"""
import ntpath
from pathlib import Path

import pytest

from circuitgenome.sizer.spice import netlist
from circuitgenome.sizer.devices.gmid_lut import GmIdLut
from circuitgenome.sizer import load_tech


def test_sky130_tech_loads_lib_and_maps():
    tech = load_tech("sky130")
    assert tech.spice_model is None and tech.spice_lib is not None
    assert Path(tech.spice_lib.file).exists()
    assert tech.spice_lib.design is None  # globals live in the .lib sections
    assert tech.spice_lib.corner == "tt"
    assert tech.spice_lib.corners == ["tt", "ss", "ff", "sf", "fs"]
    assert tech.device_map == {"nmos": "sky130_fd_pr__nfet_01v8",
                               "pmos": "sky130_fd_pr__pfet_01v8"}
    assert tech.device_handle == {"nmos": "msky130_fd_pr__nfet_01v8",
                                  "pmos": "msky130_fd_pr__pfet_01v8"}
    assert tech.wl_units == "um"
    assert tech.spice_lib.mismatch_switch == "mc_mm_switch"
    # 1.8 V core grids: sky130 bins cover W>=0.42 (both polarities), L>=0.15.
    assert tech.width.min == 0.42 and tech.length.min == 0.15
    # width.max must stay < 100 µm: the PDK model bin wmax=100 µm is an EXCLUSIVE
    # bound, so a device snapped to exactly 100 µm hits no bin and aborts ngspice
    # ("could not find a valid modelname"), misreported as .op non-convergence (#77).
    assert tech.width.max < 100.0
    # gm/Id tech: square-law params and vth are decoupled (issue #158) —
    # the LUT supplies every operating-point voltage, including the seed.
    assert tech.nmos.vth is None and tech.pmos.vth is None
    assert tech.nmos.mu_cox is None and tech.nmos.lam is None


def test_sky130_emit_model_selects_corner():
    tech = load_tech("sky130")
    nominal = netlist._emit_model(tech)
    assert '.lib "' in nominal and "sky130.lib.spice" in nominal
    assert nominal.rstrip().endswith("tt")
    assert ".include" not in nominal  # no separate design file
    assert netlist._emit_model(tech, "ss").rstrip().endswith("ss")


def test_sky130_emit_model_mismatch_seed():
    """The switch is set inside each corner section, so the override must
    follow the ``.lib`` line."""
    lines = netlist._emit_model(load_tech("sky130"), "ff",
                             mismatch_seed=5).strip().splitlines()
    assert lines[0].startswith(".lib") and lines[0].endswith("ff")
    assert lines[1:] == [".param mc_mm_switch=1", ".option seed=5"]


def test_sky130_device_translation_um_units():
    tech = load_tech("sky130")
    body = ["m1_input_pair net1 in1 net2 net2 pmos W=10.00000u L=0.56000u",
            "c1_compensation net2 out 1p"]
    out = netlist._emit_body(tech, body)
    # Subckt instance with bare micron numbers (scale=1.0u in the library).
    assert out[0] == ("x1_input_pair net1 in1 net2 net2 "
                      "sky130_fd_pr__pfet_01v8 w=10.00000 l=0.56000")
    assert out[1] == "c1_compensation net2 out 1p"


def test_sky130_dispatches_to_gmid_lut():
    tech = load_tech("sky130")
    # A LUT is what routes a tech to the gm/Id pipeline (see size_circuit).
    assert tech.gmid_lut is not None and Path(tech.gmid_lut).exists()
    lut = GmIdLut(tech.gmid_lut)
    # Physical spot checks at Lmin: nfet vgs near its ~0.72 V threshold at
    # moderate inversion, and both polarities within the 1.8 V supply.
    assert 0.6 < lut.vgs("nmos", 15.0, 0.15) < 0.85
    assert 0.55 < lut.vgs("pmos", 15.0, 0.15) < 0.8
    assert 0.0 < lut.vgs("nmos", 6.0, 0.15) < 1.8
    # Current density falls from strong to weak inversion.
    assert lut.id_per_w("nmos", 6.0, 0.15) > lut.id_per_w("nmos", 20.0, 0.15)


def test_sky130_pdk_netlist_export():
    """PDK-native sibling: .lib header + subckt devices + micron W/L."""
    import pytest
    tech = load_tech("sky130")
    sized = (".subckt circuit_0001 in1 out vdd! gnd!\n"
             "m1_input_pair net1 in1 net2 net2 pmos W=10.00000u L=0.56000u\n"
             "c1_compensation net1 out 1.2500p\n"
             "r1_load net1 gnd! 4496.2975\n"
             ".ends\n")
    out = netlist.pdk_netlist(sized, tech)
    assert f'.lib "{tech.spice_lib.file}" tt' in out
    assert ("x1_input_pair net1 in1 net2 net2 "
            "sky130_fd_pr__pfet_01v8 w=10.00000 l=0.56000") in out
    # Passives and the subckt wrapper survive untouched.
    assert "c1_compensation net1 out 1.2500p" in out
    assert "r1_load net1 gnd! 4496.2975" in out
    assert out.rstrip().endswith(".ends")
    # base_dir relativizes the header path.
    rel = netlist.pdk_netlist(sized, tech, base_dir=Path(tech.spice_lib.file).parent)
    assert '.lib "sky130.lib.spice" tt' in rel
    # No PDK form exists for a flat-model tech.
    with pytest.raises(ValueError):
        netlist.pdk_netlist(sized, load_tech("ptm45"))


def test_pdk_netlist_exports_to_another_drive(monkeypatch):
    """Windows has no relative path between two drives, so the header's is absolute."""
    tech = load_tech("sky130")
    # The Windows rules on every platform: no library here is on drive Z.
    monkeypatch.setattr(netlist.os.path, "relpath", ntpath.relpath)
    out = netlist.pdk_netlist(".subckt c out gnd!\nr1 out gnd! 1000\n.ends\n", tech,
                              base_dir="Z:\\designs")
    assert f'.lib "{tech.spice_lib.file}" tt' in out


def test_sky130_op_handle_is_per_polarity():
    tech = load_tech("sky130")
    assert (netlist.dev_prefix(tech, "m1_input_pair", "pmos")
            == "@m.xdut.x1_input_pair.msky130_fd_pr__pfet_01v8")
    assert (netlist.dev_prefix(tech, "m5_tail", "nmos")
            == "@m.xdut.x5_tail.msky130_fd_pr__nfet_01v8")


@pytest.mark.parametrize("input_pair", [
    "differential_pair_pmos",
    "differential_pair_pmos_degenerated",
])
def test_sky130_fd_cascode_tail_without_headroom_is_bias_infeasible(input_pair):
    """At 1.8 V a PMOS pair biased at Vcm = 0.9 V sits ~0.81 V below its
    source, leaving ~85 mV for a two-device cascode tail that needs ~250 mV of
    stacked Vdsat: SPICE puts both tail devices in triode and the tail sources
    ~13 of its 20 µA.  The sizer must say so.  A source-degenerated pair puts
    a resistor between each device's source and the tail, and the check used
    to start its walk down the tail stack from the device's source, find no
    tail there, and pass (the same node mistake as issue #224)."""
    from circuitgenome.recognizer import parse, recognize
    from circuitgenome.recognizer.functional_block_recognizer import assign_slots
    from circuitgenome.synthesizer.loader import load_modules, load_topologies
    from circuitgenome.synthesizer.netlist import to_flat_spice
    from circuitgenome.synthesizer.synthesizer import enumerate_circuits
    from circuitgenome.sizer import SizingSpec, size_circuit

    want = {"input_pair": input_pair,
            "load": "folded_cascode_load_pmos_input_differential_output",
            "tail_current": "cascode_current_mirror_tail_pmos"}
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_fully_differential")
    circ = next(c for c in enumerate_circuits(topo, load_modules(), config={})
                if all(c.variant_map[k].name == v for k, v in want.items()))
    parsed = parse(to_flat_spice(circ, name="dut"))
    spec = SizingSpec(vdd=1.8, vss=0.0, ibias=20e-6, cl=2e-12,
                      second_stage_current_ratio=2.5, gain_min_db=50,
                      gbw_min_hz=2e6, phase_margin_min_deg=60)
    result = size_circuit(parsed, recognize(parsed),
                          assign_slots(recognize(parsed), topo), topo,
                          load_tech("sky130"), spec)
    assert not result.bias_feasible
    assert any("cascode tail current source cannot bias" in w
               for w in result.warnings), result.warnings
