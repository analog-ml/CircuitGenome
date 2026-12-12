"""A sized ring, followed until it oscillates steadily.

The closed form of :mod:`~circuitgenome.sizer.vco.ring` has every stage
switch the moment its input crosses half the supply, on one constant
current.  A current-starved stage does not: its inverter and its starving
device are in series, and while the input is between the rails both the
pull-up and the pull-down branch conduct.  The output only moves on the
difference between them, so each edge starts late and slowly, and the ring
runs at about two thirds of the closed form's frequency.

:class:`FollowedRing` follows the ring instead, as a
:class:`~circuitgenome.sizer.network.transient.Network`: every node's
voltage is moved forward in small steps, with every transistor passing the
current the I–V table gives it at its present voltages.  The ring starts with
its nodes alternately at the two rails and runs until the output has crossed
half the supply, upwards, :data:`CYCLES` times.  The last
:data:`READ_CYCLES` periods are read:

* **the frequency**, from the time between the first and the last of those
  crossings;
* **the power**, the supply's current averaged over the same whole periods,
  times ``vdd``.  It counts the current that flows straight through a stage
  while both its branches conduct, which the closed form leaves out;
* **the swing**: the output must come within :data:`SWING_BAND` of both
  rails.  A ring that does not has no frequency: the bench would list it as
  not oscillating (:mod:`~circuitgenome.sizer.vco.verify`).

:doc:`/theory/vco_sizing` says what the model leaves out.
"""
from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.iv_table import IvTable
from ..models import TechParams, TransistorSizing
from ..network.transient import Network

#: The nets the bench drives: the two rails and the control voltage.
SUPPLY, GROUND, CONTROL = "vdd!", "gnd!", "vctrl"
#: The net the oscillation is read from, loaded with ``cl``.
OUTPUT = "out"
#: The prefix of the ring's own nodes, one per stage.
RING_NODE = "net_n"

#: Time steps per period of the frequency the caller expects.
STEPS_PER_PERIOD = 200
#: How many upward crossings of half the supply the ring is followed for,
#: and how many periods, at the end, are read: the first ones are start-up.
CYCLES, READ_CYCLES = 6, 3
#: How many periods of the expected frequency the ring is followed for at
#: most: a ring that has not crossed :data:`CYCLES` times by then is stuck.
MAX_PERIODS = 20
#: How close to each rail, as a fraction of ``vdd``, the output must swing.
#: The bench asks for a third of this (:data:`~.verify.SWING_BAND`).  The
#: model reads a fast ring's swing up to 0.4 V short of ngspice's, and only
#: has to tell a ring that stays far from a rail.
SWING_BAND = 0.3


@dataclass(frozen=True)
class Oscillation:
    """What a followed ring does at one control voltage and supply.

    :param frequency_hz: the frequency in Hz; ``None`` when the output does
        not swing rail to rail.
    :param power_w: the power drawn from the supply in W; ``None`` with no
        frequency.
    """
    frequency_hz: float | None
    power_w: float | None


class FollowedRing:
    """One sized ring, ready to be followed at any control voltage."""

    def __init__(self, circuit: SynthesizedCircuit, transistors: dict[str, TransistorSizing],
                 tech: TechParams, iv: IvTable, cl: float):
        """Read the sized ring's devices and nodes.

        :param circuit: the VCO.
        :param transistors: every transistor's sizing, by ref.
        :param tech: the technology.
        :param iv: the technology's I–V table.
        :param cl: the load on the output in F.
        """
        self._network = network = Network(circuit.devices, transistors, {}, tech, iv,
                                          driven=(SUPPLY, GROUND, CONTROL), loads={OUTPUT: cl})
        self._output = network.index[OUTPUT]
        ring = sorted((net for net in network.nodes if net.startswith(RING_NODE)),
                      key=lambda net: int(net[len(RING_NODE):]))
        #: Every other ring node starts at the supply: off balance, as a
        #: ring in mid-oscillation is.
        self._starts_high = [network.index[net] for net in ring[1::2]]

    def oscillate(self, vctrl: float, vdd: float, expected_hz: float) -> Oscillation:
        """Follow the ring at one control voltage and supply.

        :param vctrl: the control voltage in V.
        :param vdd: the supply in V.
        :param expected_hz: about the frequency it will run at; it sets the
            time step and how long a stuck ring is waited for.
        :returns: its frequency and power there.
        """
        network, output = self._network, self._output
        step_s = 1.0 / (expected_hz * STEPS_PER_PERIOD)
        driven = np.array([vdd, 0.0, vctrl])
        x = np.zeros(network.n_nodes)
        x[self._starts_high] = vdd
        crossings: list[float] = []
        # What is read once the start-up is over: the output's extremes and
        # the charge the supply delivered.
        low = high = charge = 0.0
        for k in range(STEPS_PER_PERIOD * MAX_PERIODS):
            before = x[output]
            x, _, _, supplied = network.step(x, driven, driven, step_s)
            if len(crossings) >= CYCLES - READ_CYCLES:
                low, high = min(low, x[output]), max(high, x[output])
                charge += supplied[0] * step_s
            if before < vdd / 2.0 <= x[output]:
                inside = (vdd / 2.0 - before) / (x[output] - before)
                crossings.append((k + inside) * step_s)
                if len(crossings) == CYCLES - READ_CYCLES:
                    # The read window opens here, part-way through this step.
                    low = high = x[output]
                    charge = supplied[0] * step_s * (1.0 - inside)
                elif len(crossings) == CYCLES:
                    charge -= supplied[0] * step_s * (1.0 - inside)
                    break
        else:
            return Oscillation(None, None)
        if low > SWING_BAND * vdd or high < (1.0 - SWING_BAND) * vdd:
            return Oscillation(None, None)
        read_s = crossings[-1] - crossings[-1 - READ_CYCLES]
        return Oscillation(READ_CYCLES / read_s, vdd * charge / read_s)
