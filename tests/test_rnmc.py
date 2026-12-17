"""Reversed-nested-Miller (RNMC) compensation: stability, PM model, sizing.

The numbers are the frozen ptm45 FD fixture's (``_FD_THREE_STAGE_NETLIST`` in
``test_spice_sim.py``): Cc1 = 0.5 pF, Cc2 = 0.125 pF, CL = 2 pF, the input
pair at gm1 ≈ 169 µS after bias repair, the second stage at its minimum width
(gm2 ≈ 0.23 mS) and the third stage at its ceiling (gm3 ≈ 1.73 mS) with a
~160 fF input gate on the second-stage output.  SPICE measured that sizing
with a right-half-plane response; raising gm2 to 0.72 mS alone left gain
coming back above 0 dB after the phase passed −180°.
"""
import math
from dataclasses import replace

import numpy as np
import pytest

from circuitgenome.sizer import SizingSpec
from circuitgenome.sizer.network import frequency_response, nodal
from circuitgenome.sizer.opamp.physics.loop import (
    compensation,
    open_loop_response as olr,
    rnmc,
)
from circuitgenome.sizer.opamp.physics.evaluate import closed_forms
from circuitgenome.sizer.opamp.physics.evaluate.metrics import evaluate_metrics
from circuitgenome.sizer.opamp.physics.extract.stage_chain import Stage, StageChain

CC1, CC2, CL = 0.5e-12, 0.125e-12, 2e-12
CAPS = (CC1, CC2, CL)
GM1, GM3, C2 = 169e-6, 1.73e-3, 160e-15
G = (5e-7, 1.5e-5, 3.7e-5)
C_NODES = (1e-15, C2, 0.0)
MIRROR = dict(mirror_pole_hz=840e6)


def loop(gm1, gm2, gm3, c=(0.0, 0.0, 0.0), g=(0.0, 0.0, 0.0)):
    """The RNMC loop's three stages from per-stage gm, output-node
    capacitance ``c`` and output conductance ``g``."""
    return tuple(olr.SmallSignalStage(*x) for x in zip((gm1, gm2, gm3), g, c))


def response(stages, cc1_f, cc2_f, cl_f, *, comp_r=(0.0, 0.0), **kw):
    """The RNMC open-loop response of one half; ``comp_r`` is its ``(R1, R2)``
    in series with ``Cc1`` and ``Cc2``."""
    return olr.OpenLoopResponse(olr.REVERSED_NESTED_MILLER, stages, (cc1_f, cc2_f),
                                cl_f, comp_r=(comp_r,), **kw)


# --------------------------------------------------------------------------- #
# Stability condition gm3 < gm2·(1 + CL/Cc1)
# --------------------------------------------------------------------------- #
def damping(gm2, gm3, c2_f=0.0):
    """Open-loop-model damping of the bare loop: no mirror, buffer or conductances."""
    return response(loop(GM1, gm2, gm3, c=(0.0, c2_f, 0.0)), *CAPS).damping


def test_fixture_sizing_violates_the_stability_condition():
    """gm3 ≈ 7.5·gm2 > 5·gm2 at Cc1 = CL/4: the pole pair is in the RHP."""
    assert GM3 > 0.23e-3 * (1 + CL / CC1)
    assert damping(0.23e-3, GM3, C2) < 0


def test_stability_boundary_is_one_plus_cl_over_cc1():
    gm2 = 1e-3
    assert damping(gm2, 4.99e-3) > 0
    assert damping(gm2, 5.01e-3) < 0


def test_min_gm2_hits_the_damping_target_exactly():
    """The closed form agrees with the open-loop model on the bare loop."""
    gm2 = compensation.rnmc_min_gm2_for_damping(GM3, CC1, CC2, CL, C2, zeta_target=0.7)
    assert damping(gm2, GM3, C2) == pytest.approx(0.7, abs=1e-6)
    # Damping needs more than bare stability.
    assert gm2 > GM3 * CC1 / (CL + CC1)


def test_second_stage_output_parasitic_raises_the_gm2_floor():
    """The third stage's input gate on the Cc2 node slows the inner pair."""
    assert (compensation.rnmc_min_gm2_for_damping(GM3, CC1, CC2, CL, C2)
            > compensation.rnmc_min_gm2_for_damping(GM3, CC1, CC2, CL, 0.0))


def test_docs_compensation_design_rules():
    """The numbers in ``docs/theory/compensation_design_rules.rst``."""
    gm3, caps = 1e-3, (2e-12, 1e-12, 8e-12)
    cc1, _cc2, cl = caps

    def score(gm1, gm2, c=(0.0, 0.0, 0.0), g=(0.0, 0.0, 0.0), r1=0.0):
        stages = loop(gm1, gm2, gm3, c, g)
        return (response(stages, *caps, comp_r=(r1, 0.0)).damping,
                response(stages, *caps, comp_r=(r1, 0.0)).phase_margin_deg)

    # Section 2: the gm2 floor.
    floor = compensation.rnmc_min_gm2_for_damping(gm3, *caps)
    floor_c2 = compensation.rnmc_min_gm2_for_damping(gm3, *caps, c2_f=0.5e-12)
    assert floor == pytest.approx(0.987e-3, rel=1e-3)
    assert floor_c2 == pytest.approx(1.51e-3, rel=1e-3)
    for gm2, zeta, pm in ((0.1e-3, -0.28, 0.0), (0.4e-3, 0.28, 82.7),
                          (floor, 0.70, 82.8)):
        assert score(50e-6, gm2) == (pytest.approx(zeta, abs=0.005),
                                     pytest.approx(pm, abs=0.06))

    # Section 3: the nulling resistor, two-stage then RNMC.
    null = compensation.nulling_resistor_ohm(cc1, 0.0, gm3)
    cancel = compensation.nulling_resistor_ohm(cc1, cl, gm3)
    assert (null, cancel) == (pytest.approx(1e3), pytest.approx(5e3))
    two_stage = (olr.SmallSignalStage(0.1e-3, 0.0, 0.1e-12),
                 olr.SmallSignalStage(gm3, 0.0, 0.0))
    for r, pm in ((0.0, 63.0), (null, 68.4), (cancel, 88.6)):
        assert olr.OpenLoopResponse(olr.TWO_STAGE_MILLER, two_stage, (cc1,), cl,
                                    comp_r=((r,),)).phase_margin_deg == \
            pytest.approx(pm, abs=0.06)
    left_over_hz = 1 / (2 * math.pi * cancel * 0.1e-12)
    crossing_hz = 0.1e-3 / (2 * math.pi * cc1)
    assert (left_over_hz, crossing_hz) == (pytest.approx(318e6, rel=1e-3),
                                           pytest.approx(7.96e6, rel=1e-3))
    assert 90 - math.degrees(math.atan(crossing_hz / left_over_hz)) == \
        pytest.approx(88.6, abs=0.06)
    for r, zeta, pm in ((0.0, 0.70, 59.6), (null, 0.51, 64.8), (cancel, 0.30, 3.9)):
        assert score(0.2e-3, floor_c2, (0.1e-12, 0.5e-12, 0.0), (1e-6, 1e-5, 1e-5),
                     r) == (pytest.approx(zeta, abs=0.005), pytest.approx(pm, abs=0.06))


