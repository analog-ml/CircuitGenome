"""DC-bias feasibility for the gm/Id pipeline: headroom check, repair, verdict.

The gm/Id sizer assigns currents by KCL and sizes each device for a target
gm/Id, but the LUT is characterized at a fixed ``Vds=Vdd/2`` and never checks
that the *stacked* DC operating points fit the supply with every device
saturated.  At low supplies (PTM nodes) this bites the **tail current source**:
a PMOS input pair lifts its source node ``net_tail`` to ``Vcm + |Vgs_pair|``,
which can leave the PMOS tail less than its ``Vdsat`` of headroom against the
rail — the tail drops into triode and sources far less than the assumed current,
collapsing gm1 and GBW (issue #76, cause A).

:func:`check_dc_operating_point` runs four passes and returns
``(sizing, warnings, bias_feasible)`` without mutating its input:

1. **Headroom repair** — when the tail's Vdsat does not fit, try to lower it by
   raising the tail current-mirror group's gm/Id (which keeps the mirror
   consistent — the same gm/Id implies the same Vgs and a width that still
   tracks the current ratio).  When that alone cannot fit, also move the input
   pair toward weak inversion (raise its gm/Id → smaller ``|Vgs|`` → more tail
   headroom); the pair's gm requirement is a minimum, so the stronger pair is
   spec-safe.  If even the table's weak-inversion limit does not fit, emit an
   honest warning (the SPICE DC bias-soundness check then grounds the final
   feasibility verdict).
2. **CMFB headroom repair** — the same repair for the CMFB amplifier's tail,
   whose pair sits at the output common mode (issue #208).
3. **Resistor tail** — a tail resistor has no device to repair: it only needs
   room to drop between the pair's source and its rail.  With the source at
   or past the rail no resistance carries the tail current.
4. **Cascode-aware budget** — a *stacked* tail (cascode current source) needs
   the **sum** of the series devices' Vdsat, which a single-device check misses
   (e.g. circuit_0110).

The ``bias_feasible`` verdict lets callers flag/de-rate the reported metrics
when the tail can't actually bias.
"""
from __future__ import annotations

from ....devices.gmid_model import GmIdModel
from ...physics.structure.recognition import has_cascode, tail_drain_net
from ....network.stacks import stack_from
from ...models import SizingSpec
from ....models import TechParams, TransistorSizing

__all__ = ["check_dc_operating_point", "tail_headroom"]


def _tail_gm_id_for_headroom(
    model: GmIdModel, dtype: str, l_um: float, headroom_v: float
) -> float | None:
    """Smallest gm/Id whose Vdsat fits ``headroom_v`` (highest rout that fits).

    Returns ``None`` when even the table's weak-inversion ceiling does not fit.

    :param model: the gm/Id device model.
    :param dtype: the tail device's type, ``"nmos"`` or ``"pmos"``.
    :param l_um: the tail device's channel length in µm.
    :param headroom_v: the room in V between the pair's source and the
        tail's rail.
    :returns: the gm/Id in 1/V, or ``None`` when no table point fits.
    """
    margin = 0.9 * headroom_v  # keep a little slack below the rail
    return model.lut.min_gm_id_for_vdsat(dtype, l_um, margin)


def tail_headroom(pair_type: str, vgs_pair: float, vcm: float,
                  spec: SizingSpec) -> float:
    """Room in V between a differential pair's source and the rail its tail
    hangs from.

    The pair's gates sit at ``vcm`` and its source one ``|Vgs|`` away: above
    the gates for a PMOS pair, whose tail goes to ``Vdd``, and below them for
    an NMOS pair, whose tail goes to ``Vss``.

    :param pair_type: the pair's device type, ``"nmos"`` or ``"pmos"``.
    :param vgs_pair: the pair's ``|Vgs|`` in V.
    :param vcm: the level of the pair's gates in V.
    :param spec: the spec, read for the supply rails.
    :returns: the headroom in V; negative when the source would sit past the
        rail.
    """
    if pair_type == "pmos":
        return spec.vdd - (vcm + vgs_pair)
    return (vcm - vgs_pair) - spec.vss


def _tail_stack_to_rail(tail_devs, net_tail: str) -> list:
    """Series-stacked tail devices from ``net_tail`` up to the supply rail.
    Where two tail devices drain onto one net, the later one is followed.

    :param tail_devs: the ``tail_current`` slot's MOSFETs.
    :param net_tail: the net the tail's drain sits on.
    :returns: the stack's devices, the one draining onto ``net_tail`` first.
    """
    return list(stack_from(net_tail, {d.terminals.get("d"): d for d in tail_devs}))


