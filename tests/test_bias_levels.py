"""Tests for the constructed-bias level tuning (sizer/opamp/gmid/size/bias_levels.py)."""
import math
from pathlib import Path

import pytest

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.sizer import (check_bias_soundness, load_tech, ngspice_available,
                                 size_circuit, SizingSpec)
from circuitgenome.synthesizer.loader import load_modules, load_topologies
from circuitgenome.synthesizer.netlist import to_flat_spice
from circuitgenome.synthesizer.synthesizer import enumerate_circuits

REPO = Path(__file__).resolve().parents[1]
_TOPO = "two_stage_opamp_single_ended"
_BASE = dict(input_pair="differential_pair_pmos",
             tail_current="current_mirror_tail_pmos",
             second_stage="common_source_nmos", compensation="miller_cap")
_FD_TOPO = "two_stage_opamp_fully_differential"
_FD_BASE = dict(input_pair="differential_pair_pmos",
                tail_current="current_mirror_tail_pmos",
                second_stage_p="common_source_nmos", comp_p="miller_cap",
                comp_n="miller_cap")


def _spec(vdd=1.0, ibias=15e-6):
    return SizingSpec(vdd=vdd, vss=0.0, ibias=ibias, cl=2e-12,
                      second_stage_current_ratio=2.5, gain_min_db=40,
                      gbw_min_hz=2e6, phase_margin_min_deg=60,
                      slew_rate_min_vps=1e6,
                      output_swing_max_v=0.8 * vdd, output_swing_min_v=0.2 * vdd)


def _size(tech="ptm45", vdd=1.0, ibias=15e-6, topo_name=_TOPO, base=_BASE,
          **variant):
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == topo_name)
    want = {**base, **variant}
    c = next(c for c in enumerate_circuits(topo, mods)
             if all(c.variant_map.get(k) and c.variant_map.get(k).name == v
                    for k, v in want.items()))
    parsed = parse(to_flat_spice(c))
    fbr = assign_slots(recognize(parsed), topo)
    return size_circuit(parsed, recognize(parsed), fbr, topo,
                        load_tech(tech), _spec(vdd, ibias))


def _pref_mirror_margin(res):
    """Planned room (V) between the pref mirror's Vds and its Vdsat."""
    t = res.transistors
    vds = abs(t["mncdio_bias_gen"].vgs_v) - abs(t["mncasc_bias_gen"].vgs_v)
    return vds - abs(t["mnpref_bias_gen"].vds_sat_v)


def test_cascode_gnd_leg_diode_tracks_consumer_vgs():
    """The folded-cascode bias2 leg's level diode is re-sized so its Vgs
    matches the consumer cascode's planned Vgs, and the floor resistor
    covers exactly the stack's Vdsat floor plus the saturation margin
    (mirror-consistent: computed from the diode's post-tuning Vgs)."""
    from circuitgenome.sizer.opamp.gmid.size.resistors import _CASCODE_SAT_MARGIN_V as m
    res = _size(load="folded_cascode_load_pmos_input_single_output")
    diode = res.transistors["mn2_bias_gen"]
    consumer = res.transistors["mn1_load"]
    bottom = res.transistors["mn3_load"]
    assert diode.vgs_v == pytest.approx(consumer.vgs_v, abs=0.05)
    target = consumer.vgs_v + bottom.vds_sat_v + m
    floor = target - diode.vgs_v
    assert res.resistors["r2_bias_gen"] == pytest.approx(floor / 15e-6, rel=0.02)


def test_cascode_vdd_leg_reaches_telescopic_anchor():
    """The telescopic bias1 rail lands at the input-pair anchor (a
    saturation margin inside the pair's edge) minus the cascode's |Vgs|:
    vdd - |Vgs(diode)| - I*R equals the target the consumer stack walk
    derives."""
    from circuitgenome.sizer.opamp.gmid.size.resistors import _CASCODE_SAT_MARGIN_V as m
    res = _size(load="telescopic_cascode_load_pmos")
    diode = res.transistors["mp1_bias_gen"]
    casc = res.transistors["mp1_load"]
    ip = res.transistors["m1_input_pair"]
    spec = _spec()
    anchor = (spec.vdd + spec.vss) / 2 + (abs(ip.vgs_v) - abs(ip.vds_sat_v) - m)
    target = anchor - abs(casc.vgs_v)
    rail = spec.vdd - abs(diode.vgs_v) - 15e-6 * res.resistors["r1_bias_gen"]
    assert rail == pytest.approx(target, abs=0.02)


