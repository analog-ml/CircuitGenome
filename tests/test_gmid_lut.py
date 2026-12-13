"""Tests for the gm/Id lookup table and the square-law model equivalence."""
from pathlib import Path

import pytest

import circuitgenome.sizer as _sz
from circuitgenome.sizer.opamp.gmid.intent import DEFAULT_INTENT
from circuitgenome.sizer.devices import square_law_model
from circuitgenome.sizer.devices.square_law_model import SquareLawModel
from circuitgenome.sizer.devices.gmid_lut import GmIdLut
from circuitgenome.sizer import load_tech

_LUT_PATH = Path(_sz.__file__).parent / "config" / "models" / "ptm45_gmid.npz"


@pytest.fixture(scope="module")
def lut():
    return GmIdLut(_LUT_PATH)


@pytest.mark.parametrize("dtype", ["nmos", "pmos"])
@pytest.mark.parametrize("gm_id", [8.0, 12.0, 16.0, 20.0])
@pytest.mark.parametrize("l_um", [0.045, 0.09, 0.25, 0.5])
def test_idw_gmid_round_trip(lut, dtype, gm_id, l_um):
    """gm_id_from_idw(id_per_w(g, L), L) recovers g."""
    idw = lut.id_per_w(dtype, gm_id, l_um)
    assert idw > 0
    g2 = lut.gm_id_from_idw(dtype, idw, l_um)
    assert abs(g2 - gm_id) < 0.3


@pytest.mark.parametrize("dtype", ["nmos", "pmos"])
def test_idw_decreases_with_gm_id(lut, dtype):
    """Current density falls as gm/Id rises (weaker inversion)."""
    vals = [lut.id_per_w(dtype, g, 0.1) for g in (8, 12, 16, 20)]
    assert all(a > b for a, b in zip(vals, vals[1:]))


@pytest.mark.parametrize("dtype", ["nmos", "pmos"])
def test_intrinsic_gain_rises_with_length(lut, dtype):
    """gm/gds increases with L — the lever the single-λ square-law model lacked."""
    short = lut.gm_gds(dtype, 12.0, lut.l_axis[0])
    long = lut.gm_gds(dtype, 12.0, lut.l_axis[-1])
    assert long > short > 0


def test_max_gm_id_within_axis(lut):
    assert lut.max_gm_id("nmos", 0.1) == pytest.approx(lut.gm_id_axis[-1])


def test_off_grid_length_interpolates(lut):
    """A length between grid rows lies between the bracketing values."""
    lo = lut.gm_gds("nmos", 12.0, lut.l_axis[0])
    hi = lut.gm_gds("nmos", 12.0, lut.l_axis[1])
    mid = lut.gm_gds("nmos", 12.0, (lut.l_axis[0] + lut.l_axis[1]) / 2)
    assert min(lo, hi) <= mid <= max(lo, hi)


def test_docs_gmid_lut_module_docstring():
    """The grid shape and the GF180 numbers quoted in the ``gmid_lut`` module
    docstring match the committed tables."""
    models = _LUT_PATH.parent
    for name in ("ptm45", "gf180mcu", "sky130"):
        table = GmIdLut(models / f"{name}_gmid.npz")
        assert (len(table.l_axis), len(table.gm_id_axis)) == (10, 37)

    gf180 = GmIdLut(models / "gf180mcu_gmid.npz")
    assert gf180.l_axis[[0, 1, -1]].tolist() == pytest.approx([0.28, 0.38, 4.0])
    # Low gm/Id (strong inversion) first, in uniform 0.5 /V steps.
    assert gf180.gm_id_axis[[0, 1, 2, -2, -1]].tolist() == pytest.approx(
        [6.0, 6.5, 7.0, 23.5, 24.0])

    # gm/Id: id_w (µA/µm), gm_gds, ft (GHz), vdsat (V), vgs (V) at L = 0.56 µm
    docstring_rows = {
        6: (11.7, 183, 7.19, 0.268, 0.978),
        10: (4.01, 212, 4.62, 0.168, 0.841),
        15: (1.21, 217, 2.57, 0.105, 0.744),
        20: (0.277, 204, 1.01, 0.068, 0.660),
        24: (0.036, 197, 0.19, 0.052, 0.567),
    }
    for gm_id, quoted in docstring_rows.items():
        point = ("nmos", gm_id, 0.56)
        read = (gf180.id_per_w(*point) * 1e6, gf180.gm_gds(*point),
                gf180.ft(*point) * 1e-9, gf180.vdsat(*point), gf180.vgs(*point))
        assert read == pytest.approx(quoted, rel=0.02)


