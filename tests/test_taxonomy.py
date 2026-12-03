"""Tests for the structural questions answered from a slot map
(circuitgenome/sizer/physics/structure/conventions)."""
from circuitgenome.sizer.physics.structure.conventions import (
    OUTPUT_STAGE_ORDER,
    SECOND_STAGE_ORDER,
    first_present_devices,
    gain_stage_count,
    is_fully_differential,
    next_stage_signal_device,
)
from circuitgenome.synthesizer.models import Device


def D(ref, t, **term):
    return Device(ref=ref, type=t, terminals=term)


# A common-source gain stage: signal device gated by the first-stage output,
# loaded by a current source gated from a bias net.
def _stage(name, gate):
    return [D(f"m1_{name}", "nmos", g=gate, d=f"o_{name}", s="vss!"),
            D(f"m2_{name}", "pmos", g="net_bias1", d=f"o_{name}", s="vdd!")]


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
