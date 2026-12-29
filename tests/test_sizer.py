"""Tests for the Initial Sizing module (circuitgenome/sizer)."""
from __future__ import annotations
import math
import pytest

from circuitgenome.sizer import load_tech, size_circuit, SizingSpec, TechParams
from circuitgenome.sizer.loader import _BUILTIN_DIR
from circuitgenome.sizer.devices.device_model import cgs
from circuitgenome.sizer.devices.square_law_model import (
    gd,
    gm,
    gm_ceiling,
    vds_sat,
    vgs_from_ids,
)
from circuitgenome.sizer.opamp.physics.evaluate.closed_forms import (
    OPEN_LOOP_GAIN_CEILING_DB,
    cmrr_db,
    open_loop_gain_db,
    open_loop_gain_measurable,
    phase_margin_single_stage_deg,
    phase_margin_two_stage_deg,
    slew_rate_vps,
    unity_gain_bw,
)
from circuitgenome.sizer.opamp.physics.plan.requirements import rout
from circuitgenome.sizer.opamp.physics.plan.passives import size_compensation_caps
from circuitgenome.synthesizer.loader import load_topologies
from circuitgenome.synthesizer.netlist import to_flat_spice
from circuitgenome.synthesizer.models import Device
from circuitgenome.recognizer import parse, recognize, assign_slots

from tests.synthesized import make_circuit as _make_circuit


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _tech():
    return load_tech()  # built-in generic (0.25µm-like params)


def _fbr(topology_name: str, variant_filter: dict[str, str] | None = None,
         include_unsupported: bool = False, include_infeasible: bool = False):
    topology, circuit = _make_circuit(topology_name, variant_filter,
                                      include_unsupported, include_infeasible)
    spice = to_flat_spice(circuit)
    parsed = parse(spice)
    sr_result = recognize(parsed)
    fbr_result = assign_slots(sr_result, topology)
    return parsed, sr_result, fbr_result, topology


# ---------------------------------------------------------------------------
# Tech loader
# ---------------------------------------------------------------------------

def test_load_tech_defaults():
    tech = load_tech()
    assert tech.name == "generic_parameterized"
    assert tech.nmos.mu_cox == pytest.approx(270e-6)
    assert tech.pmos.mu_cox == pytest.approx(90e-6)
    assert tech.nmos.vth == pytest.approx(0.5)
    assert tech.pmos.vth == pytest.approx(-0.5)
    assert tech.width.min == pytest.approx(1.0)
    assert tech.width.max == pytest.approx(600.0)
    assert tech.length.step == pytest.approx(1.0)
    assert tech.cap.min == pytest.approx(0.1)


def test_load_tech_resolves_relative_tech_path_to_absolute_models(tmp_path, monkeypatch):
    """A tech file given by a relative path still yields absolute model paths:
    ngspice runs from its own temporary directory, not the caller's."""
    (tmp_path / "tech.yaml").write_text(
        (_BUILTIN_DIR / "tech_ptm45.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    tech = load_tech("tech.yaml")
    assert tech.spice_model == str(tmp_path / "models" / "ptm_45nm_HP.pm")


# ---------------------------------------------------------------------------
# Square-law MOSFET equations
# ---------------------------------------------------------------------------

def test_gm_formula():
    # gm = sqrt(2 * mu_cox * (W/L) * IDS)
    # NMOS: mu_cox=270e-6, W=21µm, L=2µm, IDS=5µA
    result = gm(270e-6, 21.0, 2.0, 5e-6)
    expected = math.sqrt(2 * 270e-6 * (21 / 2) * 5e-6)
    assert result == pytest.approx(expected, rel=1e-6)


def test_gm_pmos():
    # PMOS: mu_cox=90e-6, W=21µm, L=2µm, IDS=5µA (sign agnostic)
    result = gm(90e-6, 21.0, 2.0, 5e-6)
    expected = math.sqrt(2 * 90e-6 * (21 / 2) * 5e-6)
    assert result == pytest.approx(expected, rel=1e-6)
    assert result > 0


def test_gd_formula():
    result = gd(0.04, 5e-6)
    assert result == pytest.approx(0.04 * 5e-6)


def test_gm_ceiling():
    # gm ceiling = gm/Id_max * |Id| (weak-inversion limit), and it caps the
    # square-law gm for an over-wide / low-current device.
    assert gm_ceiling(5e-6) == pytest.approx(25.0 * 5e-6)
    assert gm_ceiling(-5e-6) == pytest.approx(25.0 * 5e-6)  # sign-agnostic
    # An oversized device at low current: square-law gm exceeds the ceiling.
    assert gm(90e-6, 7.0, 0.045, 5e-6) > gm_ceiling(5e-6)


def test_rout_formula():
    result = rout(0.04 * 5e-6, 0.05 * 5e-6)
    expected = 1 / ((0.04 + 0.05) * 5e-6)
    assert result == pytest.approx(expected, rel=1e-6)


def test_vgs_from_ids_nmos():
    # NMOS, should return positive VGS > Vth
    vgs = vgs_from_ids(270e-6, 21.0, 2.0, 5e-6, 0.5)
    assert vgs > 0.5
    # Round-trip: plug back in and verify IDS
    vod = vgs - 0.5
    ids_check = (270e-6 / 2) * (21 / 2) * vod ** 2
    assert ids_check == pytest.approx(5e-6, rel=0.01)


def test_vgs_from_ids_pmos():
    # PMOS, should return negative VGS (|VGS| > |Vth|=0.5)
    vgs = vgs_from_ids(90e-6, 21.0, 2.0, 5e-6, -0.5)
    assert vgs < -0.5


def test_vds_sat_positive():
    result = vds_sat(90e-6, 21.0, 2.0, 5e-6)
    assert result > 0
    # Should equal |VGS - Vth|
    vgs = vgs_from_ids(90e-6, 21.0, 2.0, 5e-6, -0.5)
    assert result == pytest.approx(abs(vgs - (-0.5)), rel=1e-6)


def test_open_loop_gain_two_stage():
    gm1_val = gm(90e-6, 21.0, 2.0, 5e-6)   # input pair (PMOS)
    gd1_top = gd(0.04, 5e-6)                # load (NMOS)
    gd1_bot = gd(0.05, 5e-6)                # input pair (PMOS)
    rout1 = rout(gd1_top, gd1_bot)

    gm2_val = gm(270e-6, 21.0, 1.0, 25e-6)  # second stage NMOS
    gd2_n = gd(0.04, 25e-6)
    gd2_p = gd(0.05, 25e-6)
    rout2 = rout(gd2_n, gd2_p)

    gain = open_loop_gain_db([gm1_val * rout1, gm2_val * rout2])
    assert gain > 60  # should be substantial (>60 dB)


def test_open_loop_gain_measurable_flag():
    # Below the ceiling: a realistic two-stage gain is measurable.
    assert open_loop_gain_measurable(90.0) is True
    assert open_loop_gain_measurable(OPEN_LOOP_GAIN_CEILING_DB) is True
    # GF180 three-stage designs at 150-165 dB: the bench measures them within
    # a few dB of the prediction, so they are not flagged (issue #287).
    assert open_loop_gain_measurable(164.7) is True
    # Above the ceiling the dominant pole of a 1 MHz-GBW design falls below
    # the bench's 1 mHz first sweep point, which then no longer reads DC gain.
    assert open_loop_gain_measurable(185.0) is False
    # No computed gain (single-stage / gated) → no evidence of railing.
    assert open_loop_gain_measurable(None) is True


def test_open_loop_gain_ceiling_follows_predicted_gbw():
    """The bench reads DC gain at its 1 mHz first sweep point, valid while the
    dominant pole GBW/A0 stays above it: the ceiling is 20·log10(GBW/1 mHz),
    160 dB at 100 kHz and 180 dB at 1 MHz (issue #287)."""
    assert open_loop_gain_measurable(165.0, gbw_hz=1e5) is False
    assert open_loop_gain_measurable(165.0, gbw_hz=1e6) is True
    assert open_loop_gain_measurable(159.0, gbw_hz=1e5) is True
    assert open_loop_gain_measurable(185.0, gbw_hz=1e7) is True
    # A high GBW cannot lift the ceiling past the single-ended bench's DC
    # feedback loop (Lfb/Cfb), whose loop gain reaches 1 at 1 mHz near 212 dB.
    assert open_loop_gain_measurable(215.0, gbw_hz=1e8) is False
    # Unknown GBW falls back to the fixed ceiling.
    assert open_loop_gain_measurable(185.0, gbw_hz=None) is False


def _cap(ref: str) -> Device:
    return Device(ref=ref, type="capacitor", terminals={"p": "a", "m": "b"})


def test_compensation_caps_keyed_by_device_ref_in_farads():
    # FD three-stage: two caps per slot pair, comp2* slots take the inner cap.
    slots = {"comp1_p": [_cap("c1_comp1_p")], "comp1_n": [_cap("c1_comp1_n")],
             "comp2_p": [_cap("c1_comp2_p")], "comp2_n": [_cap("c1_comp2_n")]}
    caps = size_compensation_caps(slots, cc_pf=2.0, cc2_pf=0.5)
    assert caps == pytest.approx({"c1_comp1_p": 2.0e-12, "c1_comp1_n": 2.0e-12,
                                  "c1_comp2_p": 0.5e-12, "c1_comp2_n": 0.5e-12})


def test_compensation_caps_comp2_falls_back_to_cc1():
    slots = {"comp1": [_cap("c1_comp1")], "comp2": [_cap("c1_comp2")]}
    caps = size_compensation_caps(slots, cc_pf=2.0, cc2_pf=None)
    assert caps == pytest.approx({"c1_comp1": 2.0e-12, "c1_comp2": 2.0e-12})


def test_compensation_caps_empty_when_uncompensated():
    assert size_compensation_caps({"compensation": [_cap("c1_compensation")]},
                                  cc_pf=None, cc2_pf=None) == {}
    assert size_compensation_caps({}, cc_pf=2.0, cc2_pf=None) == {}


def test_unity_gain_bw():
    gm1_val = gm(90e-6, 21.0, 2.0, 5e-6)
    cc_f = 4.5e-12
    gbw = unity_gain_bw(gm1_val, cc_f)
    # GBW = gm1 / (2π·Cc)
    expected = gm1_val / (2 * math.pi * cc_f)
    assert gbw == pytest.approx(expected, rel=1e-6)
    assert gbw > 1e6  # > 1 MHz for these dimensions
    # A follower behind the Miller stage scales it by its gain (issue #274).
    assert unity_gain_bw(gm1_val, cc_f, gain=0.88) == pytest.approx(0.88 * gbw)


def test_phase_margin_formula():
    # PM = 90 - arctan(gm1 * CL / (gm2 * Cc))
    gm1_val = 70e-6   # A/V
    gm2_val = 200e-6  # A/V
    cc_f = 4e-12
    cl_f = 20e-12
    pm = phase_margin_two_stage_deg(gm1_val, gm2_val, cc_f, cl_f)
    expected = 90 - math.degrees(math.atan(gm1_val * cl_f / (gm2_val * cc_f)))
    assert pm == pytest.approx(expected, rel=1e-6)
    assert 0 < pm < 90


def test_single_stage_phase_margin_formula():
    # PM = 90 - arctan(GBW / f_mirror)  (issue #221)
    gbw_hz = 2.0e6
    mirror_hz = 1.0e9
    pm = phase_margin_single_stage_deg(gbw_hz, mirror_hz)
    assert pm == pytest.approx(90 - math.degrees(math.atan(gbw_hz / mirror_hz)))
    # A mirror pole far above the GBW leaves a load-compensated stage near 90.
    assert 89 < pm < 90
    # Pushing the GBW onto the mirror pole costs exactly 45 degrees.
    assert phase_margin_single_stage_deg(1e8, 1e8) == pytest.approx(45.0)


def test_cgs_is_two_thirds_of_the_oxide_capacitance():
    # Cgs = (2/3)·W·L·Cox  (issue #221)
    cox = 6.0e-15   # F/µm², tech_generic
    assert cgs(cox, 12.0, 2.0) == pytest.approx((2.0 / 3.0) * 12.0 * 2.0 * cox)
    # Scales with area.
    assert cgs(cox, 24.0, 2.0) == pytest.approx(2.0 * cgs(cox, 12.0, 2.0))
    # A tech with no cox places no pole rather than guessing one.
    assert cgs(None, 12.0, 2.0) == 0.0


def test_slew_rate():
    ibias = 10e-6
    cc_f = 4e-12
    sr = slew_rate_vps(ibias, cc_f)
    assert sr == pytest.approx(ibias / cc_f)


def test_cmrr():
    gm1_val = gm(90e-6, 21.0, 2.0, 5e-6)
    gd_tail = gd(0.05, 10e-6)
    result = cmrr_db(gm1_val, gd_tail)
    expected = 20 * math.log10(gm1_val / (2 * gd_tail))
    assert result == pytest.approx(expected, rel=1e-6)
    assert result > 30  # reasonable CMRR for these dimensions


# ---------------------------------------------------------------------------
# End-to-end sizing: one_stage_opamp
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def one_stage_fbr():
    return _fbr("one_stage_opamp", {
        "input_pair": "differential_pair_pmos",
        "load": "active_load_nmos",
        "tail_current": "current_mirror_tail_pmos",
    })


def test_size_one_stage_opamp(one_stage_fbr):
    parsed, sr_result, fbr_result, topology = one_stage_fbr
    tech = _tech()
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        gain_min_db=40,  # modest — one-stage gain
        output_swing_max_v=4.0,
        output_swing_min_v=1.0,
        cmrr_min_db=50,  # max achievable ≈ 57 dB at W/L=600
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)

    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    assert result.transistors, "Must have at least some transistors sized"
    assert result.capacitors == {}  # one-stage has no comp cap

    # All sized transistors must have W and L within tech bounds
    for ref, s in result.transistors.items():
        assert tech.width.min <= s.w_um <= tech.width.max, f"{ref}: W={s.w_um} out of bounds"
        assert tech.length.min <= s.l_um <= tech.length.max, f"{ref}: L={s.l_um} out of bounds"
        assert s.vds_sat_v > 0

    # Gain should meet spec
    if "gain_db" in result.metrics:
        assert result.metrics["gain_db"] >= spec.gain_min_db


def test_size_one_stage_reports_every_performance_metric(one_stage_fbr):
    """A one-stage OTA is load-compensated, not unmodellable (issue #221).

    Before #221 the GBW/PM/SR/PSRR branches were all gated behind a Miller cap
    and a second stage, so a single-stage amp came back with gain and CMRR
    only — and any consumer mapping "missing" to 0.0 saw a design that failed
    every dynamic spec it was measured against.
    """
    parsed, sr_result, fbr_result, topology = one_stage_fbr
    spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12, gain_min_db=40)
    result = size_circuit(parsed, sr_result, fbr_result, topology, _tech(), spec)

    assert result.capacitors == {}, "one-stage must stay uncompensated"
    missing = {"gain_db", "gbw_hz", "phase_margin_deg", "slew_rate_vps",
               "cmrr_db", "psrr_db"} - set(result.metrics)
    assert not missing, f"single-stage metrics still withheld: {sorted(missing)}"