def test_docs_open_loop_model():
    """The numbers in ``docs/theory/open_loop_model.rst``."""
    mhz = 1e6

    def readings(response_):
        return response_.gbw_hz, response_.phase_margin_deg, response_.damping

    def approx(gbw_mhz, pm, zeta):
        return (pytest.approx(gbw_mhz * mhz, rel=2e-4), pytest.approx(pm, abs=0.06),
                pytest.approx(zeta, abs=0.005))

    # Step 1: the scheme rows.
    assert (olr.TWO_STAGE_MILLER.inverting, olr.TWO_STAGE_MILLER.cap_nodes) == \
        ((True,), ((0, 1),))
    assert (olr.NESTED_MILLER.inverting, olr.NESTED_MILLER.cap_nodes) == \
        ((False, True), ((0, 2), (1, 2)))
    assert (olr.REVERSED_NESTED_MILLER.inverting,
            olr.REVERSED_NESTED_MILLER.cap_nodes) == ((True, False), ((0, 2), (0, 1)))

    # Step 2: Kirchhoff's current law by hand, two conductances and 1 mA.
    net = nodal.Network()
    node0, node1 = net.node(), net.node()
    net.conductance(node0, node1, 1e-3)
    net.conductance(node1, None, 1e-3)
    net._b[node0] = 1e-3
    assert net._g == [(0, 0, 1e-3), (1, 1, 1e-3), (0, 1, -1e-3), (1, 0, -1e-3),
                      (1, 1, 1e-3)]
    g_hand, _, b_hand = net.matrices()
    assert (g_hand * 1e3).ravel().tolist() == pytest.approx([1, -1, -1, 2])
    assert (b_hand * 1e3).tolist() == pytest.approx([1, 0])
    v0, v1 = np.linalg.solve(g_hand, b_hand)
    assert (v0, v1) == pytest.approx((2.0, 1.0))
    assert (1e-3 * (v1 - v0), 1e-3 * (v1 - 0.0)) == pytest.approx((-1e-3, 1e-3))
    without_cross_cells = np.diag(np.diag(g_hand))
    assert np.linalg.solve(without_cross_cells, b_hand).tolist() == pytest.approx([1, 0])

    # Steps 1 to 3: the two-stage example.
    gm1, gm2, cc, cl = 51.96e-6, 630e-6, 2.857e-12, 20e-12
    two_stage = (olr.SmallSignalStage(gm1, 0.5e-6), olr.SmallSignalStage(gm2, 10e-6))

    def miller(comp_r=None, cmfb=None, stages=two_stage):
        return olr.OpenLoopResponse(olr.TWO_STAGE_MILLER, stages, (cc,), cl,
                                    comp_r=comp_r, cmfb=cmfb)

    stage_gains = (gm1 / 0.5e-6, gm2 / 10e-6)
    assert stage_gains == pytest.approx((103.9, 63.0), rel=1e-3)
    dc_gain = stage_gains[0] * stage_gains[1]
    assert dc_gain == pytest.approx(6547, rel=1e-4)
    assert [20 * math.log10(x) for x in (1, 10, dc_gain)] == \
        pytest.approx([0.0, 20.0, 76.3], abs=0.05)

    bare = miller()
    assert np.linalg.solve(bare._G, bare._b).tolist() == \
        pytest.approx([-103.9, 6547], rel=1e-3)
    assert (bare._G * 1e6).ravel().tolist() == pytest.approx([0.5, 0.0, 630.0, 10.0])
    assert (bare._C * 1e12).ravel().tolist() == \
        pytest.approx([2.857, -2.857, -2.857, 22.857])
    assert (bare._b * 1e6).tolist() == pytest.approx([-51.96, 0.0])
    assert sorted(-bare._poles.real / (2 * math.pi)) == \
        pytest.approx([432.5, 5.124e6], rel=1e-3)
    assert readings(bare) == approx(2.543, 59.5, 1.0)
    assert gm1 / (2 * math.pi * cc) == pytest.approx(2.895e6, rel=1e-3)
    assert closed_forms.phase_margin_two_stage_deg(gm1, gm2, cc, cl) == pytest.approx(
        60.0, abs=0.06)
    assert bare.gbw_hz / (gm1 / (2 * math.pi * cc)) == pytest.approx(0.88, abs=0.005)
    zero_hz = gm2 / (2 * math.pi * cc)
    assert zero_hz == pytest.approx(35.1e6, rel=1e-3)
    assert [math.degrees(math.atan(bare.gbw_hz / f)) for f in (5.124e6, zero_hz)] == \
        pytest.approx([26.4, 4.1], abs=0.06)
    null = compensation.nulling_resistor_ohm(cc, cl, gm2)
    assert null == pytest.approx(12.7e3, rel=1e-3)
    assert len(miller(((null,),))._G) == 3
    assert readings(miller(((null,),))) == approx(2.842, 90.4, 1.0)

    # Step 3: a pole's time constant, one solve, and the sweep's range.
    def hz(rad_per_s):
        return rad_per_s / (2 * math.pi)

    assert 1 / (2 * math.pi * 432.5) == pytest.approx(0.37e-3, rel=1e-2)
    gain_1k, gain_100k = frequency_response.loop_gain(
        bare._G, bare._C, bare._b, bare._out, 2 * math.pi * np.array([1e3, 1e5]))
    assert (gain_1k.real, gain_1k.imag, abs(gain_1k)) == \
        pytest.approx((1031, -2386, 2599), rel=1e-3)
    assert [(20 * math.log10(abs(a)), math.degrees(math.atan2(a.imag, a.real)))
            for a in (gain_1k, gain_100k)] == \
        [pytest.approx(x, abs=0.06) for x in ((68.3, -66.6), (29.0, -91.0))]
    sweep_w = bare._sweep_points[0]
    assert (len(sweep_w), hz(sweep_w[0]), hz(sweep_w[-1])) == \
        (4000, pytest.approx(4.3, rel=1e-2), pytest.approx(512e6, rel=1e-3))
    assert sweep_w[1] / sweep_w[0] == pytest.approx(1.0047, abs=1e-4)

    # Near crossings: the ten-point example.
    ten_points = (np.array([5, 8, 10, 12, 15, 20, 28, 31, 34, 40.0]),
                  np.array([4.0, 1.0, -0.2, -1.5, -2.5, -1.2, -0.45, -0.40, -0.48, -3.0]),
                  np.array([-95, -100, -104, -110, -125, -150, -168, -171, -176, -185.0]))
    assert frequency_response.near_crossing_margins(ten_points, 9.0) == [12.0, 9.0, 4.0]

    # Numerical guards: the floored dominant pole is below test B's cut-off.
    lossless = miller(stages=(olr.SmallSignalStage(gm1), olr.SmallSignalStage(gm2)))
    fastest = hz(max(abs(p) for p in lossless._poles))
    slowest = hz(min(abs(p) for p in lossless._poles))
    assert fastest == pytest.approx(5.01e6, rel=1e-3)
    assert hz(1e-9 * gm1 * 1e-9 * gm2 / (gm2 * cc)) == pytest.approx(2.9e-12, rel=1e-2)
    assert np.finfo(float).eps * fastest == pytest.approx(1e-9, rel=0.15)
    assert 1e-12 * fastest == pytest.approx(5e-6, rel=1e-2)
    assert slowest < 1e-12 * fastest
    assert not nodal.has_rhp_pole(lossless._poles)
    assert readings(lossless) == approx(2.581, 58.6, 1.0)

    # When C cannot be inverted: rows n1 and the junction, then 5 fF on n1.
    with_resistor = miller(((null,),))
    assert (with_resistor._C[0] == -with_resistor._C[2]).all()
    with pytest.raises(np.linalg.LinAlgError):
        np.linalg.solve(with_resistor._C, with_resistor._G)
    assert sorted(-hz(with_resistor._poles.real)) == \
        pytest.approx([432.5, 5.09e6], rel=1e-3)
    with_c1 = miller(((null,),), stages=(olr.SmallSignalStage(gm1, 0.5e-6, 5e-15),
                                         two_stage[1]))
    assert sorted(-hz(with_c1._poles.real)) == \
        pytest.approx([432.5, 5.09e6, 2.52e9], rel=1e-3)
    assert hz(1 / (null * 5e-15)) == pytest.approx(2.5e9, rel=1e-2)
    both_resistors = response(loop(GM1, 1.5e-3, GM3, (0.0, C2, 0.0), G), *CAPS,
                              comp_r=(578.0, 578.0))
    assert np.linalg.cond(both_resistors._C) > 1e15
    assert np.finfo(float).eps / (2 * math.pi * cc * 1e-12 * fastest) == \
        pytest.approx(2.5, rel=2e-2)

    # What the optional parts add: 3 + 2 + 1 + 1 unknowns.
    full = response(loop(GM1, 1.5e-3, GM3, C_NODES, G), *CAPS, comp_r=(578.0, 578.0),
                    buffer=olr.Buffer(2e-3, 50e-15, 1e-4), **MIRROR)
    assert len(full._G) == 7

    # Worked examples: one RNMC amplifier, gm2 varied.
    def rnmc_example(gm2_, g=G):
        return response(loop(GM1, gm2_, GM3, C_NODES, g), *CAPS)

    def crossings(response_):
        return [(w / (2 * math.pi), pm) for w, pm in response_._zero_db_crossings]

    assert readings(rnmc_example(1.5e-3)) == approx(55.29, 82.2, 0.29)
    ringing = rnmc_example(0.6e-3)
    assert readings(ringing) == approx(59.97, -44.7, 0.13)
    assert crossings(ringing) == [
        (pytest.approx(f * mhz, rel=1e-3), pytest.approx(pm, abs=0.06))
        for f, pm in ((60.0, 80.7), (163.8, 46.0), (214.5, -44.7))]
    unstable = rnmc_example(0.25e-3)
    assert (unstable.gbw_hz, unstable.phase_margin_deg) == \
        (pytest.approx(156.1 * mhz, rel=1e-3), 0.0)
    assert unstable.damping == pytest.approx(-0.007, abs=0.0005)
    for gm2_, pair_mhz in ((1.5e-3, (-91.7, 300.0)), (0.6e-3, (-25.0, 197.0)),
                           (0.25e-3, (0.92, 128.0))):
        pole = max(rnmc_example(gm2_)._poles, key=lambda p: p.imag) / (2 * math.pi * mhz)
        assert (pole.real, pole.imag) == pytest.approx(pair_mhz, rel=5e-3)
    weak = rnmc_example(1.5e-3, g=(1e-3,) * 3)
    assert 20 * math.log10(GM1 * 1.5e-3 * GM3 / 1e-9) == pytest.approx(-7.2, abs=0.05)
    assert readings(weak) == (None, None, 1.0)

    # Fully-differential amplifiers.
    cmfb = (50e-6, 20e6)
    matched, mismatched = ((0.0,), (0.0,)), ((0.0,), (null,))
    assert readings(miller(matched)) == readings(bare)
    assert readings(miller(matched, cmfb)) == approx(2.543, 59.5, 0.53)
    assert readings(miller(mismatched)) == approx(2.588, 75.6, 1.0)
    assert readings(miller(mismatched, cmfb)) == approx(2.612, 71.4, 0.76)
    cmfb_unstable = miller(matched, (500e-6, 0.5e6))
    assert (cmfb_unstable.gbw_hz, cmfb_unstable.phase_margin_deg) == \
        (pytest.approx(2.543 * mhz, rel=2e-4), 0.0)


