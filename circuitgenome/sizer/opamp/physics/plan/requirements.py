"""What the performance spec asks of each device: a gm target, a
saturation-voltage limit, and the compensation caps.

:func:`compute_requirements` works the spec backwards through the amplifier:
GBW and CMRR set the input pair's gm (a one-stage amplifier's gain too),
phase margin and gain the later stages',
the swing targets cap each output device's saturation voltage, and the
stability rules of the compensation scheme pick the caps.  It returns them
as one :class:`Requirements`.  It runs before
geometry exists, so output conductances are estimates read through a
:class:`~.device_model.DeviceModel` -- LUT-accurate for gm/Id, ``λ·Id`` for
the square law.  The circuit's *structure* comes from
:mod:`~circuitgenome.sizer.opamp.physics.structure`, its currents from
:mod:`.currents`.

Shared by both the square-law analytical sizer and the gm/Id pipeline.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec
from ....models import TechParams
from ....devices.device_model import CURRENT_SOURCE, SIGNAL, DeviceModel
from ..loop import rnmc
from ..loop.compensation import TWO_STAGE_MILLER, CompensationRules
from ..loop.open_loop_response import SmallSignalStage
from ..structure.conventions import (
    SECOND_STAGE_ORDER,
    SECOND_STAGE_SLOTS,
    THIRD_STAGE_ORDER,
    THIRD_STAGE_SLOTS,
    first_present_devices,
    gain_stage_count,
    is_signal_device,
    third_stage_input_refs,
)
from ..structure.recognition import first_stage_gain_factor, first_stage_tail_share

# Miller-compensation stability floor: Cc ≥ this fraction of CL keeps the
# pole split wide enough for a ~60° phase-margin budget (Allen-Holberg's
# Cc > 0.22·CL, rounded up for margin).
_CC_STABILITY_RATIO = 0.25

# The slots of each gain stage after the input pair, by the stage's number
# (the input pair is 0), as CompensationRules.swing_limited_stages counts them.
_LATER_STAGE_SLOTS = {1: SECOND_STAGE_SLOTS, 2: THIRD_STAGE_SLOTS}


@dataclass
class Requirements:
    """What the spec asks of each device, before any geometry exists
    (:func:`compute_requirements`).

    :param gm_req_map: ref -> required gm in A/V (``0.0`` for a device of a
        gain stage that is not its signal device; absent for the other slots).
    :param vod_max_map: ref -> max VDS_sat in V from the output-swing targets
        (absent = unconstrained).
    :param cc_pf: the outer compensation cap in pF, ``None`` when the
        amplifier has none.
    :param cc2_pf: the inner compensation cap in pF, ``None`` when the
        amplifier has none.
    :param warnings: the advisories, among them any gm requirement clamped to
        the weak-inversion ceiling (the spec cannot be met at this bias
        current).
    """
    gm_req_map: dict[str, float]
    vod_max_map: dict[str, float]
    cc_pf: float | None
    cc2_pf: float | None
    warnings: list[str]


def rout(gd_top: float, gd_bot: float) -> float:
    """Output resistance in Ω of a stage with two devices on its output.

    Rout = 1 / (gd_top + gd_bot)

    :param gd_top: Output conductance of the upper (load) device in A/V.
    :param gd_bot: Output conductance of the lower (drive) device in A/V.
    :returns: ``inf`` when both are zero (an ideal stage).
    """
    total = gd_top + gd_bot
    return 1.0 / total if total > 0.0 else float("inf")


def _gm_for_pole_lag(gm_loop_times_c: float, cc_f: float, lag_rad: float) -> float:
    """The gm in A/V that holds a non-dominant pole's phase lag to ``lag_rad``.

    The loop crosses unity gain at ``ωt = gm_loop/Cc``, where a pole at
    ``gm/C`` lags ``atan(ωt·C/gm)``.  Holding that to ``lag_rad`` takes

        gm = gm_loop·C / (Cc·tan(lag))

    The planner's phase margin is 90° less such lags, so a target of 90° or
    more leaves a pole no lag at all and no gm is large enough.  The answer
    is then infinite: the weak-inversion clamp of
    :func:`compute_requirements` turns it into the most the stage can give
    and records its warning.

    :param gm_loop_times_c: ``gm_loop·C``: the transconductance into the loop
        in A/V times the pole's capacitance in F.
    :param cc_f: the outer compensation capacitor in F.
    :param lag_rad: the phase lag the pole may add at ``ωt``, in radians.
    :returns: the gm in A/V; ``inf`` when ``lag_rad`` is zero or negative.
    """
    if lag_rad <= 0.0:
        return math.inf
    return gm_loop_times_c / (cc_f * math.tan(lag_rad))


def _signal_cgs_estimate(model: DeviceModel, dtype: str, gm: float, ids: float,
                         tech: TechParams) -> float:
    """Gate capacitance in F of a signal device sized for ``gm`` at ``ids``.

    Used before geometry exists, by the square-law sizer's RNMC re-plan only
    (the gm/Id sizer re-plans RNMC on the sized circuit).  The width is the
    model's own for that gm (:meth:`~.device_model.DeviceModel.width_for_gm`)
    at minimum length, clamped to the technology's range.

    :param model: the device model the sizer runs on.
    :param dtype: ``"nmos"`` or ``"pmos"``.
    :param gm: the transconductance to size for, in A/V.
    :param ids: the device's drain current in A.
    :param tech: the technology, for its length and width limits.
    :returns: the gate capacitance in F; ``0.0`` when ``gm`` or ``ids`` is
        not positive.
    """
    if gm <= 0 or ids <= 0:
        return 0.0
    l_um = tech.length.min
    w_um = model.width_for_gm(dtype, gm, ids, l_um)
    w_um = min(max(w_um, tech.width.min), tech.width.max)
    return model.cgs(dtype, w_um, l_um)


def _swing_vdsat_limits(
    slot_transistors: dict[str, list[Device]], spec: SizingSpec,
    swing_limited_stages: tuple[int, ...],
) -> dict[str, float]:
    """Max VDS_sat per device that the output swing targets allow.

    The output only gets within a device's VDS_sat of the rail that device
    sits on, so ``Vdd − output_swing_max_v`` caps the load devices and every
    swing-limited stage's PMOS, and ``output_swing_min_v − Vss`` every
    swing-limited stage's NMOS.  Which stages those are is the compensation
    scheme's rule
    (:attr:`~.compensation.CompensationRules.swing_limited_stages`).

    :param slot_transistors: slot name -> the slot's transistors.
    :param spec: the swing targets and the rails.
    :param swing_limited_stages: the gain stages, numbered from the input
        pair's ``0``, whose devices the swing targets bound.
    :returns: ``{ref: volts}`` for each device a swing target bounds; a device
        in two slots keeps the tighter bound.
    """
    high = (spec.vdd - spec.output_swing_max_v
            if spec.output_swing_max_v is not None else 0.0)
    low = (spec.output_swing_min_v - spec.vss
           if spec.output_swing_min_v is not None else 0.0)
    limits: dict[str, float] = {}
    if high > 0.0:
        for d in slot_transistors.get("load", []):
            limits[d.ref] = high
    for slot in (s for stage in swing_limited_stages
                 for s in _LATER_STAGE_SLOTS[stage]):
        for d in slot_transistors.get(slot, []):
            limit = high if d.type == "pmos" else low
            if limit > 0.0:
                limits[d.ref] = min(limits.get(d.ref, float("inf")), limit)
    return limits


def compute_requirements(
    slot_transistors: dict[str, list[Device]],
    all_transistors: dict[str, tuple[Device, str]],
    tech: TechParams,
    spec: SizingSpec,
    model: DeviceModel,
    gd_load_r: float = 0.0,
    compensation: CompensationRules = TWO_STAGE_MILLER,
    search_on_estimates: bool = True,
    cmrr_gm1: float | None = None,
) -> Requirements:
    """Compute required gm and max VDS_sat per transistor; also Cc1 and Cc2.

    Output conductances come through ``model`` so the gm/Id path uses
    LUT-accurate gds; the square-law model reproduces the geometry-free
    ``λ·Id`` exactly.  The gain stages run at the currents :func:`~.currents.assign_ids`
    plans for them: ``ibias/2`` per input-pair side, then each later stage's
    ratio of ``ibias``.

    ``spec.cmrr_min_db`` sets a gm1 floor.  By default it is the tail-only
    closed form ``CMRR·2·gd_tail``, the CMRR a fully-differential or
    telescopic-cascode chain reports, and Cc is re-planned to keep GBW on the
    spec under it: at the gm1 the pair can reach, and no further than the
    slew-rate target's ceiling on Cc.  ``cmrr_gm1`` replaces it with a floor
    in A/V found on the
    sized circuit (``0.0`` for none), which keeps the GBW-planned Cc: a chain
    that reports the nodal CMRR is sized against that
    (:func:`~.cmrr.lift_nodal_cmrr`, issue #296).  Ignored without a CMRR target.

    ``compensation`` is the rules row of the amplifier's compensation scheme
    (:attr:`~.circuit_view.CircuitView.compensation`).  A three-stage inner
    loop takes ``Cc2 = Cc1/4`` unless the row says otherwise:

    * ``inner_gm_ratio`` (nested Miller) sizes it for damping:
      ``gm3 ≥ inner_gm_ratio·gm2``, and Cc2 for ``inner_zeta`` at that ratio.
    * ``inner_pair_search`` (reversed nested Miller) re-plans gm2, Cc2 and
      gm3 with :func:`~.rnmc.stabilize_rnmc` (raise gm2, then Cc2, then cap
      gm3) so the inner pole pair is damped and in the left half plane; its
      advisories join ``warnings``.  ``search_on_estimates`` turns the search
      off: the gm/Id pipeline's geometry moves gm1 far from this estimate
      (bias repair), so it searches on the sized circuit instead
      (:mod:`~circuitgenome.sizer.opamp.gmid.refine.rnmc`).

    The row's ``swing_limited_stages`` says which stages the swing targets
    bound.

    :param slot_transistors: slot name -> the slot's transistors.
    :param all_transistors: ``{ref: (device, slot)}``, each device once.
    :param tech: the technology, for its cap and length limits.
    :param spec: the performance targets and bias.
    :param model: the device model the sizer runs on.
    :param gd_load_r: conductance in A/V of a resistor load on the first-stage
        output; ``0.0`` without one.
    :param compensation: the rules of the amplifier's compensation scheme.
    :param search_on_estimates: run the scheme's inner-pair search on these
        pre-geometry estimates when its row asks for one.
    :param cmrr_gm1: the CMRR target's gm1 floor found on the sized circuit,
        or ``None`` for the tail-only closed form.
    :returns: the gm targets, the VDS_sat limits, Cc1 and Cc2, and the
        advisories, as a :class:`Requirements`.
    """
    inner_gm_ratio = compensation.inner_gm_ratio
    stage_count = gain_stage_count(slot_transistors)
    is_three_stage = stage_count == 3
    has_second_stage = stage_count >= 2
    # Drain current of each stage's devices: each input-pair side carries half
    # the tail current; the later stages run at their ratio of ibias.
    ids_1 = spec.ibias / 2.0
    ids_2 = spec.ibias * spec.second_stage_current_ratio
    ids_3 = spec.ibias * spec.third_stage_current_ratio

    # --- Output conductances at the operating point ---
    ip_devices = slot_transistors.get("input_pair", [])
    ld_devices = slot_transistors.get("load", [])
    ss_devices = first_present_devices(slot_transistors, SECOND_STAGE_ORDER)
    ts_devices = first_present_devices(slot_transistors, THIRD_STAGE_ORDER)

    def _gds_est(device: Device, ids: float) -> float:
        """Pre-geometry gds estimate, role-aware (signal vs current source).

        :param device: the transistor; its type and its role set the estimate.
        :param ids: its drain current in A.
        :returns: the output conductance in A/V.
        """
        role = SIGNAL if is_signal_device(device) else CURRENT_SOURCE
        return model.gds_estimate(device.type, ids, role)

    def _stage_rout(devices: list[Device], ids: float) -> float:
        """Output resistance of a gain stage: the gds of its first NMOS and
        its first PMOS in parallel.

        :param devices: the stage's devices.
        :param ids: their drain current in A.
        :returns: the output resistance in Ω; ``inf`` for an absent stage.
        """
        gd_n, gd_p = (next((_gds_est(d, ids) for d in devices if d.type == dtype), 0.0)
                      for dtype in ("nmos", "pmos"))
        return rout(gd_n, gd_p)

    gd_ip = _gds_est(ip_devices[0], ids_1) if ip_devices else 0.0
    gd_ld = _gds_est(ld_devices[0], ids_1) if ld_devices else 0.0
    # Resistor-load conductance (1/R) loads the first-stage output node.
    rout1 = rout(gd_ip, gd_ld + gd_load_r)
    rout2 = _stage_rout(ss_devices, ids_2)
    rout3 = _stage_rout(ts_devices, ids_3)
    # Single-ended non-mirror loads halve the first-stage gm/gain (see helper).
    k_fs = first_stage_gain_factor(slot_transistors)
    # The gain target as a ratio; 0.0 without one.
    a0 = 10.0 ** (spec.gain_min_db / 20.0) if spec.gain_min_db else 0.0

    # --- gm1 lower bound from CMRR (independent of Cc — compute first) ---
    gm1_req = 0.0
    gm2_req = 0.0
    gm3_req = 0.0
    if spec.cmrr_min_db and cmrr_gm1 is None:
        tc_devices = slot_transistors.get("tail_current", [])
        if tc_devices:
            gd_tail = _gds_est(tc_devices[0], spec.ibias)
            cmrr_lin = 10.0 ** (spec.cmrr_min_db / 20.0)
            gm1_req = max(gm1_req, cmrr_lin * 2.0 * gd_tail)

    def _gm_ceiling(devs: list[Device], ids: float) -> float:
        """The most gm a stage's signal device reaches at its current: its
        weak-inversion ceiling.

        :param devs: the stage's devices; its first signal device (else its
            first device) sets the polarity.
        :param ids: the stage's drain current in A.
        :returns: the ceiling in A/V.
        """
        sig = next((d for d in devs if is_signal_device(d)), devs[0] if devs else None)
        return model.gm_ceiling(sig.type if sig else "nmos", ids, tech.length.min)

    # --- Compensation cap Cc and the gm1 GBW needs (multi-stage only) ---
    cc_pf: float | None = None
    cc_f: float = 0.0
    if has_second_stage:
        cc_min_f = tech.cap.min * 1e-12
        cc_max_f = tech.cap.max * 1e-12

        # Pick the *smallest* stable Cc: the pole-split floor ~0.25·CL keeps
        # the output pole clear of GBW for a ~60° PM budget.  The slew rate
        # only *upper*-bounds Cc (SR = share·iBias/Cc — a smaller Cc slews
        # faster; the share is what the first stage steers into Cc, the
        # current the slew metric charges it with), and every pF above the
        # floor inflates the GBW-side gm1 requirement 2π·GBW·Cc/k_fs toward
        # the weak-inversion ceiling (issue #108).
        cc_ub_f = cc_max_f
        if spec.slew_rate_min_vps:
            slew_current = first_stage_tail_share(slot_transistors) * spec.ibias
            cc_ub_f = min(cc_ub_f, slew_current / spec.slew_rate_min_vps)
        cc_f = max(cc_min_f, min(_CC_STABILITY_RATIO * spec.cl, cc_ub_f))

        # From GBW: GBW = k_fs·gm1 / (2π·Cc)  (with the stability-floor Cc).
        # This is the primary gm1 driver; Cc stays within the SR bound because
        # we do NOT inflate Cc here to accommodate gain.  A non-mirror load
        # (k_fs<1) needs a proportionally larger device gm1.  Cc is then
        # recomputed, which moves it only if CMRR pushed gm1 above the GBW
        # baseline: it grows to hold GBW on its target, at the gm1 the pair
        # can really reach and no further than the slew ceiling.  Past the
        # ceiling the plan would give up the slew rate, and at a gm1 beyond
        # the pair's reach GBW itself.
        if spec.gbw_min_hz:
            gm1_req = max(gm1_req, 2.0 * math.pi * spec.gbw_min_hz * cc_f / k_fs)
            gm1_reachable = min(gm1_req, _gm_ceiling(ip_devices, ids_1))
            cc_on_gbw = k_fs * gm1_reachable / (2.0 * math.pi * spec.gbw_min_hz)
            cc_f = max(cc_f, min(cc_on_gbw, cc_ub_f))
        cc_pf = cc_f * 1e12

    # A floor found on the sized circuit (lift_nodal_cmrr) raises gm1 on a
    # design whose Cc already meets GBW, so it keeps that Cc.  Re-planning
    # Cc for it, as above, would pin GBW onto the spec's closed form, which
    # the open-loop model reads under.  The gm2/gm3 rules below follow the
    # raised gm1.
    if spec.cmrr_min_db and cmrr_gm1:
        gm1_req = max(gm1_req, cmrr_gm1)

    # Cc2 for three-stage (see below); None for two-stage and one-stage.
    cc2_pf: float | None = None
    cc2_f: float = 0.0

    if is_three_stage:
        # Inner cap = Cc1/4, unless the scheme damps its inner loop: size Cc2
        # for inner_zeta at the gm3/gm2 floor enforced below (a larger
        # realized ratio only damps it more).
        cc2_f = cc_f / 4.0
        if inner_gm_ratio is not None:
            r = inner_gm_ratio
            cc2_f = min(cc_f, 4.0 * compensation.inner_zeta ** 2 * r * spec.cl
                        / (r - 1.0) ** 2)
        cc2_pf = cc2_f * 1e12

        # Phase margin (split phase budget equally between two non-dominant poles).
        # Inner pole: ωp2 ≈ gm2/Cc2; output pole: ωp3 ≈ gm3/CL.
        if spec.phase_margin_min_deg and gm1_req > 0.0:
            half_lag = math.radians((90.0 - spec.phase_margin_min_deg) / 2.0)
            gm1_loop = k_fs * gm1_req  # transconductance into the loop (ωt = gm1_loop/Cc1)
            gm2_req = max(gm2_req, _gm_for_pole_lag(gm1_loop * cc2_f, cc_f, half_lag))
            gm3_req = max(gm3_req, _gm_for_pole_lag(gm1_loop * spec.cl, cc_f, half_lag))

        # Gain: A0 = k_fs·gm1·Rout1·gm2·Rout2·gm3·Rout3.
        # With gm1 and gm2 determined, gm3 takes what they leave.  With no
        # gm2 (only a phase-margin target sets one) or no gm1 either, the
        # stages still open share the gain evenly.
        if a0 and max(rout1, rout2, rout3) < float("inf"):
            if gm1_req > 0.0 and gm2_req > 0.0:
                gm3_from_gain = a0 / (k_fs * gm1_req * rout1 * gm2_req * rout2 * rout3)
                gm3_req = max(gm3_req, gm3_from_gain)
            elif gm1_req > 0.0:
                per_stage = math.sqrt(a0 / (k_fs * gm1_req * rout1 * rout2 * rout3))
                gm2_req = max(gm2_req, per_stage)
                gm3_req = max(gm3_req, per_stage)
            else:
                per_stage = (a0 / (k_fs * rout1 * rout2 * rout3)) ** (1.0 / 3.0)
                gm1_req = max(gm1_req, per_stage)
                gm2_req = max(gm2_req, per_stage)
                gm3_req = max(gm3_req, per_stage)

        # The gm3/gm2 floor the Cc2 above assumes, against the gm2 the
        # second stage will really deliver.  At gm3 ≈ 2·gm2 the inner loop
        # rings above GBW, which the open-loop AC bench cannot see (#208).
        # An infinite gm2 comes from a phase-margin target that leaves no lag,
        # which made gm3 infinite with it: the floor has nothing to add.
        ss_sig = next((d for d in ss_devices if is_signal_device(d)), None)
        if inner_gm_ratio is not None and ss_sig is not None and math.isfinite(gm2_req):
            gm2_real = model.realized_gm(ss_sig.type, gm2_req, ids_2)
            gm3_req = max(gm3_req, inner_gm_ratio * gm2_real)

    elif has_second_stage:
        # Two-stage: gain A0 = k_fs·gm1·Rout1·gm2·Rout2.
        if a0 and rout1 < float("inf") and rout2 < float("inf"):
            if gm1_req > 0.0 and rout1 * rout2 > 0:
                gm2_from_gain = a0 / (k_fs * gm1_req * rout1 * rout2)
                gm2_req = max(gm2_req, gm2_from_gain)
            else:
                # Split gain evenly; k_fs applies to the first stage only.
                per_stage = math.sqrt(a0 / (k_fs * rout1 * rout2))
                gm1_req = max(gm1_req, per_stage)
                gm2_req = max(gm2_req, per_stage)

        # From PM: gm2 = gm1·CL / (Cc·tan(90°−PM)).
        if spec.phase_margin_min_deg and gm1_req > 0.0 and ip_devices:
            # gm2 follows the gm1 the pair will *actually* have, which the
            # model knows: square-law overshoots to the integer W grid, gm/Id
            # delivers the request.
            gm1_eff = model.realized_gm(ip_devices[0].type, gm1_req, ids_1)
            pm_rad = math.radians(spec.phase_margin_min_deg)
            gm2_req = max(
                gm2_req,
                _gm_for_pole_lag(k_fs * gm1_eff * spec.cl, cc_f, math.pi / 2.0 - pm_rad),
            )

    else:
        # One-stage: gain = k_fs·gm1·Rout1, and with the load as its
        # compensation GBW = k_fs·gm1 / (2π·CL).
        if a0 and rout1 < float("inf"):
            gm1_req = max(gm1_req, a0 / (k_fs * rout1))
        if spec.gbw_min_hz:
            gm1_req = max(gm1_req, 2.0 * math.pi * spec.gbw_min_hz * spec.cl / k_fs)

    # --- Cap gm requirements at the physical (weak-inversion) ceiling ---
    # The square-law model has no gm ceiling, so without this the sizer would size
    # for a gm the device can only reach by sliding into weak inversion (where the
    # real gm is far lower).  Clamp each requirement to gm ≤ gm_ceiling(IDS); a
    # binding clamp means the spec needs more bias current than the device can
    # physically deliver, surfaced as a warning (the shortfall also shows in the
    # reported margins).
    gm_ceiling_warnings: list[str] = []

    def _clamp(gm_req: float, ids: float, devs: list[Device],
               advice: str) -> tuple[float, float]:
        """Clamp one stage's gm requirement to its weak-inversion ceiling.

        :param gm_req: the stage's gm requirement in A/V.
        :param ids: the stage's drain current in A.
        :param devs: the stage's devices; its first signal device (else its
            first device) sets the polarity.
        :param advice: the warning to record when the clamp binds.
        :returns: ``(clamped requirement, ceiling)``, both in A/V.
        """
        ceiling = _gm_ceiling(devs, ids)
        if gm_req > ceiling:
            gm_ceiling_warnings.append(advice)
        return min(gm_req, ceiling), ceiling

    gm1_req, _ = _clamp(
        gm1_req, ids_1, ip_devices,
        "input-pair gm requirement exceeds the weak-inversion ceiling at "
        "ibias/2 — increase ibias or relax GBW/gain (the design will fall short).")
    gm2_req, gm2_ceil = _clamp(
        gm2_req, ids_2, ss_devices,
        "second-stage gm requirement exceeds the weak-inversion ceiling — "
        "increase second_stage_current_ratio/ibias or relax gain.")
    gm3_req, _ = _clamp(
        gm3_req, ids_3, ts_devices,
        "third-stage gm requirement exceeds the weak-inversion ceiling — "
        "increase third_stage_current_ratio/ibias or relax gain.")

    # --- Inner-pair search: damp the pair (raise gm2, then Cc2, cap gm3) ---
    # A gm3 cap lands on the third stage's input device only (see below).
    gm3_in_req: float | None = None
    if (compensation.inner_pair_search and search_on_estimates
            and is_three_stage and cc2_f > 0
            and gm1_req > 0 and gm3_req > 0 and ip_devices):
        gm1_loop = k_fs * model.realized_gm(ip_devices[0].type, gm1_req, ids_1)
        ts_sig = next((d for d in ts_devices if is_signal_device(d)), None)
        c2_f = (_signal_cgs_estimate(model, ts_sig.type, gm3_req, ids_3, tech)
                if ts_sig is not None else 0.0)
        g1, g2, g3 = (1.0 / r if r < float("inf") else 0.0
                      for r in (rout1, rout2, rout3))
        amplifier = rnmc.RnmcAmplifier(
            stages=(SmallSignalStage(gm1_loop, g1),
                    SmallSignalStage(max(gm2_req, 1e-12), g2, c2_f),
                    SmallSignalStage(gm3_req, g3)),
            caps_f=(cc_f, cc2_f), cl_f=spec.cl)
        candidate = rnmc.stabilize_rnmc(
            amplifier, gm2_max=gm2_ceil,
            phase_margin_min_deg=spec.phase_margin_min_deg)
        gm_ceiling_warnings += rnmc.candidate_warnings(
            candidate, gm3_req, spec.phase_margin_min_deg)
        gm2_req, gm3_in_req = candidate.gm2, candidate.gm3
        cc2_pf = candidate.cc2_f * 1e12

    # --- Map requirements to individual transistors ---
    gm_req_map: dict[str, float] = {}
    for ref, (device, slot) in all_transistors.items():
        if slot == "input_pair":
            gm_req_map[ref] = gm1_req
        elif slot in SECOND_STAGE_SLOTS:
            # Only the signal transistor (gate driven by first-stage output)
            # needs a gm requirement; the load transistor is a current source.
            gm_req_map[ref] = gm2_req if is_signal_device(device) else 0.0
        elif slot in THIRD_STAGE_SLOTS:
            gm_req_map[ref] = gm3_req if is_signal_device(device) else 0.0
        # All other slots: no explicit gm requirement (sized by min W/L)
    if gm3_in_req is not None:
        # RNMC: the capped gm3 applies to the device gated by a second-stage
        # output; a non-inverting stage's mirror keeps its (swing) sizing.
        for ref in third_stage_input_refs(all_transistors):
            gm_req_map[ref] = gm3_in_req

    vod_max_map = _swing_vdsat_limits(slot_transistors, spec,
                                      compensation.swing_limited_stages)
    return Requirements(gm_req_map=gm_req_map, vod_max_map=vod_max_map,
                        cc_pf=cc_pf, cc2_pf=cc2_pf, warnings=gm_ceiling_warnings)
