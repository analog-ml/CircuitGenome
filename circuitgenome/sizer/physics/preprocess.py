"""Model-independent pre-sizing: IDS assignment from KCL + ``spec.ibias``,
load-resistor sizing, and the gm/VDS_sat requirements derived from the
performance spec.  The circuit's *structure* comes from
:mod:`~circuitgenome.sizer.physics.circuit_view`.  One requirement is found on
the sized circuit instead: a single-ended CMRR target's gm1 floor
(:func:`lift_nodal_cmrr`).

Shared by both the square-law analytical sizer and the gm/Id pipeline.  Output
conductances come through a :class:`~.device_model.DeviceModel`, so the gm/Id
path gets LUT-accurate ``gds`` while square-law reproduces ``λ·Id`` exactly.
"""
from __future__ import annotations

import math
from collections.abc import Callable

from circuitgenome.synthesizer.models import Device

from . import equations as eq
from . import rnmc
from .rnmc import RNMC
from .open_loop_response import SmallSignalStage
from .device_model import CURRENT_SOURCE, SIGNAL, DeviceModel, widest_gm
from ..models import SizingResult, SizingSpec, TechParams
from .taxonomy import (
    FULL_BIAS_SLOTS,
    HALF_BIAS_SLOTS,
    RAILS,
    SECOND_STAGE_ORDER,
    SECOND_STAGE_SLOTS,
    THIRD_STAGE_ORDER,
    THIRD_STAGE_SLOTS,
    first_present_devices,
    gain_stage_count,
    is_fully_differential,
    is_signal_device,
)


_RESISTOR_LOAD_OVERDRIVE = 0.15

# Miller-compensation stability floor: Cc ≥ this fraction of CL keeps the
# pole split wide enough for a ~60° phase-margin budget (Allen-Holberg's
# Cc > 0.22·CL, rounded up for margin).
_CC_STABILITY_RATIO = 0.25

# Three-stage nested-Miller inner loop (issue #208 follow-up): floor on
# gm3/gm2 and the damping Cc2 is sized for.  gf180 SPICE (open-loop kick)
# rings at gm3/gm2 ≈ 2 for any Cc2, and at ζ ≲ 0.2 even with gm3/gm2 ≈ 3.8.
_NMC_GM3_OVER_GM2 = 3.5
_NMC_INNER_ZETA = 0.3

# Re-sizes that lift a nodal CMRR short of its target (see lift_nodal_cmrr).
_CMRR_PASSES = 2


def size_load_resistors(
    slot_resistors: dict[str, list[Device]], spec: SizingSpec, tech: TechParams,
    seed_v: dict[str, float] | None = None,
    single_stage: bool = False,
) -> dict[str, float]:
    """Size resistor-load devices so the first-stage output biases on.

    Each load resistor carries the input-pair branch current ``ibias/2``.  The
    value is chosen so the DC drop places the first-stage output node at a level
    that turns the driven device on:

    * resistor to **gnd** (PMOS-input loads): ``V_node`` = the NMOS driven
      device's turn-on gate voltage → ``R = V_node / (ibias/2)``.
    * resistor from **vdd** (NMOS-input loads): drop = the PMOS driven device's
      ``|Vgs|`` → ``R = drop / (ibias/2)``.

    ``seed_v`` supplies that turn-on voltage per polarity (``{"nmos": …,
    "pmos": …}``, magnitudes in V). The gm/Id path passes the driven signal
    device's ``Vgs`` read from the LUT (issue #158); when omitted (square-law path),
    it falls back to the analytical ``|vth| + Vov`` estimate.

    ``single_stage`` marks a load that drives no next stage: its node is the
    amplifier's own output, which feedback holds at the input common mode, so
    the drop is ``Vcm − Vss`` (gnd) or ``Vdd − Vcm`` (vdd) and ``seed_v`` is
    unused.  Any other drop leaves the output where the pair can only reach
    Vcm by steering most of its tail current to one side (issue #284).

    Only the ``load`` slot is sized; other resistor roles keep their netlist
    value.  Returns ``{ref: ohms}``.
    """
    out: dict[str, float] = {}
    branch_i = spec.ibias / 2.0
    if branch_i <= 0:
        return out
    vov = _RESISTOR_LOAD_OVERDRIVE
    for r in slot_resistors.get("load", []):
        nets = [str(n).lower() for n in r.terminals.values()]
        if any("gnd" in n or n in ("0", "vss!") for n in nets):
            if single_stage:
                v = spec.vcm - spec.vss
            else:
                v = seed_v["nmos"] if seed_v else tech.nmos.vth + vov
        elif any("vdd" in n for n in nets):
            if single_stage:
                v = spec.vdd - spec.vcm
            else:
                v = seed_v["pmos"] if seed_v else abs(tech.pmos.vth) + vov
        else:
            continue  # not a rail-referenced load resistor
        if v > 0:
            out[r.ref] = v / branch_i
    return out


