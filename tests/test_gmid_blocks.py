"""Tests for the gm/Id structural view (circuitgenome/sizer/opamp/gmid/structure)
and the slot-map questions its sizing steps ask."""
from circuitgenome.sizer.opamp.gmid.structure import GmIdCircuitView
from circuitgenome.sizer.opamp.physics.structure.conventions import (
    is_fully_differential,
    is_signal_device,
    next_stage_signal_device,
)
from circuitgenome.sizer.opamp.physics.structure.recognition import (
    LoadKind,
    classify_load,
    has_cascode,
)
from circuitgenome.synthesizer.models import Device


def D(ref, t, **term):
    return Device(ref=ref, type=t, terminals=term)


def test_classify_load_kinds():
    mirror = [D("m1", "nmos", g="x", d="x", s="0"),   # diode-connected
              D("m2", "nmos", g="x", d="y", s="0")]
    cascode = [D("m1", "nmos", g="b1", d="n1", s="0"),
               D("m2", "nmos", g="b2", d="y", s="n1")]  # stacked: s == m1.d
    cs = [D("m1", "nmos", g="net_bias1", d="y", s="0")]
    res = [D("r1", "resistor", a="y", b="0")]
    assert classify_load(mirror, []) == LoadKind.MIRROR
    assert classify_load(cascode, []) == LoadKind.CASCODE
    assert classify_load(cs, []) == LoadKind.CURRENT_SOURCE
    assert classify_load([], res) == LoadKind.RESISTOR
    assert classify_load([], []) == LoadKind.NONE


def test_is_signal_device():
    assert is_signal_device(D("m", "pmos", g="in1", d="o", s="t"))
    assert not is_signal_device(D("m", "pmos", g="net_bias1", d="o", s="t"))
    assert not is_signal_device(D("m", "nmos", g="vdd!", d="o", s="0"))


def test_fully_differential_flag():
    assert is_fully_differential(
        {"input_pair": [], "second_stage_p": [], "second_stage_n": []})


def test_tail_is_cascode():
    """A plain single-device tail is not a cascode; a top device stacked on
    the bottom device's drain is (issue #145)."""
    assert not has_cascode([D("mt", "nmos", g="net_bias1", d="t", s="0")])
    assert has_cascode([D("mt_top", "nmos", g="net_bias2", d="t", s="tc"),
                        D("mt_bot", "nmos", g="net_bias1", d="tc", s="0")])
    # No tail devices at all (a resistor tail): nothing is stacked.
    assert not has_cascode([])


def test_default_construction_is_empty():
    """A ``GmIdCircuitView`` built with no arguments is the empty circuit."""
    view = GmIdCircuitView()
    assert view.slot_transistors == {} and view.cascode_refs == set()
    assert next_stage_signal_device(view.slot_transistors) is None


def test_next_stage_signal_device_gates_the_first_stage_output():
    """The second stage's signal device is the one gated by the first-stage output."""
    ss = [D("m1_ss", "nmos", g="o1", d="o2", s="vss!"),
          D("m2_ss", "pmos", g="net_bias1", d="o2", s="vdd!")]
    sig = next_stage_signal_device({"second_stage": ss})
    assert sig.ref == "m1_ss"
    assert sig.terminals["g"] == "o1"
