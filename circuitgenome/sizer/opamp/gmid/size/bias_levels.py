"""Tune the constructed bias generator's level devices (gm/Id pipeline).

The demand-driven bias generator (synthesizer ``bias_construction.py`` +
``config/bias_legs.yaml``) contains two kinds of devices whose operating
point is a *level choice*, not a mirror ratio, so the intent-table geometry
pass cannot size them:

- **Cascode-leg level diodes** (``cascode_gnd``/``cascode_vdd`` legs): the
  rail must sit at the consumer cascode's ``V_GS`` plus its stack's
  saturation floor. The leg's diode covers the ``V_GS`` part (re-sized here
  to match the consumers' planned ``V_GS``, so the rail *tracks* Vth over
  process/temperature) and the floor resistor under it covers the small
  Vdsat floor (``R = floor / I_leg``).
- **The pref branch's wide-swing cascode level** (``ncasc``): the branch's
  NMOS mirror is cascoded to pin its Vds near the master reference's
  (uncascoded it runs at ``vdd - |V_GSP|`` -- the ~4% extra-mirror-hop error
  of issue #103's A/B). The ``ncasc`` diode is sized *narrow* (high
  ``V_GS``) to push the pinned Vds as close to the master's ``V_GS`` as the
  LUT range and the pref node's headroom allow; the cascode itself is
  re-sized to the weak-inversion end (low ``V_GS`` and Vdsat) to maximize
  that reach.  A cascode wider than the widest single device is built from
  parallel fingers rather than capped (issue #369).

Both detections are structural (actual device terminals -- a diode riding a
resistor to a supply, a mirror-drain cascode topped by a diode), so external
netlists without these shapes pass through untouched. Runs after geometry
and the DC operating-point check; its resistor values override the generic
fallback :func:`~.resistors.size_resistors` assigns to nets it cannot
derive.

The pinned Vds can still land too close to the mirror's Vdsat, for example
when a low supply leaves the pref node too little headroom for the
``ncasc`` level (issue #369).  On a single-ended circuit, a mirror whose
planned Vds clears its Vdsat by less than :data:`_PREF_MIRROR_MIN_MARGIN_V`
makes the sizing bias-infeasible.
"""
from __future__ import annotations

from ....devices.gmid_model import GmIdModel
from ...models import SizingSpec
from ....models import TechParams, TransistorSizing
from circuitgenome.synthesizer.models import Device

from ....network.rails import RAILS
from ...physics.structure.conventions import is_fully_differential
from .resistors import _bias_rail_target_v

__all__ = ["tune_bias_levels"]

#: Saturation slack kept between a pinned node and the limit it must clear.
_MARGIN_V = 0.05

#: Least planned room, in V, between the pref mirror's (``mnpref``) Vds and
#: its Vdsat on a single-ended circuit; less makes the sizing bias-infeasible
#: (issue #369).  The planned Vds is ``V_GS`` of the ``ncasc`` diode minus
#: ``V_GS`` of the cascode.  It overstates the Vds SPICE finds, because the
#: cascode's source sits on the mirror's drain while its body sits on ground,
#: which raises its threshold (the body effect), and the plan reads its
#: ``V_GS`` with the source grounded.  On gf180 the error is about 60 mV at a
#: 0.3 V Vds and about 95 mV at 0.42 V.  The value was set while the cascode
#: was still capped at the widest single device, from the issue #373
#: knob-search A/B on gf180 and #369's ibias sweep: #369's 80 µA design then
#: planned 51 mV and SPICE accepted it, so 50 mV was about the largest
#: threshold that rejected nothing SPICE accepted.  It caught 883 of the
#: A/B's 1,305 single-ended points whose mirror SPICE found in triode.  With
#: the cascode built from fingers, those points all plan at least 134 mV and
#: SPICE finds every mirror saturated.
#: Fully-differential circuits are not checked: the SPICE bias check gives no
#: per-device verdict there, and 7 fully-differential knob-search accepts had
#: the mirror in triode (with the cascode capped) yet met every spec.
_PREF_MIRROR_MIN_MARGIN_V = 0.050


def _size_diode_for_vgs(model: GmIdModel, tech: TechParams, dtype: str,
                        s: TransistorSizing, target_vgs: float,
                        cap_vgs: float | None = None) -> TransistorSizing | None:
    """``s`` re-sized so its ``|vgs|`` lands closest to ``target_vgs``.

    Every gm/Id on the table is tried, at the device's own current and
    length, with the width capped at the widest single device.

    :param model: the gm/Id device model.
    :param tech: the technology, for the width grid.
    :param dtype: ``"nmos"`` or ``"pmos"``.
    :param s: the diode's sizing as it stands.
    :param target_vgs: the ``|vgs|`` to land on, in V.
    :param cap_vgs: the most ``|vgs|`` allowed, in V; ``None`` for no cap.
    :returns: the re-sized diode, or ``None`` when no table point is at or
        under the cap.
    """
    cands = [c for gm_id in model.lut.gm_id_axis
             if (c := model.resize(dtype, s, float(gm_id), tech.width.snap))
             is not None]
    if cap_vgs is not None:
        cands = [c for c in cands if abs(c.vgs_v) <= cap_vgs]
    if not cands:
        return None
    return min(cands, key=lambda c: abs(abs(c.vgs_v) - target_vgs))


