"""
Layer 2 — Functional Block Recognizer (FBR).

Two modes:

* **Topology mode** (:func:`assign_slots`): requires a
  :class:`~circuitgenome.synthesizer.models.TopologyTemplate`. Assigns each
  slot to its best-matching SR candidate using expected net connectivity
  (``_connectivity_score``), scoring a symmetric candidate every way round it
  fits its devices (``_best_way_round``). Handles repeated-category slots (e.g. two
  ``compensation`` slots in a fully-differential topology).

* **Topology-free mode** (:func:`group_by_category`): no topology needed.
  Groups SR structures by :attr:`~.models.RecognizedStructure.circuit_block`
  (outer) and :attr:`~.models.RecognizedStructure.category` (inner), and
  follows the signal from the circuit's inputs to tell the real blocks from
  SR's overlapping candidates: the input pair is the one driven by the
  circuit's inputs (:func:`_input_nets`), the load and the tail current are
  the ones on its outputs and its tail, and each later gain stage is the one
  driven by the stage before it (:func:`_follow_gain_stages`).
"""
from __future__ import annotations

from circuitgenome.synthesizer.models import TopologyTemplate

from .models import (
    CategoryGroupResult,
    FunctionalBlockRecognitionResult,
    ParsedNetlist,
    RecognizedStructure,
    SlotAssignment,
    SubcircuitRecognitionResult,
)


def _connectivity_score(structure: RecognizedStructure, slot_connections: dict[str, str]) -> int:
    """Count how many of ``structure``'s pins agree with a slot's expected wiring.

    :param structure: A candidate
                       :class:`~circuitgenome.recognizer.models.RecognizedStructure`,
                       whose :attr:`~circuitgenome.recognizer.models.RecognizedStructure.pins`
                       maps pin names to the actual net names they resolve to
                       in the recognized netlist.
    :param slot_connections: A topology slot's expected wiring, as returned by
                              :meth:`~circuitgenome.synthesizer.models.TopologyTemplate.slot_connections`
                              (``port name -> expected global net name``).
    :returns: The number of pin names present in both ``structure.pins`` and
              ``slot_connections`` whose net names also match -- i.e. how well
              ``structure`` fits in this slot. ``0`` if no pin agrees (or the
              two dicts share no keys).
    """
    return sum(1 for pin, net in structure.pins.items() if slot_connections.get(pin) == net)


def _best_way_round(
    structure: RecognizedStructure, slot_connections: dict[str, str],
) -> RecognizedStructure:
    """Pick the way round of ``structure`` that fits a slot's expected wiring best.

    A symmetric pattern fits its devices more than one way
    (:attr:`~circuitgenome.recognizer.models.RecognizedStructure.mirrors`),
    and only the slot's wiring says which way is the template's: scored the
    wrong way round, the right devices agree on no pin.

    :param structure: A candidate
                       :class:`~circuitgenome.recognizer.models.RecognizedStructure`.
    :param slot_connections: A topology slot's expected wiring (``port name
                              -> expected global net name``).
    :returns: ``structure`` or one of its mirrors: the one with the highest
              :func:`_connectivity_score`. Between equal scores it is the one
              whose pins sort first, so the choice does not follow the order
              of the netlist's lines.
    """
    return min((structure, *structure.mirrors),
               key=lambda way: (-_connectivity_score(way, slot_connections),
                                sorted(way.pins.items())))


def _external_port_score(structure: RecognizedStructure, external_ports: set[str]) -> int:
    """Count how many of ``structure``'s pins connect directly to an external port.

    Used by :func:`group_by_category` to rank candidates within a category
    when no topology template is available. Structures whose pins touch more
    external ports (e.g. the input pair's ``in1``/``in2`` pins hit the
    subcircuit's ``in1``/``in2`` ports directly) rank higher than internal
    structures (e.g. a bias mirror that only touches internal nets).

    :param structure: Candidate :class:`~.models.RecognizedStructure`.
    :param external_ports: The subcircuit's external port names, from
                            :attr:`~.models.ParsedNetlist.external_ports`.
    :returns: Number of pins whose net name is in ``external_ports``.
    """
    return sum(1 for net in structure.pins.values() if net in external_ports)


