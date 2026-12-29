"""Measure a sized sample-and-hold in ngspice.

One run in time carries every metric.  The sized circuit sits in a rig with
its supply and bias current
(:func:`~circuitgenome.sizer.spice.rig.supply_and_bias`), the two clock
phases, the input and the load capacitor ``cl`` on the output, and goes
through five track-and-hold cycles.  The input moves in the middle of each
hold phase, while the switch is open, so the next track phase starts on a
step: from the middle of the range to its bottom, to its top, back to the
bottom, and to the middle again (:func:`cycle_levels`).

* **Acquisition time.**  On the two steps across the whole range, how long
  after the switch closes the output comes to stay within ``settle_tol`` of
  where it ends tracking (:func:`~.tracking.acquired_at`, the reader the
  sizer's prediction uses); the slower of the two.
* **Tracking error.**  Output less input just before the switch opens, at
  each level; the largest.
* **Pedestal.**  The output at the end of the hold phase less the output
  just before the switch opened, at each level; the largest.  It includes
  what little the held voltage droops over the hold phase.
* **Power.**  The supply's average current over the whole run.

The acquisition time is the circuit's, so a longer track phase must not read
it longer.  The clock's edges are short beside the track phase but do not
grow with it (:func:`clock_edge`), and the solver runs at tight tolerances
(:data:`~circuitgenome.sizer.spice.ngspice.PRECISE_OPTIONS`): at ngspice's
default ones its time steps grow with the cycle, and a ringing output is
read too coarsely to see its last swing.
"""
from __future__ import annotations

import numpy as np

from ..models import SizingResult, TechParams
from ..spice.netlist import dut, inject_sizes, parse_subckt
from ..spice.ngspice import PRECISE_OPTIONS, run
from ..spice.rig import iref_sink, supply_and_bias
from ..spice.waveform import window_average
from .models import SAMPLE_HOLD_METRICS, SampleHoldSpec
from .tracking import STEP_EDGE_S, acquired_at

#: A clock edge's length, as a fraction of the track phase; at most the edge
#: the prediction steps its input in (:data:`~.tracking.STEP_EDGE_S`).
EDGE_FRACTION = 0.001
#: How long the input takes to move between two levels, in clock edges.
INPUT_EDGES = 10
#: How long before a clock edge the output is read, in clock edges.
READ_EDGES = 2
#: The longest time step, as a fraction of one cycle.
STEP_FRACTION = 0.0005
#: The circuit's ports as the rig names its nets.
_NETMAP = {"vdd!": "vdd", "gnd!": "0"}


def clock_edge(spec: SampleHoldSpec) -> float:
    """How long a clock edge takes.

    The acquisition time is read from the start of the edge that closes the
    switch, so an edge that grew with the track phase would add to it.

    :param spec: the sample-and-hold spec.
    :returns: the edge in s: :data:`EDGE_FRACTION` of the track phase, at
        most :data:`~.tracking.STEP_EDGE_S`.
    """
    return min(EDGE_FRACTION * spec.t_track, STEP_EDGE_S)


def cycle_levels(spec: SampleHoldSpec) -> list[float]:
    """The input's level in each cycle of the run.

    :param spec: the sample-and-hold spec.
    :returns: the levels in V: the middle of the range, its bottom, its top,
        its bottom and its middle.  The second and third steps cross the
        whole range, one each way.
    """
    return [spec.vin_mid, spec.vin_min, spec.vin_max, spec.vin_min, spec.vin_mid]


def _waveforms(spec: SampleHoldSpec) -> tuple[str, str, str]:
    """The clock's two phases and the input over the run, as ``PWL`` points.

    :param spec: the sample-and-hold spec.
    :returns: ``(clk, clkb, in)``: ``time value`` pairs.  Cycle ``k`` tracks
        from ``k`` periods on, for ``t_track``, then holds; the input moves
        half-way through each hold phase.
    """
    period, edge = spec.t_track + spec.t_hold, clock_edge(spec)
    levels = cycle_levels(spec)
    clock, signal = [(0.0, spec.vdd)], [(0.0, levels[0])]
    for k, level in enumerate(levels):
        start = k * period
        if k:
            clock += [(start, spec.vss), (start + edge, spec.vdd)]
        clock += [(start + spec.t_track, spec.vdd), (start + spec.t_track + edge, spec.vss)]
        if k + 1 < len(levels):
            moves = start + spec.t_track + spec.t_hold / 2.0
            signal += [(moves, level), (moves + INPUT_EDGES * edge, levels[k + 1])]

    def points(pairs, flipped: bool = False) -> str:
        """A waveform's corner points as the text of a ``PWL`` source.

        :param pairs: the ``(time in s, level in V)`` points, in time order.
        :param flipped: write each level as ``vdd`` less it, which turns a
            clock phase into its opposite.
        :returns: the points as ``time value`` pairs, separated by spaces.
        """
        return " ".join(f"{t:.12g} {spec.vdd - v if flipped else v:g}" for t, v in pairs)

    return points(clock), points(clock, flipped=True), points(signal)


