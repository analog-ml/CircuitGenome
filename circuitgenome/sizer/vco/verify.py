"""Measure a sized current-starved ring VCO in ngspice: one transient at each
end of the control range, and more along it and at other supplies when the
spec bounds what they measure.

Each run holds ``vctrl`` at one end, loads the output with ``cl``, and starts
the ring with a kick: ring node ``net_n1`` begins at 0 V (``.ic`` with
``uic``), every other node at 0 V too, so the ring is off balance from the
first instant.  A run lasts :data:`PREDICTED_CYCLES` periods of the predicted
frequency and is read over its last :data:`MEASURED_FRACTION`, after start-up.

* **Frequency.**  The output's rising crossings of ``vdd/2`` in the read
  window: the number of whole periods between the first and the last, over the
  time between them.  Read at ``vctrl_min`` and at ``vctrl_max``.
* **Power at vctrl_max.**  The supply current averaged over those whole
  periods (:func:`~circuitgenome.sizer.spice.waveform.window_average`), times
  ``vdd``.
* **Oscillation.**  In the read window the output must cross ``vdd/2`` at
  least :data:`MIN_CYCLES` times and swing within :data:`SWING_BAND` of both
  rails.  A ring that stalls, or oscillates over part of the supply only, is
  listed in ``not_oscillating``, for the designer to fail.
* **Tuning gain and linearity.**  Measured only when the spec bounds one of
  them.  The frequency is read at every control voltage of the tuning grid
  (:func:`~.ring.tuning_grid`), one run each, and reduced by
  :func:`~.ring.tuning_gain`.  A control voltage inside the range at which
  the ring does not oscillate is listed in ``not_oscillating`` too.
* **Supply sensitivity.**  Measured only when the spec bounds it: the
  frequency at ``vctrl_max`` with the supply :data:`~.ring.SUPPLY_STEP` below
  and above ``vdd`` (:func:`~.ring.supply_sensitivity`).
"""
from __future__ import annotations

import numpy as np

from ..models import SizingResult, TechParams
from ..spice.netlist import dut, inject_sizes, parse_subckt
from ..spice.ngspice import run
from ..spice.waveform import crossings, window_average
from .models import VCO_METRICS, VcoSpec
from .ring import SUPPLY_STEP, supply_sensitivity, tuning_gain, tuning_grid

#: How many periods of the predicted frequency a run lasts.
PREDICTED_CYCLES = 60
#: The fraction of the run, at its end, that is read: start-up is over.
MEASURED_FRACTION = 2 / 3
#: Output points per predicted period; the solver's steps are capped at the
#: same spacing.
POINTS_PER_PERIOD = 200
#: The fewest rising crossings the read window must hold for the ring to count
#: as oscillating.
MIN_CYCLES = 5
#: How close to each rail, as a fraction of ``vdd``, the output must swing.
SWING_BAND = 0.1

_NETMAP = {"vctrl": "vctrl", "out": "out", "vdd!": "vdd", "gnd!": "0"}
_KICK = ".ic v(xdut.net_n1)=0\n"


