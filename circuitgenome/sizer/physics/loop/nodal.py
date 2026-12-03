"""Nodal equations of a small-signal circuit, ``(G + s·C)·v = b``.

:class:`Network` assembles the two matrices one element at a time -- a
conductance, a capacitor, a transistor's controlled current -- and
:func:`circuit_poles` and :func:`has_rhp_pole` read the circuit's poles off
them.  The open-loop model (:mod:`.open_loop_response`) builds every amplifier
through it; :doc:`/theory/open_loop_model` explains the method step by step.

Units are SI: A/V, F, Hz; angular frequencies in rad/s.
"""
from __future__ import annotations

import math

import numpy as np


class Network:
    """Nodal equations ``(G + s·C)·v = b`` of a small-signal circuit, built
    one element at a time.  A node is an index; ``None`` is ground."""

    def __init__(self):
        self.n = 0
        self._g: list[tuple[int, int, float]] = []
        self._c: list[tuple[int, int, float]] = []
        self._b: dict[int, float] = {}

    def node(self) -> int:
        """Add a node and return its index."""
        self.n += 1
        return self.n - 1

    @staticmethod
    def _stamp(entries, i, j, x):
        """Add a two-terminal element of value ``x`` between ``i`` and ``j``
        to ``entries``, the standard nodal-analysis pattern."""
        entries.append((i, i, x))
        if j is not None:
            entries += [(j, j, x), (i, j, -x), (j, i, -x)]

    def cap(self, i, j, c):
        """Capacitor ``c`` in F between nodes ``i`` and ``j``."""
        self._stamp(self._c, i, j, c)

    def conductance(self, i, j, g):
        """Conductance ``g`` in A/V between nodes ``i`` and ``j``."""
        self._stamp(self._g, i, j, g)

    def vccs(self, i, ctrl, gm):
        """Current ``gm·v[ctrl]`` drawn out of node ``i`` (a transistor's
        controlled current)."""
        self._g.append((i, ctrl, gm))

    def input_stage(self, gm, g, c) -> int:
        """The input pair: current ``gm·Vin`` (inverting, ``Vin = 1``) into a
        new node with conductance ``g`` and capacitance ``c``.  Returns the
        node."""
        v = self.node()
        self._b[v] = -gm
        self.conductance(v, None, g)
        self.cap(v, None, c)
        return v

    def stage(self, ctrl, gm, g, c, *, inverting=True, mirror_pole_hz=None) -> int:
        """A gain stage driven by node ``ctrl`` into a new node with
        conductance ``g`` and capacitance ``c``.

        A non-inverting stage with a current mirror passes through it first:
        an extra node that follows ``v[ctrl]`` behind a pole at
        ``mirror_pole_hz``.  Returns the output node.
        """
        if mirror_pole_hz:
            m = self.node()
            self.vccs(m, ctrl, -1.0)
            self.conductance(m, None, 1.0)
            self.cap(m, None, 1.0 / (2.0 * math.pi * mirror_pole_hz))
            ctrl = m
        v = self.node()
        self.vccs(v, ctrl, gm if inverting else -gm)
        self.conductance(v, None, g)
        self.cap(v, None, c)
        return v

    def branch(self, i, j, c, r):
        """Compensation cap ``c`` from ``i`` to ``j``, through resistor ``r``
        in Ω when it is non-zero."""
        if not r:
            self.cap(i, j, c)
            return
        x = self.node()
        self.cap(i, x, c)
        self.conductance(x, j, 1.0 / r)

    def load(self, v, cl_f, buffer) -> int:
        """Load ``cl_f`` on node ``v``, or on a source-follower ``buffer``'s
        output, which the follower drives from ``v``.  Returns the node that
        carries the load."""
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

    def matrices(self):
        """The assembled ``(G, C, b)`` as numpy arrays."""
        G, C, b = np.zeros((self.n, self.n)), np.zeros((self.n, self.n)), np.zeros(self.n)
        for m, entries in ((G, self._g), (C, self._c)):
            for i, j, x in entries:
                m[i, j] += x
        for i, x in self._b.items():
            b[i] = x
        return G, C, b


def circuit_poles(G, C):
    """Poles of the circuit in rad/s: the roots of ``det(G + s·C) = 0``,
    found as the eigenvalues of ``−C⁻¹G``.

    A node with no capacitance (a compensation cap's junction with its
    resistor, when no parasitic is given) makes ``C`` singular: a pole at
    infinity.  Adding ``1e-9`` of the largest capacitance to every node then
    puts it far past everything else instead.

    :param G: the conductance matrix, in A/V.
    :param C: the capacitance matrix, in F.
    :returns: the poles as an array of complex numbers, in rad/s.
    """
    try:
        return np.linalg.eigvals(-np.linalg.solve(C, G))
    except np.linalg.LinAlgError:
        floor = 1e-9 * np.abs(C).max() * np.eye(len(C))
        return np.linalg.eigvals(-np.linalg.solve(C + floor, G))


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
