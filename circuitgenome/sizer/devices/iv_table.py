"""Large-signal I–V table.  It answers: at this gate and drain voltage, how much
current does a transistor of this length carry per µm of width?

The gm/Id table (:mod:`.gmid_lut`) describes a saturated device near
threshold, at ``Vds = Vdd/2``: on GF180 its ``|Vgs|`` spans about 0.47–1.0 V.
A clocked circuit also drives devices far outside that range: a switch fully
on at ``Vgs = Vdd`` with almost no ``Vds``, or a device biased well above
threshold.  This table covers them, from the same PDK models.

A technology that has one ships a ``*_iv.npz``, written by
``scripts/extract_tech.py --iv`` and named by ``iv_table:`` in its tech YAML.

**The grid.**  ``id_w`` is ``Id/W`` in A/µm, shaped
``(n_L, n_vgs, n_vds)``, once per polarity, with ``vgs_axis`` and
``vds_axis`` uniform from 0 to Vdd and ``l_axis`` log-spaced over the
technology's lengths, twice as densely as the gm/Id table's.
All voltages and currents are magnitudes, so a PMOS reads like an NMOS.
:class:`IvTable` reads between the grid points: in ``log Id/W`` along
``Vgs`` (the current is exponential in it below threshold) and linearly along
``Vds``; in ``log Id/W`` along L as well, since near threshold L moves the
current through the threshold voltage, not only as ``1/L``.
"""
from __future__ import annotations

from functools import cache
from pathlib import Path

import numpy as np

#: The current density that defines the threshold voltage, in A/µm at
#: L = 1 µm: :meth:`IvTable.vth` is the ``|Vgs|`` where ``Id/W`` reaches
#: ``VTH_CURRENT_DENSITY / L`` (the constant-current definition,
#: ``Id = 100 nA · W/L``).
VTH_CURRENT_DENSITY = 1e-7

#: A floor under ``Id/W`` (A/µm) before taking its log: at ``Vds = 0`` the
#: table holds zero current.
_FLOOR = 1e-30

#: How many times :meth:`IvTable.vgs_for` halves the gate range: about
#: 0.1 pV of a 3.3 V range.
_HALVINGS = 45
#: Rounds of a diode's gate voltage: each reads the table at the drain voltage
#: the round before found.
_DIODE_ROUNDS = 6


@cache
def load_iv_table(path: str) -> "IvTable":
    """A technology's I–V table, read once per file.

    :param path: the table file, as the tech YAML names it.
    :returns: the table.
    """
    return IvTable(path)


def _bracket(axis: np.ndarray, x: float) -> tuple[int, float]:
    """The upper index of the two axis points around ``x`` and the fraction
    of the way from the lower one, ``x`` clamped to the axis.

    :param axis: the grid axis, a 1-D array in ascending order.
    :param x: the value to place on it, in the axis's unit.
    :returns: ``(j, t)``: ``x`` lies between ``axis[j-1]`` and ``axis[j]``,
        the fraction ``t`` (0 to 1) of the way from the first.
    """
    x = float(np.clip(x, axis[0], axis[-1]))
    j = int(np.clip(np.searchsorted(axis, x), 1, axis.size - 1))
    return j, (x - axis[j - 1]) / (axis[j] - axis[j - 1])


