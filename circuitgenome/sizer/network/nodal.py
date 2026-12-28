"""Nodal equations of a small-signal circuit, ``(G + s·C)·v = b``.

:class:`Network` assembles the two matrices one element at a time -- a
conductance, a capacitor, a transistor's controlled current -- and
:func:`circuit_poles` and :func:`has_rhp_pole` read the circuit's poles off
them.  The open-loop model (:mod:`.open_loop_response`) builds every amplifier
through it; :doc:`/theory/open_loop_model` explains the method step by step.
Two readings of the sized circuit build theirs from whole transistors
(:meth:`Network.mosfet`) on named nets: the single-ended CMRR and PSRR
(:mod:`~circuitgenome.sizer.opamp.physics.extract.rejection`) and the CMFB loop's
gain and pole (:mod:`~circuitgenome.sizer.opamp.physics.extract.cmfb_coupling`).

Units are SI: A/V, F, Hz; angular frequencies in rad/s.
"""
from __future__ import annotations

import math

import numpy as np


class Network:
    """Nodal equations ``(G + s·C)·v = b`` of a small-signal circuit, built
    one element at a time.  A node is an index; ``None`` is ground.

    A node can also be given a net name (:meth:`node`), and an element can
    then name its nets instead of indexing them.  A name that is not a
    node's is a net *held* at a known voltage -- a rail, a driven input.  It
    has no equation of its own, and a current that depends on its voltage is
    moved to the right-hand side: by default it is ground, and a stimulus
    (:meth:`matrices`, :meth:`solve`) can drive it.
    """

    def __init__(self):
        """Start an empty network: no nodes and no elements."""
        self.n = 0
        #: Node index by net name, for the nodes :meth:`node` named.
        self.named: dict[str, int] = {}
        self._g: list[tuple[int | str | None, int | str | None, float]] = []
        self._c: list[tuple[int | str | None, int | str | None, float]] = []
        self._b: dict[int, float] = {}

    def node(self, name: str | None = None) -> int:
        """Add a node.

        :param name: the net name later calls may address it by
            (:attr:`named`), or ``None``.
        :returns: the node's index.
        """
        self.n += 1
        if name is not None:
            self.named[name] = self.n - 1
        return self.n - 1

    def _index(self, net) -> int | None:
        """The row and column of ``net``: a node's index, or a node's name.

        :param net: an index, a net name or ``None``.
        :returns: the node's index; ``None`` for a held net (ground, or a
            name no node was given).
        """
        return self.named.get(net) if isinstance(net, str) else net

    @staticmethod
    def _stamp(entries, i, j, x):
        """Add a two-terminal element of value ``x`` between ``i`` and ``j``
        to ``entries``, the standard nodal-analysis pattern.

        :param entries: the list of ``(row, column, value)`` cells to add
            to: the conductances' or the capacitors'.
        :param i: one end: a node's index or name, or a held net.
        :param j: the other end, likewise; ``None`` for ground.
        :param x: the element's value: A/V for a conductance, F for a
            capacitor.
        """
        entries.append((i, i, x))
        if j is not None:
            entries += [(j, j, x), (i, j, -x), (j, i, -x)]

    def cap(self, i, j, c):
        """Capacitor ``c`` in F between nodes ``i`` and ``j``.

        :param i: one end: a node's index or name, or a held net.
        :param j: the other end, likewise; ``None`` for ground.
        :param c: the capacitance in F.
        """
        self._stamp(self._c, i, j, c)

    def conductance(self, i, j, g):
        """Conductance ``g`` in A/V between nodes ``i`` and ``j``.

        :param i: one end: a node's index or name, or a held net.
        :param j: the other end, likewise; ``None`` for ground.
        :param g: the conductance in A/V.
        """
        self._stamp(self._g, i, j, g)

    def vccs(self, i, ctrl, gm):
        """Current ``gm·v[ctrl]`` drawn out of node ``i`` (a transistor's
        controlled current).

        :param i: the node the current is drawn out of.
        :param ctrl: the node whose voltage controls the current.
        :param gm: the transconductance in A/V; a negative one pushes the
            current into ``i``.
        """
        self._g.append((i, ctrl, gm))

    def mosfet(self, d, g, s, gm, gds, *, b=None, gmb=0.0):
        """A transistor at its bias point: the small-signal drain current
        ``gm·vgs + gds·vds + gmb·vbs`` leaves the drain and enters the source.

        Each term is a current controlled by one terminal's voltage against
        the source's, so it writes four cells: ``+x`` at ``(d, ctrl)`` and
        ``(s, s)``, ``−x`` at ``(d, s)`` and ``(s, ctrl)``.

        :param d: the drain: a node's index or name, a held net, or ``None``
            (ground); likewise each terminal below.
        :param g: the gate.
        :param s: the source.
        :param gm: the transconductance in A/V.
        :param gds: the output conductance in A/V.
        :param b: the body; ``None`` without a body term.
        :param gmb: the body transconductance in A/V.
        """
        for x, ctrl in ((gm, g), (gds, d), (gmb, b)):
            for row, sign in ((d, 1.0), (s, -1.0)):   # i_ds leaves d, enters s
                self._g += [(row, ctrl, sign * x), (row, s, -sign * x)]

    def input_stage(self, gm, g, c) -> int:
        """The input pair: current ``gm·Vin`` (inverting, ``Vin = 1``) into a
        new node with conductance ``g`` and capacitance ``c``.  Returns the
        node.

        :param gm: the pair's transconductance in A/V.
        :param g: the conductance from the new node to ground, in A/V.
        :param c: the capacitance from the new node to ground, in F.
        :returns: the new node's index.
        """
        v = self.node()
        self._b[v] = -gm
        self.conductance(v, None, g)
        self.cap(v, None, c)
        return v

    def stage(self, ctrl, gm, g, c, *, inverting=True, pole_hz=None) -> int:
        """A gain stage driven by node ``ctrl`` into a new node with
        conductance ``g`` and capacitance ``c``.

        A stage whose current passes through a current mirror (a
        non-inverting stage) or a cascode before it reaches the output gets
        an extra node that follows ``v[ctrl]`` behind a pole at ``pole_hz``.
        Returns the output node.

        :param ctrl: the node that drives the stage.
        :param gm: the stage's transconductance in A/V.
        :param g: the conductance from the new node to ground, in A/V.
        :param c: the capacitance from the new node to ground, in F.
        :param inverting: ``True`` when the stage's output falls as
            ``v[ctrl]`` rises; ``False`` for a non-inverting stage.
        :param pole_hz: the pole in Hz of the extra node; ``None`` (or 0)
            for a stage without one.
        :returns: the output node's index.
        """
        if pole_hz:
            m = self.node()
            self.vccs(m, ctrl, -1.0)
            self.conductance(m, None, 1.0)
            self.cap(m, None, 1.0 / (2.0 * math.pi * pole_hz))
            ctrl = m
        v = self.node()
        self.vccs(v, ctrl, gm if inverting else -gm)
        self.conductance(v, None, g)
        self.cap(v, None, c)
        return v

    def branch(self, i, j, c, r):
        """Compensation cap ``c`` from ``i`` to ``j``, through resistor ``r``
        in Ω when it is non-zero.

        :param i: the node the capacitor starts from.
        :param j: the node the branch ends on.
        :param c: the capacitance in F.
        :param r: the series resistance in Ω; ``0`` for a bare capacitor.
        """
        if not r:
            self.cap(i, j, c)
            return
        x = self.node()
        self.cap(i, x, c)
        self.conductance(x, j, 1.0 / r)

    def load(self, v, cl_f, buffer) -> int:
        """Load ``cl_f`` on node ``v``, or on a source-follower ``buffer``'s
        output, which the follower drives from ``v``.  Returns the node that
        carries the load.

        :param v: the last gain stage's output node.
        :param cl_f: the load capacitance in F.
        :param buffer: the follower as ``(gm, cgs, g)``: its transconductance
            in A/V, its gate-source capacitance in F and every other
            conductance on its output in A/V; ``None`` without a buffer.
        :returns: the index of the node that carries the load: ``v``, or the
            follower's new output node.
        """
        if buffer is None:
            self.cap(v, None, cl_f)
            return v
        gm_f, cgs_f, g_f = buffer
        out = self.node()
        self.cap(v, out, cgs_f)
        self.vccs(out, v, -gm_f)
        self.conductance(out, None, gm_f + g_f)
        self.cap(out, None, cl_f)
        return out

    def matrices(self, stimuli=None):
        """The assembled ``(G, C, b)`` as numpy arrays.

        A held net's own equation is left out, and a current that depends on
        its voltage moves to ``b``: ``x·V`` leaving a node is ``−x·V``
        pushed in.  A capacitor carries no current at DC, so only ``G``'s
        entries move; what a stimulus pushes in through a capacitor is
        :meth:`capacitive_stimulus`.

        :param stimuli: ``None``, or one ``{net name: volts}`` per DC drive
            of the held nets; a held net a stimulus leaves out is at 0 V.
        :returns: ``(G, C, b)``.  ``b`` is the currents pushed in
            (:meth:`input_stage`); with ``stimuli`` it has one column per
            stimulus.
        """
        G, C = np.zeros((self.n, self.n)), np.zeros((self.n, self.n))
        b = np.zeros(self.n if stimuli is None else (self.n, len(stimuli)))
        for i, x in self._b.items():
            b[i] = x
        for m, entries in ((G, self._g), (C, self._c)):
            for row, col, x in entries:
                i, j = self._index(row), self._index(col)
                if i is None:
                    continue
                if j is not None:
                    m[i, j] += x
                elif stimuli and m is G:
                    b[i] -= [x * v.get(col, 0.0) for v in stimuli]
        return G, C, b

    def capacitive_stimulus(self, stimuli):
        """What each stimulus pushes into the nodes through the capacitors
        on the held nets it drives.

        A capacitor ``c`` from a held net at ``V`` to a node pushes the
        current ``s·c·V`` into it, which grows with frequency, so it has no
        place in the DC vector ``b``.  At ``s = jω`` the right-hand side is
        ``b + jω·b_c``, with ``b_c`` returned here.  A filter driven through
        a capacitor needs it: a high-pass filter's whole signal enters this
        way.

        :param stimuli: one ``{net name: volts}`` per drive of the held nets;
            a held net a stimulus leaves out is at 0 V.
        :returns: ``b_c``, in F·V: one row per node and one column per
            stimulus.
        """
        b_c = np.zeros((self.n, len(stimuli)))
        for row, col, x in self._c:
            i = self._index(row)
            if i is not None and self._index(col) is None and col is not None:
                b_c[i] -= [x * v.get(col, 0.0) for v in stimuli]
        return b_c

    def solve(self, stimuli):
        """The node voltages at DC under each stimulus.

        :param stimuli: one ``{net name: volts}`` per DC drive of the held
            nets; a held net a stimulus leaves out is at 0 V.
        :returns: an array with one row per node and one column per stimulus.
        :raises numpy.linalg.LinAlgError: when the network is singular.
        """
        G, _, b = self.matrices(stimuli)
        return np.linalg.solve(G, b)


