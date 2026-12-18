"""Tests for gm/Id resistor-block sizing (degeneration / tail / bias)."""
import math
from dataclasses import replace

import pytest

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.sizer.opamp.gmid.intent import GmIdIntent
from circuitgenome.sizer.opamp.gmid.size.resistors import size_resistors
from circuitgenome.sizer.opamp.physics.structure.circuit_view import analyze_circuit
from circuitgenome.sizer.opamp.physics.loop.compensation import (
    NESTED_MILLER,
    REVERSED_NESTED_MILLER,
    TWO_STAGE_MILLER,
)
from circuitgenome.sizer.opamp.physics.structure.recognition import tail_drain_net
from circuitgenome.sizer import load_tech, size_circuit, SizingSpec, TransistorSizing
from circuitgenome.synthesizer.loader import load_modules, load_topologies
from circuitgenome.synthesizer.netlist import to_flat_spice
from circuitgenome.synthesizer.synthesizer import enumerate_circuits

_TOPO = "two_stage_opamp_single_ended"
_BASE = dict(load="active_load_nmos", tail_current="current_mirror_tail_pmos",
             second_stage="common_source_nmos", compensation="miller_cap")
_FD_TOPO = "two_stage_opamp_fully_differential"
_FD_BASE = dict(load="current_source_load_nmos", tail_current="current_mirror_tail_pmos",
                cmfb="resistive_sense_cmfb_nmos_mirror_inverting",
                second_stage_p="common_source_nmos", second_stage_n="common_source_nmos",
                comp_p="miller_cap", comp_n="miller_cap")


def _spec(gain=40):
    return SizingSpec(vdd=1.0, vss=0.0, ibias=15e-6, cl=2e-12,
                      second_stage_current_ratio=2.5, gain_min_db=gain,
                      gbw_min_hz=2e6, phase_margin_min_deg=60, slew_rate_min_vps=1e6,
                      output_swing_max_v=0.8, output_swing_min_v=0.2)


def _size(_topo=_TOPO, _base=_BASE, _at_spec=None, **variant):
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == _topo)
    want = {**_base, **variant}
    c = next(c for c in enumerate_circuits(topo, mods)
             if all(c.variant_map.get(k) and c.variant_map.get(k).name == v
                    for k, v in want.items()))
    parsed = parse(to_flat_spice(c))
    fbr = assign_slots(recognize(parsed), topo)
    return size_circuit(parsed, recognize(parsed), fbr, topo, load_tech("ptm45"),
                        _at_spec or _spec())


# --- unit: degeneration arithmetic ----------------------------------------
class _FakeModel:
    def gm(self, dtype, w, l, ids):
        return 1e-3   # 1 mS

    def vgs(self, dtype, w, l, ids):
        return 0.5


def _sz(ref, t="pmos"):
    return TransistorSizing(ref=ref, w_um=1, l_um=0.1, ids_a=5e-6, vgs_v=0.5, vds_sat_v=0.1)


def test_size_resistors_degeneration_factor():
    from circuitgenome.synthesizer.models import Device
    ip = [Device(ref="m1", type="pmos", terminals={"d": "o1", "g": "in1", "s": "s1"}),
          Device(ref="m2", type="pmos", terminals={"d": "o2", "g": "in2", "s": "s2"})]
    rdev = [Device(ref="r1", type="resistor", terminals={"t1": "s1", "t2": "tail"}),
            Device(ref="r2", type="resistor", terminals={"t1": "s2", "t2": "tail"})]
    sizing = {"m1": _sz("m1"), "m2": _sz("m2")}
    intent = GmIdIntent(degeneration_factor=0.5)
    out, modifiers = size_resistors(
        {"input_pair": ip}, {"input_pair": rdev}, {}, sizing, _FakeModel(),
        _spec(), load_tech("ptm45"), intent)
    assert out["r1"] == pytest.approx(0.5 / 1e-3)     # R = factor/gm1 = 500 Ω
    assert modifiers.gm1_factor == pytest.approx(1.0 / 1.5)
    assert modifiers.gd_tail_override is None
    assert modifiers.gd_out_extra == 0.0   # no CMFB sense resistors here


# --- unit: tunable bias-leg rail values (issue #100) -----------------------
def _casc_sz(ref, vgs, vdsat):
    return TransistorSizing(ref=ref, w_um=1, l_um=0.1, ids_a=15e-6,
                            vgs_v=vgs, vds_sat_v=vdsat)


