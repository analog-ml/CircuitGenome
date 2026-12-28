"""gm/Id lookup table.  It answers: at this operating point and this channel
length, what did the simulator measure for this transistor?

A technology sized on the gm/Id path ships one ``*_gmid.npz``, written by
``scripts/extract_tech.py --gm-id`` from the PDK's own SPICE models.
:class:`GmIdLut` loads it and reads between its grid points.  On that path it
is the source of truth for device physics: it replaces the square-law
``gm``/``gds``/``vds_sat`` and the ``25·Id`` weak-inversion ceiling.

**The grid.**  One row per channel length and one column per gm/Id, once per
polarity.  The committed tables are 10 lengths by 37 operating points; for
GF180::

                    gm/Id →   6.0   6.5   7.0  ...  23.5  24.0    (37 columns)
    L = 0.28 µm            [   .     .     .          .     .  ]
    L = 0.38 µm            [   .     .     .          .     .  ]
       ...                                                        (10 rows)
    L = 4.00 µm            [   .     .     .          .     .  ]

``gm_id_axis`` is uniform, in 1/V, and runs from strong inversion (low gm/Id)
to weak inversion (high gm/Id).  ``l_axis`` is in µm.

**The fields.**  Five such grids per polarity, each shaped ``(n_L, n_gmid)``:
``id_w`` (A/µm), ``gm_gds`` (V/V), ``ft`` (Hz), ``vdsat`` (V) and ``vgs`` (V,
magnitude).  The GF180 NMOS ones, read at L = 0.56 µm:

=====  ============  ======  ========  =========  =======
gm/Id  id_w (µA/µm)  gm_gds  ft (GHz)  vdsat (V)  vgs (V)
=====  ============  ======  ========  =========  =======
6      11.7          183     7.19      0.268      0.978
10     4.01          212     4.62      0.168      0.841
15     1.21          217     2.57      0.105      0.744
20     0.277         204     1.01      0.068      0.660
24     0.036         197     0.19      0.052      0.567
=====  ============  ======  ========  =========  =======

Low gm/Id is a device driven hard: a lot of current per micron and a high fT,
but a large Vdsat.  High gm/Id is the opposite.

Every field is a ratio or a per-micron value.  The table holds no width and no
absolute current, which is why one small table covers every device size.

**The bias point.**  All five fields are measured at ``Vds = Vdd/2`` and
``Vsb = 0``.  Two optional correction tables cover devices far from that point
(issue #273), each a stack of ``(n_L, n_gmid)`` grids over a bias axis:

``gds_scale`` over ``vds_axis``
    gds at that Vds over gds at Vdd/2, at equal current density (1 at the
    reference)
``gmb_gm`` over ``vsb_axis``
    body transconductance ``gmbs/gm`` at that reverse body bias

A table without them (an older ``.npz``) reads as ``gds_scale = 1`` and
``gmb_gm = 0``: the single-point behaviour.

**The gate capacitances.**  ``ft`` comes from the model's intrinsic gate
charge, which leaves out the overlap of the gate over the source and the
drain: about half of a minimum-length device's gate capacitance.  Two more
grids hold the gate's capacitances as a small AC signal sees them, overlaps
included, in F per µm of width (``scripts/extract_tech.py --gate-caps``,
issue #459):

``cgd_w``
    the gate's capacitance to the drain: the gate current per volt on the
    drain
``cgs_w``
    the rest of the gate's capacitance, to the source and the bulk together:
    what a volt on the gate draws, less ``cgd_w``

The GF180 NMOS ones, at L = 0.28 µm and gm/Id 15: 0.89 and 0.26 fF/µm, where
``ft`` alone gives a gate capacitance of 0.56 fF/µm.  A table without them
has none to read (:meth:`GmIdLut.gate_caps_per_w`).
"""
from __future__ import annotations

from pathlib import Path

import numpy as np

_FIELDS = ("id_w", "gm_gds", "ft", "vdsat", "vgs")
#: The gate-capacitance grids a table may carry beside them.
_GATE_CAP_FIELDS = ("cgs_w", "cgd_w")


def _bracket(axis: np.ndarray, x: float) -> tuple[int, float]:
    """``(j, t)`` with ``x`` clamped into ``axis[j-1] .. axis[j]`` at fraction ``t``.

    :param axis: the grid axis, a 1-D array in ascending order.
    :param x: the value to place on it, in the axis's unit.
    :returns: the upper index ``j`` of the two axis points around ``x`` and
        the fraction ``t`` (0 to 1) of the way from the lower one.
    """
    x = float(np.clip(x, axis[0], axis[-1]))
    j = int(np.clip(np.searchsorted(axis, x), 1, len(axis) - 1))
    return j, (x - axis[j - 1]) / (axis[j] - axis[j - 1])