def _input_nets(netlist: ParsedNetlist) -> set[str]:
    """The circuit's signal inputs: its external ports that only gates touch.

    An output is driven by a drain, a bias pin feeds a diode-connected
    device's drain, and a supply carries sources; an input reaches nothing
    but gates.  So this needs no port names.

    :param netlist: The parsed netlist.
    :returns: The external ports no drain, source, bulk or two-terminal
              device connects to.
    """
    driven = {net for d in netlist.devices for terminal, net in d.terminals.items()
              if terminal != "g"}
    return set(netlist.external_ports) - driven


def _stage_outputs(structure: RecognizedStructure) -> set[str]:
    """The nets a first-stage block drives the next stage from.

    :param structure: A ``load`` or ``input_pair`` candidate.
    :returns: Its ``out`` net, or its ``out1``/``out2`` nets.
    """
    return {structure.pins[pin] for pin in ("out", "out1", "out2") if pin in structure.pins}


def _refs(structure: RecognizedStructure) -> set[str]:
    """The refs of a structure's devices.

    :param structure: A candidate structure.
    :returns: Its devices' refs.
    """
    return {d.ref for d in structure.devices}


def _driven_by(
    candidates: list[RecognizedStructure], outputs: set[str], held: set[str],
) -> list[RecognizedStructure]:
    """The candidates one step along the signal chain.

    SR's patterns overlap, so beside the real stage a pattern also matches
    part of its devices (a common-source pair inside a non-inverting stage),
    or devices an earlier stage already holds; both are dropped.

    :param candidates: The stage candidates to choose from.
    :param outputs: The nets the stage before drives.
    :param held: The refs of the devices earlier stages hold.
    :returns: The candidates whose ``in`` pin is on ``outputs``, that use no
              held device, and whose devices are not part of another such
              candidate's: both halves of a fully-differential stage.
    """
    level = [s for s in candidates if s.pins.get("in") in outputs and not _refs(s) & held]
    return [s for s in level if not any(_refs(s) < _refs(other) for other in level)]


def _follow_gain_stages(
    stages: list[RecognizedStructure], first_outputs: set[str],
) -> list[list[RecognizedStructure]]:
    """Order the later gain stages along the signal chain: the second stage
    is driven by the first stage's outputs, the third by the second's, and
    so on (:func:`_driven_by`).

    :param stages: The ``amplification_stage`` candidates.
    :param first_outputs: The nets the first stage drives the next stage from.
    :returns: One list per stage after the first, in signal order: the
              candidates of that stage.  A candidate off the chain (a bias or
              CMFB device that also fits a gain-stage pattern) is in none.
    """
    chain: list[list[RecognizedStructure]] = []
    held: set[str] = set()
    outputs = first_outputs
    while level := _driven_by(stages, outputs, held):
        chain.append(level)
        held |= {ref for s in level for ref in _refs(s)}
        outputs = {s.pins["out"] for s in level if "out" in s.pins}
    return chain


