"""
Layer 1 — Subcircuit Recognizer (SR).

Matches the pattern library (``config/primitives.yaml`` +
``config/structural_patterns.yaml`` + ``config/opamp_patterns.yaml``, loaded
by :func:`load_patterns`) against
a :class:`~circuitgenome.recognizer.models.ParsedNetlist`'s devices, producing
a :class:`~circuitgenome.recognizer.models.SubcircuitRecognitionResult`.

The recognition algorithm runs in multiple ordered passes determined by a
topological sort of pattern :attr:`~circuitgenome.recognizer.models.PatternDef.children`
references:

**Pass 0 — exclusive per-device primitives.** For each device, the
highest-priority :attr:`~circuitgenome.recognizer.models.PatternDef.exclusive`
pattern that matches it is assigned. Each device is claimed by exactly one
exclusive pattern. Exclusive patterns live in ``config/primitives.yaml``.

**Passes 1+ — multi-level composites.** Patterns whose computed level ≥ 1
(i.e. they declare children) are tried in level order. A match is only
accepted when all declared children are present as structures from the
previous level's pass. Multiple parent structures may share the same child
(DAG sharing).

**Non-exclusive level-0 pass.** Patterns with no children and
``exclusive=False`` run in a single pass using the original algorithm — every
assignment is accepted regardless of exclusive device claims. This preserves
backward compatibility with the composite patterns of the first (MVP) library.

See :class:`~circuitgenome.recognizer.models.PatternDef` for field semantics.
"""
from __future__ import annotations

import importlib
from itertools import count
from pathlib import Path
from typing import Callable, Iterator

import yaml

from circuitgenome.synthesizer.models import Device

from .models import (
    ChildDef,
    HookMatch,
    ParsedNetlist,
    PatternDef,
    PatternDevice,
    RecognizedStructure,
    SubcircuitRecognitionResult,
)

_PRIMITIVES_PATH   = Path(__file__).parent / "config" / "primitives.yaml"
_STRUCTURAL_PATH   = Path(__file__).parent / "config" / "structural_patterns.yaml"
_OPAMP_PATH        = Path(__file__).parent / "config" / "opamp_patterns.yaml"

HookFn = Callable[[dict[str, Device], dict[str, str], ParsedNetlist], "HookMatch | None"]


def _load_file(path: Path, key: str = "patterns") -> list[PatternDef]:
    """Read the patterns of one YAML pattern file.

    :param path: The YAML file.
    :param key: The top-level key that holds the file's pattern list.
    :returns: One :class:`~circuitgenome.recognizer.models.PatternDef` per
              entry, in file order.
    """
    with open(path, encoding="utf-8") as f:
        raw = yaml.safe_load(f)
    return [
        PatternDef(
            name=p["name"],
            category=p.get("category"),
            circuit_block=p.get("circuit_block"),
            devices=[PatternDevice(ref=d["ref"], type=d["type"]) for d in p["devices"]],
            same_net=p.get("same_net", []),
            pins=p.get("pins", {}),
            tech_type_from=p.get("tech_type_from"),
            hook=p.get("hook"),
            children=[
                ChildDef(pattern=c["pattern"], devices=c["devices"])
                for c in p.get("children", [])
            ],
            exclusive=p.get("exclusive", False),
            priority=p.get("priority", 0),
        )
        for p in raw[key]
    ]


def load_patterns(path: Path | None = None) -> list[PatternDef]:
    """Load the SR pattern library.

    With no arguments, loads all three built-in files in dependency order:

    1. ``config/primitives.yaml`` — level-0 exclusive single-device patterns
    2. ``config/structural_patterns.yaml`` — circuit-type-agnostic composites
       (current mirrors, cascode pairs, etc.) shared across opamps, LDOs, etc.
    3. ``config/opamp_patterns.yaml`` — opamp-specific functional patterns
       (FBR categories: input_pair, load, tail_current, etc.)

    Pass an explicit ``path`` to load a single custom file instead (the file
    must have a top-level ``"patterns"`` key).

    :param path: If given, load only this file. Defaults to all three
                  built-in files.
    :returns: :class:`~circuitgenome.recognizer.models.PatternDef` instances
              in load order (primitives → structural → opamp when using the
              default).
    """
    if path is not None:
        return _load_file(path)
    return (
        _load_file(_PRIMITIVES_PATH, key="primitives")
        + _load_file(_STRUCTURAL_PATH)
        + _load_file(_OPAMP_PATH)
    )


