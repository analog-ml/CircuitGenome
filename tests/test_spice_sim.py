"""Tests for the ngspice metric-verification path (circuitgenome/sizer/shared/spice).

The simulation tests are skipped when ngspice is not on PATH.
"""
from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from circuitgenome.recognizer import parse, recognize
from circuitgenome.recognizer.functional_block_recognizer import assign_slots
from circuitgenome.synthesizer.loader import load_topologies, load_modules
from circuitgenome.synthesizer.synthesizer import enumerate_circuits
from circuitgenome.synthesizer.netlist import to_flat_spice
from circuitgenome.sizer import (
    check_bias_soundness,
    load_tech,
    ngspice_available,
    simulate_metrics,
    size_circuit,
    SizingSpec,
)
from circuitgenome.sizer.opamp.verify import read_op_operating_point, rig
from circuitgenome.sizer.spice import netlist
from circuitgenome.sizer.spice import rig as spice_rig
from circuitgenome.sizer.spice import ngspice as ngspice_runner
from circuitgenome.sizer.opamp.verify.benches import ac, power, rejection, slew, swing

from tests.synthesized import RAILS_IN_SPICE_TWO_STAGE, two_stage_netlist


def _active_load_two_stage_se(tech_name, vdd, gain_min, sr_min):
    """Size an active-load two-stage SE op-amp; return (netlist, result, tech, spec)."""
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    want = {"input_pair": "differential_pair_pmos", "load": "active_load_nmos",
            "tail_current": "current_mirror_tail_pmos", "second_stage": "common_source_nmos",
            "compensation": "miller_cap"}
    circ = next(c for c in enumerate_circuits(topo, mods)
                if all(c.variant_map.get(k).name == v for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech(tech_name)
    spec = SizingSpec(vdd=vdd, vss=0.0, ibias=10e-6, cl=20e-12,
                      second_stage_current_ratio=2.5, gain_min_db=gain_min,
                      gbw_min_hz=2.5e6, phase_margin_min_deg=60, slew_rate_min_vps=sr_min)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    return text, result, tech, spec


# --- model emission (no ngspice needed) ------------------------------------

def test_emit_square_law_for_generic():
    model = netlist._emit_model(load_tech("generic"))
    assert "level=1" in model and "kp=" in model and ".model nmos" in model


def test_emit_include_for_ptm():
    model = netlist._emit_model(load_tech("ptm45"))
    assert ".include" in model and "ptm_45nm_HP.pm" in model


# --- bias-current direction (no ngspice needed) -----------------------------

def test_iref_direction_follows_reference_diode():
    """The rig injects into an NMOS-referenced ``ibias`` pin, but pulls the
    current out of a PMOS-referenced one (whose diode conducts from VDD out of
    the pin); no reference diode keeps the historical inject direction."""
    nmos_ref = ["mn1_bias_gen ibias ibias gnd! gnd! nmos"]
    pmos_ref = ["mp1_bias_gen ibias ibias vdd! vdd! pmos"]
    pdk_pmos_ref = ["xp1_bias_gen ibias ibias vdd! vdd! pmos_3p3 w=1u l=1u"]
    assert spice_rig.iref_sink(nmos_ref) is False
    assert spice_rig.iref_sink(pmos_ref) is True
    assert spice_rig.iref_sink(pdk_pmos_ref) is True
    assert spice_rig.iref_sink(["r1_load net_mid gnd! 1k"]) is False
    assert "Iref 0 ibias" in spice_rig.supply_and_bias(3.3, 2e-5)
    assert "Iref ibias 0" in spice_rig.supply_and_bias(3.3, 2e-5, sink=True)


def test_deck_sinks_iref_for_pmos_referenced_dut():
    """_deck adapts the Iref direction to the DUT block it instantiates."""
    ports = ["ibias", "vdd!", "gnd!", "out"]
    netmap = {"ibias": "ibias", "vdd!": "vdd", "gnd!": "0", "out": "out"}
    for diode, expect in (("mp1 ibias ibias vdd! vdd! pmos", "Iref ibias 0"),
                          ("mn1 ibias ibias gnd! gnd! nmos", "Iref 0 ibias")):
        body_dut = f"* t\n.subckt dut __PORTS__\n{diode}\n.ends\n"
        bench = rig.Bench("dut", ports, body_dut, rig._Topo(ports), 3.3, 2e-5, 5e-12, 1.65)
        d = rig._deck(bench, "", netmap, "op")
        assert expect in d


def _top_level_caps(deck_text: str) -> set[tuple[str, str, float]]:
    """``(node, node, farads)`` of every capacitor outside the DUT subckt."""
    top = deck_text.split(".ends", 1)[1]
    return {(t[1], t[2], float(t[3])) for t in map(str.split, top.splitlines())
            if t and t[0][0] in "Cc"}


@pytest.mark.parametrize("outs", [["out"], ["outp", "outn"]])
def test_deck_loads_every_output_with_cl(outs):
    """Issue #222: _deck hangs the spec load capacitance from each DUT output
    to ground — ``out`` single-ended, both ``outp`` and ``outn`` fully
    differential.  Every bench is built by _deck, so none can measure an
    unloaded amplifier."""
    ports = ["ibias", "vdd!", "gnd!", *outs]
    netmap = {"ibias": "ibias", "vdd!": "vdd", "gnd!": "0",
              **{o: o for o in outs}}
    body_dut = "* t\n.subckt dut __PORTS__\n.ends\n"
    bench = rig.Bench("dut", ports, body_dut, rig._Topo(ports), 3.3, 2e-5, 5e-12, 1.65)
    d = rig._deck(bench, "", netmap, "op")
    assert _top_level_caps(d) == {(o, "0", 5e-12) for o in outs}


# --- simulation (requires ngspice) -----------------------------------------

def ngspice(test):
    """Mark ``test`` ``spice`` and skip it when ngspice is not on PATH."""
    skip = pytest.mark.skipif(not ngspice_available(),
                              reason="ngspice not installed")
    return pytest.mark.spice(skip(test))


@ngspice
def test_generic_square_law_tracks_analytical():
    """The square-law SPICE card (``level=1``) should roughly track the analytical formulas."""
    text, result, tech, spec = _active_load_two_stage_se("generic", 5.0, 80, 3.5e6)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    sim = simulate_metrics(text, result, tech, spec)
    assert sim["power_w"] is not None and sim["power_w"] > 0
    # gain within ~20 dB and GBW within ~2x — loose, just a sanity envelope.
    assert sim["gain_db"] is not None
    assert abs(sim["gain_db"] - result.metrics["gain_db"]) < 20
    assert sim["gbw_hz"] is not None
    assert 0.3 < sim["gbw_hz"] / result.metrics["gbw_hz"] < 3.0


@ngspice
def test_ptm_bsim4_runs():
    """The BSIM4 path runs and returns a (much lower) real-device gain."""
    text, result, tech, spec = _active_load_two_stage_se("ptm45", 1.0, 60, 5e5)
    sim = simulate_metrics(text, result, tech, spec)
    assert sim["power_w"] is not None
    # Real 45nm gain is well below the optimistic square-law prediction.
    assert sim["gain_db"] is None or sim["gain_db"] < result.metrics["gain_db"]


@ngspice
def test_resistor_load_biases_in_spice():
    """With the load resistor sized, a resistor-load circuit biases correctly so
    SPICE can measure its open-loop gain (was n/a with the 1k placeholder)."""
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    want = {"input_pair": "differential_pair_pmos", "load": "resistor_load_gnd",
            "tail_current": "current_mirror_tail_pmos", "second_stage": "common_source_nmos",
            "compensation": "miller_cap"}
    circ = next(c for c in enumerate_circuits(topo, mods)
                if all(c.variant_map.get(k).name == v for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("generic")
    spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
                      second_stage_current_ratio=2.5, gain_min_db=40,
                      gbw_min_hz=2.5e6, phase_margin_min_deg=60, slew_rate_min_vps=3.5e6)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    assert result.resistors  # load resistors were sized
    sim = simulate_metrics(text, result, tech, spec)
    assert sim["gain_db"] is not None  # circuit biases → AC measurable


def _simulate_without_gain(monkeypatch):
    """Size the rails-in-SPICE circuit at 1.0 V and simulate it with the AC
    bench reading a gain of -3 dB, as it does for a circuit that settles but
    does not amplify.

    No circuit the synthesizer makes today settles at 1.0 V with a gain at or
    under 0 dB (the earlier ``circuit_0244`` fixture did, #213), so the AC
    reading is stood in for.  The circuit's operating point is real: SPICE
    puts its load and bias devices in triode, which the notes must report.

    :param monkeypatch: The test's ``monkeypatch`` fixture.
    :returns: What :func:`simulate_metrics` reports.
    """
    from circuitgenome.sizer.opamp.verify import simulate

    monkeypatch.setattr(simulate, "_measure_ac", lambda *args, **kwargs: (
        -3.0, None, None, "measured gain ≤ 0 dB — circuit does not amplify as biased",
        None))
    text = two_stage_netlist(RAILS_IN_SPICE_TWO_STAGE)
    parsed = parse(text)
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_single_ended")
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("ptm45")
    spec = SizingSpec(vdd=1.0, vss=0.0, ibias=10e-6, cl=2e-12,
                      second_stage_current_ratio=2.5, gain_min_db=60,
                      gbw_min_hz=2.5e6, phase_margin_min_deg=60, slew_rate_min_vps=5e5)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    return simulate_metrics(text, result, tech, spec)


@ngspice
def test_misbiased_circuit_reports_measured_gain_and_reason(monkeypatch):
    """A circuit that can't bias at low supply reports its measured (≤ 0 dB) gain
    and a diagnostic note, instead of a bare ``n/a``."""
    sim = _simulate_without_gain(monkeypatch)

    # Measured gain ≤ 0 dB (reported, not n/a); GBW/PM remain n/a; notes
    # explain why.
    assert sim["gain_db"] is not None and sim["gain_db"] <= 0
    assert sim["gbw_hz"] is None and sim["phase_margin_deg"] is None
    notes = sim.get("notes")
    assert notes and any("amplify" in n for n in notes)
    assert any("triode" in n or "starved" in n for n in notes)


@ngspice
def test_gnd_referenced_legs_bias_in_spice():
    """A consumer set demanding gnd-referenced and current-source legs (the
    shapes the retired magic_battery_bias used to cover) biases soundly with
    the constructed generator's pref branch. (The rig's ibias direction
    handling for PMOS-referenced pins -- external netlists -- is covered by
    test_iref_direction_follows_reference_diode.)"""
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_buffered_single_ended")
    # common_drain_nmos (a same-polarity follower) is the gnd-referenced-leg
    # demander this test needs; it now lives in the output_stage slot of a
    # buffered topology, biased off its own rail (net_bias6).
    want = {"input_pair": "differential_pair_nmos", "load": "active_load_pmos",
            "tail_current": "current_mirror_tail_nmos", "second_stage": "common_source_pmos",
            "output_stage": "common_drain_nmos", "compensation": "miller_cap"}
    circ = next(c for c in enumerate_circuits(topo, mods)
                if all(c.variant_map.get(k).name == v for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      second_stage_current_ratio=2.5, gain_min_db=60,
                      gbw_min_hz=2e6, phase_margin_min_deg=60, slew_rate_min_vps=3e5)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    assert result.solver_status == "GMID"
    ok, reason = check_bias_soundness(text, result, tech, spec)
    assert ok and reason is None


@ngspice
@pytest.mark.parametrize("input_pair,load", [
    ("differential_pair_pmos", "telescopic_cascode_load_wideswing_pmos"),
    ("differential_pair_nmos", "telescopic_cascode_load_wideswing_nmos"),
])
def test_wideswing_telescopic_loads_bias_in_spice(input_pair, load):
    """The wide-swing telescopic loads (issue #129) bias soundly in SPICE:
    their rail-driven mirror cascodes must sit saturated, which requires the
    bias2 cascode leg to land at Vgs+Vdsat above (NMOS) / below (PMOS) the
    mirror's self-biased gate node -- NOT at the input common-mode. Guards the
    bias_levels regression where the mirror's bottom device (gated by the
    self-biased mirror node, which is_signal_device misreads as a signal net)
    anchored the leg walk at Vcm and drove the cascodes into triode."""
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
    circ = next(c for c in enumerate_circuits(topo, mods)
                if c.variant_map["load"].name == load
                and c.variant_map["input_pair"].name == input_pair)
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      second_stage_current_ratio=2.5, gain_min_db=60,
                      gbw_min_hz=2e6, phase_margin_min_deg=60, slew_rate_min_vps=3e5)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    assert result.solver_status == "GMID"
    ok, reason = check_bias_soundness(text, result, tech, spec)
    assert ok and reason is None


@ngspice
def test_check_bias_soundness_distinguishes_biasing_from_railed():
    """The SPICE DC verdict: a genuinely biasing design is sound; a circuit whose
    operating point rails (a wide-swing telescopic load at 1.0 V) is flagged
    not-sound."""
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_single_ended")

    # genuinely biasing design (generic, 5 V) → sound
    text, result, tech, spec = _active_load_two_stage_se("generic", 5.0, 80, 3.5e6)
    ok, reason = check_bias_soundness(text, result, tech, spec)
    assert ok and reason is None

    # load and bias devices in triode → operating point rails
    text = two_stage_netlist(RAILS_IN_SPICE_TWO_STAGE)
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    spec = SizingSpec(vdd=1.0, vss=0.0, ibias=10e-6, cl=2e-12,
                      second_stage_current_ratio=2.5, gain_min_db=60, gbw_min_hz=2.5e6,
                      phase_margin_min_deg=60, slew_rate_min_vps=5e5)
    tech = load_tech("ptm45")
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    ok, reason = check_bias_soundness(text, result, tech, spec)
    assert not ok and reason and "SPICE bias" in reason


@ngspice
@pytest.mark.parametrize("follower", ["common_drain_pmos", "common_drain_nmos"])
def test_bias_gate_rejects_latched_polarity_behind_follower(follower):
    """Issue #242: the SE .op tries both feedback polarities.  The wrong one
    is positive feedback and latches, and a source follower level-shifts the
    latched rail by a Vgs (PMOS: 0 V → ~0.8 V; NMOS: 3.3 V → ~2.3 V), so the
    output lands inside the 0.1–0.9·Vdd window.  The gate must keep the
    polarity whose output settles at Vcm, not the first in-window one (which
    read the latched state as starved/triode devices)."""
    mods = load_modules()
    topo = next(t for t in load_topologies()
                if t.name == "three_stage_opamp_rnmc_buffered_single_ended")
    want = {"input_pair": "differential_pair_pmos", "load": "resistor_load_gnd",
            "tail_current": "cascode_current_mirror_tail_pmos",
            "second_stage": "common_source_nmos",
            "third_stage": "noninverting_stage_nmos", "output_stage": follower,
            "comp1": "miller_cap", "comp2": "miller_cap"}
    circ = next(c for c in enumerate_circuits(topo, mods)
                if all(c.variant_map.get(k) and c.variant_map[k].name == v
                       for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      second_stage_current_ratio=2.5, gain_min_db=60,
                      gbw_min_hz=2e6, phase_margin_min_deg=60,
                      slew_rate_min_vps=3e5, power_max_w=2e-3,
                      output_swing_max_v=3.0, output_swing_min_v=0.3)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    ok, reason = check_bias_soundness(text, result, tech, spec)
    assert ok and reason is None, reason


@ngspice
def test_sky130_width_max_device_is_modelable():
    """Regression (#77): a device snapped to sky130's width.max must still land in
    a PDK model bin. The bin wmax=100 µm is an EXCLUSIVE bound, so a device at
    exactly 100 µm hits no bin, ngspice aborts ('could not find a valid
    modelname'), and the .op reader misreports it as non-convergence. Fails if
    width.max regresses to >= the bin boundary (a maxed device stops modelling)."""
    import re
    tech = load_tech("sky130")
    deck_text = (
        "* sky130 width.max modelability (#77)\n"
        f'.lib "{tech.spice_lib.file}" tt\n.option scale=1.0u\n'
        f"xM d g 0 0 sky130_fd_pr__pfet_01v8 w={tech.width.max} l=0.3 nf=1\n"
        "vg g 0 -0.9\nvdd d 0 -1.0\n"
        ".control\nop\nprint @m.xM.msky130_fd_pr__pfet_01v8[id]\n.endc\n.end\n")
    out = ngspice_runner.run_capture(deck_text)
    assert out and re.search(r"\[id\]\s*=\s*[-\d.eE+]+", out), (
        f"a device at sky130 width.max={tech.width.max}µm found no PDK model bin "
        f"(ngspice aborted before the .op):\n{out}")


# --- FD bias gate (issue #162) ----------------------------------------------

def _fd_circuit(want: dict[str, str], include_infeasible: bool = False):
    """First FD two-stage circuit matching ``want``; return (text, parsed, fbr, topo).

    ``include_infeasible`` reaches the cmfb_absent combinations (#208)."""
    mods = load_modules()
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_fully_differential")
    circ = next(c for c in enumerate_circuits(
                    topo, mods, config={"include_infeasible": include_infeasible})
                if all(c.variant_map.get(k) and c.variant_map[k].name == v
                       for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    return text, parsed, fbr, topo


@ngspice
def test_fd_bias_gate_passes_cm_regulated_cmfb_family():
    """Post-#165 a CMFB variant regulates its own output CM, so the gate's
    open-input .op finds a healthy mid-rail operating point and passes it —
    the gate only ever downgrades on positive evidence.  (Pre-#165 this
    family railed at the second-stage interface on every tech.)"""
    text, parsed, fbr, topo = _fd_circuit({
        "input_pair": "differential_pair_pmos",
        "load": "current_source_load_nmos",
        "cmfb": "resistive_sense_cmfb_nmos_mirror_inverting"})
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      second_stage_current_ratio=2.5, gain_min_db=60,
                      gbw_min_hz=2e6, phase_margin_min_deg=60)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    ok, reason = check_bias_soundness(text, result, tech, spec)
    assert ok and reason is None, reason


@ngspice
def test_fd_bias_gate_catches_unregulated_mirror_family():
    """A cmfb_absent mirror-load FD leaves its output CM unregulated: at the
    open-input operating point (the state the post-#165 benches measure in)
    the outputs split/rail, and the gate condemns it — previously invisible
    because the gate auto-passed FD and the old bench ties suppressed the
    split by forcing outp == outn."""
    text, parsed, fbr, topo = _fd_circuit({
        "input_pair": "differential_pair_nmos",
        "load": "active_load_pmos",
        "tail_current": "resistor_tail_gnd",
        "comp_p": "miller_cap_with_nulling_resistor",
        "comp_n": "miller_cap"}, include_infeasible=True)
    tech = load_tech("ptm45")
    spec = SizingSpec(vdd=1.0, vss=0.0, ibias=20e-6, cl=5e-12,
                      second_stage_current_ratio=2.5, gain_min_db=45,
                      gbw_min_hz=2e6, phase_margin_min_deg=60)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    ok, reason = check_bias_soundness(text, result, tech, spec)
    assert not ok and reason and "SPICE bias" in reason


def _gf180_fd_nmos_mirror():
    """A sized gf180 two-stage FD with the low-gain NMOS-mirror CMFB."""
    text, parsed, fbr, topo = _fd_circuit({
        "input_pair": "differential_pair_pmos",
        "load": "current_source_load_nmos",
        "cmfb": "resistive_sense_cmfb_nmos_mirror_inverting"})
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      second_stage_current_ratio=2.5, gain_min_db=60,
                      gbw_min_hz=2e6, phase_margin_min_deg=60,
                      slew_rate_min_vps=3e5)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    return text, result, tech, spec


@ngspice
def test_fd_cm_gate_condemns_high_gain_cmfb():
    """Issue #208: the pre-#208 high-gain CMFB (the amp's mirror output drives
    the load gates as a voltage) puts the CM-loop crossover far above GBW, so
    the output CM rings indefinitely after a kick — an unstable equilibrium
    that .op and the differential benches cannot see.  The low-gain form
    settles; rewiring the same sized circuit back to the high-gain amp (m2
    drains into out, no output diode) must be condemned."""
    import re
    from circuitgenome.sizer.opamp.verify import op
    text, result, tech, spec = _gf180_fd_nmos_mirror()
    limit = op._SETTLED_FRAC * spec.vdd
    ring = op._fd_ringing(text, result, tech, spec)
    if ring is None:
        pytest.skip("settling transient hit the ngspice CPU limit")
    assert max(ring) <= limit

    high_gain = re.sub(r"^m2_cmfb vdd!", "m2_cmfb net_cmfb_out", text, flags=re.M)
    high_gain = re.sub(r"^m6_cmfb .*\n", "", high_gain, flags=re.M)
    assert high_gain != text
    ring = op._fd_ringing(high_gain, result, tech, spec)
    if ring is None:
        pytest.skip("settling transient hit the ngspice CPU limit")
    cm, _dm = ring
    assert cm > limit
    ok, reason = check_bias_soundness(high_gain, result, tech, spec)
    assert not ok and "do not settle" in reason and "CMFB" in reason


@ngspice
@pytest.mark.parametrize("comp2,gm3_scale,settles", [
    ("miller_cap", 1.0, True),
    ("miller_cap_with_nulling_resistor", 1.0, True),
    ("miller_cap", 0.3, False),
])
def test_fd_settling_gate_catches_local_loop_oscillation(comp2, gm3_scale, settles):
    """Issue #208: a gf180 NMC FD whose inner nested-Miller pole pair is
    under-damped rings differentially at ~25 MHz — far above its ~7.7 MHz
    crossover, while the open-loop AC bench still reads PM ≈ 88° (it only
    sees the global loop).  The sizer keeps gm3 ≥ 3.5·gm2 and sizes Cc2 for
    the inner pair's damping, so both a plain and a nulling-resistor comp2
    settle; restoring the old inner loop by hand (third-stage signal W × 0.3
    → gm3 ≈ 2·gm2, Cc2 = Cc1/4, and the third-stage current source back to
    the single 100 µm device it was clamped to, which carried ~half its
    planned current) brings the ringing back, and the settling gate's
    one-sided kick must condemn it."""
    mods = load_modules()
    topo = next(t for t in load_topologies()
                if t.name == "three_stage_opamp_nmc_fully_differential")
    want = {"input_pair": "differential_pair_pmos", "load": "current_source_load_nmos",
            "cmfb": "resistive_sense_cmfb_nmos_mirror_inverting",
            "comp1_p": "miller_cap", "comp1_n": "miller_cap",
            "comp2_p": comp2, "comp2_n": comp2}
    circ = next(c for c in enumerate_circuits(topo, mods)
                if all(c.variant_map[k].name == v for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      second_stage_current_ratio=2.5, third_stage_current_ratio=5.0,
                      gain_min_db=60, gbw_min_hz=2e6, phase_margin_min_deg=60)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    if gm3_scale != 1.0:  # restore the old inner loop: gm3 ≈ 2·gm2, Cc2 = Cc1/4
        def _old(ref, s):
            if ref.startswith("mn1_third_stage"):
                return replace(s, w_um=s.w_um * gm3_scale)
            if ref.startswith("mp1_third_stage"):  # the old width-clamped source
                return replace(s, w_um=tech.width.max, fingers=1)
            return s
        tr = {ref: _old(ref, s) for ref, s in result.transistors.items()}
        cc1 = next(c for ref, c in result.capacitors.items() if "comp1" in ref)
        caps = {ref: (cc1 / 4.0 if "comp2" in ref else c)
                for ref, c in result.capacitors.items()}
        result = replace(result, transistors=tr, capacitors=caps)
    from circuitgenome.sizer.opamp.verify import op
    if op._fd_ringing(text, result, tech, spec) is None:
        # A timed-out transient is "no evidence" and the gate passes; the
        # verdict this test pins cannot be observed then.
        pytest.skip("settling transient hit the ngspice CPU limit")
    ok, reason = check_bias_soundness(text, result, tech, spec)
    assert ok is settles, reason
    if not settles:
        assert "differential output oscillates" in reason


# A GMID-sized gf180 RNMC buffered FD op-amp (#266's sample design #4620:
# PMOS second stage, noninverting_stage_nmos third stage, a bare Cc2 on the p
# half), frozen with its sizes so the test pins the settling gate's numerics,
# not whatever the sizer makes of the circuit.  Its RNMC inner loop has a
# weakly unstable pole pair at ~120 MHz (zeta ~ -0.04).
_FD_4620_NETLIST = """\
.subckt c4620 ibias vcm_ref in1 in2 outp outn vdd! gnd!
m1_input_pair net_loadout1 in1 net_tail net_tail nmos
m2_input_pair net_loadout2 in2 net_tail net_tail nmos
m1_load net_loadout1 net_cmfb_out vdd! vdd! pmos
m2_load net_loadout2 net_cmfb_out vdd! vdd! pmos
mn1_tail_current net_bias7 net_bias7 gnd! gnd! nmos
mn2_tail_current tail_current_internal_1 net_bias7 gnd! gnd! nmos
mn3_tail_current net_tail net_bias8 tail_current_internal_1 gnd! nmos
mnref_bias_gen ibias ibias gnd! gnd! nmos
mnfeed_bias_gen bias_gen_feed_pref ibias gnd! gnd! nmos
mpfeed_bias_gen bias_gen_feed_pref bias_gen_feed_pref vdd! vdd! pmos
mpcasc_bias_gen bias_gen_ncasc bias_gen_feed_pref vdd! vdd! pmos
mncdio_bias_gen bias_gen_ncasc bias_gen_ncasc gnd! gnd! nmos
mnpref_bias_gen bias_gen_prefsrc ibias gnd! gnd! nmos
mncasc_bias_gen bias_gen_pref bias_gen_ncasc bias_gen_prefsrc gnd! nmos
mppref_bias_gen bias_gen_pref bias_gen_pref vdd! vdd! pmos
mp4_bias_gen net_bias4 bias_gen_pref vdd! vdd! pmos
mn4_bias_gen net_bias4 net_bias4 gnd! gnd! nmos
mp5_bias_gen net_bias5 bias_gen_pref vdd! vdd! pmos
mn5_bias_gen net_bias5 net_bias5 gnd! gnd! nmos
mp6_bias_gen net_bias6 bias_gen_pref vdd! vdd! pmos
mn6_bias_gen net_bias6 net_bias6 gnd! gnd! nmos
mp7_bias_gen net_bias7 bias_gen_pref vdd! vdd! pmos
mp8_bias_gen net_bias8 bias_gen_pref vdd! vdd! pmos
mn8_bias_gen net_bias8 net_bias8 bias_gen_mid8 gnd! nmos
r8_bias_gen bias_gen_mid8 gnd! 1k
mp9_bias_gen net_bias9 bias_gen_pref vdd! vdd! pmos
mn9_bias_gen net_bias9 net_bias9 gnd! gnd! nmos
r1_cmfb outp cmfb_sense 1k
r2_cmfb outn cmfb_sense 1k
m1_cmfb cmfb_d1 vcm_ref cmfb_tail gnd! nmos
m2_cmfb net_cmfb_out cmfb_sense cmfb_tail gnd! nmos
m3_cmfb cmfb_d1 cmfb_d1 vdd! vdd! pmos
m4_cmfb net_cmfb_out net_cmfb_out vdd! vdd! pmos
m5_cmfb cmfb_tail net_bias4 gnd! gnd! nmos
mp1_second_stage_p net_mid2_p net_loadout2 vdd! vdd! pmos
mn1_second_stage_p net_mid2_p net_bias5 gnd! gnd! nmos
mn1_third_stage_p third_stage_p_nmir net_mid2_p gnd! gnd! nmos
mp2_third_stage_p net_ampout_p third_stage_p_nmir vdd! vdd! pmos
mp1_third_stage_p third_stage_p_nmir third_stage_p_nmir vdd! vdd! pmos
mn2_third_stage_p net_ampout_p net_bias6 gnd! gnd! nmos
mn1_output_stage_p vdd! net_ampout_p outp gnd! nmos
mn2_output_stage_p outp net_bias9 gnd! gnd! nmos
c1_comp1_p net_loadout2 net_ampout_p 1p
c1_comp2_p net_loadout2 net_mid2_p 1p
mp1_second_stage_n net_mid2_n net_loadout1 vdd! vdd! pmos
mn1_second_stage_n net_mid2_n net_bias5 gnd! gnd! nmos
mn1_third_stage_n third_stage_n_nmir net_mid2_n gnd! gnd! nmos
mp2_third_stage_n net_ampout_n third_stage_n_nmir vdd! vdd! pmos
mp1_third_stage_n third_stage_n_nmir third_stage_n_nmir vdd! vdd! pmos
mn2_third_stage_n net_ampout_n net_bias6 gnd! gnd! nmos
mn1_output_stage_n vdd! net_ampout_n outn gnd! nmos
mn2_output_stage_n outn net_bias9 gnd! gnd! nmos
c1_comp1_n net_loadout1 net_ampout_n 1p
c1_comp2_n net_loadout1 comp2_n_ind 1p
r1_comp2_n comp2_n_ind net_mid2_n 1k
.ends
"""
_FD_4620_SIZES = {  # ref: (W µm, L µm, fingers)
    "m1_input_pair": (0.860, 0.56, 1),
    "m2_input_pair": (0.860, 0.56, 1),
    "m1_load": (8.880, 0.56, 1),
    "m2_load": (8.880, 0.56, 1),
    "mn1_tail_current": (9.760, 1.12, 1),
    "mn2_tail_current": (9.760, 1.12, 1),
    "mn3_tail_current": (9.760, 1.12, 1),
    "mp1_second_stage_p": (100.000, 0.56, 1),
    "mn1_second_stage_p": (19.520, 1.12, 1),
    "mp1_second_stage_n": (100.000, 0.56, 1),
    "mn1_second_stage_n": (19.520, 1.12, 1),
    "mn1_third_stage_p": (8.580, 0.56, 1),
    "mp1_third_stage_p": (30.710, 0.56, 1),
    "mp2_third_stage_p": (30.710, 0.56, 1),
    "mn2_third_stage_p": (48.800, 1.12, 1),
    "mn1_third_stage_n": (8.580, 0.56, 1),
    "mp1_third_stage_n": (30.710, 0.56, 1),
    "mp2_third_stage_n": (30.710, 0.56, 1),
    "mn2_third_stage_n": (48.800, 1.12, 1),
    "mn1_output_stage_p": (9.630, 0.28, 1),
    "mn2_output_stage_p": (9.760, 1.12, 1),
    "mn1_output_stage_n": (9.630, 0.28, 1),
    "mn2_output_stage_n": (9.760, 1.12, 1),
    "mnref_bias_gen": (9.760, 1.12, 1),
    "mnfeed_bias_gen": (9.760, 1.12, 1),
    "mpfeed_bias_gen": (42.085, 1.12, 1),
    "mnpref_bias_gen": (9.760, 1.12, 1),
    "mncasc_bias_gen": (100.000, 1.12, 1),
    "mppref_bias_gen": (42.085, 1.12, 1),
    "mpcasc_bias_gen": (42.085, 1.12, 1),
    "mncdio_bias_gen": (3.255, 1.12, 1),
    "mp4_bias_gen": (42.085, 1.12, 1),
    "mn4_bias_gen": (9.760, 1.12, 1),
    "mp5_bias_gen": (42.085, 1.12, 1),
    "mn5_bias_gen": (9.760, 1.12, 1),
    "mp6_bias_gen": (42.085, 1.12, 1),
    "mn6_bias_gen": (9.760, 1.12, 1),
    "mp7_bias_gen": (42.085, 1.12, 1),
    "mp8_bias_gen": (42.085, 1.12, 1),
    "mn8_bias_gen": (9.760, 1.12, 1),
    "mp9_bias_gen": (42.085, 1.12, 1),
    "mn9_bias_gen": (9.760, 1.12, 1),
    "m1_cmfb": (2.495, 0.56, 1),
    "m2_cmfb": (2.495, 0.56, 1),
    "m3_cmfb": (8.880, 0.56, 1),
    "m4_cmfb": (8.880, 0.56, 1),
    "m5_cmfb": (9.760, 1.12, 1),
}
_FD_4620_R = {
    "r8_bias_gen": 13528.9,
    "r1_cmfb": 1000000.0,
    "r2_cmfb": 1000000.0,
    "r1_comp2_n": 1677.0,
}
_FD_4620_C = {
    "c1_comp1_p": 1.25e-12,
    "c1_comp2_p": 1.25e-12,
    "c1_comp1_n": 1.25e-12,
    "c1_comp2_n": 1.25e-12,
}
_FD_4620_GBW_HZ = 7650295


@ngspice
def test_fd_settling_gate_resolves_a_fast_local_oscillation():
    """Issue #266: the settling transient's time step must resolve a ~120 MHz
    local-loop oscillation.  At ngspice's default step (t_end / 4000,
    ~1.3 ns here) the integrator's own error damps #4620's weakly unstable
    pair and the outputs read settled; at any step <= 1.2 ns they ring at
    140-180 mV differential, far above the 33 mV limit."""
    from circuitgenome.sizer.models import SizingResult, TransistorSizing
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12)
    result = SizingResult(
        transistors={ref: TransistorSizing(ref, w, l, 0.0, 0.0, 0.0, fingers=f)
                     for ref, (w, l, f) in _FD_4620_SIZES.items()},
        resistors=_FD_4620_R, capacitors=_FD_4620_C,
        metrics={"gbw_hz": _FD_4620_GBW_HZ}, margins={}, solver_status="GMID")
    from circuitgenome.sizer.opamp.verify import op
    if op._fd_ringing(_FD_4620_NETLIST, result, tech, spec) is None:
        pytest.skip("settling transient hit the ngspice CPU limit")
    ok, reason = check_bias_soundness(_FD_4620_NETLIST, result, tech, spec)
    assert not ok and "differential output oscillates" in reason, reason


# A GMID-sized gf180 RNMC single-ended op-amp from #269's sample (design #418:
# a nulling resistor in Cc1 sized against CL, ~8.3 kOhm), frozen with its sizes
# so the test pins the AC bench, not the sizer.  Its open-loop gain dips under
# 0 dB at 10 MHz, comes back up and crosses again at 27 MHz with ~5 deg left:
# in unity feedback a small step rings at 28 MHz.
_RNMC_SE_418_NETLIST = """\
.subckt dut ibias in1 in2 out vdd! gnd!
m1_input_pair net_diff1 in1 net_tail net_tail nmos
m2_input_pair net_fold2 in2 net_tail net_tail nmos
mp1_load net_diff1 net_bias1 vdd! vdd! pmos
mp2_load net_fold2 net_bias1 vdd! vdd! pmos
mp3_load load_internal_0 net_bias2 net_diff1 vdd! pmos
mp4_load net_mid1 net_bias2 net_fold2 vdd! pmos
mn1_load load_internal_0 load_internal_0 load_internal_1 gnd! nmos
mn2_load net_mid1 load_internal_0 load_internal_2 gnd! nmos
mn3_load load_internal_1 load_internal_1 gnd! gnd! nmos
mn4_load load_internal_2 load_internal_1 gnd! gnd! nmos
r1_tail_current net_tail gnd! 1k
mnref_bias_gen ibias ibias gnd! gnd! nmos
mnfeed_bias_gen bias_gen_feed_pref ibias gnd! gnd! nmos
mpfeed_bias_gen bias_gen_feed_pref bias_gen_feed_pref vdd! vdd! pmos
mpcasc_bias_gen bias_gen_ncasc bias_gen_feed_pref vdd! vdd! pmos
mncdio_bias_gen bias_gen_ncasc bias_gen_ncasc gnd! gnd! nmos
mnpref_bias_gen bias_gen_prefsrc ibias gnd! gnd! nmos
mncasc_bias_gen bias_gen_pref bias_gen_ncasc bias_gen_prefsrc gnd! nmos
mppref_bias_gen bias_gen_pref bias_gen_pref vdd! vdd! pmos
mn1_bias_gen net_bias1 ibias gnd! gnd! nmos
mp1_bias_gen net_bias1 net_bias1 vdd! vdd! pmos
mn2_bias_gen net_bias2 ibias gnd! gnd! nmos
mp2_bias_gen net_bias2 net_bias2 bias_gen_mid2 vdd! pmos
r2_bias_gen bias_gen_mid2 vdd! 1k
mp5_bias_gen net_bias5 bias_gen_pref vdd! vdd! pmos
mn5_bias_gen net_bias5 net_bias5 gnd! gnd! nmos
mp6_bias_gen net_bias6 bias_gen_pref vdd! vdd! pmos
mn6_bias_gen net_bias6 net_bias6 gnd! gnd! nmos
mp1_second_stage net_mid2 net_mid1 vdd! vdd! pmos
mn1_second_stage net_mid2 net_bias5 gnd! gnd! nmos
mn1_third_stage third_stage_nmir net_mid2 gnd! gnd! nmos
mp2_third_stage out third_stage_nmir vdd! vdd! pmos
mp1_third_stage third_stage_nmir third_stage_nmir vdd! vdd! pmos
mn2_third_stage out net_bias6 gnd! gnd! nmos
r1_comp1 net_mid1 comp1_cn 1k
c1_comp1 comp1_cn out 1p
c1_comp2 net_mid1 net_mid2 1p
.ends
"""
_RNMC_SE_418_SIZES = {  # ref: (W um, L um)
    "m1_input_pair": (0.860, 0.56),
    "m2_input_pair": (0.860, 0.56),
    "mp1_load": (42.085, 1.12),
    "mp2_load": (42.085, 1.12),
    "mp3_load": (21.040, 1.12),
    "mp4_load": (21.040, 1.12),
    "mn1_load": (2.495, 0.56),
    "mn2_load": (2.495, 0.56),
    "mn3_load": (2.495, 0.56),
    "mn4_load": (2.495, 0.56),
    "mp1_second_stage": (100.000, 0.56),
    "mn1_second_stage": (19.520, 1.12),
    "mn1_third_stage": (8.580, 0.56),
    "mp1_third_stage": (30.710, 0.56),
    "mp2_third_stage": (30.710, 0.56),
    "mn2_third_stage": (48.800, 1.12),
    "mnref_bias_gen": (9.760, 1.12),
    "mnfeed_bias_gen": (9.760, 1.12),
    "mpfeed_bias_gen": (42.085, 1.12),
    "mnpref_bias_gen": (9.760, 1.12),
    "mncasc_bias_gen": (100.000, 1.12),
    "mppref_bias_gen": (42.085, 1.12),
    "mn1_bias_gen": (9.760, 1.12),
    "mp1_bias_gen": (42.085, 1.12),
    "mn2_bias_gen": (9.760, 1.12),
    "mp2_bias_gen": (42.085, 1.12),
    "mpcasc_bias_gen": (42.085, 1.12),
    "mncdio_bias_gen": (3.255, 1.12),
    "mp5_bias_gen": (42.085, 1.12),
    "mn5_bias_gen": (9.760, 1.12),
    "mp6_bias_gen": (42.085, 1.12),
    "mn6_bias_gen": (9.760, 1.12),
}
_RNMC_SE_418_R = {
    "r1_tail_current": 33602.7,
    "r2_bias_gen": 12721.7,
    "r1_comp1": 8333.1,
}
_RNMC_SE_418_C = {
    "c1_comp1": 1.25e-12,
    "c1_comp2": 4.6875e-13,
}


@ngspice
def test_ac_bench_reports_the_worst_zero_db_crossing():
    """Issue #269: an open loop that crosses 0 dB more than once is judged
    by its worst crossing.  #418's gain dips below 0 dB at 10 MHz (PM ~104 deg
    there), comes back above it and crosses again at 27 MHz with ~5 deg left;
    the bench used to report only the first crossing."""
    from circuitgenome.sizer.models import SizingResult, TransistorSizing
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12)
    result = SizingResult(
        transistors={ref: TransistorSizing(ref, w, l, 0.0, 0.0, 0.0)
                     for ref, (w, l) in _RNMC_SE_418_SIZES.items()},
        resistors=_RNMC_SE_418_R, capacitors=_RNMC_SE_418_C,
        metrics={}, margins={}, solver_status="GMID")
    sim = simulate_metrics(_RNMC_SE_418_NETLIST, result, tech, spec)
    gbw, pm = sim["gbw_hz"], sim["phase_margin_deg"]
    assert gbw is not None and 5e6 < gbw < 15e6   # the first crossing is the GBW
    assert pm is not None and pm < 30, pm


@ngspice
def test_se_power_is_measured_in_unity_feedback():
    """Issue #271: single-ended power is read where the amplifier runs.

    With both inputs at Vcm and no loop, #418's output rails and drags its
    internal nodes along; its PMOS second stage then turns the third stage's
    NMOS input device fully on into a bare diode mirror, which drew ~7.9 mW.
    In unity feedback every stage carries its planned current (third stage
    ~100 uA, second ~40 uA): about 1 mW in all.
    """
    from circuitgenome.sizer.models import SizingResult, TransistorSizing
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12)
    result = SizingResult(
        transistors={ref: TransistorSizing(ref, w, l, 0.0, 0.0, 0.0)
                     for ref, (w, l) in _RNMC_SE_418_SIZES.items()},
        resistors=_RNMC_SE_418_R, capacitors=_RNMC_SE_418_C,
        metrics={}, margins={}, solver_status="GMID")
    sim = simulate_metrics(_RNMC_SE_418_NETLIST, result, tech, spec)
    assert sim["power_w"] is not None and 0.7e-3 < sim["power_w"] < 1.5e-3, \
        sim["power_w"]


@ngspice
@pytest.mark.parametrize("build", [
    lambda: _active_load_one_stage("gf180mcu", 3.3),
    _gf180_fd_nmos_mirror,
], ids=["one_stage", "two_stage_fd_cmfb"])
def test_predicted_power_matches_the_supply_current(build):
    """Issue #285: the predicted power is the current the planned devices draw
    from vdd!, which is what the bench's ``i(Vsup)`` reads.  It used to count
    one ``ibias`` per bias-generator transistor (both devices of a leg, the
    tail diode twice, and the off-chip reference) and to miss the CMFB:
    +93 % on the one-stage OTA, +44 % on the FD two-stage."""
    text, result, tech, spec = build()
    name, ports, body = netlist.parse_subckt(text)
    body_dut = netlist.dut(tech, name, netlist.inject_sizes(body, result))
    measured = power._measure_power(rig.Bench(
        name, ports, body_dut, rig._Topo(ports), spec.vdd, spec.ibias, spec.cl,
        spec.vdd / 2))
    assert measured is not None
    assert result.metrics["power_w"] == pytest.approx(measured, rel=0.1)


@ngspice
def test_fd_swing_and_slew_measured():
    """Issue #208: FD output swing and slew rate are measured per output (the
    sizer's definition), not left None — a None on a constrained spec left
    every FD design "unverified".  A resistive-sense current-source-load
    two-stage swings close to both rails, and slews at the same order as the
    model's ibias/Cc."""
    text, result, tech, spec = _gf180_fd_nmos_mirror()
    sim = simulate_metrics(text, result, tech, spec)
    assert sim["output_swing_max_v"] is not None and sim["output_swing_max_v"] > 0.9 * spec.vdd
    assert sim["output_swing_min_v"] is not None and sim["output_swing_min_v"] < 0.1 * spec.vdd
    sr, sr_model = sim["slew_rate_vps"], result.metrics["slew_rate_vps"]
    assert sr is not None and 0.25 * sr_model < sr < 2.0 * sr_model


# --- FD open-loop AC metrics (issue #61) ------------------------------------
#
# The FD AC bench (rig._loop_fb / _measure_ac, FD branch) drives vcm_ref to
# the output CM and lets the on-chip CMFB regulate it, anchors the inputs at Vcm
# through huge resistors for the differential operating point, and measures
# v(outp)-v(outn) open-loop.  These reported n/a before the #165/#167 CMFB
# rewire and the #162 bias gate (the CMFB common-mode loop fought the old
# outp->inn/outn->inp DC feedback ties); these tests lock in real gain/GBW/PM.

@ngspice
@pytest.mark.parametrize("cmfb", ["resistive_sense_cmfb_pmos_mirror_inverting",
                                  "dda_cmfb_pmos_mirror_inverting"])
def test_fd_two_stage_ac_metrics_are_real(cmfb):
    """A feasible two-stage FD folded-cascode op-amp reports measured
    gain/GBW/PM, not n/a (issue #61)."""
    text, parsed, fbr, topo = _fd_circuit({
        "input_pair": "differential_pair_pmos",
        "load": "folded_cascode_load_pmos_input_differential_output",
        "tail_current": "current_mirror_tail_pmos",
        "comp_p": "miller_cap", "comp_n": "miller_cap",
        "second_stage_p": "common_source_nmos",
        "second_stage_n": "common_source_nmos",
        "cmfb": cmfb})
    tech = load_tech("ptm45")
    spec = SizingSpec(vdd=1.0, vss=0.0, ibias=15e-6, cl=2e-12,
                      second_stage_current_ratio=2.5, gain_min_db=50,
                      gbw_min_hz=2e6, phase_margin_min_deg=60, slew_rate_min_vps=1e6,
                      output_swing_max_v=0.8, output_swing_min_v=0.2)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    assert result.solver_status == "GMID"
    sim = simulate_metrics(text, result, tech, spec)
    assert sim["gain_db"] is not None and sim["gain_db"] > 0
    assert sim["gbw_hz"] is not None and sim["gbw_hz"] > 0
    pm = sim["phase_margin_deg"]
    assert pm is not None and 0 < pm <= 180
    # A clean measurement leaves no "not measurable" AC diagnostic.
    assert not any("not measurable" in n for n in sim.get("notes", []))


# A GMID-sized three-stage FD op-amp (rnmc, folded-cascode differential-output
# load), frozen so the test reads one known circuit. The CMFB
# senses the true outputs (outp/outn) per #167, so the output CM regulates and
# the open-loop FD bench measures a real ~71 dB gain.  Both caps start at the
# first-stage output and the third stage is non-inverting (issue #236): the
# old wiring left no cap around the whole chain and measured PM -5° at CL.
_FD_THREE_STAGE_NETLIST = """\
.subckt dut ibias vcm_ref in1 in2 outp outn vdd! gnd!
m1_input_pair net_diff1 in1 net_tail net_tail pmos
m2_input_pair net_diff2 in2 net_tail net_tail pmos
mp1_load load_internal_0 net_cmfb_out vdd! vdd! pmos
mp2_load load_internal_1 net_cmfb_out vdd! vdd! pmos
mp3_load net_loadout1 net_bias3 load_internal_0 vdd! pmos
mp4_load net_loadout2 net_bias3 load_internal_1 vdd! pmos
mn1_load net_loadout1 net_bias2 net_diff1 gnd! nmos
mn2_load net_loadout2 net_bias2 net_diff2 gnd! nmos
mn3_load net_diff1 net_bias1 gnd! gnd! nmos
mn4_load net_diff2 net_bias1 gnd! gnd! nmos
m1_tail_current net_bias7 net_bias7 vdd! vdd! pmos
m2_tail_current net_tail net_bias7 vdd! vdd! pmos
mnref_bias_gen ibias ibias gnd! gnd! nmos
mnfeed_bias_gen bias_gen_feed_pref ibias gnd! gnd! nmos
mpfeed_bias_gen bias_gen_feed_pref bias_gen_feed_pref vdd! vdd! pmos
mpcasc_bias_gen bias_gen_ncasc bias_gen_feed_pref vdd! vdd! pmos
mncdio_bias_gen bias_gen_ncasc bias_gen_ncasc gnd! gnd! nmos
mnpref_bias_gen bias_gen_prefsrc ibias gnd! gnd! nmos
mncasc_bias_gen bias_gen_pref bias_gen_ncasc bias_gen_prefsrc gnd! nmos
mppref_bias_gen bias_gen_pref bias_gen_pref vdd! vdd! pmos
mp1_bias_gen net_bias1 bias_gen_pref vdd! vdd! pmos
mn1_bias_gen net_bias1 net_bias1 gnd! gnd! nmos
mp2_bias_gen net_bias2 bias_gen_pref vdd! vdd! pmos
mn2_bias_gen net_bias2 net_bias2 bias_gen_mid2 gnd! nmos
r2_bias_gen bias_gen_mid2 gnd! 1k
mn3_bias_gen net_bias3 ibias gnd! gnd! nmos
mp3_bias_gen net_bias3 net_bias3 bias_gen_mid3 vdd! pmos
r3_bias_gen bias_gen_mid3 vdd! 1k
mp4_bias_gen net_bias4 bias_gen_pref vdd! vdd! pmos
mn4_bias_gen net_bias4 net_bias4 gnd! gnd! nmos
mn5_bias_gen net_bias5 ibias gnd! gnd! nmos
mp5_bias_gen net_bias5 net_bias5 vdd! vdd! pmos
mn6_bias_gen net_bias6 ibias gnd! gnd! nmos
mp6_bias_gen net_bias6 net_bias6 vdd! vdd! pmos
mn7_bias_gen net_bias7 ibias gnd! gnd! nmos
r1_cmfb outp cmfb_sense 1k
r2_cmfb outn cmfb_sense 1k
m1_cmfb cmfb_d1 vcm_ref cmfb_tail gnd! nmos
m2_cmfb net_cmfb_out cmfb_sense cmfb_tail gnd! nmos
m3_cmfb cmfb_d1 cmfb_d1 vdd! vdd! pmos
m4_cmfb net_cmfb_out net_cmfb_out vdd! vdd! pmos
m5_cmfb cmfb_tail net_bias4 gnd! gnd! nmos
mn1_second_stage_p net_mid2_p net_loadout2 gnd! gnd! nmos
mp1_second_stage_p net_mid2_p net_bias5 vdd! vdd! pmos
mp1_third_stage_p third_stage_p_pmir net_mid2_p vdd! vdd! pmos
mn2_third_stage_p outp third_stage_p_pmir gnd! gnd! nmos
mn1_third_stage_p third_stage_p_pmir third_stage_p_pmir gnd! gnd! nmos
mp2_third_stage_p outp net_bias6 vdd! vdd! pmos
c1_comp1_p net_loadout2 outp 1p
c1_comp2_p net_loadout2 net_mid2_p 1p
mn1_second_stage_n net_mid2_n net_loadout1 gnd! gnd! nmos
mp1_second_stage_n net_mid2_n net_bias5 vdd! vdd! pmos
mp1_third_stage_n third_stage_n_pmir net_mid2_n vdd! vdd! pmos
mn2_third_stage_n outn third_stage_n_pmir gnd! gnd! nmos
mn1_third_stage_n third_stage_n_pmir third_stage_n_pmir gnd! gnd! nmos
mp2_third_stage_n outn net_bias6 vdd! vdd! pmos
c1_comp1_n net_loadout1 outn 1p
c1_comp2_n net_loadout1 net_mid2_n 1p
.ends"""


@ngspice
def test_fd_three_stage_ac_metrics_are_real():
    """#61's three-stage FD acceptance criterion: a feasible three-stage FD
    op-amp reports real (positive) gain/GBW/PM, not n/a.  With the #167 CMFB
    output-sense wiring the output CM regulates, so the open-loop bench measures
    ~71 dB.  (PM is only checked to be physical, not >= the 60° spec target: a
    GMID-sized variant can be marginally stable and still be a real, non-n/a
    measurement -- which is all #61 requires.)"""
    parsed = parse(_FD_THREE_STAGE_NETLIST)
    topo = next(t for t in load_topologies()
                if t.name == "three_stage_opamp_rnmc_fully_differential")
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("ptm45")
    spec = SizingSpec(vdd=1.0, vss=0.0, ibias=15e-6, cl=2e-12,
                      second_stage_current_ratio=2.5, third_stage_current_ratio=5.0,
                      gain_min_db=60, gbw_min_hz=2e6, phase_margin_min_deg=60,
                      slew_rate_min_vps=1e6, output_swing_max_v=0.8,
                      output_swing_min_v=0.2)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    assert result.solver_status == "GMID"
    sim = simulate_metrics(_FD_THREE_STAGE_NETLIST, result, tech, spec)
    assert sim["gain_db"] is not None and sim["gain_db"] > 0
    assert sim["gbw_hz"] is not None and sim["gbw_hz"] > 0
    pm = sim["phase_margin_deg"]
    assert pm is not None and 0 < pm <= 180
    assert not any("not measurable" in n for n in sim.get("notes", []))


@ngspice
def test_fd_cmrr_psrr_none_without_mismatch_model():
    """A perfectly matched FD circuit turns neither common mode nor supply into
    a differential output, so a matched deck measures only ngspice's rounding
    floor (169.6/207.2 dB here, reported as CMRR/PSRR before).  ptm45 has no
    mismatch model to break the symmetry, so FD rejection stays None, with a
    note saying why -- even with a clean differential gain."""
    parsed = parse(_FD_THREE_STAGE_NETLIST)
    topo = next(t for t in load_topologies()
                if t.name == "three_stage_opamp_rnmc_fully_differential")
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("ptm45")
    spec = SizingSpec(vdd=1.0, vss=0.0, ibias=15e-6, cl=2e-12,
                      second_stage_current_ratio=2.5, third_stage_current_ratio=5.0,
                      gain_min_db=60, gbw_min_hz=2e6, phase_margin_min_deg=60,
                      slew_rate_min_vps=1e6, output_swing_max_v=0.8,
                      output_swing_min_v=0.2)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    assert result.solver_status == "GMID"
    sim = simulate_metrics(_FD_THREE_STAGE_NETLIST, result, tech, spec)

    assert sim["gain_db"] is not None and sim["gain_db"] > 0
    assert sim["cmrr_db"] is None and sim["psrr_db"] is None
    assert any("no device mismatch model" in n for n in sim.get("notes", []))


# A gf180 RNMC buffered FD op-amp from #266's sample (design #7210: PMOS
# second stage, noninverting_stage_nmos third stage, bare Miller caps on both
# halves), frozen so the test reads one known circuit.
# Behind the source follower its third-stage output carries only its drains,
# so with gm3 >= gm2 the inner pair sits in the right half plane and rings at
# ~120 MHz.  Two things damp it: a gm2 well above gm3 (the second stage's
# signal PMOS must then be wider than one 100 um gf180 device), or a resistor
# in series with Cc2, which cancels the right-half-plane zero a bare Cc2 feeds
# forward.
_FD_RNMC_BUFFERED_NETLIST = """\
.subckt dut ibias vcm_ref in1 in2 outp outn vdd! gnd!
m1_input_pair net_diff1 in1 net_tail net_tail nmos
m2_input_pair net_diff2 in2 net_tail net_tail nmos
mp1_load net_diff1 net_bias1 vdd! vdd! pmos
mp2_load net_diff2 net_bias1 vdd! vdd! pmos
mp3_load net_loadout1 net_bias2 net_diff1 vdd! pmos
mp4_load net_loadout2 net_bias2 net_diff2 vdd! pmos
mn1_load net_loadout1 net_bias3 load_internal_0 gnd! nmos
mn2_load net_loadout2 net_bias3 load_internal_1 gnd! nmos
mn3_load load_internal_0 net_cmfb_out gnd! gnd! nmos
mn4_load load_internal_1 net_cmfb_out gnd! gnd! nmos
r1_tail_current net_tail gnd! 1k
mnref_bias_gen ibias ibias gnd! gnd! nmos
mnfeed_bias_gen bias_gen_feed_pref ibias gnd! gnd! nmos
mpfeed_bias_gen bias_gen_feed_pref bias_gen_feed_pref vdd! vdd! pmos
mpcasc_bias_gen bias_gen_ncasc bias_gen_feed_pref vdd! vdd! pmos
mncdio_bias_gen bias_gen_ncasc bias_gen_ncasc gnd! gnd! nmos
mnpref_bias_gen bias_gen_prefsrc ibias gnd! gnd! nmos
mncasc_bias_gen bias_gen_pref bias_gen_ncasc bias_gen_prefsrc gnd! nmos
mppref_bias_gen bias_gen_pref bias_gen_pref vdd! vdd! pmos
mn1_bias_gen net_bias1 ibias gnd! gnd! nmos
mp1_bias_gen net_bias1 net_bias1 vdd! vdd! pmos
mn2_bias_gen net_bias2 ibias gnd! gnd! nmos
mp2_bias_gen net_bias2 net_bias2 bias_gen_mid2 vdd! pmos
r2_bias_gen bias_gen_mid2 vdd! 1k
mp3_bias_gen net_bias3 bias_gen_pref vdd! vdd! pmos
mn3_bias_gen net_bias3 net_bias3 bias_gen_mid3 gnd! nmos
r3_bias_gen bias_gen_mid3 gnd! 1k
mp4_bias_gen net_bias4 bias_gen_pref vdd! vdd! pmos
mn4_bias_gen net_bias4 net_bias4 gnd! gnd! nmos
mp5_bias_gen net_bias5 bias_gen_pref vdd! vdd! pmos
mn5_bias_gen net_bias5 net_bias5 gnd! gnd! nmos
mp6_bias_gen net_bias6 bias_gen_pref vdd! vdd! pmos
mn6_bias_gen net_bias6 net_bias6 gnd! gnd! nmos
mp9_bias_gen net_bias9 bias_gen_pref vdd! vdd! pmos
mn9_bias_gen net_bias9 net_bias9 gnd! gnd! nmos
r1_cmfb outp cmfb_sense 1k
r2_cmfb outn cmfb_sense 1k
m1_cmfb cmfb_d1 vcm_ref cmfb_tail gnd! nmos
m2_cmfb vdd! cmfb_sense cmfb_tail gnd! nmos
m3_cmfb cmfb_d1 cmfb_d1 vdd! vdd! pmos
m4_cmfb net_cmfb_out cmfb_d1 vdd! vdd! pmos
m5_cmfb cmfb_tail net_bias4 gnd! gnd! nmos
m6_cmfb net_cmfb_out net_cmfb_out gnd! gnd! nmos
mp1_second_stage_p net_mid2_p net_loadout2 vdd! vdd! pmos
mn1_second_stage_p net_mid2_p net_bias5 gnd! gnd! nmos
mn1_third_stage_p third_stage_p_nmir net_mid2_p gnd! gnd! nmos
mp2_third_stage_p net_ampout_p third_stage_p_nmir vdd! vdd! pmos
mp1_third_stage_p third_stage_p_nmir third_stage_p_nmir vdd! vdd! pmos
mn2_third_stage_p net_ampout_p net_bias6 gnd! gnd! nmos
mn1_output_stage_p vdd! net_ampout_p outp gnd! nmos
mn2_output_stage_p outp net_bias9 gnd! gnd! nmos
c1_comp1_p net_loadout2 net_ampout_p 1p
c1_comp2_p net_loadout2 net_mid2_p 1p
mp1_second_stage_n net_mid2_n net_loadout1 vdd! vdd! pmos
mn1_second_stage_n net_mid2_n net_bias5 gnd! gnd! nmos
mn1_third_stage_n third_stage_n_nmir net_mid2_n gnd! gnd! nmos
mp2_third_stage_n net_ampout_n third_stage_n_nmir vdd! vdd! pmos
mp1_third_stage_n third_stage_n_nmir third_stage_n_nmir vdd! vdd! pmos
mn2_third_stage_n net_ampout_n net_bias6 gnd! gnd! nmos
mn1_output_stage_n vdd! net_ampout_n outn gnd! nmos
mn2_output_stage_n outn net_bias9 gnd! gnd! nmos
c1_comp1_n net_loadout1 net_ampout_n 1p
c1_comp2_n net_loadout1 net_mid2_n 1p
.ends
"""


@ngspice
@pytest.mark.parametrize("cc2_resistor", [False, True])
def test_buffered_rnmc_fd_is_sized_to_settle(cc2_resistor):
    """Issue #266: a buffered gf180 RNMC FD design that rang in SPICE now
    settles, and the sizer predicts a real phase margin for it.

    Bare (as synthesized), the sizer used to ask for a gm2 one 100 um PMOS
    cannot deliver, size against it anyway, and leave gm3 >= gm2: the outputs
    rang at ~120 MHz.  Now the raised gm2 is built from parallel devices.
    With a nulling resistor in both Cc2 branches the loop was always damped,
    but the model ignored compensation resistors and predicted PM 0."""
    import re
    text = _FD_RNMC_BUFFERED_NETLIST
    if cc2_resistor:   # miller_cap -> miller_cap_with_nulling_resistor wiring
        text = re.sub(r"^c1_comp2_(\w) (\S+) (\S+) (\S+)$",
                      r"r1_comp2_\1 \2 comp2_\1_cn 1k\nc1_comp2_\1 comp2_\1_cn \3 \4",
                      text, flags=re.M)
        assert text.count("r1_comp2_") == 2
    parsed = parse(text)
    topo = next(t for t in load_topologies()
                if t.name == "three_stage_opamp_rnmc_buffered_fully_differential")
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=50,
                      gbw_min_hz=1e6, phase_margin_min_deg=55,
                      slew_rate_min_vps=2e5, power_max_w=2.5e-3,
                      output_swing_max_v=2.0, output_swing_min_v=1.1)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    assert result.solver_status == "GMID" and result.bias_feasible
    if cc2_resistor:   # recognised as a nulling resistor and sized as one
        assert {"r1_comp2_p", "r1_comp2_n"} <= set(result.resistors)
    else:              # gm2 delivered by a second stage wider than one device
        assert result.transistors["mp1_second_stage_p"].fingers > 1
    assert result.metrics["phase_margin_deg"] > 45
    ok, reason = check_bias_soundness(text, result, tech, spec)
    assert ok, reason


@ngspice
@pytest.mark.parametrize("tech_name, spec", [
    ("gf180mcu", SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                            second_stage_current_ratio=2.5, gain_min_db=60,
                            gbw_min_hz=2e6, phase_margin_min_deg=60)),
    pytest.param("sky130", SizingSpec(vdd=1.8, vss=0.0, ibias=20e-6, cl=2e-12,
                                      second_stage_current_ratio=2.5,
                                      gain_min_db=50, gbw_min_hz=2e6,
                                      phase_margin_min_deg=60),
                 marks=pytest.mark.slow),
])
def test_fd_cmrr_psrr_from_mismatch_draws(tech_name, spec):
    """On a PDK with mismatch models, FD CMRR/PSRR come from seeded mismatch
    draws (worst case): finite, far below the matched deck's 260-315 dB
    rounding floor, and identical run to run."""
    text, parsed, fbr, topo = _fd_circuit({
        "input_pair": "differential_pair_pmos",
        "load": "current_source_load_nmos",
        "cmfb": "resistive_sense_cmfb_nmos_mirror_inverting"})
    tech = load_tech(tech_name)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    sim = simulate_metrics(text, result, tech, spec)

    assert sim["gain_db"] is not None and sim["gain_db"] > 0
    for key in ("cmrr_db", "psrr_db"):
        assert sim[key] is not None and 10.0 < sim[key] < 150.0, (key, sim)
    again = simulate_metrics(text, result, tech, spec)
    assert (again["cmrr_db"], again["psrr_db"]) == (sim["cmrr_db"],
                                                    sim["psrr_db"])


