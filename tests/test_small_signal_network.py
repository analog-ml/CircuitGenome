"""A circuit's devices stamped into the node equations
(:mod:`circuitgenome.sizer.network.small_signal`)."""
import pytest

from circuitgenome.sizer.network.nodal import Network
from circuitgenome.sizer.network.small_signal import PLACEHOLDER_OHMS, stamp_devices
from circuitgenome.synthesizer.models import Device

#: A common-source stage: an NMOS with a resistor to the supply and a
#: capacitor on its output.
STAGE = [
    Device("m1", "nmos", {"d": "out", "g": "in", "s": "gnd!", "b": "gnd!"}),
    Device("r1", "resistor", {"t1": "vdd!", "t2": "out"}),
    Device("c1", "capacitor", {"p": "out", "m": "gnd!"}),
]
GM, GDS, R_OHM = 1e-3, 1e-5, 20e3
#: ``(gm, gds, gmb, Cgs, Cgd, Cdb)`` of the transistor.
PARAMS = {"m1": (GM, GDS, 0.0, 10e-15, 2e-15, 5e-15)}


def _network(resistors, capacitors, gate_nets=None) -> Network:
    """The stage's network with ``out`` its one node; ``in`` and the rails
    are held.

    :param resistors: resistor values by ref.
    :param capacitors: capacitor values by ref.
    :param gate_nets: gate net -> the net a gate on it reads instead.
    :returns: the network.
    """
    net = Network()
    net.node("out")
    stamp_devices(net, STAGE, PARAMS, resistors, capacitors, gate_nets)
    return net


def test_a_common_source_stage_has_its_textbook_gain():
    """``−gm`` into the resistor in parallel with the transistor's ``gds``."""
    gain = _network({"r1": R_OHM}, {}).solve(({"in": 1.0},))[0, 0]
    assert gain == pytest.approx(-GM / (GDS + 1 / R_OHM))


def test_an_unsized_resistor_takes_the_netlists_placeholder():
    gain = _network({}, {}).solve(({"in": 1.0},))[0, 0]
    assert gain == pytest.approx(-GM / (GDS + 1 / PLACEHOLDER_OHMS))


def test_only_a_sized_capacitor_is_added_beside_the_transistors_own():
    """The output carries the transistor's ``Cgd`` and ``Cdb``; the
    capacitor adds to them once it has a value."""
    own = _network({"r1": R_OHM}, {}).matrices()[1][0, 0]
    assert own == pytest.approx(2e-15 + 5e-15)
    assert _network({"r1": R_OHM}, {"c1": 1e-12}).matrices()[1][0, 0] == \
        pytest.approx(own + 1e-12)


def test_a_gate_can_be_moved_to_another_net_to_open_a_loop():
    """With the gate reading ``probe``, driving ``in`` does nothing and
    driving ``probe`` gives the stage's gain."""
    opened = _network({"r1": R_OHM}, {}, gate_nets={"in": "probe"})
    on_in, on_probe = opened.solve(({"in": 1.0}, {"probe": 1.0}))[0]
    assert on_in == pytest.approx(0.0)
    assert on_probe == pytest.approx(-GM / (GDS + 1 / R_OHM))
