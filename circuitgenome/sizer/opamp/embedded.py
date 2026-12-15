"""An op-amp inside another circuit: rebuilt, recognised and sized as the
op-amp it is.

A template of another circuit type can contain an op-amp template (the
loader's ``embeds`` entry, e.g. an LDO's error amplifier): the op-amp's slots
and wiring are part of it, on its own nets.  The op-amp inside is therefore
that op-amp, built from the host circuit's own variants
(:func:`equivalent_opamp`).  :func:`recognize_embedded_opamp` runs it through
the recognizer, once per host circuit, and :func:`size_embedded_opamp` sizes
it with the op-amp sizer.  Its devices carry the same names in both netlists,
so the sizes carry over to the host circuit by name.
"""
from __future__ import annotations

from dataclasses import dataclass

from circuitgenome.recognizer import assign_slots, parse, recognize
from circuitgenome.recognizer.models import (
    FunctionalBlockRecognitionResult,
    ParsedNetlist,
    SubcircuitRecognitionResult,
)
from circuitgenome.synthesizer import to_flat_spice
from circuitgenome.synthesizer.loader import load_builtin_template
from circuitgenome.synthesizer.models import SynthesizedCircuit, TopologyTemplate
from circuitgenome.synthesizer.synthesizer import build_circuit

from ..models import SizingResult, TechParams
from .gmid.intent import GmIdIntent
from .models import SizingSpec
from .sizer import size_circuit


@dataclass(frozen=True)
class EmbeddedOpamp:
    """The op-amp inside another circuit, in the form the op-amp sizer takes.

    :param topology: the op-amp template the host's template embeds.
    :param circuit: the equivalent op-amp circuit.
    :param parsed: its parsed netlist.
    :param sr: its subcircuit recognition result.
    :param fbr: its functional block recognition result.
    """
    topology: TopologyTemplate
    circuit: SynthesizedCircuit
    parsed: ParsedNetlist
    sr: SubcircuitRecognitionResult
    fbr: FunctionalBlockRecognitionResult


def equivalent_opamp(circuit: SynthesizedCircuit) -> tuple[TopologyTemplate, SynthesizedCircuit]:
    """The op-amp a circuit's template embeds, built from the circuit's variants.

    :param circuit: a circuit of a template that embeds an op-amp, e.g. an LDO.
    :returns: ``(op-amp template, op-amp circuit)``.
    :raises ValueError: when the circuit's template embeds no op-amp, or the
        op-amp's filters reject its variants.
    """
    host = load_builtin_template(circuit.topology)
    opamp = host.embeds if host else None
    if opamp is None:
        raise ValueError(f"'{circuit.topology}' embeds no op-amp template.")
    built = build_circuit(opamp, {s.name: circuit.variant_map[s.name] for s in opamp.slots})
    if built is None:
        raise ValueError(f"'{opamp.name}' rejects the op-amp inside {circuit.name}.")
    return opamp, built


def recognize_embedded_opamp(circuit: SynthesizedCircuit) -> EmbeddedOpamp:
    """Build the op-amp inside a circuit and run it through the recognizer.

    It depends on the circuit alone, so one result serves every sizing of
    that circuit.

    :param circuit: a circuit of a template that embeds an op-amp.
    :returns: the op-amp, ready for :func:`size_embedded_opamp`.
    :raises ValueError: when the circuit's template embeds no op-amp, or the
        op-amp's filters reject its variants (:func:`equivalent_opamp`).
    """
    topology, opamp = equivalent_opamp(circuit)
    parsed = parse(to_flat_spice(opamp))
    sr = recognize(parsed)
    return EmbeddedOpamp(topology, opamp, parsed, sr, assign_slots(sr, topology))


def size_embedded_opamp(opamp: EmbeddedOpamp, tech: TechParams, spec: SizingSpec,
                        intent: GmIdIntent | None = None) -> SizingResult:
    """Size the op-amp inside a circuit with the op-amp sizer.

    :param opamp: the recognised op-amp (:func:`recognize_embedded_opamp`).
    :param tech: the technology.
    :param spec: the op-amp spec the host circuit's sizer derived for it.
    :param intent: the op-amp sizer's design intent; ``None`` for the
        technology's own.
    :returns: the op-amp's sizing.
    """
    return size_circuit(opamp.parsed, opamp.sr, opamp.fbr, opamp.topology, tech, spec,
                        intent=intent)