def test_fd_servo_fb_clamps_its_correction():
    """The offset servo's correction is limited per input, so it cannot push
    the inputs out of range into a latched operating point."""
    fb = rejection._fd_servo_fb(1.65, -1)
    lim = rejection._SERVO_CLAMP_V
    assert f"max(min(-1*v(lp)/2,{lim}),-{lim})" in fb
    assert "Vdi di 0 dc 0 ac 1" in fb and "Vci ci 0 dc 0\n" in fb


def test_fd_draw_settled_needs_a_live_output_common_mode():
    """A draw counts only when the servo nulled the difference *and* the
    outputs sit mid-supply.  Both outputs collapsed to ground (the all-off
    state some sky130 mismatch draws settle in, with ~1e-4 of the healthy
    gain) also null the difference, and must not count."""
    vdd = 1.8
    healthy = {"vchk": -6e-3, "vocm": 0.87}
    railed = {"vchk": 1.58, "vocm": 0.79}
    all_off = {"vchk": 1e-5, "vocm": 6e-4}
    assert rejection._draw_settled(healthy, vdd)
    assert not rejection._draw_settled(railed, vdd)
    assert not rejection._draw_settled(all_off, vdd)
    assert not rejection._draw_settled(None, vdd)


# --- phase-margin plausibility guard ----------------------------------------

