"""Tests for the stage chain and the metric algebra over it.

These sit between the single-formula tests in ``test_sizer.py`` and the
end-to-end ``size_circuit`` runs: a chain is a handful of floats, so metric
behaviour can be pinned without synthesizing and recognizing a circuit first.
"""
import math

import pytest

from circuitgenome.sizer import SizingSpec
from circuitgenome.sizer.models import TransistorSizing
from circuitgenome.sizer.devices import device_model
from circuitgenome.sizer.opamp.physics.evaluate import closed_forms
from circuitgenome.sizer.opamp.physics.loop import compensation, open_loop_response as olr
from circuitgenome.sizer.opamp.physics.loop.open_loop_response import SmallSignalStage as S
from circuitgenome.sizer.opamp.physics.structure.circuit_view import CircuitView
from circuitgenome.sizer.opamp.physics.evaluate.metrics import (
    _closed_form_rejection_db,
    evaluate_metrics,
    rejection_db,
)
from circuitgenome.synthesizer.models import Device
from circuitgenome.sizer.opamp.physics.extract.rejection import (
    _se_rejection_db,
    circuit_rejection_db,
    closed_form_conductances,
    reports_nodal_rejection,
)
from circuitgenome.sizer.opamp.physics.extract.first_stage import source_degeneration_r
from circuitgenome.sizer.opamp.physics.extract.stage_chain import Stage, StageChain
from circuitgenome.sizer.opamp.physics.extract.supply import vdd_supply_currents
from circuitgenome.sizer.opamp.physics.extract.swing import (
    _CMFB_SENSE_SWING_TOL_V,
    _FOLLOWER_SWING_TOL_V,
    check_cmfb_sense_swing,
    check_follower_swing,
    cmfb_sense_range,
    output_swing_headroom,
)
from circuitgenome.sizer.opamp.physics.structure.recognition import (
    output_follower,
    tail_drain_net,
    telescopic_cascode_load,
)

INF = float("inf")


def _spec(**kw):
    base = dict(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12)
    base.update(kw)
    return SizingSpec(**base)


def two_stage_loop(stages, cc_f, cl_f, *, r_ohm=(0.0,), **kw):
    """``(GBW, PM)`` of a two-stage Miller open loop; ``r_ohm`` is the resistor
    in series with ``Cc``, one per half."""
    loop = olr.OpenLoopResponse(olr.TWO_STAGE_MILLER, stages, (cc_f,), cl_f,
                                comp_r=tuple((r,) for r in r_ohm), **kw)
    return loop.gbw_hz, loop.phase_margin_deg


def nested_miller_loop(stages, cc1_f, cc2_f, cl_f, **kw):
    """``(GBW, PM)`` of a nested-Miller open loop."""
    loop = olr.OpenLoopResponse(olr.NESTED_MILLER, stages, (cc1_f, cc2_f), cl_f, **kw)
    return loop.gbw_hz, loop.phase_margin_deg


def _chain(*stages, **kw):
    """Each stage is ``(gm, rout)`` or ``(gm, rout, ids)``."""
    return StageChain(stages=tuple(Stage(*s) for s in stages), **kw)


# --------------------------------------------------------------------------- #
# Gain: the per-stage cascade product
# --------------------------------------------------------------------------- #
def test_two_stage_gain_is_the_cascade_product():
    chain = _chain((1e-3, 1e6), (2e-3, 5e5))
    m, _ = evaluate_metrics(chain, _spec())
    assert m["gain_db"] == pytest.approx(closed_forms.open_loop_gain_db([1e-3 * 1e6, 2e-3 * 5e5]))


def test_three_stage_gain_includes_every_stage():
    chain = _chain((1e-3, 1e6), (2e-3, 5e5), (3e-3, 2e5))
    m, _ = evaluate_metrics(chain, _spec())
    expected = closed_forms.open_loop_gain_db([1e-3 * 1e6, 2e-3 * 5e5, 3e-3 * 2e5])
    assert m["gain_db"] == pytest.approx(expected)


def test_k_fs_halves_the_first_stage_only():
    """A single-ended tap without a mirror load delivers gm1·Rout1/2."""
    full = evaluate_metrics(_chain((1e-3, 1e6), (2e-3, 5e5)), _spec())[0]
    half = evaluate_metrics(_chain((1e-3, 1e6), (2e-3, 5e5), k_fs=0.5), _spec())[0]
    # Exactly one factor of two, on the first stage: -6.02 dB overall.
    assert half["gain_db"] == pytest.approx(full["gain_db"] - 20 * math.log10(2.0))


def test_gain_truncates_at_the_first_infinite_rout():
    """A stage with no finite output resistance ends the cascade product."""
    chain = _chain((1e-3, 1e6), (2e-3, INF), (3e-3, 2e5))
    m, _ = evaluate_metrics(chain, _spec())
    assert m["gain_db"] == pytest.approx(closed_forms.open_loop_gain_db([1e-3 * 1e6]))


def test_no_gain_reported_when_the_first_stage_is_open():
    m, _ = evaluate_metrics(_chain((1e-3, INF), (2e-3, 5e5)), _spec())
    assert "gain_db" not in m


def test_gain_counts_the_output_followers_gain():
    """A follower passes gm/(gm + g) of its gate's swing (#544): with a body
    effect of 0.125·gm that is 1.02 dB under the gain stages' product."""
    bare = evaluate_metrics(_chain((1e-3, 1e6), (2e-3, 5e5)), _spec())[0]
    buffered = evaluate_metrics(
        _chain((1e-3, 1e6), (2e-3, 5e5),
               output_buffer=olr.Buffer(0.1, 10e-15, 12.5e-3)), _spec())[0]
    assert buffered["gain_db"] == pytest.approx(
        bare["gain_db"] - 20 * math.log10(1.125))


# --------------------------------------------------------------------------- #
# GBW / PM / slew: what the Miller cap gates
# --------------------------------------------------------------------------- #
def test_gbw_and_slew_need_the_miller_cap():
    bare = evaluate_metrics(_chain((1e-3, 1e6), (2e-3, 5e5)), _spec())[0]
    assert "gbw_hz" not in bare and "slew_rate_vps" not in bare

    comp = evaluate_metrics(_chain((1e-3, 1e6, 10e-6), (2e-3, 5e5, 1e-3),
                                   cc_pf=2.0), _spec())[0]
    assert comp["gbw_hz"] == pytest.approx(
        two_stage_loop((S(1e-3, 1e-6), S(2e-3, 2e-6)), 2e-12, 20e-12)[0])
    assert comp["slew_rate_vps"] == pytest.approx(closed_forms.slew_rate_vps(10e-6, 2e-12))


def _two_stage(gm2, *, resistor, buffer=None):
    """A 1 mA/V pair over a ``gm2`` second stage, Cc = 2 pF into 20 pF."""
    return _chain((1e-3, 1e6), (gm2, 5e5), cc_pf=2.0, output_buffer=buffer,
                  comp_resistors=((resistor, False),))


def test_a_bare_miller_cap_pulls_the_crossing_under_its_output_pole():
    """Issue #274: at a ~55° margin the output pole puts the 0 dB crossing
    ~14 % under gm1/(2π·Cc) -- SPICE measured −13 % and ~51°."""
    m, _ = evaluate_metrics(_two_stage(14e-3, resistor=False), _spec())
    assert 45 < m["phase_margin_deg"] < 60
    assert 0.8 < m["gbw_hz"] / closed_forms.unity_gain_bw(1e-3, 2e-12) < 0.9


def test_a_nulling_resistor_cancels_the_output_pole():
    """Issue #274: R = (Cc+CL)/(gm2·Cc), as size_resistors sizes it, puts the
    zero on the output pole -- SPICE measured ~89° and no pull on GBW."""
    m, _ = evaluate_metrics(_two_stage(14e-3, resistor=True), _spec())
    assert m["phase_margin_deg"] > 85
    assert m["gbw_hz"] / closed_forms.unity_gain_bw(1e-3, 2e-12) == pytest.approx(1.0, abs=0.02)


def test_a_cascode_pole_on_the_second_stage_takes_phase_margin():
    """Issue #544: the second stage's current reaches the output through its
    cascode, behind a pole.  Far above the crossover it costs nothing; the
    closer it comes, the more phase margin it takes."""
    crossover = closed_forms.unity_gain_bw(1e-3, 2e-12)

    def margin(pole_hz):
        chain = StageChain(
            stages=(Stage(1e-3, 1e6), Stage(14e-3, 5e5, pole_hz=pole_hz)),
            cc_pf=2.0, comp_resistors=((True, False),))
        return evaluate_metrics(chain, _spec())[0]["phase_margin_deg"]
    assert margin(1000 * crossover) == pytest.approx(margin(None), abs=0.1)
    assert margin(None) - margin(10 * crossover) > 2.0
    assert margin(10 * crossover) - margin(3 * crossover) > 2.0


def test_gbw_scales_with_the_output_followers_gain():
    """Issue #274: a source follower passes gm/(gm + gmb + g_out) of its
    gate's swing, and the 0 dB crossing moves down with it."""
    buffer = olr.Buffer(0.1, 10e-15, 12.5e-3)    # gain 1/1.125, pole 11x crossover
    m, _ = evaluate_metrics(_two_stage(14e-3, resistor=False, buffer=buffer), _spec())
    assert m["gbw_hz"] / closed_forms.unity_gain_bw(1e-3, 2e-12) == pytest.approx(
        1 / 1.125, abs=0.02)


def test_nested_miller_recovers_the_textbook_crossing_with_fast_stages():
    """Stages far faster than the crossover leave gm1/(2π·Cc1) and ~90°."""
    gbw, pm = nested_miller_loop((S(1e-3, 1e-6), S(1.0, 1e-4), S(10.0, 1e-3)),
                                2e-12, 1e-12, 20e-12)
    assert gbw == pytest.approx(closed_forms.unity_gain_bw(1e-3, 2e-12), rel=0.02)
    assert pm > 85