# --------------------------------------------------------------------------- #
# SquareLawModel must reproduce the square-law formulas exactly (generic-path guard)
# --------------------------------------------------------------------------- #
def test_square_law_model_matches_equations():
    tech = load_tech("generic")
    m = SquareLawModel(tech)
    for dtype, p in (("nmos", tech.nmos), ("pmos", tech.pmos)):
        w, l, ids = 4.0, 0.5, 5e-6
        assert m.gm(dtype, w, l, ids) == square_law_model.gm(p.mu_cox, w, l, ids)
        assert m.gds(dtype, w, l, ids) == square_law_model.gd(p.lam, ids)
        assert m.gds_estimate(dtype, ids, "signal") == square_law_model.gd(p.lam, ids)
        assert m.vds_sat(dtype, w, l, ids) == square_law_model.vds_sat(p.mu_cox, w, l, ids)
        assert m.vgs(dtype, w, l, ids) == square_law_model.vgs_from_ids(p.mu_cox, w, l, ids, p.vth)
        assert m.gm_ceiling(dtype, ids, l) == square_law_model.gm_ceiling(ids)


# --------------------------------------------------------------------------- #
# Bias correction tables: gds vs Vds, gmbs/gm vs Vsb (issue #273)
# --------------------------------------------------------------------------- #
@pytest.mark.parametrize("dtype", ["nmos", "pmos"])
def test_gds_scale_is_one_at_the_characterisation_point(lut, dtype):
    """The main table is swept at Vds = Vdd/2 (ptm45: 0.5 V)."""
    assert lut.gds_scale(dtype, 12.0, 0.09, 0.5) == pytest.approx(1.0)


@pytest.mark.parametrize("dtype", ["nmos", "pmos"])
def test_gds_rises_toward_the_saturation_knee(lut, dtype):
    """A device just above its Vdsat -- under a cascode -- has several times
    the Vdd/2 gds, which the single-point table cannot see."""
    near, mid, ref = (lut.gds_scale(dtype, 12.0, 0.09, v) for v in (0.12, 0.25, 0.5))
    assert near > mid > ref
    assert near > 3.0


@pytest.mark.parametrize("dtype", ["nmos", "pmos"])
def test_gmb_gm_falls_with_reverse_body_bias(lut, dtype):
    at0, at_half = lut.gmb_gm(dtype, 12.0, 0.09, 0.0), lut.gmb_gm(dtype, 12.0, 0.09, 0.5)
    assert 0.0 < at_half < at0 < 1.0


def test_table_without_bias_axes_reads_single_point(tmp_path):
    """An older .npz (no vds/vsb tables) keeps the pre-#273 behaviour."""
    import numpy as np
    data = np.load(_LUT_PATH)
    old = tmp_path / "old_gmid.npz"
    np.savez(old, **{k: data[k] for k in data.files
                     if not k.endswith(("gds_scale", "gmb_gm", "vds_axis", "vsb_axis"))})
    lut = GmIdLut(old)
    assert lut.gds_scale("nmos", 12.0, 0.09, 0.1) == 1.0
    assert lut.gmb_gm("nmos", 12.0, 0.09, 0.3) == 0.0