def test_size_one_stage_gbw_and_slew_track_cl(one_stage_fbr):
    """With no Miller cap it is CL that sets the bandwidth and the slew rate."""
    parsed, sr_result, fbr_result, topology = one_stage_fbr
    tech = _tech()

    def _sized(cl):
        spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=cl, gain_min_db=40)
        return size_circuit(parsed, sr_result, fbr_result, topology,
                            tech, spec).metrics

    light, heavy = _sized(5e-12), _sized(20e-12)
    # Four times the load, a quarter of the bandwidth and of the slew rate.
    assert heavy["gbw_hz"] == pytest.approx(light["gbw_hz"] / 4.0)
    assert heavy["slew_rate_vps"] == pytest.approx(light["slew_rate_vps"] / 4.0)
    # A slower amp sits further from its mirror pole, so PM improves.
    assert heavy["phase_margin_deg"] > light["phase_margin_deg"]


def test_size_one_stage_slew_tracks_ibias(one_stage_fbr):
    """SR = I_tail/CL — the tail current is what charges the load."""
    parsed, sr_result, fbr_result, topology = one_stage_fbr
    tech = _tech()

    def _slew(ibias):
        spec = SizingSpec(vdd=5.0, vss=0.0, ibias=ibias, cl=20e-12, gain_min_db=40)
        return size_circuit(parsed, sr_result, fbr_result, topology,
                            tech, spec).metrics["slew_rate_vps"]

    assert _slew(20e-6) == pytest.approx(2.0 * _slew(10e-6))


def test_size_one_stage_input_pair_matched(one_stage_fbr):
    parsed, sr_result, fbr_result, topology = one_stage_fbr
    tech = _tech()
    spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12, gain_min_db=40)
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)

    # m1_input_pair and m2_input_pair must be matched (equal W, equal L)
    ip = {ref: s for ref, s in result.transistors.items() if "input_pair" in ref}
    if len(ip) >= 2:
        vals = list(ip.values())
        assert vals[0].w_um == vals[1].w_um, "Input pair W must be matched"
        assert vals[0].l_um == vals[1].l_um, "Input pair L must be matched"


# ---------------------------------------------------------------------------
# End-to-end sizing: two_stage_opamp_single_ended
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def two_stage_fbr():
    return _fbr("two_stage_opamp_single_ended", {
        "input_pair": "differential_pair_pmos",
        "load": "active_load_nmos",
        "tail_current": "current_mirror_tail_pmos",
        "second_stage": "common_source_nmos",
        "compensation": "miller_cap",
    })


@pytest.fixture(scope="module")
def two_stage_resistor_load_fbr():
    return _fbr("two_stage_opamp_single_ended", {
        "input_pair": "differential_pair_pmos",
        "load": "resistor_load_gnd",
        "tail_current": "current_mirror_tail_pmos",
        "second_stage": "common_source_nmos",
        "compensation": "miller_cap",
    })


def test_resistor_load_is_sized_and_modeled(two_stage_resistor_load_fbr, two_stage_fbr):
    """Load resistors get a sized value and lower the modelled gain vs an
    active load (the resistor now appears in Rout1)."""
    parsed, sr, fbr, topo = two_stage_resistor_load_fbr
    tech = _tech()
    spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
                      second_stage_current_ratio=2.5, gain_min_db=40,
                      gbw_min_hz=2.5e6, phase_margin_min_deg=60, slew_rate_min_vps=3.5e6)
    r = size_circuit(parsed, sr, fbr, topo, tech, spec)
    assert r.solver_status in ("OPTIMAL", "FEASIBLE")
    # Both load resistors sized to a finite, non-placeholder value.
    assert set(r.resistors) == {"r1_load", "r2_load"}
    assert all(1e3 < ohms < 1e8 for ohms in r.resistors.values())
    # R sets V_node ≈ Vth_n + Vov at the branch current → R = V/(ibias/2).
    expected = (tech.nmos.vth + 0.15) / (spec.ibias / 2)
    assert abs(r.resistors["r1_load"] - expected) / expected < 1e-6

    # Modelling the resistor lowers gain vs the equivalent active-load circuit.
    pa, sa, fa, ta = two_stage_fbr
    ra = size_circuit(pa, sa, fa, ta, tech, spec)
    assert r.metrics["gain_db"] < ra.metrics["gain_db"]


def test_size_two_stage_all_specs(two_stage_fbr):
    """Verify gain, GBW, PM, power, and swing specs are jointly achievable.

    Slew rate is left out: the sizer only bounds ``Cc ≤ ibias/SR``, which does
    not size the second stage to slew ``CL`` (see
    ``test_sizer_meets_slew_through_every_stage``).

    CMRR is excluded: CMRR=50 dB + GBW=2.5 MHz + SR=3.5 MV/s are mutually
    exclusive for ibias=10 µA — meeting CMRR forces Cc ≥ 20 pF, making
    SR = ibias/Cc = 497 kV/s << 3.5 MV/s.  CMRR is tested separately.
    """
    parsed, sr_result, fbr_result, topology = two_stage_fbr
    tech = _tech()
    # PM 50°, not 60°: with the second stage at its gm ceiling and Cc at the
    # slew bound, the bare Miller cap's right-half-plane zero holds the full
    # model under 58° (SPICE: 59.1° at the old sizing), and the integer W grid
    # that meets GBW overshoots gm1 by ~15 %, which costs ~5° more (#274).
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        second_stage_current_ratio=2.5,
        gain_min_db=80,
        gbw_min_hz=2.5e6,
        phase_margin_min_deg=50,
        slew_rate_min_vps=3.5e6,
        power_max_w=1e-3,
        output_swing_max_v=4.6,
        output_swing_min_v=0.4,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)

    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    assert result.transistors
    assert result.capacitors["c1_compensation"] > 0

    # All W/L must be within tech bounds
    for ref, s in result.transistors.items():
        assert tech.width.min <= s.w_um <= tech.width.max
        assert tech.length.min <= s.l_um <= tech.length.max

    # Core specs must be met
    if "gain_db" in result.metrics:
        assert result.metrics["gain_db"] >= spec.gain_min_db, "Gain not met"
    if "gbw_hz" in result.metrics:
        assert result.metrics["gbw_hz"] >= spec.gbw_min_hz, "GBW not met"
    if "phase_margin_deg" in result.metrics:
        # 1° tolerance for integer-grid rounding: actual gm1 ≥ gm1_req due to ceiling,
        # which shifts the actual PM slightly below the analytical target.
        assert result.metrics["phase_margin_deg"] >= spec.phase_margin_min_deg - 1.0, "PM not met"


@pytest.mark.xfail(strict=True, reason=(
    "the sizer only bounds Cc <= ibias/SR; the later stages' and the "
    "follower's currents are not sized to slew their own nodes, so the "
    "design slews ~1.4 V/us (SPICE) against a 3.5 V/us spec"))
def test_sizer_meets_slew_through_every_stage(two_stage_fbr):
    """The sized design meets its slew spec at every current-limited node.

    Known gap: with ``CL`` = 20 pF the second stage's 25 µA slews the output
    at ~1.1 V/µs, so this fails until the sizer sizes stage currents for slew.
    Strict, so fixing that turns it into an XPASS that removes this marker.
    """
    parsed, sr_result, fbr_result, topology = two_stage_fbr
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        second_stage_current_ratio=2.5,
        gain_min_db=80,
        gbw_min_hz=2.5e6,
        phase_margin_min_deg=60,
        slew_rate_min_vps=3.5e6,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, _tech(), spec)
    assert result.metrics["slew_rate_vps"] >= spec.slew_rate_min_vps


def test_size_two_stage_cc_from_sr(two_stage_fbr):
    """Cc should satisfy the slew rate: Cc ≤ iBias / SR_spec."""
    parsed, sr_result, fbr_result, topology = two_stage_fbr
    tech = _tech()
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        slew_rate_min_vps=3.5e6, gbw_min_hz=2.5e6, phase_margin_min_deg=60,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    cc_f = result.capacitors["c1_compensation"]
    # SR = iBias / Cc ≥ SR_spec → Cc ≤ iBias / SR_spec
    cc_max_from_sr = spec.ibias / spec.slew_rate_min_vps
    assert cc_f <= cc_max_from_sr * 1.001  # 0.1% tolerance for rounding


@pytest.mark.parametrize("fbr_fixture", ["two_stage_fd_fbr", "two_stage_resistor_load_fbr"])
def test_cc_leaves_a_first_stage_without_a_mirror_its_slew_rate(fbr_fixture, request):
    """Without a mirror load the first stage steers half its tail current into
    the Miller cap -- each output of a fully-differential stage, the
    single-ended tap of a resistor load -- and the slew metric charges Cc
    with that half.  Planned against the whole tail (Cc <= ibias/SR), such an
    amplifier came out at half its slew spec."""
    parsed, sr_result, fbr_result, topology = request.getfixturevalue(fbr_fixture)
    # CL = 8 pF puts the stability floor (2 pF) above the slew bound, and the
    # second stage's 100 µA slews CL at 11.8 V/µs: the first stage decides.
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=8e-12, second_stage_current_ratio=10.0,
        gbw_min_hz=2e6, phase_margin_min_deg=60, slew_rate_min_vps=10e6,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, _tech(), spec)
    # In pF: pytest.approx's default absolute tolerance is 1e-12, a whole pF.
    cc_pf = 0.5 * spec.ibias / spec.slew_rate_min_vps * 1e12
    assert [c * 1e12 for c in result.capacitors.values()] == [
        pytest.approx(cc_pf)] * len(result.capacitors)
    assert result.metrics["slew_rate_vps"] == pytest.approx(spec.slew_rate_min_vps)