def size_compensation_caps(
    slot_capacitors: dict[str, list[Device]],
    cc_pf: float | None,
    cc2_pf: float | None,
) -> dict[str, float]:
    """Assign the planned compensation caps to the netlist's capacitor devices.

    In a three-stage amplifier, every capacitor in a ``comp2*`` slot (i.e. one
    whose name starts with ``comp2``) gets ``cc2_pf``; when ``cc2_pf`` is not
    provided, ``cc_pf`` is used as a fallback.  Every capacitor in any other
    ``comp*`` slot gets ``cc_pf``.

    Returns ``{ref: farads}`` — empty when ``cc_pf`` is ``None``
    (uncompensated).
    """
    if cc_pf is None:
        return {}
    out: dict[str, float] = {}
    for slot, caps in slot_capacitors.items():
        if not slot.startswith("comp"):
            continue
        pf = cc2_pf if slot.startswith("comp2") and cc2_pf is not None else cc_pf
        for c in caps:
            out[c.ref] = pf * 1e-12
    return out


def _cascode_load_current_plan(
    slot_transistors: dict[str, list[Device]], spec: SizingSpec,
) -> dict[str, float]:
    """Per-device IDS for folded/telescopic cascode loads, from KCL at the fold.

    The generic HALF_BIAS rule (``ibias/n`` per same-type device) starves
    cascode loads: at the folding node the bottom sinks must absorb the
    input-pair branch current *plus* the cascode branch current, or the pair's
    excess current has nowhere to go and the whole load rails.  Structure,
    read from the assembled netlist:

    * **folding devices** — source on a supply rail, drain on an input-pair
      drain net.  They carry ``ibias/2`` (pair branch) + ``I_casc``.
    * **cascode devices** — source on an input-pair drain net (stacked on the
      folding node).  They and every other load device carry the cascode
      branch current ``I_casc``, chosen as ``ibias/2``.
    * **telescopic** (cascode devices but no folding devices): no folding
      node — the whole stack carries the pair branch current ``ibias/2``.

    Simple loads (nothing stacked on the pair drains) return ``{}`` and keep
    the generic rule.
    """
    load = [d for d in slot_transistors.get("load", [])
            if d.type in ("nmos", "pmos")]
    pair = [d for d in slot_transistors.get("input_pair", [])
            if d.type in ("nmos", "pmos")]
    if not load or not pair:
        return {}
    pair_drains = {d.terminals.get("d") for d in pair}
    cascode = {d.ref for d in load if d.terminals.get("s") in pair_drains}
    if not cascode:
        return {}
    folding = {d.ref for d in load
               if d.terminals.get("s") in RAILS
               and d.terminals.get("d") in pair_drains}
    i_pair = spec.ibias / 2.0
    if not folding:
        return {d.ref: i_pair for d in load}  # telescopic
    i_casc = spec.ibias / 2.0
    return {d.ref: (i_pair + i_casc if d.ref in folding else i_casc)
            for d in load}


def _cmfb_current_plan(
    slot_transistors: dict[str, list[Device]], spec: SizingSpec,
) -> dict[str, float]:
    """Per-device IDS inside the CMFB amp, by KCL from its tail(s).

    The CMFB's output is a diode that mirrors into the load's CMFB-gated
    devices (issue #208), so the diode's planned current *sets* the load
    current through the mirror ratio (the gm/Id geometry pass sizes the load
    as ``W_diode · I_load / I_diode``) and must be the current it really
    carries.  Structure, read from the assembled netlist:

    * **tails** — gate on a bias rail (``net_bias*``): ``ibias`` each, like
      the bias-generator leg they mirror.
    * **pair devices** — source on a tail's drain: split that tail's current.
    * **everything else** — the sum of the known currents entering its drain
      net (a diode fed by its branch), or else a copy of the diode it mirrors
      (same gate, same type).

    Returns ``{}`` when there is no CMFB.
    """
    devs = [d for d in slot_transistors.get("cmfb", []) if d.type in ("nmos", "pmos")]
    tails = [d for d in devs if d.terminals.get("g", "").startswith("net_bias")]
    ids = {d.ref: spec.ibias for d in tails}
    for t in tails:
        pair = [d for d in devs if d.terminals.get("s") == t.terminals.get("d")]
        for d in pair:
            ids[d.ref] = spec.ibias / len(pair)
    for _ in devs:   # fixed point: each pass settles at least one device
        for d in devs:
            if d.ref in ids:
                continue
            fed = [ids[o.ref] for o in devs if o is not d and o.ref in ids
                   and o.terminals.get("d") == d.terminals.get("d")]
            if fed:
                ids[d.ref] = sum(fed)
                continue
            ref = next((o for o in devs if o is not d and o.ref in ids
                        and o.type == d.type
                        and o.terminals.get("g") == d.terminals.get("g")
                        == o.terminals.get("d")), None)
            if ref is not None:
                ids[d.ref] = ids[ref.ref]
    return ids


