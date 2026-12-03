"""Stage-interface DC feasibility: the first-stage output pin vs the load window.

The second stage's input device pins the first-stage output node at a level of
its own: its ``V_GS`` above the source rail (a common-source stage) or the
quiescent output level plus ``V_GS`` (a follower).  A cascode load needs that
same node inside a saturation window: above its NMOS output-leg stack (mirror
diode levels + Vdsat floors) and below its PMOS stack.  Per-device gm/Id
planning never compares the two (issue #124): every telescopic-load candidate
comes back ``bias_feasible = True`` and dies at the SPICE ``.op`` gate with
the mirror's output cascode in triode.

:func:`check_stage_interface` computes both levels post-geometry and, when the
pin falls outside the window, tries to close the gap with the plan's real
degrees of freedom before rejecting:

1. **Mirror stack** — the violated side's load mirror groups move toward weak
   inversion (lower diode ``V_GS`` and Vdsat lower the whole stack
   requirement).  Mirror devices carry no gm requirement, so this knob is
   always spec-safe; re-sizing the whole gate group at one gm/Id preserves the
   mirror ratios (W tracks each device's current).
2. **Second-stage device** — its ``|V_GS|`` may move only while
   ``gm/Id · Id`` still meets the stage's gm requirement (a minimum), so a
   follower can be pushed toward weak inversion (lower pin) but a
   common-source stage sized exactly at ``gm_req/Id`` cannot move the other
   way.

When no LUT point reaches the margin but some assignment still clears the raw
bounds, the closest-fitting sizing is kept and the SPICE gate stays the ground
truth.  When even the raw bounds cannot be cleared, the verdict is an honest
``bias_feasible = False`` with an explanatory warning — the candidate is
rejected before the SPICE evaluation it cannot pass.

Scope, single-ended: cascode loads only — non-cascode SE loads have enough
headroom for the window never to bind.

Scope, fully differential (issue #161): the constraint is an *equality*, not a
window — but only where the interface level is genuinely pinned.  A CMFB that
senses the interface nets servos the first-stage output CM to mid-rail, and
the second-stage input cannot pull the node anywhere: its designed ``|V_GS|``
must *match* that level or the (open-loop) second-stage output CM rails,
which is exactly how every CMFB-loaded FD variant died at the SPICE bench
before this check existed.  The repair moves the second-stage pair (gm
requirement permitting), always both sides at the same gm/Id.

Exempt FD families: resistor loads (a linear load self-biases at the load
line — no knife edge); a CMFB sensing the second-stage outputs (the loop
closes around the interface itself); and mirror/diode loads without CMFB
(``active_load_*`` — the mirror's high-impedance side floats and absorbs the
mismatch, so an equality model provably over-constrains them: it traded two
comfortable SPICE passes for fails in the ptm45 A/B).  What those unregulated
families need is an FD ``.op`` verdict, tracked in issue #162.
"""
from __future__ import annotations

from ...physics.devices.gmid_model import GmIdModel
from ...models import SizingSpec, TechParams, TransistorSizing
from ...physics.structure.conventions import (
    RAILS,
    is_fully_differential,
    is_signal_device,
    next_stage_signal_device,
)
from ...physics.structure.recognition import has_cascode, mirror_groups

__all__ = ["check_stage_interface"]

#: Saturation slack the repair aims for between the pin and each stack bound.
_MARGIN_V = 0.05


def _diode_level(net: str | None, diode_by_net: dict, sizing: dict,
                 spec: SizingSpec, _depth: int = 0) -> float | None:
    """DC level of ``net`` when a diode chain ties it to a rail, else ``None``."""
    if net is None or _depth > 8:
        return None
    if net in RAILS:
        return spec.rail_v(net)
    d = diode_by_net.get(net)
    s = sizing.get(d.ref) if d is not None else None
    if s is None:
        return None
    base = _diode_level(d.terminals.get("s"), diode_by_net, sizing, spec,
                        _depth + 1)
    if base is None:
        return None
    return base + abs(s.vgs_v) if d.type == "nmos" else base - abs(s.vgs_v)