def _resolve_hook(path: str) -> HookFn:
    """Import and return the hook function referenced by a pattern.

    :param path: A ``"module:function"`` string, e.g.
                  ``"circuitgenome.recognizer.hooks:diode_connected_mosfet_bias_legs"``
                  (the value of
                  :attr:`~circuitgenome.recognizer.models.PatternDef.hook`).
    :returns: The imported callable, with signature
              ``(assignment, pins, netlist) -> HookMatch | None`` (see
              :class:`~circuitgenome.recognizer.models.HookMatch`).
    """
    module_name, func_name = path.split(":")
    module = importlib.import_module(module_name)
    return getattr(module, func_name)


def _check_same_net(pattern: PatternDef, assignment: dict[str, Device]) -> bool:
    """Check that ``assignment`` violates no ``same_net`` constraint so far.

    ``assignment`` may be partial (built up incrementally by
    :func:`_find_assignments`'s backtracking search), so each group is checked
    over the refs already bound: if any two of them resolve to different nets
    the group can never be satisfied -- a bound device's nets don't change as
    the rest of the template is filled in -- and the branch is rejected. Refs
    not yet bound are ignored. Checking partially bound groups matters: a group
    usually includes a template device that is bound late, and waiting for the
    whole group let the search try every combination of the earlier devices
    first (minutes per netlist for the 8-9 device CMFB patterns).

    :param pattern: The pattern whose
                     :attr:`~circuitgenome.recognizer.models.PatternDef.same_net`
                     groups to check. Each group is a list of
                     ``"template_ref.terminal"`` strings that must all resolve
                     to the same net under ``assignment``.
    :param assignment: A (possibly partial) ``template_ref -> Device`` mapping.
    :returns: ``False`` if any group's bound refs resolve to more than one
              distinct net; ``True`` otherwise (including groups with fewer
              than two refs bound).
    """
    for group in pattern.same_net:
        net = None
        for ref_term in group:
            ref, term = ref_term.split(".")
            dev = assignment.get(ref)
            if dev is None:
                continue
            if net is None:
                net = dev.terminals[term]
            elif dev.terminals[term] != net:
                return False
    return True


def _resolve_pins(pattern: PatternDef, assignment: dict[str, Device]) -> dict[str, str]:
    """Resolve a pattern's exported pins through a matched assignment.

    :param pattern: The pattern whose
                     :attr:`~circuitgenome.recognizer.models.PatternDef.pins`
                     map (``pin name -> "template_ref.terminal"``) to resolve.
    :param assignment: A ``template_ref -> Device`` mapping covering every
                        template device referenced by ``pattern.pins``.
    :returns: ``pin name -> net name``, e.g. ``{"in1": "net_diff1", "tail":
              "net_tail"}`` for ``differential_pair_nmos``. This becomes (part
              of) :attr:`~circuitgenome.recognizer.models.RecognizedStructure.pins`.
    """
    pins = {}
    for pin_name, ref_term in pattern.pins.items():
        ref, term = ref_term.split(".")
        pins[pin_name] = assignment[ref].terminals[term]
    return pins