# --------------------------------------------------------------------------- #
# Open-loop-model phase margin
# --------------------------------------------------------------------------- #
def test_rhp_inner_pair_reports_zero_margin():
    """The fixture's as-built sizing: the old formula said ~59°, SPICE said RHP."""
    assert closed_forms.phase_margin_three_stage_deg(GM1, 0.23e-3, GM3, CC1, CC2, CL) > 55
    assert response(loop(GM1, 0.23e-3, GM3, C_NODES, G), *CAPS,
                   **MIRROR).phase_margin_deg == 0.0


def test_round_off_on_the_dominant_pole_is_not_a_rhp_pole():
    """With no output conductances the loop's DC gain is ~1e27, so its
    dominant pole (~4e-20 rad/s) sits 27 decades below the fastest one, far
    below what the eigensolver resolves beside it: it comes back as ±1e-17
    rad/s with a sign set by round-off (+6e-17 at gm2 = 10 mS on one
    LAPACK build), which used to read as an RHP pole and a 0° margin.  A
    real RHP pole, or a complex pair, still counts."""
    noise = [complex(6e-17, 0), complex(-1.76e9, 0), complex(-2.27e10, 0)]
    assert not nodal.has_rhp_pole(noise)
    assert nodal.has_rhp_pole([complex(1e3, 0), complex(-1e9, 0)])
    assert nodal.has_rhp_pole([complex(-1e3, 0), complex(2e8, 9e8),
                             complex(2e8, -9e8)])
    for gm2 in (10e-3, 11.5e-3, 13.225e-3):
        assert response(loop(20e-6, gm2, 1e-3), *CAPS).phase_margin_deg > 85