def _apply_headroom(
    model,
    slot_transistors: dict[str, list],
    all_transistors: dict[str, tuple],
    sizing: dict[str, TransistorSizing],
    spec: SizingSpec,
    tech: TechParams,
) -> tuple[dict[str, TransistorSizing], list[str], bool]:
    """Check/repair tail saturation headroom; return ``(sizing, warnings,
    fits)``, ``fits`` being ``False`` when the tail is left short of room.

    Part of the gm/Id pipeline, so ``model`` is always a
    :class:`~.gmid_model.GmIdModel`.  Never mutates the input ``sizing`` — a
    repaired tail mirror group (and, when needed, a weaker-inversion input pair)
    comes back in a new mapping (kept even when the snapped repair leaves a
    small residual, so the tail sits as close to fitting as the table allows).

    :param model: the gm/Id device model.
    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param all_transistors: ref -> ``(Device, slot)``.
    :param sizing: ref -> the device's sizing.
    :param spec: the performance spec.
    :param tech: the technology.
    :returns: ``(sizing, warnings, fits)``.
    """
    ip = slot_transistors.get("input_pair", [])
    tc = slot_transistors.get("tail_current", [])
    if not (ip and tc):
        return sizing, [], True
    return _repair_tail_headroom(model, ip, tc[0], all_transistors, sizing,
                                 spec, tech, spec.vcm, "tail current source")


def _check_resistor_tail(
    slot_transistors: dict[str, list],
    slot_resistors: dict[str, list],
    sizing: dict[str, TransistorSizing],
    spec: SizingSpec,
) -> tuple[list[str], bool]:
    """Check that a resistor tail has room to carry the tail current.

    A tail resistor drops the whole room between the pair's source and the
    rail it hangs from (:func:`tail_headroom`).  With the source at or past
    the rail there is no voltage left for it to drop: no resistance sets the
    tail current, and the pair does not bias.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param slot_resistors: FBR slot name -> resistors in that slot.
    :param sizing: ref -> the device's sizing.
    :param spec: the performance spec.
    :returns: ``(warnings, fits)``; ``fits`` is ``True`` when the tail is not
        a resistor, or has room.
    """
    ip = slot_transistors.get("input_pair", [])
    s_ip = sizing.get(ip[0].ref) if ip else None
    if not (slot_resistors.get("tail_current") and s_ip):
        return [], True
    vgs_pair = abs(s_ip.vgs_v)
    headroom = tail_headroom(ip[0].type, vgs_pair, spec.vcm, spec)
    if headroom > 0:
        return [], True
    return [
        f"resistor tail cannot bias: the input pair's |Vgs| of {vgs_pair:.2f} V "
        f"puts its source {-headroom * 1e3:.0f} mV past the rail at "
        f"Vcm={spec.vcm:.2f} V, so no resistor carries the tail current — "
        f"raise the supply, move the input common-mode, or use the opposite "
        f"input polarity."
    ], False


def _cmfb_pair_and_tail(cmfb_devs: list) -> tuple[list, object | None]:
    """The CMFB amp's differential pair(s) and a tail device (issue #208).

    Tail: gate on a bias rail (``net_bias*``).  Pair: every device whose
    source is a tail's drain (both pairs of a DDA).

    :param cmfb_devs: the ``cmfb`` slot's MOSFETs.
    :returns: ``(pair, tail)``: the pair devices, and the first tail device
        or ``None`` without one.
    """
    tails = [d for d in cmfb_devs if d.terminals.get("g", "").startswith("net_bias")]
    tail_drains = {t.terminals.get("d") for t in tails}
    pair = [d for d in cmfb_devs if d.terminals.get("s") in tail_drains]
    return pair, (tails[0] if tails else None)


