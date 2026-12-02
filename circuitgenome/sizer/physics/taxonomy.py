"""
This file holds every naming assumption the sizer makes:
    - which slot names exist
    - which bias-current **group** each belongs to
    - and which net names are rails or bias nets.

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
# All second-stage slot names (SE: "second_stage"; FD: "second_stage_p"/"second_stage_n").
SECOND_STAGE_SLOTS = frozenset({"second_stage", "second_stage_p", "second_stage_n"})
# All third-stage slot names (SE: "third_stage"; FD: "third_stage_p"/"third_stage_n").
THIRD_STAGE_SLOTS = frozenset({"third_stage", "third_stage_p", "third_stage_n"})
STAGE_SLOTS = SECOND_STAGE_SLOTS | THIRD_STAGE_SLOTS


# Source follower stage is not a gain stage, so it is not included in STAGE_SLOTS.
OUTPUT_STAGE_SLOTS = frozenset({"output_stage", "output_stage_p", "output_stage_n"})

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


def is_fully_differential(slot_transistors: dict[str, list[Device]]) -> bool:
    """Whether the circuit has per-output (``_p``/``_n``) second stages.

    :param slot_transistors: slot name -> the slot's transistors.
    :returns: ``True`` for a fully-differential amplifier.
    """
    return any(s in slot_transistors for s in ("second_stage_p", "second_stage_n"))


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


def first_stage_gain_factor(slot_transistors: dict[str, list[Device]]) -> float:
    """First-stage transconductance/gain factor ``k_fs``.

    A differential pair tapped **single-ended** only delivers ``gm1·Rout1/2``
    (and a Miller loop transconductance of ``gm1/2``) unless an active
    **current-mirror** load combines both branches to recover the full
    ``gm1·Rout1``.  Applied to the first-stage gain and to ``gm1``'s role in
    GBW/PM (not to the raw-device ``gm1`` used for CMRR).

    :param slot_transistors: slot name -> the slot's transistors.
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
