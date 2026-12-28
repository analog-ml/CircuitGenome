"""The PNP core at DC: its current, its two resistors and the output it
makes, over temperature.

Everything here assumes the op-amp holds the core's two nodes exactly equal
and the three current sources carry exactly the same current.  What is left
is the PNP itself, read from its table
(:mod:`~circuitgenome.sizer.devices.bjt_table`), and two resistors:

* ``r1`` sits between the op-amp's node and a group of ``ratio`` PNPs.  The
  single PNP on the other node carries the same current at ``ratio`` times
  the current density, so its voltage is higher by ``ΔVeb``, close to
  ``(kT/q)·ln(ratio)``.  That difference lies across ``r1`` and sets the
  current of every branch: ``I = ΔVeb / r1``, rising with temperature
  (:func:`branch_current`).
* ``r2`` carries the same current onto a third PNP in the output branch:
  ``vref = Veb + I·r2`` (:func:`reference`).  ``Veb`` falls as the circuit
  warms and ``I·r2`` rises, so one value of ``r2`` makes the output move
  least over the temperature range (:func:`output_resistor`).

The resistors are taken as ideal.  The output depends on their ratio, so a
drift they share cancels.
"""
from __future__ import annotations

import numpy as np

from ..devices.bjt_table import BjtTable

#: The temperature the branch current is set at, and the output error read
#: at, in °C: ngspice's default.
ROOM_C = 27.0
#: The step between the temperatures a drift is read over, in °C: the PNP
#: table's own.
TEMP_STEP_C = 5.0

#: Rounds of the fixed point that finds the branch current.  ``ΔVeb`` barely
#: depends on the current, so each round gains several digits.
_CURRENT_ROUNDS = 12
#: The largest output resistor tried, as a multiple of ``r1``, and the
#: rounds of the search between zero and it.
_R2_MAX_RATIO, _R2_ROUNDS = 40.0, 80


def delta_veb(table: BjtTable, current_a: float, temp_c: float, ratio: int) -> float:
    """How much higher one PNP's voltage is than a group's at the same current.

    :param table: the unit PNP's table.
    :param current_a: the current through each, in A.
    :param temp_c: the temperature in °C.
    :param ratio: how many unit PNPs the group has.
    :returns: the difference in V.
    """
    return table.veb(current_a, temp_c) - table.veb(current_a, temp_c, ratio)


def core_resistor(table: BjtTable, current_a: float, ratio: int) -> float:
    """The resistor over the PNP group that sets the branch current.

    :param table: the unit PNP's table.
    :param current_a: the branch current wanted at :data:`ROOM_C`, in A.
    :param ratio: how many unit PNPs the group has.
    :returns: ``r1`` in Ω.
    """
    return delta_veb(table, current_a, ROOM_C, ratio) / current_a


def branch_current(table: BjtTable, r1_ohm: float, ratio: int, temp_c: float) -> float:
    """The current each branch settles at: where ``I·r1`` equals ``ΔVeb``.

    :param table: the unit PNP's table.
    :param r1_ohm: the resistor over the PNP group, in Ω.
    :param ratio: how many unit PNPs the group has.
    :param temp_c: the temperature in °C.
    :returns: the current in A.
    """
    # Start mid-table, or higher where a large group's share would be off it.
    current = max(float(table.i_axis[len(table.i_axis) // 2]),
                  ratio * float(table.i_axis[0]))
    for _ in range(_CURRENT_ROUNDS):
        current = delta_veb(table, current, temp_c, ratio) / r1_ohm
    return current


def reference(table: BjtTable, r1_ohm: float, r2_ohm: float, ratio: int,
              temps_c: np.ndarray) -> np.ndarray:
    """The output over temperature: one PNP's voltage plus the branch
    current through ``r2``.

    :param table: the unit PNP's table.
    :param r1_ohm: the resistor over the PNP group, in Ω.
    :param r2_ohm: the output branch's resistor, in Ω.
    :param ratio: how many unit PNPs the group has.
    :param temps_c: the temperatures in °C.
    :returns: the output in V at each.
    """
    currents = [branch_current(table, r1_ohm, ratio, t) for t in temps_c]
    return np.array([table.veb(i, t) + i * r2_ohm for i, t in zip(currents, temps_c)])


def drift_ppm_per_c(temps_c: np.ndarray, vref_v: np.ndarray) -> float:
    """A reference's temperature drift, by the box method: how far the
    output moves in all over the range, as parts per million of its mean,
    per degree of the range.

    :param temps_c: the temperatures in °C, rising.
    :param vref_v: the output in V at each.
    :returns: the drift in ppm/°C.
    """
    span = float(temps_c[-1] - temps_c[0])
    return float(np.ptp(vref_v) / np.mean(vref_v) / span * 1e6)


def output_resistor(table: BjtTable, r1_ohm: float, ratio: int,
                    temps_c: np.ndarray) -> float:
    """The output resistor that makes the output move least over temperature.

    The output is ``Veb(T) + r2·I(T)``, a straight line in ``r2`` at each
    temperature, so its total movement has one minimum, found by narrowing
    in on it.

    :param table: the unit PNP's table.
    :param r1_ohm: the resistor over the PNP group, in Ω.
    :param ratio: how many unit PNPs the group has.
    :param temps_c: the temperatures in °C to flatten the output over.
    :returns: ``r2`` in Ω.
    """
    currents = np.array([branch_current(table, r1_ohm, ratio, t) for t in temps_c])
    veb = np.array([table.veb(i, t) for i, t in zip(currents, temps_c)])

    def movement(r2_ohm: float) -> float:
        """How far the output moves in all over the temperatures.

        :param r2_ohm: the output resistor tried, in Ω.
        :returns: the highest output minus the lowest, in V.
        """
        return float(np.ptp(veb + r2_ohm * currents))

    low, high = 0.0, _R2_MAX_RATIO * r1_ohm
    for _ in range(_R2_ROUNDS):
        third = (high - low) / 3.0
        if movement(low + third) < movement(high - third):
            high -= third
        else:
            low += third
    return 0.5 * (low + high)