def test_a_return_toward_0_db_counts_as_a_crossing():
    """Issue #274: GF180 NMC #121 crosses 0 dB at 9 MHz with ~98° left, but
    its lightly damped inner pair lifts the gain back to -0.3 dB near
    27 MHz.  SPICE puts that peak at +0.04 dB -- a second crossing, 47° --
    and the model cannot tell the two apart, so the return sets the margin."""
    stages = (S(6e-5, 6.98e-9, 5.31e-15), S(2.4e-4, 2.42e-6, 103.5e-15),
              S(8.4e-4, 5.4e-6))
    args = (stages, 1.25e-12, 1.008e-12, 5e-12)
    kw = dict(mirror_pole_hz=952.8e6)
    gbw, pm = nested_miller_loop(*args, comp_r=((5952.0, 0.0),), **kw)
    assert gbw == pytest.approx(9.25e6, rel=0.02)
    assert 40 < pm < 50
    # A nulling resistor of 1/gm3 leaves no such peak: the first crossing sets it.
    assert nested_miller_loop(*args, comp_r=((1 / 8.4e-4, 0.0),), **kw)[1] > 75


def test_a_mixed_fd_amplifier_averages_its_halves():
    """Issue #274: a fully-differential amplifier with a bare cap on one half
    and a nulling resistor on the other reads between the two (51° and 89°
    halves measure ~65° in SPICE): with no CMFB to couple them, the
    differential output averages its halves, where the worse half alone
    would read 51°."""
    def pm(halves):
        chain = _chain((1e-3, 1e6), (14e-3, 5e5), cc_pf=2.0, comp_resistors=halves)
        return evaluate_metrics(chain, _spec())[0]["phase_margin_deg"]
    bare, nulled = pm(((False, False),)), pm(((True, False),))
    assert bare + 5 < pm(((False, False), (True, False))) < nulled - 5


def test_the_cmfb_couples_mismatched_halves_only():
    """Issue #274: the CMFB feeds the outputs' common mode back into both
    first-stage nodes.  Matched halves have none to feed back; mismatched
    ones are pulled from their average toward the halves' harmonic mean,
    still above the worse half."""
    args = ((S(1e-3, 1e-6), S(14e-3, 2e-6)), 2e-12, 20e-12)
    r = compensation.nulling_resistor_ohm(2e-12, 20e-12, 14e-3)
    strong = (10e-3, None)
    assert two_stage_loop(*args, r_ohm=(0.0, 0.0), cmfb=strong) == \
        pytest.approx(two_stage_loop(*args))
    free = two_stage_loop(*args, r_ohm=(0.0, r))[1]
    worse = two_stage_loop(*args)[1]
    for cmfb in ((1e-3, None), strong):
        assert worse + 5 < two_stage_loop(*args, r_ohm=(0.0, r), cmfb=cmfb)[1] < free - 3


def test_two_stage_replan_raises_gm2_for_the_phase_margin():
    """Issue #274: the closed-form PM rule ignores the bare Miller cap's
    right-half-plane zero; the re-plan finds the gm2 the open-loop model needs."""
    from circuitgenome.sizer.opamp.physics.refine.two_stage import two_stage_replan
    chain = _chain((1e-3, 1e6), (8e-3, 5e5), cc_pf=2.0)
    spec = _spec(phase_margin_min_deg=60)
    assert evaluate_metrics(chain, spec)[0]["phase_margin_deg"] < 60
    gm1, gm2 = two_stage_replan(chain, spec, lambda gm: 0.0, 1.0, 1.0)
    assert gm1 is None and gm2 > 8e-3
    raised = _chain((1e-3, 1e6), (gm2, 5e5), cc_pf=2.0)
    assert evaluate_metrics(raised, spec)[0]["phase_margin_deg"] == pytest.approx(60.5, abs=0.05)


def test_two_stage_replan_raises_gm1_for_gbw_first():
    """GBW is met first, through gm1; the phase margin then through gm2,
    which only lifts GBW further."""
    from circuitgenome.sizer.opamp.physics.refine.two_stage import two_stage_replan
    chain = _chain((1e-3, 1e6), (14e-3, 5e5), cc_pf=2.0)
    gbw = evaluate_metrics(chain, _spec())[0]["gbw_hz"]
    spec = _spec(gbw_min_hz=1.2 * gbw, phase_margin_min_deg=50)
    gm1, gm2 = two_stage_replan(chain, spec, lambda gm: 0.0, 1.0, 1.0)
    raised = _chain((gm1, 1e6), (gm2 or 14e-3, 5e5), cc_pf=2.0)
    m = evaluate_metrics(raised, spec)[0]
    assert m["gbw_hz"] >= spec.gbw_min_hz and m["phase_margin_deg"] >= 50


def test_two_stage_replan_leaves_an_unreachable_spec():
    """No gm2 under the ceiling reaches the margin: nothing to re-size."""
    from circuitgenome.sizer.opamp.physics.refine.two_stage import two_stage_replan
    chain = _chain((1e-3, 1e6), (8e-3, 5e5), cc_pf=2.0)
    assert two_stage_replan(chain, _spec(phase_margin_min_deg=89), lambda gm: 0.0,
                            1.0, 9e-3) == (None, None)


def test_raise_two_stage_gm_lifts_only_the_signal_devices():
    """The re-planned gm1 lands on the input pair and gm2 on the second
    stage's signal device; its current-source load keeps no requirement, a
    requirement already above the new gm is kept, and the raised
    second-stage refs come back for the caller to build wide."""
    from circuitgenome.sizer.opamp.physics.refine.two_stage import raise_two_stage_gm
    devs = {
        "m1": (Device(ref="m1", type="nmos", terminals={"g": "inp", "d": "o1", "s": "t"}),
               "input_pair"),
        "m2": (Device(ref="m2", type="nmos", terminals={"g": "inn", "d": "x", "s": "t"}),
               "input_pair"),
        "m5": (Device(ref="m5", type="pmos", terminals={"g": "o1", "d": "out", "s": "vdd!"}),
               "second_stage"),
        "m6": (Device(ref="m6", type="nmos", terminals={"g": "net_bias1", "d": "out", "s": "vss!"}),
               "second_stage"),
    }
    req = {"m1": 1e-3, "m2": 3e-3, "m5": 2e-3, "m6": 0.0}
    raised, wide = raise_two_stage_gm(req, devs, gm1=2e-3, gm2=5e-3)
    assert raised == {"m1": 2e-3, "m2": 3e-3, "m5": 5e-3, "m6": 0.0}
    assert wide == frozenset({"m5"})
    assert req["m1"] == 1e-3  # the caller's map is not modified
    assert raise_two_stage_gm(req, devs, gm1=None, gm2=None) == (req, frozenset())


def test_clamped_gm_is_the_devices_gm_up_to_the_ceiling():
    """A sized device's gm at its own width, but never past the
    weak-inversion ceiling, which the square law overshoots at a tiny
    current."""
    from circuitgenome.sizer import load_tech
    from circuitgenome.sizer.devices.device_model import clamped_gm
    from circuitgenome.sizer.devices.square_law_model import SquareLawModel
    model = SquareLawModel(load_tech())
    strong = TransistorSizing(ref="m", w_um=1.0, l_um=1.0, ids_a=50e-6,
                              vgs_v=0.0, vds_sat_v=0.0)
    assert clamped_gm(model, "nmos", strong) == pytest.approx(
        model.gm("nmos", 1.0, 1.0, 50e-6))
    weak = TransistorSizing(ref="m", w_um=100.0, l_um=0.5, ids_a=1e-9,
                            vgs_v=0.0, vds_sat_v=0.0)
    assert clamped_gm(model, "nmos", weak) == pytest.approx(
        model.gm_ceiling("nmos", 1e-9, 0.5))
    assert model.gm("nmos", 100.0, 0.5, 1e-9) > model.gm_ceiling("nmos", 1e-9, 0.5)


def test_widest_gm_is_capped_at_the_ceiling():
    """gm at the widest single PDK device, but never past the weak-inversion
    ceiling a wider device only approaches."""
    from circuitgenome.sizer import load_tech
    from circuitgenome.sizer.devices.device_model import widest_gm
    from circuitgenome.sizer.devices.square_law_model import SquareLawModel
    model = SquareLawModel(load_tech())
    w_max = model.tech.width.max
    low = TransistorSizing(ref="m", w_um=1.0, l_um=1.0, ids_a=50e-6,
                           vgs_v=0.0, vds_sat_v=0.0)
    assert widest_gm(model, "nmos", low) == pytest.approx(min(
        model.gm("nmos", w_max, 1.0, 50e-6), model.gm_ceiling("nmos", 50e-6, 1.0)))
    tiny = TransistorSizing(ref="m", w_um=1.0, l_um=0.5, ids_a=1e-9,
                            vgs_v=0.0, vds_sat_v=0.0)
    assert widest_gm(model, "nmos", tiny) == pytest.approx(
        model.gm_ceiling("nmos", 1e-9, 0.5))


class _FollowerModel:
    """gm/gds/cgs constants; ``gmb`` is ``0.13·gm`` at any reverse body bias
    and records the ``vsb`` it was read at."""

    def __init__(self):
        self.vsb = None

    def gm(self, dtype, w, l, ids):
        return 1e-3

    def gds(self, dtype, w, l, ids, vds=None):
        return 1e-5

    def cgs(self, dtype, w, l):
        return 10e-15

    def gmb(self, dtype, w, l, ids, vsb):
        self.vsb = vsb
        return 0.13e-3 if vsb > 0 else 0.0


def _follower_slot(bulk):
    """An NMOS follower (gate on the amplifier node) over its bias sink."""
    fol = Device(ref="m1_os", type="nmos",
                 terminals={"d": "vdd!", "g": "net_amp", "s": "out", "b": bulk})
    sink = Device(ref="m2_os", type="nmos",
                  terminals={"d": "out", "g": "net_bias6", "s": "gnd!", "b": "gnd!"})
    sizing = {d.ref: TransistorSizing(ref=d.ref, w_um=1.0, l_um=1.0, ids_a=1e-5,
                                      vgs_v=0.8, vds_sat_v=0.2) for d in (fol, sink)}
    return {"output_stage": [fol, sink]}, sizing


