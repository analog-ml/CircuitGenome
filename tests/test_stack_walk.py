"""Tests for the one walk down a transistor stack (``physics/structure/recognition``)
that the gm/Id headroom, bias-rail and stage-interface steps share (#346)."""
from circuitgenome.sizer.physics.structure.recognition import (
    devices_by_drain,
    first_by_drain,
    stack_from,
)
from circuitgenome.synthesizer.models import Device


def _mos(ref, dtype, d, g, s):
    return Device(ref=ref, type=dtype, terminals={"d": d, "g": g, "s": s})


# A cascode current source: m2 stacked on m1, from net "top" down to ground.
_M1 = _mos("m1", "nmos", "mid", "b1", "gnd!")
_M2 = _mos("m2", "nmos", "top", "b2", "mid")
_P1 = _mos("p1", "pmos", "top", "b3", "vdd!")


def test_devices_by_drain_lists_every_mosfet_on_a_net():
    r = Device(ref="r1", type="resistor", terminals={"t1": "top", "t2": "vdd!"})
    assert devices_by_drain([_M1, _M2, _P1, r]) == {"mid": [_M1], "top": [_M2, _P1]}


def test_first_by_drain_keeps_one_device_per_net_of_the_asked_type():
    assert first_by_drain([_M1, _M2, _P1]) == {"mid": _M1, "top": _M2}
    assert first_by_drain([_M1, _M2, _P1], "pmos") == {"top": _P1}


def test_stack_from_walks_drain_to_source_down_to_the_rail():
    by_drain = first_by_drain([_M1, _M2, _P1], "nmos")
    assert list(stack_from("top", by_drain)) == [_M2, _M1]
    assert list(stack_from("mid", by_drain)) == [_M1]


def test_stack_from_stops_at_a_rail_a_dead_end_or_a_loop():
    by_drain = first_by_drain([_M1, _M2])
    assert list(stack_from("gnd!", by_drain)) == []          # already at a rail
    assert list(stack_from("nowhere", by_drain)) == []       # no device drains there
    assert list(stack_from(None, by_drain)) == []
    a = _mos("a", "nmos", "x", "g", "y")
    b = _mos("b", "nmos", "y", "g", "x")                     # a and b drain into each other
    assert list(stack_from("x", first_by_drain([a, b]))) == [a, b]