def circuit_poles(G, C):
    """Poles of the circuit in rad/s: the finite roots of
    ``det(G + s·C) = 0``.  When ``C`` can be inverted they are the
    eigenvalues of ``−C⁻¹G``.

    A node with no capacitance of its own -- a compensation cap's junction
    with its resistor, when no parasitic is given on the node the cap hangs
    from -- leaves ``C`` singular, or invertible only through round-off: a
    pole at infinity.  So ``C`` is first split as ``U·Σ·Vᵀ`` (its singular
    values).  Along each direction where ``C`` is zero (to round-off) the
    equations have no ``s`` in them; they are solved for those voltages and
    substituted into the rest, and the eigenvalues are taken of what is
    left.  That removes the pole at infinity exactly.  Padding ``C`` with a
    tiny capacitance instead makes a real pole so fast that the slow poles
    beside it come back as round-off, with either sign (#308).

    :param G: the conductance matrix, in A/V.
    :param C: the capacitance matrix, in F.
    :returns: the finite poles as an array of complex numbers, in rad/s.
    """
    u, sigma, vt = np.linalg.svd(C)
    # np.linalg.matrix_rank's tolerance: below it a singular value is round-off.
    rank = int(np.sum(sigma > len(C) * np.finfo(float).eps * sigma[0]))
    g = u.T @ G @ vt.T
    dynamic, static = slice(0, rank), slice(rank, None)
    reduced = g[dynamic, dynamic] - g[dynamic, static] @ np.linalg.solve(
        g[static, static], g[static, dynamic])
    return np.linalg.eigvals(-reduced / sigma[dynamic, None])


def has_rhp_pole(poles) -> bool:
    """Whether any pole is in the right half plane (the loop is unstable).

    A pole below ``1e-12`` of the fastest one does not count: its sign is
    numerical round-off.  That is the dominant pole of a loop whose output
    conductances were floored (DC gain ~1e27).

    :param poles: the poles in rad/s, as complex numbers.
    :returns: ``True`` when one of them has a positive real part.
    """
    resolved = 1e-12 * max((abs(p) for p in poles), default=0.0)
    return any(p.real > 1e-9 * abs(p) and abs(p) > resolved for p in poles)