def test_pm_plausible_range():
    """PM is physical only in (0°, 180°]; None (no crossing) is not evidence."""
    assert ac._pm_plausible(None)
    assert ac._pm_plausible(60.0)
    assert ac._pm_plausible(180.0)
    assert not ac._pm_plausible(0.0)
    assert not ac._pm_plausible(-10.0)
    assert not ac._pm_plausible(285.0)


def test_the_phase_baseline_is_the_nearest_multiple_of_180_degrees():
    """Issue #544: near 200 dB of gain the dominant pole is at the sweep's
    first frequency, so the first point already lags DC by 45°.  Measured
    from that point, a 60° margin would read as 105°."""
    lagging = np.array([-45.0, -89.0, -90.0, -120.0])
    assert ac._phase_from_dc(lagging).tolist() == lagging.tolist()
    inverting = 180.0 + lagging
    assert ac._phase_from_dc(inverting).tolist() == lagging.tolist()
    assert ac._phase_from_dc(lagging - 180.0).tolist() == lagging.tolist()
    # A sweep that starts well below the pole is left as it was.
    assert ac._phase_from_dc(np.array([179.6, 100.0]))[1] == pytest.approx(-80.0)


# Miller compensation wrapped around differential_ota_second_stage (two
# cascaded common-source stages -- a non-inverting composite): the variant
# is parked as unsupported AND the compensation parity filter makes the
# combination unconstructable (issue #114), so this specimen is frozen in
# its external-netlist form. The measurement-layer plausibility guard it
# regression-tests remains the defense for netlists the synthesizer can no
# longer produce.
_RHP_SPECIMEN_NETLIST = """\
.subckt dut ibias in1 in2 out vdd! gnd!
m1_input_pair net_diff1 in1 net_tail net_tail pmos
m2_input_pair net_mid in2 net_tail net_tail pmos
r1_load net_diff1 gnd! 1k
r2_load net_mid gnd! 1k
r1_tail_current vdd! net_tail 1k
mnref_bias_gen ibias ibias gnd! gnd! nmos
mn5_bias_gen net_bias5 ibias gnd! gnd! nmos
mp5_bias_gen net_bias5 net_bias5 vdd! vdd! pmos
c1_compensation net_mid out 1p
mp1_second_stage second_stage_d1 net_bias5 vdd! vdd! pmos
mp2_second_stage out net_bias5 vdd! vdd! pmos
mn1_second_stage second_stage_d1 net_mid gnd! gnd! nmos
mn2_second_stage out second_stage_d1 gnd! gnd! nmos
.ends"""


