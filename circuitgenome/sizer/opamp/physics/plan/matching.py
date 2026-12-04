"""Which devices a sizer must size alike, before any width exists.

Both sizers keep two kinds of device in step, and differ only in how: the
gm/Id sizer copies widths, the square-law sizer adds CP-SAT constraints.

* **Matched devices** (:func:`matched_groups`) are built identical: the two
  sides of a differential pair, its load and its tail, and the two halves of
  a fully-differential gain stage.  A mismatch between them shows up as
  offset and lost common-mode rejection.
* **Current-mirror outputs** (:func:`mirror_ratios`) copy a reference
  device's current; at equal length the current ratio is the width ratio,
  so an output's width follows its reference's.
"""
from __future__ import annotations

from circuitgenome.synthesizer.models import Device

from ..structure.recognition import mirror_groups

#: Slots whose same-type devices at one planned current are a matched set.
MATCHED_SLOTS = ("input_pair", "load", "tail_current")

#: The ``_p``/``_n`` halves of a fully-differential gain stage, matched
#: device type by device type.  The follower buffer slots
#: (``output_stage_p``/``_n``) are left out: their halves already come out
#: identical from identical per-device intent, and a follower and its bias
#: source share a type, so matching by type would fuse them (issue #175).
FD_STAGE_PAIRS = (("second_stage_p", "second_stage_n"),
                  ("third_stage_p", "third_stage_n"))


def matched_groups(slot_transistors: dict[str, list[Device]],
                   ids_map: dict[str, float]) -> list[list[Device]]:
    """Every set of devices that must be sized identically.

    Within each slot of :data:`MATCHED_SLOTS`, the devices of one type at one
    planned current form a set: a folded-cascode load's folding devices (pair
    current plus cascode current) and its cascodes are two sets, not one.
    Across a fully-differential stage's halves (:data:`FD_STAGE_PAIRS`), the
    devices of one type form a set when both halves have one; a synthesized
    circuit always uses the same variant on both halves.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param ids_map: ref -> planned drain current in A.
    :returns: the sets, each with the device the others copy first; within
        slots first, in slot order, then across halves, NMOS before PMOS.
    """
    groups: list[list[Device]] = []
    for slot, devices in slot_transistors.items():
        if slot not in MATCHED_SLOTS:
            continue
        by_type_and_current: dict[tuple, list[Device]] = {}
        for d in devices:
            if d.type in ("nmos", "pmos"):
                by_type_and_current.setdefault((d.type, ids_map.get(d.ref)), []).append(d)
        groups += by_type_and_current.values()
    for p_slot, n_slot in FD_STAGE_PAIRS:
        p_devs = slot_transistors.get(p_slot, [])
        n_devs = slot_transistors.get(n_slot, [])
        for dtype in ("nmos", "pmos"):
            p_group = [d for d in p_devs if d.type == dtype]
            n_group = [d for d in n_devs if d.type == dtype]
            if p_group and n_group:
                groups.append(p_group + n_group)
    return groups


def mirror_ratios(mosfets: list[Device],
                  ids_map: dict[str, float]) -> list[tuple[Device, Device, float]]:
    """Every current-mirror output, with the current it carries relative to
    its reference (:func:`~.recognition.mirror_groups`).

    :param mosfets: every MOSFET of the circuit.
    :param ids_map: ref -> planned drain current in A.
    :returns: ``(reference, output, I_out / I_ref)`` per output; a mirror
        whose reference, or an output that, has no planned current is left
        out.
    """
    ratios = []
    for reference, outputs in mirror_groups(mosfets):
        i_ref = ids_map.get(reference.ref, 0.0)
        if i_ref <= 0:
            continue
        for output in outputs:
            i_out = ids_map.get(output.ref, 0.0)
            if i_out > 0:
                ratios.append((reference, output, i_out / i_ref))
    return ratios