def test_output_buffer_counts_the_followers_body_effect():
    """Issue #274: a follower whose bulk sits on a rail loses gmb at its
    output, read at the output's quiescent level spec.vcm."""
    from circuitgenome.sizer.opamp.physics.extract.stage_chain import _output_buffer
    model = _FollowerModel()
    slots, sizing = _follower_slot(bulk="gnd!")
    gm, cgs, g_out = _output_buffer(*output_follower(slots), model, sizing,
                                    _spec(vdd=3.3))
    assert (gm, cgs) == (1e-3, 10e-15)
    assert g_out == pytest.approx(2 * 1e-5 + 0.13e-3)
    assert model.vsb == pytest.approx(1.65)


def test_output_buffer_has_no_body_effect_with_bulk_on_source():
    from circuitgenome.sizer.opamp.physics.extract.stage_chain import _output_buffer
    model = _FollowerModel()
    slots, sizing = _follower_slot(bulk="out")
    assert _output_buffer(*output_follower(slots), model, sizing,
                          _spec())[2] == pytest.approx(2e-5)
    assert model.vsb is None


# --------------------------------------------------------------------------- #
# Slew rate: the slowest current-limited node
# --------------------------------------------------------------------------- #
_CL = 5e-12


def _slew(chain):
    return evaluate_metrics(chain, _spec(cl=_CL))[0]["slew_rate_vps"]


def test_two_stage_slew_is_limited_by_the_second_stage_driving_cl_and_cc():
    """The second stage's quiescent current charges CL plus the Miller cap."""
    chain = _chain((1e-3, 1e6, 20e-6), (2e-3, 5e5, 40e-6), cc_pf=1.25)
    # input stage 20 µA / 1.25 pF = 16 V/µs; second stage 40 µA / 6.25 pF = 6.4
    assert _slew(chain) == pytest.approx(40e-6 / (1.25e-12 + _CL))


def test_two_stage_slew_is_limited_by_the_input_stage_charging_cc():
    chain = _chain((1e-3, 1e6, 20e-6), (2e-3, 5e5, 1e-3), cc_pf=1.25)
    assert _slew(chain) == pytest.approx(20e-6 / 1.25e-12)


def test_buffered_slew_is_limited_by_the_follower_driving_cl():
    """Behind a follower, CL is the follower's to charge, not the gain stage's."""
    chain = _chain((1e-3, 1e6, 20e-6), (2e-3, 5e5, 40e-6), cc_pf=1.25,
                   buffer_ids=20e-6)
    # input 16 V/µs, second stage 40 µA / 1.25 pF = 32, follower 20 µA / 5 pF = 4
    assert _slew(chain) == pytest.approx(20e-6 / _CL)


def test_buffered_gain_stage_drives_only_the_miller_cap():
    chain = _chain((1e-3, 1e6, 1e-3), (2e-3, 5e5, 10e-6), cc_pf=1.25,
                   buffer_ids=1e-3)
    assert _slew(chain) == pytest.approx(10e-6 / 1.25e-12)


def test_nmc_slew_includes_the_inner_miller_loop():
    """Nested Miller: the second stage alone charges the inner cap Cc2."""
    chain = _chain((1e-3, 1e6, 1e-3), (2e-3, 5e5, 10e-6), (3e-3, 2e5, 1e-3),
                   cc_pf=1.25, cc2_pf=1.0, compensation_scheme="nested_miller")
    assert _slew(chain) == pytest.approx(10e-6 / 1.0e-12)


def test_nmc_output_node_carries_both_miller_caps():
    chain = _chain((1e-3, 1e6, 1e-3), (2e-3, 5e5, 1e-3), (3e-3, 2e5, 40e-6),
                   cc_pf=1.25, cc2_pf=1.0, compensation_scheme="nested_miller")
    assert _slew(chain) == pytest.approx(40e-6 / (_CL + 1.25e-12 + 1.0e-12))


def test_rnmc_output_node_carries_only_the_outer_cap():
    """Reversed nested Miller hangs Cc2 between stages 1 and 2, off the output,
    and the second stage then drives no Miller cap of its own."""
    chain = _chain((1e-3, 1e6, 1e-3), (2e-3, 5e5, 10e-6), (3e-3, 2e5, 40e-6),
                   cc_pf=1.25, cc2_pf=1.0, compensation_scheme=compensation.REVERSED_NESTED_MILLER.name)
    assert _slew(chain) == pytest.approx(40e-6 / (_CL + 1.25e-12))


def test_k_fs_scales_gbw_but_not_cmrr():
    """k_fs is the loop transconductance; CMRR sees the raw device gm."""
    full = _chain((1e-3, 1e6), (2e-3, 5e5), cc_pf=2.0)
    half = _chain((1e-3, 1e6), (2e-3, 5e5), cc_pf=2.0, k_fs=0.5)
    assert evaluate_metrics(half, _spec())[0]["gbw_hz"] == pytest.approx(
        two_stage_loop((S(0.5e-3, 1e-6), S(2e-3, 2e-6)), 2e-12, 20e-12)[0])
    assert _closed_form_rejection_db(half, 1e-7, 0.0)[0] == pytest.approx(
        _closed_form_rejection_db(full, 1e-7, 0.0)[0])


def test_three_stage_uses_the_nested_miller_model():
    chain = _chain((1e-3, 1e6), (2e-3, 5e5), (3e-3, 2e5), cc_pf=2.0, cc2_pf=0.5,
                   compensation_scheme="nested_miller")
    m, _ = evaluate_metrics(chain, _spec())
    gbw, pm = nested_miller_loop((S(1e-3, 1e-6), S(2e-3, 2e-6), S(3e-3, 5e-6)),
                                2e-12, 0.5e-12, 20e-12)
    assert (m["gbw_hz"], m["phase_margin_deg"]) == (pytest.approx(gbw), pytest.approx(pm))


# --------------------------------------------------------------------------- #
# Resolving the tail node through degeneration resistors (issue #224)
# --------------------------------------------------------------------------- #
def _res(ref, t1, t2):
    return Device(ref=ref, type="resistor", terminals={"t1": t1, "t2": t2})


def test_plain_pair_tail_node_is_the_pair_source():
    """No degeneration resistors -- the source net *is* the tail node."""
    assert tail_drain_net("net_tail", []) == "net_tail"


def test_degenerated_pair_tail_node_hops_the_resistor():
    """r1 bridges the pair source to the shared tail the mirror drains onto."""
    rs = [_res("r1", "s1", "net_tail"), _res("r2", "s2", "net_tail")]
    assert tail_drain_net("s1", rs) == "net_tail"
    assert tail_drain_net("s2", rs) == "net_tail"


def test_tail_node_hop_is_terminal_order_independent():
    """t1/t2 order is a netlist detail, not a direction."""
    assert tail_drain_net("s1", [_res("r1", "net_tail", "s1")]) == "net_tail"


def test_tail_node_ignores_resistors_not_on_the_pair_source():
    """A degeneration resistor on the *other* leg must not redirect this one."""
    assert tail_drain_net("s1", [_res("r2", "s2", "net_tail")]) == "s1"


def test_tail_node_of_a_pairless_chain_is_none():
    assert tail_drain_net(None, []) is None


# The load-compensated single-stage path (issue #221)
# --------------------------------------------------------------------------- #
def _one_stage(**kw):
    """A single-stage chain with a placeable mirror pole well past the GBW."""
    base = dict(mirror_pole_hz=1e9)
    ids = kw.pop("ids", 10e-6)
    base.update(kw)
    return _chain((1e-3, 1e6, ids), **base)


def test_single_stage_reports_every_performance_metric():
    """A one-stage OTA is load-compensated, not unmodellable (issue #221)."""
    chain = _one_stage()
    m, _ = evaluate_metrics(
        chain, _spec(), rejection=_closed_form_rejection_db(chain, 1e-7, 1e-7))
    assert set(m) >= {"gain_db", "gbw_hz", "phase_margin_deg",
                      "slew_rate_vps", "cmrr_db", "psrr_db"}


def test_single_stage_gbw_and_slew_are_set_by_cl_not_cc():
    """With no Miller cap, CL is what gm1 drives and what the tail charges."""
    m, _ = evaluate_metrics(_one_stage(), _spec(cl=20e-12))
    assert m["gbw_hz"] == pytest.approx(closed_forms.unity_gain_bw(1e-3, 20e-12))
    assert m["slew_rate_vps"] == pytest.approx(closed_forms.slew_rate_vps(10e-6, 20e-12))


def test_single_stage_gbw_and_slew_scale_inversely_with_cl():
    small = evaluate_metrics(_one_stage(), _spec(cl=5e-12))[0]
    large = evaluate_metrics(_one_stage(), _spec(cl=20e-12))[0]
    assert large["gbw_hz"] == pytest.approx(small["gbw_hz"] / 4.0)
    assert large["slew_rate_vps"] == pytest.approx(small["slew_rate_vps"] / 4.0)


def test_single_stage_slew_scales_with_the_tail_current():
    lo = evaluate_metrics(_one_stage(ids=10e-6), _spec())[0]
    hi = evaluate_metrics(_one_stage(ids=20e-6), _spec())[0]
    assert hi["slew_rate_vps"] == pytest.approx(2.0 * lo["slew_rate_vps"])


def test_single_stage_phase_margin_comes_from_the_mirror_pole():
    m, _ = evaluate_metrics(_one_stage(mirror_pole_hz=1e8), _spec())
    assert m["phase_margin_deg"] == pytest.approx(
        closed_forms.phase_margin_single_stage_deg(closed_forms.unity_gain_bw(1e-3, 20e-12), 1e8))