def test_gmid_model_reads_gds_no_deeper_than_vdsat():
    """Below Vdsat the device is in triode, where the node-level estimate that
    supplied ``vds`` (every device saturated) has already failed: the read
    stops at the knee instead of extrapolating into triode."""
    from circuitgenome.sizer.devices.gmid_model import GmIdModel
    tech = load_tech("ptm45")
    m = GmIdModel(tech, GmIdLut(tech.gmid_lut), DEFAULT_INTENT.role_policy())
    w, l, ids = 2.0, 0.09, 10e-6
    vdsat = m.vds_sat("nmos", w, l, ids)
    assert m.gds("nmos", w, l, ids, vds=0.0) == m.gds("nmos", w, l, ids, vds=vdsat)
    assert m.gds("nmos", w, l, ids, vds=vdsat) > m.gds("nmos", w, l, ids)
    assert m.gds("nmos", w, l, ids, vds=0.5) == pytest.approx(m.gds("nmos", w, l, ids))
    assert m.gmb("nmos", w, l, ids, 0.0) > 0.0


def test_square_law_model_has_no_bias_dependence():
    """Square-law λ is Vds-independent and its SPICE card has gamma=0."""
    tech = load_tech("generic")
    m = SquareLawModel(tech)
    assert m.gds("nmos", 4.0, 0.5, 5e-6, vds=0.1) == square_law_model.gd(tech.nmos.lam, 5e-6)
    assert m.gmb("nmos", 4.0, 0.5, 5e-6, 1.0) == 0.0


def test_gmid_gate_capacitance_follows_the_inversion_level():
    """Issue #274: a wide PTM45 device in weak inversion carries a fraction of
    (2/3)·W·L·Cox on its gate; the table's gm/(2π·fT) reads ~34 fF where the
    Cox estimate says 166 fF.  Narrow, in strong inversion, they converge."""
    from circuitgenome.sizer.devices.gmid_model import GmIdModel
    tech = load_tech("ptm45")
    m = GmIdModel(tech, GmIdLut(tech.gmid_lut), DEFAULT_INTENT.role_policy())
    wide = m.cgg("nmos", 100.0, 0.09, 40e-6)
    assert wide == pytest.approx(34e-15, rel=0.1)
    assert wide < 0.3 * m.cgs("nmos", 100.0, 0.09)
    narrow = m.cgg("nmos", 1.0, 0.18, 40e-6)
    assert narrow == pytest.approx(m.cgs("nmos", 1.0, 0.18), rel=0.5)


def test_docs_gmid_lut_gate_capacitances():
    """The GF180 gate capacitances the ``gmid_lut`` module docstring quotes:
    the AC-measured ones, overlaps included, against ``ft``'s intrinsic one."""
    import math
    gf180 = GmIdLut(_LUT_PATH.parent / "gf180mcu_gmid.npz")
    cgs, cgd = gf180.gate_caps_per_w("nmos", 15.0, 0.28)
    gm_per_w = 15.0 * gf180.id_per_w("nmos", 15.0, 0.28)
    intrinsic = gm_per_w / (2 * math.pi * gf180.ft("nmos", 15.0, 0.28))
    assert (round(cgs * 1e15, 2), round(cgd * 1e15, 2), round(intrinsic * 1e15, 2)) == \
        (0.89, 0.26, 0.56)


@pytest.mark.parametrize("name", ["ptm45", "gf180mcu", "sky130"])
def test_every_table_carries_the_gate_capacitances(name):
    table = GmIdLut(_LUT_PATH.parent / f"{name}_gmid.npz")
    for dtype in ("nmos", "pmos"):
        cgs, cgd = table.gate_caps_per_w(dtype, 12.0, table.l_axis[0])
        assert cgs > 0.0 and cgd > 0.0