def _stack_bound(net: str, dtype: str, devs: list, pair_refs: set[str],
                 sizing: dict, spec: SizingSpec) -> float | None:
    """Level the ``dtype`` stack at ``net`` demands of the node.

    ``nmos`` → a *lower* bound (the node must sit above the stack to keep it
    saturated); ``pmos`` → an *upper* bound.  ``None`` when no such stack
    hangs off ``net``.

    Walks drain→source from ``net`` toward the rail, accumulating each crossed
    device's Vdsat, until an anchor with a known level: a supply rail, a
    mirror cascode whose gate level comes from diode drops (source pinned at
    gate − ``V_GS``), or the input pair (source pinned at Vcm ∓ ``V_GS`` by
    the feedback-held inputs).
    """
    sgn = 1.0 if dtype == "nmos" else -1.0
    vcm = spec.vcm
    by_drain: dict[str, object] = {}
    diode_by_net: dict[str, object] = {}
    for d in devs:
        if d.type != dtype:
            continue
        by_drain.setdefault(d.terminals.get("d"), d)
        if d.terminals.get("g") == d.terminals.get("d"):
            diode_by_net.setdefault(d.terminals.get("d"), d)
    node, floor, seen = net, 0.0, set()
    while node not in seen:
        seen.add(node)
        dev = by_drain.get(node)
        s = sizing.get(dev.ref) if dev is not None else None
        if s is None:
            return None
        floor += abs(s.vds_sat_v)
        if dev.ref in pair_refs:
            return vcm - sgn * abs(s.vgs_v) + sgn * floor
        gate = dev.terminals.get("g")
        g_lvl = (_diode_level(gate, diode_by_net, sizing, spec)
                 if gate != node else None)
        if g_lvl is not None:
            return g_lvl - sgn * abs(s.vgs_v) + sgn * floor
        src = dev.terminals.get("s")
        if src in RAILS:
            return spec.rail_v(src) + sgn * floor
        node = src
    return None


def _pin_level(dev, s: TransistorSizing, spec: SizingSpec) -> float | None:
    """DC level ``dev`` pins its gate (the stage-interface node) at."""
    vgs = abs(s.vgs_v)
    src, drn = dev.terminals.get("s"), dev.terminals.get("d")
    if src in RAILS:  # common-source: gate = source rail ± V_GS
        return spec.rail_v(src) + (vgs if dev.type == "nmos" else -vgs)
    if drn in RAILS:  # follower: gate = quiescent output ± V_GS
        # Deliberately not spec.vcm: this is the *output* quiescent level, not the
        # input CM.  An explicit input-CM field on SizingSpec must not move it.
        vout_q = (spec.vdd + spec.vss) / 2.0
        return vout_q + (vgs if dev.type == "nmos" else -vgs)
    return None


def _resize_at(model: GmIdModel, tech: TechParams, dev,
               s: TransistorSizing, gm_id: float) -> TransistorSizing | None:
    idw = model.lut.id_per_w(dev.type, gm_id, s.l_um)
    if idw <= 0:
        return None
    w = tech.width.snap(abs(s.ids_a) / idw)
    return TransistorSizing(
        ref=dev.ref, w_um=w, l_um=s.l_um, ids_a=s.ids_a,
        vgs_v=model.vgs(dev.type, w, s.l_um, s.ids_a),
        vds_sat_v=model.vds_sat(dev.type, w, s.l_um, s.ids_a),
    )


def _mirror_group_devs(load_devs: list, dtype: str) -> list:
    """The load's current mirrors of one type, references and outputs alike.

    :param load_devs: the ``load`` slot's MOSFETs.
    :param dtype: ``"nmos"`` or ``"pmos"``.
    :returns: every device of each ``dtype`` mirror
        (:func:`~.recognition.mirror_groups`) among ``load_devs``.
    """
    return [d for reference, outputs in mirror_groups(load_devs)
            if reference.type == dtype for d in (reference, *outputs)]


def _fd_ss_devices(slot_transistors: dict[str, list]) -> list:
    """Both sides' second-stage signal devices (the symmetric FD pair).

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: the signal device of each of ``second_stage_p`` and
        ``second_stage_n`` that has one.
    """
    devs = []
    for slot in ("second_stage_p", "second_stage_n"):
        sig = next((d for d in slot_transistors.get(slot, [])
                    if is_signal_device(d)), None)
        if sig is not None:
            devs.append(sig)
    return devs