def test_a_cmrr_floor_does_not_push_cc_past_the_slew_ceiling():
    """A 50 dB CMRR target asks the pair for more gm than it has at this
    current.  Cc was regrown to hold GBW on its target at that unreachable
    gm: 20 pF against a 2.86 pF slew ceiling, which left GBW under its
    target too."""
    parsed, sr_result, fbr_result, topology = _fbr("two_stage_opamp_single_ended", {
        "load": "telescopic_cascode_load_pmos", "compensation": "miller_cap"})
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12, second_stage_current_ratio=2.5,
        gbw_min_hz=2.5e6, slew_rate_min_vps=3.5e6, cmrr_min_db=50,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, _tech(), spec)
    # In pF: pytest.approx's default absolute tolerance is 1e-12, a whole pF.
    assert result.capacitors["c1_compensation"] * 1e12 == pytest.approx(
        spec.ibias / spec.slew_rate_min_vps * 1e12)
    assert result.margins["gbw_hz"] >= 0.0


def test_a_one_stage_gbw_target_sets_the_pair_gm(one_stage_fbr):
    """With no Miller cap the load sets GBW = k_fs·gm1 / (2π·CL), so a GBW
    target is a gm1 target.  It was judged in the margins and never planned:
    the sized amplifier's GBW did not move with it."""
    parsed, sr_result, fbr_result, topology = one_stage_fbr

    def gbw_hz(target):
        spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12, gbw_min_hz=target)
        return size_circuit(parsed, sr_result, fbr_result, topology,
                            _tech(), spec).metrics["gbw_hz"]

    target = 2.0 * gbw_hz(None)
    assert gbw_hz(target) >= target


def test_a_three_stage_gain_target_is_planned_without_a_phase_margin_target():
    """The gain rule solved gm3 from gm1 and gm2, and only a phase-margin
    target set gm2: without one, a gain target changed no requirement."""
    from circuitgenome.sizer.devices.square_law_model import SquareLawModel
    from circuitgenome.sizer.opamp.physics.plan.requirements import compute_requirements
    from circuitgenome.sizer.opamp.physics.structure.circuit_view import analyze_circuit

    _parsed, _sr, fbr_result, topology = _fbr("three_stage_opamp_nmc_single_ended", {
        "input_pair": "differential_pair_pmos", "load": "active_load_nmos",
        "comp1": "miller_cap", "comp2": "miller_cap"})
    view, tech = analyze_circuit(fbr_result, topology), _tech()

    def later_stage_gms(**targets):
        spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
                          second_stage_current_ratio=2.5, third_stage_current_ratio=5.0,
                          **targets)
        gm = compute_requirements(view.slot_transistors, view.all_transistors, tech, spec,
                                  SquareLawModel(tech), compensation=view.compensation).gm_req_map
        return gm["mn1_second_stage"], gm["mn1_third_stage"]

    for with_gbw in ({"gbw_min_hz": 1e5}, {}):
        no_target = later_stage_gms(**with_gbw)
        gm2, gm3 = later_stage_gms(gain_min_db=100, **with_gbw)
        assert gm2 > no_target[0] and gm3 >= no_target[1]
        assert later_stage_gms(gain_min_db=120, **with_gbw)[0] > gm2


def test_size_two_stage_cc_stability_floor(two_stage_fbr):
    """A loose SR must not inflate Cc to the SR bound (issue #108).

    SR only *upper*-bounds Cc, so Cc sits on the ~0.25·CL stability floor,
    keeping the GBW-side gm1 requirement clear of the weak-inversion ceiling.
    """
    from circuitgenome.sizer.opamp.physics.plan.requirements import _CC_STABILITY_RATIO

    parsed, sr_result, fbr_result, topology = two_stage_fbr
    tech = _tech()
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=20e-6, cl=5e-12,
        slew_rate_min_vps=3e5, gbw_min_hz=2e6, phase_margin_min_deg=60,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    cc_f = result.capacitors["c1_compensation"]
    assert cc_f == pytest.approx(_CC_STABILITY_RATIO * spec.cl)  # not ibias/SR = 66.7 pF
    assert cc_f <= spec.ibias / spec.slew_rate_min_vps  # SR still met (with margin)


def test_size_two_stage_symmetry(two_stage_fbr):
    """Matched pairs within input_pair, load, tail_current must have equal W and L."""
    parsed, sr_result, fbr_result, topology = two_stage_fbr
    tech = _tech()
    spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12, gain_min_db=80)
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)

    for prefix in ("input_pair", "load", "tail_current"):
        group = {r: s for r, s in result.transistors.items() if prefix in r}
        if len(group) >= 2:
            vals = list(group.values())
            for s in vals[1:]:
                assert s.w_um == vals[0].w_um, f"{prefix}: W mismatch"
                assert s.l_um == vals[0].l_um, f"{prefix}: L mismatch"


def test_current_mirror_ratios_enforced(two_stage_fbr):
    """Current-mirror output W/L tracks its reference by the current ratio so the
    bias network produces the assumed currents (issue #67)."""
    parsed, sr_result, fbr_result, topology = two_stage_fbr
    tech = _tech()
    spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
                      second_stage_current_ratio=2.5, gain_min_db=80,
                      gbw_min_hz=2.5e6, phase_margin_min_deg=60, slew_rate_min_vps=3.5e6)
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    t = result.transistors
    # 2nd-stage PMOS current-source load mirrors mp5_bias_gen at ratio 2.5.
    load, ref = t["mp1_second_stage"], t["mp5_bias_gen"]
    assert load.l_um == ref.l_um
    assert load.w_um == pytest.approx(2.5 * ref.w_um, rel=1e-6)
    # Tail mirror is 1:1 (output == reference).
    assert t["m2_tail_current"].w_um == pytest.approx(t["m1_tail_current"].w_um)
    assert t["m2_tail_current"].l_um == pytest.approx(t["m1_tail_current"].l_um)


def test_size_two_stage_metrics_complete(two_stage_fbr):
    """All major performance metrics are reported in the result.

    SR and CMRR are specified independently (not together with full GBW)
    to avoid the infeasibility that arises when all three conflict.
    """
    parsed, sr_result, fbr_result, topology = two_stage_fbr
    tech = _tech()
    # Use gain + GBW + PM + CMRR (no SR — SR conflicts with CMRR at ibias=10µA)
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        gain_min_db=80, gbw_min_hz=2.5e6, phase_margin_min_deg=60,
        cmrr_min_db=50,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    assert "gain_db" in result.metrics
    assert "gbw_hz" in result.metrics
    assert "phase_margin_deg" in result.metrics
    assert "slew_rate_vps" in result.metrics  # always computed for two-stage
    assert "cmrr_db" in result.metrics


# ---------------------------------------------------------------------------
# Infeasible spec
# ---------------------------------------------------------------------------

def test_impossible_gain_flagged_not_infeasible(two_stage_fbr):
    """An impossible gain spec is sized to the achievable maximum and flagged,
    not silently passed.  The gm ceiling (issue #69) caps the gm requirement at
    the weak-inversion limit, so the solver stays feasible but the reported gain
    falls short (negative margin) and a gm-ceiling warning is emitted."""
    parsed, sr_result, fbr_result, topology = two_stage_fbr
    tech = _tech()
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        gain_min_db=300,  # ~10^15 linear gain — physically impossible
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec,
                          time_limit_s=5.0)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    # Honest shortfall: reported gain is far below spec, and it's flagged.
    assert result.metrics["gain_db"] < spec.gain_min_db
    assert result.margins["gain_db"] < 0
    assert any("weak-inversion ceiling" in w for w in result.warnings)
    assert result.transistors  # a best-effort design is still produced


@pytest.mark.parametrize("fbr_fixture", ["two_stage_fbr", "three_stage_rnmc_se_fbr"])
@pytest.mark.parametrize("phase_margin_deg", [90.0, 100.0])
def test_unreachable_phase_margin_flagged_not_a_crash(request, fbr_fixture, phase_margin_deg):
    """A phase-margin target of 90° or more leaves a non-dominant pole no lag,
    so no gm meets it.  Like an impossible gain it is sized to the most the
    stage can give and flagged: 90° used to divide by zero, and a target
    above 90° asked the stage for nothing at all."""
    parsed, sr_result, fbr_result, topology = request.getfixturevalue(fbr_fixture)
    spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12, gbw_min_hz=1e6,
                      phase_margin_min_deg=phase_margin_deg)
    result = size_circuit(parsed, sr_result, fbr_result, topology, _tech(), spec,
                          time_limit_s=5.0)
    assert result.transistors
    assert result.margins["phase_margin_deg"] < 0
    assert any("second-stage gm requirement exceeds the weak-inversion ceiling" in w
               for w in result.warnings)


# ---------------------------------------------------------------------------
# End-to-end sizing: two_stage_opamp_fully_differential
# ---------------------------------------------------------------------------

@pytest.fixture(scope="module")
def two_stage_fd_fbr():
    return _fbr("two_stage_opamp_fully_differential", {
        "input_pair":     "differential_pair_pmos",
        "load":           "folded_cascode_load_pmos_input_differential_output",
        "tail_current":   "current_mirror_tail_pmos",
        # Two-stage FD gets the inverting CMFB orientation (issue #165).
        "cmfb":           "resistive_sense_cmfb_pmos_mirror_inverting",
        "comp_p":         "miller_cap",
        "comp_n":         "miller_cap",
        "second_stage_p": "common_source_nmos",
        "second_stage_n": "common_source_nmos",
    })


def test_size_fd_basic(two_stage_fd_fbr):
    """FD two-stage: solver returns OPTIMAL/FEASIBLE with Cc and valid W/L."""
    parsed, sr_result, fbr_result, topology = two_stage_fd_fbr
    tech = _tech()
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        second_stage_current_ratio=2.5,
        gain_min_db=80,
        gbw_min_hz=2.5e6,
        phase_margin_min_deg=60,
        slew_rate_min_vps=3.5e6,
        power_max_w=2e-3,
        output_swing_max_v=4.6,
        output_swing_min_v=0.4,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)

    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    assert result.transistors
    assert set(result.capacitors) == {"c1_comp_p", "c1_comp_n"}
    assert all(c > 0 for c in result.capacitors.values())

    for ref, s in result.transistors.items():
        assert tech.width.min <= s.w_um <= tech.width.max, f"{ref}: W out of bounds"
        assert tech.length.min <= s.l_um <= tech.length.max, f"{ref}: L out of bounds"
        assert s.vds_sat_v > 0


def test_fd_specs_met(two_stage_fd_fbr):
    """FD: gain, GBW, and PM all meet the spec (slew: see
    ``test_sizer_meets_slew_through_every_stage``)."""
    parsed, sr_result, fbr_result, topology = two_stage_fd_fbr
    tech = _tech()
    # PM 50°, not 60°: see test_size_two_stage_all_specs (issue #274).
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        second_stage_current_ratio=2.5,
        gain_min_db=80,
        gbw_min_hz=2.5e6,
        phase_margin_min_deg=50,
        slew_rate_min_vps=3.5e6,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)

    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    if "gain_db" in result.metrics:
        assert result.metrics["gain_db"] >= spec.gain_min_db, "Gain not met"
    if "gbw_hz" in result.metrics:
        assert result.metrics["gbw_hz"] >= spec.gbw_min_hz, "GBW not met"
    if "phase_margin_deg" in result.metrics:
        assert result.metrics["phase_margin_deg"] >= spec.phase_margin_min_deg - 1.0, "PM not met"


def test_fd_second_stage_symmetry(two_stage_fd_fbr):
    """second_stage_p and second_stage_n must have equal W and L per transistor type."""
    parsed, sr_result, fbr_result, topology = two_stage_fd_fbr
    tech = _tech()
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        second_stage_current_ratio=2.5,
        gain_min_db=80, gbw_min_hz=2.5e6, phase_margin_min_deg=60,
        slew_rate_min_vps=3.5e6,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")

    p_devs = {r: s for r, s in result.transistors.items() if "second_stage_p" in r}
    n_devs = {r: s for r, s in result.transistors.items() if "second_stage_n" in r}
    assert p_devs and n_devs, "Both second_stage_p and second_stage_n must be sized"

    # Strip slot suffix to match corresponding devices across the two slots.
    p_bases = {r.replace("_second_stage_p", ""): s for r, s in p_devs.items()}
    n_bases = {r.replace("_second_stage_n", ""): s for r, s in n_devs.items()}
    matched = {b for b in p_bases if b in n_bases}
    assert matched, "No matching base refs found between second_stage_p and second_stage_n"
    for base in matched:
        assert p_bases[base].w_um == n_bases[base].w_um, f"{base}: W mismatch p vs n"
        assert p_bases[base].l_um == n_bases[base].l_um, f"{base}: L mismatch p vs n"


