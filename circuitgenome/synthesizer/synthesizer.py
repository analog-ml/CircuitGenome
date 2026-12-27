"""
Topology synthesis engine.

Enumerates every valid combination of module variants for a given topology
template and assembles each combination into a
:class:`~circuitgenome.synthesizer.models.SynthesizedCircuit`.

The main entry points are:

- :func:`synthesize` — high-level API that loads YAML configs and returns a
  list of circuits.
- :func:`enumerate_circuits` — lower-level iterator over circuits for a single
  topology, useful when you want to stream results or supply custom configs.
"""
from __future__ import annotations
from pathlib import Path
from typing import Iterator

from .bias_construction import construct_bias_generation
from .compatibility import (
    has_cm_control,
    is_cmfb_compatible,
    is_combination_valid,
    is_compensation_compatible,
    is_fully_wired,
    is_half_symmetric,
    is_load_branch_compatible,
    is_output_type_compatible,
    is_pass_gate_buffer_compatible,
    is_pump_branch_valid,
    is_ring_uniform,
    is_source_gate_reachable,
    is_stage_interface_compatible,
    is_tail_current_compatible,
    orient_cmfb,
    prune_cmfb,
    prune_tail_current,
    prune_vctrl_bias,
)
from .loader import load_bias_legs, load_circuit_type, load_modules, load_topologies
from .models import (
    BiasLegLibrary,
    Device,
    ModuleVariant,
    Slot,
    SynthesizedCircuit,
    TopologyTemplate,
)
from .net_aliasing import apply_net_rename, compute_alias_net_rename

_default_bias_legs_cache: BiasLegLibrary | None = None


def _default_bias_legs() -> BiasLegLibrary:
    """Load (once) the built-in bias-leg library for bias construction.

    :returns: the library read from ``config/bias_legs.yaml``; the same
        object on every call.
    """
    global _default_bias_legs_cache
    if _default_bias_legs_cache is None:
        _default_bias_legs_cache = load_bias_legs()
    return _default_bias_legs_cache


def _resolve_devices(
    slot_name: str,
    variant: ModuleVariant,
    port_net_map: dict[str, str],
) -> list[tuple[str, Device]]:
    """
    Expand a module's devices into global (ref, Device) pairs by substituting
    local port names with the global net names assigned in the topology.

    Internal nets (not in port_net_map) are prefixed with the slot name to
    avoid collisions across modules.

    :param slot_name: The slot the variant fills; it suffixes each ref and
        prefixes each internal net.
    :param variant: The slot's variant.
    :param port_net_map: The global net of each wired port, by port name
        (see :func:`_build_port_net_map`).
    :returns: One ``(global_ref, Device)`` pair per device of the variant,
        its terminals on global nets. An ``optional`` port the map leaves
        out becomes the net ``<slot>_<port>_nc``.
    """
    port_names = {p.name for p in variant.ports}
    optional_ports = {p.name for p in variant.ports if p.role == "optional"}
    result = []
    for dev in variant.devices:
        resolved_terminals: dict[str, str] = {}
        for term, local_net in dev.terminals.items():
            if local_net in port_net_map:
                resolved_terminals[term] = port_net_map[local_net]
            elif local_net in port_names and local_net in optional_ports:
                resolved_terminals[term] = f"{slot_name}_{local_net}_nc"
            else:
                resolved_terminals[term] = f"{slot_name}_{local_net}"
        global_ref = f"{dev.ref}_{slot_name}"
        result.append((global_ref, Device(ref=global_ref, type=dev.type, terminals=resolved_terminals)))
    return result


def _build_port_net_map(
    slot_name: str,
    variant: ModuleVariant,
    slot_connections: dict[str, str],
) -> dict[str, str]:
    """
    Build a mapping from local port name → global net for a slot.
    Supply ports (vdd, gnd) are connected to vdd!/gnd! by convention.

    :param slot_name: The slot's name (not used).
    :param variant: The slot's variant, whose ports are mapped.
    :param slot_connections: The net the template wires each port of the
        slot to, by port name.
    :returns: The global net of each port that has one, by port name. A
        port the template does not wire is left out, unless it is ``vdd``
        or ``gnd``.
    """
    port_net_map: dict[str, str] = {}
    for port_def in variant.ports:
        pname = port_def.name
        if pname in slot_connections:
            port_net_map[pname] = slot_connections[pname]
        elif pname == "vdd":
            port_net_map[pname] = "vdd!"
        elif pname == "gnd":
            port_net_map[pname] = "gnd!"
    return port_net_map