def group_by_category(
    sr_result: SubcircuitRecognitionResult,
    netlist: ParsedNetlist,
) -> CategoryGroupResult:
    """Group SR structures by circuit block and category without a topology.

    Produces a :class:`~.models.CategoryGroupResult` whose ``groups`` dict is
    keyed first by :attr:`~.models.RecognizedStructure.circuit_block` (e.g.
    ``"gain_stage_1"``, ``"gain_stage_2"``, ``"bias"``) then by
    :attr:`~.models.RecognizedStructure.category` (e.g. ``"input_pair"``,
    ``"load"``). Structures with ``circuit_block=None`` (primitives, structural
    composites) are excluded.

    The candidates of each category are ranked by how many of their pins
    reach an external port, then three passes follow the signal:

    1. *Filter pass* — a ``gain_stage_*`` candidate whose ``in`` or ``bias``
       pin is an external port is dropped: a real stage takes its input from
       the stage before it, not from a signal input or ``ibias``.

    2. *First-stage pass* (``gain_stage_1``) — the input pair is the
       candidate with the most of ``in1``/``in2`` on the circuit's inputs
       (:func:`_input_nets`): a CMFB pair sensing the outputs, or a bias
       mirror on ``ibias``, also reaches external ports, but not those.  The
       load is the candidate whose ``in1``/``in2`` are the input pair's
       ``out1``/``out2``, and the tail current the one whose ``out`` is its
       ``tail``; an input pair with no ``tail`` pin has no tail current.

    3. *Chain pass* — the ``amplification_stage`` candidates are kept only
       along the signal chain from the first stage's outputs
       (:func:`_follow_gain_stages`), and numbered ``gain_stage_2``,
       ``gain_stage_3``, ... in signal order.  An ``output_stage`` candidate
       is kept only where the last gain stage drives it and it drives an
       external port: a CMFB device sensing the outputs also fits the
       source-follower pattern, but drives nothing outside.  The gain stages
       come first in the result, in signal order.

    :param sr_result: Layer 1 output from
                       :func:`~.subcircuit_recognizer.recognize`.
    :param netlist: The parsed netlist, used to retrieve external port names
                     for :func:`_external_port_score`.
    :returns: :class:`~.models.CategoryGroupResult` with grouped, ranked
              candidates and ``unrecognized_devices`` passed through unchanged.
    """
    ext = set(netlist.external_ports)

    # --- Initial grouping, sorted descending by external-port score ---
    groups: dict[str, dict[str, list[RecognizedStructure]]] = {}
    for s in sr_result.structures:
        if s.circuit_block is None or s.category is None:
            continue
        groups.setdefault(s.circuit_block, {}).setdefault(s.category, []).append(s)
    for cb in groups:
        for cat in groups[cb]:
            groups[cb][cat].sort(key=lambda s: _external_port_score(s, ext), reverse=True)

    # --- Filter pass: a gain-stage candidate fed from an external port is a
    # bias or input device re-matched (its 'in' on a signal input or ibias, or
    # its 'bias' on ibias) ---
    for cb in list(groups.keys()):
        if not cb.startswith("gain_stage_"):
            continue
        for cat in groups[cb]:
            groups[cb][cat] = [s for s in groups[cb][cat]
                               if s.pins.get("in") not in ext and s.pins.get("bias") not in ext]
        groups[cb] = {cat: st for cat, st in groups[cb].items() if st}
    groups = {cb: cats for cb, cats in groups.items() if cats}

    # --- First-stage pass (gain_stage_1: input_pair, load, tail_current) ---
    # The raw external-port ranking favours bias devices, which gate on ibias
    # and sit on the rails.  The input pair is the one driven by the circuit's
    # inputs; the load and the tail current are then the ones on its outputs
    # and its tail.  Without an input pair the external-port filters stand in.
    inputs = _input_nets(netlist)
    first = groups.get("gain_stage_1", {})
    if "input_pair" in first:
        first["input_pair"].sort(
            key=lambda s: (
                len(({s.pins.get("in1"), s.pins.get("in2")} - {None}) & inputs),
                len(({s.pins.get("in1"), s.pins.get("in2")} - {None}) & ext),
                _external_port_score(s, ext),
            ),
            reverse=True,
        )
    ip_top = first["input_pair"][0] if first.get("input_pair") else None
    if "load" in first:
        if ip_top is not None:
            ip_outputs = {ip_top.pins.get("out1"), ip_top.pins.get("out2")}
            first["load"] = [s for s in first["load"]
                             if {s.pins.get("in1"), s.pins.get("in2")} == ip_outputs]
        else:
            first["load"] = [s for s in first["load"]
                             if not {s.pins.get(p) for p in ("in1", "in2", "bias1")} & ext]
    if "tail_current" in first:
        if ip_top is not None:
            tail = ip_top.pins.get("tail")
            first["tail_current"] = [s for s in first["tail_current"]
                                     if tail is not None and s.pins.get("out") == tail]
        else:
            first["tail_current"] = [s for s in first["tail_current"]
                                     if s.pins.get("out") not in ext]

    # --- Chain pass: the later gain stages, in signal order from the first
    # stage's outputs, then the output stage the last of them drives ---
    first_outputs = (_stage_outputs(first["load"][0]) if first.get("load")
                     else _stage_outputs(ip_top) if ip_top is not None else set())
    later = [s for cb, cats in groups.items() if cb.startswith("gain_stage_") and cb != "gain_stage_1"
             for s in cats.pop("amplification_stage", [])]
    chain = _follow_gain_stages(later, first_outputs)
    if "output_stage" in groups.get("output_stage_block", {}):
        last_outputs = ({s.pins["out"] for s in chain[-1] if "out" in s.pins} if chain
                        else first_outputs)
        held = {ref for level in chain for s in level for ref in _refs(s)}
        buffers = [s for s in groups["output_stage_block"]["output_stage"]
                   if s.pins.get("out") in ext]
        groups["output_stage_block"]["output_stage"] = _driven_by(buffers, last_outputs, held)

    stages = {"gain_stage_1": first} if first else {}
    stages.update({f"gain_stage_{number}": {"amplification_stage": level}
                   for number, level in enumerate(chain, start=2)})
    groups = {**stages, **{cb: cats for cb, cats in groups.items()
                           if not cb.startswith("gain_stage_")}}
    groups = {cb: {cat: st for cat, st in cats.items() if st} for cb, cats in groups.items()}
    groups = {cb: cats for cb, cats in groups.items() if cats}

    return CategoryGroupResult(
        groups=groups,
        unrecognized_devices=sr_result.unrecognized_devices,
    )