def test_fd_power_two_second_stages(two_stage_fd_fbr):
    """FD power should include current from both second-stage paths."""
    parsed, sr_result, fbr_result, topology = two_stage_fd_fbr
    tech = _tech()
    ratio = 2.5
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        second_stage_current_ratio=ratio,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    # Minimum expected power: tail (ibias) + 2 × second_stage (ids_2) on 5V supply
    ids_2 = spec.ibias * ratio
    min_expected_power = spec.vdd * (spec.ibias + 2 * ids_2)
    assert result.metrics["power_w"] >= min_expected_power * 0.9


def test_fd_cc_from_sr(two_stage_fd_fbr):
    """FD: Cc should satisfy the slew-rate constraint (Cc ≤ ibias / SR)."""
    parsed, sr_result, fbr_result, topology = two_stage_fd_fbr
    tech = _tech()
    spec = SizingSpec(
        vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
        slew_rate_min_vps=3.5e6, gbw_min_hz=2.5e6, phase_margin_min_deg=60,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    cc_f = result.capacitors["c1_comp_p"]
    cc_max_from_sr = spec.ibias / spec.slew_rate_min_vps
    assert cc_f <= cc_max_from_sr * 1.001


# ---------------------------------------------------------------------------
# End-to-end sizing: three-stage opamps (NMC + RNMC, SE + FD)
# ---------------------------------------------------------------------------

_THREE_STAGE_SPEC = dict(
    vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12,
    second_stage_current_ratio=2.5,
    third_stage_current_ratio=5.0,
    gain_min_db=100,
    gbw_min_hz=2.5e6,
    phase_margin_min_deg=60,
    slew_rate_min_vps=3.5e6,
)


@pytest.fixture(scope="module")
def three_stage_buffered_se_fbr():
    # Three gain stages (input + common-source + non-inverting; RNMC's comp1
    # wraps the last two, issue #236) plus a source-follower output buffer in
    # the output_stage slot. The old NMC follower-second-stage shape was
    # removed: followers are now output_stage buffers (not gain stages).
    # Exercises the
    # three-stage sizing path with a follower present (follower reads the
    # wide-swing amp output net_ampout, not a load window).
    return _fbr("three_stage_opamp_rnmc_buffered_single_ended", {
        "input_pair":   "differential_pair_pmos",
        "load":         "folded_cascode_load_pmos_input_single_output",
        "tail_current": "current_mirror_tail_pmos",
        "second_stage": "common_source_nmos",
        "third_stage":  "noninverting_stage_pmos",
        "output_stage": "common_drain_pmos",
        "comp1":        "miller_cap",
        "comp2":        "miller_cap",
    })


@pytest.fixture(scope="module")
def three_stage_rnmc_se_fbr():
    return _fbr("three_stage_opamp_rnmc_single_ended", {
        "input_pair":   "differential_pair_pmos",
        "load":         "folded_cascode_load_pmos_input_single_output",
        "tail_current": "current_mirror_tail_pmos",
        "second_stage": "common_source_nmos",
        "third_stage":  "noninverting_stage_pmos",
        "comp1":        "miller_cap",
        "comp2":        "miller_cap",
    })


@pytest.fixture(scope="module")
def three_stage_buffered_fd_fbr():
    # FD counterpart of three_stage_buffered_se_fbr: a CS and a non-inverting
    # gain stage per path plus a follower output buffer per path
    # (output_stage_p/n).  The chain is net-inverting, so the CMFB takes the
    # inverting orientation.
    return _fbr("three_stage_opamp_rnmc_buffered_fully_differential", {
        "input_pair":      "differential_pair_pmos",
        "load":            "folded_cascode_load_pmos_input_differential_output",
        "tail_current":    "current_mirror_tail_pmos",
        "cmfb":            "resistive_sense_cmfb_pmos_mirror_inverting",
        "second_stage_p":  "common_source_nmos",
        "second_stage_n":  "common_source_nmos",
        "third_stage_p":   "noninverting_stage_pmos",
        "third_stage_n":   "noninverting_stage_pmos",
        "output_stage_p":  "common_drain_pmos",
        "output_stage_n":  "common_drain_pmos",
        "comp1_p":         "miller_cap",
        "comp1_n":         "miller_cap",
        "comp2_p":         "miller_cap",
        "comp2_n":         "miller_cap",
    })


@pytest.fixture(scope="module")
def three_stage_rnmc_fd_fbr():
    return _fbr("three_stage_opamp_rnmc_fully_differential", {
        "input_pair":      "differential_pair_pmos",
        "load":            "folded_cascode_load_pmos_input_differential_output",
        "tail_current":    "current_mirror_tail_pmos",
        "cmfb":            "resistive_sense_cmfb_pmos_mirror_inverting",
        "second_stage_p":  "common_source_nmos",
        "second_stage_n":  "common_source_nmos",
        "third_stage_p":   "noninverting_stage_pmos",
        "third_stage_n":   "noninverting_stage_pmos",
        "comp1_p":         "miller_cap",
        "comp1_n":         "miller_cap",
        "comp2_p":         "miller_cap",
        "comp2_n":         "miller_cap",
    })


# --- SE NMC ---

def test_size_three_stage_se_basic(three_stage_buffered_se_fbr):
    """Three-stage NMC SE: solver returns OPTIMAL/FEASIBLE; both caps present."""
    parsed, sr_result, fbr_result, topology = three_stage_buffered_se_fbr
    tech = _tech()
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech,
                          SizingSpec(**_THREE_STAGE_SPEC))
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    assert result.transistors
    assert set(result.capacitors) == {"c1_comp1", "c1_comp2"}
    assert result.capacitors["c1_comp1"] > 0 and result.capacitors["c1_comp2"] > 0
    for ref, s in result.transistors.items():
        assert tech.width.min <= s.w_um <= tech.width.max, f"{ref}: W out of bounds"
        assert tech.length.min <= s.l_um <= tech.length.max, f"{ref}: L out of bounds"


def test_three_stage_se_cc2_ratio(three_stage_buffered_se_fbr):
    """Cc2 starts at Cc1/4; RNMC sizing may only raise it, and never past Cc1.

    (This fixture is an RNMC template: raising Cc2 is its second knob for
    damping the inner pole pair, after gm2.)
    """
    parsed, sr_result, fbr_result, topology = three_stage_buffered_se_fbr
    tech = _tech()
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech,
                          SizingSpec(**_THREE_STAGE_SPEC))
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    cc1, cc2 = result.capacitors["c1_comp1"], result.capacitors["c1_comp2"]
    assert cc1 / 4.0 * (1 - 1e-9) <= cc2 <= cc1 * (1 + 1e-9)


def test_three_stage_se_specs_met(three_stage_rnmc_se_fbr):
    """Three-stage SE: gain, GBW, and PM all meet spec (slew: see
    ``test_sizer_meets_slew_through_every_stage``).

    Runs on the unbuffered RNMC circuit.  The buffered one used to pass only
    because its PM model ignored the output follower: at minimum width and
    10 µA it has a ~0.3 MHz pole into the 20 pF load, and SPICE measures
    0.52 MHz GBW against the 2.5 MHz spec (see
    ``test_rnmc_buffered_follower_is_in_the_pm_model``).
    """
    parsed, sr_result, fbr_result, topology = three_stage_rnmc_se_fbr
    tech = _tech()
    spec = SizingSpec(**_THREE_STAGE_SPEC)
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    if "gain_db" in result.metrics:
        assert result.metrics["gain_db"] >= spec.gain_min_db, "Gain not met"
    if "gbw_hz" in result.metrics:
        assert result.metrics["gbw_hz"] >= spec.gbw_min_hz, "GBW not met"
    if "phase_margin_deg" in result.metrics:
        assert result.metrics["phase_margin_deg"] >= spec.phase_margin_min_deg - 1.0, "PM not met"


def test_rnmc_buffered_follower_is_in_the_pm_model(three_stage_buffered_se_fbr):
    """The RNMC phase margin sees the output follower, so a buffered design
    whose weak follower breaks the loop is no longer reported as meeting PM.

    The square-law sizer leaves the follower at minimum width (no gm target);
    the old two-pole formula still reported ~65°."""
    parsed, sr_result, fbr_result, topology = three_stage_buffered_se_fbr
    spec = SizingSpec(**_THREE_STAGE_SPEC)
    result = size_circuit(parsed, sr_result, fbr_result, topology, _tech(), spec)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    assert result.metrics["phase_margin_deg"] < spec.phase_margin_min_deg


def test_three_stage_se_power(three_stage_buffered_se_fbr):
    """Power accounts for tail + second stage + third stage."""
    parsed, sr_result, fbr_result, topology = three_stage_buffered_se_fbr
    tech = _tech()
    spec = SizingSpec(**_THREE_STAGE_SPEC)
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    ids_2 = spec.ibias * spec.second_stage_current_ratio
    ids_3 = spec.ibias * spec.third_stage_current_ratio
    min_expected = spec.vdd * (spec.ibias + ids_2 + ids_3)
    assert result.metrics["power_w"] >= min_expected * 0.9


# --- SE RNMC ---

def test_size_three_stage_rnmc_se_basic(three_stage_rnmc_se_fbr):
    """Three-stage RNMC SE: same conservative equations → OPTIMAL/FEASIBLE."""
    parsed, sr_result, fbr_result, topology = three_stage_rnmc_se_fbr
    tech = _tech()
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech,
                          SizingSpec(**_THREE_STAGE_SPEC))
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    assert set(result.capacitors) == {"c1_comp1", "c1_comp2"}
    assert result.capacitors["c1_comp1"] > 0 and result.capacitors["c1_comp2"] > 0


def test_rnmc_requirements_damp_the_inner_pole_pair(three_stage_rnmc_se_fbr):
    """RNMC re-plans gm2 so the inner pair is damped, not left in the RHP.

    The generic three-stage rules push gm3 to its ceiling on the gain spec and
    leave gm2 tiny — gm3 far above gm2·(1 + CL/Cc1).  With the RNMC row's
    search run on the estimates, gm2 is raised (the preferred knob) and the
    pair is stable.
    """
    from circuitgenome.sizer.devices.square_law_model import SquareLawModel
    from circuitgenome.sizer.opamp.physics.loop import compensation
    from circuitgenome.sizer.opamp.physics.plan.requirements import compute_requirements
    from circuitgenome.sizer.opamp.physics.structure.circuit_view import analyze_circuit
    from circuitgenome.sizer.opamp.physics.structure.conventions import is_signal_device

    _parsed, _sr, fbr_result, topology = three_stage_rnmc_se_fbr
    tech, spec = _tech(), SizingSpec(**_THREE_STAGE_SPEC)
    view = analyze_circuit(fbr_result, topology)
    assert view.compensation_scheme == "reversed_nested_miller"

    def gms(search):
        req = compute_requirements(
            view.slot_transistors, view.all_transistors, tech, spec,
            SquareLawModel(tech), compensation=view.compensation,
            search_on_estimates=search)
        gm, cc, cc2 = req.gm_req_map, req.cc_pf, req.cc2_pf
        sig = {slot: max(gm[d.ref] for d in view.slot_transistors[slot]
                         if is_signal_device(d))
               for slot in ("second_stage", "third_stage")}
        ts_in = next(d for d in view.slot_transistors["third_stage"]
                     if d.terminals["g"] in {s.terminals["d"] for s in
                                              view.slot_transistors["second_stage"]})
        return sig["second_stage"], gm[ts_in.ref], cc * 1e-12, cc2 * 1e-12

    gm2_old, gm3_old, cc1, _ = gms(False)
    gm2_new, gm3_new, _, cc2_new = gms(True)
    assert gm3_old > gm2_old * (1 + spec.cl / cc1)       # pole pair in the RHP
    assert gm2_new > gm2_old
    assert gm3_new < gm2_new * (1 + spec.cl / cc1)       # pole pair stable
    # ...and damped past ζ = 0.5 (the closed form's gm2 floor for it).
    assert gm2_new > compensation.rnmc_min_gm2_for_damping(gm3_new, cc1, cc2_new, spec.cl,
                                                   zeta_target=0.5)