def test_gate_caps_scale_with_width_and_fall_back_without_the_grids(tmp_path):
    """The model reads the table's grids times the width; a table without
    them gives the older estimate, ``Cgs`` and ``Cgg − Cgs``."""
    import numpy as np
    from circuitgenome.sizer.devices.gmid_model import GmIdModel
    tech = load_tech("gf180mcu")
    m = GmIdModel(tech, GmIdLut(tech.gmid_lut), DEFAULT_INTENT.role_policy())
    one = m.gate_caps("pmos", 10.0, 0.28, 10e-6)
    ten = m.gate_caps("pmos", 100.0, 0.28, 100e-6)
    assert ten == pytest.approx(tuple(10 * c for c in one))
    data = np.load(tech.gmid_lut)
    old = tmp_path / "old_gmid.npz"
    np.savez(old, **{k: data[k] for k in data.files if not k.endswith(("cgs_w", "cgd_w"))})
    old_lut = GmIdLut(old)
    assert old_lut.gate_caps_per_w("pmos", 12.0, 0.28) is None
    m_old = GmIdModel(tech, old_lut, DEFAULT_INTENT.role_policy())
    cgs = m_old.cgs("pmos", 10.0, 0.28)
    assert m_old.gate_caps("pmos", 10.0, 0.28, 10e-6) == \
        (cgs, max(m_old.cgg("pmos", 10.0, 0.28, 10e-6) - cgs, 0.0))


def test_square_law_gate_capacitance_is_the_cox_estimate():
    m = SquareLawModel(load_tech("generic"))
    assert m.cgg("nmos", 4.0, 0.5, 5e-6) == m.cgs("nmos", 4.0, 0.5)