def _resistor_tail_two_stage_se(second_stage):
    """Size a gf180 resistor-load/resistor-tail two-stage; return sim inputs.

    With ``second_stage="differential_ota_second_stage"`` only the corrupted
    AC polarity settles in the rig (PM extracts at ~266°) — the regression
    case for the plausibility guard; it comes from the frozen
    ``_RHP_SPECIMEN_NETLIST`` (unconstructable since issue #114).
    ``"common_source_nmos"`` is its honest, still-synthesizable twin.
    """
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_single_ended")
    if second_stage == "differential_ota_second_stage":
        text = _RHP_SPECIMEN_NETLIST
    else:
        mods = load_modules()
        want = {"input_pair": "differential_pair_pmos", "load": "resistor_load_gnd",
                "tail_current": "resistor_tail_vdd",
                "compensation": "miller_cap", "second_stage": second_stage}
        circ = next(c for c in enumerate_circuits(topo, mods)
                    if all(c.variant_map.get(k) and c.variant_map[k].name == v
                           for k, v in want.items()))
        text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      second_stage_current_ratio=2.5, gain_min_db=40)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    return text, result, tech, spec


@ngspice
def test_implausible_pm_extraction_is_discarded():
    """A PM above 180° (phase lead on falling gain — the right-half-plane
    pole of Miller compensation around the non-inverting two-CS second stage)
    must not be reported as a measurement: gain/GBW/PM come back None with a
    note naming the unsound response."""
    text, result, tech, spec = _resistor_tail_two_stage_se(
        "differential_ota_second_stage")
    sim = simulate_metrics(text, result, tech, spec)
    assert sim["gain_db"] is None
    assert sim["gbw_hz"] is None
    assert sim["phase_margin_deg"] is None
    assert any("right-half-plane" in n or "implausible" in n
               for n in sim.get("notes", []))