def test_a_node_without_capacitance_leaves_the_slow_poles_exact():
    """A series resistor with no capacitance on the node its cap hangs from
    leaves ``C`` singular (#308).  Padding every node with a tiny capacitance
    made a pole at ~1e16 Hz, beside which the slow poles came back as
    round-off: a positive one read as unstable (PM 0.0 at 10 Ω and 100 Ω on
    one macOS build, at 1 Ω and 50 Ω on one Linux build).  The poles must be
    the circuit's own at every resistor, the same as with 5 fF on that node.
    With resistors on both RNMC caps ``C`` is singular only to round-off, so
    it inverts, and the damping read ~0 where the circuit has 0.28."""
    gm1, gm2, cc, cl = 51.96e-6, 630e-6, 2.857e-12, 20e-12

    def miller(r_ohm, c1_f, g=(0.5e-6, 10e-6)):
        stages = (olr.SmallSignalStage(gm1, g[0], c1_f), olr.SmallSignalStage(gm2, g[1]))
        return olr.OpenLoopResponse(olr.TWO_STAGE_MILLER, stages, (cc,), cl,
                                    comp_r=((r_ohm,),))

    for r_ohm in (1.0, 10.0, 50.0, 100.0, 300.0, 1e3, 12.7e3):
        bare = miller(r_ohm, 0.0)
        assert sorted(-bare._poles.real / (2 * math.pi)) == \
            pytest.approx([432.5, 5.1e6], rel=1e-2)
        assert bare.phase_margin_deg == \
            pytest.approx(miller(r_ohm, 5e-15).phase_margin_deg, abs=0.1)
    assert not nodal.has_rhp_pole(miller(100.0, 0.0, g=(0.0, 0.0))._poles)

    def rnmc_example(c1_f):
        return response(loop(GM1, 1.5e-3, GM3, (c1_f, C2, 0.0), G), *CAPS,
                        comp_r=(578.0, 578.0))
    assert rnmc_example(0.0).damping == pytest.approx(rnmc_example(1e-15).damping,
                                                      abs=0.005)


def test_second_zero_db_crossing_is_a_negative_margin():
    """A lightly damped pair lifts the gain back above 0 dB past −180°."""
    stages = loop(GM1, 0.72e-3, GM3, C_NODES, G)
    assert response(stages, *CAPS, **MIRROR).damping > 0
    pm = response(stages, *CAPS, **MIRROR).phase_margin_deg
    assert pm < 0


def test_damped_design_has_a_sane_margin():
    """gm2 at its ceiling, gm3 capped: SPICE measured ~59° on this sizing."""
    pm = response(loop(GM1, 0.9e-3, 0.45e-3, (160e-15, 1.4e-15, 0.0), G),
                 *CAPS, **MIRROR).phase_margin_deg
    assert 50 < pm < 70


def test_far_nondominant_poles_approach_ninety_degrees():
    """With gm2, gm3 huge the loop is a pure integrator at crossover."""
    pm = response(loop(1e-5, 1.0, 1.0), *CAPS).phase_margin_deg
    assert pm == pytest.approx(90.0, abs=1.0)


def test_no_crossing_returns_none():
    """A loop whose DC gain is below 0 dB has no margin to report."""
    assert response(loop(1e-6, 1e-6, 1e-6, g=(1e-3,) * 3),
                    *CAPS).phase_margin_deg is None


def test_an_unstable_loop_under_zero_db_reads_zero():
    """A right-half-plane pair on a loop whose gain never reaches 0 dB reads
    0°, like any unstable loop."""
    stages = loop(1.1e-6, 9e-6, 2.8e-4, c=(2e-15, 14e-15, 97e-15),
                  g=(2.8e-5, 3.7e-6, 1.3e-4))
    caps = ((4.5e-12, 0.84e-12), 2.3e-12)
    rnmc_row = olr.REVERSED_NESTED_MILLER
    unstable = olr.OpenLoopResponse(rnmc_row, stages, *caps)
    assert unstable.gbw_hz is None and unstable.damping < 0
    assert unstable.phase_margin_deg == 0.0