def _circuit_name(topology: TopologyTemplate, variant_map: dict[str, ModuleVariant]) -> str:
    """The name of a circuit: its template and the variant in each slot.

    :param topology: The wiring template.
    :param variant_map: The variant of every slot, keyed by slot name.
    :returns: The template's name, then each slot's variant name in slot
        order, joined by ``__``.
    """
    parts = [topology.name]
    for slot in topology.slots:
        parts.append(variant_map[slot.name].name)
    return "__".join(parts)


def _external_ports_for(topology: TopologyTemplate,
                        variant_map: dict[str, ModuleVariant]) -> list[str]:
    """External ports for this combination, dropping ``vcm_ref`` when ``cmfb``
    is pruned (issue #18).

    ``vcm_ref`` is referenced only by the ``cmfb`` slot's ``vref`` port
    (``cmfb.vref -> vcm_ref``). For every ``load`` whose ``output_cardinality``
    isn't ``"differential"``, :func:`~.compatibility.cmfb.prune_cmfb` replaces
    the ``cmfb`` variant with an empty placeholder (no ports, no devices), so
    that connection disappears and ``vcm_ref`` would be a no-op pin in the
    ``.subckt`` interface. Drop it so the declared ports match the circuit's
    real connectivity (an empty ``cmfb`` variant is detected by its lack of
    ports). Combinations that keep a real ``cmfb`` are returned unchanged.

    :param topology: The wiring template.
    :param variant_map: The combination's variants by slot name, after the
        pruning passes.
    :returns: The template's external ports, without ``vcm_ref`` when the
        ``cmfb`` variant has no ports.
    """
    cmfb = variant_map.get("cmfb")
    if cmfb is not None and not cmfb.ports and "vcm_ref" in topology.external_ports:
        return [p for p in topology.external_ports if p != "vcm_ref"]
    return topology.external_ports


def _passes_filters(topology: TopologyTemplate,
                    variant_map: dict[str, ModuleVariant]) -> bool:
    """Whether no cross-slot compatibility filter rejects *variant_map*.

    This is the one list of the filters a combination must pass.  Each of
    them accepts a partial combination (see
    :mod:`circuitgenome.synthesizer.compatibility`), so ``False`` for a map
    that does not hold every slot yet means that no choice for the remaining
    slots can make it valid.

    :param topology: The wiring template that defines slots and net connections.
    :param variant_map: The variants chosen so far, keyed by slot name.
    :returns: ``False`` when
        :func:`~circuitgenome.synthesizer.compatibility.polarity.is_combination_valid`,
        :func:`~circuitgenome.synthesizer.compatibility.stage_interface.is_stage_interface_compatible`,
        :func:`~circuitgenome.synthesizer.compatibility.compensation.is_compensation_compatible`,
        :func:`~circuitgenome.synthesizer.compatibility.symmetry.is_half_symmetric`,
        :func:`~circuitgenome.synthesizer.compatibility.ring.is_ring_uniform`,
        :func:`~circuitgenome.synthesizer.compatibility.pass_gate.is_pass_gate_buffer_compatible`,
        :func:`~circuitgenome.synthesizer.compatibility.source_gate.is_source_gate_reachable`,
        :func:`~circuitgenome.synthesizer.compatibility.pump_branch.is_pump_branch_valid`,
        :func:`~circuitgenome.synthesizer.compatibility.wiring.is_fully_wired`,
        :func:`~circuitgenome.synthesizer.compatibility.output.is_output_type_compatible`,
        :func:`~circuitgenome.synthesizer.compatibility.load_branch.is_load_branch_compatible`,
        :func:`~circuitgenome.synthesizer.compatibility.cmfb.is_cmfb_compatible` or
        :func:`~circuitgenome.synthesizer.compatibility.tail_current.is_tail_current_compatible`
        rejects the map; ``True`` otherwise.
    """
    return (
        is_combination_valid(variant_map)
        and is_stage_interface_compatible(topology, variant_map)
        and is_compensation_compatible(topology, variant_map)
        and is_half_symmetric(topology, variant_map)
        and is_ring_uniform(variant_map)
        and is_pass_gate_buffer_compatible(topology, variant_map)
        and is_source_gate_reachable(topology, variant_map)
        and is_pump_branch_valid(topology, variant_map)
        and is_fully_wired(topology, variant_map)
        and is_output_type_compatible(topology, variant_map)
        and is_load_branch_compatible(topology, variant_map)
        and is_cmfb_compatible(variant_map)
        and is_tail_current_compatible(variant_map)
    )