def _apply_cmfb_headroom(model, slot_transistors, all_transistors, sizing,
                         spec, tech):
    """Tail headroom repair for the CMFB amp (issue #208).

    Its pair's gates sit at the output CM (``vcm_ref`` and the sensed outputs,
    both mid-supply), so its tail faces exactly the input tail's problem at
    low supplies — and since the low-gain CMFB mirrors its branch current
    into the load, a tail starved in triode starves the whole first stage
    (ptm45 at 1 V: 17 mV across a 160 mV-Vdsat tail, 1.6 of 10 µA).

    :param model: the gm/Id device model.
    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param all_transistors: ref -> ``(Device, slot)``.
    :param sizing: ref -> the device's sizing.
    :param spec: the performance spec.
    :param tech: the technology.
    :returns: ``(sizing, warnings, fits)``; ``fits`` is ``True`` when there
        is no CMFB amp to check, or its tail has room.
    """
    devs = [d for d in slot_transistors.get("cmfb", []) if d.type in ("nmos", "pmos")]
    pair, tail = _cmfb_pair_and_tail(devs)
    if not (pair and tail):
        return sizing, [], True
    return _repair_tail_headroom(model, pair, tail, all_transistors, sizing,
                                 spec, tech, (spec.vdd + spec.vss) / 2.0,
                                 "CMFB tail current source")


def _repair_tail_headroom(model, ip, tc_dev, all_transistors, sizing, spec,
                          tech, vcm, label):
    """Fit a tail under a differential pair whose gates sit at ``vcm``.

    Shared by the input stage and the CMFB amp: re-size the tail's mirror
    group toward weaker inversion (smaller Vdsat), and when that alone cannot
    fit, move the pair toward weak inversion too (smaller ``|Vgs|`` → more
    tail headroom).  ``label`` names the tail in the warning.

    :param model: the gm/Id device model.
    :param ip: the differential pair's devices.
    :param tc_dev: the tail device under the pair.
    :param all_transistors: ref -> ``(Device, slot)``; the tail's mirror
        group is found in it.
    :param sizing: ref -> the device's sizing; not mutated.
    :param spec: the performance spec, read for the supply rails.
    :param tech: the technology, for its width grid.
    :param vcm: the level of the pair's gates in V.
    :param label: the tail's name in the warning.
    :returns: ``(sizing, warnings, fits)``.  ``fits`` is ``False`` when no
        repair gives the tail its Vdsat of room; the closest attempt and a
        warning come back with it.
    """
    ip_dev = ip[0]
    s_ip, s_tc = sizing.get(ip_dev.ref), sizing.get(tc_dev.ref)
    if not (s_ip and s_tc):
        return sizing, [], True

    vgs_pair = abs(s_ip.vgs_v)
    headroom = tail_headroom(ip_dev.type, vgs_pair, vcm, spec)

    vdsat_tail = s_tc.vds_sat_v
    if headroom >= vdsat_tail:
        return sizing, [], True  # tail already fits

    def _warn() -> list[str]:
        """The warning for a tail left short of saturation headroom.

        :returns: one warning, with the room available and the tail's Vdsat
            as first sized, both in mV.
        """
        return [
            f"{label} has insufficient saturation headroom "
            f"({headroom * 1e3:.0f} mV available vs {vdsat_tail * 1e3:.0f} mV Vdsat "
            f"at Vcm={vcm:.2f} V) — the pair's bias current will fall short; "
            f"raise the supply, lower the input common-mode, or use the opposite "
            f"input polarity."
        ]

    def _resize_group(base: dict[str, TransistorSizing], devs, gm_id: float,
                      ) -> dict[str, TransistorSizing]:
        """Re-size *devs* at ``gm_id`` preserving each device's current.  The
        width is not capped at the widest single device: a mirror group's
        widths must keep their current ratio.

        :param base: ref -> the device's sizing; not mutated.
        :param devs: the devices to re-size.
        :param gm_id: the gm/Id to re-size them at, in 1/V.
        :returns: a copy of ``base`` with each of ``devs`` the model could
            re-size replaced.
        """
        out = dict(base)
        for dev in devs:
            s = base.get(dev.ref)
            resized = (model.resize(dev.type, s, gm_id, tech.width.snap_total)
                       if s else None)
            if resized is not None:
                out[dev.ref] = resized
        return out

    # The tail current-mirror group: devices sharing the tail's gate net.
    # Re-sizing it at one gm/Id preserves the mirror ratios (W ∝ I).
    tail_gate = tc_dev.terminals.get("g")
    tail_group = [dev for dev, _slot in all_transistors.values()
                  if dev.type == tc_dev.type and dev.terminals.get("g") == tail_gate]

    # Candidate input-pair operating points: as-sized first, then progressively
    # weaker inversion — a gm requirement is a *minimum*, so raising the pair's
    # gm/Id (smaller |Vgs| → more tail headroom) is spec-safe.  Take the first
    # candidate whose headroom the tail can be re-sized to fit.
    pair_devs = [d for d in ip if d.type == ip_dev.type]
    cands: list[tuple[float | None, float]] = [(None, headroom)]
    for gm_id_pair in (float(g) for g in model.lut.gm_id_axis):
        # Scored at one device's width (capped); _resize_group then re-sizes
        # the pair with the cap off.
        trial = model.resize(ip_dev.type, s_ip, gm_id_pair, tech.width.snap)
        if trial is None:
            continue
        h = tail_headroom(ip_dev.type, abs(trial.vgs_v), vcm, spec)
        if h > headroom + 1e-9:
            cands.append((gm_id_pair, h))

    best: dict[str, TransistorSizing] | None = None
    for gm_id_pair, h in cands:
        if h <= 0:
            continue
        gm_id_tail = _tail_gm_id_for_headroom(model, tc_dev.type, s_tc.l_um, h)
        if gm_id_tail is None:
            continue
        repaired = sizing if gm_id_pair is None \
            else _resize_group(sizing, pair_devs, gm_id_pair)
        repaired = _resize_group(repaired, tail_group, gm_id_tail)
        # Verify the repair actually fit (snapping can leave a small residual).
        if repaired[tc_dev.ref].vds_sat_v <= h:
            return repaired, [], True
        best = best or repaired  # keep the closest-fitting attempt

    return (best if best is not None else sizing), _warn(), False


