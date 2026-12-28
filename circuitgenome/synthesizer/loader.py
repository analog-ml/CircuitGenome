"""
YAML configuration loaders.

Translates human-editable YAML files into :mod:`~circuitgenome.synthesizer.models`
instances.  Default paths resolve to the ``config/`` directory bundled with the
package; pass explicit paths to use custom definitions.
"""
from __future__ import annotations
from pathlib import Path

import yaml

from .models import (
    BiasLegLibrary,
    Connection,
    Device,
    ModuleVariant,
    PortDef,
    Slot,
    TopologyTemplate,
)

_CONFIG_DIR = Path(__file__).parent / "config"


def _config_path(filename: str) -> Path:
    """The path of a built-in configuration file.

    :param filename: the file's name, e.g. ``opamp_modules.yaml``.
    :returns: its path inside the package's ``config/`` directory.
    """
    return _CONFIG_DIR / filename


def load_modules(path: str | Path | None = None) -> dict[str, list[ModuleVariant]]:
    """Load module variant definitions from a YAML file.

    :param path: Path to a modules YAML file.  Defaults to the built-in
                 ``opamp_modules.yaml``.
    :returns: Dictionary mapping category name → list of
              :class:`~circuitgenome.synthesizer.models.ModuleVariant`.

    Example::

        from circuitgenome.synthesizer.loader import load_modules

        modules = load_modules()
        for variant in modules["input_pair"]:
            print(variant.name, variant.display_name)
    """
    path = Path(path) if path else _config_path("opamp_modules.yaml")
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    by_category: dict[str, list[ModuleVariant]] = {}
    for entry in data["modules"]:
        ports = [
            PortDef(name=p["name"], role=p["role"], alias_of=p.get("alias_of"))
            for p in entry["ports"]
        ]
        devices = [
            Device(
                ref=d["ref"],
                type=d["type"],
                terminals={k: v for k, v in d.items() if k not in ("ref", "type")},
            )
            for d in entry["devices"]
        ]
        variant = ModuleVariant(
            name=entry["name"],
            category=entry["category"],
            display_name=entry["display_name"],
            ports=ports,
            devices=devices,
            polarity=entry.get("polarity"),
            output_cardinality=entry.get("output_cardinality"),
            unsupported=entry.get("unsupported"),
            bias_infeasible=entry.get("bias_infeasible"),
        )
        by_category.setdefault(variant.category, []).append(variant)
    return by_category


def _load_devices(entries: list[dict]) -> list[Device]:
    """Turn a YAML list of device entries into devices.

    :param entries: the device entries; each has ``ref`` and ``type``, and
        every other key is a terminal name with its net.
    :returns: one :class:`~circuitgenome.synthesizer.models.Device` per
        entry, in the same order.
    """
    return [
        Device(
            ref=d["ref"],
            type=d["type"],
            terminals={k: v for k, v in d.items() if k not in ("ref", "type")},
        )
        for d in entries
    ]


def load_bias_legs(path: str | Path | None = None) -> BiasLegLibrary:
    """Load the typed bias-leg library from a YAML file.

    :param path: Path to a bias-legs YAML file.  Defaults to the built-in
                 ``bias_legs.yaml``.
    :returns: A :class:`~circuitgenome.synthesizer.models.BiasLegLibrary`
              with the master reference, the ``pref`` branch, and one leg
              template per rail kind (see the YAML header for the contract).
    """
    path = Path(path) if path else _config_path("bias_legs.yaml")
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    return BiasLegLibrary(
        reference=_load_devices(data["reference"]["devices"]),
        pref_branch=_load_devices(data["pref_branch"]["devices"]),
        legs={leg["kind"]: _load_devices(leg["devices"]) for leg in data["legs"]},
    )


def load_topologies(path: str | Path | None = None) -> list[TopologyTemplate]:
    """Load topology templates from a YAML file.

    A template that contains an op-amp names it in an ``embeds`` entry
    instead of repeating its slots and wiring (:func:`_embedded_opamp`); the
    op-amp is one of the built-in op-amp templates.

    :param path: Path to a topologies YAML file.  Defaults to the built-in
                 ``opamp_topologies.yaml``.
    :returns: List of :class:`~circuitgenome.synthesizer.models.TopologyTemplate`.
    :raises ValueError: when an ``embeds`` entry names an unknown op-amp
        template or renames a net that template does not have.

    Example::

        from circuitgenome.synthesizer.loader import load_topologies

        for topo in load_topologies():
            print(topo.name, topo.config)
    """
    path = Path(path) if path else _config_path("opamp_topologies.yaml")
    with open(path, encoding="utf-8") as f:
        data = yaml.safe_load(f)

    opamps: dict[str, TopologyTemplate] = {}
    if any("embeds" in entry for entry in data["topologies"]):
        opamps = {t.name: t for t in load_topologies()}

    topologies = []
    for entry in data["topologies"]:
        slots = [Slot(name=s["name"], category=s["category"]) for s in entry["slots"]]
        connections = [
            Connection(slot=c["slot"], port=c["port"], net=c["net"])
            for c in entry["connections"]
        ]
        embedded = None
        if "embeds" in entry:
            embedded, its_connections = _embedded_opamp(entry, opamps)
            slots = embedded.slots + slots
            connections = its_connections + connections
        topologies.append(
            TopologyTemplate(
                name=entry["name"],
                config=entry.get("config", {}),
                external_ports=entry["external_ports"],
                slots=slots,
                connections=connections,
                embeds=embedded,
            )
        )
    return topologies


