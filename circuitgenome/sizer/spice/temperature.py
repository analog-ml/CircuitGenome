"""Temperature in a deck: one temperature, or a sweep over it.

Every deck runs at ngspice's default temperature, 27 °C, unless it says
otherwise, and the gm/Id and I–V tables are measured there.  A reference is
judged over a temperature range, so its benches need two things more:

* **One temperature.**  :func:`at_temperature` gives the deck line that runs
  a circuit at a temperature.  For the default it gives nothing, so a deck
  that asks for no temperature is the deck it always was.
* **A sweep.**  :func:`temperature_sweep` gives the ``.control`` commands
  that solve the DC operating point at each temperature of a range in one
  run, and :func:`read_sweep` reads the table that run writes.

A quantity that moves by millivolts over the whole range needs the solver
held tighter than its defaults
(:data:`~circuitgenome.sizer.spice.ngspice.PRECISE_OPTIONS`): with the
defaults a diode's voltage comes out a few tenths of a millivolt off, by an
amount that depends on the sweep's step.
"""
from __future__ import annotations

import numpy as np


def at_temperature(temp_c: float | None) -> str:
    """The deck line that runs a circuit at one temperature.

    :param temp_c: the temperature in °C; ``None`` for ngspice's default,
        27 °C.
    :returns: the line, or nothing for ``None``.
    """
    return "" if temp_c is None else f".options temp={temp_c:g}\n"


def temperature_grid(temp_min_c: float, temp_max_c: float, step_c: float) -> np.ndarray:
    """The temperatures a sweep solves at.

    :param temp_min_c: the first temperature in °C.
    :param temp_max_c: the last temperature the sweep may reach, in °C.
    :param step_c: the step in °C.
    :returns: the temperatures from ``temp_min_c`` in steps of ``step_c``,
        up to and including ``temp_max_c`` when the range is a whole number
        of steps.
    """
    count = int(np.floor((temp_max_c - temp_min_c) / step_c + 1e-9)) + 1
    return temp_min_c + step_c * np.arange(count)


def temperature_sweep(temp_min_c: float, temp_max_c: float, step_c: float,
                      vectors: list[str]) -> str:
    """The ``.control`` commands of a DC sweep over temperature.

    :param temp_min_c: the first temperature in °C.
    :param temp_max_c: the last temperature in °C.
    :param step_c: the step in °C.
    :param vectors: what to record at each temperature, e.g. ``["v(vref)"]``.
    :returns: the commands, ending in the ``wrdata __OUT__`` line
        :func:`~circuitgenome.sizer.spice.ngspice.run` expects.  The sweep
        stops half a step past the last grid point: ngspice adds the step up,
        and would otherwise end a hair short of it and drop the point.
    """
    last = temperature_grid(temp_min_c, temp_max_c, step_c)[-1]
    return (f"dc temp {temp_min_c:g} {last + step_c / 2:g} {step_c:g}\n"
            f"wrdata __OUT__ {' '.join(vectors)}")


def read_sweep(table: np.ndarray, vectors: int) -> tuple[np.ndarray, np.ndarray]:
    """The temperatures and the recorded values of a sweep's table.

    ``wrdata`` writes each vector as a pair of columns, the sweep variable
    and the value.

    :param table: the table :func:`~circuitgenome.sizer.spice.ngspice.run`
        returned for a :func:`temperature_sweep` deck.
    :param vectors: how many vectors the sweep recorded.
    :returns: ``(temperatures in °C, values)``, the values shaped
        ``(vectors, n_temperatures)``, in the order the sweep named them.
    """
    return table[:, 0], np.stack([table[:, 2 * k + 1] for k in range(vectors)])