def test_wideswing_telescopic_bias2_leg_tracks_mirror_cascode():
    """The wide-swing telescopic load's bias2 rail (issue #129) is a
    cascode_gnd leg driving the NMOS mirror cascodes (mn3/mn4). Its level
    diode's Vgs tracks the consumer cascode's planned Vgs (mirror-consistent
    level), and the rail lands above that Vgs by a positive floor resistor
    drop — i.e. at Vgs(cascode) plus the bottom mirror device's saturation
    headroom, well short of the two-diode Vgs+Vgs the self-biased load spends."""
    res = _size(load="telescopic_cascode_load_wideswing_pmos")
    assert res.solver_status == "GMID"
    diode = res.transistors["mn2_bias_gen"]
    casc = res.transistors["mn3_load"]
    assert diode.vgs_v == pytest.approx(casc.vgs_v, abs=0.05)
    rail = abs(diode.vgs_v) + 15e-6 * res.resistors["r2_bias_gen"]
    # A real floor above the cascode Vgs, but nowhere near a second full Vgs.
    assert abs(casc.vgs_v) < rail < 2 * abs(casc.vgs_v)


def test_pref_cascode_pins_mirror_below_master_vds():
    """The pref branch's ncasc level pins the mirror's drain (ncasc Vgs
    minus cascode Vgs) between the mirror's own Vdsat (saturated) and the
    master's Vgs (never overshooting the Vds-match target), instead of the
    uncascoded vdd - |VGSP| ~ 4%-error operating point."""
    res = _size(load="folded_cascode_load_pmos_input_single_output",
                tech="gf180mcu", vdd=3.3)
    ncasc = res.transistors["mncdio_bias_gen"]
    casc = res.transistors["mncasc_bias_gen"]
    mirror = res.transistors["mnpref_bias_gen"]
    master = res.transistors["mnref_bias_gen"]
    n1 = ncasc.vgs_v - casc.vgs_v
    assert n1 > mirror.vds_sat_v          # mirror stays saturated
    assert n1 <= master.vgs_v + 0.01      # never overshoots the Vds match
    # and the level actually moved: the ncasc diode is narrower/stronger
    # than the intent-table default it would share with the mirror.
    assert ncasc.vgs_v > mirror.vgs_v + 0.05


def test_pref_cascode_clamps_out_when_supply_has_no_headroom():
    """When the supply leaves no room under the pref node (gf180 Vth at a
    1 V supply), the tuner leaves the intent-table sizing untouched rather
    than forcing an infeasible level."""
    res = _size(load="folded_cascode_load_pmos_input_single_output",
                tech="gf180mcu", vdd=1.0)
    ncasc = res.transistors["mncdio_bias_gen"]
    mirror = res.transistors["mnpref_bias_gen"]
    assert ncasc.vgs_v == pytest.approx(mirror.vgs_v)


def test_no_constructed_bias_shapes_is_a_noop():
    """A circuit whose bias generator has no cascode legs and no pref
    cascode (plain active load, PMOS mirror tail) sizes exactly as before —
    no bias_gen resistors, no level retuning."""
    res = _size(load="active_load_nmos")
    assert not any("bias_gen" in ref for ref in res.resistors)


def test_pref_cascode_is_built_from_fingers():
    """Issue #369: the pref branch's cascode keeps its full weak-inversion
    width past the widest single device, built from parallel fingers, so
    its V_GS stays at the weak-inversion value as the current grows.  At
    100 µA the mirror keeps the room it has at 15 µA.  Capped at 100 µm, the
    cascode's V_GS rose with the current and left the mirror 34 mV of
    planned room at 100 µA, where SPICE found it in triode."""
    from circuitgenome.sizer.opamp.gmid.size.bias_levels import (
        _PREF_MIRROR_MIN_MARGIN_V as min_margin)
    w_max = load_tech("gf180mcu").width.max
    low, high = (_size(load="folded_cascode_load_pmos_input_single_output",
                       tech="gf180mcu", vdd=3.3, ibias=ibias)
                 for ibias in (15e-6, 100e-6))
    for res in (low, high):
        casc = res.transistors["mncasc_bias_gen"]
        assert casc.w_um > w_max
        assert casc.fingers == math.ceil(casc.w_um / w_max)
    assert high.transistors["mncasc_bias_gen"].vgs_v == pytest.approx(
        low.transistors["mncasc_bias_gen"].vgs_v, abs=1e-3)
    assert _pref_mirror_margin(high) == pytest.approx(
        _pref_mirror_margin(low), abs=1e-3)
    assert _pref_mirror_margin(high) > min_margin
    assert high.bias_feasible


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not installed")
def test_pref_mirror_stays_saturated_at_100ua_in_spice():
    """Issue #369's reproduction: at 100 µA on gf180 the SPICE bias check
    found the pref mirror in triode while its cascode was capped at 100 µm.
    Built from fingers, the cascode leaves the mirror saturated, at the Vds
    and Vdsat the gm/Id flow page quotes."""
    from circuitgenome.sizer.opamp.verify import read_op_operating_point
    page = " ".join((REPO / "docs/theory/gmid_sizing_flow.rst").read_text(encoding="utf-8").split())
    assert ("SPICE puts the mirror's Vds at 0.313 V against a Vdsat of "
            "0.174 V") in page
    topo = next(t for t in load_topologies() if t.name == _TOPO)
    want = {**_BASE, "load": "folded_cascode_load_pmos_input_single_output"}
    circuit = next(c for c in enumerate_circuits(topo, load_modules())
                   if all(c.variant_map.get(k) and c.variant_map[k].name == v
                          for k, v in want.items()))
    text = to_flat_spice(circuit)
    tech, spec = load_tech("gf180mcu"), _spec(3.3, 100e-6)
    res = _size(load="folded_cascode_load_pmos_input_single_output",
                tech="gf180mcu", vdd=3.3, ibias=100e-6)
    sound, reason = check_bias_soundness(text, res, tech, spec)
    assert sound, reason
    mirror = read_op_operating_point(text, res, tech, spec)["mnpref_bias_gen"]
    assert mirror["vds"] == pytest.approx(0.313, abs=1e-3)
    assert mirror["vdsat"] == pytest.approx(0.174, abs=1e-3)


