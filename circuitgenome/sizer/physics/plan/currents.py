"""Quiescent current of every transistor, planned before any width exists.

The bias current ``spec.ibias`` and Kirchhoff's current law fix most of them:
each side of the input pair carries half the tail current, a later stage its
ratio of the bias current.  Two blocks need the wiring too -- a folded or
telescopic cascode load, and the CMFB amplifier -- and get their own plan.
:func:`assign_ids` puts them together.
"""
from __future__ import annotations

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec
from ..structure.conventions import (
    FULL_BIAS_SLOTS,
    HALF_BIAS_SLOTS,
    RAILS,
    SECOND_STAGE_SLOTS,
    THIRD_STAGE_SLOTS,
)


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