class GmIdLut:
    """Interpolating gm/Id table for both NMOS and PMOS."""

    def __init__(self, path: Path | str):
        """Load the committed ``*_gmid.npz`` table from ``path``.

        :param path: the table file.
        """
        data = np.load(path)
        self.gm_id_axis: np.ndarray = data["gm_id_axis"]
        self.l_axis: np.ndarray = data["l_axis"]
        self._fields: dict[str, dict[str, np.ndarray]] = {
            dtype: {f: data[f"{dtype}_{f}"] for f in (*_FIELDS, *_GATE_CAP_FIELDS)
                    if f"{dtype}_{f}" in data}
            for dtype in ("nmos", "pmos")
        }
        self._bias: dict[str, tuple[np.ndarray, dict[str, np.ndarray]]] = {
            field: (data[axis], {dtype: data[f"{dtype}_{field}"]
                                 for dtype in ("nmos", "pmos")})
            for field, axis in (("gds_scale", "vds_axis"), ("gmb_gm", "vsb_axis"))
            if axis in data
        }

    # -- internal helpers ---------------------------------------------------
    def _row(self, dtype: str, field: str, l_um: float) -> np.ndarray:
        """Field as a 1-D array over the gm/Id axis at length ``l_um``.

        Linear interpolation between the two bracketing length rows (clamped to
        the L-axis range).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param field: the grid to read, e.g. ``"id_w"`` or ``"vdsat"``.
        :param l_um: channel length in µm.
        :returns: the field's values along ``gm_id_axis``, in the field's own
            unit.
        """
        la = self.l_axis
        grid = self._fields[dtype][field]
        l = float(np.clip(l_um, la[0], la[-1]))
        j = int(np.searchsorted(la, l))
        if j <= 0:
            return grid[0].copy()
        if j >= len(la):
            return grid[-1].copy()
        l0, l1 = la[j - 1], la[j]
        t = (l - l0) / (l1 - l0) if l1 > l0 else 0.0
        return grid[j - 1] * (1.0 - t) + grid[j] * t

    def _lookup(self, dtype: str, field: str, gm_id: float, l_um: float) -> float:
        """Bilinear interpolation of ``field`` at ``(gm_id, l_um)`` (clamped).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param field: the grid to read, e.g. ``"id_w"`` or ``"vdsat"``.
        :param gm_id: the operating point gm/Id in 1/V.
        :param l_um: channel length in µm.
        :returns: the field's value there, in the field's own unit.
        """
        row = self._row(dtype, field, l_um)
        g = float(np.clip(gm_id, self.gm_id_axis[0], self.gm_id_axis[-1]))
        return float(np.interp(g, self.gm_id_axis, row))

    def _bias_lookup(self, dtype: str, field: str, gm_id: float, l_um: float,
                     bias: float, log: bool) -> float | None:
        """``field`` at ``(gm_id, l_um)`` and bias ``bias`` (clamped), or ``None``
        without that table.  Bilinear on each bias layer, then along the bias
        axis -- in ``log`` space for the convex, decade-spanning ``gds_scale``.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param field: the correction table to read: ``"gds_scale"`` or
            ``"gmb_gm"``.
        :param gm_id: the operating point gm/Id in 1/V.
        :param l_um: channel length in µm.
        :param bias: the voltage in V on the table's bias axis: ``|Vds|`` for
            ``gds_scale``, ``Vsb`` for ``gmb_gm``.
        :param log: ``True`` to interpolate the logarithm of the field along
            the bias axis; ``False`` to interpolate the field itself.
        :returns: the field's value there (a ratio, no unit), or ``None``
            when the file has no such table.
        """
        if field not in self._bias:
            return None
        axis, grids = self._bias[field]
        grid = grids[dtype]                            # (n_bias, n_L, n_gmid)
        la, ga = self.l_axis, self.gm_id_axis
        jl, tl = _bracket(la, l_um)
        rows = grid[:, jl - 1] * (1.0 - tl) + grid[:, jl] * tl
        jg, tg = _bracket(ga, gm_id)
        layers = rows[:, jg - 1] * (1.0 - tg) + rows[:, jg] * tg
        x = float(np.clip(bias, axis[0], axis[-1]))
        if log:
            return float(np.exp(np.interp(x, axis, np.log(layers))))
        return float(np.interp(x, axis, layers))

    # -- public reads -------------------------------------------------------
    def id_per_w(self, dtype: str, gm_id: float, l_um: float) -> float:
        """Drain current per µm of width (A/µm) at the operating point.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm_id: the operating point gm/Id in 1/V, clamped to the table.
        :param l_um: channel length in µm, clamped to the table.
        :returns: ``Id/W`` in A/µm.
        """
        return self._lookup(dtype, "id_w", gm_id, l_um)

    def gm_gds(self, dtype: str, gm_id: float, l_um: float) -> float:
        """Intrinsic-gain ratio gm/gds (V/V).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm_id: the operating point gm/Id in 1/V, clamped to the table.
        :param l_um: channel length in µm, clamped to the table.
        :returns: ``gm/gds`` in V/V, at ``Vds = Vdd/2``.
        """
        return self._lookup(dtype, "gm_gds", gm_id, l_um)

    def gds_scale(self, dtype: str, gm_id: float, l_um: float, vds: float) -> float:
        """gds at ``|vds|`` (V) over the table's Vdd/2 gds, same current density.

        Rises steeply toward the saturation knee: a device ~0.1 V above its
        Vdsat (under a cascode) has several times the Vdd/2 gds.  ``1.0`` when
        the table has no Vds axis.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm_id: the operating point gm/Id in 1/V, clamped to the table.
        :param l_um: channel length in µm, clamped to the table.
        :param vds: the drain-source voltage in V (sign ignored), clamped to
            the table's Vds axis.
        :returns: the ratio of the two gds values (no unit).
        """
        v = self._bias_lookup(dtype, "gds_scale", gm_id, l_um, abs(vds), log=True)
        return 1.0 if v is None else v

    def gmb_gm(self, dtype: str, gm_id: float, l_um: float, vsb: float) -> float:
        """Body transconductance ratio ``gmbs/gm`` at reverse body bias ``vsb``
        (V); ``0.0`` when the table has no Vsb axis.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm_id: the operating point gm/Id in 1/V, clamped to the table.
        :param l_um: channel length in µm, clamped to the table.
        :param vsb: source-to-bulk reverse bias in V, clamped to the table's
            Vsb axis; negative (forward bias) counts as ``0``.
        :returns: ``gmbs/gm`` (no unit).
        """
        v = self._bias_lookup(dtype, "gmb_gm", gm_id, l_um, max(vsb, 0.0), log=False)
        return 0.0 if v is None else v

    def ft(self, dtype: str, gm_id: float, l_um: float) -> float:
        """Transition frequency gm/(2π·Cgg) in Hz.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm_id: the operating point gm/Id in 1/V, clamped to the table.
        :param l_um: channel length in µm, clamped to the table.
        :returns: ``fT`` in Hz.
        """
        return self._lookup(dtype, "ft", gm_id, l_um)

    def gate_caps_per_w(self, dtype: str, gm_id: float,
                        l_um: float) -> tuple[float, float] | None:
        """The gate's capacitances per µm of width, overlaps included.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm_id: the operating point in 1/V.
        :param l_um: channel length in µm.
        :returns: ``(Cgs, Cgd)`` in F/µm: the gate's capacitance to the
            source and the bulk together, and to the drain; ``None`` for a
            table without them.
        """
        if not all(f in self._fields[dtype] for f in _GATE_CAP_FIELDS):
            return None
        return (self._lookup(dtype, "cgs_w", gm_id, l_um),
                self._lookup(dtype, "cgd_w", gm_id, l_um))

    def vdsat(self, dtype: str, gm_id: float, l_um: float) -> float:
        """Saturation overdrive ``VDS,sat`` in V.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm_id: the operating point gm/Id in 1/V, clamped to the table.
        :param l_um: channel length in µm, clamped to the table.
        :returns: ``VDS,sat`` in V.
        """
        return self._lookup(dtype, "vdsat", gm_id, l_um)

    def vgs(self, dtype: str, gm_id: float, l_um: float) -> float:
        """Gate-source voltage magnitude in V.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param gm_id: the operating point gm/Id in 1/V, clamped to the table.
        :param l_um: channel length in µm, clamped to the table.
        :returns: ``|Vgs|`` in V.
        """
        return self._lookup(dtype, "vgs", gm_id, l_um)

    def min_gm_id_for_vdsat(self, dtype: str, l_um: float,
                            vdsat_max: float) -> float | None:
        """Smallest gm/Id on the table whose ``VDS,sat`` is at most ``vdsat_max``.

        Vdsat falls as gm/Id rises, so this is the strongest inversion that
        still fits: the point with the most output resistance.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param l_um: channel length in µm.
        :param vdsat_max: the most saturation voltage allowed, in V.
        :returns: the gm/Id in 1/V, or ``None`` when even the table's
            weakest-inversion point needs more.
        """
        for gm_id in self.gm_id_axis:
            if self.vdsat(dtype, float(gm_id), l_um) <= vdsat_max:
                return float(gm_id)
        return None

    def max_gm_id(self, dtype: str, l_um: float) -> float:
        """Largest gm/Id the table represents (weak-inversion ceiling), 1/V.

        The last point of the gm/Id axis, so the same for every polarity and
        length; both arguments are unused.

        :param dtype: ``"nmos"`` or ``"pmos"`` (unused).
        :param l_um: channel length in µm (unused).
        :returns: the gm/Id in 1/V.
        """
        return float(self.gm_id_axis[-1])

    def gm_id_from_idw(self, dtype: str, id_w: float, l_um: float) -> float:
        """Recover gm/Id from a current density ``id_w`` (A/µm) at length ``l``.

        Inverse of :meth:`id_per_w`: ``id_w`` decreases monotonically with gm/Id,
        so we invert the per-length curve.  Used to read back the operating point
        from a solved ``(W, L, Id)`` for accurate metric evaluation.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param id_w: the current density ``Id/W`` in A/µm.
        :param l_um: channel length in µm, clamped to the table.
        :returns: the gm/Id in 1/V, held at the end of the gm/Id axis for a
            current density outside the table.
        """
        curve = self._row(dtype, "id_w", l_um)        # decreasing in gm/Id
        xs = curve[::-1]                               # ascending current density
        ys = self.gm_id_axis[::-1]
        return float(np.interp(id_w, xs, ys))