def assign_ids(
    slot_transistors: dict[str, list[Device]],
    all_transistors: dict[str, tuple[Device, str]],
    spec: SizingSpec,
) -> dict[str, float]:
    """Assign quiescent IDS to each transistor from KCL + spec.ibias."""
    ids_2 = spec.ibias * spec.second_stage_current_ratio
    cascode_load = _cascode_load_current_plan(slot_transistors, spec)
    cmfb = _cmfb_current_plan(slot_transistors, spec)
    ids_map: dict[str, float] = {}
    for ref, (device, slot) in all_transistors.items():
        if slot == "load" and ref in cascode_load:
            ids_map[ref] = cascode_load[ref]
        elif slot == "cmfb" and ref in cmfb:
            ids_map[ref] = cmfb[ref]
        elif slot in HALF_BIAS_SLOTS:
            # Each transistor in a 2-transistor group carries ibias/2.
            # For n devices in the slot (e.g. degenerated pairs), divide equally.
            n = len([d for d in slot_transistors[slot] if d.type == device.type])
            ids_map[ref] = spec.ibias / max(n, 1)
        elif slot in FULL_BIAS_SLOTS:
            ids_map[ref] = spec.ibias
        elif slot in SECOND_STAGE_SLOTS:
            ids_map[ref] = ids_2
        elif slot in THIRD_STAGE_SLOTS:
            ids_map[ref] = spec.ibias * spec.third_stage_current_ratio
        else:
            ids_map[ref] = spec.ibias  # conservative default
    return ids_map


def _mirror_reference(load_devs: list[Device]) -> tuple[Device, str] | None:
    """``(reference device, mirror gate net)`` of a current-mirror load, or ``None``.

    The reference device is the one whose gate is closed back onto its own
    current path, so its gate net sits at ``1/gm`` and every device on that net
    copies its current.  Two shapes close that loop:

    * **diode-connected** -- the device's gate is its own drain (``g == d``);
    * **closed through a cascode** -- the device is gated by the *drain* of the
      cascode stacked on it (the cascode's source is the device's drain).  This
      is the wide-swing (Sooch) mirror, whose cascodes are gated from a level
      rail instead of a second diode (issue #241).

    A plain diode wins when both are present, so the loads that already had
    one keep the device they were always measured from.
    """
    mos = [d for d in load_devs if d.type in ("nmos", "pmos")]
    for d in mos:
        g = d.terminals.get("g")
        if g and g == d.terminals.get("d"):
            return d, g
    for d in mos:
        g = d.terminals.get("g")
        if g and any(c.terminals.get("d") == g
                     and c.terminals.get("s") == d.terminals.get("d")
                     for c in mos if c is not d):
            return d, g
    return None


def _first_stage_gain_factor(slot_transistors: dict[str, list[Device]]) -> float:
    """First-stage transconductance/gain factor ``k_fs``.

    A differential pair tapped **single-ended** only delivers ``gm1·Rout1/2``
    (and a Miller loop transconductance of ``gm1/2``) unless an active
    **current-mirror** load combines both branches to recover the full
    ``gm1·Rout1``. So:

    * ``1.0`` — current-mirror load (see :func:`_mirror_reference`, which
      also recognises a diode closed through a cascode), or a
      fully-differential output (both branches feed the next stage), and
    * ``0.5`` — single-ended output with a resistor or plain current-source
      (non-mirror) load.

    Applied to the first-stage gain and to ``gm1``'s role in GBW/PM (not to the
    raw-device ``gm1`` used for CMRR).
    """
    if is_fully_differential(slot_transistors):
        return 1.0  # fully-differential: both branches drive the next stage
    is_mirror = _mirror_reference(slot_transistors.get("load", [])) is not None
    return 1.0 if is_mirror else 0.5


