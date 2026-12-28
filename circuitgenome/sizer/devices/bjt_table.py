"""The unit PNP's table.  It answers: at this emitter current and
temperature, what is the voltage from emitter to base?

A bandgap reference is built on a bipolar transistor wired as a diode (base
and collector together), and on two facts about it.  Its voltage falls as it
warms, by about 2 mV per °C.  And two of them run at different current
densities differ by a voltage that *rises* as they warm.  Adding the first to
a scaled-up copy of the second cancels the two slopes.

A foundry PNP is not drawn to order like a MOSFET: the library offers fixed
shapes, and the only freedom is how many are put in parallel.  So a
technology names one **unit PNP** (``device_map: pnp:`` in its tech YAML),
and a PNP's size is a count of them.  ``count`` devices in parallel share
the current equally, so each carries ``current / count``.

A technology that has a unit PNP ships a ``*_bjt.npz``, written by
``scripts/extract_tech.py --bjt`` and named by ``bjt_table:`` in its tech
YAML.

**The grid.**  ``pnp_veb`` is the emitter-base voltage in V of the
diode-connected unit device, shaped ``(n_i, n_temp)``, with ``i_axis`` the
emitter current in A, log-spaced, and ``temp_axis`` the temperature in °C,
uniform.  :class:`BjtTable` reads between the grid points: linearly in
``log I`` (the voltage is close to a straight line over it, ``kT/q`` per
factor of ``e``) and linearly in temperature.  It does not read past the
grid's edges: a bandgap's resistors come from the small difference between
two readings, and a reading held at the edge makes that difference wrong
without looking wrong.
"""
from __future__ import annotations

from functools import cache

import numpy as np

from .iv_table import _bracket

#: How far past the table's edge a reading may land and still count as on
#: it, in ``ln A`` and in °C: rounding in the caller's arithmetic.
_EDGE_SLACK = 1e-9


@cache
def load_bjt_table(path: str) -> "BjtTable":
    """A technology's PNP table, read once per file.

    :param path: the table file, as the tech YAML names it.
    :returns: the table.
    """
    return BjtTable(path)


class BjtTable:
    """The unit PNP's emitter-base voltage over current and temperature.

    :param path: the ``*_bjt.npz`` file.
    """

    def __init__(self, path: str):
        """Load the ``*_bjt.npz`` table from ``path``.

        :param path: the table file.
        """
        data = np.load(path)
        self.i_axis = data["i_axis"].astype(float)
        self.temp_axis = data["temp_axis"].astype(float)
        self._log_i = np.log(self.i_axis)
        self._veb = data["pnp_veb"].astype(float)

    def veb(self, current_a: float, temp_c: float, count: int = 1) -> float:
        """The emitter-base voltage of diode-connected unit PNPs in parallel.

        :param current_a: the total emitter current in A.
        :param temp_c: the temperature in °C.
        :param count: how many unit devices share the current.
        :returns: the voltage in V.
        :raises ValueError: when one device's share of the current, or the
            temperature, is outside the table.
        """
        log_i = float(np.log(current_a / count))
        for axis, value in ((self._log_i, log_i), (self.temp_axis, temp_c)):
            if not axis[0] - _EDGE_SLACK <= value <= axis[-1] + _EDGE_SLACK:
                raise ValueError(
                    f"The PNP table covers {self.i_axis[0]:g} to {self.i_axis[-1]:g} A a "
                    f"device and {self.temp_axis[0]:g} to {self.temp_axis[-1]:g} °C; "
                    f"{current_a / count:g} A a device at {temp_c:g} °C is outside it.")
        i, fi = _bracket(self._log_i, log_i)
        t, ft = _bracket(self.temp_axis, temp_c)
        low = (1.0 - ft) * self._veb[i - 1, t - 1] + ft * self._veb[i - 1, t]
        high = (1.0 - ft) * self._veb[i, t - 1] + ft * self._veb[i, t]
        return float((1.0 - fi) * low + fi * high)
