"""Phase 1 — Analyze: the gm/Id pipeline's structural view.

Extends the shared :class:`~circuitgenome.sizer.physics.structure.circuit_view.CircuitView`
with the two things only this pipeline needs: the typed block decomposition and
the cascode device refs.  All of it is read-only from here on.

The decomposition groups the FBR slot devices into typed blocks (input pair,
first-stage load, gain stages, tail, bias, compensation) and classifies the
*kind* of each load (current-mirror, cascode, resistor, plain current-source;
:class:`~circuitgenome.sizer.physics.structure.recognition.LoadKind`).
The cascode detection feeds the DC headroom budget (:mod:`~.size.headroom`) and the
per-device design intent (:mod:`.intent`), and the shared
:func:`~circuitgenome.sizer.physics.extract.rout.node_rout` gives the evaluation phase its
cascode-aware output resistance.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from circuitgenome.recognizer.models import FunctionalBlockRecognitionResult
from circuitgenome.synthesizer.models import Device, TopologyTemplate

from ..physics import CircuitView, analyze_circuit as _analyze_structure
from ..physics.structure.conventions import (
    is_fully_differential,
    is_signal_device,
    next_stage_signal_device,
)
from ..physics.structure.recognition import (
    LoadKind,
    cascode_device_refs,
    classify_load,
    has_cascode,
)


@dataclass
class Block:
    """A functional group of devices from one or more FBR slots."""
    name: str                        # "input_pair", "load", "second_stage", ...
    mosfets: list[Device] = field(default_factory=list)
    resistors: list[Device] = field(default_factory=list)
    load_kind: LoadKind = LoadKind.NONE

    @property
    def signal_device(self) -> Device | None:
        """The gm-contributing device (gate on a signal net), if any."""
        return next((d for d in self.mosfets if is_signal_device(d)), None)

    @property
    def is_cascode(self) -> bool:
        """True for a series-stacked block.

        Only the ``load`` slot is run through :func:`~.recognition.classify_load`,
        so for every other slot (the tail especially) this relies on the
        structural :func:`~.recognition.has_cascode` fallback rather than
        ``load_kind``.
        """
        return self.load_kind == LoadKind.CASCODE or has_cascode(self.mosfets)


@dataclass
class OpAmpBlocks:
    """The block decomposition of a recognised op-amp.

    Both fields default, so a bare ``OpAmpBlocks()`` is the empty
    decomposition -- which is what :class:`GmIdCircuitView` falls back to when
    it is built without one.
    """
    blocks: dict[str, Block] = field(default_factory=dict)
    is_fully_differential: bool = False

    @property
    def input_pair(self) -> Block | None:
        return self.blocks.get("input_pair")

    @property
    def load(self) -> Block | None:
        return self.blocks.get("load")

    @property
    def tail(self) -> Block | None:
        return self.blocks.get("tail_current")

    def has_cascode_load(self) -> bool:
        ld = self.load
        return bool(ld and ld.load_kind == LoadKind.CASCODE)

    def next_stage_signal_device(self) -> Device | None:
        """The next stage's signal device, whose gate is the first-stage output.

        :returns: the device (:func:`~.conventions.next_stage_signal_device`),
            or ``None`` for a one-stage opamp.
        """
        return next_stage_signal_device(
            {name: b.mosfets for name, b in self.blocks.items() if b.mosfets})

    def first_stage_out_net(self) -> str | None:
        """First-stage output node = the next stage's signal-device gate.

        ``None`` for a one-stage opamp (no downstream stage to read it from).
        """
        sig = self.next_stage_signal_device()
        return sig.terminals.get("g") if sig is not None else None


def build_blocks(slot_transistors: dict[str, list[Device]],
                 slot_resistors: dict[str, list[Device]]) -> OpAmpBlocks:
    """Build the :class:`OpAmpBlocks` view from the FBR slot device lists."""
    blocks: dict[str, Block] = {}
    for slot, mosfets in slot_transistors.items():
        rs = slot_resistors.get(slot, [])
        kind = classify_load(mosfets, rs) if slot in ("load",) else LoadKind.NONE
        blocks[slot] = Block(name=slot, mosfets=list(mosfets), resistors=list(rs),
                             load_kind=kind)
    # Resistor-only slots (e.g. a resistor load with no mosfets) still need a block.
    for slot, rs in slot_resistors.items():
        if slot not in blocks:
            blocks[slot] = Block(name=slot, resistors=list(rs),
                                 load_kind=classify_load([], rs) if slot == "load"
                                 else LoadKind.NONE)
    return OpAmpBlocks(blocks=blocks,
                       is_fully_differential=is_fully_differential(slot_transistors))


@dataclass
class GmIdCircuitView(CircuitView):
    """A :class:`CircuitView` plus the gm/Id pipeline's block decomposition.

    :param blocks: the typed :class:`OpAmpBlocks` decomposition.
    :param cascode_refs: refs of stacked (cascode) current-source devices.
    """
    blocks: OpAmpBlocks = field(default_factory=OpAmpBlocks)
    cascode_refs: set[str] = field(default_factory=set)


def analyze_circuit(
    fbr_result: FunctionalBlockRecognitionResult, topology: TopologyTemplate
) -> GmIdCircuitView:
    """Build the :class:`GmIdCircuitView` from the FBR assignments."""
    view = _analyze_structure(fbr_result, topology)
    return GmIdCircuitView(
        slot_transistors=view.slot_transistors,
        slot_resistors=view.slot_resistors,
        slot_capacitors=view.slot_capacitors,
        all_transistors=view.all_transistors,
        warnings=view.warnings,
        adopted=view.adopted,
        compensation_scheme=view.compensation_scheme,
        blocks=build_blocks(view.slot_transistors, view.slot_resistors),
        cascode_refs=cascode_device_refs(view.slot_transistors),
    )
