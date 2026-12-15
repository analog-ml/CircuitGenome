"""Tests for the GF180MCU PDK integration (corner-library + subckt gm/Id tech).

The GF180 tech selects devices via a corner ``.lib`` and instantiates PDK
subcircuits (``nmos_3p3``/``pmos_3p3``), unlike PTM's flat ``.include`` of
``.model nmos``/``pmos`` cards.  These tests cover the schema, the ngspice
deck-generation differences, and that sizing dispatches to the gm/Id path
(only the mismatch check runs ngspice — the rest exercise the pure machinery).
"""
from pathlib import Path

import numpy as np
import pytest

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.sizer.spice import netlist
from circuitgenome.sizer.spice.ngspice import ngspice_available, run
from circuitgenome.sizer import load_tech, size_circuit, SizingSpec
from circuitgenome.synthesizer.loader import load_topologies

from tests.synthesized import ACTIVE_LOAD_TWO_STAGE, two_stage_netlist

_TOPO = "two_stage_opamp_single_ended"


def test_gf180_tech_loads_lib_and_device_map():
    tech = load_tech("gf180mcu")
    assert tech.spice_model is None and tech.spice_lib is not None
    assert Path(tech.spice_lib.file).exists()
    assert Path(tech.spice_lib.design).exists()
    assert tech.spice_lib.corner == "typical"
    assert set(tech.spice_lib.corners) == {"typical", "ss", "ff", "sf", "fs"}
    assert tech.device_map == {"nmos": "nmos_3p3", "pmos": "pmos_3p3",
                               "pnp": "vpnp_10x10"}
    assert tech.spice_lib.mismatch_switch == "sw_stat_mismatch"
    # A LUT is what routes a tech to the gm/Id pipeline (see size_circuit).
    assert tech.gmid_lut is not None


def test_gf180_emit_model_selects_corner():
    tech = load_tech("gf180mcu")
    nominal = netlist._emit_model(tech)
    assert ".include" in nominal and "design.ngspice" in nominal
    assert '.lib "' in nominal and "sm141064.ngspice" in nominal
    assert nominal.rstrip().endswith("typical")
    assert netlist._emit_model(tech, "ff").rstrip().endswith("ff")
    # PTM stays a flat .include (no .lib).
    assert ".lib" not in netlist._emit_model(load_tech("ptm45"))
    assert "sw_stat_mismatch" not in nominal   # matched by default


def test_gf180_emit_model_mismatch_seed():
    """A mismatch seed turns the PDK's per-device mismatch on — after the
    design file that sets it to 0 — and fixes ngspice's seed (repeatable
    draws).  PTM has no mismatch model to turn on."""
    lines = netlist._emit_model(load_tech("gf180mcu"),
                             mismatch_seed=3).strip().splitlines()
    assert lines[-2:] == [".param sw_stat_mismatch=1", ".option seed=3"]
    assert "design.ngspice" in lines[0] and lines[1].startswith(".lib")
    with pytest.raises(ValueError, match="no mismatch model"):
        netlist._emit_model(load_tech("ptm45"), mismatch_seed=3)


def test_gf180_mismatch_coefficients_load():
    tech = load_tech("gf180mcu")
    nmos, pmos = tech.nmos.mismatch, tech.pmos.mismatch
    assert (nmos.a_vt, pmos.a_vt) == (7.148e-3, 6.66e-3)
    assert (nmos.dw_um, nmos.dl_um) == (pmos.dw_um, pmos.dl_um) == (0.1, -0.15)
    # A 1 µm × 0.28 µm pair: 7.148 mV·µm over √(1.1 µm × 0.13 µm).
    assert nmos.sigma_delta_vth(1.0, 0.28) == pytest.approx(18.90e-3, rel=1e-3)
    assert nmos.width_for_sigma(nmos.sigma_delta_vth(3.0, 0.5), 0.5) == pytest.approx(3.0)
    assert load_tech("ptm45").nmos.mismatch is None


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.parametrize("dtype", ["nmos", "pmos"])
@pytest.mark.parametrize("w_um, l_um", [(1.0, 0.28), (4.0, 1.0)])
def test_gf180_mismatch_coefficients_match_the_pdk(dtype, w_um, l_um):
    """The tech file's area rule against the PDK's own draws: 300 diode-connected
    devices carry the same current, so their gate voltages spread as their
    thresholds do.  One device's spread is the pair's over √2."""
    tech = load_tech("gf180mcu")
    devices = 300
    deck = "* mismatch check\n" + netlist._emit_model(tech, mismatch_seed=1) + "Vdd vdd 0 3.3\n"
    for k in range(devices):
        if dtype == "nmos":
            deck += f"I{k} vdd g{k} 10u\nX{k} g{k} g{k} 0 0"
        else:
            deck += f"I{k} g{k} 0 10u\nX{k} g{k} g{k} vdd vdd"
        deck += f" {tech.device_map[dtype]} w={w_um}u l={l_um}u\n"
    probes = " ".join(f"v(g{k})" for k in range(devices))
    table = run(deck + f".control\nop\nwrdata __OUT__ {probes}\n.endc\n.end\n")
    spread = np.std(table[0, 1::2], ddof=1)
    expected = getattr(tech, dtype).mismatch.sigma_delta_vth(w_um, l_um) / np.sqrt(2)
    assert spread == pytest.approx(expected, rel=0.12)


def test_gf180_device_translation_m_to_x():
    tech = load_tech("gf180mcu")
    body = ["m1_input_pair net1 in1 net2 net2 pmos W=10.0u L=0.56u",
            "c1_compensation net2 out 1p"]
    out = netlist._emit_body(tech, body)
    assert out[0] == "x1_input_pair net1 in1 net2 net2 pmos_3p3 w=10.0u l=0.56u"
    assert out[1] == "c1_compensation net2 out 1p"  # non-MOS untouched
    # PTM (no device_map) leaves the M-device line unchanged.
    assert netlist._emit_body(load_tech("ptm45"), body) == body