_GF180 = loop(60e-6, 0.913e-3, 1.15e-3, (161e-15, 57.5e-15, 0.0),
              (1 / 1.33e6, 1 / 1.98e5, 1 / 1.18e5))
_GF180_CAPS = (1.25e-12, 0.9375e-12, 5e-12)
_GF180_KW = dict(mirror_pole_hz=512e6)
_GF180_FOLLOWER = olr.Buffer(0.3e-3, 19.9e-15, 1e-5)


@pytest.mark.parametrize("stages, caps, kw, zeta, pm", [
    pytest.param(loop(GM1, 1.5e-3, GM3, C_NODES, G), CAPS, {},
                 0.292159, 82.2304, id="no-mirror"),
    pytest.param(loop(GM1, 1.5e-3, GM3, C_NODES, G), CAPS, MIRROR,
                 0.125160, 82.2211, id="mirror-lightly-damped"),
    pytest.param(loop(GM1, 0.9e-3, 0.45e-3, (160e-15, 1.4e-15, 0.0), G), CAPS, MIRROR,
                 0.617125, 58.8968, id="mirror-damped"),
    pytest.param(loop(GM1, 0.72e-3, GM3, C_NODES, G), CAPS, MIRROR,
                 0.039044, -94.5424, id="second-crossing"),
    pytest.param(_GF180, _GF180_CAPS, _GF180_KW, 0.564310, 78.5515, id="gf180"),
    pytest.param(_GF180, _GF180_CAPS, dict(_GF180_KW, buffer=_GF180_FOLLOWER),
                 -0.216649, 0.0, id="gf180-buffered-rhp"),
])
def test_open_loop_model_values_are_pinned(stages, caps, kw, zeta, pm):
    """Damping and PM of the open-loop model on the fixtures, frozen so a change
    to how the model is solved cannot move them unnoticed."""
    assert response(stages, *caps, **kw).damping == pytest.approx(zeta, abs=1e-6)
    assert response(stages, *caps, **kw).phase_margin_deg == pytest.approx(pm, abs=1e-3)


def test_metrics_use_the_rnmc_model_for_rnmc_chains():
    stages = (Stage(GM1, 2e6), Stage(0.23e-3, 7e4), Stage(GM3, 3e4))
    spec = SizingSpec(vdd=1.0, vss=0.0, ibias=15e-6, cl=CL,
                      phase_margin_min_deg=60)
    loaded = tuple(replace(s, node_cap_f=c) for s, c in zip(stages, (1e-15, C2, 0.0)))
    kw = dict(cc_pf=0.5, cc2_pf=0.125)
    nmc = evaluate_metrics(StageChain(stages=stages, **kw,
                                      compensation_scheme="nested_miller"), spec)[0]
    rn = evaluate_metrics(StageChain(stages=loaded, **kw,
                                     compensation_scheme=compensation.REVERSED_NESTED_MILLER.name), spec)[0]
    assert nmc["phase_margin_deg"] > 55          # the optimistic two-pole model
    assert rn["phase_margin_deg"] == 0.0         # the RHP pair, reported honestly


# --------------------------------------------------------------------------- #
# stabilize_rnmc: raise gm2, then Cc2, cap gm3 last
# --------------------------------------------------------------------------- #
def test_stabilize_raises_gm2_first():
    """With headroom on gm2, only gm2 moves — Cc2 and gm3 are untouched."""
    start = rnmc.RnmcAmplifier(loop(20e-6, 0.23e-3, GM3, c=(0.0, C2, 0.0)),
                               (CC1, CC2), CL)
    candidate = rnmc.stabilize_rnmc(start, gm2_max=20e-3, phase_margin_min_deg=60)
    assert candidate.meets_targets
    assert candidate.gm2 > 0.23e-3
    assert candidate.cc2_f == CC2 and candidate.gm3 == GM3
    assert candidate.damping >= rnmc.DAMPING_TARGET - 1e-9
    assert candidate.phase_margin_deg >= 60


def test_stabilize_sees_a_cascode_pole_that_falls_as_gm2_rises():
    """Issue #544: more gm2 is a wider signal device, which loads the node of
    the cascode on it.  The search reads the pole at each gm2 it tries: a
    pole that stays fast gives the plain search's answer, and one that
    collapses as gm2 grows leaves no gm2 that meets the targets."""
    start = rnmc.RnmcAmplifier(loop(20e-6, 0.23e-3, GM3, c=(0.0, C2, 0.0)),
                               (CC1, CC2), CL)
    plain = rnmc.stabilize_rnmc(start, gm2_max=20e-3, phase_margin_min_deg=60)
    fast = rnmc.stabilize_rnmc(replace(start, pole2_of_gm2=lambda gm2: 1e12),
                               gm2_max=20e-3, phase_margin_min_deg=60)
    assert (fast.gm2, fast.cc2_f, fast.gm3) == pytest.approx(
        (plain.gm2, plain.cc2_f, plain.gm3))
    slow = rnmc.stabilize_rnmc(
        replace(start, pole2_of_gm2=lambda gm2: 1e6 * (0.23e-3 / gm2) ** 2),
        gm2_max=20e-3, phase_margin_min_deg=60)
    assert plain.meets_targets and not slow.meets_targets


def test_stabilize_leaves_a_stable_amplifier_alone():
    start = rnmc.RnmcAmplifier(loop(20e-6, 10e-3, 1e-3), (CC1, CC2), CL)
    candidate = rnmc.stabilize_rnmc(start, gm2_max=20e-3, phase_margin_min_deg=60)
    assert candidate.meets_targets
    assert (candidate.gm2, candidate.cc2_f, candidate.gm3) == (10e-3, CC2, 1e-3)