def _fd_interface_target(
    cmfb_devs: list, spec: SizingSpec, iface_nets: set[str],
) -> float | None:
    """The level the FD first-stage output CM is servoed to, when pinned.

    A CMFB that senses the interface nets holds their CM at mid-rail
    (``vcm_ref`` in every testbench rig).  ``None`` for every other family:
    resistor loads self-bias, a CMFB sensing the second-stage outputs closes
    the loop around this node itself, and a mirror/diode load without CMFB
    leaves its high-impedance side floating (absorbing the mismatch), so no
    equality holds — see the module docstring and issue #162.

    :param cmfb_devs: the ``cmfb`` slot's MOSFETs and resistors; empty
        without a CMFB.
    :param spec: the performance spec, for the rails.
    :param iface_nets: the first-stage output nets.
    :returns: the level in V, or ``None`` when the CM is not pinned there.
    """
    if not cmfb_devs:
        return None
    touched: set[str] = set()
    for d in cmfb_devs:
        touched.update(d.terminals.values())
    if touched & iface_nets:
        # Deliberately not spec.vcm: the CMFB holds the *output* CM at mid-rail.
        # An explicit input-CM field on SizingSpec must not move it.
        return (spec.vdd + spec.vss) / 2.0
    return None


def _check_fd_interface(
    model: GmIdModel,
    slot_transistors: dict[str, list],
    slot_resistors: dict[str, list],
    sizing: dict[str, TransistorSizing],
    gm_req_map: dict[str, float],
    spec: SizingSpec,
    tech: TechParams,
) -> tuple[dict[str, TransistorSizing], list[str], bool]:
    """FD stage-interface check: second-stage ``|V_GS|`` vs the CMFB-pinned CM.

    Repairs move the second-stage pair (gm-requirement permitting) — always
    both sides at the same gm/Id so the circuit stays symmetric.  Within
    ``_MARGIN_V`` → feasible; within twice that after the best repair → keep
    the closest sizing and let the SPICE gate decide; beyond → honest
    ``bias_feasible = False``.

    :param model: the gm/Id device model.
    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param slot_resistors: FBR slot name -> resistors in that slot.
    :param sizing: ref -> the device's sizing.
    :param gm_req_map: ref -> required gm in A/V, which a repair keeps.
    :param spec: the performance spec.
    :param tech: the technology.
    :returns: ``(sizing, warnings, feasible)``.
    """
    ss = _fd_ss_devices(slot_transistors)
    if len(ss) != 2 or not slot_transistors.get("load"):
        return sizing, [], True
    s0 = sizing.get(ss[0].ref)
    if s0 is None:
        return sizing, [], True
    iface_nets = {d.terminals.get("g") for d in ss}
    target = _fd_interface_target(
        slot_transistors.get("cmfb", []) + slot_resistors.get("cmfb", []),
        spec, iface_nets)
    if target is None:
        return sizing, [], True
    pin = _pin_level(ss[0], s0, spec)
    if pin is None or abs(pin - target) <= _MARGIN_V:
        return sizing, [], True

    # --- repair: scan second-stage gm/Id, both sides together -------------
    axis = [float(g) for g in model.lut.gm_id_axis]
    gm_req = max(gm_req_map.get(d.ref, 0.0) for d in ss)

    def apply(gm_s):
        cand = dict(sizing)
        for d in ss:
            s = cand.get(d.ref)
            ns = _resize_at(model, tech, d, s, gm_s) if s else None
            if ns is None:
                return None
            cand[d.ref] = ns
        return cand

    best, best_err = sizing, abs(pin - target)
    for gm_s in (g for g in axis if g * abs(s0.ids_a) >= gm_req):
        cand = apply(gm_s)
        if cand is None:
            continue
        p2 = _pin_level(ss[0], cand[ss[0].ref], spec)
        if p2 is None:
            continue
        err = abs(p2 - target)
        if err <= _MARGIN_V:
            return cand, [], True  # first fit = least deviation
        if err < best_err:
            best, best_err = cand, err

    if best_err <= 2 * _MARGIN_V:
        # Close but not within margin: keep the closest-fitting sizing and
        # let the SPICE gate ground the verdict.
        return best, [], True

    warning = (
        f"FD stage interface cannot bias: the CMFB pins the first-stage "
        f"output CM at {target:.2f} V but the second-stage input sits "
        f"{pin:.2f} V from its rail — no symmetric gm/Id assignment closes "
        "the gap, so the (open-loop) second-stage output CM will rail "
        "(use a different load / second-stage pairing or supply)."
    )
    return sizing, [warning], False