def _bias_leg_r(slot_mosfets, sizing, rail="net_bias2"):
    """Run size_resistors with one tunable bias-leg resistor on *rail*."""
    from circuitgenome.synthesizer.models import Device
    r = Device(ref="r2_bias_gen", type="resistor", terminals={"t1": rail, "t2": "gnd!"})
    out, _ = size_resistors(slot_mosfets, {"bias_gen": [r]}, {}, sizing, _FakeModel(),
                            _spec(), load_tech("ptm45"), GmIdIntent())
    return out["r2_bias_gen"]


def test_tunable_leg_nmos_cascode_rail():
    """NMOS cascode consumer: rail = Vdsat(bottom) + margin + Vgs(cascode)
    above gnd."""
    from circuitgenome.synthesizer.models import Device
    casc = Device(ref="mn1_load", type="nmos",
                  terminals={"d": "net_x", "g": "net_bias2", "s": "net_fold"})
    bottom = Device(ref="mn3_load", type="nmos",
                    terminals={"d": "net_fold", "g": "net_bias1", "s": "gnd!"})
    from circuitgenome.sizer.opamp.gmid.size.resistors import _CASCODE_SAT_MARGIN_V as m
    sizing = {"mn1_load": _casc_sz("mn1_load", 0.45, 0.12),
              "mn3_load": _casc_sz("mn3_load", 0.40, 0.15)}
    r = _bias_leg_r({"load": [casc, bottom]}, sizing)
    assert r == pytest.approx((0.15 + m + 0.45) / 15e-6)


def test_tunable_leg_pmos_cascode_anchors_at_input_pair():
    """Telescopic-style PMOS cascode on the input-pair drain: the walk anchors
    at the input device's saturation edge with its gate at Vcm."""
    from circuitgenome.synthesizer.models import Device
    casc = Device(ref="mp1_load", type="pmos",
                  terminals={"d": "net_out", "g": "net_bias2", "s": "net_in1"})
    ip = Device(ref="m1_input_pair", type="pmos",
                terminals={"d": "net_in1", "g": "vin", "s": "net_tail"})
    from circuitgenome.sizer.opamp.gmid.size.resistors import _CASCODE_SAT_MARGIN_V as m
    sizing = {"mp1_load": _casc_sz("mp1_load", 0.50, 0.10),
              "m1_input_pair": _casc_sz("m1_input_pair", 0.40, 0.10)}
    r = _bias_leg_r({"load": [casc], "input_pair": [ip]}, sizing)
    # Vcm + (|Vgs_ip| - |Vdsat_ip| - margin) - |Vgs_casc| = 0.5 + (0.3 - m) - 0.5
    assert r == pytest.approx((0.3 - m) / 15e-6)


def test_tunable_leg_conflicting_supply_gates_take_mean():
    """A shared rail with an NMOS gnd-referenced and a PMOS vdd-referenced
    gate gets the mean of the two demands."""
    from circuitgenome.synthesizer.models import Device
    n = Device(ref="mn1_load", type="nmos",
               terminals={"d": "net_a", "g": "net_bias2", "s": "gnd!"})
    p = Device(ref="mp1_second_stage", type="pmos",
               terminals={"d": "net_b", "g": "net_bias2", "s": "vdd!"})
    sizing = {"mn1_load": _casc_sz("mn1_load", 0.40, 0.10),
              "mp1_second_stage": _casc_sz("mp1_second_stage", 0.50, 0.10)}
    r = _bias_leg_r({"load": [n], "second_stage": [p]}, sizing)
    # mean(0.40, 1.0 - 0.50) = 0.45 V
    assert r == pytest.approx(0.45 / 15e-6)            # 30 kΩ


def test_tunable_leg_fallback_when_no_level_derivable():
    """A diode-connected consumer is a current interface — no voltage demand;
    with no bias_gen MOSFETs either, the half-supply fallback applies."""
    from circuitgenome.synthesizer.models import Device
    diode = Device(ref="m1_tail_current", type="nmos",
                   terminals={"d": "net_bias2", "g": "net_bias2", "s": "gnd!"})
    sizing = {"m1_tail_current": _casc_sz("m1_tail_current", 0.40, 0.10)}
    r = _bias_leg_r({"tail_current": [diode]}, sizing)
    assert r == pytest.approx(0.5 * 1.0 / 15e-6)       # half-supply / ibias


