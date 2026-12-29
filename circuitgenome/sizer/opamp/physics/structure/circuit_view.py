"""The structural view of a recognised circuit, derived once.

Everything a sizer needs to know about a circuit's *structure* — the per-slot
device lists, the deduplicated ``ref -> (device, slot)`` map, and the
topology-mismatch advisories — comes from :func:`analyze_circuit` and is
read-only from there on.  The extraction steps behind it are private: a caller
that wants the structure asks once and gets all of it consistently, rather than
assembling it from four calls in the right order.

The gm/Id pipeline extends this with its own typed block decomposition; see
:class:`~circuitgenome.sizer.opamp.gmid.structure.GmIdCircuitView`.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from circuitgenome.recognizer.models import FunctionalBlockRecognitionResult
from circuitgenome.synthesizer.models import Device, TopologyTemplate

from ..loop.compensation import CompensationRules, rules_for
from .conventions import (
    OUTPUT_STAGE_ORDER, SECOND_STAGE_ORDER, STAGE_SLOTS, THIRD_STAGE_ORDER,
    gain_stage_count, is_signal_device)


@dataclass
class CircuitView:
    """Structural facts about a recognised circuit.

    :param slot_transistors: FBR slot name -> MOSFET devices in that slot.
    :param slot_resistors: FBR slot name -> resistor devices in that slot.
    :param slot_capacitors: FBR slot name -> capacitor devices in that slot.
    :param all_transistors: deduplicated ref -> (Device, owning slot); a device
        appearing in several slots is attributed to the highest-priority one.
    :param warnings: topology-mismatch advisories from the structural check.
    :param adopted: ``(ref, slot)`` for every MOSFET the FBR left unplaced that
        was attributed by its ref suffix.  Reported rather than folded into
        ``warnings`` so a caller controls where the advisory lands: it is a
        recognition gap, not an explanation for anything downstream.
    :param compensation_scheme: the template's three-stage compensation
        (``"nested_miller"`` / ``"reversed_nested_miller"``), ``None`` when
        the template does not declare one, which only a circuit with fewer
        than three gain stages may do.  :attr:`compensation` turns it into
        the scheme's rules, which the sizing steps read instead of the name.
    """
    slot_transistors: dict[str, list[Device]] = field(default_factory=dict)
    slot_resistors: dict[str, list[Device]] = field(default_factory=dict)
    slot_capacitors: dict[str, list[Device]] = field(default_factory=dict)
    all_transistors: dict[str, tuple[Device, str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    adopted: list[tuple[str, str]] = field(default_factory=list)
    compensation_scheme: str | None = None

    @property
    def compensation(self) -> CompensationRules:
        """The rules of the circuit's compensation scheme, from its
        ``compensation_scheme`` and whether it has a third gain stage
        (:func:`~.compensation.rules_for`).  A one-stage circuit gets the
        two-stage Miller rules, which nothing reads without a Miller cap.

        :returns: the scheme's rules.
        :raises ValueError: for a three-stage circuit whose scheme is
            missing or unknown."""
        three_stage = gain_stage_count(self.slot_transistors) == 3
        return rules_for(self.compensation_scheme, 3 if three_stage else 2)

    @property
    def mosfets(self) -> list[Device]:
        """Every MOSFET of the circuit, each once, in ``all_transistors``
        order.

        :returns: the devices, as a new list.
        """
        return [device for device, _slot in self.all_transistors.values()]

    @property
    def resistors(self) -> list[Device]:
        """Every resistor of the circuit, each once: one the FBR placed in
        two slots is listed where it first appears.

        :returns: the devices, as a new list.
        """
        return list({r.ref: r for devices in self.slot_resistors.values()
                     for r in devices}.values())


def _adopt_orphan_mosfets(
    slot_transistors: dict[str, list[Device]],
    fbr_result: FunctionalBlockRecognitionResult,
    topology: TopologyTemplate,
) -> list[tuple[str, str]]:
    """Attribute slot-suffixed MOSFETs the FBR left unassigned to their slot.

    Pattern matching can leave a device out of every slot when its structure
    is ambiguous (two identical parallel diodes on one net) or incomplete (a
    bias leg whose expected partner lives in another slot, e.g. a cascode
    tail's reference diode).  Such a device would silently go **unsized** and
    run at the simulator's default W/L.  Synthesized netlists name every
    device ``{ref}_{slot_name}``, so orphans are attributed -- and therefore
    sized -- by their ref suffix; devices whose ref matches no slot (external
    netlists) are left alone.

    Returns the ``(ref, slot)`` pairs adopted, so the caller can surface them:
    an adoption is a *recognition* gap being patched, not a normal step.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot; each
        adopted device is appended to its slot's list in place.
    :param fbr_result: the functional-block recognition result, read for the
        structures and devices it left unassigned.
    :param topology: the template, read for its slot names.
    :returns: ``(ref, slot)`` for every device adopted.
    """
    adopted: list[tuple[str, str]] = []
    assigned = {d.ref for devs in slot_transistors.values() for d in devs}
    slot_names = sorted((s.name for s in topology.slots), key=len, reverse=True)
    candidates = [d for s in fbr_result.unassigned_structures for d in s.devices]
    candidates += list(fbr_result.unrecognized_devices)
    for dev in candidates:
        if dev.type not in ("nmos", "pmos") or dev.ref in assigned:
            continue
        slot = next((s for s in slot_names if dev.ref.endswith("_" + s)), None)
        if slot is not None:
            assigned.add(dev.ref)
            slot_transistors.setdefault(slot, []).append(dev)
            adopted.append((dev.ref, slot))
    return adopted


def _extract_slot_devices(
    fbr_result: FunctionalBlockRecognitionResult, device_types: tuple[str, ...],
) -> dict[str, list[Device]]:
    """Group the devices of the wanted types by the slot the FBR put them in.

    :param fbr_result: The functional-block recognition result.
    :param device_types: Device types to keep, e.g. ``("nmos", "pmos")``.
    :returns: Slot name -> the slot's devices of those types.  A slot with
        none is left out, so no slot maps to an empty list.
    """
    result: dict[str, list[Device]] = {}
    for slot_name, sa in fbr_result.slot_assignments.items():
        devices = [d for d in sa.structure.devices if d.type in device_types]
        if devices:
            result[slot_name] = devices
    return result


def _check_topology_match(
    slot_transistors: dict[str, list[Device]], topology_name: str
) -> list[str]:
    """Warn when the netlist does not realise the chosen topology.

    Every gain-stage slot of a valid circuit holds exactly one signal
    transistor. A stage slot with **no** signal device (e.g. bias-generator
    leftovers shoehorned into ``second_stage_p`` when a single-ended netlist is
    sized against a fully-differential topology) signals a ``--topology``
    mismatch — which would otherwise silently drop the gain/PM/PSRR metrics.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :param topology_name: the template's name, quoted in the warning.
    :returns: one warning per gain-stage slot without a signal transistor.
    """
    warnings: list[str] = []
    for slot in sorted(STAGE_SLOTS):
        devs = slot_transistors.get(slot)
        if devs and not any(is_signal_device(d) for d in devs):
            warnings.append(
                f"stage slot '{slot}' has no signal transistor — the netlist may "
                f"not match topology '{topology_name}' (check --topology, e.g. "
                f"single-ended vs fully-differential)."
            )
    return warnings


def _deduplicate_devices(
    slot_transistors: dict[str, list[Device]],
) -> dict[str, tuple[Device, str]]:
    """Return {ref: (Device, slot_name)} with each ref appearing once.

    When a transistor appears in multiple slots (e.g. the tail mirror
    reference appears in both ``tail_current`` and ``bias_gen``), the
    *first* slot encountered wins for the purpose of iDS assignment.
    Slots are visited in the order of the ``priority`` list below: the
    first-stage slots, then the later stages, and ``bias_gen`` last.  A slot
    the list does not name comes after all of them.

    :param slot_transistors: FBR slot name -> MOSFETs in that slot.
    :returns: ref -> ``(device, owning slot)``, each device once.
    """
    priority = ["input_pair", "load", "tail_current", *SECOND_STAGE_ORDER,
                *THIRD_STAGE_ORDER, *OUTPUT_STAGE_ORDER, "bias_gen"]
    ordered = sorted(
        slot_transistors.keys(),
        key=lambda s: priority.index(s) if s in priority else len(priority),
    )
    seen: dict[str, tuple[Device, str]] = {}
    for slot in ordered:
        for d in slot_transistors[slot]:
            if d.ref not in seen:
                seen[d.ref] = (d, slot)
    return seen


def adoption_warnings(adopted: list[tuple[str, str]]) -> list[str]:
    """Advisory for every MOSFET that had to be rescued by its ref suffix.

    Adoption is not a normal step: it means functional-block recognition could
    not place a device that the netlist plainly contains.  Sizing is correct
    afterwards, but the gap is real and only synthesized netlists (whose refs
    carry a ``_{slot}`` suffix) can be rescued this way — so it is reported
    rather than applied silently.

    :param adopted: ``(ref, slot)`` for every MOSFET adopted, as
        ``CircuitView.adopted`` lists them.
    :returns: one warning naming them all by slot, or ``[]`` when none was
        adopted.
    """
    if not adopted:
        return []
    by_slot: dict[str, list[str]] = {}
    for ref, slot in adopted:
        by_slot.setdefault(slot, []).append(ref)
    detail = "; ".join(f"{', '.join(sorted(refs))} -> '{slot}'"
                       for slot, refs in sorted(by_slot.items()))
    return [
        f"functional-block recognition left {len(adopted)} MOSFET(s) unplaced; "
        f"they were attributed by ref suffix and sized ({detail}). Sizing is "
        f"correct, but this is a recognizer gap: an external netlist without "
        f"slot-suffixed refs would leave these devices unsized."
    ]


def analyze_circuit(
    fbr_result: FunctionalBlockRecognitionResult, topology: TopologyTemplate
) -> CircuitView:
    """Build the :class:`CircuitView` from the FBR assignments.

    Orphan adoption runs before deduplication, so a device the FBR could not
    place still reaches the sizer that will size it.

    :param fbr_result: the functional-block recognition result, in topology
        mode.
    :param topology: the template ``fbr_result`` was assigned against.
    :returns: the circuit's structural view.
    :raises ValueError: when the circuit has three gain stages and the
        template's ``compensation_scheme`` is missing or unknown
        (:func:`~.compensation.rules_for`), so sizing stops before it starts.
    """
    slot_transistors = _extract_slot_devices(fbr_result, ("nmos", "pmos"))
    adopted = _adopt_orphan_mosfets(slot_transistors, fbr_result, topology)
    view = CircuitView(
        slot_transistors=slot_transistors,
        slot_resistors=_extract_slot_devices(fbr_result, ("resistor",)),
        slot_capacitors=_extract_slot_devices(fbr_result, ("capacitor",)),
        all_transistors=_deduplicate_devices(slot_transistors),
        warnings=_check_topology_match(slot_transistors, topology.name),
        adopted=adopted,
        compensation_scheme=topology.config.get("compensation_scheme"),
    )
    view.compensation  # raises on a scheme the sizer cannot model (#316)
    return view