def check_stage_interface(
    model: GmIdModel,
    slot_transistors: dict[str, list],
    slot_resistors: dict[str, list],
    sizing: dict[str, TransistorSizing],
    gm_req_map: dict[str, float],
    spec: SizingSpec,
    tech: TechParams,
) -> tuple[dict[str, TransistorSizing], list[str], bool]:
    """Return ``(sizing, warnings, feasible)``; never mutates the input.

    A repaired sizing (mirror stack and/or second-stage device moved to a
    fitting gm/Id) comes back in a new mapping.  ``feasible`` is ``False``
    only when no LUT point clears the raw bounds.

    :param model: the gm/Id device model.
    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param slot_resistors: FBR slot name -> resistors in that slot; a CMFB's
        sense resistors decide whether it pins the interface.
    :param sizing: ref -> the device's sizing.
    :param gm_req_map: ref -> required gm in A/V, which a repair keeps.
    :param spec: the performance spec.
    :param tech: the technology.
    :returns: ``(sizing, warnings, feasible)``.
    """
    if is_fully_differential(slot_transistors):
        return _check_fd_interface(model, slot_transistors, slot_resistors, sizing,
                                   gm_req_map, spec, tech)
    load_devs = slot_transistors.get("load", [])
    if not has_cascode(load_devs):
        return sizing, [], True
    ss_dev = next_stage_signal_device(slot_transistors)
    net_mid = ss_dev.terminals.get("g") if ss_dev is not None else None
    s_ss = sizing.get(ss_dev.ref) if ss_dev is not None else None
    if not (net_mid and s_ss):
        return sizing, [], True

    ip_devs = slot_transistors.get("input_pair", [])
    pair_refs = {d.ref for d in ip_devs}
    stack_devs = load_devs + ip_devs

    def window(szg):
        return (_stack_bound(net_mid, "nmos", stack_devs, pair_refs, szg, spec),
                _stack_bound(net_mid, "pmos", stack_devs, pair_refs, szg, spec))

    def slack(pin, lo, hi):
        vals = [pin - lo if lo is not None else float("inf"),
                hi - pin if hi is not None else float("inf")]
        return min(vals)

    lo, hi = window(sizing)
    pin = _pin_level(ss_dev, s_ss, spec)
    if pin is None or slack(pin, lo, hi) >= _MARGIN_V:
        return sizing, [], True

    # --- repair: scan mirror-group and second-stage gm/Id candidates -------
    axis = [float(g) for g in model.lut.gm_id_axis]
    mirror_devs = []
    if lo is not None and pin < lo + _MARGIN_V:
        mirror_devs += _mirror_group_devs(load_devs, "nmos")
    if hi is not None and pin > hi - _MARGIN_V:
        mirror_devs += _mirror_group_devs(load_devs, "pmos")
    gm_req_ss = gm_req_map.get(ss_dev.ref, 0.0)
    ss_cands = [None] + [g for g in axis if g * abs(s_ss.ids_a) >= gm_req_ss]

    best, best_slack = sizing, slack(pin, lo, hi)
    for gm_m in [None] + (axis if mirror_devs else []):
        base = sizing
        if gm_m is not None:
            base = dict(sizing)
            for d in mirror_devs:
                s = base.get(d.ref)
                ns = _resize_at(model, tech, d, s, gm_m) if s else None
                if ns is not None:
                    base[d.ref] = ns
        for gm_s in ss_cands:
            cand = base
            if gm_s is not None:
                ns = _resize_at(model, tech, ss_dev, s_ss, gm_s)
                if ns is None:
                    continue
                cand = dict(base)
                cand[ss_dev.ref] = ns
            lo2, hi2 = window(cand)
            pin2 = _pin_level(ss_dev, cand[ss_dev.ref], spec)
            if pin2 is None:
                continue
            sl = slack(pin2, lo2, hi2)
            if sl >= _MARGIN_V:
                return cand, [], True  # first fit = least deviation
            if sl > best_slack:
                best, best_slack = cand, sl

    if best_slack >= 0.0:
        # Clears the raw bounds but not the margin: keep the closest-fitting
        # sizing and let the SPICE gate ground the verdict.
        return best, [], True

    parts = []
    if lo is not None and pin < lo:
        parts.append(f"≥ {lo:.2f} V (its NMOS output-leg stack)")
    if hi is not None and pin > hi:
        parts.append(f"≤ {hi:.2f} V (its PMOS output-leg stack)")
    warning = (
        f"stage interface cannot bias: the second-stage input pins the "
        f"first-stage output at {pin:.2f} V but the load needs it "
        + " and ".join(parts)
        + " — no gm/Id assignment closes the gap, the load's output leg "
          "will triode (use a different load / second-stage pairing or "
          "raise the supply)."
    )
    return sizing, [warning], False
