"""Measure a sized StrongARM in ngspice: one clocked transient for the timing
and the energy, and a Monte Carlo of clocked transients for the offset.

The bench clocks the comparator through :data:`DECISIONS` decisions plus a
first one it discards, which starts from the operating point rather than from
a previous decision.  The input's sign follows :data:`SIGNS`, switching in
the middle of a reset, so each sign is decided once after a decision the same
way and once after one the other way.  A StrongARM that remembers its last
decision can get either history wrong.  Ideal sources drive the clock
(:func:`~.waveform.pulse_source`) and the inputs, and ``cl`` loads each
output.

The definitions are the sizer's (:mod:`~.timing`):

* **Decision delay.**  From the clock's evaluation edge at 50 % until
  ``|outp − outn|`` reaches ``vdd/2``; the worst of the measured decisions,
  so of both input signs.
* **Decision sign.**  At the end of each evaluation phase ``outp − outn``
  must be more than ``vdd/2`` the input's way.  The decisions that are not
  are counted in ``wrong_decisions``, for the designer to fail.
* **Energy per decision.**  The energy drawn from ``vdd`` over the measured
  periods (evaluation plus reset), divided by their number.
* **Reset time.**  From the clock's reset edge at 50 % until every reset
  node is within 10 % of the rail it resets to, the worst reset: the two
  outputs, and the input pair's drains on the four-switch reset.  An
  NMOS-input StrongARM resets its latch to ``vdd``, a PMOS-input one to
  ground; an output buffer inverts the outputs' rail.
* **Input-referred offset.**  Measured only when the spec bounds it
  (``offset_max_v``), since it costs :data:`OFFSET_STEPS` transients of
  :data:`OFFSET_DRAWS` comparators each.  Every copy of the comparator in the
  deck gets its own draw of the PDK's device mismatch, and a constant input
  of its own.  A bisection on each copy's input finds where its decision
  flips: that input is the copy's offset.  The metric is the standard
  deviation of the offsets over the draws.
"""
from __future__ import annotations

import numpy as np

from ..models import SizingResult, TechParams
from ..spice.netlist import dut, inject_sizes, parse_subckt
from ..spice.ngspice import run
from ..spice.waveform import crossings, pulse_source, window_average
from .models import COMPARATOR_METRICS, ComparatorSpec

#: The input's sign at each decision, the first one discarded: every sign
#: once after the same sign and once after the other.
SIGNS = (+1, +1, -1, -1, +1)
#: How many decisions are measured.
DECISIONS = len(SIGNS) - 1
#: When the first evaluation edge starts, in s.
START_S = 1e-9
#: Output points per clock period; the solver's steps are capped at the same
#: spacing.
POINTS_PER_PERIOD = 2000
#: The reset band: a reset node is reset once within this fraction of ``vdd``
#: of its rail.
RESET_BAND = 0.1

#: Mismatch draws the offset is measured over, all in one deck.  The standard
#: deviation of 32 draws is itself uncertain by about 13 %.
OFFSET_DRAWS = 32
#: ngspice's random seed for those draws: every run repeats the same draws.
OFFSET_SEED = 1
#: The largest offset the bisection can find, in V either side of zero.
OFFSET_BRACKET_V = 0.3
#: Bisection steps, each halving a draw's bracket: 12 leave about 0.15 mV.
OFFSET_STEPS = 12
#: Output points per clock period in the offset's transients, which only read
#: which way each comparator decided.
OFFSET_POINTS_PER_PERIOD = 500

_NETMAP = {"clk": "clk", "inp": "inp", "inn": "inn", "outp": "outp", "outn": "outn",
           "vdd!": "vdd", "gnd!": "0"}
_INTERNAL = ("net_int1", "net_int2")
_OPTIONS = ".options reltol=1e-4\n"