def _find_assignments(
    pattern: PatternDef, devices: list[Device],
) -> Iterator[list[dict[str, Device]]]:
    """Enumerate ``pattern.devices -> devices`` assignments satisfying ``same_net``.

    A small backtracking search over
    :attr:`~circuitgenome.recognizer.models.PatternDef.devices` in order: each
    template device is tentatively bound to every not-yet-used netlist device
    of matching :attr:`~circuitgenome.synthesizer.models.Device.type`. After
    each binding, :func:`_check_same_net` is called on the (possibly partial)
    assignment so far -- any
    :attr:`~circuitgenome.recognizer.models.PatternDef.same_net` group whose
    bound refs already disagree on a net prunes that branch before recursing
    further. By the time a complete assignment is reached, every group has
    therefore already been checked in full.

    Assignments covering the same set of devices are one match, so a
    symmetric template (e.g. ``differential_pair_nmos``, where swapping
    ``m1``/``m2`` yields the same pair) doesn't produce duplicate matches.
    The match keeps every such assignment, though: they are the ways round
    the template fits the devices, and which one the search reaches first
    follows the order of ``devices``, not the circuit.

    :param pattern: The pattern to match. Patterns are 1-9 devices; with
                     every ``same_net`` group pruning as soon as two bound
                     refs disagree, plain backtracking (no graph library) is
                     sufficient.
    :param devices: Candidate netlist devices, typically
                     :attr:`~circuitgenome.recognizer.models.ParsedNetlist.devices`.
    :yields: For each distinct set of devices the pattern fits, in search
             order, the list of every ``template_ref -> Device`` assignment
             (keyed by :attr:`~circuitgenome.recognizer.models.PatternDevice.ref`)
             onto that set that satisfies ``pattern.same_net``.
    """
    ways_by_device_set: dict[frozenset[str], list[dict[str, Device]]] = {}

    def backtrack(i: int, assignment: dict[str, Device], used: set[str]) -> Iterator[dict[str, Device]]:
        """Bind the template devices from position ``i`` on, every way that
        keeps ``same_net`` satisfied.

        :param i: Index in ``pattern.devices`` of the next template device
                  to bind.
        :param assignment: The ``template_ref -> Device`` bindings made so
                           far; changed in place and restored on return.
        :param used: Refs of the netlist devices already bound; changed in
                     place and restored on return.
        :yields: A copy of each complete assignment reached.
        """
        if i == len(pattern.devices):
            yield dict(assignment)
            return
        template_dev = pattern.devices[i]
        for dev in devices:
            if dev.ref in used or dev.type != template_dev.type:
                continue
            assignment[template_dev.ref] = dev
            used.add(dev.ref)
            if _check_same_net(pattern, assignment):
                yield from backtrack(i + 1, assignment, used)
            used.discard(dev.ref)
            del assignment[template_dev.ref]

    for assignment in backtrack(0, {}, set()):
        device_set = frozenset(d.ref for d in assignment.values())
        ways_by_device_set.setdefault(device_set, []).append(assignment)
    yield from ways_by_device_set.values()


def _compute_levels(patterns: list[PatternDef]) -> dict[str, int]:
    """Return ``{pattern_name: level}`` via topological sort of children refs.

    Level is ``0`` for patterns with no children; for others, it is
    ``max(child_levels) + 1``. Patterns within the same YAML file may
    reference children defined in another file — the combined list from
    :func:`load_patterns` must include all referenced names.

    :param patterns: All patterns in the library (primitives + composites).
    :returns: Mapping from pattern name to its computed level (0-based).
    """
    by_name = {p.name: p for p in patterns}
    memo: dict[str, int] = {}

    def level(name: str) -> int:
        """The level of one pattern, worked out once and remembered.

        :param name: The pattern's name.
        :returns: ``0`` when it has no children, else one more than its
                  highest child's level.
        """
        if name in memo:
            return memo[name]
        p = by_name[name]
        lv = 0 if not p.children else max(level(c.pattern) for c in p.children) + 1
        memo[name] = lv
        return lv

    for p in patterns:
        level(p.name)
    return memo


