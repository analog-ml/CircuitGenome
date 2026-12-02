"""
This file holds every naming assumption the sizer makes:
    - which slot names exist
    - which bias-current **group** each belongs to
    - and which net names are rails or bias nets.

It also answers the structural questions those names settle -- how many gain
stages, whether the outputs are fully differential, which device drives the
first stage's output -- so each is decided in one place.

**Design knowledge the file encodes.**

- KCL: the two sides of a differential pair each carry half the tail current, so the pair and its load form a "half bias" group.  A tail current source is a "full bias" group.
- Stages and fully differential halves (_p / _n slot suffixes).
- Source follower: gain ≈ 1, so it is not a gain stage.
- Rails are AC ground: a small wiggle cannot move a fixed supply.
- Bias generator nets: a transistor gated by one of them is a current source, not a signal device.
- Current-mirror load: a device whose gate is closed back onto its own current path, which folds both pair branches into one single-ended output.

Shared by the square-law analytical sizer and the gm/Id pipeline.
"""
from __future__ import annotations

from circuitgenome.synthesizer.models import Device

# KCL
# -----------
# Slots that carry iBias/2 per transistor (both sides of the differential pair).
HALF_BIAS_SLOTS = frozenset({"input_pair", "load"})
# Slots whose transistors each carry the full iBias.
FULL_BIAS_SLOTS = frozenset({"tail_current", "bias_gen"})


# Stages
# -----------
# Each stage's slot names, the single-ended name before the fully-differential
# ``_p``/``_n`` legs.  The legs are sized identically, so where one
# representative is wanted the first present slot stands for the stage.
SECOND_STAGE_ORDER = ("second_stage", "second_stage_p", "second_stage_n")
THIRD_STAGE_ORDER = ("third_stage", "third_stage_p", "third_stage_n")
SECOND_STAGE_SLOTS = frozenset(SECOND_STAGE_ORDER)
THIRD_STAGE_SLOTS = frozenset(THIRD_STAGE_ORDER)
STAGE_SLOTS = SECOND_STAGE_SLOTS | THIRD_STAGE_SLOTS
# A gain stage split into per-output legs makes the circuit fully differential.
FD_STAGE_SLOTS = STAGE_SLOTS - {"second_stage", "third_stage"}


# Source follower stage is not a gain stage, so it is not included in STAGE_SLOTS.
OUTPUT_STAGE_ORDER = ("output_stage", "output_stage_p", "output_stage_n")
OUTPUT_STAGE_SLOTS = frozenset(OUTPUT_STAGE_ORDER)

# Rails and AC grounds
# -----------
# External supply / bias net names — gate connected to these → current-source load.
BIAS_NETS = frozenset({"vdd!", "vss!", "gnd!", "ibias"})
# Supply-rail net names (AC grounds for output-resistance walks).
RAILS = frozenset({"vdd!", "vss!", "gnd!", "0"})


def is_signal_device(device: Device) -> bool:
    """
    True if ``device``'s gate is driven by a signal net (the previous stage's output), not a bias net.
    """
    # ``*_pref`` and ``*_ncasc`` are the constructed bias generator's internal
    # reference gates (``pref``/``ncasc`` in ``synthesizer/config/bias_legs.yaml``)

    gate = device.terminals.get("g", "")
    return (bool(gate) and gate not in BIAS_NETS
            and not gate.startswith("net_bias") and not gate.endswith("_pref")
            and not gate.endswith("_ncasc"))


def mirror_reference(load_devs: list[Device]) -> tuple[Device, str] | None:
    """The reference device of a current-mirror load, and its gate net.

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

    :param load_devs: the devices of the ``load`` slot.
    :returns: ``(reference device, mirror gate net)``, or ``None`` when the
        load is not a current mirror.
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


# Structure read from the slots
# -----------
# Every question below is asked of a slot map, FBR slot name -> the slot's
# MOSFETs; a slot is present when it is a key.
def gain_stage_count(slot_transistors: dict[str, list[Device]]) -> int:
    """How many gain stages the amplifier has, its input stage included.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: ``3`` with a third stage, ``2`` with a second, else ``1``.  A
        follower output stage adds none: its gain is about 1.
    """
    if any(s in slot_transistors for s in THIRD_STAGE_SLOTS):
        return 3
    if any(s in slot_transistors for s in SECOND_STAGE_SLOTS):
        return 2
    return 1


def is_fully_differential(slot_transistors: dict[str, list[Device]]) -> bool:
    """Whether the amplifier has a pair of outputs rather than one.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: ``True`` when a gain stage is split into ``_p``/``_n`` legs.
    """
    return any(s in slot_transistors for s in FD_STAGE_SLOTS)


def first_present_devices(slot_transistors: dict[str, list[Device]],
                          order: tuple[str, ...]) -> list[Device]:
    """The devices of the first slot of ``order`` that is present.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param order: one stage's slot names, e.g. :data:`SECOND_STAGE_ORDER`.
    :returns: that slot's devices -- the single-ended stage, else its ``_p``
        leg standing for both -- or ``[]`` when the stage is absent.
    """
    for name in order:
        if name in slot_transistors:
            return slot_transistors[name]
    return []


def next_stage_signal_device(slot_transistors: dict[str, list[Device]]) -> Device | None:
    """The signal device of the first gain stage after the input stage.

    Its gate is the first stage's output node.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: the second stage's signal device (a third stage's when the
        second has none), or ``None`` on a one-stage amplifier.
    """
    for order in (SECOND_STAGE_ORDER, THIRD_STAGE_ORDER):
        sig = next((d for d in first_present_devices(slot_transistors, order)
                    if is_signal_device(d)), None)
        if sig is not None:
            return sig
    return None


def first_stage_gain_factor(slot_transistors: dict[str, list[Device]]) -> float:
    """First-stage transconductance/gain factor ``k_fs``.

    A differential pair tapped **single-ended** only delivers ``gm1·Rout1/2``
    (and a Miller loop transconductance of ``gm1/2``) unless an active
    **current-mirror** load combines both branches to recover the full
    ``gm1·Rout1``.  Applied to the first-stage gain and to ``gm1``'s role in
    GBW/PM (not to the raw-device ``gm1`` used for CMRR).

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: ``1.0`` for a current-mirror load (see :func:`mirror_reference`,
        which also recognises a diode closed through a cascode) or a
        fully-differential output (both branches feed the next stage);
        ``0.5`` for a single-ended output with a resistor or plain
        current-source (non-mirror) load.
    """
    if is_fully_differential(slot_transistors):
        return 1.0  # both branches drive the next stage
    is_mirror = mirror_reference(slot_transistors.get("load", [])) is not None
    return 1.0 if is_mirror else 0.5