def simulate_comparator(netlist_text: str, result: SizingResult, tech: TechParams,
                        spec: ComparatorSpec, corner: str | None = None) -> dict:
    """Measure a sized StrongARM's metrics in ngspice.

    :param netlist_text: the comparator's flat, unsized netlist.
    :param result: its sizing
        (:func:`~circuitgenome.sizer.comparator.sizer.size_comparator`).
    :param tech: the technology.
    :param spec: the comparator spec.
    :param corner: the PDK corner; ``None`` for the technology's nominal one.
    :returns: one entry per :data:`~.models.COMPARATOR_METRICS` key, ``None``
        for a metric that could not be measured, and for the offset when the
        spec does not bound it; ``wrong_decisions``, how many of the
        :data:`DECISIONS` measured decisions did not follow the input
        (``None`` when the run failed); and ``notes`` explaining each
        ``None`` of a metric the bench tried to measure.
    :raises ValueError: when the spec bounds the offset and ``tech`` has no
        device mismatch model to draw from.
    """
    name, ports, body = parse_subckt(netlist_text)
    body = inject_sizes(body, result)
    nmos_input = any(line.split()[0] == "m1_clocked_tail" and line.split()[3] == "gnd!"
                     for line in body)
    buffered = any(line.split()[0].endswith("_output_buffer") for line in body)
    resets_internal = any(line.split()[0] == "m3_reset" for line in body)
    probes = ["v(outp)", "v(outn)", "i(Vsup)"]
    if resets_internal:
        probes += [f"v(xdut.{n})" for n in _INTERNAL]
    table = run(_deck(tech, name, ports, body, spec, nmos_input, probes, corner))
    if table is None:
        measured = {m.key: None for m in COMPARATOR_METRICS}
        measured["wrong_decisions"] = None
        measured["notes"] = ["the clocked transient did not finish"]
        return measured
    t = table[:, 0]
    columns = {probe: table[:, 2 * k + 1] for k, probe in enumerate(probes)}
    diff = columns["v(outp)"] - columns["v(outn)"]

    period = 1.0 / spec.f_clk
    latch_rail = spec.vdd if nmos_input else 0.0
    output_rail = (spec.vdd - latch_rail) if buffered else latch_rail
    reset_nodes = [(columns["v(outp)"], output_rail), (columns["v(outn)"], output_rail)]
    if resets_internal:
        reset_nodes += [(columns[f"v(xdut.{n})"], latch_rail) for n in _INTERNAL]

    delays, resets, wrong = [], [], 0
    for k in range(1, DECISIONS + 1):
        edge = START_S + spec.t_rise / 2 + k * period
        sign = SIGNS[k]
        evaluating = (t >= edge) & (t < edge + period / 2)
        split = crossings(t[evaluating], np.abs(diff[evaluating]), spec.vdd / 2, "rising")
        delays.append(float(split[0] - edge) if split.size else None)
        end = float(np.interp(edge + period / 2 - spec.t_rise, t, diff))
        wrong += sign * end <= spec.vdd / 2
        resets.append(_reset_time(t, reset_nodes, edge + period / 2, edge + period, spec))

    first = START_S + spec.t_rise / 2 + period
    supply = -window_average(t, columns["i(Vsup)"], first, first + DECISIONS * period)
    measured = {
        "delay_s": max(delays) if None not in delays else None,
        "energy_j": supply * spec.vdd * period,
        "reset_s": max(resets) if None not in resets else None,
        "offset_sigma_v": None,
        "wrong_decisions": wrong,
    }
    notes = []
    if measured["delay_s"] is None:
        notes.append("Decision delay not measured: the outputs did not split by vdd/2")
    if measured["reset_s"] is None:
        notes.append("Reset time not measured: a node did not reset before the next decision")
    if spec.offset_max_v is not None:
        measured["offset_sigma_v"], note = _offset_sigma(
            lambda inputs: _decides_high(tech, name, ports, body, spec, nmos_input,
                                         inputs, corner))
        if note:
            notes.append(note)
    measured["notes"] = notes
    return measured


def _offset_sigma(decides_high) -> tuple[float | None, str | None]:
    """The spread of the input-referred offset over :data:`OFFSET_DRAWS`
    mismatch draws, by a bisection on each draw's input.

    Each draw starts bracketed by ``±OFFSET_BRACKET_V``.  A step puts every
    draw's input at the middle of its bracket and keeps the half the flip is
    in: the lower half when the draw decided high, the upper one otherwise.

    :param decides_high: called with one differential input per draw, in V;
        returns whether each draw decided ``outp`` above ``outn``, or ``None``
        when the run failed.
    :returns: ``(sigma, note)``: the standard deviation of the offsets in V,
        or ``None`` with the reason it was not measured.
    """
    low = np.full(OFFSET_DRAWS, -OFFSET_BRACKET_V)
    high = np.full(OFFSET_DRAWS, OFFSET_BRACKET_V)
    for _ in range(OFFSET_STEPS):
        middle = (low + high) / 2
        decided = decides_high(middle)
        if decided is None:
            return None, "Offset not measured: a clocked transient did not finish"
        low, high = np.where(decided, low, middle), np.where(decided, middle, high)
    offsets = (low + high) / 2
    # A draw that decided the same way at every step ends at the bracket's
    # edge: its decision never flipped inside the bracket.
    outside = int(np.sum(np.abs(offsets) > OFFSET_BRACKET_V - (high - low)))
    if outside:
        return None, (f"Offset not measured: {outside} of {OFFSET_DRAWS} mismatch draws "
                      f"did not flip within ±{OFFSET_BRACKET_V * 1e3:.0f} mV")
    return float(np.std(offsets, ddof=1)), None