def test_single_stage_phase_margin_falls_as_the_mirror_pole_closes_in():
    """A mirror pole near the GBW is exactly what this metric exists to catch."""
    far = evaluate_metrics(_one_stage(mirror_pole_hz=1e9), _spec())[0]
    near = evaluate_metrics(_one_stage(mirror_pole_hz=1e7), _spec())[0]
    assert far["phase_margin_deg"] > near["phase_margin_deg"]
    assert far["phase_margin_deg"] < 90.0


def test_single_stage_phase_margin_withheld_without_a_mirror_pole():
    """A resistor-loaded stage has no mirror node — omitted, not faked at 90."""
    m, _ = evaluate_metrics(_one_stage(mirror_pole_hz=None), _spec())
    assert "phase_margin_deg" not in m
    assert "gbw_hz" in m and "slew_rate_vps" in m


def test_single_stage_psrr_uses_the_input_pair_against_its_own_load():
    _, psrr = _closed_form_rejection_db(_one_stage(), 1e-7, 1e-7)
    assert psrr == pytest.approx(closed_forms.psrr_db_approx(1e-3, 1e-7))


def test_single_stage_psrr_takes_the_k_fs_single_ended_penalty():
    """PSRR rides the same loop transconductance the gain does."""
    _, full = _closed_form_rejection_db(_one_stage(), 1e-7, 1e-7)
    _, half = _closed_form_rejection_db(_one_stage(k_fs=0.5), 1e-7, 1e-7)
    assert half == pytest.approx(full - 20 * math.log10(2.0))


def test_a_miller_cap_still_wins_when_a_mirror_pole_is_present():
    """Multi-stage chains keep the Miller model: both stages of a two-stage
    chain invert, so no mirror pole enters it (issue #221)."""
    chain = _chain((1e-3, 1e6), (2e-3, 5e5), cc_pf=2.0, mirror_pole_hz=1e8)
    m, _ = evaluate_metrics(chain, _spec())
    gbw, pm = two_stage_loop((S(1e-3, 1e-6), S(2e-3, 2e-6)), 2e-12, 20e-12)
    assert m["gbw_hz"] == pytest.approx(gbw)
    assert m["phase_margin_deg"] == pytest.approx(pm)


# --------------------------------------------------------------------------- #
# The degeneration resistance each pair leg sees (issue #226)
# --------------------------------------------------------------------------- #
def _mos(ref, src):
    return Device(ref=ref, type="pmos", terminals={"d": "o", "g": "in", "s": src})


def test_each_leg_gets_its_own_degeneration_resistance():
    """The tail is a virtual ground for the differential half-circuit, so each
    leg sees its own R -- not the 2R across both."""
    devs = [_mos("m1", "s1"), _mos("m2", "s2")]
    rs = [_res("r1", "s1", "net_tail"), _res("r2", "net_tail", "s2")]
    assert source_degeneration_r(devs, rs, {"r1": 500.0, "r2": 500.0}) == {
        "s1": 500.0, "s2": 500.0}


def test_unsized_degeneration_resistors_boost_nothing():
    """The synthesizer's 1 kΩ placeholder is not a degeneration value.

    `size_resistors` leaves r1/r2 alone when the intent asks for no
    degeneration; reading a boost out of the placeholder would inflate `ro`
    for a pair that is not actually degenerated.
    """
    devs = [_mos("m1", "s1")]
    assert source_degeneration_r(devs, [_res("r1", "s1", "net_tail")], {}) == {}


def test_degeneration_ignores_resistors_off_the_pair_sources():
    """A compensation or bias resistor in the slot is not source degeneration."""
    devs = [_mos("m1", "s1")]
    rs = [_res("rc", "net_a", "net_b")]
    assert source_degeneration_r(devs, rs, {"rc": 500.0}) == {}


# --------------------------------------------------------------------------- #
# Withholding a non-existent operating point (issue #148)
# --------------------------------------------------------------------------- #
def test_withheld_drops_gain_derived_metrics_only():
    chain = _chain((1e-3, 1e6, 10e-6), (2e-3, 5e5, 25e-6), cc_pf=2.0)
    readings = dict(rejection=(83.0, 91.0), supply_currents=(10e-6, 25e-6))
    live, _ = evaluate_metrics(chain, _spec(), **readings)
    dead, _ = evaluate_metrics(chain, _spec(), gain_measurable=False, **readings)

    for k in ("gain_db", "gbw_hz", "phase_margin_deg", "cmrr_db", "psrr_db"):
        assert k in live and k not in dead
    # Slew and power do not depend on the small-signal operating point.
    for k in ("slew_rate_vps", "power_w"):
        assert dead[k] == pytest.approx(live[k])


# --------------------------------------------------------------------------- #
# Margins: positive always means "spec met"
# --------------------------------------------------------------------------- #
def test_margin_sign_is_positive_when_met_for_min_and_max_specs():
    chain = _chain((1e-3, 1e6), (2e-3, 5e5), cc_pf=2.0)
    spec = _spec(gain_min_db=40, power_max_w=1.0, output_swing_min_v=1.0)
    m, margins = evaluate_metrics(chain, spec, supply_currents=(10e-6,),
                                  swing_headroom=(0.2, 0.2))

    assert margins["gain_db"] == pytest.approx(m["gain_db"] - 40)     # min spec
    assert margins["power_w"] == pytest.approx(1.0 - m["power_w"])    # max spec
    assert margins["output_swing_min_v"] == pytest.approx(1.0 - m["output_swing_min_v"])
    assert all(v > 0 for v in margins.values())


def test_unconstrained_metrics_get_no_margin():
    chain = _chain((1e-3, 1e6), (2e-3, 5e5))
    m, margins = evaluate_metrics(chain, _spec(), supply_currents=(10e-6,))
    assert "gain_db" in m and "power_w" in m
    assert margins == {}


# --------------------------------------------------------------------------- #
# Output swing headroom: the follower output stage's level shift
# --------------------------------------------------------------------------- #
class _BodyModel:
    """The one DeviceModel primitive the headroom walk needs."""

    def __init__(self, gamma=0.0, phi=0.7):
        self.gamma, self.phi = gamma, phi

    def body_vth_shift(self, dtype, vsb):
        return device_model.body_vth_shift(self.gamma, self.phi, vsb)


def _dev(ref, dtype, d, g, s, b=None):
    rail = "gnd!" if dtype == "nmos" else "vdd!"
    return Device(ref=ref, type=dtype,
                  terminals={"d": d, "g": g, "s": s, "b": b or rail})


def _sz(ref, vdsat, vgs=0.8):
    return TransistorSizing(ref=ref, w_um=1.0, l_um=1.0, ids_a=1e-5,
                            vgs_v=vgs, vds_sat_v=vdsat)


# A second stage driving ``amp``: NMOS signal device, PMOS current-source load.
_SS = [_dev("mn_ss", "nmos", "amp", "mid", "gnd!"),
       _dev("mp_ss", "pmos", "amp", "net_bias5", "vdd!")]
_SS_SIZING = {"mn_ss": _sz("mn_ss", 0.10), "mp_ss": _sz("mp_ss", 0.15)}

_PMOS_FOLLOWER = [_dev("mp_f", "pmos", "gnd!", "amp", "out", b="out"),
                  _dev("mp_cs", "pmos", "out", "net_bias6", "vdd!")]
_NMOS_FOLLOWER = [_dev("mn_f", "nmos", "vdd!", "amp", "out"),
                  _dev("mn_cs", "nmos", "out", "net_bias6", "gnd!")]
_SIZING = {**_SS_SIZING,
           "mp_f": _sz("mp_f", 0.1, vgs=-0.80), "mp_cs": _sz("mp_cs", 0.20),
           "mn_f": _sz("mn_f", 0.1, vgs=0.70), "mn_cs": _sz("mn_cs", 0.25)}


def _view(output_stage=None, slot="output_stage"):
    slots = {"second_stage": list(_SS)}
    if output_stage:
        slots[slot] = list(output_stage)
    return CircuitView(
        slot_transistors=slots,
        all_transistors={d.ref: (d, sl) for sl, devs in slots.items() for d in devs})


def test_unbuffered_headroom_is_the_second_stage_vdsat():
    head = output_swing_headroom(_view(), _SS_SIZING, _BodyModel(), _spec())
    assert head == pytest.approx((0.15, 0.10))


def test_unbuffered_three_stage_headroom_is_the_third_stage_output_vdsat():
    """The devices on a three-stage amplifier's output are its third stage's:
    the second stage's were read, 0.09 V optimistic on the low edge of the
    shipped RNMC template.  And of a non-inverting third stage (RNMC's) they
    are the two draining onto the output, not the signal device and the diode
    on its mirror node, which come first in the slot."""
    third_stage = [_dev("mp_sig", "pmos", "pmir", "amp", "vdd!"),
                   _dev("mn_diode", "nmos", "pmir", "pmir", "gnd!"),
                   _dev("mn_out", "nmos", "out", "pmir", "gnd!"),
                   _dev("mp_out", "pmos", "out", "net_bias9", "vdd!")]
    slots = {"second_stage": list(_SS), "third_stage": third_stage}
    view = CircuitView(
        slot_transistors=slots,
        all_transistors={d.ref: (d, sl) for sl, devs in slots.items() for d in devs})
    sizing = {**_SS_SIZING, "mp_sig": _sz("mp_sig", 0.26), "mn_diode": _sz("mn_diode", 0.05),
              "mn_out": _sz("mn_out", 0.17), "mp_out": _sz("mp_out", 0.22)}
    head = output_swing_headroom(view, sizing, _BodyModel(), _spec())
    assert head == pytest.approx((0.22, 0.17))


# The same stage with a cascode on each device (#544).
_CASCODED_SS = [_dev("mn_ss", "nmos", "casn", "mid", "gnd!"),
                _dev("mn_casc", "nmos", "amp", "net_bias10", "casn"),
                _dev("mp_ss", "pmos", "casp", "net_bias5", "vdd!"),
                _dev("mp_casc", "pmos", "amp", "net_bias11", "casp")]
_CASCODED_SIZING = {**_SIZING, "mn_casc": _sz("mn_casc", 0.12),
                    "mp_casc": _sz("mp_casc", 0.13)}