def _tune_cascode_legs(bg_mosfets: list[Device], bg_resistors: list[Device],
                       consumers, ids_map, sizing, model, spec, tech,
                       out_r: dict[str, float]) -> None:
    """Re-size each cascode leg's level diode and floor resistor in place.

    A cascode leg is a bias_gen resistor with one end on a supply and the
    other end (``mid``) under a bias_gen diode's source; the diode's drain
    is the rail.

    :param bg_mosfets: the ``bias_gen`` slot's MOSFETs.
    :param bg_resistors: the ``bias_gen`` slot's resistors.
    :param consumers: every MOSFET outside the bias generator.
    :param ids_map: ref -> planned drain current in A.
    :param sizing: ref -> sizing, updated in place.
    :param model: the gm/Id device model.
    :param spec: the performance spec, for the rail levels.
    :param tech: the technology, for the width grid.
    :param out_r: ref -> floor-resistor value in Ω, filled in place.
    """
    for r in bg_resistors:
        t1, t2 = r.terminals.get("t1"), r.terminals.get("t2")
        supply = next((t for t in (t1, t2) if t in RAILS), None)
        mid = next((t for t in (t1, t2) if t and t not in RAILS), None)
        if supply is None or mid is None:
            continue
        diode = next(
            (d for d in bg_mosfets
             if d.terminals.get("s") == mid
             and d.terminals.get("d") == d.terminals.get("g")),
            None,
        )
        if diode is None:
            continue  # a tunable leg's rail resistor -- size_resistors owns it
        rail = diode.terminals["d"]
        s = sizing.get(diode.ref)
        target_abs = _bias_rail_target_v(rail, consumers, sizing, spec)
        if s is None or target_abs is None:
            continue
        vgs_targets = [
            abs(cs.vgs_v) for dev in consumers
            if dev.terminals.get("g") == rail
            and dev.terminals.get("d") != rail
            and (cs := sizing.get(dev.ref)) is not None and cs.vgs_v
        ]
        if not vgs_targets:
            continue
        target_vgs = sum(vgs_targets) / len(vgs_targets)
        i_leg = abs(ids_map.get(diode.ref, spec.ibias)) or spec.ibias

        tuned = _size_diode_for_vgs(model, tech, diode.type, s, target_vgs)
        if tuned is not None:
            sizing[diode.ref] = tuned
        vgs_actual = abs(sizing[diode.ref].vgs_v)
        span = (target_abs - spec.vss) if supply != "vdd!" \
            else (spec.vdd - target_abs)
        floor = max(span - vgs_actual, 0.0)
        out_r[r.ref] = floor / i_leg if floor > 0 else 1.0


def _tune_pref_cascode(bg_mosfets: list[Device], sizing, model, spec,
                       tech) -> list[tuple[str, float, float]]:
    """Re-size the pref branch's wide-swing ``ncasc`` level in place.

    The chain is found structurally: the master diode names the ibias net;
    the pref mirror (gate on ibias, source on gnd) carries a same-slot
    cascode on its drain, topped by a diode-connected PMOS (the pref diode);
    the cascode's gate names the ``ncasc`` diode.

    :param bg_mosfets: the ``bias_gen`` slot's MOSFETs.
    :param sizing: ref -> sizing, updated in place.
    :param model: the gm/Id device model.
    :param spec: the performance spec, for the supply rails.
    :param tech: the technology, for the width grid.
    :returns: one ``(mirror ref, planned Vds, planned Vdsat)`` per pref
        mirror found, in V; the Vds is the ``ncasc`` diode's ``V_GS`` minus
        the cascode's.
    """
    master = next(
        (d for d in bg_mosfets
         if d.type == "nmos"
         and d.terminals.get("d") == d.terminals.get("g")
         and d.terminals.get("s") in RAILS),
        None,
    )
    if master is None:
        return []
    ibias_net = master.terminals["g"]
    levels = []
    for mirror in bg_mosfets:
        if (mirror.type != "nmos" or mirror.ref == master.ref
                or mirror.terminals.get("g") != ibias_net
                or mirror.terminals.get("s") not in RAILS):
            continue
        drain = mirror.terminals.get("d")
        cascode = next(
            (c for c in bg_mosfets
             if c.type == "nmos" and c.terminals.get("s") == drain
             and c.terminals.get("g") not in (ibias_net, None)),
            None,
        )
        if cascode is None:
            continue
        ncasc_net = cascode.terminals["g"]
        ncasc_diode = next(
            (d for d in bg_mosfets
             if d.type == "nmos" and d.ref != cascode.ref
             and d.terminals.get("d") == ncasc_net
             and d.terminals.get("g") == ncasc_net),
            None,
        )
        pref_diode = next(
            (p for p in bg_mosfets
             if p.type == "pmos"
             and p.terminals.get("d") == cascode.terminals.get("d")
             and p.terminals.get("g") == cascode.terminals.get("d")),
            None,
        )
        s_m = sizing.get(mirror.ref)
        s_c = sizing.get(cascode.ref)
        s_d = sizing.get(ncasc_diode.ref) if ncasc_diode else None
        s_p = sizing.get(pref_diode.ref) if pref_diode else None
        if not (s_m and s_c and s_d and s_p):
            continue

        # Cascode to the weak-inversion end: lowest V_GS and Vdsat maximize
        # how high the ncasc diode can push the pinned node.  Its width is
        # not capped at the widest single device: a capped cascode leaves
        # weak inversion as the current grows, and its V_GS rises (issue
        # #369).  The netlist builds the wider total from parallel fingers.
        weak = model.resize("nmos", s_c, float(model.lut.gm_id_axis[-1]),
                            tech.width.snap_total)
        if weak is not None:
            sizing[cascode.ref] = s_c = weak

        # Pin the mirror's Vds (= vgs_ncasc - vgs_cascode) as close to the
        # master's V_GS as the LUT reaches, under the pref node's headroom.
        v_pref = spec.vdd - abs(s_p.vgs_v)
        vgs_master = abs(sizing.get(master.ref, s_m).vgs_v)
        n1_max = v_pref - abs(s_c.vds_sat_v) - _MARGIN_V - spec.vss
        target = vgs_master + abs(s_c.vgs_v)
        cap = n1_max + abs(s_c.vgs_v)
        tuned = _size_diode_for_vgs(model, tech, "nmos", s_d, target,
                                    cap_vgs=cap)
        if tuned is not None:
            sizing[ncasc_diode.ref] = tuned
        vds = abs(sizing[ncasc_diode.ref].vgs_v) - abs(s_c.vgs_v)
        levels.append((mirror.ref, vds, abs(s_m.vds_sat_v)))
    return levels


