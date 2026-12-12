"""One decision of a sized comparator, followed through the clock edge.

The sizing rules (:mod:`~circuitgenome.sizer.comparator.sizer`) size every
device for a current.  The sized comparator does not have to carry that
current.  A tail switch the rules want narrower than the technology's minimum
width is built at the minimum width, and then passes several times the
current it was sized for.  What it really passes also changes through the
decision: the clock takes time to rise, the tail node has to be pulled to its
rail first, and the current falls again as the input pair's drains run out of
voltage.

So the decision delay and the offset are not worked out from one current.
:class:`Decision` follows the decision itself, with the sized comparator as a
:class:`~circuitgenome.sizer.network.transient.Network`: every node's
voltage is moved forward in steps of :data:`STEP_S`, with every transistor
passing the current the I–V table gives it at its present gate and drain
voltages.  ``cl`` loads each output.

A decision is run in two parts:

1. **The reset.**  Every node starts at the rail a finished decision leaves
   the internal nodes at, and the comparator is held in reset for half a
   clock period.  The state it ends in is where the decision starts.  The
   two sides are kept equal throughout, so the model has no memory of the
   previous decision.
2. **The decision.**  The clock's evaluation edge then ramps over the spec's
   ``t_rise``, with the input ``overdrive_v`` apart, until the outputs are
   ``vdd/2`` apart.

Three things are read from it:

* **The delay** (:meth:`Decision.delay`), from the clock's edge at 50 % until
  the outputs are ``vdd/2`` apart: the bench's definition.
* **The current a clocked switch really passes**
  (:meth:`Decision.peak_current`): the most it carries during the decision.
  The closed-form models read this in place of the rules' current.
* **The offset** (:meth:`Decision.offset_sigma`).  The decision above is
  followed on to the end of its clock phase, then a reset from that decided
  state, and then a decision with no input at all, from that reset's state
  with its two sides made equal, so that they stay balanced.  Alongside the
  voltages, the reset and the balanced decision carry how far a small
  disturbance would have moved each node by now: one disturbance for the
  input, and one for each transistor's threshold.  Each step moves those
  with the same slopes that move the voltages.  At the decision time, how far
  a transistor's threshold has moved the outputs apart, against how far the
  input has, is how much of that transistor's threshold error appears at the
  input: its *weight*.  The offset is the root sum of squares of every
  transistor's weight times its threshold spread.

:doc:`/theory/comparator_sizing` says what the model leaves out, and what
that costs.
"""
from __future__ import annotations

import math
import re

import numpy as np

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.device_model import mosfet_params
from ..devices.iv_table import IvTable
from ..models import TechParams, TransistorSizing
from ..network.transient import Network
from .models import ComparatorSpec

#: The nets the bench drives: the two rails, the two clocks and the inputs.
SUPPLY, GROUND = "vdd!", "gnd!"
CLOCK, INVERTED_CLOCK = "clk", "clkb"
INPUTS = ("inp", "inn")
#: The nets the decision is read from, each loaded with ``cl``.
OUTPUTS = ("outp", "outn")

#: The time step of the decision, in s: a few percent of the time constants
#: a comparator regenerates with.
STEP_S = 2e-12
#: Each step of the reset is this many times the one before, starting at
#: :data:`STEP_S`: the reset settles, so its late steps can be long.
RESET_STEP_GROWTH = 1.1
#: How long a decision is followed before it is given up, as a multiple of
#: ``delay_max_s``: a comparator that slow misses the bound by any margin,
#: and at a slow clock the evaluation phase is far longer than that.
GIVE_UP = 2.0