def _signal_cgs_estimate(model: DeviceModel, dtype: str, gm: float, ids: float,
                         tech: TechParams) -> float:
    """Gate capacitance in F of a signal device sized for ``gm`` at ``ids``.

    Used before geometry exists: the gm/Id model inverts its LUT for the
    width (:meth:`~.device_model.GmIdModel.geometry_for`); the square-law model
    solves the square law ``W = gm²·L / (2·µCox·Id)`` at minimum length.
    Either width is clamped to the technology's range.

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
    if hasattr(model, "geometry_for"):
        geo = model.geometry_for(dtype, ids, SIGNAL, gm)
        w_um, l_um = geo.w_um, geo.l_um
    else:
        p = tech.nmos if dtype == "nmos" else tech.pmos
        l_um = tech.length.min
        w_um = gm * gm * l_um / (2.0 * p.mu_cox * ids)
    w_um = min(max(w_um, tech.width.min), tech.width.max)
    return model.cgs(dtype, w_um, l_um)


def compute_requirements(
    slot_transistors: dict[str, list[Device]],
    all_transistors: dict[str, tuple[Device, str]],
    ids_map: dict[str, float],
    tech: TechParams,
    spec: SizingSpec,
    model: DeviceModel,
    gd_load_r: float = 0.0,
    compensation_scheme: str | None = None,
    cmrr_gm1: float | None = None,
) -> tuple[dict[str, float], dict[str, float], float | None, float | None, list[str]]:
    """Compute required gm and max VDS_sat per transistor; also Cc1 and Cc2.

    Returns ``(gm_req_map, vod_max_map, cc_pf, cc2_pf, warnings)`` where
    ``warnings`` lists any gm requirement clamped to the weak-inversion
    ceiling (the spec cannot be met at this bias current).  Output conductances
    come through ``model`` so the gm/Id path uses LUT-accurate gds; the square-law
    model reproduces the geometry-free ``λ·Id`` exactly.

    ``spec.cmrr_min_db`` sets a gm1 floor.  By default it is the tail-only
    closed form ``CMRR·2·gd_tail``, the CMRR a fully-differential or
    telescopic-cascode chain reports, and Cc is re-planned to keep GBW on the
    spec under it.  ``cmrr_gm1`` replaces it with a floor in A/V found on the
    sized circuit (``0.0`` for none), which keeps the GBW-planned Cc: a chain
    that reports the nodal CMRR is sized against that
    (:func:`lift_nodal_cmrr`, issue #296).  Ignored without a CMRR target.

    ``compensation_scheme`` is the template's three-stage compensation
    (``topology.config["compensation_scheme"]``):

    * ``"nested_miller"`` (NMC) — its inner loop (Cc2 around the third stage)
      is sized for damping: ``gm3 ≥ _NMC_GM3_OVER_GM2·gm2`` and Cc2 for
      ``_NMC_INNER_ZETA`` — instead of the ``Cc2 = Cc1/4`` default.
    * ``"reversed_nested_miller"`` (RNMC) — gm2, Cc2 and gm3 are re-planned
      with :func:`~.rnmc.stabilize_rnmc` (raise gm2, then Cc2, then cap gm3) so
      the inner pole pair is damped and in the left half plane; its
      advisories join ``warnings``.  Only the square-law sizer asks for this:
      the gm/Id pipeline's geometry moves gm1 far from this estimate (bias
      repair), so it re-plans RNMC on the sized circuit instead
      (:mod:`~circuitgenome.sizer.gmid.rnmc_refine`).
    """
    nested_miller = compensation_scheme == "nested_miller"
    stage_count = gain_stage_count(slot_transistors)
    is_three_stage = stage_count == 3
    has_second_stage = stage_count >= 2
    ids_2 = spec.ibias * spec.second_stage_current_ratio

    # --- Output conductances at the operating point ---
    ip_devices = slot_transistors.get("input_pair", [])
    ld_devices = slot_transistors.get("load", [])

    def _gds_est(device: Device, ids: float) -> float:
        """Pre-geometry gds estimate, role-aware (signal vs current source)."""
        role = SIGNAL if is_signal_device(device) else CURRENT_SOURCE
        return model.gds_estimate(device.type, ids, role)

    gd_ip = _gds_est(ip_devices[0], spec.ibias / 2) if ip_devices else 0.0
    gd_ld = _gds_est(ld_devices[0], spec.ibias / 2) if ld_devices else 0.0
    # Resistor-load conductance (1/R) loads the first-stage output node.
    rout1 = eq.rout(gd_ip, gd_ld + gd_load_r)
    # Single-ended non-mirror loads halve the first-stage gm/gain (see helper).
    k_fs = _first_stage_gain_factor(slot_transistors)

    # For FD topologies use second_stage_p as the representative path (symmetric).
    ss_devices = first_present_devices(slot_transistors, SECOND_STAGE_ORDER)
    ss_nmos = next((d for d in ss_devices if d.type == "nmos"), None)
    ss_pmos = next((d for d in ss_devices if d.type == "pmos"), None)
    gd_n2 = _gds_est(ss_nmos, ids_2) if ss_nmos else 0.0
    gd_p2 = _gds_est(ss_pmos, ids_2) if ss_pmos else 0.0
    rout2 = eq.rout(gd_n2, gd_p2) if (gd_n2 + gd_p2) > 0 else float("inf")

    # Third-stage output conductances (three-stage topologies only).
    ids_3 = spec.ibias * spec.third_stage_current_ratio
    ts_devices = first_present_devices(slot_transistors, THIRD_STAGE_ORDER)
    ts_nmos = next((d for d in ts_devices if d.type == "nmos"), None)
    ts_pmos = next((d for d in ts_devices if d.type == "pmos"), None)
    gd_n3 = _gds_est(ts_nmos, ids_3) if ts_nmos else 0.0
    gd_p3 = _gds_est(ts_pmos, ids_3) if ts_pmos else 0.0
    rout3 = eq.rout(gd_n3, gd_p3) if (gd_n3 + gd_p3) > 0 else float("inf")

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

    # --- Compensation cap determination (two-stage only) ---
    cc_pf: float | None = None
    cc_f: float = 0.0
    if has_second_stage:
        cc_min_f = tech.cap.min * 1e-12
        cc_max_f = tech.cap.max * 1e-12

        # Pick the *smallest* stable Cc: the pole-split floor ~0.25·CL keeps
        # the output pole clear of GBW for a ~60° PM budget.  The slew rate
        # only *upper*-bounds Cc (SR = iBias/Cc — a smaller Cc slews faster),
        # and every pF above the floor inflates the GBW-side gm1 requirement
        # 2π·GBW·Cc/k_fs toward the weak-inversion ceiling (issue #108).
        cc_ub_f = cc_max_f
        if spec.slew_rate_min_vps:
            cc_ub_f = min(cc_ub_f, spec.ibias / spec.slew_rate_min_vps)
        cc_f = max(cc_min_f, min(_CC_STABILITY_RATIO * spec.cl, cc_ub_f))

    # Cc2 for three-stage (see below); None for two-stage and one-stage.
    cc2_pf: float | None = None
    cc2_f: float = 0.0

    if has_second_stage and cc_f > 0:
        # From GBW: GBW = k_fs·gm1 / (2π·Cc)  (with the stability-floor Cc).
        # This is the primary gm1 driver; Cc stays within the SR bound because
        # we do NOT inflate Cc here to accommodate gain.  A non-mirror load
        # (k_fs<1) needs a proportionally larger device gm1.
        if spec.gbw_min_hz:
            gm1_req = max(gm1_req, 2.0 * math.pi * spec.gbw_min_hz * cc_f / k_fs)

        # Recompute Cc only if CMRR pushed gm1 above the GBW baseline.
        if spec.gbw_min_hz and gm1_req > 0.0:
            cc_f = max(cc_f, k_fs * gm1_req / (2.0 * math.pi * spec.gbw_min_hz))
            cc_f = min(cc_f, cc_max_f)

        # A floor found on the sized circuit (lift_nodal_cmrr) raises gm1 on a
        # design whose Cc already meets GBW, so it keeps that Cc.  Re-planning
        # Cc for it, as above, would pin GBW onto the spec's closed form, which
        # the open-loop model reads under.  The gm2/gm3 rules below follow the
        # raised gm1.
        if spec.cmrr_min_db and cmrr_gm1:
            gm1_req = max(gm1_req, cmrr_gm1)

        if is_three_stage:
            # Inner cap = Cc1/4, except NMC: its non-dominant poles form a pair
            # with damping ζ = (r−1)/2·√(Cc2/(r·CL)), r = gm3/gm2 (Leung &
            # Mok), so size Cc2 for ζ = _NMC_INNER_ZETA at the gm3/gm2 floor
            # enforced below (a larger realized r only damps it more).
            cc2_f = cc_f / 4.0
            if nested_miller:
                r = _NMC_GM3_OVER_GM2
                cc2_f = min(cc_f, 4.0 * _NMC_INNER_ZETA ** 2 * r * spec.cl / (r - 1.0) ** 2)
            cc2_pf = cc2_f * 1e12

            # Phase margin (split phase budget equally between two non-dominant poles).
            # Inner pole: ωp2 ≈ gm2/Cc2; output pole: ωp3 ≈ gm3/CL.
            if spec.phase_margin_min_deg and gm1_req > 0.0:
                half_lag = math.radians((90.0 - spec.phase_margin_min_deg) / 2.0)
                t = math.tan(half_lag)
                gm1_loop = k_fs * gm1_req  # transconductance into the loop (ωt = gm1_loop/Cc1)
                gm2_req = max(gm2_req, gm1_loop * cc2_f / (cc_f * t))
                gm3_req = max(gm3_req, gm1_loop * spec.cl / (cc_f * t))

            # Gain: A0 = k_fs·gm1·Rout1·gm2·Rout2·gm3·Rout3.
            # With gm2_req now determined, solve for the gm3 needed for gain.
            if (spec.gain_min_db
                    and rout1 < float("inf")
                    and rout2 < float("inf")
                    and rout3 < float("inf")
                    and gm1_req > 0.0
                    and gm2_req > 0.0):
                A0 = 10.0 ** (spec.gain_min_db / 20.0)
                gm3_from_gain = A0 / (k_fs * gm1_req * rout1 * gm2_req * rout2 * rout3)
                gm3_req = max(gm3_req, gm3_from_gain)

            # The gm3/gm2 floor the Cc2 above assumes, against the gm2 the
            # second stage will really deliver.  At gm3 ≈ 2·gm2 the inner loop
            # rings above GBW, which the open-loop AC bench cannot see (#208).
            ss_sig = next((d for d in ss_devices if is_signal_device(d)), None)
            if nested_miller and ss_sig is not None:
                gm2_real = model.realized_gm(ss_sig.type, gm2_req, ids_2)
                gm3_req = max(gm3_req, _NMC_GM3_OVER_GM2 * gm2_real)

        else:
            # Two-stage: gain A0 = k_fs·gm1·Rout1·gm2·Rout2.
            if spec.gain_min_db and rout1 < float("inf") and rout2 < float("inf"):
                A0 = 10.0 ** (spec.gain_min_db / 20.0)
                if gm1_req > 0.0 and rout1 * rout2 > 0:
                    gm2_from_gain = A0 / (k_fs * gm1_req * rout1 * rout2)
                    gm2_req = max(gm2_req, gm2_from_gain)
                else:
                    # Split gain evenly; k_fs applies to the first stage only.
                    per_stage = math.sqrt(A0 / (k_fs * rout1 * rout2))
                    gm1_req = max(gm1_req, per_stage)
                    gm2_req = max(gm2_req, per_stage)

            # From PM: gm2 = gm1·CL / (Cc·tan(90°−PM)).
            if spec.phase_margin_min_deg and gm1_req > 0.0 and ip_devices:
                # gm2 follows the gm1 the pair will *actually* have, which the
                # model knows: square-law overshoots to the integer W grid, gm/Id
                # delivers the request.
                ip_dev = ip_devices[0]
                ids_ip = spec.ibias / max(
                    len([d for d in ip_devices if d.type == ip_dev.type]), 1
                )
                gm1_eff = model.realized_gm(ip_dev.type, gm1_req, ids_ip)
                pm_rad = math.radians(spec.phase_margin_min_deg)
                gm2_req = max(
                    gm2_req,
                    k_fs * gm1_eff * spec.cl / (cc_f * math.tan(math.pi / 2.0 - pm_rad)),
                )

        cc_pf = cc_f * 1e12

    else:
        # One-stage: gain = k_fs·gm1·Rout1 (and any CMRR floor, as above)
        if spec.cmrr_min_db and cmrr_gm1:
            gm1_req = max(gm1_req, cmrr_gm1)
        if spec.gain_min_db and rout1 < float("inf"):
            A0 = 10.0 ** (spec.gain_min_db / 20.0)
            gm1_req = max(gm1_req, A0 / (k_fs * rout1))

    # --- Cap gm requirements at the physical (weak-inversion) ceiling ---
    # The square-law model has no gm ceiling, so without this the sizer would size
    # for a gm the device can only reach by sliding into weak inversion (where the
    # real gm is far lower).  Clamp each requirement to gm ≤ gm_ceiling(IDS); a
    # binding clamp means the spec needs more bias current than the device can
    # physically deliver, surfaced as a warning (the shortfall also shows in the
    # reported margins).
    def _ceil(ids: float, devs: list[Device]) -> float:
        sig = next((d for d in devs if is_signal_device(d)), devs[0] if devs else None)
        dtype = sig.type if sig else "nmos"
        return model.gm_ceiling(dtype, ids, tech.length.min)

    gm_ceiling_warnings: list[str] = []
    gm1_ceil = _ceil(spec.ibias / 2.0, ip_devices)
    if gm1_req > gm1_ceil:
        gm1_req = gm1_ceil
        gm_ceiling_warnings.append(
            "input-pair gm requirement exceeds the weak-inversion ceiling at "
            "ibias/2 — increase ibias or relax GBW/gain (the design will fall short).")
    gm2_ceil = _ceil(spec.ibias * spec.second_stage_current_ratio, ss_devices)
    if gm2_req > gm2_ceil:
        gm2_req = gm2_ceil
        gm_ceiling_warnings.append(
            "second-stage gm requirement exceeds the weak-inversion ceiling — "
            "increase second_stage_current_ratio/ibias or relax gain.")
    gm3_ceil = _ceil(spec.ibias * spec.third_stage_current_ratio, ts_devices)
    if gm3_req > gm3_ceil:
        gm3_req = gm3_ceil
        gm_ceiling_warnings.append(
            "third-stage gm requirement exceeds the weak-inversion ceiling — "
            "increase third_stage_current_ratio/ibias or relax gain.")

    # --- RNMC: damp the inner pole pair (raise gm2, then Cc2, cap gm3) ---
    # A gm3 cap lands on the third stage's input device only (see below).
    gm3_in_req: float | None = None
    if (compensation_scheme == RNMC and is_three_stage and cc2_f > 0
            and gm1_req > 0 and gm3_req > 0 and ip_devices):
        ip_dev = ip_devices[0]
        gm1_loop = k_fs * model.realized_gm(ip_dev.type, gm1_req, spec.ibias / 2.0)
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
    vod_max_map: dict[str, float] = {}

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
        stage2_out = {d.terminals.get("d") for devs in (
            slot_transistors.get(s, []) for s in SECOND_STAGE_SLOTS)
            for d in devs if is_signal_device(d)}
        for ref, (device, slot) in all_transistors.items():
            if slot in THIRD_STAGE_SLOTS and device.terminals.get("g") in stage2_out:
                gm_req_map[ref] = gm3_in_req

    # --- VDS_sat upper bounds from output swing specs ---
    vdd = spec.vdd
    vss = spec.vss

    # Second- and third-stage device lists (constrain output swing on every
    # path).  NMC skips the second stage: it never drives the output, and a
    # swing floor there only inflates gm2 (gm/Id ↑ at fixed Id), squeezing the
    # gm3/gm2 ratio its inner loop needs.  (RNMC is left as is: its inner
    # loop wraps the second stage, and gf180 SPICE rings without the floor.)
    swing_slots = (THIRD_STAGE_SLOTS if nested_miller
                   else (*SECOND_STAGE_SLOTS, *THIRD_STAGE_SLOTS))
    all_ss_device_lists = [
        slot_transistors[s]
        for s in swing_slots
        if s in slot_transistors
    ]

    if spec.output_swing_max_v is not None:
        vds_sat_max = vdd - spec.output_swing_max_v
        if vds_sat_max > 0.0:
            # Load transistors constrain the high-side swing.
            for d in ld_devices:
                vod_max_map[d.ref] = vds_sat_max
            # Second-stage PMOS (current-source load) constrains swing on every path.
            for devs in all_ss_device_lists:
                for d in devs:
                    if d.type == "pmos":
                        vod_max_map[d.ref] = min(
                            vod_max_map.get(d.ref, float("inf")), vds_sat_max
                        )

    if spec.output_swing_min_v is not None:
        vds_sat_max_low = spec.output_swing_min_v - vss
        if vds_sat_max_low > 0.0:
            # Second-stage NMOS constrains the low-side swing on every path.
            for devs in all_ss_device_lists:
                for d in devs:
                    if d.type == "nmos":
                        vod_max_map[d.ref] = min(
                            vod_max_map.get(d.ref, float("inf")), vds_sat_max_low
                        )

    return gm_req_map, vod_max_map, cc_pf, cc2_pf, gm_ceiling_warnings


def lift_nodal_cmrr(
    size: Callable[[float], SizingResult],
    all_transistors: dict[str, tuple[Device, str]],
    model: DeviceModel,
    spec: SizingSpec,
) -> SizingResult:
    """Size a chain that reports the nodal CMRR for ``spec.cmrr_min_db``.

    ``size(cmrr_gm1)`` runs the sizer with that gm1 floor in place of the
    tail-only closed form (:func:`compute_requirements`), which follows the
    wrong path on these chains: a mirror load cancels the common-mode current
    the tail lets through, and the pair's drain imbalance sets the CMRR
    instead, ``≈ gm1/|gds1 − gds2|`` (issue #290).  Raising gm1 against
    ``2·gd_tail`` can even lower that CMRR (issue #296).

    So the first sizing takes no CMRR floor.  While the CMRR it reports is
    short, the input pair's gm is raised by the shortfall -- to first order
    the nodal CMRR is proportional to gm1 -- up to the widest single device
    or the weak-inversion ceiling, and the circuit is re-sized, at most
    ``_CMRR_PASSES`` times.  A re-size is kept only when it reports a higher
    CMRR, keeps its bias, and loses or worsens no other spec: a wider pair
    moves the levels that set the drain imbalance, so the CMRR is not
    monotone in gm1, and a larger gm1 at the same Cc lifts GBW and costs
    phase margin.  A target left short shows as a negative ``cmrr_db``
    margin.
    """
    best = size(0.0)
    ref, (device, _slot) = next(
        (ref, entry) for ref, entry in all_transistors.items()
        if entry[1] == "input_pair" and is_signal_device(entry[0]))
    for _ in range(_CMRR_PASSES):
        cmrr = best.metrics.get("cmrr_db")
        if cmrr is None or cmrr >= spec.cmrr_min_db:
            break
        s = best.transistors[ref]
        gm1 = min(model.gm(device.type, s.w_um, s.l_um, s.ids_a),
                  model.gm_ceiling(device.type, s.ids_a, s.l_um))
        gm1_max = widest_gm(model, device.type, s)
        if gm1 >= gm1_max:
            break
        trial = size(min(gm1 * 10.0 ** ((spec.cmrr_min_db - cmrr) / 20.0), gm1_max))
        if not _lifts_cmrr(trial, best):
            break
        best = trial
    return best


def _lifts_cmrr(trial: SizingResult, best: SizingResult) -> bool:
    """Whether ``trial`` reports a higher CMRR than ``best`` at no cost to its
    bias or any other spec: none ``best`` met is lost, and none it missed
    falls further short."""
    if trial.metrics.get("cmrr_db", -math.inf) <= best.metrics["cmrr_db"]:
        return False
    if best.bias_feasible and not trial.bias_feasible:
        return False
    return all(trial.margins.get(key, -math.inf) >= min(margin, 0.0)
               for key, margin in best.margins.items() if key != "cmrr_db")


def raise_two_stage_gm(
    gm_req_map: dict[str, float],
    all_transistors: dict[str, tuple[Device, str]],
    gm1: float | None,
    gm2: float | None,
) -> tuple[dict[str, float], frozenset[str]]:
    """Raise the input pair's and second stage's gm requirements to the gm1
    and gm2 :func:`~.metrics.two_stage_replan` found on the sized circuit.

    :param gm_req_map: ref -> required gm in A/V, 0 for a device with none.
    :param all_transistors: ref -> ``(Device, slot)``.
    :param gm1: the input pair's new gm in A/V, ``None`` to leave it.
    :param gm2: the second stage's new gm in A/V, ``None`` to leave it.
    :returns: ``(raised, second_stage_refs)``: a new map in which every
        signal device's requirement is at least its new gm, and the refs of
        the second-stage devices raised.
    """
    raised = dict(gm_req_map)
    second_stage_refs = set()
    for ref, g in gm_req_map.items():
        dev, slot = all_transistors[ref]
        if not g or not is_signal_device(dev):
            continue
        if gm1 is not None and slot == "input_pair":
            raised[ref] = max(g, gm1)
        elif gm2 is not None and slot in SECOND_STAGE_SLOTS:
            raised[ref] = max(g, gm2)
            second_stage_refs.add(ref)
    return raised, frozenset(second_stage_refs)