@ngspice
def test_honest_twin_measurement_unaffected():
    """The common-source twin of the regression circuit measures normally:
    positive gain and a physical phase margin."""
    text, result, tech, spec = _resistor_tail_two_stage_se("common_source_nmos")
    sim = simulate_metrics(text, result, tech, spec)
    assert sim["gain_db"] is not None and sim["gain_db"] > 0
    pm = sim["phase_margin_deg"]
    assert pm is not None and 0 < pm <= 180


# Three ideal gain stages with coincident poles (each 1 MΩ || 10 pF, the last
# pole set by the bench's own 10 pF load) and ~126 dB of differential gain:
# three poles well below the crossing, so it is unstable by construction.
_FD_UNSTABLE_BEHAVIOURAL = """\
.subckt dut ibias vcm_ref in1 in2 outp outn vdd! gnd!
rib ibias gnd! 1k
g1 x1 gnd! in1 in2 1e-4
r1 x1 gnd! 1meg
c1 x1 gnd! 10p
g2 x2 gnd! x1 gnd! 1e-4
r2 x2 gnd! 1meg
c2 x2 gnd! 10p
g3p outp vcm_ref x2 gnd! 1e-4
r3p outp vcm_ref 1meg
g3n outn vcm_ref x2 gnd! -1e-4
r3n outn vcm_ref 1meg
.ends"""