def test_a_cascoded_stage_is_read_as_one_vdsat_from_each_rail():
    """Issue #544: a cascoded stage needs two devices saturated on each
    side, but the swing bench follows the output until the loop's slope
    falls to 0.7, and the stage's gain keeps it tracking past the cascode's
    knee: measured swing moves by about 0.05 V.  The estimate stays at the
    rail-side device's Vdsat, as for the plain stage."""
    slots = {"second_stage": list(_CASCODED_SS)}
    view = CircuitView(
        slot_transistors=slots,
        all_transistors={d.ref: (d, sl) for sl, devs in slots.items() for d in devs})
    head = output_swing_headroom(view, _CASCODED_SIZING, _BodyModel(), _spec())
    assert head == pytest.approx((0.15, 0.10))


def test_pmos_follower_lifts_the_low_edge_by_its_vgs():
    """out = in + |Vgs|: the low edge is the driver's Vdsat plus |Vgs|; the
    high edge is the follower's own current source leaving saturation.  The
    body is tied to the source, so no body effect even with gamma > 0."""
    head = output_swing_headroom(_view(_PMOS_FOLLOWER), _SIZING,
                                 _BodyModel(gamma=0.5), _spec())
    assert head == pytest.approx((0.20, 0.10 + 0.80))


def test_nmos_follower_drops_the_high_edge_by_its_vgs():
    head = output_swing_headroom(_view(_NMOS_FOLLOWER), _SIZING, _BodyModel(), _spec())
    assert head == pytest.approx((0.15 + 0.70, 0.25))


def test_nmos_follower_body_effect_is_solved_at_the_swing_edge():
    """Bulk at Vss: at the high edge the source sits (Vdd − headroom) above
    the bulk, and the raised Vth must be consistent with that edge."""
    spec, model = _spec(), _BodyModel(gamma=0.5, phi=0.7)
    hi, lo = output_swing_headroom(_view(_NMOS_FOLLOWER), _SIZING, model, spec)
    base = 0.15 + 0.70
    assert hi > base + 0.2                       # body effect is not negligible
    assert hi == pytest.approx(base + model.body_vth_shift("nmos", spec.vdd - hi),
                               abs=1e-6)
    assert lo == pytest.approx(0.25)


def test_fd_follower_is_read_off_the_p_leg():
    head = output_swing_headroom(_view(_PMOS_FOLLOWER, slot="output_stage_p"),
                                 _SIZING, _BodyModel(), _spec())
    assert head == pytest.approx((0.20, 0.90))


def test_follower_headroom_is_none_when_its_driver_is_unsized():
    sizing = {k: v for k, v in _SIZING.items() if k != "mn_ss"}
    hi, lo = output_swing_headroom(_view(_PMOS_FOLLOWER), sizing, _BodyModel(), _spec())
    assert hi == pytest.approx(0.20) and lo is None


@pytest.mark.parametrize("follower,spec_kw,feasible", [
    # PMOS follower: low edge at 0.90 V.
    (_PMOS_FOLLOWER, dict(output_swing_min_v=0.3), False),
    (_PMOS_FOLLOWER, dict(output_swing_min_v=0.9 - _FOLLOWER_SWING_TOL_V + 0.01), True),
    (_PMOS_FOLLOWER, dict(output_swing_min_v=1.0), True),
    (_PMOS_FOLLOWER, dict(output_swing_max_v=4.99), True),   # other side not gated
    # NMOS follower: high edge at 5 − 0.85 = 4.15 V.
    (_NMOS_FOLLOWER, dict(output_swing_max_v=4.8), False),
    (_NMOS_FOLLOWER, dict(output_swing_max_v=4.15 + _FOLLOWER_SWING_TOL_V - 0.01), True),
    (_NMOS_FOLLOWER, dict(output_swing_min_v=0.01), True),
    (None, dict(output_swing_min_v=0.01, output_swing_max_v=4.99), True),
])
def test_follower_swing_gate(follower, spec_kw, feasible):
    warnings, ok = check_follower_swing(_view(follower), _SIZING, _BodyModel(),
                                        _spec(**spec_kw))
    assert ok is feasible
    assert bool(warnings) is not feasible
    if warnings:
        assert "source-follower" in warnings[0] and "swing spec" in warnings[0]


# --------------------------------------------------------------------------- #
# Output swing headroom: a DDA CMFB's sense range (issue #272)
# --------------------------------------------------------------------------- #
# FD second stages driving outp/outn, and the two CMFB forms sensing them.
_FD_SS = [_dev("mn_ssp", "nmos", "outp", "x1", "gnd!"),
          _dev("mp_ssp", "pmos", "outp", "net_bias5", "vdd!"),
          _dev("mn_ssn", "nmos", "outn", "x2", "gnd!"),
          _dev("mp_ssn", "pmos", "outn", "net_bias5", "vdd!")]
_FD_SS_SIZING = {r: _sz(r, v) for r, v in (("mn_ssp", 0.10), ("mp_ssp", 0.15),
                                           ("mn_ssn", 0.10), ("mp_ssn", 0.15))}
_DDA = [_dev("m1_cmfb", "nmos", "da", "vcm_ref", "t1"),
        _dev("m2_cmfb", "nmos", "co", "outp", "t1"),
        _dev("m3_cmfb", "nmos", "da", "vcm_ref", "t2"),
        _dev("m4_cmfb", "nmos", "co", "outn", "t2"),
        _dev("m5_cmfb", "pmos", "da", "da", "vdd!"),
        _dev("m6_cmfb", "pmos", "co", "co", "vdd!"),
        _dev("m7_cmfb", "nmos", "t1", "net_bias4", "gnd!"),
        _dev("m8_cmfb", "nmos", "t2", "net_bias4", "gnd!")]
_RS = [_dev("m1_cmfb", "nmos", "d1", "sense", "t"),
       _dev("m2_cmfb", "nmos", "co", "vcm_ref", "t"),
       _dev("m3_cmfb", "pmos", "d1", "d1", "vdd!"),
       _dev("m4_cmfb", "pmos", "co", "co", "vdd!"),
       _dev("m5_cmfb", "nmos", "t", "net_bias4", "gnd!")]
_BIAS_DIODE = [_dev("mn4_bias_gen", "nmos", "net_bias4", "net_bias4", "gnd!")]


def _cmfb_sizing(cmfb, sense_vdsat=0.2):
    return {**_FD_SS_SIZING, **{d.ref: _sz(d.ref, sense_vdsat) for d in cmfb}}


def _fd_view(cmfb):
    slots = {"second_stage_p": _FD_SS[:2], "second_stage_n": _FD_SS[2:],
             "bias_gen": list(_BIAS_DIODE), "cmfb": list(cmfb)}
    return CircuitView(
        slot_transistors=slots,
        all_transistors={d.ref: (d, sl) for sl, devs in slots.items() for d in devs})


def test_dda_sense_range_is_root2_vdsat_of_the_sense_pair():
    """Each sense pair has steered its whole tail at ±√2·Vov; the vref-side
    devices, diodes and tails (gated by internal or bias nets) do not count."""
    sizing = _cmfb_sizing(_DDA)
    sizing["m1_cmfb"] = _sz("m1_cmfb", 0.05)     # vref side: not a sense device
    assert cmfb_sense_range(_fd_view(_DDA), sizing) == pytest.approx(
        math.sqrt(2) * 0.2)


def test_dda_sense_range_caps_the_swing_around_mid_rail():
    """5 V supply, ±0.283 V range: the outputs are CM-regulated over
    2.217-2.783 V, far inside the second stage's Vdsat limits."""
    rng = math.sqrt(2) * 0.2
    hi, lo = output_swing_headroom(_fd_view(_DDA), _cmfb_sizing(_DDA),
                                   _BodyModel(), _spec())
    assert hi == pytest.approx(2.5 - rng) and lo == pytest.approx(2.5 - rng)


def test_wide_dda_sense_range_leaves_the_stage_limits():
    hi, lo = output_swing_headroom(_fd_view(_DDA), _cmfb_sizing(_DDA, 2.0),
                                   _BodyModel(), _spec())
    assert (hi, lo) == pytest.approx((0.15, 0.10))


def test_resistive_sense_cmfb_does_not_limit_the_swing():
    """Its pair senses the resistor-averaged CM, never an output directly."""
    view, sizing = _fd_view(_RS), _cmfb_sizing(_RS)
    assert cmfb_sense_range(view, sizing) is None
    assert output_swing_headroom(view, sizing, _BodyModel(), _spec()) == \
        pytest.approx((0.15, 0.10))


_DDA_EDGE = math.sqrt(2) * 0.2          # 2.5 ± 0.283 V on a 5 V supply


@pytest.mark.parametrize("spec_kw,feasible", [
    (dict(output_swing_max_v=4.5), False),
    (dict(output_swing_min_v=0.5), False),
    (dict(output_swing_max_v=2.5 + _DDA_EDGE + _CMFB_SENSE_SWING_TOL_V - 0.01,
          output_swing_min_v=2.5 - _DDA_EDGE - _CMFB_SENSE_SWING_TOL_V + 0.01),
     True),
    (dict(output_swing_max_v=2.6, output_swing_min_v=2.4), True),
    (dict(), True),
])
def test_cmfb_sense_swing_gate(spec_kw, feasible):
    warnings, ok = check_cmfb_sense_swing(_fd_view(_DDA), _cmfb_sizing(_DDA),
                                          _spec(**spec_kw))
    assert ok is feasible
    assert bool(warnings) is not feasible
    if warnings:
        assert "difference-difference CMFB" in warnings[0]


def test_cmfb_sense_swing_gate_passes_resistive_sense():
    assert check_cmfb_sense_swing(
        _fd_view(_RS), _cmfb_sizing(_RS),
        _spec(output_swing_max_v=4.9, output_swing_min_v=0.1)) == ([], True)