class Decision:
    """One sized comparator, ready to be followed through a decision."""

    def __init__(self, circuit: SynthesizedCircuit, transistors: dict[str, TransistorSizing],
                 resistors: dict[str, float], tech: TechParams, spec: ComparatorSpec,
                 iv: IvTable, evaluates_high: bool):
        """Read the sized comparator's devices and nodes.

        :param circuit: the comparator.
        :param transistors: every transistor's sizing, by ref.
        :param resistors: every resistor's value in Ω, by ref.
        :param tech: the technology; its ``cox``, ``cdb``, body-effect and
            mismatch coefficients.
        :param spec: the comparator spec.
        :param iv: the technology's I–V table.
        :param evaluates_high: whether the comparator decides while ``clk`` is
            high (an NMOS-input one) or low.
        """
        self.spec, self.evaluates_high = spec, evaluates_high
        self._network = network = Network(
            circuit.devices, transistors, resistors, tech, iv,
            driven=(SUPPLY, GROUND, CLOCK, INVERTED_CLOCK, *INPUTS),
            loads=dict.fromkeys(OUTPUTS, spec.cl))
        self.refs, self.nodes, index = network.refs, network.nodes, network.index
        self._n_nodes = network.n_nodes
        self._outputs = [index[net] for net in OUTPUTS]
        # A unit of input moves the two input nets half each, opposite ways.
        self._input = np.zeros(len(index) - self._n_nodes)
        self._input[[index[net] - self._n_nodes for net in INPUTS]] = 0.5, -0.5
        devices = dict(circuit.devices)
        # One threshold's spread, per transistor: a pair's difference has √2 of it.
        self._sigma_vth = np.array([
            mosfet_params(tech, devices[ref].type).mismatch.sigma_delta_vth(
                transistors[ref].w_um, transistors[ref].l_um) / math.sqrt(2.0)
            for ref in self.refs])

        # Each node's mirror image on the other side: the nets two twin
        # devices join at the same terminal.  A twin's ref has the other
        # digit: m1/m2, m3/m4.
        twin = {"1": "2", "2": "1", "3": "4", "4": "3"}
        self._mirror = np.arange(self._n_nodes)
        for ref, dev in circuit.devices:
            other = devices.get(re.sub(r"\d", lambda digit: twin[digit.group()], ref, count=1))
            if other is not None:
                for name, net in dev.terminals.items():
                    if index[net] < self._n_nodes:
                        self._mirror[index[net]] = index[other.terminals[name]]

        self._nominal: dict | None = None

    # --------------------------------------------------------------- time --

    def _driven(self, clock_fraction: float, input_v: float) -> np.ndarray:
        """The driven nets' voltages.

        :param clock_fraction: how far the clock is from its reset level (0)
            to its evaluation level (1).
        :param input_v: the input ``inp − inn`` in V.
        :returns: the two rails, the two clocks and the two inputs.
        """
        spec = self.spec
        level = clock_fraction if self.evaluates_high else 1.0 - clock_fraction
        return np.array([spec.vdd, spec.vss, level * spec.vdd, (1.0 - level) * spec.vdd,
                         spec.vcm + input_v / 2.0, spec.vcm - input_v / 2.0])

    def _reset(self, x: np.ndarray, moved: np.ndarray | None = None):
        """Hold the comparator in reset for half a clock period.

        :param x: the nodes' voltages at the start.
        :param moved: how far a unit of each disturbance has moved the nodes
            at the start, to follow them through the reset; ``None`` to keep
            the two sides equal instead, as a reset with no memory of the
            last decision leaves them.
        :returns: ``(x, moved)`` at the end of the reset.
        """
        driven = self._driven(0.0, 0.0)
        elapsed, step_s = 0.0, STEP_S
        while elapsed < self.spec.half_period:
            x, _, moved, _ = self._network.step(x, driven, driven, step_s, moved, self._input)
            if moved is None:
                x = (x + x[self._mirror]) / 2.0
            elapsed += step_s
            step_s *= RESET_STEP_GROWTH
        return x, moved

    def _decision(self, x: np.ndarray, input_v: float, stop_s: float | None,
                  moved: np.ndarray | None = None):
        """Follow one decision from a reset state.

        :param x: the nodes' voltages at the end of the reset.
        :param input_v: the input ``inp − inn`` in V.
        :param stop_s: how long to follow the decision for, in s after the
            start of the clock's edge; ``None`` to follow it to the end of
            the evaluation phase, in ever longer steps once the outputs are
            ``vdd/2`` apart, or to give it up when they are not after
            :data:`GIVE_UP` times ``delay_max_s``.
        :param moved: how far a unit of each disturbance has moved the nodes
            at the start, to follow them; ``None`` not to.
        :returns: ``(split_s, peak, x, moved)``: when the outputs were
            ``vdd/2`` apart, in s after the start of the edge (``None`` if
            they never were); the most each transistor carried until then, in
            A; and the nodes' voltages and ``moved`` at the end.
        """
        spec = self.spec
        peak, elapsed, split_s, step_s = np.zeros(len(self.refs)), 0.0, None, STEP_S
        end_s = stop_s if stop_s is not None else spec.half_period
        give_up_s = min(end_s, GIVE_UP * spec.delay_max_s)
        outp, outn = self._outputs
        driven = self._driven(0.0, input_v)
        while elapsed < (end_s if split_s is not None or stop_s is not None else give_up_s):
            before = abs(x[outp] - x[outn])
            driven_from = driven
            driven = self._driven(min((elapsed + step_s) / spec.t_rise, 1.0), input_v)
            x, i, moved, _ = self._network.step(x, driven_from, driven, step_s, moved,
                                                self._input)
            elapsed += step_s
            after = abs(x[outp] - x[outn])
            if split_s is None:
                peak = np.maximum(peak, np.abs(i))
                if after >= spec.vdd / 2.0:
                    # The crossing, between the last step's two ends.
                    split_s = elapsed - step_s * (after - spec.vdd / 2.0) / (after - before)
            else:
                step_s *= RESET_STEP_GROWTH
        return split_s, peak, x, moved

    # ------------------------------------------------------------ results --

    def _decide(self) -> dict:
        """The decision at the spec's overdrive, run once and kept.

        :returns: ``split_s``, when the outputs were ``vdd/2`` apart, in s
            after the start of the clock's edge (``None`` if never);
            ``peak``, the most each transistor carried, in A by ref; and
            ``decided``, the nodes' voltages at the end of the evaluation
            phase, or where the decision was given up.  :meth:`offset_weights` keeps its result here too.
        """
        if self._nominal is None:
            spec = self.spec
            reset, _ = self._reset(
                np.full(self._n_nodes, spec.vss if self.evaluates_high else spec.vdd))
            split_s, peak, decided, _ = self._decision(reset, spec.overdrive_v, None)
            self._nominal = {"split_s": split_s, "peak": dict(zip(self.refs, peak)),
                             "decided": decided}
        return self._nominal

    def delay(self) -> float:
        """The decision delay at the spec's overdrive.

        :returns: the delay in s, from the clock's edge at 50 % until the
            outputs are ``vdd/2`` apart; ``math.inf`` when they are not after
            :data:`GIVE_UP` times ``delay_max_s``, or by the end of the
            evaluation phase.
        """
        split_s = self._decide()["split_s"]
        return math.inf if split_s is None else split_s - self.spec.t_rise / 2.0

    def peak_current(self, ref: str) -> float:
        """The most a transistor carries during the decision.

        :param ref: the transistor's ref, e.g. the tail switch's.
        :returns: the current in A, as a magnitude.
        """
        return float(self._decide()["peak"][ref])

    def offset_weights(self) -> dict[str, float]:
        """How much of each transistor's threshold error appears at the
        input.

        :returns: by ref, the input that would move the decision as far as a
            1 V shift of that transistor's threshold, in V/V: 1 for an input
            device, and 0 for a device the two sides share.
        """
        nominal = self._decide()
        if "weights" not in nominal:
            # The reset after the decision above, with the disturbances
            # followed; then a balanced decision from its state.
            reset, moved = self._reset(nominal["decided"],
                                       np.zeros((self._n_nodes, 1 + len(self.refs))))
            split_s = nominal["split_s"]
            _, _, _, moved = self._decision(
                (reset + reset[self._mirror]) / 2.0, 0.0,
                split_s if split_s is not None else self.spec.half_period, moved)
            outp, outn = self._outputs
            apart = moved[outp] - moved[outn]
            nominal["weights"] = dict(zip(self.refs, np.abs(apart[1:] / apart[0])))
        return nominal["weights"]

    def offset_sigma(self) -> float:
        """The input-referred offset over device mismatch, as one standard
        deviation.

        Every transistor's threshold has its own random error, with the
        spread Pelgrom's rule gives its gate area.  Each counts at the input
        by its weight (:meth:`offset_weights`), and the errors are
        independent, so their variances add.

        :returns: the standard deviation of the offset in V.
        """
        weights = np.array(list(self.offset_weights().values()))
        return float(np.sqrt(np.sum((weights * self._sigma_vth) ** 2)))