# --- FD NMC ---

@pytest.mark.slow
def test_size_three_stage_fd_basic(three_stage_buffered_fd_fbr):
    """Three-stage NMC FD: OPTIMAL/FEASIBLE; both caps present."""
    parsed, sr_result, fbr_result, topology = three_stage_buffered_fd_fbr
    tech = _tech()
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech,
                          SizingSpec(**_THREE_STAGE_SPEC))
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    assert result.transistors
    assert set(result.capacitors) == {"c1_comp1_p", "c1_comp1_n", "c1_comp2_p", "c1_comp2_n"}
    assert all(c > 0 for c in result.capacitors.values())


@pytest.mark.slow
def test_three_stage_fd_second_stage_symmetry(three_stage_buffered_fd_fbr):
    """second_stage_p and second_stage_n must have equal W and L."""
    parsed, sr_result, fbr_result, topology = three_stage_buffered_fd_fbr
    tech = _tech()
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech,
                          SizingSpec(**_THREE_STAGE_SPEC))
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    p_devs = {r.replace("_second_stage_p", ""): s
              for r, s in result.transistors.items() if "second_stage_p" in r}
    n_devs = {r.replace("_second_stage_n", ""): s
              for r, s in result.transistors.items() if "second_stage_n" in r}
    for base in p_devs:
        if base in n_devs:
            assert p_devs[base].w_um == n_devs[base].w_um, f"{base}: W mismatch"
            assert p_devs[base].l_um == n_devs[base].l_um, f"{base}: L mismatch"


@pytest.mark.slow
def test_three_stage_fd_third_stage_symmetry(three_stage_buffered_fd_fbr):
    """third_stage_p and third_stage_n must have equal W and L."""
    parsed, sr_result, fbr_result, topology = three_stage_buffered_fd_fbr
    tech = _tech()
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech,
                          SizingSpec(**_THREE_STAGE_SPEC))
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    p_devs = {r.replace("_third_stage_p", ""): s
              for r, s in result.transistors.items() if "third_stage_p" in r}
    n_devs = {r.replace("_third_stage_n", ""): s
              for r, s in result.transistors.items() if "third_stage_n" in r}
    assert p_devs and n_devs, "Both third_stage_p and third_stage_n must be sized"
    matched = {b for b in p_devs if b in n_devs}
    assert matched
    for base in matched:
        assert p_devs[base].w_um == n_devs[base].w_um, f"{base}: W mismatch"
        assert p_devs[base].l_um == n_devs[base].l_um, f"{base}: L mismatch"


@pytest.mark.slow
def test_three_stage_fd_power(three_stage_buffered_fd_fbr):
    """FD three-stage power accounts for 2×second + 2×third stage currents."""
    parsed, sr_result, fbr_result, topology = three_stage_buffered_fd_fbr
    tech = _tech()
    spec = SizingSpec(**_THREE_STAGE_SPEC)
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    ids_2 = spec.ibias * spec.second_stage_current_ratio
    ids_3 = spec.ibias * spec.third_stage_current_ratio
    min_expected = spec.vdd * (spec.ibias + 2 * ids_2 + 2 * ids_3)
    assert result.metrics["power_w"] >= min_expected * 0.9


# --- FD RNMC ---

def test_size_three_stage_rnmc_fd_basic(three_stage_rnmc_fd_fbr):
    """Three-stage RNMC FD: OPTIMAL/FEASIBLE; both caps present."""
    parsed, sr_result, fbr_result, topology = three_stage_rnmc_fd_fbr
    tech = _tech()
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech,
                          SizingSpec(**_THREE_STAGE_SPEC))
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    assert set(result.capacitors) == {"c1_comp1_p", "c1_comp1_n", "c1_comp2_p", "c1_comp2_n"}
    assert all(c > 0 for c in result.capacitors.values())


# ---------------------------------------------------------------------------
# Polarity-agnostic metrics & topology-mismatch guard
# ---------------------------------------------------------------------------

def test_three_stage_pmos_cs_metrics_present():
    """PMOS-common-source stages must still report gain, PM, and PSRR+.

    Regression: metrics were previously read only from the NMOS device, so a
    PMOS-CS stage yielded gm2=gm3=0 and silently dropped these three metrics.

    The circuit is pinned rather than searched for: scanning the enumeration for
    the first PMOS-CS variant with a transistor load recognized ~325 circuits
    and took over half an hour; the variant it found is this one.
    """
    parsed, sr_result, fbr_result, topology = _fbr("three_stage_opamp_rnmc_single_ended", {
        "input_pair":   "differential_pair_nmos",
        "load":         "active_load_pmos",
        "tail_current": "current_mirror_tail_nmos",
        "second_stage": "common_source_pmos",
        "third_stage":  "noninverting_stage_nmos",
        "comp1":        "miller_cap",
        "comp2":        "miller_cap",
    })
    result = size_circuit(parsed, sr_result, fbr_result, topology, _tech(),
                          SizingSpec(**_THREE_STAGE_SPEC))
    assert result.solver_status in ("OPTIMAL", "FEASIBLE")
    for key in ("gain_db", "phase_margin_deg", "psrr_db"):
        assert key in result.metrics, f"{key} missing for PMOS-CS stage"
        assert result.metrics[key] > 0


def test_topology_mismatch_warns():
    """Sizing a single-ended netlist against a fully-differential topology
    yields stage slots with no signal device — surface a warning, not silence."""
    _, se_circuit = _make_circuit("three_stage_opamp_nmc_single_ended",
                                  include_unsupported=True)
    parsed = parse(to_flat_spice(se_circuit))
    sr_result = recognize(parsed)
    fd_topology = next(
        t for t in load_topologies()
        if t.name == "three_stage_opamp_nmc_fully_differential"
    )
    fbr_result = assign_slots(sr_result, fd_topology)
    result = size_circuit(parsed, sr_result, fbr_result, fd_topology, _tech(),
                          SizingSpec(**_THREE_STAGE_SPEC))
    assert result.warnings
    assert any("_p" in w for w in result.warnings)


# ---------------------------------------------------------------------------
# PTM45 technology config (45 nm bulk, ngspice-extracted)
# ---------------------------------------------------------------------------

def _config_dir():
    from pathlib import Path
    import circuitgenome.sizer as _sz
    return Path(_sz.__file__).parent / "config"


