"""The nodal network's named nets, held nets, stimuli and transistor stamp
(issue #339): what the single-ended rejection solve and the CMFB coupling
build their equations from."""
import math

import numpy as np
import pytest

from circuitgenome.sizer.network import frequency_response
from circuitgenome.sizer.network.nodal import Network


def test_a_named_node_is_addressed_by_its_net_name():
    net = Network()
    first, out = net.node(), net.node("out")
    net.conductance("out", first, 2e-3)
    assert (first, out) == (0, 1)
    assert net.named == {"out": 1}
    G, _, _ = net.matrices()
    assert G.tolist() == [[2e-3, -2e-3], [-2e-3, 2e-3]]


def test_a_held_net_has_no_equation_and_is_ground_by_default():
    """``vdd!`` was never made a node: it gets no row or column, and without
    a stimulus the current through the resistor to it adds nothing to ``b``."""
    net = Network()
    net.node("out")
    net.conductance("vdd!", "out", 1e-4)
    net.conductance("out", None, 1e-4)
    G, C, b = net.matrices()
    assert (G.tolist(), C.tolist(), b.tolist()) == ([[2e-4]], [[0.0]], [0.0])


def test_a_stimulus_drives_a_held_net_through_the_right_hand_side():
    """Two equal resistors from ``vdd!`` and from ground: the node sits at
    half of whatever ``vdd!`` is driven to."""
    net = Network()
    net.node("mid")
    net.conductance("vdd!", "mid", 1e-4)
    net.conductance("mid", "gnd!", 1e-4)
    _, _, b = net.matrices(({"vdd!": 2.0},))
    assert b.tolist() == [[2e-4]]
    assert net.solve(({"vdd!": 2.0},))[0].tolist() == pytest.approx([1.0])


def test_several_stimuli_solve_at_once():
    """One column per stimulus; a held net a stimulus leaves out is at 0 V."""
    net = Network()
    net.node("mid")
    net.conductance("a", "mid", 3e-4)
    net.conductance("b", "mid", 1e-4)
    v = net.solve(({"a": 1.0}, {"b": 1.0}, {"a": 1.0, "b": 1.0}, {}))
    assert v.shape == (1, 4)
    assert v[0].tolist() == pytest.approx([0.75, 0.25, 1.0, 0.0])


def test_the_transistor_stamp_leaves_the_drain_and_enters_the_source():
    """Each term writes ``+x`` at (d, ctrl) and (s, s), ``−x`` at (d, s) and
    (s, ctrl): every column of the drain and source rows sums to zero, the
    current that leaves one enters the other."""
    net = Network()
    d, g, s, b = (net.node(n) for n in ("d", "g", "s", "b"))
    gm, gds, gmb = 1e-3, 1e-5, 2e-4
    net.mosfet("d", "g", "s", gm, gds, b="b", gmb=gmb)
    G, _, _ = net.matrices()
    assert G[d].tolist() == [gds, gm, -(gm + gds + gmb), gmb]
    assert G[s].tolist() == [-gds, -gm, gm + gds + gmb, -gmb]
    assert G[g].tolist() == G[b].tolist() == [0.0] * 4


def test_the_transistor_stamp_without_a_body_term():
    net = Network()
    d, g, s = (net.node(n) for n in ("d", "g", "s"))
    net.mosfet(d, g, s, 1e-3, 1e-5)
    G, _, _ = net.matrices()
    assert G[d].tolist() == [1e-5, 1e-3, -(1e-3 + 1e-5)]


def test_a_source_follower_reads_its_textbook_gain():
    """Drain on ``vdd!``, source on a node with a conductance to ground: the
    follower's gain is gm/(gm + gds + gmb + g), and its supply gain
    gds/(gm + gds + gmb + g)."""
    gm, gds, gmb, g = 1e-3, 1e-5, 2e-4, 1e-4
    net = Network()
    net.node("out")
    net.mosfet("vdd!", "in", "out", gm, gds, b="gnd!", gmb=gmb)
    net.conductance("out", "gnd!", g)
    total = gm + gds + gmb + g
    assert net.solve(({"in": 1.0}, {"vdd!": 1.0}))[0].tolist() == pytest.approx(
        [gm / total, gds / total])


