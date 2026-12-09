"""Tests for the one walk down a transistor stack (``network/stacks``)
that the gm/Id headroom, bias-rail and stage-interface steps share (#346)."""
import pytest

from circuitgenome.sizer.models import TransistorSizing
from circuitgenome.sizer.network.stacks import (
    devices_by_drain,
    first_by_drain,
    stack_bound,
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


def _sz(ref, vgs, vdsat):
    return TransistorSizing(ref, 1.0, 1.0, 1e-6, vgs, vdsat)


def test_stack_bound_from_a_rail_adds_each_vdsat():
    """The cascode source above ground keeps ``top`` above both Vdsats; the
    PMOS source below vdd keeps it under ``vdd − Vdsat``."""
    sizing = {"m1": _sz("m1", 0.8, 0.2), "m2": _sz("m2", 0.8, 0.15),
              "p1": _sz("p1", -0.9, 0.25)}
    devs = [_M1, _M2, _P1]
    assert stack_bound("top", "nmos", devs, set(), sizing, 3.3, 0.0, 1.65) == \
        pytest.approx(0.35)
    assert stack_bound("top", "pmos", devs, set(), sizing, 3.3, 0.0, 1.65) == \
        pytest.approx(3.05)


def test_stack_bound_from_a_diode_set_cascode_gate():
    """A cascode whose gate a diode chain sets: its source sits one Vgs under
    that level, and the node above it one Vdsat higher."""
    diode = _mos("md", "nmos", "b2", "b2", "gnd!")
    sizing = {"m2": _sz("m2", 0.8, 0.15), "m1": _sz("m1", 0.8, 0.2),
              "md": _sz("md", 1.0, 0.2)}
    devs = [_M1, _M2, diode]
    assert stack_bound("top", "nmos", devs, set(), sizing, 3.3, 0.0, 1.65) == \
        pytest.approx(1.0 - 0.8 + 0.15)


def test_stack_bound_from_the_input_pair_reads_its_gate_level():
    """An input-pair device on the node: its source sits one Vgs from its
    gate's level, and the node must keep its Vdsat beyond that."""
    pair = _mos("mi", "pmos", "out", "in", "tail")
    sizing = {"mi": _sz("mi", -0.9, 0.2)}
    assert stack_bound("out", "pmos", [pair], {"mi"}, sizing, 3.3, 0.0, 1.2) == \
        pytest.approx(1.2 + 0.9 - 0.2)
    assert stack_bound("out", "nmos", [pair], {"mi"}, sizing, 3.3, 0.0, 1.2) is None