def read_cycles(time_s: np.ndarray, output_v: np.ndarray, spec: SampleHoldSpec) -> dict:
    """The three waveform metrics, from the output over the run.

    :param time_s: the sample times in s.
    :param output_v: the output at those times, in V.
    :param spec: the sample-and-hold spec.
    :returns: ``acquisition_time_s`` (``None`` when the output has not
        settled as a full-range track phase ends),
        ``pedestal_v`` and ``tracking_error_v``, the last two as sizes.
    """
    period = spec.t_track + spec.t_hold
    before = READ_EDGES * clock_edge(spec)
    levels, full_range = cycle_levels(spec), spec.vin_max - spec.vin_min
    acquisition, jumps, errors = [], [], []
    for k, level in enumerate(levels):
        start, opens = k * period, k * period + spec.t_track
        tracked = float(np.interp(opens - before, time_s, output_v))
        errors.append(abs(tracked - level))
        held = float(np.interp(min(start + period - before, time_s[-1]), time_s, output_v))
        jumps.append(abs(held - tracked))
        if k and abs(level - levels[k - 1]) > 0.9 * full_range:
            phase = (time_s >= start) & (time_s <= opens - before)
            acquisition.append(acquired_at(time_s[phase], output_v[phase], spec))
    return {"acquisition_time_s": (None if None in acquisition else max(acquisition)),
            "pedestal_v": max(jumps), "tracking_error_v": max(errors)}


def simulate_sample_hold(netlist_text: str, result: SizingResult, tech: TechParams,
                         spec: SampleHoldSpec, corner: str | None = None) -> dict:
    """Measure a sized sample-and-hold's metrics in ngspice.

    :param netlist_text: the circuit's flat, unsized netlist.
    :param result: its sizing
        (:func:`~circuitgenome.sizer.sample_hold.sizer.size_sample_hold`).
    :param tech: the technology.
    :param spec: the sample-and-hold spec.
    :param corner: the PDK corner; ``None`` for the technology's nominal one.
    :returns: one entry per :data:`~.models.SAMPLE_HOLD_METRICS` key,
        ``None`` for a metric that could not be measured, and ``notes``
        naming each of those.
    """
    measured: dict = {m.key: None for m in SAMPLE_HOLD_METRICS}
    name, ports, body = parse_subckt(netlist_text)
    clk, clkb, signal = _waveforms(spec)
    period = spec.t_track + spec.t_hold
    step, end = STEP_FRACTION * period, len(cycle_levels(spec)) * period
    deck = (dut(tech, name, inject_sizes(body, result), corner)
            .replace("__PORTS__", " ".join(ports))
            + supply_and_bias(spec.vdd, spec.ibias, sink=iref_sink(body))
            + f"Vclk clk 0 PWL({clk})\nVclkb clkb 0 PWL({clkb})\nVin in 0 PWL({signal})\n"
            + f"Cl out 0 {spec.cl}\n" + PRECISE_OPTIONS
            + f"Xdut {' '.join(_NETMAP.get(p, p) for p in ports)} {name}\n"
            + f".control\ntran {step:.12g} {end:.12g} 0 {step:.12g}\n"
            + "wrdata __OUT__ v(out) i(Vsup)\n.endc\n.end\n")
    table = run(deck)
    if table is not None and len(table) > 1:
        time_s = table[:, 0]
        measured.update(read_cycles(time_s, table[:, 1], spec))
        measured["power_w"] = -spec.vdd * window_average(time_s, table[:, 3], time_s[0],
                                                         time_s[-1])
    measured["notes"] = [f"{m.label} not measured" for m in SAMPLE_HOLD_METRICS
                         if measured[m.key] is None]
    return measured
