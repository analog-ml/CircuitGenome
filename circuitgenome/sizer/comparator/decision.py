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
:class:`Decision` follows the decision itself.  It holds the voltage of every
node of the comparator, and moves time forward in steps of :data:`STEP_S`.
In each step every transistor passes the current the I–V table
(:mod:`~circuitgenome.sizer.devices.iv_table`) gives it at its present gate
and drain voltages, and each node's voltage moves by the charge it received
over its capacitance.  Each transistor adds three capacitors to the nodes it
joins: its gate's ``W·L·Cox`` between gate and source, and a junction's
between the bulk and each of drain and source.  ``cl`` loads each output.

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

The I–V table is taken with the source at the bulk, so a transistor whose
source is away from its bulk has the body effect's threshold rise added, from
the technology's ``gamma`` and ``phi``.  The model leaves out the capacitance
between a gate and a drain, and the change of a capacitance with the voltage
across it.  :doc:`/theory/comparator_sizing` says what that costs.
"""
from __future__ import annotations

import math
import re

import numpy as np

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.device_model import cdb, mosfet_params
from ..devices.iv_table import IvTable
from ..models import TechParams, TransistorSizing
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
        mosfets = [(ref, dev, mosfet_params(tech, dev.type), transistors[ref])
                   for ref, dev in circuit.devices if dev.type in ("nmos", "pmos")]
        self.refs = [ref for ref, *_ in mosfets]
        driven = (SUPPLY, GROUND, CLOCK, INVERTED_CLOCK, *INPUTS)
        nets = {net for _, dev in circuit.devices for net in dev.terminals.values()}
        self.nodes = sorted(nets - set(driven))
        index = {net: k for k, net in enumerate([*self.nodes, *driven])}
        n_nets = len(index)
        self._n_nodes = len(self.nodes)
        self._outputs = [index[net] for net in OUTPUTS]
        self._inputs = [index[net] for net in INPUTS]

        def terminal(name: str) -> np.ndarray:
            return np.array([index[dev.terminals[name]] for _, dev, *_ in mosfets])

        self._drain, self._gate = terminal("d"), terminal("g")
        self._source, self._bulk = terminal("s"), terminal("b")
        self._polarity = np.array([1.0 if dev.type == "nmos" else -1.0 for _, dev, *_ in mosfets])
        self._gamma = np.array([params.gamma for *_, params, _ in mosfets])
        self._phi = np.array([params.phi for *_, params, _ in mosfets])
        self._width = np.array([size.w_um for *_, size in mosfets])
        self._log_id_w = np.stack([iv.log_id_per_w(dev.type, size.l_um)
                                   for _, dev, _, size in mosfets])
        self._grid_step = float(iv.vgs_axis[1] - iv.vgs_axis[0])
        self._grid_last = len(iv.vgs_axis) - 2
        self._device = np.arange(len(mosfets))
        # One threshold's spread, per transistor: a pair's difference has √2 of it.
        self._sigma_vth = np.array([
            params.mismatch.sigma_delta_vth(size.w_um, size.l_um) / math.sqrt(2.0)
            for *_, params, size in mosfets])

        # Every capacitor, between the two nets it joins.
        capacitors = [(index[net], index[GROUND], spec.cl) for net in OUTPUTS]
        for _, dev, params, size in mosfets:
            gate, drain, source, bulk = (index[dev.terminals[name]] for name in "gdsb")
            junction = cdb(params.cdb, size.w_um)
            capacitors += [(gate, source, size.w_um * size.l_um * params.cox),
                           (drain, bulk, junction), (source, bulk, junction)]
        self._capacitance = np.zeros((n_nets, n_nets))
        for a, b, c in capacitors:
            self._capacitance[[a, b], [a, b]] += c
            self._capacitance[[a, b], [b, a]] -= c

        # What a transistor's current, and each of its three slopes, adds to
        # the nodes: the current leaves the drain's node and enters the
        # source's.
        self._to_nodes = np.zeros((len(mosfets), n_nets))
        self._to_nodes[self._device, self._drain] -= 1.0
        self._to_nodes[self._device, self._source] += 1.0
        to_jacobian = np.zeros((3, len(mosfets), n_nets, n_nets))
        for k, of_terminal in enumerate((self._drain, self._gate, self._source)):
            to_jacobian[k, self._device, self._drain, of_terminal] -= 1.0
            to_jacobian[k, self._device, self._source, of_terminal] += 1.0
        self._to_jacobian = to_jacobian.reshape(3 * len(mosfets), n_nets * n_nets)
        # The resistors' conductances between the nets they join.
        self._conductance = np.zeros((n_nets, n_nets))
        for ref, dev in circuit.devices:
            if dev.type == "resistor":
                a, b = index[dev.terminals["t1"]], index[dev.terminals["t2"]]
                g = 1.0 / resistors[ref]
                self._conductance[[a, b], [a, b]] += g
                self._conductance[[a, b], [b, a]] -= g

        # Each node's mirror image on the other side: the nets two twin
        # devices join at the same terminal.  A twin's ref has the other
        # digit: m1/m2, m3/m4.
        twin = {"1": "2", "2": "1", "3": "4", "4": "3"}
        devices = dict(circuit.devices)
        self._mirror = np.arange(self._n_nodes)
        for ref, dev in circuit.devices:
            other = devices.get(re.sub(r"\d", lambda digit: twin[digit.group()], ref, count=1))
            if other is not None:
                for name, net in dev.terminals.items():
                    if index[net] < self._n_nodes:
                        self._mirror[index[net]] = index[other.terminals[name]]

        self._nominal: dict | None = None

    # ------------------------------------------------------------ devices --

    def _currents(self, v: np.ndarray):
        """Every transistor's current and its slopes, at the nets' voltages.

        A transistor conducts either way: the terminal at the lower voltage
        (the higher one for a PMOS) acts as its source.

        :param v: the nets' voltages.
        :returns: ``(i, di_dvd, di_dvg, di_dvs, di_dvth)``: the current from
            the drain net to the source net in A, and its slope against each
            of the three nets' voltages and against the transistor's own
            threshold, in A/V.
        """
        vd, vg, vs = v[self._drain], v[self._gate], v[self._source]
        vds = self._polarity * (vd - vs)
        reverse = vds < 0.0
        acting_source = np.where(reverse, vd, vs)
        # The body effect: the threshold rises with the source's distance
        # from the bulk, ΔVth = γ·(√(2φF + Vsb) − √(2φF)).
        vsb = np.maximum(self._polarity * (acting_source - v[self._bulk]), 0.0)
        root = np.sqrt(self._phi + vsb)
        body_slope = np.where(vsb > 0.0, self._gamma / (2.0 * root), 0.0)
        vgs = (self._polarity * (vg - acting_source)
               - self._gamma * (root - np.sqrt(self._phi)))
        top = self._grid_step * (self._grid_last + 1)
        fg = np.minimum(np.maximum(vgs, 0.0), top) / self._grid_step
        fd = np.minimum(np.abs(vds), top) / self._grid_step
        jg = np.minimum(fg.astype(int), self._grid_last)
        jd = np.minimum(fd.astype(int), self._grid_last)
        tg, td = fg - jg, fd - jd
        grid, device = self._log_id_w, self._device
        # Between gate steps in log Id/W, between drain steps linearly, as
        # IvTable.id_per_w reads it.
        low_slope = grid[device, jg + 1, jd] - grid[device, jg, jd]
        high_slope = grid[device, jg + 1, jd + 1] - grid[device, jg, jd + 1]
        low = np.exp(grid[device, jg, jd] + low_slope * tg)
        high = np.exp(grid[device, jg, jd + 1] + high_slope * tg)
        scale = self._width / self._grid_step
        gm = (low * low_slope * (1.0 - td) + high * high_slope * td) * scale
        gds = (high - low) * scale
        direction = np.where(reverse, -self._polarity, self._polarity)
        i = direction * (low * (1.0 - td) + high * td) * self._width
        # Against the acting source's voltage the gate drive falls twice:
        # directly, and through the body effect.
        to_source = gm * (1.0 + body_slope) + gds
        return (i, np.where(reverse, to_source, gds), np.where(reverse, -gm, gm),
                np.where(reverse, -gds, -to_source), -direction * gm)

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

    def _step(self, x: np.ndarray, driven_from: np.ndarray, driven: np.ndarray,
              step_s: float, moved: np.ndarray | None = None):
        """Move the nodes one time step forward.

        The step is implicit: the currents are taken at the voltages the
        step ends at, to first order in how far the voltages move.  That
        keeps a node with almost no capacitance from overshooting.

        :param x: the nodes' voltages.
        :param driven_from: the driven nets' voltages at the start of the
            step.
        :param driven: the driven nets' voltages at its end.
        :param step_s: the step's length in s.
        :param moved: how far a unit disturbance has moved each node so far:
            one column for the input, then one per transistor's threshold;
            ``None`` not to follow them.
        :returns: ``(x, i, moved)``: the nodes' voltages after the step, the
            transistors' currents at its start, and ``moved`` after it.
        """
        n_nodes, n_nets = self._n_nodes, self._conductance.shape[0]
        v = np.concatenate([x, driven])
        i, di_dvd, di_dvg, di_dvs, di_dvth = self._currents(v)
        # The charge a moving driven net pushes through the capacitors on it.
        pushed = (driven - driven_from) @ self._capacitance[n_nodes:, :n_nodes] / step_s
        into_nodes = (i @ self._to_nodes - v @ self._conductance)[:n_nodes] - pushed
        jacobian = (np.concatenate([di_dvd, di_dvg, di_dvs]) @ self._to_jacobian
                    ).reshape(n_nets, n_nets) - self._conductance
        system = self._capacitance[:n_nodes, :n_nodes] / step_s - jacobian[:n_nodes, :n_nodes]
        if moved is None:
            return x + np.linalg.solve(system, into_nodes), i, None
        # What each disturbance adds to the nodes' currents: the input
        # through the two input nets, a threshold through its transistor.
        inp, inn = self._inputs
        forcing = np.column_stack([
            (jacobian[:n_nodes, inp] - jacobian[:n_nodes, inn]) / 2.0,
            (di_dvth[:, None] * self._to_nodes[:, :n_nodes]).T])
        steps = np.linalg.solve(
            system, np.column_stack([into_nodes, jacobian[:n_nodes, :n_nodes] @ moved + forcing]))
        return x + steps[:, 0], i, moved + steps[:, 1:]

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
            x, _, moved = self._step(x, driven, driven, step_s, moved)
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
            x, i, moved = self._step(x, driven_from, driven, step_s, moved)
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