@ngspice
def test_fd_instability_reported_not_discarded():
    """Issue #236: the FD bench has no feedback loop for a wrong input
    polarity to corrupt, so a PM ≤ 0° there is a real instability.  It is
    reported as measured (gain, GBW and the negative PM) with a note, not
    discarded as an "extraction artifact" — the SE guard is unchanged (see
    test_implausible_pm_extraction_is_discarded)."""
    from circuitgenome.sizer.models import SizingResult
    result = SizingResult(transistors={}, resistors={}, capacitors={},
                          metrics={}, margins={},
                          solver_status="behavioural")
    spec = SizingSpec(vdd=1.8, vss=0.0, ibias=10e-6, cl=10e-12)
    sim = simulate_metrics(_FD_UNSTABLE_BEHAVIOURAL, result,
                           load_tech("generic"), spec)
    assert sim["gain_db"] is not None and sim["gain_db"] > 100
    assert sim["gbw_hz"] is not None
    assert sim["phase_margin_deg"] is not None and sim["phase_margin_deg"] < 0
    notes = sim.get("notes", [])
    assert any("unstable" in n for n in notes)
    assert not any("artifact" in n for n in notes)


# --- CMRR / PSRR / output swing / two-edge slew -----------------------------

@ngspice
def test_new_metrics_measured_on_generic_two_stage():
    """The generic 5 V two-stage measures all four new metrics with physically
    plausible values: CMRR/PSRR well above the gain floor, output swing inside
    the rails straddling mid-supply, slew rate near the analytical ibias/Cc."""
    text, result, tech, spec = _active_load_two_stage_se("generic", 5.0, 80, 3.5e6)
    sim = simulate_metrics(text, result, tech, spec)

    assert sim["cmrr_db"] is not None and 20.0 < sim["cmrr_db"] < 200.0
    assert sim["psrr_db"] is not None and 20.0 < sim["psrr_db"] < 200.0

    hi, lo = sim["output_swing_max_v"], sim["output_swing_min_v"]
    assert hi is not None and lo is not None
    assert 0.0 <= lo < 2.5 < hi <= 5.0

    # min(rising, falling) slew: positive and within an order of magnitude of
    # the analytical internal limit ibias/Cc.
    sr = sim["slew_rate_vps"]
    assert sr is not None and sr > 0
    (cc_f,) = result.capacitors.values()
    sr_analytic = spec.ibias / cc_f
    assert 0.1 * sr_analytic < sr < 10.0 * sr_analytic


@ngspice
@pytest.mark.parametrize("tech,vdd", [("ptm45", 1.0), ("gf180mcu", 3.3)])
def test_slew_swing_measured_on_real_device_techs(tech, vdd):
    """Issue #63 acceptance: on the active-load SE anchor, slew rate and output
    swing return numbers (not n/a) that are physically plausible on the *real
    device* techs, not just the square-law generic tech. Values are device- and
    corner-dependent, so the bounds are loose (sign, straddles mid-supply,
    within an order of magnitude of the analytical ibias/Cc)."""
    text, result, tech_p, spec = _active_load_two_stage_se(tech, vdd, 50, 5e5)
    sim = simulate_metrics(text, result, tech_p, spec)
    if sim["slew_rate_vps"] is None:
        pytest.skip(f"{tech} did not converge in this environment")

    hi, lo = sim["output_swing_max_v"], sim["output_swing_min_v"]
    assert hi is not None and lo is not None
    assert 0.0 <= lo < vdd / 2.0 < hi <= vdd

    sr = sim["slew_rate_vps"]
    assert sr is not None and sr > 0
    (cc_f,) = result.capacitors.values()
    sr_analytic = spec.ibias / cc_f
    assert 0.1 * sr_analytic < sr < 10.0 * sr_analytic


# --- follower output-stage swing (PR #239 follow-up) ------------------------

@ngspice
@pytest.mark.parametrize("template", ["two_stage_opamp_buffered_single_ended",
                                      "two_stage_opamp_buffered_fully_differential"])
@pytest.mark.parametrize("follower", ["common_drain_pmos", "common_drain_nmos"])
def test_follower_swing_model_tracks_spice(template, follower):
    """A source-follower output stage shifts one swing edge a whole |Vgs|
    away from its rail — the model used to ignore it (predicting ~0.1 V from
    each rail where gf180 SPICE measures ~0.85 V / ~1.0 V).  The level-shifted
    edge must now land within the follower gate's tolerance of the bench, and
    the gf180 0.3–3.0 V swing spec must be flagged by the sizer before SPICE."""
    from circuitgenome.sizer.opamp.physics.extract.swing import _FOLLOWER_SWING_TOL_V
    topo = next(t for t in load_topologies() if t.name == template)
    circ = next(c for c in enumerate_circuits(topo, load_modules())
                if any(v is not None and v.name == follower
                       for k, v in c.variant_map.items() if k.startswith("output_stage")))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      second_stage_current_ratio=2.5, gain_min_db=60,
                      gbw_min_hz=2e6, phase_margin_min_deg=60,
                      slew_rate_min_vps=3e5, power_max_w=2e-3,
                      output_swing_max_v=3.0, output_swing_min_v=0.3)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    assert not result.bias_feasible
    assert any("source-follower" in w for w in result.warnings)

    name, ports, body = netlist.parse_subckt(text)
    body_dut = netlist.dut(tech, name, netlist.inject_sizes(body, result))
    hi, lo = swing._measure_swing(rig.Bench(
        name, ports, body_dut, rig._Topo(ports), spec.vdd, spec.ibias, spec.cl,
        spec.vdd / 2))
    if hi is None or lo is None:
        pytest.skip("swing bench did not complete in this environment")
    if follower == "common_drain_pmos":      # low edge lifted by |Vgs|
        model, spice = result.metrics["output_swing_min_v"], lo
        assert spice > 0.6
    else:                                    # high edge dropped by Vgs (+ body)
        model, spice = result.metrics["output_swing_max_v"], hi
        assert spice < spec.vdd - 0.6
    assert model == pytest.approx(spice, abs=_FOLLOWER_SWING_TOL_V)


# --- DDA CMFB sense-range swing (issue #272) ---------------------------------