def test_gf180_op_handle_is_nested():
    tech = load_tech("gf180mcu")
    assert netlist.dev_prefix(tech, "m1_input_pair", "pmos") == "@m.xdut.x1_input_pair.m0"
    assert netlist.dev_prefix(load_tech("ptm45"), "m1_input_pair", "pmos") == "@m.xdut.m1_input_pair"


def test_device_handle_and_um_units():
    """Per-polarity OP handles + micron W/L for a wl_units="um" PDK (sky130)."""
    import dataclasses
    tech = dataclasses.replace(
        load_tech("gf180mcu"),
        device_map={"nmos": "sky130_fd_pr__nfet_01v8", "pmos": "sky130_fd_pr__pfet_01v8"},
        device_handle={"nmos": "msky130_fd_pr__nfet_01v8", "pmos": "msky130_fd_pr__pfet_01v8"},
        wl_units="um",
    )
    assert (netlist.dev_prefix(tech, "m1_input_pair", "pmos")
            == "@m.xdut.x1_input_pair.msky130_fd_pr__pfet_01v8")
    assert (netlist.dev_prefix(tech, "m5_tail", "nmos")
            == "@m.xdut.x5_tail.msky130_fd_pr__nfet_01v8")
    # µm units: the SI micro suffix is dropped (bare numbers = microns under
    # the library's `.option scale=1.0u`); non-MOS lines untouched.
    body = ["m1_input_pair net1 in1 net2 net2 pmos W=10.00000u L=0.56000u",
            "c1_compensation net2 out 1p"]
    out = netlist._emit_body(tech, body)
    assert out[0] == ("x1_input_pair net1 in1 net2 net2 "
                      "sky130_fd_pr__pfet_01v8 w=10.00000 l=0.56000")
    assert out[1] == "c1_compensation net2 out 1p"


def test_gf180_pdk_netlist_keeps_si_units():
    """The PDK-native export keeps GF180's meter (SI-suffix) W/L convention."""
    tech = load_tech("gf180mcu")
    sized = (".subckt c1 in1 out vdd! gnd!\n"
             "m1_input_pair net1 in1 net2 net2 pmos W=10.00000u L=0.56000u\n"
             ".ends\n")
    out = netlist.pdk_netlist(sized, tech)
    assert ".include" in out and "design.ngspice" in out
    assert '.lib "' in out and '" typical' in out
    assert ("x1_input_pair net1 in1 net2 net2 "
            "pmos_3p3 w=10.00000u l=0.56000u") in out


def _active_load_size():
    """Size an active-load two-stage circuit at GF180; return the gm/Id result."""
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=40e-6, cl=2e-12,
                      second_stage_current_ratio=2.0, gain_min_db=45,
                      gbw_min_hz=8e5, phase_margin_min_deg=60, slew_rate_min_vps=2e5)
    topo = next(t for t in load_topologies() if t.name == _TOPO)
    tech = load_tech("gf180mcu")
    parsed = parse(two_stage_netlist(ACTIVE_LOAD_TWO_STAGE))
    fbr = assign_slots(recognize(parsed), topo)
    return size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)


def test_gf180_sizes_via_gmid_path():
    """GF180 sizing runs the gm/Id pipeline (pure — no ngspice) and picks L on grid."""
    r = _active_load_size()
    assert r.solver_status == "GMID"
    assert r.transistors
    # Lengths land on the GF180 grid (Lmin 0.28 µm).
    assert all(s.l_um >= 0.28 - 1e-9 for s in r.transistors.values())


# --------------------------------------------------------------------------- #
# Devices wider than one PDK device: parallel fingers
# --------------------------------------------------------------------------- #
def test_width_grid_total_snap_has_no_upper_bound():
    """A total width snaps to the step and floors at min, but is not capped:
    the netlist splits it into devices of at most ``max`` each."""
    w = load_tech("gf180mcu").width
    assert w.snap_total(3.0 * w.max) == pytest.approx(3.0 * w.max)
    assert w.snap_total(0.0) == pytest.approx(w.min)
    assert w.snap(3.0 * w.max) == pytest.approx(w.max)   # snap still clamps


def test_wide_device_is_emitted_as_parallel_fingers():
    from circuitgenome.sizer.models import SizingResult, TransistorSizing
    s = TransistorSizing(ref="mp1_third_stage", w_um=200.0, l_um=1.12,
                         ids_a=1e-4, vgs_v=-1.0, vds_sat_v=0.2, fingers=2)
    result = SizingResult(transistors={"mp1_third_stage": s}, resistors={},
                          capacitors={}, metrics={}, margins={},
                          solver_status="GMID")
    body = ["mp1_third_stage out bias vdd vdd pmos"]
    lines = netlist.inject_sizes(body, result)
    assert lines == [
        "mp1_third_stage out bias vdd vdd pmos W=100.00000u L=1.12000u",
        "mp1_third_stage__f2 out bias vdd vdd pmos W=100.00000u L=1.12000u",
    ]


def test_gf180_sizing_marks_devices_wider_than_one_pdk_device():
    """Every device keeps its total width; one past ``width.max`` is split
    into the fewest fingers that each fit."""
    r = _active_load_size()
    w_max = load_tech("gf180mcu").width.max
    for s in r.transistors.values():
        assert s.w_um / s.fingers <= w_max + 1e-9
        assert s.fingers == 1 or s.w_um / (s.fingers - 1) > w_max