# --- integration ----------------------------------------------------------
def test_degeneration_reduces_gain_by_less_than_the_gm_derate():
    """Degeneration costs gain, but not the whole 1/(1+gm·R) (issue #226).

    Both halves of the first-order effect are modelled: gm falls by 1+gm·R
    (`with_first_stage_gm`) and the pair's own ro rises by the same 1+gm·R
    (`node_rout`'s degeneration branch). Driving an ideal load they would
    cancel; the finite load dilutes the ro boost, so a real penalty survives
    -- strictly between "gain-neutral" and the gm-derate-only 3.52 dB this
    test used to pin. Measured here: 1.32 dB on ptm45, 2.38 dB on gf180mcu.
    """
    plain = _size(input_pair="differential_pair_pmos").metrics["gain_db"]
    degen = _size(input_pair="differential_pair_pmos_degenerated").metrics["gain_db"]
    gm_only = 20 * math.log10(1.5)
    assert 0.2 < plain - degen < gm_only - 0.5


def test_degenerated_pair_reports_cmrr():
    """A degenerated pair must not lose CMRR to its own resistors (issue #224).

    `tail_net` is the pair's source net, which a degenerated pair separates
    from the real tail node by r1/r2. `node_rout` walks MOSFETs only, so it
    found no drain there, returned inf, and `gd_tail` fell to 0 -- withholding
    CMRR for every degenerated pair with a transistor tail, on every template.
    """
    degen = _size(input_pair="differential_pair_pmos_degenerated")
    assert "cmrr_db" in degen.metrics


def test_degeneration_costs_cmrr_only_the_gm_derate():
    """Same tail conductance either way -- only gm1 is derated.

    Pins that the resistor hop resolves to the *same* node the plain pair
    uses: any error in the resolved node would move `gd_tail` and show up
    here as a delta other than the 1/(1+gm*R) gm derate.  Fully differential:
    only that CMRR still reads `gd_tail`; a single-ended one comes from the
    nodal solve, which models the resistors themselves (issue #290).
    """
    plain = _size(_FD_TOPO, _FD_BASE, input_pair="differential_pair_pmos")
    degen = _size(_FD_TOPO, _FD_BASE, input_pair="differential_pair_pmos_degenerated")
    plain, degen = plain.metrics["cmrr_db"], degen.metrics["cmrr_db"]
    assert plain - degen == pytest.approx(20 * math.log10(1.5), abs=0.2)


def test_tail_node_resolves_onto_a_tail_device_for_every_pair_variant():
    """Coverage guard for the node `gd_tail` is measured at (issue #224).

    Structural, not numeric: for every (input_pair, tail_current) combination
    the catalog enumerates, the net `tail_drain_net` resolves to must be a
    net some tail-slot device actually drains onto. A degenerated pair failed
    this for every transistor tail -- the resolved net held only resistors, so
    the MOSFET-only `node_rout` walk returned inf and CMRR was withheld.

    Asserting the topology rather than the metric keeps this independent of
    whether any particular variant combination biases up.
    """
    mods = load_modules()
    combos, failures = 0, []
    for tname in ("one_stage_opamp", _TOPO):
        topo = next(t for t in load_topologies() if t.name == tname)
        seen = set()
        for c in enumerate_circuits(topo, mods):
            ip, tail = c.variant_map.get("input_pair"), c.variant_map.get("tail_current")
            if not (ip and tail) or (ip.name, tail.name) in seen:
                continue
            seen.add((ip.name, tail.name))
            parsed = parse(to_flat_spice(c))
            view = analyze_circuit(assign_slots(recognize(parsed), topo), topo)
            tail_devs = view.slot_transistors.get("tail_current", [])
            ip_devs = view.slot_transistors.get("input_pair", [])
            if not tail_devs or not ip_devs:
                continue          # resistor tail: gd_tail comes from 1/R instead
            combos += 1
            net = tail_drain_net(ip_devs[0].terminals.get("s"),
                                    view.slot_resistors.get("input_pair", []))
            if net not in {d.terminals.get("d") for d in tail_devs}:
                failures.append(f"{tname}/{ip.name}/{tail.name} -> {net}")
    assert combos, "no transistor-tail combinations enumerated"
    assert not failures, (
        f"resolved tail node carries no tail device drain in "
        f"{len(failures)}/{combos} combinations: {failures[:6]}")