def _valid_combinations(
    topology: TopologyTemplate,
    slots: list[Slot],
    candidates: list[list[ModuleVariant]],
    include_infeasible: bool,
) -> Iterator[dict[str, ModuleVariant]]:
    """Yield every combination of variants that passes the filters, in the
    order :func:`itertools.product` would give them.

    The slots are filled one at a time, and the filters are asked after each
    one.  A choice they reject is dropped with every combination that would
    have been built on it, so the work grows with the number of valid
    circuits, not with the size of the full product (131 million
    combinations for a fully-differential three-stage op-amp, of which
    15,552 are circuits).

    :param topology: The wiring template that defines slots and net connections.
    :param slots: The slots to fill, in template order.
    :param candidates: Each slot's candidate variants, in the order of *slots*.
    :param include_infeasible: Keep the combinations
        :func:`~circuitgenome.synthesizer.compatibility.cmfb.has_cm_control`
        rejects (see :func:`enumerate_circuits`).
    :yields: One complete ``variant_map`` per valid combination, its keys in
        slot order.
    """
    def fill(index: int, variant_map: dict[str, ModuleVariant]) -> Iterator[dict[str, ModuleVariant]]:
        """Fill the slots from *index* on.

        :param index: The position in *slots* of the next slot to fill.
        :param variant_map: The variants of the slots before it, which pass
            the filters.
        :yields: Each valid complete combination that starts with *variant_map*.
        """
        if index == len(slots):
            yield variant_map
            return
        for variant in candidates[index]:
            extended = {**variant_map, slots[index].name: variant}
            if not include_infeasible and not has_cm_control(extended):
                continue
            if _passes_filters(topology, extended):
                yield from fill(index + 1, extended)

    yield from fill(0, {})


def build_circuit(
    topology: TopologyTemplate,
    variant_map: dict[str, ModuleVariant],
    bias_legs: BiasLegLibrary | None = None,
) -> SynthesizedCircuit | None:
    """Assemble a single :class:`~circuitgenome.synthesizer.models.SynthesizedCircuit`
    from *variant_map*, applying all cross-slot compatibility filters,
    pruning passes, and the bias-generation construction described in
    :func:`enumerate_circuits`.

    :param topology: The wiring template that defines slots and net connections.
    :param variant_map: One :class:`~circuitgenome.synthesizer.models.ModuleVariant`
                         per slot, keyed by slot name. Any ``bias_generation``
                         slot's entry may be omitted -- it is *constructed*
                         from the other slots' demands (see
                         :func:`~circuitgenome.synthesizer.bias_construction.construct_bias_generation`)
                         and overwrites whatever the caller supplied.
    :param bias_legs: Leg library for the bias construction; the built-in
                       ``config/bias_legs.yaml`` when omitted.
    :returns: The assembled circuit, or ``None`` when a compatibility filter
              rejects *variant_map* (:func:`_passes_filters` lists them).
    """
    if not _passes_filters(topology, variant_map):
        return None
    variant_map = dict(variant_map)  # don't mutate caller's dict

    for slot in topology.slots:
        if slot.category == "vctrl_bias":
            variant_map[slot.name] = prune_vctrl_bias(variant_map[slot.name], variant_map)
    if "cmfb" in variant_map:
        variant_map["cmfb"] = prune_cmfb(variant_map["cmfb"], variant_map["load"])
        # Output-sensing CM loop polarity (issue #165): a net-inverting stage
        # chain to the outputs (two-stage, NMC and RNMC three-stage) needs
        # the inverting amp orientation; a net non-inverting one keeps the
        # stock one.
        variant_map["cmfb"] = orient_cmfb(variant_map["cmfb"], topology,
                                          variant_map)

    if "tail_current" in variant_map:
        variant_map["tail_current"] = prune_tail_current(
            variant_map["tail_current"], variant_map["input_pair"]
        )

    # Construct the bias generator from the (now pruned) consumer demands --
    # must come after prune_cmfb/prune_tail_current so emptied placeholder
    # slots demand nothing.
    bias_slot = next((s for s in topology.slots if s.category == "bias_generation"), None)
    if bias_slot is not None:
        variant_map[bias_slot.name] = construct_bias_generation(
            topology, variant_map, bias_legs or _default_bias_legs()
        )

    all_devices: list[tuple[str, Device]] = []
    load_port_net_map: dict[str, str] = {}
    for slot in topology.slots:
        variant = variant_map[slot.name]
        slot_connections = topology.slot_connections(slot.name)
        port_net_map = _build_port_net_map(slot.name, variant, slot_connections)
        if slot.category == "load":
            load_port_net_map = port_net_map
        all_devices.extend(_resolve_devices(slot.name, variant, port_net_map))

    if "load" in variant_map:
        rename = compute_alias_net_rename(variant_map["load"], load_port_net_map,
                                          topology.external_ports)
        all_devices = apply_net_rename(all_devices, rename)

    name = _circuit_name(topology, variant_map)
    return SynthesizedCircuit(
        name=name,
        topology=topology.name,
        variant_map=variant_map,
        external_ports=_external_ports_for(topology, variant_map),
        devices=all_devices,
    )


