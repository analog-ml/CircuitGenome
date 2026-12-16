"""Measure a sized charge pump in ngspice.

Every bench wraps the sized pump in the same rig: the supply and the
reference current (:func:`~circuitgenome.sizer.spice.rig.supply_and_bias`),
a source on each logic input, and a voltage source that holds the output.
The current through that last source is what the pump delivers.  In a
phase-locked loop the output sits on a large capacitor and barely moves
during one pulse, which a held voltage stands for.

* **Current error, up/down mismatch.**  Two DC sweeps of the output over the
  spec's range, one with UP held active and one with DOWN, read by the
  functions the sizer's prediction uses
  (:func:`~.held_pump.current_error`, :func:`~.held_pump.current_mismatch`)
  at the same output voltages (:func:`~.held_pump.output_levels`).
* **Power.**  A third sweep with both switches off: the supply current with
  the output mid-range.
* **Pulse charge error, net charge.**  One run in time with the output held
  mid-range and three pulses, each ``t_pulse`` long: UP alone, DOWN alone,
  then both together.  The charge each delivers is the output current added
  up from the pulse's start until the next pulse's
  (:func:`read_charges`), so it includes what trickles out of the pump's
  inner nodes after the switch has opened.
"""
from __future__ import annotations

import numpy as np

from ..models import SizingResult, TechParams
from ..spice.netlist import dut, inject_sizes, parse_subckt
from ..spice.ngspice import run
from ..spice.rig import iref_sink, supply_and_bias
from ..spice.waveform import window_average
from .held_pump import OUTPUT_LEVELS, at_mid_range, current_error, current_mismatch
from .models import CHARGE_PUMP_METRICS, ChargePumpSpec

#: A logic edge's length, as a fraction of the pulse.
EDGE_FRACTION = 0.01
#: How long the pump is left alone after each pulse, in pulse lengths, for
#: the charge still on its inner nodes to come out.
SETTLE_PULSES = 20
#: The longest time step, as a fraction of the pulse.
STEP_FRACTION = 0.005
#: The pulses of the run in time, in order: whether UP and DOWN are active.
PULSES = ((True, False), (False, True), (True, True))
#: The pump's ports as the rig names its nets.
_NETMAP = {"vdd!": "vdd", "gnd!": "0"}


def _deck(tech: TechParams, name: str, ports: list[str], body: list[str],
          spec: ChargePumpSpec, rig: str, control: str, corner: str | None) -> str:
    """A full deck around the sized pump.

    :param tech: the technology.
    :param name: the pump subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the charge pump spec (supply, reference current).
    :param rig: the sources on ``upb``, ``dn`` and ``out``, each line ending
        in a newline.
    :param control: the ``.control`` block's commands.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: the deck text.
    """
    return (dut(tech, name, body, corner).replace("__PORTS__", " ".join(ports))
            + supply_and_bias(spec.vdd, spec.ibias, sink=iref_sink(body)) + rig
            + f"Xdut {' '.join(_NETMAP.get(p, p) for p in ports)} {name}\n"
            + f".control\n{control}\n.endc\n.end\n")


def _held(args: tuple, up: bool, down: bool) -> tuple[np.ndarray, np.ndarray] | None:
    """The pump's output and supply currents over the output range, with its
    switches held.

    :param args: ``(tech, name, ports, body, spec, corner)``.
    :param up: whether UP is active (``upb`` low).
    :param down: whether DOWN is active (``dn`` high).
    :returns: ``(current into the output, current from the supply)`` in A at
        each of :func:`~.held_pump.output_levels`; ``None`` when the run
        fails.
    """
    tech, name, ports, body, spec, corner = args
    step = (spec.vout_max - spec.vout_min) / (OUTPUT_LEVELS - 1)
    rig = (f"Vupb upb 0 dc {spec.vss if up else spec.vdd}\n"
           f"Vdn dn 0 dc {spec.vdd if down else spec.vss}\n"
           f"Vout out 0 dc {spec.vout_mid}\n")
    control = (f"dc Vout {spec.vout_min} {spec.vout_max + step / 2} {step}\n"
               "wrdata __OUT__ i(Vout) i(Vsup)")
    table = run(_deck(tech, name, ports, body, spec, rig, control, corner))
    if table is None or len(table) < OUTPUT_LEVELS:
        return None
    return table[:OUTPUT_LEVELS, 1], -table[:OUTPUT_LEVELS, 3]


def pulse_times(t_pulse: float) -> tuple[list[float], float]:
    """When the run in time's pulses start, and when it ends.

    :param t_pulse: the pulse length in s.
    :returns: ``(each pulse's start in s, the run's end in s)``.  A pulse's
        window runs from its start to the next one's, one pulse plus
        :data:`SETTLE_PULSES` later; the first starts one pulse in.
    """
    window = (1 + SETTLE_PULSES) * t_pulse
    starts = [t_pulse + k * window for k in range(len(PULSES))]
    return starts, starts[-1] + window


