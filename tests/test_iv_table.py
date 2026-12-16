"""Tests for the large-signal I–V table (``sizer/devices/iv_table.py``,
issue #415): it reads like a fresh PDK simulation off its grid, agrees with
the gm/Id table where the two overlap, and gives switch resistances and
thresholds."""
import re

import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.devices.gmid_lut import GmIdLut
from circuitgenome.sizer.devices.iv_table import IvTable
from circuitgenome.sizer.spice.netlist import dut
from circuitgenome.sizer.spice.ngspice import ngspice_available, run_capture

TECH = load_tech("gf180mcu")
IV = IvTable(TECH.iv_table)


def test_gf180_and_sky130_ship_an_iv_table():
    assert TECH.iv_table.endswith("gf180mcu_iv.npz")
    assert load_tech("sky130").iv_table.endswith("sky130_iv.npz")
    assert load_tech("ptm45").iv_table is None


def test_the_sky130_table_spans_its_supply():
    iv = IvTable(load_tech("sky130").iv_table)
    assert (iv.vgs_axis[0], iv.vgs_axis[-1], len(iv.vgs_axis)) == (0.0, 1.8, 67)


@pytest.mark.parametrize("name, half_supply, tolerance",
                         [("gf180mcu", 1.65, 0.03), ("sky130", 0.9, 0.06)])
def test_it_agrees_with_the_gm_id_table_where_both_are_measured(name, half_supply, tolerance):
    """At every gm/Id table point, a saturated device at Vds = Vdd/2: the
    current density at that point's Vgs matches to 3 % on GF180.  On sky130
    the PMOS at L = 0.22 µm, between the I–V table's 0.21 and 0.25 µm, is
    read up to 6 % high: its current bends more over that step than the
    table's interpolation between the two follows."""
    tech = load_tech(name)
    gmid, iv = GmIdLut(tech.gmid_lut), IvTable(tech.iv_table)
    for dtype in ("nmos", "pmos"):
        for gm_id in gmid.gm_id_axis:
            for l_um in gmid.l_axis:
                vgs = gmid.vgs(dtype, gm_id, l_um)
                assert iv.id_per_w(dtype, l_um, vgs, half_supply) == pytest.approx(
                    gmid.id_per_w(dtype, gm_id, l_um), rel=tolerance), (dtype, gm_id, l_um)


def test_a_switch_conducts_more_the_harder_it_is_driven():
    for dtype in ("nmos", "pmos"):
        r = [IV.r_on_w(dtype, 0.28, vgs) for vgs in (1.5, 2.5, 3.3)]
        assert r[0] > r[1] > r[2] > 0
    # Holes are slower: a PMOS switch is wider for the same resistance.
    assert IV.r_on_w("pmos", 0.28, 3.3) > 2 * IV.r_on_w("nmos", 0.28, 3.3)


def test_threshold_is_where_the_device_turns_on():
    for dtype in ("nmos", "pmos"):
        vth = IV.vth(dtype, 0.28)
        assert 0.3 < vth < 1.0
        assert IV.id_per_w(dtype, 0.28, vth - 0.2, 3.3) < 1e-8 < IV.id_per_w(
            dtype, 0.28, vth + 0.4, 3.3)


@pytest.mark.parametrize("dtype", ["nmos", "pmos"])
def test_vgs_for_turns_id_per_w_round(dtype):
    """Asked for the current it reads at a bias, it gives back that bias's
    ``Vgs``, from deep below threshold to well above it."""
    for vgs in (0.2, 0.5, 0.9, 2.0):
        current = IV.id_per_w(dtype, 0.28, vgs, 1.5)
        assert IV.vgs_for(dtype, 0.28, current, 1.5) == pytest.approx(vgs, abs=1e-6)


@pytest.mark.parametrize("dtype", ("nmos", "pmos"))
def test_a_diodes_gate_voltage_carries_its_current(dtype):
    """A diode-connected device's drain is on its gate, so its current is the
    table's at that one voltage on both."""
    for density in (1e-7, 2e-6, 5e-5):
        vgs = IV.diode_vgs(dtype, 1.0, density)
        assert IV.id_per_w(dtype, 1.0, vgs, vgs) == pytest.approx(density, rel=1e-3)


def test_reads_clamp_to_the_table():
    assert IV.id_per_w("nmos", 0.1, 5.0, 5.0) == IV.id_per_w("nmos", 0.28, 3.3, 3.3)


def test_the_whole_grid_at_one_length_reads_like_the_single_points():
    """``log_id_per_w`` is the table at a length, in ln(A/µm), for a caller
    that reads many bias points of one device."""
    import numpy as np
    for dtype in ("nmos", "pmos"):
        grid = IV.log_id_per_w(dtype, 0.45)                 # between two table lengths
        assert grid.shape == (IV.vgs_axis.size, IV.vds_axis.size)
        for jg, jd in ((20, 40), (66, 1), (10, 66)):
            assert np.exp(grid[jg, jd]) == pytest.approx(
                IV.id_per_w(dtype, 0.45, IV.vgs_axis[jg], IV.vds_axis[jd]))


#: Off-grid bias points, (|Vgs|, |Vds|) in V: near threshold, a switch's
#: small Vds, fully on, and far above threshold.
OFF_GRID = [(0.83, 1.23), (1.37, 0.17), (3.12, 0.08), (2.21, 2.96)]


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
@pytest.mark.parametrize("dtype", ["nmos", "pmos"])
@pytest.mark.parametrize("l_um", [0.3, 0.6, 1.6])
def test_it_reads_like_a_fresh_simulation_off_its_grid(dtype, l_um):
    """A 10 µm device at lengths and bias points between the table's grid
    points: within 4 % of ngspice."""
    w_um = 10.0
    for vgs, vds in OFF_GRID:
        if dtype == "nmos":
            body = [f"m1 d g 0 0 nmos W={w_um}u L={l_um}u"]
            sources = f"Vd d 0 {vds}\nVg g 0 {vgs}\n"
        else:
            body = [f"m1 d g s s pmos W={w_um}u L={l_um}u"]
            sources = f"Vs s 0 3.3\nVd d 0 {3.3 - vds}\nVg g 0 {3.3 - vgs}\n"
        deck = (dut(TECH, "dev", body).replace("__PORTS__", "d g s")
                .replace(".subckt dev d g s\n", "").replace(".ends\n", "")
                + sources + ".control\nop\nprint i(Vd)\n.endc\n.end\n")
        text = run_capture(deck) or ""
        current = abs(float(re.search(r"i\(vd\)\s*=\s*([-\d.eE+]+)", text).group(1)))
        assert IV.id_per_w(dtype, l_um, vgs, vds) * w_um == pytest.approx(
            current, rel=0.04), (vgs, vds)