def test_a_stimulus_through_a_capacitor_grows_with_frequency():
    """A capacitor from a driven net and a resistor to ground: a first-order
    high-pass.  Nothing comes through at DC, half the power at the corner
    ``1/(R·C)``, everything far above it."""
    net = Network()
    out = net.node("out")
    net.cap("in", "out", 1e-9)
    net.conductance("out", None, 1e-3)
    drive = ({"in": 1.0},)
    G, C, b = net.matrices(drive)
    b_c = net.capacitive_stimulus(drive)
    assert (b.tolist(), b_c.tolist()) == ([[0.0]], [[1e-9]])
    corner = 1e-3 / 1e-9
    response = frequency_response.driven_response(
        G, C, b[:, 0], b_c[:, 0], out, np.array([corner / 1e3, corner, corner * 1e3]))
    assert np.abs(response) == pytest.approx([1e-3, 1 / math.sqrt(2), 1.0], rel=1e-3)


def test_a_capacitor_between_two_nodes_is_no_stimulus():
    net = Network()
    a, b = net.node("a"), net.node("b")
    net.cap("a", "b", 1e-9)
    net.cap("a", None, 1e-9)
    net.conductance("in", "a", 1e-3)
    assert net.capacitive_stimulus(({"in": 1.0},)).tolist() == [[0.0], [0.0]]
    assert (a, b) == (0, 1)


def test_a_singular_network_raises():
    net = Network()
    net.node("floating")
    net.mosfet("floating", "in", "gnd!", 1e-3, 0.0)
    with pytest.raises(np.linalg.LinAlgError):
        net.solve(({"in": 1.0},))


def test_docs_open_loop_model_named_nets():
    """The common-source example in ``docs/theory/open_loop_model.rst``."""
    net = Network()
    net.node("out")
    net.mosfet("out", "in", "gnd!", 1e-3, 10e-6)
    net.conductance("vdd!", "out", 1 / 10e3)
    stimuli = ({"in": 1.0}, {"vdd!": 1.0})
    G, _, b = net.matrices(stimuli)
    assert (G * 1e6)[0].tolist() == pytest.approx([110.0])
    assert (b * 1e6)[0].tolist() == pytest.approx([-1000.0, 100.0])
    assert net.solve(stimuli)[0].tolist() == pytest.approx([-9.091, 0.9091], rel=1e-4)
    assert -1e-3 / (10e-6 + 1 / 10e3) == pytest.approx(-9.091, rel=1e-4)


# --- a loop's one phase margin ------------------------------------------------

def _two_pole_loop(gm1: float, g1: float = 1e-5, c1: float = 1e-9,
                   g2: float = 1e-3, c2: float = 1e-9):
    """Two gain stages in a row, driven from a held net ``in``: poles at
    ``g1/c1`` and ``g2/c2``, DC gain ``(gm1/g1)·(1e-3/g2)``.

    :returns: ``(G, C, b, out)`` for
        :func:`~circuitgenome.sizer.network.frequency_response.worst_phase_margin`.
    """
    net = Network()
    a, out = net.node("a"), net.node("out")
    net.vccs(a, "in", gm1)
    net.conductance(a, None, g1)
    net.cap(a, None, c1)
    net.vccs(out, "a", 1e-3)
    net.conductance(out, None, g2)
    net.cap(out, None, c2)
    G, C, b = net.matrices(({"in": 1.0},))
    return G, C, b[:, 0], out


def test_worst_phase_margin_of_a_two_pole_loop():
    """A gain of 100 with poles at 1e4 and 1e6 rad/s crosses 0 dB where
    ``100 = √(1+(ω/1e4)²)·√(1+(ω/1e6)²)``, and the margin is what the two
    poles leave of 180° there."""
    margin, crossover_hz = frequency_response.worst_phase_margin(
        *_two_pole_loop(1e-3), dc_gain=100.0)
    lo, hi = 1e4, 1e7
    for _ in range(200):
        w = math.sqrt(lo * hi)
        if math.hypot(1, w / 1e4) * math.hypot(1, w / 1e6) < 100.0:
            lo = w
        else:
            hi = w
    assert crossover_hz == pytest.approx(w / (2 * math.pi), rel=1e-6)
    assert margin == pytest.approx(
        180.0 - math.degrees(math.atan(w / 1e4) + math.atan(w / 1e6)), abs=1e-3)


def test_a_loop_whose_gain_never_reaches_one_has_no_margin():
    assert frequency_response.worst_phase_margin(
        *_two_pole_loop(1e-6), dc_gain=0.1) == (None, None)


def test_a_loop_with_a_right_half_plane_pole_has_zero_margin():
    """A negative conductance on the first node puts its pole in the right
    half-plane; the gain still crosses 0 dB, and the margin is reported as
    zero."""
    margin, crossover_hz = frequency_response.worst_phase_margin(
        *_two_pole_loop(1e-3, g1=-1e-5), dc_gain=100.0)
    assert margin == 0.0 and crossover_hz > 0
