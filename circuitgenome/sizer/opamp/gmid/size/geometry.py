"""Procedural geometry assignment for the gm/Id sizing path.

Replaces CP-SAT for PTM nodes: geometry is *computed*, not searched.  With ``Id``
fixed by KCL and ``gm/Id = gm_req/Id`` fixed, the LUT gives ``Id/W → W``
directly, so this is a deterministic forward pass:

1. per-device ``(W, L)`` from :meth:`GmIdModel.geometry_for`;
2. snap ``W`` to the width grid (``L`` is already grid-aligned by the L-policy);
3. **symmetry** — matched pairs get the anchor's geometry (plain assignment);
4. **mirror ratios** — each output's ``W`` is the *exact* current ratio times the
   diode-connected reference's ``W`` at matched ``L`` (no ``Fraction`` rounding);
5. **load margin** — a single-ended plain current-source load balancing a
   mirrored tail gets ``_LOAD_CS_MARGIN`` extra width (see its docstring).

Symmetry is applied before mirror ratios; on the rare device that is both, the
mirror constraint wins (it is the bias-current-correctness fix).  Both rules are
self-consistent for matched pairs, so the order only matters for resolution, not
for the result.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from ....devices.device_model import CASCODE, SIGNAL, sized_transistor
from ....devices.gmid_model import GmIdModel
from ....models import TechParams, TransistorSizing
from ...physics.plan.matching import matched_groups, mirror_ratios
from ...physics.structure.conventions import (
    STAGE_SLOTS,
    gain_stage_count,
    is_fully_differential,
)
from ...physics.structure.recognition import LoadKind, classify_load, mirror_groups

if TYPE_CHECKING:
    from ..intent import TransistorIntent

#: Deliberate strength margin for a plain current-source load that balances a
#: mirrored tail current.  A single-ended first stage with a non-mirror
#: current-source load has no feedback fixing the load-vs-tail current balance
#: (no diode in the signal path, no CMFB): at an exact mirror ratio the fold
#: node drifts until the input pair triodes or the output rails.  Sizing the
#: load mirror slightly strong settles the node toward the load's supply rail,
#: keeping the input pair saturated with the load at the edge of saturation.
_LOAD_CS_MARGIN = 1.05

#: Fraction of the swing-derived Vdsat budget (``vod_max_map``) the plan
#: targets for output-path devices.  The swing bench reads the tracking
#: region out to small-signal slope ≥ 0.7, which cuts off noticeably before
#: the Vdsat point — a device sized exactly at the budget measures ~50 mV
#: short of the spec (issue #126).  Half the budget is the validated margin;
#: devices whose solved/policy Vdsat already fits are untouched.
_SWING_VDSAT_FRACTION = 0.5


def swing_gm_id_floor(
    model: GmIdModel, dtype: str, l_um: float, vod_max: float,
) -> tuple[float, bool]:
    """gm/Id floor so ``vds_sat ≤ _SWING_VDSAT_FRACTION · vod_max``.

    Returns ``(floor, fits_raw_budget)``.  ``floor`` is the smallest LUT
    gm/Id meeting the margin target (weaker inversion = lower Vdsat), or the
    table's weakest-inversion point as best effort when no point reaches the
    target.  ``fits_raw_budget`` is ``False`` when even the weakest inversion
    cannot fit the *raw* budget — the output stage cannot meet the swing
    spec at all.

    :param model: the gm/Id device model.
    :param dtype: ``"nmos"`` or ``"pmos"``.
    :param l_um: the device's channel length in µm.
    :param vod_max: the device's swing-derived Vdsat budget in V.
    :returns: ``(floor, fits_raw_budget)``: the gm/Id floor in 1/V, and
        whether the device can fit the raw budget.
    """
    floor = model.lut.min_gm_id_for_vdsat(dtype, l_um,
                                          vod_max * _SWING_VDSAT_FRACTION)
    if floor is not None:
        return floor, True
    weakest = float(model.lut.gm_id_axis[-1])
    return weakest, model.lut.vdsat(dtype, weakest, l_um) <= vod_max


def _output_stage_slots(slot_transistors: dict[str, list]) -> frozenset[str]:
    """Slots whose devices sit on the amplifier output node.

    ``compute_requirements`` puts swing bounds on second/third-stage devices
    *and* on the first-stage load; for a multi-stage circuit only the last
    stage touches the output, so the load's entry must not re-bias the first
    stage here.  One-stage circuits keep the load as the output path.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: the second- and third-stage slot names for a multi-stage
        circuit, ``{"load"}`` for a one-stage circuit.
    """
    if gain_stage_count(slot_transistors) > 1:
        return STAGE_SLOTS
    return frozenset({"load"})


def _mirror_tied_refs(all_transistors: dict[str, tuple]) -> set[str]:
    """Refs whose W is later overwritten by :func:`_apply_mirror_ratios`.

    A per-device gm/Id floor cannot stick on a mirror *output* — its geometry
    tracks the diode reference's inversion level — so such devices are only
    checked against the raw budget after the mirror pass.

    :param all_transistors: ref -> ``(Device, slot)``.
    :returns: the refs of every current-mirror output
        (:func:`~.recognition.mirror_groups`).
    """
    mosfets = [d for d, _slot in all_transistors.values()]
    return {d.ref for _reference, outputs in mirror_groups(mosfets) for d in outputs}


def _apply_symmetry(
    W: dict[str, float], L: dict[str, float], slot_transistors: dict[str, list],
    ids_map: dict[str, float],
) -> None:
    """Matched devices share the first one's geometry (plain assignment).

    :param W: ref -> width in µm, updated in place.
    :param L: ref -> length in µm, updated in place.
    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param ids_map: ref -> planned drain current in A; devices match only at
        the same current (:func:`~.matching.matched_groups`).
    """
    for group in matched_groups(slot_transistors, ids_map):
        anchor = group[0].ref
        for d in group[1:]:
            W[d.ref], L[d.ref] = W[anchor], L[anchor]


def _apply_mirror_ratios(
    W: dict[str, float],
    L: dict[str, float],
    all_transistors: dict[str, tuple],
    ids_map: dict[str, float],
    snap,
) -> None:
    """Current-mirror outputs track the reference W by the exact current ratio.

    Output W is the current ratio (:func:`~.matching.mirror_ratios`) times the
    reference's W at matched L (no ``Fraction`` rounding).  ``snap`` must not
    cap the result: a mirror output's current *is* its width ratio, so one
    clamped to the widest single device carries less than planned -- a total
    width is built from parallel fingers instead
    (:meth:`~circuitgenome.sizer.models.GridSpec.snap_total`).

    :param W: ref -> width in µm, updated in place.
    :param L: ref -> length in µm, updated in place.
    :param all_transistors: ref -> ``(Device, slot)``.
    :param ids_map: ref -> planned drain current in A.
    :param snap: snaps a total width to the grid.
    """
    mosfets = [d for d, _slot in all_transistors.values()]
    for reference, output, ratio in mirror_ratios(mosfets, ids_map):
        L[output.ref] = L[reference.ref]
        W[output.ref] = snap(ratio * W[reference.ref])


def _apply_load_current_margin(
    W: dict[str, float], slot_transistors: dict[str, list], snap
) -> None:
    """Give a knife-edge current-source load ``_LOAD_CS_MARGIN`` extra width.

    Applies only to the single-ended, no-CMFB case: a ``load`` slot classified
    :attr:`~.recognition.LoadKind.CURRENT_SOURCE` balancing a MOSFET tail's fixed
    current.  This is an explicit design-intent margin — the old uncascoded
    pref branch's ~4% current surplus provided it by accident (issue #103).

    :param W: ref -> width in µm, updated in place.
    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param snap: snaps a total width to the grid.
    """
    fd = is_fully_differential(slot_transistors)
    load = [d for d in slot_transistors.get("load", [])
            if d.type in ("nmos", "pmos")]
    tail = [d for d in slot_transistors.get("tail_current", [])
            if d.type in ("nmos", "pmos")]
    if fd or not tail or classify_load(load, []) is not LoadKind.CURRENT_SOURCE:
        return
    for d in load:
        if d.ref in W:
            W[d.ref] = snap(W[d.ref] * _LOAD_CS_MARGIN)


def assign_geometry_gmid(
    model: GmIdModel,
    all_transistors: dict[str, tuple],      # ref → (Device, slot_name)
    slot_transistors: dict[str, list],      # slot_name → [Device, ...]
    ids_map: dict[str, float],              # ref → IDS in A
    intents: dict[str, "TransistorIntent"],  # ref → resolved per-device design intent
    gm_target_map: dict[str, float],        # ref → required gm in A/V (signal devices)
    tech: TechParams,
    vod_max_map: dict[str, float] | None = None,  # ref → max VDS_sat in V (swing)
    wide_refs: frozenset[str] = frozenset(),  # refs built past width.max (fingers)
) -> tuple[dict[str, TransistorSizing], list[str], bool]:
    """Return ``({ref: TransistorSizing}, warnings, feasible)`` for the gm/Id path.

    Geometry follows each device's :class:`~.intent.TransistorIntent`: its role,
    its (per-block) gm/Id region and channel length.  Signal devices ignore the
    intent's gm/Id and solve it from ``gm_target_map``.

    ``vod_max_map`` carries the output-swing Vdsat budgets: output-path devices
    get a gm/Id floor targeting ``_SWING_VDSAT_FRACTION`` of their budget.
    Excluded from the floor (but still checked against the raw budget):

    * **mirror outputs** — their inversion tracks the diode reference;
    * **signal devices under a cascode first-stage load** — their ``V_GS`` is
      the stage-interface pin (:mod:`~.size.stage_interface`), and moving it for
      swing breaks the knife-edge saturation window (measured: 18 accepted
      folded-cascode + common_source_nmos candidates lost to a blanket floor).
      Those candidates' high loop gain keeps the swing bench tracking well
      past the Vdsat point, so the floor is not needed there.

    ``wide_refs`` keep their full LUT width past ``tech.width.max`` (parallel
    fingers, :attr:`~circuitgenome.sizer.models.TransistorSizing.fingers`); every other device
    is capped at the widest single device.

    ``feasible`` is ``False`` when an output-path device cannot fit its raw
    budget even at the weakest inversion.  The warnings that say so come
    first; the gm/Id-ceiling advisories, which set no verdict, follow them.

    :param model: the gm/Id device model.
    :param all_transistors: ref -> ``(Device, slot)``.
    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param ids_map: ref -> planned drain current in A.
    :param intents: ref -> the device's resolved design intent.
    :param gm_target_map: ref -> required gm in A/V, for the signal devices.
    :param tech: the technology, for its width grid and widest device.
    :param vod_max_map: ref -> the device's swing-derived Vdsat budget in V,
        or ``None`` for no swing budgets.
    :param wide_refs: refs of the devices built past ``tech.width.max`` from
        parallel fingers.
    :returns: ``(sizing, warnings, feasible)``: ref -> the device's sizing,
        the warnings, and whether every output-path device fits its raw
        swing budget.
    """
    warnings: list[str] = []
    advisories: list[str] = []
    feasible = True
    vod_max_map = vod_max_map or {}
    out_slots = _output_stage_slots(slot_transistors)
    mirror_tied = _mirror_tied_refs(all_transistors)
    cascode_load = any(
        intents[d.ref].role == CASCODE
        for d in slot_transistors.get("load", [])
        if d.ref in intents)

    # --- 1+2: per-device geometry from the LUT (block intent → gm/Id, L), W snapped ---
    W: dict[str, float] = {}
    L: dict[str, float] = {}
    for ref, (device, slot) in all_transistors.items():
        ti = intents[ref]
        gm_id_min = None
        vod = vod_max_map.get(ref)
        if (vod is not None and slot in out_slots and ref not in mirror_tied
                and not (cascode_load and ti.role == SIGNAL)):
            gm_id_min, fits = swing_gm_id_floor(
                model, device.type, model.length_for(ti.l_mult), vod)
            if not fits:
                feasible = False
                warnings.append(
                    f"{ref}: output stage cannot meet the swing spec — even "
                    f"weak-inversion VDS_sat exceeds the {vod:.2f} V budget "
                    f"(rail-to-spec headroom); relax the swing spec or raise "
                    f"the supply.")
        geo = model.geometry_for(
            device.type, ids_map[ref], ti.role, gm_target_map.get(ref),
            gm_id=ti.gm_id, l_um=model.length_for(ti.l_mult),
            gm_id_min=gm_id_min,
        )
        W[ref] = (tech.width.snap_total if ref in wide_refs
                  else tech.width.snap)(geo.w_um)
        L[ref] = geo.l_um
        if geo.gm_id_capped:
            advisories.append(
                f"{ref}: required gm/Id exceeds the weak-inversion ceiling at its "
                f"bias current — increase the stage current or relax GBW/gain "
                f"(the design will fall short).")

    # --- 3: symmetry (matched pairs share the anchor's geometry) ---
    _apply_symmetry(W, L, slot_transistors, ids_map)

    # --- 4: current-mirror ratios (exact, no Fraction approximation) ---
    _apply_mirror_ratios(W, L, all_transistors, ids_map, tech.width.snap_total)

    # --- 5: deliberate margin for a knife-edge current-source load ---
    _apply_load_current_margin(W, slot_transistors, tech.width.snap_total)

    # --- 6: build TransistorSizing with final geometry ---
    sizing: dict[str, TransistorSizing] = {}
    for ref, (device, _slot) in all_transistors.items():
        sizing[ref] = sized_transistor(model, ref, device.type, W[ref], L[ref],
                                       ids_map[ref])

    # --- 7: raw swing budget on mirror-tied output devices (post-mirror W) ---
    for ref, (_device, slot) in all_transistors.items():
        vod = vod_max_map.get(ref)
        if (vod is not None and slot in out_slots and ref in mirror_tied
                and sizing[ref].vds_sat_v > vod):
            feasible = False
            warnings.append(
                f"{ref}: output stage cannot meet the swing spec — its mirror "
                f"group's VDS_sat {sizing[ref].vds_sat_v:.2f} V exceeds the "
                f"{vod:.2f} V budget (rail-to-spec headroom).")
    return sizing, warnings + advisories, feasible