def test_ptm45_tech_loads_and_sizes(two_stage_fbr):
    """The ptm45 tech config parses and sizes via the gm/Id ("GMID") pipeline."""
    tech = load_tech(_config_dir() / "tech_ptm45.yaml")
    # sanity on parsed params: NMOS µCox > PMOS µCox > 0; |Vth| reasonable; λ > 0
    assert tech.nmos.mu_cox > tech.pmos.mu_cox > 0
    assert 0.2 < tech.nmos.vth < 0.6 and -0.6 < tech.pmos.vth < -0.2
    assert tech.nmos.lam > 0 and tech.pmos.lam > 0
    assert tech.gmid_lut  # LUT present → gm/Id path

    parsed, sr_result, fbr_result, topology = two_stage_fbr
    spec = SizingSpec(
        vdd=1.0, vss=0.0, ibias=10e-6, cl=1e-12,
        second_stage_current_ratio=2.5,
        gain_min_db=40, gbw_min_hz=2.5e6,
        phase_margin_min_deg=60, slew_rate_min_vps=1e6,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    assert result.solver_status == "GMID"
    assert result.transistors
    # every device sits inside the node's W/L grid
    for s in result.transistors.values():
        assert tech.width.min <= s.w_um <= tech.width.max
        assert tech.length.min <= s.l_um <= tech.length.max


def test_first_stage_gain_factor():
    """k_fs is 1.0 for a current-mirror/FD first stage, 0.5 for non-mirror SE."""
    from circuitgenome.sizer.opamp.physics.structure.recognition import (
        first_stage_gain_factor,
    )
    from circuitgenome.synthesizer.models import Device

    mirror = {"load": [
        Device(ref="m1_load", type="nmos", terminals={"g": "x", "d": "x", "s": "0"}),
        Device(ref="m2_load", type="nmos", terminals={"g": "x", "d": "y", "s": "0"}),
    ]}
    current_source = {"load": [
        Device(ref="m1_load", type="nmos", terminals={"g": "net_bias1", "d": "y", "s": "0"}),
    ]}
    resistor = {"load": []}  # resistor load has no load MOSFETs
    fully_diff = {"second_stage_p": [], "load": []}

    assert first_stage_gain_factor(mirror) == 1.0
    assert first_stage_gain_factor(current_source) == 0.5
    assert first_stage_gain_factor(resistor) == 0.5
    assert first_stage_gain_factor(fully_diff) == 1.0


def test_first_stage_tail_share():
    """Only a single-ended mirror load brings the whole tail current to the
    first-stage output; every other output gets half of it."""
    from circuitgenome.sizer.opamp.physics.structure.recognition import (
        first_stage_tail_share,
    )
    from circuitgenome.synthesizer.models import Device

    mirror = {"load": [
        Device(ref="m1_load", type="nmos", terminals={"g": "x", "d": "x", "s": "0"}),
        Device(ref="m2_load", type="nmos", terminals={"g": "x", "d": "y", "s": "0"}),
    ]}
    resistor = {"load": []}  # resistor load has no load MOSFETs
    fully_diff = {"second_stage_p": [], "load": []}

    assert first_stage_tail_share(mirror) == 1.0
    assert first_stage_tail_share(resistor) == 0.5
    assert first_stage_tail_share(fully_diff) == 0.5


# A wide-swing (Sooch) mirror: the reference device m1 is gated by x, and x is
# the drain of the cascode m3 stacked on m1 -- a diode closed through the
# cascode, not by any single device's own g == d (issue #241).
_CASCODED_DIODE_LOAD = [
    Device(ref="m1_load", type="pmos", terminals={"g": "x", "d": "i1", "s": "vdd!"}),
    Device(ref="m2_load", type="pmos", terminals={"g": "x", "d": "i2", "s": "vdd!"}),
    Device(ref="m3_load", type="pmos", terminals={"g": "bias2", "d": "x", "s": "i1"}),
    Device(ref="m4_load", type="pmos", terminals={"g": "bias2", "d": "out", "s": "i2"}),
]


def test_first_stage_gain_factor_sees_a_diode_closed_through_a_cascode():
    """A wide-swing mirror combines both branches like any other mirror.

    Missing it halved the first stage's gain and GBW (issue #241).
    """
    from circuitgenome.sizer.opamp.physics.structure.recognition import (
        first_stage_gain_factor,
    )

    assert first_stage_gain_factor({"load": _CASCODED_DIODE_LOAD}) == 1.0


def test_mirror_reference_finds_the_device_the_mirror_copies():
    """``(reference device, mirror gate net)`` for both diode shapes."""
    from circuitgenome.sizer.opamp.physics.structure.recognition import mirror_reference

    plain = [
        Device(ref="m1_load", type="nmos", terminals={"g": "x", "d": "x", "s": "0"}),
        Device(ref="m2_load", type="nmos", terminals={"g": "x", "d": "y", "s": "0"}),
    ]
    dev, net = mirror_reference(plain)
    assert (dev.ref, net) == ("m1_load", "x")

    dev, net = mirror_reference(_CASCODED_DIODE_LOAD)
    assert (dev.ref, net) == ("m1_load", "x")


def test_mirror_reference_ignores_a_plain_cascode_stack():
    """Series-stacked current sources gated from rails are not a mirror."""
    from circuitgenome.sizer.opamp.physics.structure.recognition import mirror_reference

    stack = [
        Device(ref="m1_load", type="pmos", terminals={"g": "bias1", "d": "i1", "s": "vdd!"}),
        Device(ref="m3_load", type="pmos", terminals={"g": "bias2", "d": "out", "s": "i1"}),
    ]
    assert mirror_reference(stack) is None


def test_ptm45_uses_gmid_path_and_matches_pairs(two_stage_fbr):
    """ptm45 routes through the procedural gm/Id sizer with matched input pair."""
    tech = load_tech("ptm45")
    assert tech.gmid_lut  # LUT present → gm/Id path
    parsed, sr_result, fbr_result, topology = two_stage_fbr
    spec = SizingSpec(
        vdd=1.0, vss=0.0, ibias=20e-6, cl=2e-12,
        second_stage_current_ratio=2.5,
        gain_min_db=50, gbw_min_hz=5e6, phase_margin_min_deg=60,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    assert result.solver_status == "GMID"
    ip = sorted(r for r in result.transistors if "input_pair" in r)
    assert len(ip) == 2
    a, b = (result.transistors[r] for r in ip)
    assert a.w_um == b.w_um and a.l_um == b.l_um  # matched differential pair


# ---------------------------------------------------------------------------
# Cascode-load current plan (KCL at the folding node)
# ---------------------------------------------------------------------------

def _ids_plan(topology_name: str, variant_filter: dict[str, str]):
    from circuitgenome.sizer.opamp.physics.plan.currents import assign_ids
    from circuitgenome.sizer.opamp.physics.structure.circuit_view import analyze_circuit
    _parsed, _sr, fbr_result, topology = _fbr(topology_name, variant_filter)
    view = analyze_circuit(fbr_result, topology)
    spec = SizingSpec(vdd=5.0, vss=0.0, ibias=20e-6, cl=5e-12)
    return assign_ids(view.slot_transistors, view.all_transistors, spec)


def test_folded_cascode_load_current_plan():
    """Folding sinks carry pair + cascode current; the rest carry ibias/2."""
    ids = _ids_plan("two_stage_opamp_single_ended", {
        "input_pair": "differential_pair_pmos",
        "load": "folded_cascode_load_pmos_input_single_output"})
    # mn3/mn4 sink the pair branch (ibias/2) plus the cascode branch (ibias/2).
    assert ids["mn3_load"] == pytest.approx(20e-6)
    assert ids["mn4_load"] == pytest.approx(20e-6)
    for ref in ("mn1_load", "mn2_load",
                "mp1_load", "mp2_load", "mp3_load", "mp4_load"):
        assert ids[ref] == pytest.approx(10e-6)


def test_folded_cascode_load_nmos_input_current_plan():
    """NMOS-input mirror image: the PMOS folding sources carry pair + cascode."""
    ids = _ids_plan("two_stage_opamp_single_ended", {
        "input_pair": "differential_pair_nmos",
        "load": "folded_cascode_load_nmos_input_single_output"})
    assert ids["mp1_load"] == pytest.approx(20e-6)
    assert ids["mp2_load"] == pytest.approx(20e-6)
    for ref in ("mp3_load", "mp4_load",
                "mn1_load", "mn2_load", "mn3_load", "mn4_load"):
        assert ids[ref] == pytest.approx(10e-6)


def test_telescopic_cascode_load_current_plan():
    """No folding node: the whole telescopic stack carries the pair current."""
    ids = _ids_plan("two_stage_opamp_single_ended", {
        "input_pair": "differential_pair_pmos",
        "load": "telescopic_cascode_load_pmos"})
    for ref in ("mp1_load", "mp2_load",
                "mn1_load", "mn2_load", "mn3_load", "mn4_load"):
        assert ids[ref] == pytest.approx(10e-6)


def test_wideswing_telescopic_cascode_load_current_plan():
    """The wide-swing twin has the same no-folding-node structure: the whole
    telescopic stack carries the pair current (issue #129)."""
    ids = _ids_plan("two_stage_opamp_single_ended", {
        "input_pair": "differential_pair_pmos",
        "load": "telescopic_cascode_load_wideswing_pmos"})
    for ref in ("mp1_load", "mp2_load",
                "mn1_load", "mn2_load", "mn3_load", "mn4_load"):
        assert ids[ref] == pytest.approx(10e-6)


def test_current_plan_biases_a_resistor_load_at_the_seed_it_is_given():
    """The bias-current plan both sizers share drops the turn-on voltage a
    sizer passes across each load resistor (the gm/Id sizer passes its
    table's), and ``|vth| + Vov`` without one (the square-law sizer); the
    plan's load conductance is the smallest resistor's."""
    from circuitgenome.sizer.opamp.physics.plan.currents import assign_currents
    from circuitgenome.sizer.opamp.physics.structure.circuit_view import analyze_circuit
    _parsed, _sr, fbr_result, topology = _fbr("two_stage_opamp_single_ended", {
        "input_pair": "differential_pair_pmos", "load": "resistor_load_gnd"})
    view = analyze_circuit(fbr_result, topology)
    tech = _tech()
    spec = SizingSpec(vdd=5.0, vss=0.0, ibias=20e-6, cl=5e-12)
    branch_i = spec.ibias / 2.0

    seeded = assign_currents(view, spec, tech, seed_v={"nmos": 0.6, "pmos": 0.7})
    estimated = assign_currents(view, spec, tech)
    assert set(seeded.load_resistors) == {"r1_load", "r2_load"}
    assert all(r == pytest.approx(0.6 / branch_i) for r in seeded.load_resistors.values())
    assert all(r == pytest.approx((abs(tech.nmos.vth) + 0.15) / branch_i)
               for r in estimated.load_resistors.values())
    assert seeded.gd_load_r == pytest.approx(branch_i / 0.6)
    assert seeded.ids_map == estimated.ids_map


def test_simple_load_current_plan_unchanged():
    """Non-cascode loads keep the generic ibias/2-per-device rule."""
    ids = _ids_plan("two_stage_opamp_single_ended", {
        "input_pair": "differential_pair_pmos",
        "load": "active_load_nmos"})
    assert ids["m1_load"] == pytest.approx(10e-6)
    assert ids["m2_load"] == pytest.approx(10e-6)


def test_folded_cascode_sink_tracks_bias_leg_gmid():
    """gm/Id path: the folding sinks mirror the bias leg at the sink current.

    The rail-1 leg diode (mn1_bias_gen) carries ibias; the folding sinks are
    planned at ibias too, so the mirror ratio is 1 → identical W and L.
    """
    tech = load_tech("ptm45")
    parsed, sr_result, fbr_result, topology = _fbr(
        "two_stage_opamp_single_ended", {
            "input_pair": "differential_pair_pmos",
            "load": "folded_cascode_load_pmos_input_single_output"})
    spec = SizingSpec(
        vdd=1.0, vss=0.0, ibias=20e-6, cl=2e-12,
        second_stage_current_ratio=2.5,
        gain_min_db=50, gbw_min_hz=5e6, phase_margin_min_deg=60,
    )
    result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
    assert result.solver_status == "GMID"
    sink = result.transistors["mn3_load"]
    leg = result.transistors["mn1_bias_gen"]
    assert sink.ids_a == pytest.approx(20e-6)
    assert sink.w_um == leg.w_um and sink.l_um == leg.l_um
    # Cascode devices carry half the sink current and size independently.
    assert result.transistors["mn1_load"].ids_a == pytest.approx(10e-6)


# ---------------------------------------------------------------------------
# Stage-interface window check + repair (issue #124)
# ---------------------------------------------------------------------------

_GF180_SPEC = dict(
    vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12,
    second_stage_current_ratio=2.5,
    gain_min_db=60, gbw_min_hz=2e6, phase_margin_min_deg=60,
)


def _size_gf180(variants, **spec_overrides):
    tech = load_tech("gf180mcu")
    parsed, sr_result, fbr_result, topology = _fbr(
        "two_stage_opamp_single_ended", variants)
    spec = SizingSpec(**{**_GF180_SPEC, **spec_overrides})
    return size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)


def test_stage_interface_repairs_telescopic_cs():
    """Telescopic PMOS load + NMOS common-source: the mirror stack is moved to
    weak inversion until the second stage's pin level clears it (issue #124:
    unrepaired, the pin sits ~60 mV below the stack and mn2_load triodes)."""
    result = _size_gf180({
        "input_pair": "differential_pair_pmos",
        "load": "telescopic_cascode_load_pmos",
        "second_stage": "common_source_nmos"})
    assert result.solver_status == "GMID"
    assert result.bias_feasible
    assert not any("stage interface" in w for w in result.warnings)
    # Physical window: the mirror output leg needs the first-stage output at
    # Vgs(mn3 diode) + Vdsat(mn2 cascode); the second stage pins it at its Vgs.
    stack = (abs(result.transistors["mn3_load"].vgs_v)
             + result.transistors["mn2_load"].vds_sat_v)
    pin = abs(result.transistors["mn1_second_stage"].vgs_v)
    assert stack + 0.049 <= pin


def test_wideswing_telescopic_window_clears_by_construction():
    """The wide-swing twin (issue #129) drives the mirror cascode gates from a
    bias rail, so its output-leg floor is 2*Vdsat (mn2 bottom + mn4 cascode),
    not Vgs(diode)+Vdsat. The same PMOS-load + NMOS-CS pairing that needs the
    issue #124 knife-edge repair on the self-biased load now clears the pin
    with ~0.6 V of margin and no stack repair."""
    result = _size_gf180({
        "input_pair": "differential_pair_pmos",
        "load": "telescopic_cascode_load_wideswing_pmos",
        "second_stage": "common_source_nmos"})
    assert result.solver_status == "GMID"
    assert result.bias_feasible
    assert not any("stage interface" in w for w in result.warnings)
    floor = (result.transistors["mn2_load"].vds_sat_v
             + result.transistors["mn4_load"].vds_sat_v)
    pin = abs(result.transistors["mn1_second_stage"].vgs_v)
    # Comfortable window, not the ~50 mV the self-biased repair scrapes out.
    assert pin - floor >= 0.3


def test_stage_interface_rejects_unclosable_gap():
    """At a 1.5 V supply the NMOS common-source stage pins the first-stage
    output ~0.6 V above the folded-cascode PMOS load's upper stack bound, and
    no gm/Id assignment on either knob closes the gap: honest plan-time reject
    with an explanatory warning instead of a wasted SPICE evaluation."""
    result = _size_gf180({
        "input_pair": "differential_pair_pmos",
        "load": "folded_cascode_load_pmos_input_single_output",
        "second_stage": "common_source_nmos"}, vdd=1.5)
    assert not result.bias_feasible
    assert any("stage interface cannot bias" in w for w in result.warnings)


def test_stage_interface_leaves_fitting_candidates_alone():
    """A folded-cascode load whose window already contains the pin (the
    benchmark's passing family) stays feasible with no warning."""
    result = _size_gf180({
        "input_pair": "differential_pair_pmos",
        "load": "folded_cascode_load_pmos_input_single_output",
        "second_stage": "common_source_nmos"})
    assert result.bias_feasible
    assert not any("stage interface" in w for w in result.warnings)


# ---------------------------------------------------------------------------
# FD stage-interface equality check + repair (issue #161)
# ---------------------------------------------------------------------------

_FD_TOPO = "two_stage_opamp_fully_differential"

_PTM45_FD_SPEC = dict(
    vdd=1.0, vss=0.0, ibias=20e-6, cl=5e-12,
    second_stage_current_ratio=2.5,
    gain_min_db=45, gbw_min_hz=2e6, phase_margin_min_deg=60,
)


def _size_fd(tech_name, variants, include_infeasible=False, **spec_overrides):
    tech = load_tech(tech_name)
    parsed, sr_result, fbr_result, topology = _fbr(
        _FD_TOPO, variants, include_infeasible=include_infeasible)
    base = dict(_PTM45_FD_SPEC) if tech_name == "ptm45" else dict(_GF180_SPEC)
    spec = SizingSpec(**{**base, **spec_overrides})
    return spec, size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)


def test_a_cascoded_second_stage_raises_the_predicted_psrr():
    """PSRR+ divides the output stage's gm by the conductance of its load
    branch on the output.  A cascoded load presents 1/(ro·(1 + gm·ro)) there;
    read as the cascode's bare gds, the cascoded stage reported the plain
    stage's PSRR+, 57 dB low on GF180."""
    variants = {"input_pair": "differential_pair_pmos",
                "load": "folded_cascode_load_pmos_input_differential_output",
                "tail_current": "current_mirror_tail_pmos",
                "cmfb": "resistive_sense_cmfb_pmos_mirror_inverting",
                "comp_p": "miller_cap", "comp_n": "miller_cap"}
    psrr_db = {stage: _size_fd("gf180mcu", {**variants, "second_stage_p": stage,
                                             "second_stage_n": stage})[1].metrics["psrr_db"]
               for stage in ("common_source_nmos", "cascode_common_source_nmos")}
    assert psrr_db["cascode_common_source_nmos"] > psrr_db["common_source_nmos"] + 30.0


