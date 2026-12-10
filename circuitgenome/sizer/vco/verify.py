"""Measure a sized current-starved ring VCO in ngspice: one transient at each
end of the control range.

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
"""
from __future__ import annotations

import numpy as np

from ..models import SizingResult, TechParams
from ..spice.netlist import dut, inject_sizes, parse_subckt
from ..spice.ngspice import run
from ..spice.waveform import crossings, window_average
from .models import VCO_METRICS, VcoSpec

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
        metric that could not be measured; ``not_oscillating``, the control
        voltages at which the ring did not oscillate rail to rail; and
        ``notes`` explaining each ``None``.
    """
    name, ports, body = parse_subckt(netlist_text)
    body = inject_sizes(body, result)
    measured = {m.key: None for m in VCO_METRICS}
    not_oscillating, notes = [], []
    for vctrl, key in ((spec.vctrl_max, "f_high_hz"), (spec.vctrl_min, "f_low_hz")):
        f_pred = result.metrics[key]
        table = run(_deck(tech, name, ports, body, spec, vctrl, f_pred, corner))
        if table is None:
            not_oscillating.append(vctrl)
            notes.append(f"the run at vctrl = {vctrl} V did not finish")
            continue
        reading = _read(table[:, 0], table[:, 1], table[:, 3], spec,
                        PREDICTED_CYCLES / f_pred)
        if reading is None:
            not_oscillating.append(vctrl)
            notes.append(f"does not oscillate rail to rail at vctrl = {vctrl} V")
            continue
        measured[key], supply = reading
        if key == "f_high_hz":
            measured["power_w"] = supply * spec.vdd
    measured["not_oscillating"] = not_oscillating
    measured["notes"] = notes
    return measured


def _deck(tech: TechParams, name: str, ports: list[str], body: list[str], spec: VcoSpec,
          vctrl: float, f_pred: float, corner: str | None) -> str:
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
    :returns: the deck text.
    """
    stop = PREDICTED_CYCLES / f_pred
    step = 1.0 / (f_pred * POINTS_PER_PERIOD)
    return (dut(tech, name, body, corner).replace("__PORTS__", " ".join(ports))
            + f"Vsup vdd 0 dc {spec.vdd}\nVc vctrl 0 dc {vctrl}\nCl out 0 {spec.cl}\n"
            + f"Xdut {' '.join(_NETMAP[p] for p in ports)} {name}\n" + _KICK
            + f".control\ntran {step:g} {stop:g} 0 {step:g} uic\n"
            + "wrdata __OUT__ v(out) i(Vsup)\n.endc\n.end\n")


def _read(t: np.ndarray, out: np.ndarray, supply_current: np.ndarray, spec: VcoSpec,
          stop: float) -> tuple[float, float] | None:
    """The frequency and the average supply current over the read window.

    :param t: the sample times.
    :param out: the output waveform.
    :param supply_current: the supply source's current (negative when it
        sources).
    :param spec: the VCO spec.
    :param stop: the run's end, in s.
    :returns: ``(frequency in Hz, supply current in A)``; ``None`` when the
        output does not oscillate rail to rail in the window.
    """
    window = t >= stop * (1.0 - MEASURED_FRACTION)
    v = out[window]
    band = SWING_BAND * spec.vdd
    rising = crossings(t[window], v, spec.vdd / 2, "rising")
    if rising.size < MIN_CYCLES or v.min() > band or v.max() < spec.vdd - band:
        return None
    first, last = float(rising[0]), float(rising[-1])
    return ((rising.size - 1) / (last - first),
            -window_average(t, supply_current, first, last))