def test_pref_mirror_too_close_to_triode_is_bias_infeasible():
    """On gf180 at a 1.2 V supply the pref node has too little headroom for
    the ``ncasc`` level, so the mirror's planned Vds falls under its Vdsat:
    the sizing is bias-infeasible and its first warning names the mirror."""
    from circuitgenome.sizer.opamp.gmid.size.bias_levels import (
        _PREF_MIRROR_MIN_MARGIN_V as min_margin)
    res = _size(load="folded_cascode_load_pmos_input_single_output",
                tech="gf180mcu", vdd=1.2)
    assert _pref_mirror_margin(res) < min_margin
    assert not res.bias_feasible
    assert res.warnings[0].startswith("mnpref_bias_gen:")


def test_pref_mirror_with_room_to_spare_passes():
    """The same circuit at 15 µA keeps well over the margin: no pref-mirror
    warning, and the sizing stays bias-feasible."""
    from circuitgenome.sizer.opamp.gmid.size.bias_levels import (
        _PREF_MIRROR_MIN_MARGIN_V as min_margin)
    res = _size(load="folded_cascode_load_pmos_input_single_output",
                tech="gf180mcu", vdd=3.3)
    assert _pref_mirror_margin(res) > min_margin
    assert res.bias_feasible
    assert not any(w.startswith("mnpref_bias_gen:") for w in res.warnings)


def test_pref_mirror_check_skips_fully_differential():
    """A fully-differential circuit is not checked, however thin its
    planned room (gf180 at 1.2 V, as above): the SPICE bias check gives no
    per-device verdict there."""
    from circuitgenome.sizer.opamp.gmid.size.bias_levels import (
        _PREF_MIRROR_MIN_MARGIN_V as min_margin)
    res = _size(load="current_source_load_nmos", tech="gf180mcu", vdd=1.2,
                topo_name=_FD_TOPO, base=_FD_BASE)
    assert _pref_mirror_margin(res) < min_margin
    assert not any(w.startswith("mnpref_bias_gen:") for w in res.warnings)


def test_docs_gmid_flow_quotes_the_369_sweep():
    """The gm/Id flow page quotes #369's ibias sweep with the cascode built
    from fingers: its V_GS stays at 0.561 V and the mirror plans 242 mV of
    room from 20 to 120 µA, on 11 fingers at 20 µA and 54 at 100 µA."""
    page = " ".join((REPO / "docs/theory/gmid_sizing_flow.rst").read_text(encoding="utf-8").split())
    assert ("keeps the cascode's ``V_GS`` at 0.561 V and plans 242 mV of room "
            "at every ``ibias`` from 20 to 120 µA") in page
    assert ("the cascode takes 11 fingers (1,061 µm) at 20 µA and 54 "
            "(5,304 µm) at 100 µA") in page
    for ibias, fingers, w_um in ((20e-6, 11, 1061), (60e-6, None, None),
                                 (100e-6, 54, 5304), (120e-6, None, None)):
        res = _size(load="folded_cascode_load_pmos_input_single_output",
                    tech="gf180mcu", vdd=3.3, ibias=ibias)
        casc = res.transistors["mncasc_bias_gen"]
        assert casc.vgs_v == pytest.approx(0.561, abs=5e-4)
        assert _pref_mirror_margin(res) == pytest.approx(0.242, abs=5e-4)
        if fingers is not None:
            assert casc.fingers == fingers
            assert casc.w_um == pytest.approx(w_um, abs=0.5)
