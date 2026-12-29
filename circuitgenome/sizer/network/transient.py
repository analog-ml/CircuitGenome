"""A sized circuit's nodes, followed in time from the I–V table.

The closed-form models read each device at one operating point.  A clocked
or oscillating circuit sweeps its devices from rail to rail, and a device the
rules sized for one current may carry several times it.  :class:`Network`
follows such a circuit instead: it holds the voltage of every node and moves
time forward step by step (:meth:`Network.step`).  In each step every
transistor passes the current the I–V table
(:mod:`~circuitgenome.sizer.devices.iv_table`) gives it at its present gate
and drain voltages, and each node's voltage moves by the charge it received
over its capacitance.

- **The transistors.**  A transistor's current comes from the table at its
  own width and length, either way round: the terminal at the lower voltage
  (the higher one for a PMOS) acts as its source.  The table is taken with
  the source at the bulk, so a transistor whose source is away from its bulk
  has the body effect's threshold rise added, from the technology's
  ``gamma`` and ``phi``.
- **The capacitors.**  Each transistor adds three: its gate's ``W·L·Cox``
  between gate and source, and a junction's between the bulk and each of
  drain and source.  The caller adds the loads, and names the circuit's own
  capacitors that count (an op-amp's compensation capacitor).  A net that
  moves pushes charge through the capacitors on it.
- **The driven nets** are the ones the bench holds: the rails, a clock, an
  input.  The caller says what each is at, step by step.

The model leaves out the capacitance between a gate and a drain, and the
change of a capacitance with the voltage across it.

A step can also carry **disturbances** along: how far a small change of a
driven net, or of a transistor's threshold, would have moved each node by
now.  They move with the same slopes that move the voltages, so they are the
circuit's small-signal response along the path it actually takes.

A circuit whose driven nets are held comes to rest, and
:meth:`Network.settle` finds where: the direct-current operating point, read
from the same table as the steps in time.

Nothing here knows what the circuit is for.  A comparator's decision
(:mod:`~circuitgenome.sizer.comparator.decision`) and a ring's oscillation
(:mod:`~circuitgenome.sizer.vco.oscillation`) are both followed with it.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import NamedTuple

import numpy as np

from circuitgenome.synthesizer.models import Device

from ..devices.device_model import cdb, mosfet_params
from ..devices.iv_table import IvTable
from ..models import TechParams, TransistorSizing


#: Settling (:meth:`Network.settle`): the first time step in s, how much
#: longer each accepted step is than the one before, and the length at which
#: the nodes are taken to be at rest.  The steps grow from far below a
#: circuit's time constants to far above them.
SETTLE_FIRST_STEP_S, SETTLE_GROWTH, SETTLE_LAST_STEP_S = 1e-11, 1.5, 1e-3
#: The most a settling step may move any node, in V.  A step is exact only
#: to first order in how far the voltages move, so a long one can throw a
#: high-gain node past its resting place; such a step is taken again at half
#: its length.
SETTLE_MAX_MOVE_V = 0.05
#: The shortest settling step, in s.  A node with no capacitance on it goes
#: to where its currents balance however short the step, so halving cannot
#: shorten its move; a step this short is taken as it is.
SETTLE_SHORTEST_STEP_S = 1e-15
#: The most settling steps tried before the circuit is given up on.
SETTLE_MAX_STEPS = 3000


class Step(NamedTuple):
    """What one time step leaves.

    :param x: the nodes' voltages after the step.
    :param currents: every transistor's current at the start of the step, in
        A, from its drain net to its source net.
    :param moved: how far a unit of each disturbance has moved the nodes
        after the step, or ``None`` when none is followed.
    :param supplied: the average current each driven net supplied over the
        step, in A.
    """
    x: np.ndarray
    currents: np.ndarray
    moved: np.ndarray | None
    supplied: np.ndarray


class Network:
    """A sized circuit, ready to be followed in time."""

    def __init__(self, devices: Sequence[tuple[str, Device]],
                 transistors: dict[str, TransistorSizing], resistors: dict[str, float],
                 tech: TechParams, iv: IvTable, driven: Sequence[str],
                 loads: dict[str, float], capacitors: dict[str, float] | None = None):
        """Read the circuit's devices and nodes.

        :param devices: the circuit's devices, each with its ref.
        :param transistors: every transistor's sizing, by ref.
        :param resistors: every resistor's value in Ω, by ref.
        :param tech: the technology; its ``cox``, ``cdb`` and body-effect
            coefficients.
        :param iv: the technology's I–V table.
        :param driven: the nets the bench holds; the first two are the supply
            and ground.
        :param loads: the capacitance from a net to ground, in F, by net.
        :param capacitors: the value in F of each capacitor device to put
            between its own two nets, by ref; the capacitor devices it leaves
            out are not in the network.
        """
        mosfets = [(ref, dev, mosfet_params(tech, dev.type), transistors[ref])
                   for ref, dev in devices if dev.type in ("nmos", "pmos")]
        #: The transistors' refs, in the order of every per-transistor array.
        self.refs = [ref for ref, *_ in mosfets]
        nets = {net for _, dev in devices for net in dev.terminals.values()}
        #: The nets that are followed, in the order of every per-node array.
        self.nodes = sorted(nets - set(driven))
        #: Each net's place: the nodes first, then the driven nets.
        self.index = {net: k for k, net in enumerate([*self.nodes, *driven])}
        index, n_nets = self.index, len(self.nodes) + len(driven)
        self.n_nodes = len(self.nodes)

        def terminal(name: str) -> np.ndarray:
            """Where one terminal of every transistor connects.

            :param name: the terminal: ``"d"``, ``"g"``, ``"s"`` or ``"b"``.
            :returns: the place in ``index`` of that terminal's net, one per
                transistor in the order of ``refs``.
            """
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

        # Every capacitor, between the two nets it joins.
        joined = [(index[net], index[driven[1]], farads) for net, farads in loads.items()]
        joined += [(index[dev.terminals["p"]], index[dev.terminals["m"]], capacitors[ref])
                   for ref, dev in devices if ref in (capacitors or {})]
        for _, dev, params, size in mosfets:
            gate, drain, source, bulk = (index[dev.terminals[name]] for name in "gdsb")
            junction = cdb(params.cdb, size.w_um)
            joined += [(gate, source, size.w_um * size.l_um * params.cox),
                       (drain, bulk, junction), (source, bulk, junction)]
        self._capacitance = np.zeros((n_nets, n_nets))
        for a, b, c in joined:
            self._capacitance[[a, b], [a, b]] += c
            self._capacitance[[a, b], [b, a]] -= c

        # What a transistor's current, and each of its three slopes, adds to
        # the nets: the current leaves the drain's net and enters the
        # source's.
        self._to_nets = np.zeros((len(mosfets), n_nets))
        self._to_nets[self._device, self._drain] -= 1.0
        self._to_nets[self._device, self._source] += 1.0
        to_jacobian = np.zeros((3, len(mosfets), n_nets, n_nets))
        for k, of_terminal in enumerate((self._drain, self._gate, self._source)):
            to_jacobian[k, self._device, self._drain, of_terminal] -= 1.0
            to_jacobian[k, self._device, self._source, of_terminal] += 1.0
        self._to_jacobian = to_jacobian.reshape(3 * len(mosfets), n_nets * n_nets)
        # The resistors' conductances between the nets they join.
        self._conductance = np.zeros((n_nets, n_nets))
        for ref, dev in devices:
            if dev.type == "resistor":
                a, b = index[dev.terminals["t1"]], index[dev.terminals["t2"]]
                g = 1.0 / resistors[ref]
                self._conductance[[a, b], [a, b]] += g
                self._conductance[[a, b], [b, a]] -= g

    def currents(self, v: np.ndarray):
        """Every transistor's current and its slopes, at the nets' voltages.

        :param v: the nets' voltages: the nodes', then the driven nets'.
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

    def settle(self, x: np.ndarray, driven: np.ndarray) -> Step:
        """Let the nodes come to rest with the driven nets held.

        Time is moved forward in steps that grow, from
        :data:`SETTLE_FIRST_STEP_S` until one as long as
        :data:`SETTLE_LAST_STEP_S` has been taken.  A step that would move a
        node by more than :data:`SETTLE_MAX_MOVE_V` is taken again at half
        its length, down to :data:`SETTLE_SHORTEST_STEP_S`.

        :param x: the nodes' voltages to start from.
        :param driven: the driven nets' voltages, held throughout.
        :returns: the last step: the nodes at rest, every transistor's
            current, and what each driven net supplies.
        :raises RuntimeError: when the nodes are not at rest after
            :data:`SETTLE_MAX_STEPS` steps.
        """
        step_s, last = SETTLE_FIRST_STEP_S, None
        for _ in range(SETTLE_MAX_STEPS):
            trial = self.step(x, driven, driven, step_s)
            moved_far = np.max(np.abs(trial.x - x), initial=0.0) > SETTLE_MAX_MOVE_V
            if moved_far and step_s > SETTLE_SHORTEST_STEP_S:
                step_s *= 0.5
                continue
            last, x = trial, trial.x
            if step_s >= SETTLE_LAST_STEP_S:
                return last
            step_s *= SETTLE_GROWTH
        raise RuntimeError(f"the circuit did not settle in {SETTLE_MAX_STEPS} steps")

    def step(self, x: np.ndarray, driven_from: np.ndarray, driven: np.ndarray,
             step_s: float, moved: np.ndarray | None = None,
             disturbed: np.ndarray | None = None) -> Step:
        """Move the nodes one time step forward.

        The step is implicit: the currents are taken at the voltages the
        step ends at, to first order in how far the voltages move.  That
        keeps a node with almost no capacitance from overshooting.

        :param x: the nodes' voltages.
        :param driven_from: the driven nets' voltages at the start of the
            step.
        :param driven: the driven nets' voltages at its end.
        :param step_s: the step's length in s.
        :param moved: how far a unit of each disturbance has moved each node
            so far: one column for the driven nets' disturbance, then one per
            transistor's threshold; ``None`` not to follow them.
        :param disturbed: how far a unit of the first disturbance moves each
            driven net; needed with ``moved``.
        :returns: the step's outcome.
        """
        n_nodes, n_nets = self.n_nodes, self._conductance.shape[0]
        v = np.concatenate([x, driven])
        i, di_dvd, di_dvg, di_dvs, di_dvth = self.currents(v)
        into_nets = i @ self._to_nets - v @ self._conductance
        # The charge a moving driven net pushes through the capacitors on it.
        pushed = (driven - driven_from) @ self._capacitance[n_nodes:, :n_nodes] / step_s
        into_nodes = into_nets[:n_nodes] - pushed
        jacobian = (np.concatenate([di_dvd, di_dvg, di_dvs]) @ self._to_jacobian
                    ).reshape(n_nets, n_nets) - self._conductance
        system = self._capacitance[:n_nodes, :n_nodes] / step_s - jacobian[:n_nodes, :n_nodes]
        if moved is None:
            move = np.linalg.solve(system, into_nodes)
        else:
            # What each disturbance adds to the nodes' currents: the first
            # through the driven nets, a threshold through its transistor.
            forcing = np.column_stack([jacobian[:n_nodes, n_nodes:] @ disturbed,
                                       (di_dvth[:, None] * self._to_nets[:, :n_nodes]).T])
            moves = np.linalg.solve(system, np.column_stack(
                [into_nodes, jacobian[:n_nodes, :n_nodes] @ moved + forcing]))
            move, moved = moves[:, 0], moved + moves[:, 1:]
        # What each driven net supplied: into the devices on it, and into the
        # capacitors between it and the nets that moved against it.
        moved_nets = np.concatenate([move, driven - driven_from])
        supplied = self._capacitance[n_nodes:] @ moved_nets / step_s - into_nets[n_nodes:]
        return Step(x + move, i, moved, supplied)