def _check_pref_mirrors(levels: list[tuple[str, float, float]],
                        slot_transistors: dict[str, list[Device]],
                        ) -> tuple[list[str], bool]:
    """``(warnings, feasible)`` for the pref mirrors' planned saturation room.

    A single-ended circuit is infeasible when a mirror's planned Vds clears
    its Vdsat by less than :data:`_PREF_MIRROR_MIN_MARGIN_V`.  A
    fully-differential circuit always passes (see that constant).

    :param levels: ``(mirror ref, planned Vds, planned Vdsat)`` per pref
        mirror, in V, as :func:`_tune_pref_cascode` returns them.
    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: ``(warnings, feasible)``; one warning per mirror too close to
        triode.
    """
    if is_fully_differential(slot_transistors):
        return [], True
    warnings = [
        f"{ref}: the bias generator's PMOS-reference mirror is planned too "
        f"close to triode — Vds {vds * 1e3:.0f} mV against a Vdsat of "
        f"{vdsat * 1e3:.0f} mV, less than the "
        f"{_PREF_MIRROR_MIN_MARGIN_V * 1e3:.0f} mV of room it needs; lower "
        f"ibias or raise the bias generator's gm/Id."
        for ref, vds, vdsat in levels
        if vds - vdsat < _PREF_MIRROR_MIN_MARGIN_V
    ]
    return warnings, not warnings


def tune_bias_levels(
    slot_transistors: dict[str, list[Device]],
    slot_resistors: dict[str, list[Device]],
    ids_map: dict[str, float],
    sizing: dict[str, TransistorSizing],
    model: GmIdModel,
    spec: SizingSpec,
    tech: TechParams,
) -> tuple[dict[str, TransistorSizing], dict[str, float], list[str], bool]:
    """Return ``(sizing, level_resistors, warnings, bias_feasible)`` with the
    bias levels tuned.

    The input mapping is never mutated. ``level_resistors`` carries the
    cascode legs' floor-resistor values; merge it *over* the generic values
    from :func:`~.resistors.size_resistors` (which cannot derive a level for
    a ``mid`` net and falls back to its representative value).
    ``bias_feasible`` is ``False`` when a pref mirror is planned too close to
    triode (:func:`_check_pref_mirrors`), and the warnings say which.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param slot_resistors: FBR slot name -> resistors in that slot.
    :param ids_map: ref -> planned drain current in A.
    :param sizing: ref -> the device's sizing.
    :param model: the gm/Id device model.
    :param spec: the performance spec.
    :param tech: the technology.
    :returns: ``(sizing, level_resistors, warnings, bias_feasible)``.
    """
    bg_mosfets = slot_transistors.get("bias_gen", [])
    if not bg_mosfets:
        return sizing, {}, [], True

    tuned = dict(sizing)
    level_r: dict[str, float] = {}
    consumers = [d for slot, devs in slot_transistors.items() if slot != "bias_gen"
                 for d in devs]
    _tune_cascode_legs(bg_mosfets, slot_resistors.get("bias_gen", []), consumers,
                       ids_map, tuned, model, spec, tech, level_r)
    levels = _tune_pref_cascode(bg_mosfets, tuned, model, spec, tech)
    warnings, feasible = _check_pref_mirrors(levels, slot_transistors)
    return tuned, level_r, warnings, feasible