def test_a_resistor_tail_with_no_room_is_not_sized_and_cannot_bias():
    """ptm45 at 1.0 V with the inputs at mid-supply: the PMOS pair's |Vgs| of
    0.73 V puts its source 0.23 V above Vdd, so no resistor to Vdd carries the
    tail current.  The room's absolute value was sized as if it were there
    (15.5 kΩ) and the circuit reported as biasing."""
    rt = _size(tail_current="resistor_tail_vdd")
    assert not rt.bias_feasible
    assert any("resistor tail" in w for w in rt.warnings)
    assert "r1_tail_current" not in rt.resistors


def test_resistor_tail_and_bias_sized():
    # Inputs near the bottom rail leave the PMOS pair's source its room under
    # Vdd; at mid-supply it has none on a 1.0 V supply (the test above).
    spec = replace(_spec(), vcm_v=0.1)
    rt = _size(_at_spec=spec, tail_current="resistor_tail_vdd")
    vgs_pair = abs(rt.transistors["m1_input_pair"].vgs_v)
    assert rt.resistors["r1_tail_current"] == pytest.approx(
        (spec.vdd - spec.vcm - vgs_pair) / spec.ibias)
    assert all(v > 1e3 for v in rt.resistors.values())   # not the 1 kΩ placeholder

    # A cascode-consumer rail (folded-cascode bias2) gets a cascode_gnd
    # level leg: the diode covers the consumer's Vgs, the floor resistor
    # only the stack's Vdsat floor (floor/ibias -- ~kΩ to tens of kΩ, well
    # below the retired whole-level value of Vgs-plus-floor over ibias).
    rb = _size(load="folded_cascode_load_pmos_input_single_output")
    assert any("bias_gen" in ref for ref in rb.resistors)
    r_leg = next(v for k, v in rb.resistors.items() if "bias_gen" in k)
    assert 1e3 < r_leg < 3e4


def test_no_resistors_for_active_circuit():
    """An all-active circuit gets no extra (degeneration/tail/bias) resistors."""
    r = _size(input_pair="differential_pair_pmos")
    assert r.resistors == {}


def test_fd_load_resistors_sized():
    """FD resistor loads land in the load slot and get sized (issue #160).

    The FD load slot wires its nets under out1/out2; before the pattern
    exposed those pins every load candidate scored 0, the tail mirror was
    assigned arbitrarily, and r1/r2_load shipped with the synthesizer's 1 kΩ
    placeholder (first-stage output at millivolts, gain at the noise floor).
    """
    mods = load_modules()
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_fully_differential")
    # A cmfb_absent combination: skipped by default since #208.
    c = next(c for c in enumerate_circuits(topo, mods,
                                           config={"include_infeasible": True})
             if c.variant_map["load"].name == "resistor_load_gnd")
    parsed = parse(to_flat_spice(c))
    fbr = assign_slots(recognize(parsed), topo)
    assert [d.ref for d in fbr.slot_assignments["load"].structure.devices] == \
        ["r1_load", "r2_load"]
    r = size_circuit(parsed, recognize(parsed), fbr, topo,
                     load_tech("ptm45"), _spec())
    assert set(r.resistors) == {"r1_load", "r2_load"}
    assert all(v > 1e3 for v in r.resistors.values())   # not the 1 kΩ placeholder


# --- compensation resistors (issue #108) -----------------------------------
def test_comp_resistor_zero_on_output_pole():
    """Nulling R = (Cc+CL)/(gm2·Cc) places the compensation zero on the
    output pole."""
    from circuitgenome.synthesizer.models import Device
    ss = [Device(ref="m1_second_stage", type="nmos",
                 terminals={"d": "out", "g": "net_mid", "s": "gnd!"})]
    r = Device(ref="r1_compensation", type="resistor",
               terminals={"t1": "net_mid", "t2": "cn"})
    sizing = {"m1_second_stage": _sz("m1_second_stage", "nmos")}
    out, _ = size_resistors(
        {"second_stage": ss}, {"compensation": [r]}, {}, sizing, _FakeModel(),
        _spec(), load_tech("ptm45"), GmIdIntent(), cc_pf=2.0)
    # (2p + 2p) / (1 mS · 2p) = 2 kΩ
    assert out["r1_compensation"] == pytest.approx((2e-12 + 2e-12) / (1e-3 * 2e-12))