def enumerate_circuits(
    topology: TopologyTemplate,
    modules: dict[str, list[ModuleVariant]],
    config: dict | None = None,
) -> Iterator[SynthesizedCircuit]:
    """Yield one :class:`~circuitgenome.synthesizer.models.SynthesizedCircuit`
    for every valid combination of module variants in *topology*.

    The circuits come in the order of the product of the slots' candidates,
    but the product is never walked in full: the slots are filled one at a
    time and a choice the filters below reject is dropped at once, with every
    combination that would have been built on it (:func:`_valid_combinations`).

    Variants parked with an ``unsupported:`` reason tag in the modules YAML
    are dropped from every slot's candidate pool before the product is
    formed (currently ``inverter_based_input``, issue #113, and
    ``differential_ota_second_stage``, issue #114), unless
    ``config={"include_unsupported": True}`` -- see the ``config`` parameter.

    Variants tagged ``bias_infeasible:`` -- functionally-correct wiring whose
    DC bias does not close on the default (low-voltage) spec class (currently
    ``stacked_cascode_current_mirror_tail_pmos``/``_nmos``, issue #111, and
    ``telescopic_cascode_load_nmos``, issue #189) -- are
    likewise dropped by default and kept only with
    ``config={"include_infeasible": True}``. Unlike ``unsupported`` variants
    these build into a complete, valid netlist; they are retained for
    design-space exploration as correct-but-infeasible mutation seeds.
    The same flag gates fully-differential combinations whose ``load``
    doesn't consume the CMFB (the ``cmfb_absent`` circuits, see
    :func:`~circuitgenome.synthesizer.compatibility.cmfb.has_cm_control`):
    nothing regulates their output common mode, so they rail or split at
    the DC bias gate (issue #208).

    Combinations that mix incompatible ``polarity`` tags (see
    :func:`~circuitgenome.synthesizer.compatibility.polarity.is_combination_valid`) are
    skipped -- these would leave a shared node with no DC current path.

    Combinations where a ``second_stage`` slot sensing the first stage's
    output has a signal device of the same channel type as the input pair
    (see
    :func:`~circuitgenome.synthesizer.compatibility.stage_interface.is_stage_interface_compatible`)
    are also skipped -- the first stage's reachable output window and the
    second stage's required gate level are disjoint, so no sizing can bias
    the interface (the ``third_stage`` slot senses a wide-swing node instead
    and is not constrained).

    Combinations where a ``compensation`` slot wraps a non-inverting stage
    chain *with gain* -- a positive even number of common-source inversions
    between the compensation's ``in`` and ``out`` nets (see
    :func:`~circuitgenome.synthesizer.compatibility.compensation.is_compensation_compatible`)
    -- are also skipped: a Miller-family capacitor around such a chain is
    positive feedback, producing a right-half-plane AC response whose
    gain/GBW/PM cannot be measured (issue #114). Pure follower chains (zero
    inversions, no gain) are benign and stay allowed.

    Fully-differential combinations whose ``_p``/``_n`` amplification or
    output-stage slots hold different variants (see
    :func:`~circuitgenome.synthesizer.compatibility.symmetry.is_half_symmetric`)
    are also skipped: the two halves sit at different DC levels, so the
    outputs split apart at zero differential input (issue #208).
    Compensation may still differ between the halves.

    Combinations where ``load``'s ``output_cardinality`` tag (if set) doesn't
    match *topology*'s ``output_type`` (see
    :func:`~circuitgenome.synthesizer.compatibility.output.is_output_type_compatible`)
    are also skipped -- these would leave the load's mandatory output port(s)
    (``out`` for ``"single"``, ``out1``/``out2`` for ``"differential"``)
    unconnected: only ``single_ended`` topologies define a net for
    ``load.out``, and only ``fully_differential`` topologies define
    ``net_loadout1``/``net_loadout2`` for ``load.out1``/``out2``.

    Combinations where a ``single_ended`` topology's untapped first-stage
    branch node (``load.in1``, ``net_diff1``) is left high-impedance by the
    load -- a plain rail-referenced current source with no diode, resistor,
    or cascode connection to define its DC voltage (see
    :func:`~circuitgenome.synthesizer.compatibility.load_branch.is_load_branch_compatible`)
    -- are also skipped: the node sits between two series current sources
    with no mechanism to absorb their mismatch, so no sizing can establish
    an operating point (issue #112).

    After each slot's ports are wired, a net-merge pass (see
    :func:`~circuitgenome.synthesizer.net_aliasing.compute_alias_net_rename`/
    :func:`~circuitgenome.synthesizer.net_aliasing.apply_net_rename`) collapses
    ``load`` ports declared ``alias_of`` another ``load`` port (``out1``/
    ``out2`` on the 6 resistor/active/current-source loads) onto their target
    port's net, restoring the shared in/out node those variants' devices
    assume.

    For topologies with a ``cmfb`` slot, combinations where ``load``'s
    ``output_cardinality`` isn't ``"differential"`` (i.e. ``cmfb.out`` would
    drive nothing) are restricted to the canonical ``cmfb`` variant (see
    :func:`~circuitgenome.synthesizer.compatibility.cmfb.is_cmfb_compatible`),
    and that variant is then pruned to an empty placeholder (see
    :func:`~circuitgenome.synthesizer.compatibility.cmfb.prune_cmfb`) so it
    contributes no devices and ``cmfb.bias`` is not counted as a needed bias
    rail.

    Likewise, combinations where ``input_pair`` doesn't reference its
    ``tail`` port (currently only ``inverter_based_input``, which is
    self-biased and would otherwise leave ``net_tail`` floating) are
    restricted to the canonical ``tail_current`` variant (see
    :func:`~circuitgenome.synthesizer.compatibility.tail_current.is_tail_current_compatible`),
    and that variant is then pruned to an empty placeholder (see
    :func:`~circuitgenome.synthesizer.compatibility.tail_current.prune_tail_current`)
    so it contributes no devices and ``tail_current.bias`` is not counted as
    a needed bias rail.

    The ``bias_generation`` slot is **not** part of the enumeration product:
    its variant is *constructed* per combination from what the other slots
    actually consume on each bias rail (see
    :func:`~circuitgenome.synthesizer.bias_construction.construct_bias_generation`)
    -- one leg of the matching kind per consumed rail, so flavor mismatches,
    unused legs, and redundant rail-7 diodes cannot arise. ``out1``..
    ``out4`` feed ``load``'s bias inputs; ``out5``/``out6`` feed
    ``second_stage``/``third_stage`` (shared across ``_p``/``_n`` instances in
    fully-differential topologies via the topology's static wiring); ``out7``
    feeds ``tail_current`` (current-mirror / cascode-current-mirror variants
    only -- resistor-tail variants declare ``bias`` as ``optional`` and need
    no rail); ``out8`` feeds ``tail_current.bias_casc`` (the cascode tails'
    wide-swing cascode-gate level); ``out9`` feeds a buffered template's
    ``output_stage``; ``out10``..``out13`` feed the cascode gates of a
    cascoded second or third stage. Each role's rail is independent of the
    others, so
    ``load``/``second_stage``/``third_stage``/``tail_current`` never share a
    bias voltage. Any ``bias_generation`` entries in *modules* are ignored.

    :param topology: The wiring template that defines slots and net connections.
    :param modules: Module variant pool, keyed by category name.  Typically the
                    return value of :func:`~circuitgenome.synthesizer.loader.load_modules`.
    :param config: Optional per-enumeration filter dictionary. Supported keys:
                   ``include_unsupported`` (bool, default ``False``) —
                   when ``True``, variants parked with an ``unsupported:``
                   reason tag (currently ``inverter_based_input``, issue
                   #113, and ``differential_ota_second_stage``, issue #114)
                   are enumerated anyway. Intended for round-trip tests and
                   future un-parking work, not for design runs.
                   ``include_infeasible`` (bool, default ``False``) — when
                   ``True``, variants tagged ``bias_infeasible:`` (currently
                   the ``stacked_cascode_current_mirror_tail_*``, issue #111,
                   and ``telescopic_cascode_load_nmos``, issue #189)
                   and the fully-differential ``cmfb_absent`` combinations
                   (issue #208) are enumerated anyway. Intended for design-space
                   exploration, which wants the full set of functionally-
                   correct wirings including ones the default spec class
                   cannot bias; not for acceptance-oriented design runs.
    :yields: One assembled circuit per valid combination, in the order of
             the product of the slots' candidates.
    :raises ValueError: If a required module category (other than
                        ``bias_generation``) has no available variants
                        (after dropping ``unsupported``/``bias_infeasible``-
                        tagged ones).

    Example::

        from circuitgenome.synthesizer.loader import load_modules, load_topologies
        from circuitgenome.synthesizer.synthesizer import enumerate_circuits
        from circuitgenome.synthesizer.netlist import to_flat_spice

        modules = load_modules()
        topology = next(t for t in load_topologies() if t.name == "one_stage_opamp")

        for circuit in enumerate_circuits(topology, modules):
            print(to_flat_spice(circuit))
    """
    include_unsupported = bool((config or {}).get("include_unsupported"))
    include_infeasible = bool((config or {}).get("include_infeasible"))
    product_slots = [s for s in topology.slots if s.category != "bias_generation"]
    per_slot: list[list[ModuleVariant]] = []
    for slot in product_slots:
        candidates = modules.get(slot.category, [])
        if not include_unsupported:
            candidates = [v for v in candidates if v.unsupported is None]
        if not include_infeasible:
            candidates = [v for v in candidates if v.bias_infeasible is None]
        if not candidates:
            raise ValueError(f"No module variants found for category '{slot.category}'")
        per_slot.append(candidates)

    bias_legs = _default_bias_legs()
    for variant_map in _valid_combinations(topology, product_slots, per_slot,
                                           include_infeasible):
        circuit = build_circuit(topology, variant_map, bias_legs)
        if circuit is not None:
            yield circuit