@pytest.mark.parametrize("load,cmfb,expected", [
    # 5T amp: tail ibias, every branch device ibias/2 (incl. the output diode).
    ("current_source_load_pmos", "resistive_sense_cmfb_pmos_mirror",
     {"m5": 1.0, "m1": 0.5, "m2": 0.5, "m3": 0.5, "m4": 0.5}),
    ("current_source_load_nmos", "resistive_sense_cmfb_nmos_mirror",
     {"m5": 1.0, "m1": 0.5, "m2": 0.5, "m3": 0.5, "m4": 0.5, "m6": 0.5}),
    # DDA: two ibias tails; each diode sums one side's two branches.
    ("current_source_load_pmos", "dda_cmfb_pmos_mirror",
     {"m7": 1.0, "m8": 1.0, "m1": 0.5, "m2": 0.5, "m3": 0.5, "m4": 0.5,
      "m5": 1.0, "m6": 1.0}),
    ("current_source_load_nmos", "dda_cmfb_nmos_mirror",
     {"m7": 1.0, "m8": 1.0, "m1": 0.5, "m2": 0.5, "m3": 0.5, "m4": 0.5,
      "m5": 1.0, "m6": 1.0, "m9": 1.0}),
])
def test_cmfb_current_plan_kcl(load, cmfb, expected):
    """Issue #208: the low-gain CMFB's output diode sets the load current
    through the mirror ratio, so every CMFB device is planned at the current
    it really carries (KCL from the tail), not the flat ibias default."""
    from circuitgenome.sizer.opamp.physics.plan.currents import _cmfb_current_plan
    pair = "differential_pair_pmos" if load.endswith("nmos") else "differential_pair_nmos"
    _, circuit = _make_circuit(_FD_TOPO, {"input_pair": pair, "load": load,
                                          "cmfb": cmfb + "_inverting"})
    devs = [d for ref, d in circuit.devices if ref.endswith("_cmfb") and d.type != "resistor"]
    spec = SizingSpec(**_GF180_SPEC)
    plan = _cmfb_current_plan({"cmfb": devs}, spec)
    assert plan == {f"{m}_cmfb": frac * spec.ibias for m, frac in expected.items()}


def test_fd_load_mirrors_cmfb_output_diode():
    """Issue #208: the load's CMFB-gated devices are mirror outputs of the
    CMFB's output diode — same L, W scaled by the current ratio — so the
    load carries its planned current when the CM loop is balanced."""
    _, result = _size_fd("gf180mcu", {
        "input_pair": "differential_pair_pmos",
        "load": "current_source_load_nmos",
        "cmfb": "resistive_sense_cmfb_nmos_mirror_inverting"})
    diode, load = result.transistors["m6_cmfb"], result.transistors["m1_load"]
    assert load.l_um == diode.l_um
    assert load.w_um / diode.w_um == pytest.approx(load.ids_a / diode.ids_a, rel=0.02)
    assert not any("CMFB tail" in w for w in result.warnings)


def test_fd_stage_interface_exempts_output_sensing_cmfb():
    """Post-#165 the CMFB senses outp/outn, so the interface equality the
    issue-#161 check enforced dissolves: the first stage self-biases to the
    second stage's Vgs, no repair or reject applies, and the circuit stays
    feasible at every supply — including GF180's 3.3 V, where the old
    interface-sensing wiring was honestly unreachable (Vcm = 1.65 V beyond
    the NMOS LUT).  The check machinery stays for any future
    interface-sensing CMFB."""
    for tech_name in ("ptm45", "gf180mcu"):
        _, result = _size_fd(tech_name, {
            "input_pair": "differential_pair_pmos",
            "load": "current_source_load_nmos",
            "cmfb": "resistive_sense_cmfb_nmos_mirror_inverting"})
        assert result.solver_status == "GMID"
        assert result.bias_feasible, tech_name
        assert not any("FD stage interface" in w for w in result.warnings)


def test_fd_stage_interface_exempts_mirror_load():
    """A mirror load without CMFB (active_load_*) leaves its high-impedance
    side floating, which absorbs interface mismatch — no equality holds, so
    the check must not intervene (an equality repair traded two comfortable
    SPICE passes for fails in the ptm45 A/B).  The sizing must come through
    unwarned; the family's real gate is an FD .op verdict (issue #162)."""
    _, result = _size_fd("gf180mcu", {
        "input_pair": "differential_pair_pmos",
        "load": "active_load_nmos"}, include_infeasible=True)
    assert result.solver_status == "GMID"
    assert not any("FD stage interface" in w for w in result.warnings)


def test_fd_stage_interface_skips_resistor_load():
    """Resistor loads self-bias on the load line (no knife edge) and are
    exempt from the FD equality check."""
    _, result = _size_fd("gf180mcu", {
        "input_pair": "differential_pair_pmos",
        "load": "resistor_load_gnd"}, include_infeasible=True)
    assert result.solver_status == "GMID"
    assert not any("FD stage interface" in w for w in result.warnings)


# ---------------------------------------------------------------------------
# Resistor-load DC-headroom gate (issue #148)
# ---------------------------------------------------------------------------

def test_resistor_load_lut_seed_biases_interstage():
    """gnd-referenced twin: with the LUT-sourced load-resistor seed (issue #158),
    the first-stage output lands on the driven NMOS common-source stage's |Vgs|
    by construction, so the interstage biases and the gain is measurable — the
    #148 railing gate stands down. (Before #158 the seed was vth+Vov = 0.85 V,
    which missed the driven ~0.76 V Vgs and tripped the gate.)  Only the
    corner-fragility advisory remains."""
    result = _size_gf180({
        "input_pair": "differential_pair_pmos",
        "load": "resistor_load_gnd",
        "second_stage": "common_source_nmos"})
    assert result.solver_status == "GMID"
    assert result.metrics.get("gain_db") is not None
    assert not any("issue #148" in w for w in result.warnings)
    assert any("corner-fragile" in w for w in result.warnings)


def test_resistor_load_bias_gate_fires_when_tail_cannot_feed_load():
    """The #148 gate itself.  Under the DC feedback every op-amp (and the SPICE
    bench) runs in, the driven stage's gate settles at its |Vgs| and the input
    pair shifts its current split so the load branch carries |Vgs|/R.  The
    operating point exists only while that fits in the tail current
    (|Vgs| < 2·I·R, issue #286).  When it does not fit, the gain-derived
    metrics must be gated.  The function is exercised directly because the
    LUT seed (#158) keeps real designs well inside the bound."""
    from types import SimpleNamespace
    from circuitgenome.sizer.opamp.gmid.structure import GmIdCircuitView
    from circuitgenome.sizer.opamp.gmid.evaluate import _resistor_load_bias

    def _inputs(gd_load_r, vgs, vdsat):
        drv = Device(ref="m2_second_stage", type="nmos",
                     terminals={"g": "o1", "d": "o2", "s": "gnd!"})
        return (GmIdCircuitView(slot_transistors={"second_stage": [drv]}),
                SimpleNamespace(gd_load_r=gd_load_r),
                {"m2_second_stage": SimpleNamespace(vgs_v=vgs, vds_sat_v=vdsat)},
                SimpleNamespace(ibias=40e-6))

    # branch = 20 µA, tail = 40 µA. v_off = 20 µA / gd_load_r.
    # |Vgs| = 0.60 V needs 0.60 V / 15 kΩ = 40 µA, the whole tail → gate fires.
    invalid, notes = _resistor_load_bias(*_inputs(20e-6 / 0.30, 0.60, 0.10))
    assert invalid and any("issue #148" in n for n in notes)
    # Consistent: v_off = 0.62 V vs |Vgs| = 0.60 V → gate stands down.
    invalid, notes = _resistor_load_bias(*_inputs(20e-6 / 0.62, 0.60, 0.10))
    assert not invalid and any("corner-fragile" in n for n in notes)
    # The #286 false positive: a weak-inversion driven device (Vdsat 0.074 V)
    # 0.082 V below the seed.  The pair absorbs it (load branch 17.8 of 40 µA).
    invalid, notes = _resistor_load_bias(*_inputs(20e-6 / 0.760, 0.678, 0.074))
    assert not invalid and any("corner-fragile" in n for n in notes)
    # Far apart, still inside the tail: v_off = 0.85 V, |Vgs| = 0.60 V.
    invalid, _ = _resistor_load_bias(*_inputs(20e-6 / 0.85, 0.60, 0.10))
    assert not invalid


def test_resistor_load_gate_spares_weak_inversion_second_stage():
    """gf180 at the default second_stage_current_ratio (2.0): the gain spec
    pushes the NMOS common-source stage to the weak-inversion ceiling.  Its
    |Vgs| (0.68 V) then sits 0.08 V under the 0.76 V I·R seed, which is more
    than its 0.074 V Vdsat.  SPICE still biases this design and measures
    52 dB against 52 dB predicted, so the gain must be reported (issue #286)."""
    result = _size_gf180({
        "input_pair": "differential_pair_pmos",
        "load": "resistor_load_gnd",
        "second_stage": "common_source_nmos"}, second_stage_current_ratio=2.0)
    assert any("weak-inversion ceiling" in w for w in result.warnings)
    assert result.metrics.get("gain_db") is not None
    assert not any("issue #148" in w for w in result.warnings)


def test_resistor_load_keeps_gain_when_interstage_biases():
    """The consistent twin: I·R lands close to the driven stage's |Vgs|, well
    inside the tail current's reach, so the operating point is valid and the
    gain is still reported — only
    the corner-fragility advisory (a fixed resistor cannot track Vth) is added."""
    result = _size_gf180({
        "input_pair": "differential_pair_nmos",
        "load": "resistor_load_vdd",
        "second_stage": "common_source_pmos"})
    assert result.solver_status == "GMID"
    assert result.metrics.get("gain_db") is not None
    assert not any("issue #148" in w for w in result.warnings)
    assert any("corner-fragile" in w for w in result.warnings)


# ---------------------------------------------------------------------------
# Shipped ptm45 example specs stay feasible AND meet every margin (issue #74).
#
# Guards against silent drift: each examples/<dir>/spec_ptm45.yaml must size on
# its topology's reference circuit with all margins >= 0. (An earlier guard,
# #69, parametrized over the ptm32/22/16 nodes and was removed wholesale when
# those nodes were dropped — which let the specs regress. This one is ptm45-only
# and per-topology so it cannot be deleted by a node change.)
# ---------------------------------------------------------------------------


def _assert_example_ptm45_met(fbr_tuple, spec_dir):
    """Load examples/<spec_dir>/spec_ptm45.yaml, size it on the reference
    circuit, and assert it sizes feasibly with every margin satisfied."""
    from pathlib import Path
    import yaml
    parsed, sr_result, fbr_result, topology = fbr_tuple
    path = Path(__file__).parent.parent / "examples" / spec_dir / "spec_ptm45.yaml"
    spec = SizingSpec(**yaml.safe_load(path.read_text(encoding="utf-8")))
    result = size_circuit(parsed, sr_result, fbr_result, topology, load_tech("ptm45"), spec)
    assert result.solver_status in ("OPTIMAL", "FEASIBLE", "GMID"), \
        f"{spec_dir}: {result.solver_status}"
    bad = {k: round(m, 4) for k, m in result.margins.items() if m is not None and m < 0}
    assert not bad, f"{spec_dir}: unmet margins {bad}"


def test_ptm45_example_one_stage_met(one_stage_fbr):
    _assert_example_ptm45_met(one_stage_fbr, "one_stage_specs")


def test_ptm45_example_two_stage_se_met(two_stage_fbr):
    _assert_example_ptm45_met(two_stage_fbr, "two_stage_se_specs")


def test_ptm45_example_two_stage_fd_met(two_stage_fd_fbr):
    _assert_example_ptm45_met(two_stage_fd_fbr, "two_stage_fd_specs")


def test_ptm45_example_three_stage_se_met(three_stage_rnmc_se_fbr):
    _assert_example_ptm45_met(three_stage_rnmc_se_fbr, "three_stage_se_specs")


