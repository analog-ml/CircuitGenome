"""A sized sample-and-hold while it tracks: its switch held closed.

Three of the circuit's four metrics are about the track phase, and all come
from following the sized circuit with the time-stepping network
(:class:`~circuitgenome.sizer.network.transient.Network`).  The clock is held
where the switch conducts, the input is driven, and every transistor carries
the current the I–V table gives it at its own gate and drain voltages.

* **Tracking error.**  With the input held, the nodes settle
  (:meth:`~circuitgenome.sizer.network.transient.Network.settle`), and the
  error is how far the output rests from the input.  It is read at the
  bottom, the middle and the top of the input range.
* **Acquisition time.**  The input steps across the whole range, and the
  circuit is followed in time until the track phase ends.  The acquisition
  time is when the output has come to stay within ``settle_tol`` of where it
  ends (:func:`acquired_at`, which the bench reads its own waveform with),
  the slower of the step up and the step down.
* **Power.**  What the supply delivers at rest with the input mid-range.

Nothing here says which followers suit an input range.  A follower pushed
outside the range its input pair and its load can work in simply shows it: it
settles slowly and rests away from its input.

The reference current has no source in the network, which knows only
voltages; the ``ibias`` net is held at the gate voltage the bias generator's
reference device needs to carry ``ibias``, read from the same table.
"""
from __future__ import annotations

import numpy as np

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.iv_table import IvTable
from ..models import TechParams, TransistorSizing
from ..network.transient import SETTLE_MAX_MOVE_V, Network
from ..spice.waveform import settled_at
from .models import SampleHoldSpec

#: The nets held while the circuit tracks: the supply and ground first, as
#: the network asks, then the two clock phases, the input and the reference.
DRIVEN = ("vdd!", "gnd!", "clk", "clkb", "in", "ibias")
#: The held node and the output, as the template names them.
HOLD_NET, OUT_NET = "net_hold", "out"
#: The bias generator's reference device, a diode on the ``ibias`` net.
MASTER_REF = "mnref_bias_gen"
#: How long the input takes to cross the range in the acquisition step, in s.
STEP_EDGE_S = 1e-9
#: How many time steps the acquisition is followed in, over the track phase.
ACQUISITION_STEPS = 1500
#: The most halvings of one such step when it would move a node too far.
_MAX_HALVINGS = 6
#: The end of the track phase, as a fraction of it.  An output that comes
#: within the tolerance only there was still moving when the phase ended: it
#: has not settled.
LATE_FRACTION = 0.05


def acquired_at(time_s: np.ndarray, output_v: np.ndarray, spec: SampleHoldSpec) -> float | None:
    """How long into a track phase the output has settled.

    The prediction and the ngspice bench both read a track phase with this.

    :param time_s: the sample times in s, from the phase's start to its end.
    :param output_v: the output at those times, in V.
    :param spec: the sample-and-hold spec.
    :returns: the time in s from the phase's start after which the output
        stays within ``settle_tol`` of where it ends; ``None`` when that is
        in the last :data:`LATE_FRACTION` of the track phase.
    """
    settled = settled_at(time_s, output_v, float(output_v[-1]), spec.settle_tol)
    if settled is None or settled - time_s[0] > (1.0 - LATE_FRACTION) * spec.t_track:
        return None
    return float(settled - time_s[0])


