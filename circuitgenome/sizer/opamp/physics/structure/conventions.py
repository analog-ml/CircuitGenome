"""
This file holds every naming assumption the sizer makes:
    - which slot names exist
    - which bias-current **group** each belongs to
    - and which net names are bias nets.

It also answers the structural questions those names settle -- how many gain
stages, whether the outputs are fully differential, which device drives the
first stage's output, which net a gain stage's signal leaves on -- so each is
decided in one place.  Questions that need
the wiring rather than the names are in :mod:`.recognition`.  The rail net
names, which any circuit type shares, are in
:mod:`~circuitgenome.sizer.network.rails`.

**Design knowledge the file encodes.**

- KCL: the two sides of a differential pair each carry half the tail current, so the pair and its load form a "half bias" group.  A tail current source is a "full bias" group.
- Stages and fully differential halves (_p / _n slot suffixes).
- Source follower: gain ≈ 1, so it is not a gain stage.
- Bias generator nets: a transistor gated by one of them is a current source, not a signal device.

Shared by the square-law analytical sizer and the gm/Id pipeline.
"""
from __future__ import annotations

from collections.abc import Collection

from circuitgenome.synthesizer.models import Device

from ....models import TransistorSizing
from ....network.rails import RAILS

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

# Bias nets
# -----------
# External supply / bias net names — gate connected to these → current-source load.
BIAS_NETS = frozenset({"vdd!", "vss!", "gnd!", "ibias"})


def is_signal_device(device: Device) -> bool:
    """
    True if ``device``'s gate is driven by a signal net (the previous stage's output), not a bias net.

    :param device: the MOSFET to classify.
    :returns: ``True`` when its gate is on a net that is neither a supply
        or bias net (:data:`BIAS_NETS`), nor a ``net_bias*`` rail, nor a
        ``*_pref`` or ``*_ncasc`` reference gate; ``False`` without a gate.
    """
    # ``*_pref`` and ``*_ncasc`` are the constructed bias generator's internal
    # reference gates (``pref``/``ncasc`` in ``synthesizer/config/bias_legs.yaml``)

    gate = device.terminals.get("g", "")
    return (bool(gate) and gate not in BIAS_NETS
            and not gate.startswith("net_bias") and not gate.endswith("_pref")
            and not gate.endswith("_ncasc"))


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


def stage_cascode(signal: Device, stage_devs: list[Device]) -> Device | None:
    """The cascode stacked on a gain stage's signal device.

    A cascoded common-source stage (issue #544) puts a device of the signal
    device's own type between it and the stage's output: its source on the
    signal device's drain, its gate on a bias rail.

    :param signal: the stage's signal device.
    :param stage_devs: the devices of the stage's slot.
    :returns: the cascode, or ``None`` when the signal device drives the
        stage's output itself.
    """
    drain = signal.terminals.get("d")
    return next((d for d in stage_devs
                 if d is not signal and d.type == signal.type
                 and d.terminals.get("s") == drain and drain not in RAILS), None)


def stage_output_net(signal: Device, stage_devs: list[Device]) -> str | None:
    """The net a gain stage's signal current leaves on.

    :param signal: the stage's signal device.
    :param stage_devs: the devices of the stage's slot.
    :returns: the drain of the cascode on the signal device
        (:func:`stage_cascode`), or the signal device's own drain without
        one.  On a non-inverting stage that is its mirror's diode node: its
        signal device has no cascode.
    """
    return (stage_cascode(signal, stage_devs) or signal).terminals.get("d")


# Structure read from the deduplicated device map
# -----------
# ``all_transistors`` is ref -> (device, owning slot), each device once.
def sized_signal_device(
    all_transistors: dict[str, tuple[Device, str]],
    sizing: dict[str, TransistorSizing],
    slots: Collection[str],
) -> tuple[Device, TransistorSizing] | None:
    """The first signal device of ``slots`` that has a sizing.

    :param all_transistors: ref -> ``(device, slot)``, each device once.
    :param sizing: ref -> the device's sizing.
    :param slots: the slot names to look in, e.g. ``SECOND_STAGE_SLOTS``
        or ``{"input_pair"}``.
    :returns: ``(device, its sizing)``, or ``None`` when no signal device of
        those slots is sized.
    """
    return next(((device, sizing[ref]) for ref, (device, slot) in all_transistors.items()
                 if slot in slots and is_signal_device(device) and ref in sizing),
                None)


def third_stage_input_refs(all_transistors: dict[str, tuple[Device, str]]) -> list[str]:
    """Refs of the third-stage devices gated by a second-stage output.

    A non-inverting third stage has more than one signal device: its input
    device and the mirror that turns the signal around.  Reversed nested
    Miller caps ``gm3`` on the input device only, so the mirror keeps its
    sizing, and with it the output device's low Vdsat.

    :param all_transistors: ref -> ``(device, slot)``, each device once.
    :returns: the refs, in ``all_transistors`` order.
    """
    second_stages: dict[str, list[Device]] = {}
    for device, slot in all_transistors.values():
        if slot in SECOND_STAGE_SLOTS:
            second_stages.setdefault(slot, []).append(device)
    second_stage_outputs = {
        stage_output_net(device, devs) for devs in second_stages.values()
        for device in devs if is_signal_device(device)}
    return [ref for ref, (device, slot) in all_transistors.items()
            if slot in THIRD_STAGE_SLOTS
            and device.terminals.get("g") in second_stage_outputs]
