"""Tests for cascode-aware output resistance and the CASCODE sizing role."""
import math

import pytest

from circuitgenome.sizer.physics.extract.rout import node_rout
from circuitgenome.sizer.physics.structure.recognition import cascode_device_refs
from circuitgenome.synthesizer.models import Device


class _FakeModel:
    """Constant gm / gds for deterministic rout arithmetic.

    ``gds_at`` maps a ``vds`` to a gds (a bias-aware read), ``gmb`` is the
    body transconductance at any ``vsb``; both are off by default.
    """
    def __init__(self, gm=1e-3, gds=1e-6, gds_at=None, gmb=0.0):
        self._gm, self._gds, self._gds_at, self._gmb = gm, gds, gds_at, gmb

    def gm(self, dtype, w, l, ids):
        return self._gm

    def gds(self, dtype, w, l, ids, vds=None):
        if vds is not None and self._gds_at:
            return self._gds_at(vds)
        return self._gds

    def gmb(self, dtype, w, l, ids, vsb):
        return self._gmb


class _Sz:
    def __init__(self):
        self.w_um = self.l_um = self.ids_a = 1.0


def D(ref, t, **term):
    return Device(ref=ref, type=t, terminals=term)


def test_cascode_device_refs():
    # mn_casc stacked on mn_bot (source == mn_bot.drain); a plain CS is not cascode.
    bot = D("mn_bot", "nmos", g="net_bias1", d="n1", s="0")
    casc = D("mn_casc", "nmos", g="net_bias2", d="out", s="n1")
    plain = D("mn_cs", "nmos", g="net_bias1", d="x", s="0")
    refs = cascode_device_refs({"load": [bot, casc, plain]})
    assert refs == {"mn_casc"}


def test_node_rout_cascode_boost():
    model = _FakeModel(gm=1e-3, gds=1e-6)   # ro = 1 MΩ, gm·ro = 1000
    sizing = {"mn_bot": _Sz(), "mn_casc": _Sz()}
    bot = D("mn_bot", "nmos", g="b1", d="n1", s="0")
    casc = D("mn_casc", "nmos", g="b2", d="out", s="n1")
    r = node_rout("out", [bot, casc], model, sizing)
    # ro·(1 + gm·ro) = 1e6·(1 + 1e-3·1e6) = 1.001 GΩ
    assert math.isclose(r, 1e6 * (1 + 1e-3 * 1e6), rel_tol=1e-9)


def test_node_rout_plain_is_ro():
    model = _FakeModel(gm=1e-3, gds=1e-6)
    sizing = {"m": _Sz()}
    d = D("m", "nmos", g="b", d="out", s="0")   # source on rail → just ro
    assert abs(node_rout("out", [d], model, sizing) - 1e6) < 1.0


def test_node_rout_parallel_and_tail_stop():
    model = _FakeModel(gm=1e-3, gds=1e-6)
    sizing = {"m_load": _Sz(), "m_ip": _Sz()}
    load = D("m_load", "nmos", g="b", d="out", s="0")          # ro = 1 MΩ
    ip = D("m_ip", "pmos", g="in", d="out", s="net_tail")      # tail = AC ground
    # With net_tail as a stop the input pair contributes ro (not a cascode boost),
    # so rout = 1 MΩ ∥ 1 MΩ = 500 kΩ.
    r = node_rout("out", [load, ip], model, sizing, frozenset({"net_tail"}))
    assert abs(r - 0.5e6) < 1.0


# --------------------------------------------------------------------------- #
# Source degeneration boosts ro the same way a cascode does (issue #226)
# --------------------------------------------------------------------------- #
def test_node_rout_degeneration_boost():
    """A sized degeneration R raises the pair's own ro by 1 + gm·R."""
    model = _FakeModel(gm=1e-3, gds=1e-6)                       # ro = 1 MΩ
    sizing = {"m_ip": _Sz()}
    ip = D("m_ip", "pmos", g="in", d="out", s="s1")
    # gm·R = 1e-3 · 500 = 0.5, the default degeneration_factor.
    r = node_rout("out", [ip], model, sizing, frozenset({"net_tail"}), {"s1": 500.0})
    assert math.isclose(r, 1e6 * 1.5, rel_tol=1e-9)


def test_degeneration_outranks_the_ac_ground_stop():
    """`stop` pins the pair's *source*; with degeneration the ground is one
    resistor further down, so the boost must win over the stop shortcut.

    Before #226 the stop branch returned a bare ro here and the load-diluted
    boost the same resistor produces was lost, so `gain_db` carried the full
    1/(1+gm·R) derate with none of the ro it buys back.
    """
    model = _FakeModel(gm=1e-3, gds=1e-6)
    sizing = {"m_load": _Sz(), "m_ip": _Sz()}
    load = D("m_load", "nmos", g="b", d="out", s="0")            # ro = 1 MΩ
    ip = D("m_ip", "pmos", g="in", d="out", s="s1")
    devs, stop = [load, ip], frozenset({"s1"})
    assert node_rout("out", devs, model, sizing, stop) == pytest.approx(0.5e6)
    boosted = node_rout("out", devs, model, sizing, stop, {"s1": 500.0})
    assert boosted == pytest.approx(1.0 / (1.0 / 1e6 + 1.0 / 1.5e6))