@pytest.mark.parametrize("rules, c_out", [
    (REVERSED_NESTED_MILLER, 10e-15),   # the follower's gate
    (NESTED_MILLER, 2e-12),             # CL, as before
    (TWO_STAGE_MILLER, 2e-12),
])
def test_comp_resistor_behind_a_buffer(rules, c_out):
    """Behind a source-follower buffer an RNMC last stage drives only the
    follower's gate, so R = (Cc+Cgs)/(gm·Cc) ≈ 1/gm (issue #262: sized against
    CL, R was ~5x larger and RNMC buffered designs oscillated).  Other schemes
    keep CL, whose larger R their phase margin relies on."""
    from circuitgenome.synthesizer.models import Device

    class _Model(_FakeModel):
        def cgs(self, dtype, w, l):
            return 10e-15

    ss = [Device(ref="m1_second_stage", type="nmos",
                 terminals={"d": "out", "g": "net_mid", "s": "gnd!"})]
    fol = [Device(ref="m1_output_stage", type="nmos",
                  terminals={"d": "vdd!", "g": "out", "s": "vout", "b": "gnd!"})]
    r = Device(ref="r1_compensation", type="resistor",
               terminals={"t1": "net_mid", "t2": "cn"})
    sizing = {"m1_second_stage": _sz("m1_second_stage", "nmos"),
              "m1_output_stage": _sz("m1_output_stage", "nmos")}
    out, _ = size_resistors(
        {"second_stage": ss, "output_stage": fol}, {"compensation": [r]}, {},
        sizing, _Model(),
        _spec(), load_tech("ptm45"), GmIdIntent(), cc_pf=2.0,
        compensation=rules)
    # RNMC: (2p + 10f) / (1 mS · 2p) = 1.005 kΩ; otherwise CL's 2 kΩ
    assert out["r1_compensation"] == pytest.approx((2e-12 + c_out) / (1e-3 * 2e-12))


@pytest.mark.parametrize("rules, r_expected", [
    (REVERSED_NESTED_MILLER, 1.0 / 1e-3),                  # 1/gm
    (NESTED_MILLER, (2e-12 + 2e-12) / (1e-3 * 2e-12)),    # CL, as before
])
def test_unbuffered_rnmc_comp_resistor_is_one_over_gm(rules, r_expected):
    """Issue #269: without a buffer an RNMC last stage still gets R = 1/gm.
    Sized against CL (~5x larger) it held the loop gain near 0 dB until a
    second crossing with almost no phase left, and those designs rang in
    closed loop.  Other schemes keep CL."""
    from circuitgenome.synthesizer.models import Device

    ss = [Device(ref="m1_second_stage", type="nmos",
                 terminals={"d": "out", "g": "net_mid", "s": "gnd!"})]
    r = Device(ref="r1_compensation", type="resistor",
               terminals={"t1": "net_mid", "t2": "cn"})
    out, _ = size_resistors(
        {"second_stage": ss}, {"compensation": [r]}, {},
        {"m1_second_stage": _sz("m1_second_stage", "nmos")}, _FakeModel(),
        _spec(), load_tech("ptm45"), GmIdIntent(), cc_pf=2.0,
        compensation=rules)
    assert out["r1_compensation"] == pytest.approx(r_expected)


@pytest.mark.parametrize("variant", ["miller_cap_with_nulling_resistor",
                                     "indirect_compensation"])
def test_comp_resistor_sized_end_to_end(variant):
    """Compensation-slot resistors get a deliberate value, not the 1 kΩ
    placeholder, and flow out through SizingResult.resistors."""
    res = _size(compensation=variant)
    comp_r = {k: v for k, v in res.resistors.items() if "comp" in k}
    assert comp_r, f"{variant}: compensation resistor not sized"
    (cc_f,) = res.capacitors.values()  # the one Miller cap, in farads
    for v in comp_r.values():
        assert v > 0 and v != pytest.approx(1e3, rel=1e-6)
        # zero placement is bounded by the stage gm: R·Cc/(Cc+CL) = 1/gm2
        gm2 = (cc_f + _spec().cl) / (v * cc_f)
        assert 1e-5 < gm2 < 1e-1   # µS–tens-of-mS: a physical stage gm