def test_ptm45_example_three_stage_fd_met(three_stage_rnmc_fd_fbr):
    _assert_example_ptm45_met(three_stage_rnmc_fd_fbr, "three_stage_fd_specs")



def test_fd_cmfb_couples_mismatched_compensation_halves():
    """Issue #274: an FD two-stage with a bare Miller cap on one half and an
    indirect branch on the other measures ~65.7° on GF180 -- between its
    halves' independent average (~72°) and the worse half (~51°), because the
    CMFB feeds the outputs' common mode back into both first-stage nodes.
    The chain reads that loop off the CMFB devices."""
    from circuitgenome.sizer.opamp.physics.evaluate import metrics as ev
    from circuitgenome.sizer.opamp.physics.loop import compensation
    from circuitgenome.sizer.opamp.physics.loop import open_loop_response as olr
    captured = {}
    orig = ev.evaluate_metrics

    def capture(chain, spec, **readings):
        captured["chain"] = chain
        return orig(chain, spec, **readings)
    variants = {"input_pair": "differential_pair_pmos",
                "load": "current_source_load_nmos",
                "tail_current": "current_mirror_tail_pmos",
                "cmfb": "resistive_sense_cmfb_nmos_mirror_inverting",
                "comp_p": "indirect_compensation", "comp_n": "miller_cap",
                "second_stage_p": "common_source_nmos",
                "second_stage_n": "common_source_nmos"}
    parsed, sr_result, fbr_result, topology = _fbr(
        "two_stage_opamp_fully_differential", variants)
    spec = SizingSpec(**{**_GF180_SPEC, "phase_margin_min_deg": 55})
    ev.evaluate_metrics = capture
    try:
        result = size_circuit(parsed, sr_result, fbr_result, topology,
                              load_tech("gf180mcu"), spec)
    finally:
        ev.evaluate_metrics = orig
    chain = captured["chain"]
    gm_c, pole_hz = chain.cmfb_coupling
    gm1 = chain.k_fs * chain.stages[0].gm
    # Negative feedback (into the inverting first stage), comparable to gm1,
    # its pole the sense node's, far above the crossover.
    assert 0.3 * gm1 < gm_c < 3.0 * gm1
    assert pole_hz > 5 * result.metrics["gbw_hz"]
    pm = result.metrics["phase_margin_deg"]
    stages = (olr.SmallSignalStage(gm1, 1 / chain.stages[0].rout,
                                   chain.stages[0].node_cap_f),
              olr.SmallSignalStage(chain.stages[1].gm, 1 / chain.stages[1].rout,
                                   chain.stages[1].node_cap_f))
    uncoupled = olr.OpenLoopResponse(
        olr.TWO_STAGE_MILLER, stages, (chain.cc_pf * 1e-12,), spec.cl,
        comp_r=tuple((compensation.nulling_resistor_ohm(chain.cc_pf * 1e-12, spec.cl,
                                              chain.stages[1].gm) if r1 else 0.0,)
                     for r1, _r2 in chain.comp_resistors)).phase_margin_deg
    assert pm < uncoupled - 3


# ---------------------------------------------------------------------------
# A CMRR target is sized against the CMRR the result reports (issue #296)
# ---------------------------------------------------------------------------

# examples/gf180_difficulty_specs/spec_01_easy.yaml with the output swing
# relaxed, as on the prediction-error page (docs/prediction_error/spec.yaml).
_EASY_GF180 = dict(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=50,
                   gbw_min_hz=1e6, phase_margin_min_deg=55, slew_rate_min_vps=2e5,
                   power_max_w=2.5e-3, output_swing_max_v=2.0, output_swing_min_v=1.1)
_PMOS_MIRROR_BUFFERED = ("two_stage_opamp_buffered_single_ended", {
    "input_pair": "differential_pair_nmos", "load": "active_load_pmos",
    "tail_current": "current_mirror_tail_nmos",
    "compensation": "miller_cap_with_nulling_resistor",
    "second_stage": "common_source_pmos", "output_stage": "common_drain_nmos"})
_NMC_MIRROR = ("three_stage_opamp_nmc_single_ended", {
    "input_pair": "differential_pair_pmos", "load": "active_load_nmos",
    "tail_current": "cascode_current_mirror_tail_pmos",
    "second_stage": "noninverting_stage_nmos", "third_stage": "common_source_nmos",
    "comp1": "miller_cap", "comp2": "indirect_compensation"})
_RESISTOR_LOAD = ("two_stage_opamp_single_ended", {
    "input_pair": "differential_pair_pmos", "load": "resistor_load_gnd",
    "tail_current": "current_mirror_tail_pmos", "compensation": "miller_cap",
    "second_stage": "common_source_nmos"})


def _gf180_sized(template, variants, **spec_kw):
    parsed, sr_result, fbr_result, topology = _fbr(template, variants)
    return size_circuit(parsed, sr_result, fbr_result, topology,
                        load_tech("gf180mcu"), SizingSpec(**{**_EASY_GF180, **spec_kw}))


def _failing(result):
    return {k for k, m in result.margins.items() if m < 0}


def test_a_cmrr_target_the_design_meets_leaves_its_sizing_alone():
    """A mirror-loaded pair's CMRR is gm1/|gds1 - gds2|, which the tail barely
    touches.  This design already reports more than the target, so the target
    must not move it; the tail-only closed form instead pushed gm1 to the
    widest device, and the reported CMRR fell from 121 to 82 dB."""
    free = _gf180_sized(*_PMOS_MIRROR_BUFFERED)
    sized = _gf180_sized(*_PMOS_MIRROR_BUFFERED, cmrr_min_db=100)
    assert free.metrics["cmrr_db"] > 100
    assert sized.transistors == free.transistors
    assert sized.metrics == free.metrics
    assert sized.margins["cmrr_db"] >= 0


def test_a_short_nodal_cmrr_is_lifted_by_the_input_pair_gm():
    """At a fixed |gds1 - gds2| the nodal CMRR rises with gm1: a design short of
    its target gets the gm1 that closes the gap, judged on the CMRR it reports,
    without running the pair to the widest device or costing another spec."""
    free = _gf180_sized(*_NMC_MIRROR)
    target = free.metrics["cmrr_db"] + 4
    sized = _gf180_sized(*_NMC_MIRROR, cmrr_min_db=target)
    assert sized.margins["cmrr_db"] >= 0
    assert _failing(sized) <= _failing(free)
    w_max = load_tech("gf180mcu").width.max
    for ref, s in sized.transistors.items():
        if "input_pair" in ref:
            assert free.transistors[ref].w_um < s.w_um < w_max


def test_an_unreachable_cmrr_target_costs_no_other_spec():
    """A target no gm1 reaches is reported unmet (negative margin) and never
    traded for another spec: the closed-form raise to 80 dB cost this
    resistor-loaded design its GBW."""
    free = _gf180_sized(*_RESISTOR_LOAD)
    sized = _gf180_sized(*_RESISTOR_LOAD, cmrr_min_db=80)
    assert sized.margins["cmrr_db"] < 0
    assert sized.metrics["cmrr_db"] >= free.metrics["cmrr_db"]
    assert _failing(sized) - {"cmrr_db"} <= _failing(free)


@pytest.mark.parametrize("template,variants", [
    ("one_stage_opamp", {"load": "telescopic_cascode_load_pmos"}),
    ("two_stage_opamp_fully_differential", None),
])
def test_closed_form_cmrr_designs_keep_the_tail_only_gm1_floor(template, variants):
    """Fully-differential and telescopic-cascode designs report the closed form
    gm1/(2·gd_tail), so their CMRR target still sizes gm1 against it."""
    from circuitgenome.sizer.devices.square_law_model import SquareLawModel
    from circuitgenome.sizer.opamp.physics.plan.requirements import compute_requirements
    from circuitgenome.sizer.opamp.physics.structure.circuit_view import analyze_circuit

    _parsed, _sr, fbr_result, topology = _fbr(template, variants)
    tech = _tech()
    view = analyze_circuit(fbr_result, topology)

    def gm1(cmrr):
        spec = SizingSpec(vdd=5.0, vss=0.0, ibias=10e-6, cl=20e-12, cmrr_min_db=cmrr)
        gm = compute_requirements(view.slot_transistors, view.all_transistors,
                                  tech, spec, SquareLawModel(tech)).gm_req_map
        return max(gm[d.ref] for d in view.slot_transistors["input_pair"])

    assert gm1(None) == 0.0
    assert gm1(50) > 0.0


@pytest.mark.parametrize("pm_margin,lifted", [
    (lambda w: 5.0, True),             # PM untouched: the lift is kept
    (lambda w: 5.0 - w, False),        # a met PM is lost
    (lambda w: -1.0 - w / 100, False),  # a missed PM falls further short
])
def test_a_cmrr_lift_is_kept_only_when_it_costs_no_other_spec(pm_margin, lifted):
    """Raising gm1 at the same Cc lifts GBW and costs phase margin, so a
    re-size is kept only when no other spec is lost or worsened -- a design
    already short of its phase margin must not be pushed toward instability."""
    from types import SimpleNamespace
    from circuitgenome.sizer.models import SizingResult, TransistorSizing
    from circuitgenome.sizer.opamp.physics.refine.cmrr import lift_nodal_cmrr

    ref = "m1_input_pair"
    pair = Device(ref, "nmos", {"d": "x", "g": "inp", "s": "tail", "b": "gnd!"})
    # gm = 10 µS per µm of width; the nodal CMRR rises with gm1.
    model = SimpleNamespace(tech=SimpleNamespace(width=SimpleNamespace(max=100.0)),
                            gm=lambda t, w, l, ids: 1e-5 * w,
                            gm_ceiling=lambda t, ids, l: 1.0)
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, cmrr_min_db=70)

    def size(gm1):
        w = max(gm1 / 1e-5, 1.0)
        cmrr = 50 + 20 * math.log10(w)
        return SizingResult(
            transistors={ref: TransistorSizing(ref, w, 1.0, 1e-5, 0.8, 0.2)},
            resistors={}, capacitors={}, metrics={"cmrr_db": cmrr},
            margins={"cmrr_db": cmrr - 70, "phase_margin_deg": pm_margin(w)},
            solver_status="GMID")

    result = lift_nodal_cmrr(size, {ref: (pair, "input_pair")}, model, spec)
    assert (result.metrics["cmrr_db"] >= 70) is lifted
    assert (result.transistors[ref].w_um == 1.0) is not lifted


def test_rnmc_refine_carries_the_gm3_cap_advisory_in_its_own_field(three_stage_rnmc_se_fbr):
    """An earlier pass's gm3-cap advisory survives a refine pass in the plan's
    ``rnmc_advisories``, whatever it says, and the plan's other warnings are
    left alone (#342)."""
    from dataclasses import replace

    from circuitgenome.sizer.opamp.gmid.intent import DEFAULT_INTENT
    from circuitgenome.sizer.opamp.gmid.plan import plan_devices
    from circuitgenome.sizer.opamp.gmid.refine.rnmc import refine_rnmc_plan
    from circuitgenome.sizer.opamp.physics.plan.currents import assign_currents
    from circuitgenome.sizer.opamp.gmid.size.geometry import assign_geometry_gmid
    from circuitgenome.sizer.opamp.gmid.structure import analyze_circuit

    _parsed, _sr, fbr_result, topology = three_stage_rnmc_se_fbr
    tech = load_tech("gf180mcu")
    spec = SizingSpec(vdd=3.3, vss=0.0, ibias=20e-6, cl=5e-12, gain_min_db=50,
                      gbw_min_hz=1e6, phase_margin_min_deg=55)
    view = analyze_circuit(fbr_result, topology)
    currents = assign_currents(view, spec, tech)
    plan = plan_devices(view, currents, spec, tech, DEFAULT_INTENT)
    assert plan.rnmc_advisories == (None, None)
    sizing, _warnings, _feasible = assign_geometry_gmid(
        plan.model, view.all_transistors, view.slot_transistors, currents.ids_map,
        plan.tintents, plan.gm_req_map, tech, vod_max_map=plan.vod_max_map)

    earlier = replace(plan, rnmc_advisories=("an earlier pass capped gm3", None))
    refined, _changed = refine_rnmc_plan(view, currents, earlier, sizing, spec)
    capped, _unmet = refined.rnmc_advisories
    assert capped is not None               # carried over, or this pass's own
    assert refined.warnings == plan.warnings