def test_degeneration_boost_only_lifts_its_own_leg():
    """r1 sits on one leg; the other pair device keeps its bare ro."""
    model = _FakeModel(gm=1e-3, gds=1e-6)
    sizing = {"m_a": _Sz(), "m_b": _Sz()}
    a = D("m_a", "pmos", g="in1", d="out", s="s1")
    b = D("m_b", "pmos", g="in2", d="out", s="s2")
    r = node_rout("out", [a, b], model, sizing, frozenset(), {"s1": 500.0})
    assert r == pytest.approx(1.0 / (1.0 / 1.5e6 + 1.0 / 1e6))


# --------------------------------------------------------------------------- #
# Folded cascode: two drains meet below the cascode (issue #240)
# --------------------------------------------------------------------------- #
def test_folded_cascode_boost_sees_every_drain_on_the_folding_node():
    """The PMOS cascode sources from the folding node, where the NMOS pair and
    the PMOS current source both drain -- both sit below it, in parallel.

    Before #240 the walk kept only the first drain on the net.  That is the
    pair, listed first as the netlists list it, and being the opposite type it
    gave the cascode no boost at all: a bare ``ro`` where ``gm·ro·(ro ∥ ro)``
    belongs, ~30 dB of gain on every folded-cascode design.
    """
    model = _FakeModel(gm=1e-3, gds=1e-6)                       # ro = 1 MΩ
    ip = D("m_ip", "nmos", g="in", d="fold", s="net_tail")
    src = D("m_src", "pmos", g="b1", d="fold", s="vdd!")
    casc = D("m_casc", "pmos", g="b2", d="out", s="fold")
    sizing = {d.ref: _Sz() for d in (ip, src, casc)}
    r = node_rout("out", [ip, src, casc], model, sizing, frozenset({"net_tail"}))
    # ro·(1 + gm·(ro ∥ ro)) = 1e6·(1 + 1e-3·0.5e6) = 501 MΩ
    assert math.isclose(r, 1e6 * (1 + 1e-3 * 0.5e6), rel_tol=1e-9)


# --------------------------------------------------------------------------- #
# Quiescent node levels: each device read at its own bias (issue #273)
# --------------------------------------------------------------------------- #
def _stack():
    bot = D("mn_bot", "nmos", g="b1", d="n1", s="0", b="0")
    casc = D("mn_casc", "nmos", g="b2", d="out", s="n1", b="0")
    return bot, casc, {"mn_bot": _Sz(), "mn_casc": _Sz()}


def test_levels_read_the_device_under_the_cascode_at_its_own_vds():
    """The bottom device sits at Vds = V(n1); its gds there sets R_source."""
    bot, casc, sizing = _stack()
    # 4x the gds at 0.3 V (the knee), the plain 1 µS elsewhere.
    model = _FakeModel(gm=1e-3, gds=1e-6, gds_at=lambda v: 4e-6 if v < 0.5 else 1e-6)
    levels = {"0": 0.0, "n1": 0.3, "out": 1.65}
    r = node_rout("out", [bot, casc], model, sizing, levels=levels)
    # ro_casc·(1 + gm·ro_bot) = 1e6·(1 + 1e-3·0.25e6)
    assert math.isclose(r, 1e6 * (1 + 1e-3 * 0.25e6), rel_tol=1e-9)
    # Without levels both read the plain gds: the pre-#273 1.001 GΩ.
    assert math.isclose(node_rout("out", [bot, casc], model, sizing),
                        1e6 * (1 + 1e-3 * 1e6), rel_tol=1e-9)


def test_levels_add_gmb_to_a_cascode_riding_off_its_bulk():
    bot, casc, sizing = _stack()
    model = _FakeModel(gm=1e-3, gds=1e-6, gmb=0.3e-3)
    levels = {"0": 0.0, "n1": 0.3}            # out unknown: plain gds there
    r = node_rout("out", [bot, casc], model, sizing, levels=levels)
    assert math.isclose(r, 1e6 * (1 + 1.3e-3 * 1e6), rel_tol=1e-9)


def test_levels_add_no_gmb_when_bulk_is_the_source():
    """A device with its bulk tied to its own source has no body modulation."""
    bot = D("mn_bot", "nmos", g="b1", d="n1", s="0", b="0")
    casc = D("mn_casc", "nmos", g="b2", d="out", s="n1", b="n1")
    sizing = {"mn_bot": _Sz(), "mn_casc": _Sz()}
    model = _FakeModel(gm=1e-3, gds=1e-6, gmb=0.3e-3)
    r = node_rout("out", [bot, casc], model, sizing, levels={"0": 0.0, "n1": 0.3})
    assert math.isclose(r, 1e6 * (1 + 1e-3 * 1e6), rel_tol=1e-9)
