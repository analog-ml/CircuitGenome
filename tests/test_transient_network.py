"""The time-stepping engine (``sizer/network/transient.py``, issue #459).

``Network`` follows a sized circuit's nodes in time from the I–V table.  A
comparator's decision and a ring's oscillation are followed with it; these
tests are on the engine itself, with an inverter.
"""
from __future__ import annotations

import numpy as np
import pytest

from circuitgenome.sizer import load_tech
from circuitgenome.sizer.devices.iv_table import IvTable
from circuitgenome.sizer.models import TransistorSizing
from circuitgenome.sizer.network.transient import Network
from circuitgenome.synthesizer.models import Device

TECH = load_tech("gf180mcu")
IV = IvTable(TECH.iv_table)
VDD, LOAD = 3.3, 20e-15


def _inverter() -> Network:
    """A minimum-length inverter, 2 µm over 1 µm, with a 20 fF load."""
    devices = [
        ("mp1", Device("mp1", "pmos", {"d": "out", "g": "in", "s": "vdd!", "b": "vdd!"})),
        ("mn1", Device("mn1", "nmos", {"d": "out", "g": "in", "s": "gnd!", "b": "gnd!"}))]
    sizes = {ref: TransistorSizing(ref=ref, w_um=w_um, l_um=0.28, ids_a=0.0, vgs_v=0.0,
                                   vds_sat_v=0.0)
             for ref, w_um in (("mp1", 2.0), ("mn1", 1.0))}
    return Network(devices, sizes, {}, TECH, IV, driven=("vdd!", "gnd!", "in"),
                   loads={"out": LOAD})


def _follow(network: Network, x: float, v_in: float, steps: int, step_s: float = 2e-12):
    """Hold the input and follow the output; return it and the supply's charge."""
    driven, charge = np.array([VDD, 0.0, v_in]), 0.0
    x = np.array([x])
    for _ in range(steps):
        x, _, _, supplied = network.step(x, driven, driven, step_s)
        charge += supplied[0] * step_s
    return x[0], charge


def test_the_nets_are_the_nodes_then_the_driven_nets():
    network = _inverter()
    assert network.nodes == ["out"] and network.refs == ["mp1", "mn1"]
    assert network.index == {"out": 0, "vdd!": 1, "gnd!": 2, "in": 3}


def test_an_inverter_swings_its_output_to_the_rail_its_input_is_not_at():
    network = _inverter()
    high, _ = _follow(network, 0.0, 0.0, 2000)
    low, _ = _follow(network, VDD, VDD, 2000)
    assert high == pytest.approx(VDD, abs=0.01) and low == pytest.approx(0.0, abs=0.01)


def test_the_supply_delivers_the_charge_the_output_node_takes():
    """Pulling the output up through the PMOS, the supply delivers the charge
    of every capacitor from the output to ground: the load, the NMOS's
    junction, and the PMOS's junction, which is discharged instead (it sits
    between the output and the supply)."""
    network = _inverter()
    _, charge = _follow(network, 0.0, 0.0, 2000)
    junction = TECH.nmos.cdb * 1.0
    assert charge == pytest.approx((LOAD + junction) * VDD, rel=0.02)


def test_the_currents_slopes_are_the_currents_own():
    """The step is implicit, so it needs each current's slope against its
    three nets and its threshold: they must match a finite difference."""
    network = _inverter()
    rng = np.random.default_rng(0)
    for _ in range(20):
        v = rng.uniform(0.3, 3.0, 4) + 0.0123              # off the table's grid lines
        v[1], v[2] = VDD, 0.0
        i, di_dvd, di_dvg, _di_dvs, _ = network.currents(v)
        for net, slope in ((0, di_dvd), (3, di_dvg)):       # the output, the input
            bumped = v.copy()
            bumped[net] += 1e-7
            assert (network.currents(bumped)[0] - i) / 1e-7 == \
                pytest.approx(slope, rel=1e-3, abs=1e-9)


def test_a_threshold_disturbance_is_followed_like_the_finite_difference():
    """How far a unit of the NMOS's threshold has moved the output, carried
    along the steps, against the output of a run that starts as the device's
    gate drive lowered by a small amount would."""
    network = _inverter()
    driven = np.array([VDD, 0.0, 1.2])
    x, moved = np.array([VDD]), np.zeros((1, 3))
    lowered = np.array([VDD, 0.0, 1.2 - 1e-4])
    y = np.array([VDD])
    for _ in range(100):
        x, _, moved, _ = network.step(x, driven, driven, 2e-12, moved, np.zeros(3))
        y, _, _, _ = network.step(y, lowered, lowered, 2e-12)
    # Lowering the input by 0.1 mV is a 0.1 mV higher threshold for the NMOS
    # and a 0.1 mV lower one for the PMOS.  The two runs' difference is only
    # a rough check: the table's interpolation has kinks, which a finite
    # difference stumbles over and the followed disturbance does not.
    assert (y[0] - x[0]) / 1e-4 == pytest.approx(moved[0, 2] - moved[0, 1], rel=0.1)
