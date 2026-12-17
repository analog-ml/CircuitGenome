"""Tests for the structural questions answered from a slot map
(circuitgenome/sizer/opamp/physics/structure/conventions)."""
from circuitgenome.sizer.opamp.physics.structure.conventions import (
    OUTPUT_STAGE_ORDER,
    SECOND_STAGE_ORDER,
    SECOND_STAGE_SLOTS,
    first_present_devices,
    gain_stage_count,
    is_fully_differential,
    next_stage_signal_device,
    sized_signal_device,
    stage_cascode,
    stage_output_net,
    third_stage_input_refs,
)
from circuitgenome.sizer import TransistorSizing
from circuitgenome.synthesizer.models import Device


def D(ref, t, **term):
    return Device(ref=ref, type=t, terminals=term)


# A common-source gain stage: signal device gated by the first-stage output,
# loaded by a current source gated from a bias net.
def _stage(name, gate):
    return [D(f"m1_{name}", "nmos", g=gate, d=f"o_{name}", s="vss!"),
            D(f"m2_{name}", "pmos", g="net_bias1", d=f"o_{name}", s="vdd!")]


# A cascoded common-source stage (#544): a cascode on the signal device and
# one on the load, each gated from its own bias net.
def _cascoded_stage(name, gate):
    return [D(f"m1_{name}", "nmos", g=gate, d=f"casn_{name}", s="vss!"),
            D(f"m2_{name}", "nmos", g="net_bias10", d=f"o_{name}", s=f"casn_{name}"),
            D(f"m3_{name}", "pmos", g="net_bias5", d=f"casp_{name}", s="vdd!"),
            D(f"m4_{name}", "pmos", g="net_bias11", d=f"o_{name}", s=f"casp_{name}")]


def test_gain_stage_count():
    assert gain_stage_count({"input_pair": []}) == 1
    assert gain_stage_count({"input_pair": [], "second_stage": []}) == 2
    assert gain_stage_count({"input_pair": [], "second_stage_p": []}) == 2
    assert gain_stage_count({"second_stage": [], "third_stage": []}) == 3
    assert gain_stage_count({"third_stage_n": []}) == 3


def test_a_follower_output_stage_is_not_a_gain_stage():
    assert gain_stage_count({"second_stage": [], "output_stage": []}) == 2


def test_is_fully_differential():
    assert not is_fully_differential({"input_pair": [], "second_stage": []})
    assert not is_fully_differential({"input_pair": [], "load": []})
    assert is_fully_differential({"second_stage_p": [], "second_stage_n": []})
    assert is_fully_differential({"third_stage_n": []})


def test_first_present_devices_prefers_the_single_ended_name():
    se, leg = _stage("se", "o1"), _stage("p", "o1")
    assert first_present_devices({"second_stage": se, "second_stage_p": leg},
                                 SECOND_STAGE_ORDER) == se
    assert first_present_devices({"second_stage_p": leg},
                                 SECOND_STAGE_ORDER) == leg
    assert first_present_devices({"second_stage": se}, OUTPUT_STAGE_ORDER) == []


def test_next_stage_signal_device_is_the_second_stage_one():
    slots = {"second_stage": _stage("ss", "o1"),
             "third_stage": _stage("ts", "o_ss")}
    sig = next_stage_signal_device(slots)
    assert sig.ref == "m1_ss" and sig.terminals["g"] == "o1"


def test_next_stage_signal_device_reads_the_p_leg_of_a_fd_circuit():
    slots = {"second_stage_p": _stage("p", "o1p"),
             "second_stage_n": _stage("n", "o1n")}
    assert next_stage_signal_device(slots).ref == "m1_p"


def test_next_stage_signal_device_is_none_on_a_one_stage_amplifier():
    assert next_stage_signal_device({"input_pair": [], "load": []}) is None


def _sizing(*refs):
    return {ref: TransistorSizing(ref, 1.0, 1.0, 1e-5, 0.6, 0.2) for ref in refs}


def test_sized_signal_device_is_the_first_sized_one_in_the_slots():
    """The stage's signal device with its sizing; a load device is passed
    over, and so is a signal device that has no sizing yet."""
    second = _stage("second_stage", "net_o1")
    all_transistors = {d.ref: (d, "second_stage") for d in second}
    signal, load = second
    found = sized_signal_device(all_transistors, _sizing(signal.ref, load.ref),
                                SECOND_STAGE_SLOTS)
    assert found == (signal, _sizing(signal.ref)[signal.ref])
    assert sized_signal_device(all_transistors, _sizing(load.ref),
                               SECOND_STAGE_SLOTS) is None
    assert sized_signal_device(all_transistors, _sizing(signal.ref),
                               {"input_pair"}) is None


def test_third_stage_input_refs_are_the_devices_a_second_stage_output_gates():
    """A non-inverting third stage has two signal devices; only the one gated
    by the second stage's output is its input (RNMC caps gm3 there)."""
    second = _stage("second_stage", "net_o1")
    third = [D("m1_third_stage", "nmos", g="o_second_stage", d="net_x", s="vss!"),
             D("m2_third_stage", "pmos", g="net_x", d="net_x", s="vdd!"),
             D("m3_third_stage", "pmos", g="net_x", d="out", s="vdd!")]
    all_transistors = {d.ref: (d, "second_stage") for d in second}
    all_transistors.update({d.ref: (d, "third_stage") for d in third})
    assert third_stage_input_refs(all_transistors) == ["m1_third_stage"]


def test_a_cascoded_second_stage_gates_the_third_stage_from_its_cascodes_drain():
    """The second stage's output is its cascode's drain, not the signal
    device's (#544): the RNMC search must still find the third stage's input."""
    second = _cascoded_stage("second_stage", "net_o1")
    third = [D("m1_third_stage", "nmos", g="o_second_stage", d="net_x", s="vss!"),
             D("m2_third_stage", "pmos", g="net_x", d="net_x", s="vdd!"),
             D("m3_third_stage", "pmos", g="net_x", d="out", s="vdd!")]
    all_transistors = {d.ref: (d, "second_stage") for d in second}
    all_transistors.update({d.ref: (d, "third_stage") for d in third})
    assert third_stage_input_refs(all_transistors) == ["m1_third_stage"]


def test_a_stages_cascode_is_the_same_type_device_on_the_signal_devices_drain():
    signal, cascode, load, load_cascode = _cascoded_stage("second_stage", "net_o1")
    devs = [signal, cascode, load, load_cascode]
    assert stage_cascode(signal, devs) is cascode
    assert stage_output_net(signal, devs) == "o_second_stage"
    # The load's cascode is not the signal device's, whatever the order.
    assert stage_cascode(signal, [load_cascode, load, signal]) is None


def test_a_plain_or_non_inverting_stage_has_no_cascode():
    """Its output net is the signal device's own drain: the output of a
    common-source stage, the mirror's diode node of a non-inverting one."""
    plain = _stage("second_stage", "net_o1")
    assert stage_cascode(plain[0], plain) is None
    assert stage_output_net(plain[0], plain) == "o_second_stage"
    mirror = [D("m1", "nmos", g="net_o1", d="net_x", s="vss!"),
              D("m2", "pmos", g="net_x", d="net_x", s="vdd!"),
              D("m3", "pmos", g="net_x", d="out", s="vdd!")]
    assert stage_output_net(mirror[0], mirror) == "net_x"