@ngspice
@pytest.mark.parametrize("load,cmfb", [
    ("folded_cascode_load_pmos_input_differential_output",
     "dda_cmfb_pmos_mirror_inverting"),
    ("current_source_load_nmos", "dda_cmfb_nmos_mirror_inverting"),
])
def test_dda_cmfb_swing_model_tracks_spice(load, cmfb):
    """A DDA CMFB holds the output CM only while its sense pairs stay
    unsaturated, so on gf180 the outputs swing ~1.4-1.9 V where the model
    used to predict ~0.2-3.1 V.  The ``Vocm ± √2·Vdsat`` edges must land
    within the gate's tolerance of the bench, and the 0.3-3.0 V spec must be
    flagged by the sizer before SPICE."""
    from circuitgenome.sizer.opamp.physics.extract.swing import _CMFB_SENSE_SWING_TOL_V
    text, parsed, fbr, topo = _fd_circuit({
        "input_pair": "differential_pair_pmos", "load": load,
        "tail_current": "current_mirror_tail_pmos", "cmfb": cmfb})
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      second_stage_current_ratio=2.5, gain_min_db=50,
                      gbw_min_hz=1e6, phase_margin_min_deg=55,
                      slew_rate_min_vps=2e5, power_max_w=2.5e-3,
                      output_swing_max_v=3.0, output_swing_min_v=0.3)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    assert not result.bias_feasible
    assert "difference-difference CMFB" in result.warnings[0]

    name, ports, body = netlist.parse_subckt(text)
    body_dut = netlist.dut(tech, name, netlist.inject_sizes(body, result))
    hi, lo = swing._measure_swing(rig.Bench(
        name, ports, body_dut, rig._Topo(ports), spec.vdd, spec.ibias, spec.cl,
        spec.vdd / 2))
    if hi is None or lo is None:
        pytest.skip("swing bench did not complete in this environment")
    assert hi < 2.2 and lo > 1.1                  # far short of either rail
    assert result.metrics["output_swing_max_v"] == pytest.approx(
        hi, abs=_CMFB_SENSE_SWING_TOL_V)
    assert result.metrics["output_swing_min_v"] == pytest.approx(
        lo, abs=_CMFB_SENSE_SWING_TOL_V)


# --- load capacitance (issue #222) ------------------------------------------

def _active_load_one_stage(tech_name, vdd):
    """Size an active-load one-stage OTA; return (netlist, result, tech, spec)."""
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    want = {"input_pair": "differential_pair_pmos", "load": "active_load_nmos",
            "tail_current": "current_mirror_tail_pmos"}
    circ = next(c for c in enumerate_circuits(topo, mods)
                if all(c.variant_map.get(k).name == v for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech(tech_name)
    spec = SizingSpec(vdd=vdd, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=40,
                      gbw_min_hz=1e5, phase_margin_min_deg=45)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    return text, result, tech, spec


@ngspice
@pytest.mark.parametrize("input_pair,load", [
    ("differential_pair_pmos", "telescopic_cascode_load_wideswing_pmos"),
    ("differential_pair_nmos", "telescopic_cascode_load_wideswing_nmos"),
])
def test_wideswing_one_stage_gbw_and_pm_track_spice(input_pair, load):
    """Issue #241: a wide-swing mirror closes its diode through a cascode.

    Missed, the sizer took it for a non-mirror load: it reported no phase
    margin and sized the input pair for twice the gm it needed, so the SPICE
    GBW came out ~1.9x the analytical one.  Recognised, both track ngspice.
    """
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    circ = next(c for c in enumerate_circuits(topo, mods)
                if c.variant_map["load"].name == load
                and c.variant_map["input_pair"].name == input_pair)
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=2e-12, gain_min_db=40)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    sim = simulate_metrics(text, result, tech, spec)

    assert sim["gbw_hz"] is not None
    assert 0.75 < sim["gbw_hz"] / result.metrics["gbw_hz"] < 1.33
    assert sim["phase_margin_deg"] is not None
    assert result.metrics["phase_margin_deg"] == pytest.approx(
        sim["phase_margin_deg"], abs=5.0)


@ngspice
@pytest.mark.parametrize("input_pair,load", [
    ("differential_pair_pmos", "telescopic_cascode_load_pmos"),
    ("differential_pair_pmos", "telescopic_cascode_load_wideswing_pmos"),
    ("differential_pair_nmos", "telescopic_cascode_load_wideswing_nmos"),
    ("differential_pair_nmos", "folded_cascode_load_nmos_input_single_output"),
    ("differential_pair_pmos", "folded_cascode_load_pmos_input_single_output"),
])
def test_cascode_load_gain_tracks_spice(input_pair, load):
    """Issue #273: a cascode load's gain read every device at Vds = Vdd/2.

    The device under the cascode sits ~0.1 V above its saturation knee, with
    4-10x that gds, so the analytical gain ran 7-17 dB above ngspice here
    (8-20 dB on the prediction-error page).  Read at each device's own Vds
    and Vsb it lands a few dB above -- never more than the designer gate's
    3 dB below, which would drop designs SPICE passes.
    """
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    circ = next(c for c in enumerate_circuits(topo, mods)
                if c.variant_map["load"].name == load
                and c.variant_map["input_pair"].name == input_pair)
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=2e-12, gain_min_db=40)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    sim = simulate_metrics(text, result, tech, spec)

    assert sim["gain_db"] is not None
    assert -3.0 <= result.metrics["gain_db"] - sim["gain_db"] <= 6.0


@ngspice
def test_measured_ac_responds_to_load_capacitance():
    """Issue #222: the benches load the DUT with ``spec.cl``.  The sizing is
    held fixed and only the bench's CL changes, so any response comes from the
    rig — before the fix every number here was identical across CL.

    A load-compensated single stage's GBW is ``gm1/(2π·CL)``: 10x the load
    cuts it ~10x.  A Miller two-stage's GBW is set by Cc, but its phase margin
    falls as CL pulls the output pole ``gm2/CL`` in."""
    text, result, tech, spec = _active_load_one_stage("gf180mcu", 3.3)
    light, heavy = (simulate_metrics(text, result, tech, replace(spec, cl=cl))
                    for cl in (1e-12, 10e-12))
    assert light["gbw_hz"] is not None and heavy["gbw_hz"] is not None
    assert 5.0 < light["gbw_hz"] / heavy["gbw_hz"] < 15.0

    text, result, tech, spec = _active_load_two_stage_se(
        "gf180mcu", 3.3, 60, 5e5)
    light, heavy = (simulate_metrics(text, result, tech, replace(spec, cl=cl))
                    for cl in (1e-12, 50e-12))
    assert light["phase_margin_deg"] is not None
    assert heavy["phase_margin_deg"] is not None
    assert heavy["phase_margin_deg"] < light["phase_margin_deg"] - 10.0


@ngspice
def test_cmrr_psrr_none_without_clean_gain(monkeypatch):
    """CMRR/PSRR are ratios against the differential gain: a circuit whose AC
    measurement is not a clean positive gain must report them as None (a
    non-amplifying circuit once measured 'CMRR 242 dB' from numerical noise)."""
    sim = _simulate_without_gain(monkeypatch)

    assert sim["gain_db"] is not None and sim["gain_db"] <= 0
    assert sim["cmrr_db"] is None
    assert sim["psrr_db"] is None