# --------------------------------------------------------------------------- #
# Output swing headroom: an FD pair swings symmetrically about Vocm (#281)
# --------------------------------------------------------------------------- #
def _fd_follower_view(output_stage):
    slots = {"second_stage_p": list(_SS), "output_stage_p": list(output_stage)}
    return CircuitView(
        slot_transistors=slots,
        all_transistors={d.ref: (d, sl) for sl, devs in slots.items() for d in devs})


def test_fd_nmos_follower_shift_bounds_both_edges():
    """outn = Vdd − outp around a mid-rail CM: the follower holds the high
    edge 0.85 V below Vdd, so the low edge stops 0.85 V above Vss, not at the
    current sink's 0.25 V (gf180: predicted 0.17 V, SPICE 0.96 V)."""
    head = output_swing_headroom(_fd_follower_view(_NMOS_FOLLOWER), _SIZING,
                                 _BodyModel(), _spec())
    assert head == pytest.approx((0.15 + 0.70, 0.15 + 0.70))


def test_fd_pmos_follower_shift_bounds_both_edges():
    head = output_swing_headroom(_fd_follower_view(_PMOS_FOLLOWER), _SIZING,
                                 _BodyModel(), _spec())
    assert head == pytest.approx((0.10 + 0.80, 0.10 + 0.80))


def test_single_ended_follower_edges_stay_independent():
    head = output_swing_headroom(_view(_NMOS_FOLLOWER), _SIZING, _BodyModel(), _spec())
    assert head == pytest.approx((0.85, 0.25))


def test_unbuffered_fd_edges_stay_independent():
    """Its Vdsat limits are soft (SPICE tracks almost to both rails), so
    mirroring the larger one would only make the other edge pessimistic."""
    head = output_swing_headroom(_fd_view(_RS), _cmfb_sizing(_RS), _BodyModel(), _spec())
    assert head == pytest.approx((0.15, 0.10))


def test_fd_symmetry_leaves_an_unplaced_side_unplaced():
    sizing = {k: v for k, v in _SIZING.items() if k != "mn_ss"}
    hi, lo = output_swing_headroom(_fd_follower_view(_PMOS_FOLLOWER), sizing,
                                   _BodyModel(), _spec())
    assert hi == pytest.approx(0.20) and lo is None


@pytest.mark.parametrize("follower,spec_kw,feasible", [
    # NMOS follower: high edge 4.15 V, mirrored low edge 0.85 V.
    (_NMOS_FOLLOWER, dict(output_swing_min_v=0.3), False),
    (_NMOS_FOLLOWER, dict(output_swing_min_v=0.85 - _FOLLOWER_SWING_TOL_V + 0.01), True),
    (_NMOS_FOLLOWER, dict(output_swing_max_v=4.8), False),
    # PMOS follower: low edge 0.90 V, mirrored high edge 4.10 V.
    (_PMOS_FOLLOWER, dict(output_swing_max_v=4.8), False),
    (_PMOS_FOLLOWER, dict(output_swing_max_v=4.1 + _FOLLOWER_SWING_TOL_V - 0.01), True),
])
def test_fd_follower_swing_gate_checks_the_mirrored_edge(follower, spec_kw, feasible):
    warnings, ok = check_follower_swing(_fd_follower_view(follower), _SIZING,
                                        _BodyModel(), _spec(**spec_kw))
    assert ok is feasible
    assert bool(warnings) is not feasible


def test_fd_follower_swing_gate_names_both_missed_edges():
    warnings, ok = check_follower_swing(
        _fd_follower_view(_NMOS_FOLLOWER), _SIZING, _BodyModel(),
        _spec(output_swing_max_v=4.8, output_swing_min_v=0.3))
    assert not ok
    assert "high swing to 4.15 V" in warnings[0]
    assert "low swing to 0.85 V" in warnings[0]


def test_evaluate_metrics_reads_the_headroom_off_each_rail():
    chain = _chain((1e-3, 1e6), (2e-3, 5e5))
    spec = _spec(output_swing_max_v=4.5, output_swing_min_v=0.3)
    m, _ = evaluate_metrics(chain, spec, swing_headroom=(0.85, 0.25))
    assert m["output_swing_max_v"] == pytest.approx(5.0 - 0.85)
    assert m["output_swing_min_v"] == pytest.approx(0.25)


def test_body_vth_shift():
    assert device_model.body_vth_shift(0.0, 0.7, 1.0) == 0.0
    assert device_model.body_vth_shift(0.5, 0.7, -0.3) == 0.0          # forward bias clamped
    assert device_model.body_vth_shift(0.5, 0.7, 1.0) == pytest.approx(
        0.5 * (math.sqrt(1.7) - math.sqrt(0.7)))


# --------------------------------------------------------------------------- #
# Single-ended CMRR / PSRR+: the DC nodal solve (issue #290)
# --------------------------------------------------------------------------- #
def _pair(dtype, d1, d2, tail):
    return [Device("m1", dtype, {"d": d1, "g": "in1", "s": tail, "b": tail}),
            Device("m2", dtype, {"d": d2, "g": "in2", "s": tail, "b": tail})]


def test_resistor_pair_rejection_is_gm_times_the_tail_resistance():
    """Resistor loads and a resistor tail, ideal devices.  The bench drives one
    input, so Adm = gm²·RD/(1/RT + 2gm) and Acm = gm·RD·(1/RT)/(1/RT + 2gm):
    CMRR is exactly gm·RT, twice the gm/(2·gd_tail) of the closed form.  VDD
    reaches the output through RD at unity gain, so PSRR+ is Adm itself."""
    gm, rd, rt = 1e-4, 50e3, 20e3
    mosfets = _pair("nmos", "d1", "out", "tail")
    params = {d.ref: (gm, 0.0, 0.0) for d in mosfets}
    resistors = [("vdd!", "d1", rd), ("vdd!", "out", rd), ("tail", "gnd!", rt)]
    cmrr, psrr = _se_rejection_db(mosfets, params, resistors, ("in1", "in2"), "out")
    assert cmrr == pytest.approx(20 * math.log10(gm * rt))
    assert psrr == pytest.approx(20 * math.log10(gm * gm * rd / (1 / rt + 2 * gm)))


# A five-transistor OTA at one-stage #4's ngspice operating point (GF180, the
# #256 sample): PMOS pair, NMOS mirror, the output held at Vcm.  The pair's
# drains sit at different levels -- the mirror's diode node and the output --
# so the two halves' gds differ by 43 %.
_OTA5 = [*_pair("pmos", "d1", "out", "tail"),
         Device("m3", "nmos", {"d": "d1", "g": "d1", "s": "gnd!", "b": "gnd!"}),
         Device("m4", "nmos", {"d": "out", "g": "d1", "s": "gnd!", "b": "gnd!"}),
         Device("mt", "pmos", {"d": "tail", "g": "gnd!", "s": "vdd!", "b": "vdd!"})]


def _ota5_params(gd_tail):
    return {"m1": (1.94e-4, 4.44e-7, 0.0), "m2": (2.01e-4, 6.34e-7, 0.0),
            "m3": (0.99e-4, 6.28e-7, 0.0), "m4": (1.02e-4, 4.88e-7, 0.0),
            "mt": (2.01e-4, gd_tail, 0.0)}


def test_mirror_load_cmrr_is_set_by_the_pair_drain_imbalance():
    """On a mirror load the tail barely matters: the mirror cancels the
    common-mode current the tail lets through.  What is left is the imbalance.
    A common-mode input moves the pair's sources, and the halves' unequal gds
    turn that into output current: CMRR ≈ gm1/|gds2 − gds1|, 60.4 dB here.
    ngspice measured 61.4 dB, and 61.3 dB with a cascode tail; the closed form
    gm1/(2·gd_tail) read 50.8 and 107.9 dB for those two tails."""
    real, _ = _se_rejection_db(_OTA5, _ota5_params(4.55e-7), [], ("in1", "in2"), "out")
    ideal, _ = _se_rejection_db(_OTA5, _ota5_params(0.0), [], ("in1", "in2"), "out")
    assert real == pytest.approx(20 * math.log10(1.94e-4 / (6.34e-7 - 4.44e-7)), abs=1.5)
    assert real == pytest.approx(61.4, abs=1.0)
    assert ideal == pytest.approx(real, abs=0.5)


def test_se_rejection_is_none_without_the_output_or_a_solution():
    mosfets = _pair("nmos", "d1", "out", "tail")
    params = {d.ref: (1e-4, 0.0, 0.0) for d in mosfets}
    assert _se_rejection_db(mosfets, params, [], ("in1", "in2"), "nowhere") == (None, None)
    # No tail and no loads: nothing ties the nodes down, the network is singular.
    assert _se_rejection_db(mosfets, params, [], ("in1", "in2"), "out") == (None, None)


def test_evaluate_metrics_reports_the_rejection_it_is_given():
    """The (CMRR, PSRR+) reading is reported as given; an entry that is
    ``None`` is left out, and a withheld operating point reports neither."""
    chain = _chain((1e-3, 1e6), (2e-3, 5e5), cc_pf=2.0)
    m = evaluate_metrics(chain, _spec(), rejection=(83.0, 91.0))[0]
    assert (m["cmrr_db"], m["psrr_db"]) == (83.0, 91.0)
    cmrr_only = evaluate_metrics(chain, _spec(), rejection=(83.0, None))[0]
    assert cmrr_only["cmrr_db"] == 83.0 and "psrr_db" not in cmrr_only
    withheld = evaluate_metrics(chain, _spec(), rejection=(83.0, 91.0),
                                gain_measurable=False)[0]
    assert "cmrr_db" not in withheld and "psrr_db" not in withheld


def test_closed_form_rejection_divides_each_gm_by_its_conductance():
    """CMRR is the pair's gm against the tail's conductance, PSRR+ the second
    stage's against its load's; without a conductance there is no reading."""
    chain = _chain((1e-3, 1e6), (2e-3, 5e5), cc_pf=2.0)
    cmrr, psrr = _closed_form_rejection_db(chain, 1e-7, 1e-6)
    assert cmrr == pytest.approx(closed_forms.cmrr_db(1e-3, 1e-7))
    assert psrr == pytest.approx(closed_forms.psrr_db_approx(2e-3, 1e-6))
    assert _closed_form_rejection_db(chain, 0.0, 0.0) == (None, None)