def test_stabilize_caps_gm3_only_when_gm2_and_cc2_run_out():
    """The fixture: gm2 ceiling 0.9 mS cannot damp gm3 = 1.73 mS at any Cc2."""
    start = rnmc.RnmcAmplifier(loop(GM1, 0.23e-3, GM3, C_NODES, G), (CC1, CC2), CL,
                               **MIRROR)
    candidate = rnmc.stabilize_rnmc(start, gm2_max=0.9e-3, gm3_min=0.45e-3,
                                    phase_margin_min_deg=60)
    assert candidate.gm2 == pytest.approx(0.9e-3)
    assert candidate.gm3 < GM3
    assert candidate.damping > 0
    assert candidate.phase_margin_deg is not None and candidate.phase_margin_deg > 45


def test_stabilize_returns_the_gm2_ceiling_when_it_passes():
    """Issue #314: the closed-form floor asks for more than the 277 µS
    ceiling, but the open-loop model says the ceiling already passes at
    gm3 = 314.5 µS, so gm3 must not be capped any further."""
    start = rnmc.RnmcAmplifier(
        (olr.SmallSignalStage(gm=37.2e-6, g=105e-9, c=116e-15),
         olr.SmallSignalStage(gm=109e-6, g=338e-9, c=30.2e-15),
         olr.SmallSignalStage(gm=370e-6, g=949e-9, c=22.5e-15)),
        (1.2e-12, 0.895e-12), 2.41e-12,
        mirror_pole_hz=240e6, comp_resistors=((False, True),))
    candidate = rnmc.stabilize_rnmc(start, gm2_max=277e-6, phase_margin_min_deg=54.6)
    assert candidate.meets_targets
    assert candidate.gm2 == pytest.approx(277e-6)
    assert candidate.cc2_f == pytest.approx(1.2e-12)
    assert candidate.gm3 == pytest.approx(314.5e-6, rel=1e-3)
    assert candidate.damping == pytest.approx(0.813, abs=0.005)
    assert candidate.phase_margin_deg == pytest.approx(69.4, abs=0.06)


def test_stabilize_scores_parasitics_at_the_chosen_gm():
    """Raising gm2 widens the second stage's gate on the Cc node: the search
    must score its PM with that wider gate, not the one it started with."""
    def c1(gm2):
        return 200e-15 * gm2 / 0.9e-3        # ~200 fF at the gm2 ceiling

    start = rnmc.RnmcAmplifier(loop(GM1, 0.23e-3, GM3, (0.0, C2, 0.0), G),
                               (CC1, CC2), CL, **MIRROR, c1_of_gm2=c1)
    candidate = rnmc.stabilize_rnmc(start, gm2_max=0.9e-3, gm3_min=0.45e-3,
                                    phase_margin_min_deg=60)
    gm2, gm3 = candidate.gm2, candidate.gm3
    expected = response(
        loop(GM1, gm2, gm3, (c1(gm2), C2 * gm3 / GM3, 0.0), G),
        CC1, candidate.cc2_f, CL, mirror_pole_hz=840e6).phase_margin_deg
    assert candidate.phase_margin_deg == pytest.approx(expected)


def test_docs_rnmc_search(monkeypatch):
    """The numbers in ``docs/theory/rnmc_search.rst``."""
    scored = []

    class Recorded(rnmc.RnmcCandidate):
        """Every setting the search scores, in order."""
        def __init__(self, *fields):
            super().__init__(*fields)
            scored.append(self)
    monkeypatch.setattr(rnmc, "RnmcCandidate", Recorded)

    def search(amplifier, **limits):
        scored.clear()
        return rnmc.stabilize_rnmc(amplifier, phase_margin_min_deg=60, **limits)

    def row(c):
        return c.gm3, c.cc2_f, c.gm2, c.damping, c.phase_margin_deg

    def approx(gm3_ms, cc2_pf, gm2_ms, damping, pm):
        return (pytest.approx(gm3_ms * 1e-3, rel=5e-3), pytest.approx(cc2_pf * 1e-12),
                pytest.approx(gm2_ms * 1e-3, rel=5e-3), pytest.approx(damping, abs=0.005),
                pytest.approx(pm, abs=0.06))

    # Run A: the idealized circuit, gm2 free to rise to 20 mS.
    result = search(rnmc.RnmcAmplifier(loop(20e-6, 0.23e-3, GM3, c=(0.0, C2, 0.0)),
                                       (CC1, CC2), CL),
                    gm2_max=20e-3)
    assert [row(c) for c in scored] == [approx(1.73, 0.125, 0.23, -0.07, 0.0),
                                        approx(1.73, 0.125, 6.49, 0.70, 89.2)]
    assert result.meets_targets

    # Run B: the fixture as sized, gm2 capped at 0.9 mS.
    result = search(rnmc.RnmcAmplifier(loop(GM1, 0.23e-3, GM3, C_NODES, G),
                                       (CC1, CC2), CL, **MIRROR),
                    gm2_max=0.9e-3, gm3_min=0.45e-3)
    assert len(scored) == 127 and not any(c.meets_targets for c in scored)
    # Step 2: the bucket on the second-stage output at the chosen gm3.
    assert C2 * result.gm3 / GM3 == pytest.approx(44e-15, abs=0.5e-15)
    # Step 5: the values each knob tries.
    cc2_steps = list(dict.fromkeys(c.cc2_f for c in scored))
    assert cc2_steps == pytest.approx([0.125e-12, 0.1875e-12, 0.25e-12, 0.375e-12, 0.5e-12])
    assert list(dict.fromkeys(c.gm3 for c in scored)) == pytest.approx(
        [1.73e-3, 1.47e-3, 1.25e-3, 1.06e-3, 0.903e-3, 0.768e-3, 0.652e-3, 0.555e-3,
         0.471e-3, 0.450e-3], rel=5e-3)
    # Step 6: where gm2 starts climbing.
    def floor(gm3, cc2_f):
        return compensation.rnmc_min_gm2_for_damping(gm3, CC1, cc2_f, CL, C2 * gm3 / GM3)
    assert floor(GM3, CC2) == pytest.approx(6.49e-3, rel=1e-3)
    assert all(floor(GM3, c) > 0.9e-3 for c in cc2_steps)
    gm3_b = scored[20].gm3
    assert floor(gm3_b, CC1) == pytest.approx(0.85e-3, rel=5e-3)
    assert [c.gm2 for c in scored if (c.gm3, c.cc2_f) == (gm3_b, CC1)] == \
        [pytest.approx(0.85e-3, rel=5e-3), pytest.approx(0.9e-3)]
    # The table, and step 7's pick.
    for i, expected in {0: approx(1.73, 0.125, 0.23, -0.08, 0.0),
                        1: approx(1.73, 0.125, 0.90, 0.06, -78.7),
                        3: approx(1.73, 0.25, 0.90, 0.19, 72.8),
                        5: approx(1.73, 0.5, 0.90, 0.35, 52.0),
                        29: approx(0.903, 0.5, 0.90, 0.77, 37.4),
                        76: approx(0.471, 0.125, 0.90, 0.574, 60.1)}.items():
        assert row(scored[i]) == expected
    damped = [i for i, c in enumerate(scored)
              if c.damping >= rnmc.DAMPING_FLOOR and c.phase_margin_deg is not None]
    assert len(damped) == 102
    assert [i for i in damped if scored[i].phase_margin_deg >= 60] == [76]
    assert result is scored[76]
    assert 20 * math.log10(GM3 / result.gm3) == pytest.approx(11, abs=0.5)
    capped, unmet = rnmc.candidate_warnings(result, GM3, 60)
    assert rnmc.candidate_advisories(result, GM3, 60) == (capped, unmet)
    assert capped.startswith("RNMC compensation: third-stage gm capped at 0.471 mS — "
                             "the second stage (gm 0.9 mS) cannot match more")
    assert "(best: ζ = 0.57, PM 60.1°)" in unmet