@ngspice
def test_fd_large_signal_metrics_measured_ptm45():
    """Swing and slew are measured on a fully-differential circuit too
    (issue #208 — they used to stay None and left FD designs "unverified"),
    here at ptm45's 1 V supply: both outputs reach well past mid-rail in
    each direction, and the slew is a real, positive rate."""
    mods = load_modules()
    topo = next(t for t in load_topologies()
                if t.name == "two_stage_opamp_fully_differential")
    # mixed bias-rail flavors (rail 1/4 gnd, rail 5/7 vdd): the bias generator
    # is constructed per combination to match
    # (circuitgenome/synthesizer/bias_construction.py)
    want = {"input_pair": "differential_pair_pmos",
            "load": "folded_cascode_load_pmos_input_differential_output",
            "tail_current": "current_mirror_tail_pmos",
            "comp_p": "miller_cap", "comp_n": "miller_cap",
            "second_stage_p": "common_source_nmos", "second_stage_n": "common_source_nmos",
            # Two-stage FD gets the inverting CMFB orientation (issue #165).
            "cmfb": "resistive_sense_cmfb_pmos_mirror_inverting"}
    circ = next(c for c in enumerate_circuits(topo, mods)
                if all(c.variant_map.get(k) and c.variant_map[k].name == v
                       for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    fbr = assign_slots(recognize(parsed), topo)
    tech = load_tech("ptm45")
    spec = SizingSpec(vdd=1.0, vss=0.0, ibias=15e-6, cl=2e-12,
                      second_stage_current_ratio=2.5, gain_min_db=50,
                      gbw_min_hz=2e6, phase_margin_min_deg=60, slew_rate_min_vps=1e6)
    result = size_circuit(parsed, recognize(parsed), fbr, topo, tech, spec)
    sim = simulate_metrics(text, result, tech, spec)

    assert sim["slew_rate_vps"] is not None and sim["slew_rate_vps"] > 0
    hi, lo = sim["output_swing_max_v"], sim["output_swing_min_v"]
    assert hi is not None and lo is not None
    assert 0.0 <= lo < 0.3 * spec.vdd < 0.7 * spec.vdd < hi <= spec.vdd


_TINY_DECK = """* rc
v1 in 0 pulse(0 1 0 1n 1n 1u 2u)
r1 in out 1k
c1 out 0 1n
.control
tran {step} {stop}
wrdata __OUT__ v(out)
.endc
.end
"""


@ngspice
def test_ngspice_runs_single_threaded():
    """The bench runs ngspice with ``num_threads=1``: the system spinit may ask
    for one OpenMP thread per core, and parallel benches then oversubscribe
    the machine until healthy simulations time out."""
    a = ngspice_runner.run(_TINY_DECK.format(step="10n", stop="4u"))
    assert a is not None and a.shape[0] > 10
    out = ngspice_runner.run_capture("* echo\n.control\necho threads=$num_threads\n.endc\n.end\n")
    assert "threads=1" in out


@ngspice
def test_ngspice_cpu_limit_stops_a_runaway_simulation(monkeypatch):
    """A simulation is stopped by CPU time, not wall-clock time, so a busy
    machine cannot turn a healthy run into a missing measurement."""
    import time
    monkeypatch.setattr(ngspice_runner, "_CPU_LIMIT_S", 1)
    t0 = time.monotonic()
    a = ngspice_runner.run(_TINY_DECK.format(step="1f", stop="1"))
    assert a is None
    assert time.monotonic() - t0 < 30


def test_slew_bench_rejects_an_output_that_does_not_follow_the_pulse():
    """A wrong-polarity unity buffer latches to a rail; its collapse is not a
    slew rate, so that polarity must be rejected (the bench then tries the
    other one) rather than reported as a fast edge."""
    import numpy as np
    step = 1.5
    ramp_up = np.linspace(2.5, 4.0, 50)
    ramp_down = np.linspace(4.0, 2.5, 50)
    latched = np.linspace(2.5, 0.0, 50)
    assert slew._follows_pulse(ramp_up, ramp_down, step)
    assert not slew._follows_pulse(latched, np.zeros(50), step)
    # Rising, but stuck high instead of returning on the falling half.
    assert not slew._follows_pulse(ramp_up, np.full(50, 4.0), step)


def test_edge_slew_ignores_overshoot_past_the_final_level():
    """An edge that ramps at 5 V/µs, then rings through its final level much
    faster, slews at the ramp's rate: ringing past the target is not slew."""
    import numpy as np
    t = np.arange(0, 400) * 1e-9
    ramp = np.clip(1.0 + 5e6 * t, None, 2.0)          # 1 V → 2 V at 5 V/µs
    ring = np.where(t > 200e-9, 0.6 * np.sin((t - 200e-9) * 2e8)
                    * np.exp(-(t - 200e-9) / 60e-9), 0.0)
    vo = ramp + ring
    vo[-1] = 2.0
    assert slew._edge_slew(t, vo, 3.3) == pytest.approx(5e6, rel=0.05)


def _piecewise_edge(points, dt=1e-9):
    """Sampled edge through ``[(t, v), ...]`` breakpoints, linear between."""
    import numpy as np
    t = np.arange(0.0, points[-1][0] + dt / 2, dt)
    return t, np.interp(t, [p[0] for p in points], [p[1] for p in points])


def test_edge_slew_ignores_a_jump_in_the_first_tenth_of_the_swing():
    """The step couples straight through the Miller caps into the output: a
    near-instant jump at the start of the edge is feed-through, not slew."""
    # 0.15 V jump in 1 ns, then 5 V/µs up to the 1 V final level.
    t, vo = _piecewise_edge([(0, 1.0), (1e-9, 1.15), (171e-9, 2.0), (300e-9, 2.0)])
    assert slew._edge_slew(t, vo, 3.3) == pytest.approx(5e6, rel=0.05)


def test_edge_slew_ignores_the_pull_in_above_ninety_percent():
    """Near the target the input stage leaves saturation and the loop pulls the
    output in -- often faster than the current-limited ramp before it."""
    # 5 V/µs to 90 % of the swing, then 20 V/µs for the rest.
    t, vo = _piecewise_edge([(0, 1.0), (180e-9, 1.9), (185e-9, 2.0), (300e-9, 2.0)])
    assert slew._edge_slew(t, vo, 3.3) == pytest.approx(5e6, rel=0.05)


@ngspice
def test_se_slew_is_not_limited_by_the_input_common_mode():
    """The unity-gain slew step drags the input common mode with it.  Stepping
    from Vcm up to Vcm + 0.3·Vdd pushed an NMOS pair under a wide-swing
    telescopic cascode out of saturation, and its rising edge crawled at
    ~0.5 V/µs (-87 %); a step centred on Vcm keeps the pair in its
    common-mode range, so the edge slews at the tail current's I/CL."""
    topo = next(t for t in load_topologies() if t.name == "one_stage_opamp")
    want = {"input_pair": "differential_pair_nmos",
            "load": "telescopic_cascode_load_wideswing_nmos",
            "tail_current": "current_mirror_tail_nmos"}
    circ = next(c for c in enumerate_circuits(topo, load_modules())
                if all(c.variant_map.get(k) and c.variant_map[k].name == v
                       for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    sr = recognize(parsed)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      gain_min_db=50, gbw_min_hz=1e6, phase_margin_min_deg=55,
                      slew_rate_min_vps=2e5)
    result = size_circuit(parsed, sr, assign_slots(sr, topo), topo, tech, spec)
    measured = simulate_metrics(text, result, tech, spec)["slew_rate_vps"]
    assert measured == pytest.approx(result.metrics["slew_rate_vps"], rel=0.15)


def test_slew_bench_flags_a_pulse_half_that_ends_oscillating():
    """A pulse half whose output still swings back and forth at its end has no
    final level to read an edge against: a large step can kick a loop that is
    stable at small signal into a sustained oscillation.  An edge still
    creeping one way (a slow design whose window ends early) is not one."""
    import numpy as np
    step = 1.0
    t = np.linspace(0.0, 1.0, 1000)
    settled = 1.0 + step * (1.0 - np.exp(-t / 0.05))
    ringing = settled + 0.4 * np.sin(2 * np.pi * 40 * t)
    creeping = 1.0 + step * (1.0 - np.exp(-t / 0.5))
    assert not slew._oscillates(settled, step)
    assert slew._oscillates(ringing, step)
    assert not slew._oscillates(creeping, step)


def _nmc_se_slew(variants: dict) -> tuple[float, float | None]:
    """(predicted, measured) slew rate of one GF180 single-ended nested-Miller
    design, sized against the prediction-error page's spec."""
    topo = next(t for t in load_topologies()
                if t.name == "three_stage_opamp_nmc_single_ended")
    circ = next(c for c in enumerate_circuits(topo, load_modules())
                if all(c.variant_map.get(k) and c.variant_map[k].name == v
                       for k, v in variants.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    sr = recognize(parsed)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      gain_min_db=50, gbw_min_hz=1e6, phase_margin_min_deg=55,
                      slew_rate_min_vps=2e5)
    result = size_circuit(parsed, sr, assign_slots(sr, topo), topo, tech, spec)
    measured = simulate_metrics(text, result, tech, spec)["slew_rate_vps"]
    return result.metrics["slew_rate_vps"], measured


@ngspice
def test_slew_bench_resolves_a_fast_three_stage_edge():
    """The pulse is sized for the spec's 0.2 V/µs floor (a ~15 µs window, read
    at 15 ns steps), but this design slews ~14 V/µs: its 1 V edge took only a
    handful of samples, and the readout's 20 %-of-swing secant read 20 V/µs
    off them where a finely stepped transient reads 15.9 V/µs."""
    predicted, measured = _nmc_se_slew({
        "input_pair": "differential_pair_pmos_degenerated",
        "load": "active_load_nmos", "tail_current": "current_mirror_tail_pmos",
        "second_stage": "noninverting_stage_nmos",
        "third_stage": "common_source_nmos",
        "comp1": "indirect_compensation", "comp2": "miller_cap"})
    assert measured == pytest.approx(predicted, rel=0.2)


@ngspice
def test_slew_bench_rejects_an_output_that_oscillates_after_the_step():
    """This design settles after a small step at either step level, but the
    large falling step kicks it into a sustained ~0.7 V oscillation.  An edge
    read against wherever the oscillation happens to be at the end of the pulse
    is no slew rate (it read +66 %), so the bench reports none."""
    _, measured = _nmc_se_slew({
        "input_pair": "differential_pair_pmos",
        "load": "folded_cascode_load_pmos_input_single_output",
        "tail_current": "cascode_current_mirror_tail_pmos",
        "second_stage": "noninverting_stage_nmos",
        "third_stage": "common_source_pmos",
        "comp1": "miller_cap_with_nulling_resistor", "comp2": "miller_cap"})
    assert measured is None


@pytest.mark.spice
@pytest.mark.skipif(not ngspice_available(), reason="ngspice not on PATH")
def test_wide_current_source_carries_its_planned_current_in_spice():
    """A third-stage current source sized past one GF180 device (100 µm) runs
    as parallel fingers and carries the planned current: clamped to a single
    100 µm device it ran at half (~50 of 100 µA)."""
    topo = next(t for t in load_topologies()
                if t.name == "three_stage_opamp_nmc_single_ended")
    want = {"input_pair": "differential_pair_pmos", "load": "active_load_nmos",
            "tail_current": "current_mirror_tail_pmos",
            "second_stage": "noninverting_stage_nmos",
            "third_stage": "common_source_nmos",
            "comp1": "miller_cap", "comp2": "miller_cap"}
    circ = next(c for c in enumerate_circuits(topo, load_modules())
                if all(c.variant_map.get(k) and c.variant_map[k].name == v
                       for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    sr = recognize(parsed)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      gain_min_db=50, gbw_min_hz=1e6, phase_margin_min_deg=55,
                      slew_rate_min_vps=2e5)
    result = size_circuit(parsed, sr, assign_slots(sr, topo), topo, tech, spec)
    wide = {ref: s for ref, s in result.transistors.items() if s.fingers > 1}
    assert wide, "fixture no longer needs a device wider than one PDK device"
    op = read_op_operating_point(text, result, tech, spec)
    for ref, s in wide.items():
        assert abs(op[ref]["id"]) == pytest.approx(s.ids_a, rel=0.1)


# --- single-ended CMRR / PSRR+ (issue #290) ----------------------------------

@ngspice
@pytest.mark.parametrize("template,want", [
    # 5T OTA, NMOS mirror: the pair's drain imbalance, not the tail, sets CMRR
    # (61 dB measured, 51 dB by the closed form); PSRR+ 88 dB (was 52 dB).
    ("one_stage_opamp", {"input_pair": "differential_pair_pmos",
                         "load": "active_load_nmos",
                         "tail_current": "current_mirror_tail_pmos"}),
    # 5T OTA, PMOS mirror: VDD reaches the output, PSRR+ 44 dB (was 57 dB).
    ("one_stage_opamp", {"input_pair": "differential_pair_nmos",
                         "load": "active_load_pmos",
                         "tail_current": "current_mirror_tail_nmos"}),
    # A resistor tail under a mirror load: CMRR 54 dB (was −1 dB).
    ("two_stage_opamp_single_ended", {"input_pair": "differential_pair_pmos",
                                      "load": "active_load_nmos",
                                      "tail_current": "resistor_tail_vdd",
                                      "compensation": "miller_cap"}),
    # A resistor load: CMRR is the tail's, gm·R_tail; PSRR+ 45 dB (was 56 dB).
    ("two_stage_opamp_single_ended", {"input_pair": "differential_pair_nmos",
                                      "load": "resistor_load_vdd",
                                      "tail_current": "current_mirror_tail_nmos",
                                      "compensation": "miller_cap"}),
])
def test_se_cmrr_psrr_model_tracks_spice(template, want):
    """Issue #290: single-ended CMRR and PSRR+ come from a DC nodal solve of
    the whole sized circuit, which follows each topology's actual common-mode
    and supply paths.  The closed forms gm1/(2·gd_tail) and gm2/gd_load missed
    these benches by 10-55 dB; the solve lands within a few dB."""
    topo = next(t for t in load_topologies() if t.name == template)
    circ = next(c for c in enumerate_circuits(topo, load_modules())
                if all(c.variant_map.get(k) and c.variant_map[k].name == v
                       for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    sr = recognize(parsed)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
                      gain_min_db=50, gbw_min_hz=1e6, phase_margin_min_deg=55,
                      slew_rate_min_vps=2e5)
    result = size_circuit(parsed, sr, assign_slots(sr, topo), topo, tech, spec)

    name, ports, body = netlist.parse_subckt(text)
    body_dut = netlist.dut(tech, name, netlist.inject_sizes(body, result))
    bench = rig.Bench(name, ports, body_dut, rig._Topo(ports), spec.vdd, spec.ibias,
                      spec.cl, spec.vdd / 2)
    gain, *_, polarity = ac._measure_ac(bench)
    cmrr = rejection._measure_cmrr(bench, polarity=polarity, adm_db=gain)
    psrr = rejection._measure_psrr(bench, polarity=polarity, adm_db=gain)
    assert cmrr is not None and psrr is not None
    assert result.metrics["cmrr_db"] == pytest.approx(cmrr, abs=4.0)
    assert result.metrics["psrr_db"] == pytest.approx(psrr, abs=4.0)


# --- the cascoded common-source stage (issue #544) ---------------------------

def _sized_op_amp(template: str, want: dict[str, str]):
    """Size a GF180 op-amp of one template with the given variants.

    :param template: the op-amp template's name.
    :param want: slot name -> variant name.
    :returns: ``(flat netlist, sizing, tech, spec)``.
    """
    topo = next(t for t in load_topologies() if t.name == template)
    circ = next(c for c in enumerate_circuits(topo, load_modules())
                if all(c.variant_map[k].name == v for k, v in want.items()))
    text = to_flat_spice(circ, name="dut")
    parsed = parse(text)
    sr = recognize(parsed)
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=50,
                      gbw_min_hz=1e6, phase_margin_min_deg=55)
    return text, size_circuit(parsed, sr, assign_slots(sr, topo), topo, tech, spec), tech, spec


@ngspice
@pytest.mark.parametrize("pair, load, tail, stage, twin", [
    ("differential_pair_pmos", "active_load_nmos", "current_mirror_tail_pmos",
     "cascode_common_source_nmos", "common_source_nmos"),
    ("differential_pair_nmos", "active_load_pmos", "current_mirror_tail_nmos",
     "cascode_common_source_pmos", "common_source_pmos"),
])
def test_a_cascoded_second_stage_adds_gain_and_measures_as_predicted(pair, load, tail,
                                                                     stage, twin):
    """The stage biases with every device saturated, measures 12 dB or more
    above its plain twin, and its gain, GBW and phase margin land where the
    sizer predicts (within 3 dB, 12 % and 6°)."""
    from circuitgenome.sizer.opamp.verify import op, simulate
    want = {"input_pair": pair, "load": load, "tail_current": tail,
            "compensation": "miller_cap_with_nulling_resistor"}
    two_stage = "two_stage_opamp_single_ended"
    text, result, tech, spec = _sized_op_amp(two_stage, {**want, "second_stage": stage})
    assert result.bias_feasible and not result.warnings
    assert op.check_bias_soundness(text, result, tech, spec) == (True, None)
    measured = simulate.simulate_metrics(text, result, tech, spec)
    plain = simulate.simulate_metrics(*_sized_op_amp(two_stage, {**want, "second_stage": twin}))
    assert measured["gain_db"] > plain["gain_db"] + 12.0
    assert measured["gain_db"] == pytest.approx(result.metrics["gain_db"], abs=3.0)
    assert measured["gbw_hz"] == pytest.approx(result.metrics["gbw_hz"], rel=0.12)
    assert measured["phase_margin_deg"] == pytest.approx(
        result.metrics["phase_margin_deg"], abs=6.0)


@ngspice
def test_a_cascoded_stage_behind_a_follower_settles_in_a_unity_buffer():
    """Behind an output follower the Miller loop around the stage is fast;
    with the cascode on the signal device at the shortest length the
    amplifier still steps cleanly, so the slew bench reads it."""
    from circuitgenome.sizer.opamp.verify import simulate
    text, result, tech, spec = _sized_op_amp("two_stage_opamp_buffered_single_ended", {
        "input_pair": "differential_pair_nmos", "load": "active_load_pmos",
        "tail_current": "current_mirror_tail_nmos", "compensation": "miller_cap",
        "second_stage": "cascode_common_source_pmos", "output_stage": "common_drain_nmos"})
    assert result.bias_feasible and result.metrics["phase_margin_deg"] > 45.0
    measured = simulate.simulate_metrics(text, result, tech, spec)
    assert measured["slew_rate_vps"] == pytest.approx(result.metrics["slew_rate_vps"], rel=0.15)
    assert measured["phase_margin_deg"] == pytest.approx(
        result.metrics["phase_margin_deg"], abs=6.0)
