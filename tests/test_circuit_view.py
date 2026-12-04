"""Tests for the structural view both sizers start from."""

from types import SimpleNamespace

from circuitgenome.sizer.opamp.physics.structure.circuit_view import (
    adoption_warnings,
    analyze_circuit,
)
from circuitgenome.synthesizer.models import Device


def test_no_warning_when_nothing_was_adopted():
    assert adoption_warnings([]) == []


def test_adoption_warning_names_every_device_and_its_slot():
    (w,) = adoption_warnings([("m2_load", "load"), ("m1_load", "load")])
    assert "2 MOSFET(s) unplaced" in w
    # refs are sorted so the advisory is stable across runs
    assert "m1_load, m2_load -> 'load'" in w
    assert "recognizer gap" in w


def test_adoption_warning_groups_by_slot():
    (w,) = adoption_warnings([("m1_load", "load"), ("m9_bias_gen", "bias_gen")])
    assert "m9_bias_gen -> 'bias_gen'" in w and "m1_load -> 'load'" in w
    assert w.index("bias_gen") < w.index("m1_load")  # slots sorted


def _recognised(slots):
    """Stand-ins for an FBR result and its topology that hold ``slots`` only.

    The topology declares nested Miller, which a ``third_stage`` slot needs.

    :param slots: Slot name -> the devices the recogniser placed in it.
    :returns: ``(fbr_result, topology)`` as :func:`analyze_circuit` reads them.
    """
    fbr_result = SimpleNamespace(
        slot_assignments={name: SimpleNamespace(structure=SimpleNamespace(devices=devices))
                          for name, devices in slots.items()},
        unassigned_structures=[], unrecognized_devices=[])
    topology = SimpleNamespace(name="stand_in",
                               config={"compensation_scheme": "nested_miller"},
                               slots=[SimpleNamespace(name=name) for name in slots])
    return fbr_result, topology


def _device(ref, device_type):
    """A device with a signal-driven gate, enough for the structural view."""
    return Device(ref=ref, type=device_type, terminals={"g": "net_signal"})


def test_devices_are_grouped_by_slot_and_type():
    m1, m2, m3 = (_device(ref, "nmos") for ref in ("m1", "m2", "m3"))
    m4 = _device("m4", "pmos")
    r1, c1 = _device("r1", "resistor"), _device("c1", "capacitor")
    view = analyze_circuit(*_recognised({
        "input_pair": [m1, m2], "load": [r1, m3, m4], "compensation": [c1]}))
    # A slot with no device of a kind is left out, not stored as an empty list.
    assert view.slot_transistors == {"input_pair": [m1, m2], "load": [m3, m4]}
    assert view.slot_resistors == {"load": [r1]}
    assert view.slot_capacitors == {"compensation": [c1]}


def test_shared_transistor_is_owned_by_the_higher_priority_slot():
    shared = _device("m1", "nmos")
    # bias_gen is listed first here, yet every stage slot outranks it, and a
    # slot the priority list does not name comes after all of them.
    view = analyze_circuit(*_recognised({
        "unlisted_slot": [shared], "bias_gen": [shared], "third_stage": [shared]}))
    assert view.all_transistors == {"m1": (shared, "third_stage")}
    view = analyze_circuit(*_recognised({"unlisted_slot": [shared], "bias_gen": [shared]}))
    assert view.all_transistors == {"m1": (shared, "bias_gen")}


def test_view_lists_every_mosfet_and_every_resistor_once():
    """``mosfets`` follows ``all_transistors``; a resistor the FBR placed in
    two slots is listed once."""
    from circuitgenome.sizer.opamp.physics.structure.circuit_view import CircuitView
    m1 = Device(ref="m1_load", type="nmos", terminals={"d": "a", "g": "a", "s": "gnd!"})
    m2 = Device(ref="m1_tail_current", type="pmos", terminals={"d": "t", "g": "b", "s": "vdd!"})
    r1 = Device(ref="r1_load", type="resistor", terminals={"t1": "a", "t2": "vdd!"})
    r2 = Device(ref="r1_bias_gen", type="resistor", terminals={"t1": "b", "t2": "gnd!"})
    view = CircuitView(
        all_transistors={m1.ref: (m1, "load"), m2.ref: (m2, "tail_current")},
        slot_resistors={"load": [r1], "bias_gen": [r2, r1]})
    assert view.mosfets == [m1, m2]
    assert view.resistors == [r1, r2]