class TrackingCircuit:
    """A sized sample-and-hold with its switch closed."""

    def __init__(self, circuit: SynthesizedCircuit, transistors: dict[str, TransistorSizing],
                 resistors: dict[str, float], compensation: dict[str, float], hold_f: float,
                 tech: TechParams, spec: SampleHoldSpec):
        """Read the sized circuit.

        :param circuit: a sample-and-hold circuit.
        :param transistors: every transistor's sizing, by ref.
        :param resistors: every resistor's value in Ω, by ref.
        :param compensation: the follower's own capacitors in F, by ref: a
            two-stage follower's compensation capacitor; empty for a
            one-stage one.
        :param hold_f: the hold capacitor in F.
        :param tech: the technology; it must have an I–V table.
        :param spec: the sample-and-hold spec.
        """
        iv = IvTable(tech.iv_table)
        self.spec = spec
        self._network = Network(circuit.devices, transistors, resistors, tech, iv, DRIVEN,
                                {HOLD_NET: hold_f, OUT_NET: spec.cl}, compensation)
        master = transistors[MASTER_REF]
        self._ibias_v = iv.diode_vgs("nmos", master.l_um, spec.ibias / master.w_um)
        self._out = self._network.nodes.index(OUT_NET)
        #: The nodes at rest with the input mid-range, and that settling's
        #: last step: where every other settling starts from.
        self._mid = self._network.settle(
            np.full(self._network.n_nodes, spec.vdd / 2.0), self._held(spec.vin_mid))

    def _held(self, vin: float) -> np.ndarray:
        """The driven nets' voltages with the switch closed and the input at
        ``vin``."""
        spec = self.spec
        return np.array([spec.vdd, spec.vss, spec.vdd, spec.vss, vin, self._ibias_v])

    def _at_rest(self, vin: float) -> np.ndarray:
        """The nodes' voltages at rest with the input held at ``vin``."""
        return self._network.settle(self._mid.x, self._held(vin)).x

    def tracking_error(self, vin: float) -> float:
        """How far the output rests from the input.

        :param vin: the input voltage in V.
        :returns: output − input, in V.
        """
        return float(self._at_rest(vin)[self._out]) - vin

    def supply_current(self) -> float:
        """The current drawn from the supply at rest, the input mid-range.

        :returns: the current in A.
        """
        return float(self._mid.supplied[DRIVEN.index("vdd!")])

    def step_response(self, v_from: float, v_to: float) -> tuple[np.ndarray, np.ndarray]:
        """The output while the input steps from one level to another.

        The circuit starts at rest on ``v_from`` and is followed for one
        track phase.  A time step that would move a node more than the
        network's settling limit is taken in halves.

        :param v_from: the input before the step, in V.
        :param v_to: the input after it, in V.
        :returns: ``(times in s from the step's start, output in V)``.
        """
        step_s = self.spec.t_track / ACQUISITION_STEPS
        x, held = self._at_rest(v_from), self._held(v_from)
        times, output = [0.0], [float(x[self._out])]
        for k in range(1, ACQUISITION_STEPS + 1):
            reached = min(k * step_s / STEP_EDGE_S, 1.0)
            target = self._held(v_from + (v_to - v_from) * reached)
            for halvings in range(_MAX_HALVINGS + 1):
                parts, moved, at, ok = 2 ** halvings, x, held, True
                for part in range(1, parts + 1):
                    to = held + (target - held) * part / parts
                    step = self._network.step(moved, at, to, step_s / parts)
                    if np.max(np.abs(step.x - moved)) > SETTLE_MAX_MOVE_V and \
                            halvings < _MAX_HALVINGS:
                        ok = False
                        break
                    moved, at = step.x, to
                if ok:
                    break
            x, held = moved, target
            times.append(k * step_s)
            output.append(float(x[self._out]))
        return np.array(times), np.array(output)

    def acquisition_time(self) -> float | None:
        """How long the output takes to settle after a full-range step.

        :returns: the time in s after which the output stays within
            ``settle_tol`` of where it ends the track phase
            (:func:`acquired_at`), the slower of the step up and the step
            down; ``None`` when either has not settled.
        """
        spec, slowest = self.spec, 0.0
        for v_from, v_to in ((spec.vin_min, spec.vin_max), (spec.vin_max, spec.vin_min)):
            settled = acquired_at(*self.step_response(v_from, v_to), spec)
            if settled is None:
                return None
            slowest = max(slowest, settled)
        return slowest