class IvTable:
    """Interpolating large-signal I–V table for both NMOS and PMOS."""

    def __init__(self, path: Path | str):
        """Load the committed ``*_iv.npz`` table from ``path``.

        :param path: the table file.
        """
        data = np.load(path)
        self.l_axis: np.ndarray = data["l_axis"]
        self.vgs_axis: np.ndarray = data["vgs_axis"]
        self.vds_axis: np.ndarray = data["vds_axis"]
        self._id_w = {dtype: data[f"{dtype}_id_w"].astype(float) for dtype in ("nmos", "pmos")}

    def _at_length(self, dtype: str, l_um: float) -> np.ndarray:
        """The ``(n_vgs, n_vds)`` grid at ``l_um``, between the two nearest
        lengths in ``log Id/W`` (clamped to the axis).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param l_um: channel length in µm.
        :returns: ``|Id|/W`` in A/µm over ``vgs_axis`` and ``vds_axis``.
        """
        grid = self._id_w[dtype]
        j, t = _bracket(self.l_axis, l_um)
        low, high = np.log(np.maximum(grid[j - 1], _FLOOR)), np.log(np.maximum(grid[j], _FLOOR))
        return np.exp(low * (1.0 - t) + high * t)

    def log_id_per_w(self, dtype: str, l_um: float) -> np.ndarray:
        """The whole grid at one length, for a caller that reads many bias
        points of one device.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param l_um: channel length in µm.
        :returns: ``ln(|Id|/W)`` with ``Id/W`` in A/µm, shaped
            ``(n_vgs, n_vds)`` over ``vgs_axis`` and ``vds_axis``.
        """
        return np.log(np.maximum(self._at_length(dtype, l_um), _FLOOR))

    def id_per_w(self, dtype: str, l_um: float, vgs: float, vds: float) -> float:
        """Drain current per µm of width at a bias point.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param l_um: channel length in µm.
        :param vgs: gate-source voltage magnitude in V.
        :param vds: drain-source voltage magnitude in V.
        :returns: ``|Id|/W`` in A/µm, each axis clamped to the table.
        """
        grid = self._at_length(dtype, l_um)
        jg, tg = _bracket(self.vgs_axis, vgs)
        jd, td = _bracket(self.vds_axis, vds)
        log_rows = np.log(np.maximum(grid[jg - 1 : jg + 1], _FLOOR))
        rows = np.exp(log_rows[0] * (1.0 - tg) + log_rows[1] * tg)
        return float(rows[jd - 1] * (1.0 - td) + rows[jd] * td)

    def r_on_w(self, dtype: str, l_um: float, vgs: float) -> float:
        """A switch's on-resistance times its width, at small ``Vds``.

        Read from the first drain step above 0 V, where the device is a
        resistor: ``R·W = Vds / (Id/W)``.  A switch ``w_um`` wide has
        ``R = r_on_w / w_um``.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param l_um: channel length in µm.
        :param vgs: gate-source voltage magnitude in V, e.g. ``vdd``.
        :returns: Ω·µm.
        """
        vds = float(self.vds_axis[1])
        return vds / self.id_per_w(dtype, l_um, vgs, vds)

    def vgs_for(self, dtype: str, l_um: float, id_per_w: float, vds: float) -> float:
        """The gate-source voltage at which a device carries a current, at a
        drain voltage: :meth:`id_per_w` turned round.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param l_um: channel length in µm.
        :param id_per_w: ``|Id|/W`` in A/µm.
        :param vds: drain-source voltage magnitude in V.
        :returns: ``|Vgs|`` in V, found by halving the table's gate range
            (the current rises with ``Vgs``); clamped to the table.
        """
        low, high = float(self.vgs_axis[0]), float(self.vgs_axis[-1])
        for _ in range(_HALVINGS):
            mid = 0.5 * (low + high)
            if self.id_per_w(dtype, l_um, mid, vds) < id_per_w:
                low = mid
            else:
                high = mid
        return 0.5 * (low + high)

    def diode_vgs(self, dtype: str, l_um: float, id_per_w: float) -> float:
        """The gate voltage of a diode-connected device carrying a current.

        Its drain is on its gate, so the two voltages are one:
        :meth:`vgs_for` read at its own answer.

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param l_um: channel length in µm.
        :param id_per_w: ``|Id|/W`` in A/µm.
        :returns: ``|Vgs|`` in V.
        """
        vgs = float(self.vgs_axis[-1]) / 2.0
        for _ in range(_DIODE_ROUNDS):
            vgs = self.vgs_for(dtype, l_um, id_per_w, vgs)
        return vgs

    def vth(self, dtype: str, l_um: float) -> float:
        """Threshold voltage: the ``|Vgs|`` at which ``Id/W`` reaches
        :data:`VTH_CURRENT_DENSITY` ``/ L``, with the drain at the top of the
        table (saturated).

        :param dtype: ``"nmos"`` or ``"pmos"``.
        :param l_um: channel length in µm.
        :returns: V, interpolated in ``log Id/W`` between gate steps.
        """
        column = self._at_length(dtype, l_um)[:, -1]
        target = VTH_CURRENT_DENSITY / l_um
        k = int(np.argmax(column >= target))
        t = (np.log(target) - np.log(column[k - 1])) / (np.log(column[k]) - np.log(column[k - 1]))
        return float(self.vgs_axis[k - 1] + t * (self.vgs_axis[k] - self.vgs_axis[k - 1]))