def synthesize(
    config: dict | None = None,
    modules_path: str | Path | None = None,
    topologies_path: str | Path | None = None,
    circuit_type: str = "opamp",
) -> list[SynthesizedCircuit]:
    """Generate all circuits of one circuit type matching the given configuration.

    Loads YAML definitions, applies filters, and returns a flat list of
    :class:`~circuitgenome.synthesizer.models.SynthesizedCircuit` objects.

    :param config: Optional filter dictionary.  Supported keys:

                   - ``topology`` *(str)* — exact topology name.
                   - ``stages`` *(int)* — ``1``, ``2``, or ``3``.
                   - ``output_type`` *(str)* — ``"single_ended"`` or
                     ``"fully_differential"``.
                   - ``compensation_scheme`` *(str)* — for 3-stage
                     topologies, ``"nested_miller"`` or
                     ``"reversed_nested_miller"``.

    :param modules_path: Path to a custom modules YAML file.  Uses the
                         built-in definitions of ``circuit_type`` when
                         omitted.
    :param topologies_path: Path to a custom topologies YAML file.  Uses the
                            built-in definitions of ``circuit_type`` when
                            omitted.
    :param circuit_type: Which built-in definitions to use, a key of
                         :data:`~circuitgenome.synthesizer.loader.CIRCUIT_TYPE_FILES`
                         such as ``"ldo"``; ``"opamp"`` by default.
    :returns: All synthesized circuits across every matching topology.
    :raises ValueError: When ``circuit_type`` is not a known circuit type.

    Example::

        from circuitgenome import synthesize
        from circuitgenome.synthesizer import to_flat_spice

        circuits = synthesize({"stages": 2, "output_type": "single_ended"})
        print(f"{len(circuits)} circuits generated")
        print(to_flat_spice(circuits[0]))
    """
    modules, topologies = load_circuit_type(circuit_type)
    if modules_path:
        modules = load_modules(modules_path)
    if topologies_path:
        topologies = load_topologies(topologies_path)

    cfg = config or {}
    if "topology" in cfg:
        topologies = [t for t in topologies if t.name == cfg["topology"]]
    if "stages" in cfg:
        topologies = [t for t in topologies if t.config.get("stages") == cfg["stages"]]
    if "output_type" in cfg:
        topologies = [t for t in topologies if t.config.get("output_type") == cfg["output_type"]]
    if "compensation_scheme" in cfg:
        topologies = [t for t in topologies if t.config.get("compensation_scheme") == cfg["compensation_scheme"]]

    circuits: list[SynthesizedCircuit] = []
    for topology in topologies:
        circuits.extend(enumerate_circuits(topology, modules))
    return circuits