def check_dc_operating_point(
    model: GmIdModel,
    slot_transistors: dict[str, list],
    slot_resistors: dict[str, list],
    all_transistors: dict[str, tuple],
    sizing: dict[str, TransistorSizing],
    spec: SizingSpec,
    tech: TechParams,
) -> tuple[dict[str, TransistorSizing], list[str], bool]:
    """Return ``(sizing, warnings, bias_feasible)``.

    The returned ``sizing`` reflects any tail headroom repair; the input mapping
    is never mutated.

    :param model: the gm/Id device model.
    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param slot_resistors: FBR slot name -> resistors in that slot; the input
        pair's degeneration resistors move the tail's drain.
    :param all_transistors: ref -> ``(Device, slot)``.
    :param sizing: ref -> the device's sizing.
    :param spec: the performance spec.
    :param tech: the technology.
    :returns: ``(sizing, warnings, bias_feasible)``.
    """
    sizing, warnings, tail_fits = _apply_headroom(
        model, slot_transistors, all_transistors, sizing, spec, tech)
    sizing, cmfb_warnings, cmfb_tail_fits = _apply_cmfb_headroom(
        model, slot_transistors, all_transistors, sizing, spec, tech)
    warnings += cmfb_warnings
    resistor_tail_warnings, resistor_tail_fits = _check_resistor_tail(
        slot_transistors, slot_resistors, sizing, spec)
    warnings += resistor_tail_warnings
    bias_feasible = tail_fits and cmfb_tail_fits and resistor_tail_fits

    # Cascode-aware budget: a stacked tail needs the *sum* of its devices' Vdsat.
    # The walk starts at the tail's drain, which a source-degenerated pair
    # puts one resistor beyond the devices' sources.
    ip_devs = slot_transistors.get("input_pair", [])
    tail_devs = slot_transistors.get("tail_current", [])
    if ip_devs and has_cascode(tail_devs):
        ip_dev = ip_devs[0]
        net_tail = tail_drain_net(ip_dev.terminals.get("s"),
                                  slot_resistors.get("input_pair", []))
        s_ip = sizing.get(ip_dev.ref)
        if net_tail and s_ip:
            vcm = spec.vcm
            vgs_pair = abs(s_ip.vgs_v)
            headroom = tail_headroom(ip_dev.type, vgs_pair, vcm, spec)
            chain = _tail_stack_to_rail(tail_devs, net_tail)
            stacked_vdsat = sum(sizing[d.ref].vds_sat_v
                                for d in chain if d.ref in sizing)
            if stacked_vdsat > headroom:
                warnings.append(
                    f"cascode tail current source cannot bias: needs "
                    f"{stacked_vdsat * 1e3:.0f} mV of stacked Vdsat but only "
                    f"{headroom * 1e3:.0f} mV is available at Vcm={vcm:.2f} V — the "
                    f"input-pair current will collapse (use a non-cascode tail, "
                    f"lower the input common-mode, or raise the supply).")
                bias_feasible = False
    return sizing, warnings, bias_feasible