# A telescopic cascode stacks a same-type cascode on each pair drain; a folded
# one hangs an opposite-type cascode there; a mirror sources from the rail.
_NPAIR = _pair("nmos", "d1", "d2", "tail")
_TELESCOPIC = [Device("mc1", "nmos", {"d": "x1", "g": "b1", "s": "d1", "b": "gnd!"}),
               Device("mc2", "nmos", {"d": "out", "g": "b1", "s": "d2", "b": "gnd!"})]
_FOLDED = [Device("mc1", "pmos", {"d": "x1", "g": "b1", "s": "d1", "b": "vdd!"}),
           Device("mc2", "pmos", {"d": "out", "g": "b1", "s": "d2", "b": "vdd!"})]
_MIRROR = [Device("ml1", "pmos", {"d": "d1", "g": "d1", "s": "vdd!", "b": "vdd!"}),
           Device("ml2", "pmos", {"d": "d2", "g": "d1", "s": "vdd!", "b": "vdd!"})]


@pytest.mark.parametrize("load,telescopic", [
    (_TELESCOPIC, True), (_FOLDED, False), (_MIRROR, False), ([], False)])
def test_telescopic_cascode_load_is_a_same_type_cascode_on_the_pair_drain(load, telescopic):
    assert telescopic_cascode_load(_NPAIR, load) is telescopic


def _sized_build(monkeypatch, template, variants):
    """``(metrics, chain, args, kwargs)`` of a GF180 sizing: the chain the
    evaluator built, and what it called ``build_stage_chain`` with --
    ``(view, sizing, model, spec)`` and the keyword arguments."""
    import circuitgenome.sizer.opamp.gmid.evaluate as evaluate
    from circuitgenome.recognizer import assign_slots, parse, recognize
    from circuitgenome.sizer import load_tech, size_circuit
    from circuitgenome.synthesizer.loader import load_modules, load_topologies
    from circuitgenome.synthesizer.netlist import to_flat_spice
    from circuitgenome.synthesizer.synthesizer import enumerate_circuits

    built = []
    real = evaluate.build_stage_chain

    def record(*args, **kwargs):
        built.append((real(*args, **kwargs), args, kwargs))
        return built[-1][0]
    monkeypatch.setattr(evaluate, "build_stage_chain", record)
    topo = next(t for t in load_topologies() if t.name == template)
    circ = next(c for c in enumerate_circuits(topo, load_modules())
                if all(c.variant_map.get(k) and c.variant_map[k].name == v
                       for k, v in variants.items()))
    parsed = parse(to_flat_spice(circ))
    sr = recognize(parsed)
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=50,
                      gbw_min_hz=1e6, phase_margin_min_deg=55)
    result = size_circuit(parsed, sr, assign_slots(sr, topo), topo,
                          load_tech("gf180mcu"), spec)
    return (result.metrics, *built[-1])


def _sized_chain(monkeypatch, template, variants):
    """``(metrics, chain)`` of a GF180 sizing, the chain the evaluator built."""
    return _sized_build(monkeypatch, template, variants)[:2]


@pytest.mark.parametrize("template,load", [
    ("one_stage_opamp", "telescopic_cascode_load_pmos"),
    ("one_stage_opamp", "telescopic_cascode_load_wideswing_nmos"),
    ("two_stage_opamp_single_ended", "telescopic_cascode_load_wideswing_pmos"),
])
def test_telescopic_load_keeps_the_closed_forms(monkeypatch, template, load):
    """The nodal solve cannot see the ~1 mV drain imbalance that sets a
    telescopic cascode's rejection floor and over-predicts it (CMRR +47 dB,
    PSRR+ +19 dB median on GF180), so these keep the under-predicting closed
    forms until the level estimate can (issue #290)."""
    m, chain, (view, sizing, model, spec), kw = _sized_build(
        monkeypatch, template, {"load": load})
    assert not reports_nodal_rejection(view.slot_transistors)
    gd_tail, gd_output_load = closed_form_conductances(
        view, sizing, model, spec, gd_load_r=kw["gd_load_r"],
        resistor_ohms=kw["resistor_ohms"], bias_aware=kw["bias_aware"])
    assert gd_tail > 0 and gd_output_load > 0
    assert (m["cmrr_db"], m["psrr_db"]) == pytest.approx(
        _closed_form_rejection_db(chain, gd_tail, gd_output_load))


def test_mirror_load_gets_the_nodal_rejection(monkeypatch):
    m, _, (view, sizing, model, spec), kw = _sized_build(
        monkeypatch, "one_stage_opamp", {
            "input_pair": "differential_pair_pmos", "load": "active_load_nmos",
            "tail_current": "current_mirror_tail_pmos"})
    assert reports_nodal_rejection(view.slot_transistors)
    assert (m["cmrr_db"], m["psrr_db"]) == circuit_rejection_db(
        view, [d for d, _slot in view.all_transistors.values()],
        view.slot_transistors["input_pair"], sizing, model, spec,
        kw["resistor_ohms"], kw["gd_load_r"])


def test_degeneration_scales_the_input_pair_only(monkeypatch):
    """A source-degeneration resistor leaves ``gm1_factor`` of the pair's gm
    and touches no other stage."""
    from circuitgenome.sizer.opamp.physics.extract.stage_chain import build_stage_chain
    _, _, args, kw = _sized_build(monkeypatch, "two_stage_opamp_single_ended", {})
    bare = build_stage_chain(*args, **{**kw, "gm1_factor": 1.0})
    half = build_stage_chain(*args, **{**kw, "gm1_factor": 0.5})
    assert half.stages[0].gm == pytest.approx(0.5 * bare.stages[0].gm)
    assert half.stages[1] == bare.stages[1]


def test_output_loading_lowers_the_last_stage_rout(monkeypatch):
    """A resistive-sense CMFB averager loads the output node: the last gain
    stage's rout drops to its parallel with ``1/gd_out_extra``."""
    from circuitgenome.sizer.opamp.physics.extract.stage_chain import build_stage_chain
    _, _, args, kw = _sized_build(monkeypatch, "two_stage_opamp_fully_differential", {})
    bare = build_stage_chain(*args, **{**kw, "gd_out_extra": 0.0})
    loaded = build_stage_chain(*args, **{**kw, "gd_out_extra": 1e-6})
    assert loaded.stages[0] == bare.stages[0]
    assert loaded.stages[1].rout == pytest.approx(
        1.0 / (1.0 / bare.stages[1].rout + 1e-6))


def test_output_loading_behind_a_buffer_loads_the_follower(monkeypatch):
    """Behind an output follower the averager sits on the follower's output
    (#544): the gain stage's rout is untouched, and the conductance joins the
    follower's."""
    from circuitgenome.sizer.opamp.physics.extract.stage_chain import build_stage_chain
    _, _, args, kw = _sized_build(
        monkeypatch, "two_stage_opamp_buffered_fully_differential", {})
    bare = build_stage_chain(*args, **{**kw, "gd_out_extra": 0.0})
    loaded = build_stage_chain(*args, **{**kw, "gd_out_extra": 1e-6})
    assert loaded.stages == bare.stages
    assert loaded.output_buffer.g == pytest.approx(bare.output_buffer.g + 1e-6)


_MIRROR_PAIR = {"input_pair": "differential_pair_pmos", "load": "active_load_nmos",
                "tail_current": "current_mirror_tail_pmos",
                "compensation": "miller_cap"}


def test_a_cascoded_stage_is_read_at_its_cascodes_drain(monkeypatch):
    """Issue #544: the cascode multiplies the stage's output resistance (eight
    times here, with the cascode at the shortest length), puts a pole on its
    transconductance, and takes the signal device's gate-drain capacitance
    off the Miller cap."""
    two_stage = "two_stage_opamp_single_ended"
    _, plain = _sized_chain(monkeypatch, two_stage, {
        **_MIRROR_PAIR, "second_stage": "common_source_nmos"})
    m, cascoded = _sized_chain(monkeypatch, two_stage, {
        **_MIRROR_PAIR, "second_stage": "cascode_common_source_nmos"})
    assert cascoded.stages[0].rout == pytest.approx(plain.stages[0].rout, rel=0.01)
    assert cascoded.stages[1].gm == pytest.approx(plain.stages[1].gm, rel=0.05)
    assert cascoded.stages[1].rout > 5 * plain.stages[1].rout
    assert plain.stages[1].pole_hz is None and plain.miller_cgd_f > 0.0
    assert cascoded.stages[1].pole_hz > 50 * m["gbw_hz"]
    assert cascoded.miller_cgd_f == 0.0


def test_docs_gmid_sizing_flow_cascoded_stage(monkeypatch):
    """The worked example of docs/theory/gmid_sizing_flow.rst, "A cascoded
    gain stage": the plain and the cascoded second stage of one op-amp."""
    two_stage = "two_stage_opamp_single_ended"
    plain_m, plain = _sized_chain(monkeypatch, two_stage, {
        **_MIRROR_PAIR, "second_stage": "common_source_nmos"})
    m, chain, (_view, sizing, _model, _spec_), _ = _sized_build(monkeypatch, two_stage, {
        **_MIRROR_PAIR, "second_stage": "cascode_common_source_nmos"})

    def stage_gain_db(stage):
        return 20 * math.log10(stage.gm * stage.rout)
    assert plain.stages[1].rout == pytest.approx(0.40e6, rel=0.02)
    assert stage_gain_db(plain.stages[1]) == pytest.approx(44.4, abs=0.2)
    assert plain_m["gain_db"] == pytest.approx(81.3, abs=0.1)
    cascode = sizing["mn2_second_stage"]
    assert (cascode.w_um, cascode.l_um) == pytest.approx((3.6, 0.28))
    assert chain.stages[1].rout == pytest.approx(3.2e6, rel=0.02)
    assert stage_gain_db(chain.stages[1]) == pytest.approx(62.7, abs=0.2)
    assert m["gain_db"] == pytest.approx(99.6, abs=0.1)
    assert chain.stages[1].pole_hz == pytest.approx(5.3e9, rel=0.02)
    assert m["gbw_hz"] == pytest.approx(6.8e6, rel=0.01)
    assert (plain_m["phase_margin_deg"], m["phase_margin_deg"]) == pytest.approx(
        (55.6, 55.6), abs=0.05)