def _match_children(
    pattern: PatternDef,
    assignment: dict[str, Device],
    prev_structures: list[RecognizedStructure],
) -> list[RecognizedStructure] | None:
    """Return child structures if all of ``pattern.children`` are satisfied, else ``None``.

    For each :class:`~circuitgenome.recognizer.models.ChildDef` in
    ``pattern.children``, looks up a :class:`~circuitgenome.recognizer.models.RecognizedStructure`
    from ``prev_structures`` whose name matches and whose device set equals
    the child's device set (resolved through ``assignment``).

    :param pattern: The pattern being matched.
    :param assignment: A complete ``template_ref -> Device`` mapping for
                        ``pattern``.
    :param prev_structures: All structures recognized at the previous level
                             (level N-1 when this pattern is at level N).
    :returns: Ordered list of matched child structures (same order as
              ``pattern.children``), or ``None`` if any child is unsatisfied.
    """
    if not pattern.children:
        return []

    by_devset: dict[frozenset, list[RecognizedStructure]] = {}
    for s in prev_structures:
        key = frozenset(d.ref for d in s.devices)
        by_devset.setdefault(key, []).append(s)

    child_matches: list[RecognizedStructure] = []
    for child_def in pattern.children:
        child_devset = frozenset(assignment[ref].ref for ref in child_def.devices)
        candidates = [s for s in by_devset.get(child_devset, []) if s.name == child_def.pattern]
        if not candidates:
            return None
        child_matches.append(candidates[0])
    return child_matches


def _structure_of(
    pattern: PatternDef,
    ways: list[dict[str, Device]],
    netlist: ParsedNetlist,
    prev_structures: list[RecognizedStructure],
    counter: count,
) -> RecognizedStructure | None:
    """Build the structure of one set of devices that ``pattern`` fits.

    Each way round the pattern fits the devices resolves its own pins, and is
    put to the pattern's hook and to its children check. The first way they
    accept is the structure; every further accepted way that resolves the
    pins differently becomes one of its
    :attr:`~circuitgenome.recognizer.models.RecognizedStructure.mirrors`.

    :param pattern: The matched pattern.
    :param ways: Every assignment of the pattern onto the devices, from
                  :func:`_find_assignments`.
    :param netlist: The parsed netlist, for the pattern's hook.
    :param prev_structures: The previous level's structures, to find the
                             pattern's children among.
    :param counter: The pattern's instance counter; advanced when a
                     structure is built.
    :returns: The structure, or ``None`` when the hook or the children check
              rejects every way.
    """
    accepted: dict[tuple, dict] = {}
    for assignment in ways:
        pins = _resolve_pins(pattern, assignment)
        devices = list(assignment.values())

        if pattern.hook:
            result = _resolve_hook(pattern.hook)(assignment, pins, netlist)
            if result is None:
                continue
            devices = devices + result.extra_devices
            pins = {**pins, **result.extra_pins}

        children = _match_children(pattern, assignment, prev_structures)
        if children is None:
            continue

        tech_type = None
        if pattern.tech_type_from:
            tech_type = assignment[pattern.tech_type_from].type[0]

        accepted.setdefault(
            tuple(sorted(pins.items())),
            {"tech_type": tech_type, "pins": pins, "devices": devices, "children": children})

    if not accepted:
        return None
    index = next(counter)
    structure, *mirrors = [
        RecognizedStructure(name=pattern.name, category=pattern.category,
                            circuit_block=pattern.circuit_block, index=index, **way)
        for way in accepted.values()]
    structure.mirrors = mirrors
    return structure