def _embedded_opamp(entry: dict, opamps: dict[str, TopologyTemplate]
                    ) -> tuple[TopologyTemplate, list[Connection]]:
    """The op-amp a template entry embeds, wired onto the entry's nets.

    An entry with ``embeds: {template: <op-amp template>, nets: {<the
    op-amp's net>: <this template's net>, ...}}`` contains that op-amp: its
    slots come first, and its connections keep their nets except the ones
    ``nets`` renames (usually the op-amp's ``in1``, ``in2`` and ``out``).  So
    the op-amp's wiring is written once, in its own template.

    :param entry: the template's YAML entry, with an ``embeds`` key.
    :param opamps: the built-in op-amp templates by name.
    :returns: ``(the op-amp template, its connections on the entry's nets)``.
    :raises ValueError: when the op-amp template is unknown, or ``nets``
        renames a net the op-amp template does not have.
    """
    embeds = entry["embeds"]
    opamp = opamps.get(embeds["template"])
    if opamp is None:
        raise ValueError(f"'{entry['name']}' embeds an unknown op-amp template "
                         f"'{embeds['template']}'; known: {', '.join(opamps)}")
    renames = embeds.get("nets", {})
    unknown = set(renames) - {c.net for c in opamp.connections}
    if unknown:
        raise ValueError(f"'{entry['name']}' renames nets '{opamp.name}' does not have: "
                         f"{', '.join(sorted(unknown))}")
    return opamp, [Connection(slot=c.slot, port=c.port, net=renames.get(c.net, c.net))
                   for c in opamp.connections]


#: The built-in configuration of each circuit type: its topologies file, and
#: the modules files whose variants make up its pool, merged in order.  An LDO
#: takes its error amplifier's blocks from the op-amp's modules, a filter and
#: a bandgap their op-amp's, and a comparator its input pair, and each adds
#: its own categories; a VCO uses only its own.  A charge pump takes its
#: drain-switched current sources from the op-amp's tail currents, and a
#: sample-and-hold its follower's blocks from the op-amp's.
CIRCUIT_TYPE_FILES: dict[str, tuple[str, tuple[str, ...]]] = {
    "opamp": ("opamp_topologies.yaml", ("opamp_modules.yaml",)),
    "ldo": ("ldo_topologies.yaml", ("opamp_modules.yaml", "ldo_modules.yaml")),
    "comparator": ("comparator_topologies.yaml",
                   ("opamp_modules.yaml", "comparator_modules.yaml")),
    "vco": ("vco_topologies.yaml", ("opamp_modules.yaml", "vco_modules.yaml")),
    "filter": ("filter_topologies.yaml", ("opamp_modules.yaml", "filter_modules.yaml")),
    "bandgap": ("bandgap_topologies.yaml",
                ("opamp_modules.yaml", "bandgap_modules.yaml")),
    "charge_pump": ("charge_pump_topologies.yaml",
                    ("opamp_modules.yaml", "charge_pump_modules.yaml")),
    "sample_hold": ("sample_hold_topologies.yaml",
                    ("opamp_modules.yaml", "sample_hold_modules.yaml")),
}


def load_circuit_type(
    circuit_type: str = "opamp",
) -> tuple[dict[str, list[ModuleVariant]], list[TopologyTemplate]]:
    """Load the built-in module pool and topology templates of one circuit type.

    :param circuit_type: a key of :data:`CIRCUIT_TYPE_FILES`, e.g. ``"ldo"``.
    :returns: ``(modules, topologies)``: the variants by category, merged
        from the type's modules files in order, and its templates.
    :raises ValueError: when ``circuit_type`` is not a known circuit type.
    """
    if circuit_type not in CIRCUIT_TYPE_FILES:
        raise ValueError(f"Unknown circuit type '{circuit_type}'; "
                         f"known: {', '.join(CIRCUIT_TYPE_FILES)}")
    topologies_file, modules_files = CIRCUIT_TYPE_FILES[circuit_type]
    modules: dict[str, list[ModuleVariant]] = {}
    for filename in modules_files:
        for category, variants in load_modules(_config_path(filename)).items():
            modules.setdefault(category, []).extend(variants)
    return modules, load_topologies(_config_path(topologies_file))


def load_builtin_template(name: str) -> TopologyTemplate | None:
    """A built-in topology template of any circuit type, by name.

    :param name: the template's name, e.g. ``"ldo_one_stage_ea"``.
    :returns: the template, or ``None`` when no circuit type has one of that
        name.
    """
    for topologies_file, _ in CIRCUIT_TYPE_FILES.values():
        for template in load_topologies(_config_path(topologies_file)):
            if template.name == name:
                return template
    return None