def test_a_cascodes_pole_falls_as_its_signal_device_widens(monkeypatch):
    """Issue #544: at twice the gm the signal device is wider and puts more
    capacitance on the cascode's node, so the pole is lower; at its sized gm
    the function returns the chain's own pole."""
    from circuitgenome.sizer.opamp.physics.extract.stage_chain import cascode_pole_of_gm
    _, chain, (view, sizing, model, _spec_), _ = _sized_build(
        monkeypatch, "two_stage_opamp_single_ended",
        {**_MIRROR_PAIR, "second_stage": "cascode_common_source_nmos"})
    devs = {d.ref: d for d in view.slot_transistors["second_stage"]}
    signal, cascode = devs["mn1_second_stage"], devs["mn2_second_stage"]
    pole_of_gm = cascode_pole_of_gm(signal, cascode, model, sizing)
    gm = model.gm("nmos", sizing[signal.ref].w_um, sizing[signal.ref].l_um,
                  sizing[signal.ref].ids_a)
    assert pole_of_gm(gm) == pytest.approx(chain.stages[1].pole_hz, rel=0.02)
    assert pole_of_gm(2 * gm) < 0.8 * pole_of_gm(gm)
    assert cascode_pole_of_gm(signal, None, model, sizing) is None


def test_a_predicted_oscillation_makes_the_sizing_infeasible():
    """The open-loop model reports exactly 0° for a right-half-plane pole
    (#544); any other margin, or none, passes."""
    from circuitgenome.sizer.opamp.gmid.pipeline import check_loop_stability
    warnings, feasible = check_loop_stability({"phase_margin_deg": 0.0})
    assert not feasible and "right-half-plane pole" in warnings[0]
    assert check_loop_stability({"phase_margin_deg": 12.0}) == ([], True)
    assert check_loop_stability({"gain_db": 80.0}) == ([], True)


def test_a_resistor_tail_stands_in_only_without_a_transistor_tail(monkeypatch):
    """A resistor tail and a transistor tail are mutually exclusive: the
    resistor's 1/R sets the closed-form CMRR only when the circuit has no
    tail device."""
    fd = "two_stage_opamp_fully_differential"
    _, chain, args, _ = _sized_build(
        monkeypatch, fd, {"tail_current": "current_mirror_tail_pmos"})
    assert rejection_db(*args, chain, gd_tail_override=1e-3) == rejection_db(*args, chain)
    _, chain, args, _ = _sized_build(
        monkeypatch, fd, {"tail_current": "resistor_tail_vdd"})
    assert rejection_db(*args, chain)[0] is None
    assert rejection_db(*args, chain, gd_tail_override=1e-6)[0] == pytest.approx(
        closed_forms.cmrr_db(chain.stages[0].gm, 1e-6))


@pytest.mark.parametrize("template,variants,share", [
    ("one_stage_opamp", {"load": "active_load_nmos"}, 1.0),
    ("one_stage_opamp", {"load": "resistor_load_gnd"}, 0.5),
    ("two_stage_opamp_fully_differential", {}, 0.5),
])
def test_first_stage_ids_is_the_tail_current_the_pair_can_steer(
        monkeypatch, template, variants, share):
    """The input pair slews its output node with the part of its 20 µA tail
    it can steer there: all of it when a mirror load collects both halves,
    half of it without a mirror or per side of a fully-differential pair."""
    _, chain = _sized_chain(monkeypatch, template, variants)
    assert chain.stages[0].ids == pytest.approx(share * 20e-6)


def test_the_mirror_pole_is_read_off_the_stage_the_compensation_names():
    """One current mirror enters a chain's phase margin: a single-stage OTA's
    load, and on a compensated chain the scheme's non-inverting stage -- the
    second under nested Miller, the third under reversed nested Miller, and
    none on a two-stage chain, where every stage inverts."""
    from circuitgenome.sizer.opamp.physics.extract.stage_chain import _mirror_stage_devices
    load, second, third = [_mos("ml", "vdd!")], [_mos("m2", "gnd!")], [_mos("m3", "gnd!")]
    slots = {"load": load}
    assert _mirror_stage_devices(slots, [], compensation.TWO_STAGE_MILLER) is load
    assert _mirror_stage_devices(slots, [second], compensation.TWO_STAGE_MILLER) == []
    assert _mirror_stage_devices(slots, [second, third],
                                 compensation.NESTED_MILLER) is second
    assert _mirror_stage_devices(slots, [second, third],
                                 compensation.REVERSED_NESTED_MILLER) is third


@pytest.mark.parametrize("template,variants,placed", [
    ("one_stage_opamp", {"load": "active_load_nmos"}, True),
    ("two_stage_opamp_single_ended", {"load": "active_load_nmos"}, False),
    ("three_stage_opamp_nmc_single_ended", {}, True),
    ("three_stage_opamp_rnmc_single_ended", {}, True),
])
def test_a_sized_chain_carries_only_the_mirror_pole_it_reads(
        monkeypatch, template, variants, placed):
    """A two-stage chain carries no mirror pole even over a mirror load: its
    stages both invert, so its phase margin reads none."""
    _, chain = _sized_chain(monkeypatch, template, variants)
    assert (chain.mirror_pole_hz is not None) == placed


# --------------------------------------------------------------------------- #
# Quiescent supply current: KCL at the positive rail (issue #285)
# --------------------------------------------------------------------------- #
def _ids(ref, ids):
    return TransistorSizing(ref=ref, w_um=1.0, l_um=1.0, ids_a=ids,
                            vgs_v=0.8, vds_sat_v=0.2)


def _supply_view(slots, resistors=None):
    return CircuitView(
        slot_transistors=slots, slot_resistors=resistors or {},
        all_transistors={d.ref: (d, sl) for sl, devs in slots.items() for d in devs})


def test_a_bias_leg_is_one_branch_and_the_reference_stays_off_chip():
    """An NMOS+PMOS leg carries one current, even when its PMOS diode is the
    tail mirror's and so sits in two slots; the reference diode is fed by the
    external Iref, not by vdd!."""
    tail_diode = _dev("m1_tail", "pmos", "net_bias7", "net_bias7", "vdd!")
    slots = {
        "tail_current": [tail_diode,
                         _dev("m2_tail", "pmos", "net_tail", "net_bias7", "vdd!")],
        "bias_gen": [_dev("mnref", "nmos", "ibias", "ibias", "gnd!"),
                     _dev("mn7", "nmos", "net_bias7", "ibias", "gnd!"),
                     tail_diode],
    }
    sizing = {r: _ids(r, 20e-6) for r in ("m1_tail", "m2_tail", "mnref", "mn7")}
    assert sum(vdd_supply_currents(_supply_view(slots), sizing)) == pytest.approx(40e-6)


def test_every_branch_into_vdd_counts_whatever_its_slot():
    """Both branches of a non-inverting stage, a CMFB device draining on
    vdd!, and an NMOS follower's drain all draw from the positive rail."""
    slots = {
        "third_stage": [_dev("mn1", "nmos", "nmir", "mid", "gnd!"),
                        _dev("mp1", "pmos", "nmir", "nmir", "vdd!"),
                        _dev("mp2", "pmos", "out", "nmir", "vdd!"),
                        _dev("mn2", "nmos", "out", "net_bias6", "gnd!")],
        "cmfb": [_dev("m2_cmfb", "nmos", "vdd!", "sense", "cmfb_tail")],
        "output_stage": [_dev("mn_f", "nmos", "vdd!", "amp", "out2")],
    }
    sizing = {"mn1": _ids("mn1", 100e-6), "mp1": _ids("mp1", 100e-6),
              "mp2": _ids("mp2", -100e-6), "mn2": _ids("mn2", 100e-6),
              "m2_cmfb": _ids("m2_cmfb", 10e-6), "mn_f": _ids("mn_f", 20e-6)}
    assert sum(vdd_supply_currents(_supply_view(slots), sizing)) == pytest.approx(230e-6)


def test_a_resistor_on_vdd_carries_the_channels_on_its_far_node():
    """A resistor tail on vdd! feeds both pair sources; a load resistor to
    gnd! draws nothing from vdd!."""
    slots = {"input_pair": [_dev("m1", "pmos", "o1", "in1", "net_tail"),
                            _dev("m2", "pmos", "o2", "in2", "net_tail")]}
    resistors = {"tail_current": [_res("r_tail", "vdd!", "net_tail")],
                 "load": [_res("r1", "o1", "gnd!"), _res("r2", "o2", "gnd!")]}
    sizing = {"m1": _ids("m1", 10e-6), "m2": _ids("m2", 10e-6)}
    currents = vdd_supply_currents(_supply_view(slots, resistors), sizing)
    assert sum(currents) == pytest.approx(20e-6)


def test_a_resistor_tail_reaches_a_degenerated_pair_through_its_resistors():
    """No channel ends on a degenerated pair's tail node: the tail resistor's
    current is that of the devices beyond the degeneration resistors."""
    slots = {"input_pair": [_dev("m1", "pmos", "o1", "in1", "s1"),
                            _dev("m2", "pmos", "o2", "in2", "s2")]}
    resistors = {"input_pair": [_res("rd1", "s1", "net_tail"),
                                _res("rd2", "net_tail", "s2")],
                 "tail_current": [_res("r_tail", "vdd!", "net_tail")]}
    sizing = {"m1": _ids("m1", 10e-6), "m2": _ids("m2", 10e-6)}
    currents = vdd_supply_currents(_supply_view(slots, resistors), sizing)
    assert sum(currents) == pytest.approx(20e-6)
