"""Tests for the gm/Id DC operating-point / cascode-aware headroom check."""
import pytest

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.sizer import load_tech, size_circuit, SizingSpec
from circuitgenome.synthesizer.loader import load_modules, load_topologies
from circuitgenome.synthesizer.netlist import to_flat_spice
from circuitgenome.synthesizer.synthesizer import enumerate_circuits

from tests.synthesized import CASCODE_TAIL_TWO_STAGE, two_stage_netlist

_TOPO = "two_stage_opamp_single_ended"


def _spec():
    return SizingSpec(vdd=1.0, vss=0.0, ibias=15e-6, cl=2e-12,
                      second_stage_current_ratio=2.5, gain_min_db=55,
                      gbw_min_hz=1e6, phase_margin_min_deg=60, slew_rate_min_vps=0.65e6,
                      output_swing_max_v=0.8, output_swing_min_v=0.2)


def _size(netlist):
    parsed = parse(netlist)
    topo = next(t for t in load_topologies() if t.name == _TOPO)
    fbr = assign_slots(recognize(parsed), topo)
    return size_circuit(parsed, recognize(parsed), fbr, topo, load_tech("ptm45"), _spec())


def test_cascode_tail_flagged_not_feasible():
    """A cascode tail can't bias at 1.0 V → bias_feasible=False."""
    r = _size(two_stage_netlist(CASCODE_TAIL_TWO_STAGE))
    assert r.solver_status == "GMID"
    assert r.bias_feasible is False
    assert any("cascode tail" in w for w in r.warnings)


def test_a_bias_rejection_leads_with_the_warning_of_the_check_that_failed():
    """A bias rejection is reported by the sizing's first warning.  This
    cascode tail cannot bias at 1.0 V, and the same spec draws the gm-ceiling
    advisory, which turns no sizing away: the tail's warning comes first."""
    r = _size(two_stage_netlist(CASCODE_TAIL_TWO_STAGE))
    assert r.bias_feasible is False
    assert any("weak-inversion ceiling" in w for w in r.warnings)
    assert r.warnings[0].startswith("cascode tail current source cannot bias")


def test_simple_mirror_tail_no_cascode_warning():
    """A simple current-mirror tail is not flagged as a *cascode* collapse.

    (At ptm45 / 1.0 V mid-rail the simple tail is still headroom-tight — the #74
    advisory — but it must not get the cascode-specific warning.)
    """
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == _TOPO)
    want = {"input_pair": "differential_pair_pmos", "load": "active_load_nmos",
            "tail_current": "current_mirror_tail_pmos", "second_stage": "common_source_nmos",
            "compensation": "miller_cap"}
    circ = next(c for c in enumerate_circuits(topo, mods)
                if all(c.variant_map.get(k).name == v for k, v in want.items()))
    r = _size(to_flat_spice(circ))
    assert r.solver_status == "GMID"
    assert not any("cascode tail" in w for w in r.warnings)


def test_spice_model_without_lut_raises_unsupported():
    """A SPICE-model tech with no gm/Id LUT must error, not fall through to the
    square-law sizer. Synthesised from ptm45 by dropping its LUT."""
    from dataclasses import replace
    from circuitgenome.sizer import UnsupportedTechError
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == _TOPO)
    circ = next(enumerate_circuits(topo, mods))
    parsed = parse(to_flat_spice(circ))
    fbr = assign_slots(recognize(parsed), topo)
    tech = replace(load_tech("ptm45"), gmid_lut=None)  # spice_model kept, LUT dropped
    with pytest.raises(UnsupportedTechError):
        size_circuit(parsed, recognize(parsed), fbr, topo, tech, _spec())


def test_square_law_path_bias_feasible_default_true():
    """The square-law (generic) path never runs the DC-op check → bias_feasible=True."""
    mods = load_modules()
    topo = next(t for t in load_topologies() if t.name == _TOPO)
    circ = next(enumerate_circuits(topo, mods))
    parsed = parse(to_flat_spice(circ))
    fbr = assign_slots(recognize(parsed), topo)
    spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
                      second_stage_current_ratio=2.5, gain_min_db=40,
                      gbw_min_hz=2.5e6, phase_margin_min_deg=60, slew_rate_min_vps=3.5e6)
    r = size_circuit(parsed, recognize(parsed), fbr, topo, load_tech("generic"), spec)
    assert r.solver_status in ("OPTIMAL", "FEASIBLE")
    assert r.bias_feasible is True
