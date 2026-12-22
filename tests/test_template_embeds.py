"""A template that contains an op-amp names it in an ``embeds`` entry (#490)."""
import pytest
import yaml

from circuitgenome.sizer.opamp.embedded import equivalent_opamp
from circuitgenome.synthesizer import enumerate_circuits, synthesize
from circuitgenome.synthesizer.loader import (
    CIRCUIT_TYPE_FILES,
    load_builtin_template,
    load_circuit_type,
    load_topologies,
)
from circuitgenome.synthesizer.models import Connection, Slot

#: A template that embeds the one-stage op-amp and adds one block of its own.
HOST = {
    "name": "host",
    "config": {"output_type": "single_ended"},
    "embeds": {"template": "one_stage_opamp", "nets": {"in1": "fb", "out": "net_gate"}},
    "external_ports": ["ibias", "in2", "vout", "vdd!", "gnd!"],
    "slots": [{"name": "pass_device", "category": "pass_device"}],
    "connections": [{"slot": "pass_device", "port": "gate", "net": "net_gate"}],
}


def _load(tmp_path, entry):
    """Load one template entry from a topologies file written for the test.

    :param tmp_path: pytest's temporary directory.
    :param entry: the template's YAML entry.
    :returns: the loaded template.
    """
    path = tmp_path / "topologies.yaml"
    path.write_text(yaml.safe_dump({"topologies": [entry]}), encoding="utf-8")
    return load_topologies(path)[0]


def _opamp(name):
    """A built-in op-amp template.

    :param name: the template's name.
    :returns: the template.
    """
    return next(t for t in load_topologies() if t.name == name)


def test_an_embedded_op_amp_comes_first_on_the_hosts_nets(tmp_path):
    """The op-amp's slots and connections lead the host's own, and only the
    nets the entry names are renamed."""
    host, opamp = _load(tmp_path, HOST), _opamp("one_stage_opamp")
    assert host.embeds == opamp
    assert host.slots == opamp.slots + [Slot("pass_device", "pass_device")]
    renamed = {"in1": "fb", "out": "net_gate"}
    assert host.connections == [
        Connection(c.slot, c.port, renamed.get(c.net, c.net)) for c in opamp.connections
    ] + [Connection("pass_device", "gate", "net_gate")]
    assert host.slot_connections("input_pair")["in2"] == "in2"      # not renamed
    assert host.config == {"output_type": "single_ended"}           # the host's own


def test_a_template_without_the_entry_embeds_nothing():
    assert all(t.embeds is None for t in load_topologies())


def test_an_unknown_op_amp_template_is_refused(tmp_path):
    entry = {**HOST, "embeds": {"template": "no_such_opamp"}}
    with pytest.raises(ValueError, match="unknown op-amp template 'no_such_opamp'"):
        _load(tmp_path, entry)


def test_renaming_a_net_the_op_amp_does_not_have_is_refused(tmp_path):
    entry = {**HOST, "embeds": {"template": "one_stage_opamp", "nets": {"inp": "fb"}}}
    with pytest.raises(ValueError, match="does not have: inp"):
        _load(tmp_path, entry)


def test_every_ldo_template_is_its_op_amp_plus_its_own_blocks():
    """An LDO's error amplifier is an op-amp template, wired as that template
    is except for its two inputs and its output."""
    for ldo in load_circuit_type("ldo")[1]:
        opamp = ldo.embeds
        assert opamp.name in ("one_stage_opamp", "two_stage_opamp_single_ended")
        assert ldo.slots[:len(opamp.slots)] == opamp.slots
        leading = ldo.connections[:len(opamp.connections)]
        assert [(c.slot, c.port) for c in leading] == [(c.slot, c.port) for c in opamp.connections]
        renamed = {o.net for o, c in zip(opamp.connections, leading) if o.net != c.net}
        assert renamed == {"in1", "in2", "out"}, ldo.name
        assert {c.net for c in leading if c.net in ("fb", "vref")} == {"fb", "vref"}


def test_a_builtin_template_is_found_whatever_its_circuit_type():
    for circuit_type in CIRCUIT_TYPE_FILES:
        first = load_circuit_type(circuit_type)[1][0]
        assert load_builtin_template(first.name) == first
    assert load_builtin_template("no_such_template") is None


def test_the_equivalent_op_amp_of_an_ldo_is_the_op_amp_it_embeds():
    """Built from the LDO's own variants, it is the op-amp circuit the
    synthesizer builds from the same variants."""
    ldo = synthesize({"topology": "ldo_one_stage_ea"}, circuit_type="ldo")[0]
    topology, opamp = equivalent_opamp(ldo)
    assert topology.name == "one_stage_opamp"
    assert opamp in synthesize({"topology": "one_stage_opamp"})


def test_an_ldo_with_an_inverter_based_input_has_an_equivalent_op_amp():
    """An opt-in input pair with no tail leaves the tail current pruned to its
    placeholder, which the op-amp template's filters accept again."""
    ldo = next(c for c in enumerate_circuits(*_ldo_template_and_modules(),
                                             {"include_unsupported": True})
               if c.variant_map["input_pair"].name == "inverter_based_input")
    topology, opamp = equivalent_opamp(ldo)
    assert topology.name == "one_stage_opamp"
    assert opamp.variant_map["tail_current"].name == "tail_current_absent"


def _ldo_template_and_modules():
    """The plain one-stage LDO template and the LDO modules.

    :returns: ``(template, modules)``, as ``enumerate_circuits`` takes them.
    """
    modules, topologies = load_circuit_type("ldo")
    return next(t for t in topologies if t.name == "ldo_one_stage_ea"), modules


def test_a_circuit_whose_template_embeds_nothing_has_no_equivalent_op_amp():
    opamp = synthesize({"topology": "one_stage_opamp"})[0]
    with pytest.raises(ValueError, match="'one_stage_opamp' embeds no op-amp template"):
        equivalent_opamp(opamp)