def assign_slots(
    sr_result: SubcircuitRecognitionResult,
    topology: TopologyTemplate,
) -> FunctionalBlockRecognitionResult:
    """Assign each :class:`~circuitgenome.synthesizer.models.Slot` in
    ``topology.slots`` to its best-matching SR candidate.

    For each slot, candidates are filtered by
    :attr:`~circuitgenome.recognizer.models.RecognizedStructure.category` ==
    :attr:`~circuitgenome.synthesizer.models.Slot.category`, then ranked by
    :func:`_connectivity_score` against
    :meth:`~circuitgenome.synthesizer.models.TopologyTemplate.slot_connections`
    for that slot. The highest-scoring candidate is assigned (design doc
    section 6.3, steps 2-3). A symmetric candidate is scored every way round
    it fits its devices (:func:`_best_way_round`) and assigned the way that
    scored, so the result does not follow the order of the netlist's lines.
    A slot with no candidates of its category, or with none that agrees with
    its wiring on a single pin, is silently omitted from
    :attr:`~circuitgenome.recognizer.models.FunctionalBlockRecognitionResult.slot_assignments`:
    nothing in the netlist is wired as that slot.

    Connectivity scoring is applied even when a category has only one slot:
    SR's patterns can structurally overlap (e.g. ``current_mirror_tail_nmos``
    also matches the bias-generation reference's diode-connected pair), so a
    category can have multiple candidates regardless of how many slots need
    it. Once a candidate is assigned to a slot its id is added to
    ``assigned_ids`` so it cannot be double-assigned to a second slot of the
    same category (e.g. ``comp_p``/``comp_n`` in
    ``two_stage_opamp_fully_differential``).

    :param sr_result: Layer 1's output -- every candidate
                       :class:`~circuitgenome.recognizer.models.RecognizedStructure`,
                       possibly with multiple overlapping candidates per
                       category (see
                       :class:`~circuitgenome.recognizer.models.SubcircuitRecognitionResult`).
    :param topology: The :class:`~circuitgenome.synthesizer.models.TopologyTemplate`
                      that the recognized netlist is known to have been
                      synthesized from -- supplies both the slots to fill
                      (:attr:`~circuitgenome.synthesizer.models.TopologyTemplate.slots`)
                      and each slot's expected wiring
                      (:meth:`~circuitgenome.synthesizer.models.TopologyTemplate.slot_connections`).
    :returns: A :class:`~circuitgenome.recognizer.models.FunctionalBlockRecognitionResult`
              with one :class:`~circuitgenome.recognizer.models.SlotAssignment`
              per filled slot
              (:attr:`~circuitgenome.recognizer.models.FunctionalBlockRecognitionResult.slot_assignments`),
              every unassigned candidate structure in
              ``unassigned_structures``, and ``unrecognized_devices`` passed
              through unchanged from ``sr_result``.
    """
    slot_assignments: dict[str, SlotAssignment] = {}
    assigned_ids: set[int] = set()

    for slot in topology.slots:
        candidates = [s for s in sr_result.structures
                      if s.category == slot.category and id(s) not in assigned_ids]
        if not candidates:
            continue
        slot_connections = topology.slot_connections(slot.name)
        ways = [_best_way_round(s, slot_connections) for s in candidates]
        best, way = max(zip(candidates, ways),
                        key=lambda pair: _connectivity_score(pair[1], slot_connections))
        if _connectivity_score(way, slot_connections) == 0:
            continue    # nothing is wired as this slot: the circuit leaves it empty
        slot_assignments[slot.name] = SlotAssignment(
            slot_name=slot.name, pattern_name=best.name, structure=way,
        )
        assigned_ids.add(id(best))

    unassigned = [s for s in sr_result.structures if id(s) not in assigned_ids]
    return FunctionalBlockRecognitionResult(
        slot_assignments=slot_assignments,
        unassigned_structures=unassigned,
        unrecognized_devices=sr_result.unrecognized_devices,
    )