def recognize(
    netlist: ParsedNetlist,
    patterns: list[PatternDef] | None = None,
) -> SubcircuitRecognitionResult:
    """Match every pattern in ``patterns`` against ``netlist.devices``.

    Runs the multi-level recognition algorithm:

    1. **Pass 0 (exclusive)** — assign each device to the highest-priority
       exclusive (level-0 primitive) pattern that matches it.
    2. **Passes 1+ (multi-level)** — for each level in topological order,
       find all assignments that satisfy both the template constraints and the
       children constraint (all declared children must be present from the
       previous level's results).
    3. **Non-exclusive level-0 pass** — run all non-exclusive, children-less
       patterns in a single pass (the original MVP algorithm, backward-
       compatible with the composite patterns written for it).

    :param netlist: The parsed netlist to search,
                     typically :func:`~circuitgenome.recognizer.netlist_parser.parse`'s
                     output.
    :param patterns: Patterns to match. Defaults to :func:`load_patterns`'s
                      built-in library (primitives + structural + opamp).
    :returns: A :class:`~circuitgenome.recognizer.models.SubcircuitRecognitionResult`
              with one
              :class:`~circuitgenome.recognizer.models.RecognizedStructure` per
              accepted candidate (level-0 primitives, level-1+ composites, and
              MVP composites) and ``unrecognized_devices`` = every netlist
              device that no functional candidate (one with a ``category``)
              holds.  The primitives are left out of that: every device fits
              one, so counting them would leave the list always empty.
              A candidate whose pattern fits its devices more than one way
              round carries the other ways as its
              :attr:`~circuitgenome.recognizer.models.RecognizedStructure.mirrors`.
    """
    patterns = patterns if patterns is not None else load_patterns()

    levels = _compute_levels(patterns)
    max_level = max(levels.values(), default=0)
    by_level: dict[int, list[PatternDef]] = {
        lv: [p for p in patterns if levels[p.name] == lv]
        for lv in range(max_level + 1)
    }

    instance_counters: dict[str, count] = {}
    all_structures: list[RecognizedStructure] = []
    device_map: dict[str, RecognizedStructure] = {}  # ref → level-0 primitive structure

    # Pass 0: exclusive per-device (level-0 primitives, highest priority wins)
    exclusive_patterns = sorted(
        [p for p in by_level.get(0, []) if p.exclusive],
        key=lambda p: -p.priority,
    )
    for device in netlist.devices:
        for pattern in exclusive_patterns:
            for assignment, *_ in _find_assignments(pattern, [device]):
                pins = _resolve_pins(pattern, assignment)
                tech_type = device.type[0] if pattern.tech_type_from else None
                counter = instance_counters.setdefault(pattern.name, count())
                s = RecognizedStructure(
                    name=pattern.name,
                    category=pattern.category,
                    circuit_block=pattern.circuit_block,
                    index=next(counter),
                    tech_type=tech_type,
                    pins=pins,
                    devices=[device],
                )
                device_map[device.ref] = s
                all_structures.append(s)
                break
            if device.ref in device_map:
                break

    # Passes 1+: multi-level composites (children verification required)
    prev_level_structures = list(all_structures)  # level-0 structures for Pass 1
    for lv in range(1, max_level + 1):
        level_structures: list[RecognizedStructure] = []
        for pattern in by_level.get(lv, []):
            counter = instance_counters.setdefault(pattern.name, count())
            for ways in _find_assignments(pattern, netlist.devices):
                s = _structure_of(pattern, ways, netlist, prev_level_structures, counter)
                if s is not None:
                    level_structures.append(s)

        all_structures.extend(level_structures)
        prev_level_structures = level_structures

    # Non-exclusive level-0 pass: MVP composites (no children, not exclusive)
    # These run the original single-pass algorithm unchanged.
    for pattern in [p for p in by_level.get(0, []) if not p.exclusive]:
        counter = instance_counters.setdefault(pattern.name, count())
        for ways in _find_assignments(pattern, netlist.devices):
            s = _structure_of(pattern, ways, netlist, [], counter)
            if s is not None:
                all_structures.append(s)

    in_a_block = {d.ref for s in all_structures if s.category is not None for d in s.devices}
    unrecognized = [d for d in netlist.devices if d.ref not in in_a_block]
    return SubcircuitRecognitionResult(structures=all_structures, unrecognized_devices=unrecognized)