def _decides_high(tech: TechParams, name: str, ports: list[str], body: list[str],
                  spec: ComparatorSpec, nmos_input: bool, inputs: np.ndarray,
                  corner: str | None) -> np.ndarray | None:
    """Clock one mismatched copy of the comparator per input and read which
    way each decides.

    Every copy has its own inputs and loads and shares the supply and the
    clock, which are ideal sources.  The copies decide twice and the second
    decision is read, at the instant the main bench reads a decision's sign.

    :param tech: the technology; it must have a mismatch model.
    :param name: the comparator subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the comparator spec.
    :param nmos_input: whether it evaluates while ``clk`` is high.
    :param inputs: each copy's constant differential input ``inp − inn`` in V.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: whether each copy's ``outp`` ended above its ``outn``; ``None``
        when the run did not finish.
    """
    period = 1.0 / spec.f_clk
    copies, probes = "", []
    for k, v_in in enumerate(inputs):
        nets = {**_NETMAP, **{p: f"{p}{k}" for p in ("inp", "inn", "outp", "outn")}}
        copies += (f"Vinp{k} inp{k} 0 dc {spec.vcm + v_in / 2:.9g}\n"
                   f"Vinn{k} inn{k} 0 dc {spec.vcm - v_in / 2:.9g}\n"
                   f"Cp{k} outp{k} 0 {spec.cl}\nCn{k} outn{k} 0 {spec.cl}\n"
                   f"Xdut{k} {' '.join(nets[p] for p in ports)} {name}\n")
        probes.append(f"v(outp{k},outn{k})")
    step = period / OFFSET_POINTS_PER_PERIOD
    read = START_S + spec.t_rise / 2 + 1.5 * period - spec.t_rise
    table = run(dut(tech, name, body, corner, OFFSET_SEED).replace("__PORTS__", " ".join(ports))
                + _supply_and_clock(spec, nmos_input) + copies + _OPTIONS
                + f".control\ntran {step:g} {START_S + spec.t_rise + 2 * period:g} 0 {step:g}\n"
                + f"wrdata __OUT__ {' '.join(probes)}\n.endc\n.end\n")
    if table is None:
        return None
    return np.array([np.interp(read, table[:, 0], table[:, 2 * k + 1]) > 0
                     for k in range(len(inputs))])


def _supply_and_clock(spec: ComparatorSpec, nmos_input: bool) -> str:
    """The supply and the clock every comparator bench shares.

    :param spec: the comparator spec.
    :param nmos_input: whether the comparator evaluates while ``clk`` is high.
    :returns: the two source lines; the first evaluation edge starts at
        :data:`START_S`.
    """
    reset_level, evaluate_level = (0.0, spec.vdd) if nmos_input else (spec.vdd, 0.0)
    return (f"Vsup vdd 0 dc {spec.vdd}\n"
            + pulse_source("Vclk", "clk", reset_level, evaluate_level, 1.0 / spec.f_clk,
                           spec.t_rise, START_S) + "\n")


def _deck(tech: TechParams, name: str, ports: list[str], body: list[str],
          spec: ComparatorSpec, nmos_input: bool, probes: list[str],
          corner: str | None) -> str:
    """The clocked transient around the sized comparator.

    :param tech: the technology.
    :param name: the comparator subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the comparator spec.
    :param nmos_input: whether it evaluates while ``clk`` is high.
    :param probes: the vectors to write.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: the deck text.
    """
    period = 1.0 / spec.f_clk
    # SIGNS as a pulse: + for two periods, − for two, flipping in mid-reset.
    flip = START_S + 1.75 * period
    half = spec.overdrive_v / 2
    inputs = "".join(
        f"V{port} {port} 0 PULSE({spec.vcm + s * half:g} {spec.vcm - s * half:g} {flip:g} "
        f"{spec.t_rise:g} {spec.t_rise:g} {2 * period - spec.t_rise:g} {4 * period:g})\n"
        for port, s in (("inp", 1), ("inn", -1)))
    step = period / POINTS_PER_PERIOD
    stop = START_S + spec.t_rise + (DECISIONS + 1) * period
    return (dut(tech, name, body, corner).replace("__PORTS__", " ".join(ports))
            + _supply_and_clock(spec, nmos_input)
            + inputs + f"Cp outp 0 {spec.cl}\nCn outn 0 {spec.cl}\n"
            + f"Xdut {' '.join(_NETMAP[p] for p in ports)} {name}\n" + _OPTIONS
            + f".control\ntran {step:g} {stop:g} 0 {step:g}\n"
            + f"wrdata __OUT__ {' '.join(probes)}\n.endc\n.end\n")


def _reset_time(t: np.ndarray, nodes: list[tuple[np.ndarray, float]], edge: float,
                deadline: float, spec: ComparatorSpec) -> float | None:
    """How long after a reset edge the last reset node settles within
    :data:`RESET_BAND` of its rail.

    :param t: the sample times.
    :param nodes: each reset node's waveform and the rail it resets to.
    :param edge: the reset edge's 50 % time.
    :param deadline: the next evaluation edge, by which it must have reset.
    :param spec: the comparator spec.
    :returns: the reset time in s; ``None`` when a node is still outside the
        band at the deadline.
    """
    window = (t >= edge) & (t < deadline)
    tw, band = t[window], RESET_BAND * spec.vdd
    worst = 0.0
    for v, rail in nodes:
        outside = np.abs(v[window] - rail) > band
        if outside[-1]:
            return None
        if outside.any():
            k = int(np.flatnonzero(outside)[-1])
            # The settling instant, between the last sample outside and the next.
            level = rail + band if v[window][k] > rail else rail - band
            settle = crossings(tw[k:k + 2], v[window][k:k + 2], level)
            worst = max(worst, float(settle[0] if settle.size else tw[k + 1]) - edge)
    return worst