def test_output_follower_inside_the_cc1_loop_is_seen():
    """A buffered gf180 FD candidate that SPICE's settling gate caught ringing.

    Modelled with CL on the third-stage output (no buffer) the loop looks
    stable; with the source follower in place the third stage drives only the
    follower's gate, whose input turns negative-resistive above gm_f/CL, and
    the inner pair lands in the right half plane."""
    assert response(_GF180, *_GF180_CAPS, **_GF180_KW).damping > 0
    assert response(_GF180, *_GF180_CAPS, **_GF180_KW).phase_margin_deg > 45
    buffered = dict(_GF180_KW, buffer=_GF180_FOLLOWER)
    assert response(_GF180, *_GF180_CAPS, **buffered).damping < 0
    assert response(_GF180, *_GF180_CAPS, **buffered).phase_margin_deg == 0.0


# --------------------------------------------------------------------------- #
# Buffered RNMC: compensation resistors and the third-stage output (#266)
# --------------------------------------------------------------------------- #
# #266's gf180 FD design #7210 as SPICE's .op measures it: gm3 ≈ 1.05·gm2,
# 1.25 pF caps, a source follower driving the 5 pF load, and ~32 fF of drains
# on the third-stage output -- all that node carries at the inner loop's
# ~120 MHz, where the follower's output pole (9.6 MHz) has long since shorted
# CL away.
_BUF = loop(0.1e-3, 0.573e-3, 0.601e-3, (182.5e-15, 57.2e-15, 32e-15),
            (1e-9, 2.3e-6, 7.54e-6))
_BUF_CAPS = (1.25e-12, 1.25e-12, 5e-12)
_BUF_KW = dict(mirror_pole_hz=747e6, buffer=olr.Buffer(0.3014e-3, 5.38e-15, 40.4e-6))


def test_cc2_series_resistor_damps_the_buffered_pair():
    """SPICE: #7210 rings at ~120 MHz with bare caps and settles once ~1/gm
    sits in series with Cc2, but not with Cc1.  A bare Cc2 feeds the
    first-stage output forward into the second's (a right-half-plane zero
    near gm2/Cc2 ≈ 73 MHz); the resistor cancels it."""
    assert response(_BUF, *_BUF_CAPS, **_BUF_KW).damping < 0
    assert response(_BUF, *_BUF_CAPS, **_BUF_KW).phase_margin_deg == 0.0
    assert response(_BUF, *_BUF_CAPS, **_BUF_KW, comp_r=(1700.0, 0.0)).damping < 0
    assert response(_BUF, *_BUF_CAPS, **_BUF_KW, comp_r=(0.0, 1700.0)).damping > 0.7
    assert response(_BUF, *_BUF_CAPS, **_BUF_KW,
                   comp_r=(0.0, 1700.0)).phase_margin_deg > 30


def test_third_stage_output_capacitance_damps_the_buffered_pair():
    """SPICE: +300 fF from each third-stage output to ground settles #7210,
    +100 fF still rings.  The model's pair moves left with every femtofarad
    and crosses into the left half plane near +100 fF -- a little early."""
    def zeta(c3):
        return response((*_BUF[:2], _BUF[2]._replace(c=c3)),
                       *_BUF_CAPS, **_BUF_KW).damping
    assert zeta(32e-15) < 0 < zeta(332e-15)
    assert zeta(32e-15) < zeta(132e-15) < zeta(232e-15) < zeta(332e-15)


def test_rnmc_solve_follows_the_sizing_rule_per_half():
    """Each half gets the resistor size_resistors would give its branch
    (≈ 1/gm3 behind a buffer), a bare cap none, and both halves are solved
    in one network."""
    caps = (1.25e-12, 0.6e-12, 5e-12)
    cc1, cc2, _cl = caps
    gm3, cbuf = _BUF[2].gm, _BUF_KW["buffer"].cgs
    r1 = compensation.nulling_resistor_ohm(cc1, cbuf, gm3)
    r2 = compensation.nulling_resistor_ohm(cc2, cbuf, gm3)
    assert r1 == pytest.approx((cc1 + cbuf) / (gm3 * cc1))

    def readings(loop):
        return loop.damping, loop.phase_margin_deg

    def solved(comp_resistors):
        amplifier = compensation.Amplifier(_BUF, (cc1, cc2), caps[2],
                                           comp_resistors=comp_resistors, **_BUF_KW)
        return readings(compensation.REVERSED_NESTED_MILLER.solve(amplifier))

    def expected(*halves):
        return readings(olr.OpenLoopResponse(olr.REVERSED_NESTED_MILLER, _BUF,
                                             (cc1, cc2), caps[2], comp_r=halves,
                                             **_BUF_KW))

    assert solved(((False, True), (True, False))) == expected((0.0, r2), (r1, 0.0))
    assert solved(((True, True), (True, True))) == expected((r1, r2), (r1, r2))
    assert solved(()) == expected((0.0, 0.0))