@pytest.mark.parametrize("dtype", ["nmos", "pmos"])
def test_min_gm_id_for_vdsat_is_the_first_table_point_that_fits(lut, dtype):
    """Vdsat falls as gm/Id rises, so the answer is the lowest gm/Id on the
    axis at or under the limit, and ``None`` when no point is."""
    l_um = 0.18
    axis = [float(g) for g in lut.gm_id_axis]
    limit = lut.vdsat(dtype, axis[len(axis) // 2], l_um)
    found = lut.min_gm_id_for_vdsat(dtype, l_um, limit)
    assert found == next(g for g in axis if lut.vdsat(dtype, g, l_um) <= limit)
    assert lut.vdsat(dtype, found, l_um) <= limit
    assert lut.min_gm_id_for_vdsat(dtype, l_um, 1e-6) is None


def test_sized_transistor_reads_vgs_and_vdsat_from_the_model():
    """Both sizers build a device's record through one function."""
    from circuitgenome.sizer.devices.device_model import sized_transistor
    model = SquareLawModel(load_tech("generic"))
    s = sized_transistor(model, "m1", "pmos", 12.0, 1.0, 5e-6)
    assert (s.ref, s.w_um, s.l_um, s.ids_a, s.fingers) == ("m1", 12.0, 1.0, 5e-6, 1)
    assert s.vgs_v == model.vgs("pmos", 12.0, 1.0, 5e-6)
    assert s.vds_sat_v == model.vds_sat("pmos", 12.0, 1.0, 5e-6)


def test_resize_keeps_current_and_length_and_snaps_as_told():
    """A device moved to another gm/Id keeps its ref, current and length; its
    width goes through the snap the caller passes, so capping it at the widest
    single device is the caller's visible choice."""
    from circuitgenome.sizer.devices.gmid_model import GmIdModel
    tech = load_tech("ptm45")
    model = GmIdModel(tech, GmIdLut(tech.gmid_lut), DEFAULT_INTENT.role_policy())
    l_um, ids = 0.18, 400e-6
    start = model.resize("nmos", _sz.TransistorSizing("m1", 1.0, l_um, ids, 0.0, 0.0),
                         10.0, tech.width.snap_total)
    weak = float(model.lut.gm_id_axis[-1])
    capped = model.resize("nmos", start, weak, tech.width.snap)
    total = model.resize("nmos", start, weak, tech.width.snap_total)
    assert (total.ref, total.l_um, total.ids_a) == ("m1", l_um, ids)
    assert total.w_um > tech.width.max == capped.w_um
    assert total.w_um == tech.width.snap_total(ids / model.lut.id_per_w("nmos", weak, l_um))
    assert total.vgs_v == model.vgs("nmos", total.w_um, l_um, ids)
    assert total.vds_sat_v == model.vds_sat("nmos", total.w_um, l_um, ids)


def test_width_for_gm_inverts_gm_on_both_backends():
    """The width a device needs for a gm, at its current and length: the
    square law's closed form, and the table lookup behind ``geometry_for``."""
    from circuitgenome.sizer.devices.device_model import SIGNAL
    from circuitgenome.sizer.devices.gmid_model import GmIdModel
    square = SquareLawModel(load_tech("generic"))
    w = square.width_for_gm("nmos", 2e-4, 2e-5, 1.0)
    assert square.gm("nmos", w, 1.0, 2e-5) == pytest.approx(2e-4)
    tech = load_tech("ptm45")
    table = GmIdModel(tech, GmIdLut(tech.gmid_lut), DEFAULT_INTENT.role_policy())
    assert table.width_for_gm("pmos", 3e-4, 2e-5, 0.18) == table.geometry_for(
        "pmos", 2e-5, SIGNAL, 3e-4, l_um=0.18).w_um


def test_node_cap_at_swaps_the_device_gate_for_the_resized_one():
    """A node's capacitance once one device on it is re-sized for another gm:
    the node as it is, less the device's gate now, plus its gate then."""
    from circuitgenome.sizer.devices.device_model import node_cap_at
    model = SquareLawModel(load_tech("generic"))
    width = model.tech.width
    s = _sz.TransistorSizing("m1", 10.0, 1.0, 2e-5, 0.0, 0.0)

    def gate(w_um):
        return model.cgs("nmos", w_um, s.l_um)

    at = node_cap_at(model, "nmos", s, 5e-13, gate)
    gm_now = model.gm("nmos", s.w_um, s.l_um, s.ids_a)
    assert at(gm_now) == pytest.approx(5e-13)
    assert at(2 * gm_now) == pytest.approx(5e-13 + 3 * gate(s.w_um))   # W grows as gm squared
    assert at(1e3 * gm_now) == pytest.approx(5e-13 - gate(s.w_um) + gate(width.max))
    uncapped = node_cap_at(model, "nmos", s, 5e-13, gate, capped=False)
    assert uncapped(1e3 * gm_now) > at(1e3 * gm_now)


def test_sized_device_reads_the_model_at_the_solved_size():
    """One record holds the model, the device and its sizing, so a caller
    asks for ``gm`` or ``gds`` without spelling the argument list out."""
    from circuitgenome.sizer.devices.device_model import SizedDevice, sized
    from circuitgenome.synthesizer.models import Device
    model = SquareLawModel(load_tech("generic"))
    device = Device(ref="m1", type="pmos", terminals={"d": "o", "g": "i", "s": "vdd!"})
    s = _sz.TransistorSizing("m1", 12.0, 1.0, 5e-6, -0.9, 0.2)
    sd = SizedDevice(model, device, s)
    args = ("pmos", 12.0, 1.0, 5e-6)
    assert sd.gm == model.gm(*args)
    assert sd.gds() == model.gds(*args) and sd.gds(0.3) == model.gds(*args, vds=0.3)
    assert sd.gmb(0.4) == model.gmb(*args, 0.4)
    assert sd.cgs == model.cgs("pmos", 12.0, 1.0) and sd.gate_caps == model.gate_caps(*args)
    assert sd.cdb == model.cdb("pmos", 12.0)
    assert sized(model, {"m1": s}, device) == sd
    assert sized(model, {}, device) is None