def simulate_vco(netlist_text: str, result: SizingResult, tech: TechParams,
                 spec: VcoSpec, corner: str | None = None) -> dict:
    """Measure a sized VCO's metrics in ngspice.

    :param netlist_text: the VCO's flat, unsized netlist.
    :param result: its sizing (:func:`~circuitgenome.sizer.vco.sizer.size_vco`);
        its predicted frequencies set each run's length.
    :param tech: the technology.
    :param spec: the VCO spec.
    :param corner: the PDK corner; ``None`` for the technology's nominal one.
    :returns: one entry per :data:`~.models.VCO_METRICS` key, ``None`` for a
        metric that could not be measured, and for the tuning gain, the
        linearity and the supply sensitivity when the spec does not bound
        them; ``not_oscillating``, the control voltages at which the ring did
        not oscillate rail to rail; and ``notes`` explaining each ``None`` of
        a metric the bench tried to measure.
    """
    name, ports, body = parse_subckt(netlist_text)
    body = inject_sizes(body, result)
    measured = {m.key: None for m in VCO_METRICS}
    not_oscillating, notes = [], []

    def reading_at(vctrl: float, f_pred: float, vdd: float = spec.vdd):
        """``(frequency, supply current)`` of one run, or ``None`` with a note."""
        where = (f"vctrl = {round(vctrl, 6)} V"
                 + ("" if vdd == spec.vdd else f", vdd = {round(vdd, 6)} V"))
        table = run(_deck(tech, name, ports, body, spec, vctrl, f_pred, corner, vdd))
        if table is None:
            notes.append(f"the run at {where} did not finish")
            return None
        reading = _read(table[:, 0], table[:, 1], table[:, 3], spec,
                        PREDICTED_CYCLES / f_pred, vdd)
        if reading is None:
            notes.append(f"does not oscillate rail to rail at {where}")
        return reading

    for vctrl, key in ((spec.vctrl_max, "f_high_hz"), (spec.vctrl_min, "f_low_hz")):
        reading = reading_at(vctrl, result.metrics[key])
        if reading is None:
            not_oscillating.append(vctrl)
            continue
        measured[key], supply = reading
        if key == "f_high_hz":
            measured["power_w"] = supply * spec.vdd

    f_low, f_high = result.metrics["f_low_hz"], result.metrics["f_high_hz"]
    if spec.kvco_max_hz_per_v is not None or spec.kvco_linearity_min is not None:
        grid = tuning_grid(spec)
        curve = [measured["f_low_hz"]]
        for vctrl in grid[1:-1] if not not_oscillating else []:
            # Each run's length follows the predicted frequency there, taken
            # on the straight line between the predicted ends.
            f_pred = float(np.interp(vctrl, [grid[0], grid[-1]], [f_low, f_high]))
            reading = reading_at(vctrl, f_pred)
            if reading is None:
                not_oscillating.append(vctrl)
            curve.append(reading and reading[0])
        curve.append(measured["f_high_hz"])
        if None in curve or len(curve) != len(grid):
            notes.append("Tuning gain not measured: the ring does not oscillate over "
                         "the whole control range")
        else:
            measured["kvco_hz_per_v"], measured["kvco_linearity"] = tuning_gain(grid, curve)
    if spec.supply_pushing_max_hz_per_v is not None:
        sides = [reading_at(spec.vctrl_max, f_high, spec.vdd * (1.0 + sign * SUPPLY_STEP))
                 for sign in (-1, +1)]
        if None not in sides:
            measured["supply_pushing_hz_per_v"] = supply_sensitivity(
                sides[0][0], sides[1][0], spec.vdd)
    measured["not_oscillating"] = not_oscillating
    measured["notes"] = notes
    return measured


def _deck(tech: TechParams, name: str, ports: list[str], body: list[str], spec: VcoSpec,
          vctrl: float, f_pred: float, corner: str | None, vdd: float | None = None) -> str:
    """The kicked transient around the sized VCO at one control voltage.

    :param tech: the technology.
    :param name: the VCO subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the VCO spec.
    :param vctrl: the control voltage in V.
    :param f_pred: the predicted frequency there, in Hz, which sets the run's
        length and time step.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :param vdd: the supply in V; the spec's when ``None``.
    :returns: the deck text.
    """
    stop = PREDICTED_CYCLES / f_pred
    step = 1.0 / (f_pred * POINTS_PER_PERIOD)
    return (dut(tech, name, body, corner).replace("__PORTS__", " ".join(ports))
            + f"Vsup vdd 0 dc {vdd or spec.vdd}\nVc vctrl 0 dc {vctrl}\n"
            + f"Cl out 0 {spec.cl}\n"
            + f"Xdut {' '.join(_NETMAP[p] for p in ports)} {name}\n" + _KICK
            + f".control\ntran {step:g} {stop:g} 0 {step:g} uic\n"
            + "wrdata __OUT__ v(out) i(Vsup)\n.endc\n.end\n")


def _read(t: np.ndarray, out: np.ndarray, supply_current: np.ndarray, spec: VcoSpec,
          stop: float, vdd: float | None = None) -> tuple[float, float] | None:
    """The frequency and the average supply current over the read window.

    :param t: the sample times.
    :param out: the output waveform.
    :param supply_current: the supply source's current (negative when it
        sources).
    :param spec: the VCO spec.
    :param stop: the run's end, in s.
    :param vdd: the supply the run was made at, in V; the spec's when
        ``None``.
    :returns: ``(frequency in Hz, supply current in A)``; ``None`` when the
        output does not oscillate rail to rail in the window.
    """
    vdd = vdd or spec.vdd
    window = t >= stop * (1.0 - MEASURED_FRACTION)
    v = out[window]
    band = SWING_BAND * vdd
    rising = crossings(t[window], v, vdd / 2, "rising")
    if rising.size < MIN_CYCLES or v.min() > band or v.max() < vdd - band:
        return None
    first, last = float(rising[0]), float(rising[-1])
    return ((rising.size - 1) / (last - first),
            -window_average(t, supply_current, first, last))