def test_stabilize_judges_damping_without_the_cmfb():
    """Issue #315: the CMFB loop's own poles lower the coupled network's
    damping (0.49 here) but are not the pair DAMPING_TARGET is for; the
    search reads damping on the halves (0.86) and leaves a stable amplifier
    alone, with the coupled phase margin."""
    amplifier = rnmc.RnmcAmplifier(_BUF, _BUF_CAPS[:2], _BUF_CAPS[2],
                                   comp_resistors=((True, True), (True, True)),
                                   cmfb=(50e-6, 20e6), **_BUF_KW)
    coupled = compensation.REVERSED_NESTED_MILLER.solve(amplifier)
    assert coupled.damping < rnmc.DAMPING_TARGET
    candidate = rnmc.stabilize_rnmc(amplifier, gm2_max=2e-3, phase_margin_min_deg=45)
    assert candidate.meets_targets
    assert candidate.gm2 == _BUF[1].gm
    assert candidate.damping == pytest.approx(0.857, abs=0.001)
    assert candidate.phase_margin_deg == coupled.phase_margin_deg


def test_rnmc_gbw_is_the_open_loop_models_first_crossing():
    """Issue #274: the buffered RNMC loop crosses 0 dB well under
    gm1/(2π·Cc1) -- the pair near crossover and the follower's gain below 1
    both pull it, and SPICE measured ~20 % under -- while stages far faster
    than the crossover leave it there."""
    gm1, gm2, gm3 = (s.gm for s in _BUF)
    cc1 = _BUF_CAPS[0]
    gbw = response(_BUF, *_BUF_CAPS, **_BUF_KW, comp_r=(0.0, 1700.0)).gbw_hz
    nominal = closed_forms.unity_gain_bw(gm1, cc1)
    gm_f, _cgs, g_f = _BUF_KW["buffer"]
    assert gbw < closed_forms.unity_gain_bw(gm1, cc1, gain=gm_f / (gm_f + g_f)) < nominal
    assert 0.6 * nominal < gbw
    fast = response(loop(gm1, 100 * gm2, 100 * gm3), *_BUF_CAPS).gbw_hz
    assert fast == pytest.approx(nominal, rel=0.01)


def test_a_ringing_half_zeroes_the_metrics_phase_margin():
    """The halves of an FD amplifier can carry different compensation
    variants; one ringing half makes the whole amplifier ring, and its
    right-half-plane pair stays in the network both halves are solved in."""
    cc1, cc2, cl = _BUF_CAPS
    stages = tuple(Stage(s.gm, 1 / s.g, node_cap_f=s.c) for s in _BUF)
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=cl)
    chain = StageChain(stages=stages, cc_pf=cc1 * 1e12, cc2_pf=cc2 * 1e12,
                       compensation_scheme=compensation.REVERSED_NESTED_MILLER.name,
                       mirror_pole_hz=_BUF_KW["mirror_pole_hz"],
                       output_buffer=_BUF_KW["buffer"])

    def pm(halves):
        return evaluate_metrics(replace(chain, comp_resistors=halves),
                                spec)[0]["phase_margin_deg"]
    assert pm(((False, True), (False, True))) > 30
    assert pm(((False, True), (False, False))) == 0.0


def test_unbuffered_rnmc_models_its_resistors_at_one_over_gm3():
    """Issue #269: without a buffer, size_resistors sizes RNMC compensation
    resistors at 1/gm3 (no load term), and the model applies the same value
    -- it no longer leaves them out."""
    gm3 = 0.6e-3
    bare = loop(GM1, 1.5e-3, gm3)
    half = compensation.REVERSED_NESTED_MILLER.solve(
        compensation.Amplifier(bare, (CC1, CC2), CL, comp_resistors=((True, True),)))
    assert half.phase_margin_deg == pytest.approx(
        response(bare, *CAPS, comp_r=(1 / gm3, 1 / gm3)).phase_margin_deg)
    stages = (Stage(GM1, 2e6, node_cap_f=1e-15), Stage(1.5e-3, 7e4, node_cap_f=C2),
              Stage(gm3, 3e4))
    spec = SizingSpec(vdd=1.0, vss=0.0, ibias=15e-6, cl=CL)
    chain = StageChain(stages=stages, cc_pf=CC1 * 1e12, cc2_pf=CC2 * 1e12,
                       compensation_scheme=compensation.REVERSED_NESTED_MILLER.name)

    pm = evaluate_metrics(replace(chain, comp_resistors=((True, False),)),
                          spec)[0]["phase_margin_deg"]
    expected = response(
        loop(GM1, 1.5e-3, gm3, C_NODES, (1 / 2e6, 1 / 7e4, 1 / 3e4)),
        *CAPS, comp_r=(1 / gm3, 0.0)).phase_margin_deg
    assert pm == pytest.approx(expected)


def test_candidate_advisories_keep_the_two_kinds_apart():
    """The gm3-cap advisory and the unmet-target advisory each have a slot of
    their own, ``None`` when it does not apply, so a caller never has to tell
    them apart by their wording (#342)."""
    met = rnmc.RnmcCandidate(gm2=1e-3, cc2_f=1e-12, gm3=2e-3, damping=0.8,
                             phase_margin_deg=65.0, meets_targets=True)
    assert rnmc.candidate_advisories(met, 2e-3, 60) == (None, None)
    assert rnmc.candidate_warnings(met, 2e-3, 60) == []
    capped, unmet = rnmc.candidate_advisories(met, 4e-3, 60)
    assert capped is not None and unmet is None
    assert rnmc.candidate_warnings(met, 4e-3, 60) == [capped]