def _logic(t_pulse: float, low: float, high: float, active: list[bool]) -> str:
    """A logic input's waveform over the run in time, as a ``PWL`` source's
    points.

    :param t_pulse: the pulse length in s.
    :param low: the input's level in V while it is not active.
    :param high: its level while it is active.
    :param active: for each of :data:`PULSES`, whether this input pulses.
    :returns: the ``time value`` pairs.  A pulse is ``t_pulse`` long between
        the middles of its two edges.
    """
    edge = EDGE_FRACTION * t_pulse
    points = [(0.0, low)]
    for start, on in zip(pulse_times(t_pulse)[0], active):
        if on:
            points += [(start, low), (start + edge, high),
                       (start + t_pulse, high), (start + t_pulse + edge, low)]
    return " ".join(f"{t:.12g} {v:g}" for t, v in points)


def read_charges(time_s: np.ndarray, current_a: np.ndarray, t_pulse: float) -> list[float]:
    """The charge each pulse of the run in time delivered.

    :param time_s: the sample times in s.
    :param current_a: the current into the output at those times, in A.
    :param t_pulse: the pulse length in s.
    :returns: one charge in C per pulse of :data:`PULSES`: the current added
        up from the pulse's start to the next pulse's, or to the last sample
        for the last pulse.
    """
    starts, _ = pulse_times(t_pulse)
    return [window_average(time_s, current_a, start, stop) * (stop - start)
            for start, stop in zip(starts, [*starts[1:], float(time_s[-1])])]


def charge_metrics(charges: list[float], spec: ChargePumpSpec) -> dict:
    """The two pulse metrics, from the three pulses' charges.

    :param charges: the charge in C delivered by the UP pulse, the DOWN
        pulse and the two together (:func:`read_charges`).
    :param spec: the charge pump spec.
    :returns: ``pulse_charge_error``, how far the UP or the DOWN charge sits
        from ``icp · t_pulse`` as a fraction of it, the worse of the two; and
        ``net_charge_c``, the size of the charge the two together leave.
    """
    up, down, both = charges
    ideal = spec.icp * spec.t_pulse
    return {"pulse_charge_error": max(abs(up - ideal), abs(-down - ideal)) / ideal,
            "net_charge_c": abs(both)}


def _pulsed(args: tuple) -> list[float] | None:
    """The three pulses' charges, with the output held mid-range.

    :param args: ``(tech, name, ports, body, spec, corner)``.
    :returns: the charges in C (:func:`read_charges`); ``None`` when the run
        fails.
    """
    tech, name, ports, body, spec, corner = args
    t_pulse = spec.t_pulse
    rig = (f"Vupb upb 0 PWL({_logic(t_pulse, spec.vdd, spec.vss, [up for up, _ in PULSES])})\n"
           f"Vdn dn 0 PWL({_logic(t_pulse, spec.vss, spec.vdd, [down for _, down in PULSES])})\n"
           f"Vout out 0 dc {spec.vout_mid}\n")
    step = STEP_FRACTION * t_pulse
    control = (f"tran {step:.12g} {pulse_times(t_pulse)[1]:.12g} 0 {step:.12g}\n"
               "wrdata __OUT__ i(Vout)")
    table = run(_deck(tech, name, ports, body, spec, rig, control, corner))
    if table is None or len(table) < 2:
        return None
    return read_charges(table[:, 0], table[:, 1], t_pulse)


def simulate_charge_pump(netlist_text: str, result: SizingResult, tech: TechParams,
                         spec: ChargePumpSpec, corner: str | None = None) -> dict:
    """Measure a sized charge pump's metrics in ngspice.

    :param netlist_text: the pump's flat, unsized netlist.
    :param result: its sizing
        (:func:`~circuitgenome.sizer.charge_pump.sizer.size_charge_pump`).
    :param tech: the technology.
    :param spec: the charge pump spec.
    :param corner: the PDK corner; ``None`` for the technology's nominal one.
    :returns: one entry per :data:`~.models.CHARGE_PUMP_METRICS` key,
        ``None`` for a metric that could not be measured, and ``notes``
        naming each of those.
    """
    measured: dict = {m.key: None for m in CHARGE_PUMP_METRICS}
    name, ports, body = parse_subckt(netlist_text)
    args = (tech, name, ports, inject_sizes(body, result), spec, corner)
    up, down, rest = _held(args, True, False), _held(args, False, True), _held(args, False, False)
    if up is not None and down is not None:
        measured["current_error"] = current_error(up[0], -down[0], spec.icp)
        measured["current_mismatch"] = current_mismatch(up[0], -down[0], spec.icp)
    if rest is not None:
        measured["power_w"] = spec.vdd * at_mid_range(rest[1])
    charges = _pulsed(args)
    if charges is not None:
        measured.update(charge_metrics(charges, spec))
    measured["notes"] = [f"{m.label} not measured" for m in CHARGE_PUMP_METRICS
                         if measured[m.key] is None]
    return measured
