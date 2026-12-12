"""Measure a sized StrongARM or double-tail comparator in ngspice: one clocked
transient for the timing, the energy and the kickback, a Monte Carlo of
clocked transients for the offset and another for the noise, and a search
over the input common mode for the range it works in.

The bench clocks the comparator through :data:`DECISIONS` decisions plus a
first one it discards, which starts from the operating point rather than from
a previous decision.  The input's sign follows :data:`SIGNS`, switching in
the middle of a reset, so each sign is decided once after a decision the same
way and once after one the other way.  A StrongARM that remembers its last
decision can get either history wrong.  Ideal sources drive the clock
(:func:`~.waveform.pulse_source`) and the inputs, and ``cl`` loads each
output.  A double-tail comparator's second clock, ``clkb``, is the first one
inverted, with the same edges.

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
  ground; an output buffer inverts the outputs' rail.  A double-tail
  comparator precharges the input pair's drains to the rail a StrongARM
  resets to, and its latch outputs rest at the other one.
* **Input-referred offset.**  Measured only when the spec bounds it
  (``offset_max_v``), since it costs :data:`OFFSET_STEPS` transients of
  :data:`OFFSET_DRAWS` comparators each.  Every copy of the comparator in the
  deck gets its own draw of the PDK's device mismatch, and a constant input
  of its own.  A bisection on each copy's input finds where its decision
  flips: that input is the copy's offset.  The metric is the standard
  deviation of the offsets over the draws.
* **Input common-mode range.**  Measured only when the spec bounds an end of
  it.  The comparator *works* at a common mode when every one of the
  :data:`DECISIONS` decisions there is right and within ``delay_max_s``.  The
  bench first tries both rails and ``vcm``; from ``vcm`` towards a rail it
  does not work at, a bisection finds where it stops.
* **Kickback charge.**  The charge an input takes from its source over one
  evaluation phase: that source's current, summed from the start of the
  clock's evaluation edge to the start of its reset edge.  The larger of the
  two inputs', at the worst of the measured decisions.
* **Input-referred noise.**  Measured only when the spec bounds it
  (``noise_max_v``), since it costs as much as the offset.  ngspice has no
  device noise in a transient, so the bench adds it: across every MOSFET of
  every copy, a current source of white Gaussian noise
  (:func:`_noise_sources`).  Its density follows the device through the
  decision, ``4kT·(γ·gm + gds)`` with the ``gm`` and ``gds`` a noiseless run
  reads at each instant (:func:`_channel_conductances`): ``γ·gm`` is the
  channel's noise in saturation and ``gds`` a switch's in triode.  Every
  copy gets its own noise, the same in every run, and no mismatch.  The
  bisection of the offset then finds the input at which each copy's decision
  flips, and the metric is the standard deviation of those inputs over
  :data:`NOISE_DRAWS` copies.  The noise runs from
  :data:`NOISE_LEAD_PERIODS` of a period before the read decision's
  evaluation edge, to take in the end of the reset, until twice
  ``delay_max_s`` after it.
"""
from __future__ import annotations

import numpy as np

from ..models import SizingResult, TechParams
from ..spice.netlist import dev_prefix, dut, inject_sizes, parse_subckt
from ..spice.ngspice import run
from ..spice.waveform import crossings, pulse_source, window_average
from .models import COMPARATOR_METRICS, ComparatorSpec
from .timing import NOISE_GAMMA, THERMAL_ENERGY_J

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

#: Noise realisations the noise is measured over, all in one deck: as for
#: the offset, the standard deviation of 32 is uncertain by about 13 %.
NOISE_DRAWS = 32
#: The seed of the noise realisations: every run repeats the same noise.
NOISE_SEED = 1
#: The largest noise-shifted flip the bisection can find, in V either side of
#: zero, and its steps: 12 leave about 10 µV.
NOISE_BRACKET_V, NOISE_STEPS = 0.02, 12
#: Noise samples per clock period; between samples the source ramps.
NOISE_POINTS_PER_PERIOD = 2000
#: How long before the evaluation edge the noise starts, in clock periods.
NOISE_LEAD_PERIODS = 0.1

#: Bisection steps towards a rail the comparator does not work at, each
#: halving the bracket from ``vcm``: 8 leave under 1 % of the supply.
INPUT_CM_STEPS = 8

_NETMAP = {"clk": "clk", "clkb": "clkb", "inp": "inp", "inn": "inn", "outp": "outp",
           "outn": "outn", "vdd!": "vdd", "gnd!": "0"}
#: A double-tail comparator's second clock port.
_INVERTED_CLOCK = "clkb"
_INTERNAL = ("net_int1", "net_int2")
_OPTIONS = ".options reltol=1e-4\n"


def simulate_comparator(netlist_text: str, result: SizingResult, tech: TechParams,
                        spec: ComparatorSpec, corner: str | None = None) -> dict:
    """Measure a sized StrongARM's or double-tail comparator's metrics in
    ngspice.

    :param netlist_text: the comparator's flat, unsized netlist.
    :param result: its sizing
        (:func:`~circuitgenome.sizer.comparator.sizer.size_comparator`).
    :param tech: the technology.
    :param spec: the comparator spec.
    :param corner: the PDK corner; ``None`` for the technology's nominal one.
    :returns: one entry per :data:`~.models.COMPARATOR_METRICS` key, ``None``
        for a metric that could not be measured, and for the offset, the
        noise and the input common-mode range when the spec does not bound
        them;
        ``wrong_decisions``, how many of the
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
    double_tail = _INVERTED_CLOCK in ports
    # A double-tail comparator's reset switches are on the input pair's drains.
    resets_internal = double_tail or any(line.split()[0] == "m3_reset" for line in body)
    probes = ["v(outp)", "v(outn)", "i(Vsup)", "i(Vinp)", "i(Vinn)"]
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
    switch_rail = spec.vdd if nmos_input else 0.0      # where the reset switches pull
    latch_rail = (spec.vdd - switch_rail) if double_tail else switch_rail
    output_rail = (spec.vdd - latch_rail) if buffered else latch_rail
    reset_nodes = [(columns["v(outp)"], output_rail), (columns["v(outn)"], output_rail)]
    if resets_internal:
        reset_nodes += [(columns[f"v(xdut.{n})"], switch_rail) for n in _INTERNAL]

    delays, wrong = _read_decisions(t, diff, spec)
    resets = [_reset_time(t, reset_nodes, edge + period / 2, edge + period, spec)
              for edge in _evaluation_edges(spec)]

    first = START_S + spec.t_rise / 2 + period
    supply = -window_average(t, columns["i(Vsup)"], first, first + DECISIONS * period)
    measured = {
        "delay_s": max(delays) if None not in delays else None,
        "energy_j": supply * spec.vdd * period,
        "reset_s": max(resets) if None not in resets else None,
        "offset_sigma_v": None,
        "input_cm_min_v": None,
        "input_cm_max_v": None,
        "kickback_c": _kickback_charge(t, [columns["i(Vinp)"], columns["i(Vinn)"]], spec),
        "noise_sigma_v": None,
        "wrong_decisions": wrong,
    }
    notes = []
    if measured["delay_s"] is None:
        notes.append("Decision delay not measured: the outputs did not split by vdd/2")
    if measured["reset_s"] is None:
        notes.append("Reset time not measured: a node did not reset before the next decision")
    if spec.offset_max_v is not None:
        measured["offset_sigma_v"], note = _flip_sigma(
            lambda inputs: _decides_high(tech, name, ports, body, spec, nmos_input,
                                         inputs, corner, mismatch_seed=OFFSET_SEED),
            OFFSET_DRAWS, OFFSET_BRACKET_V, OFFSET_STEPS, "Offset", "mismatch draws")
        if note:
            notes.append(note)
    if spec.noise_max_v is not None:
        measured["noise_sigma_v"], note = _noise_sigma(tech, name, ports, body, spec,
                                                       nmos_input, corner)
        if note:
            notes.append(note)
    if spec.input_cm_min_v is not None or spec.input_cm_max_v is not None:
        measured["input_cm_min_v"], measured["input_cm_max_v"], note = _input_cm_range(
            lambda vcms: _works_at(tech, name, ports, body, spec, nmos_input, vcms, corner),
            spec)
        if note:
            notes.append(note)
    measured["notes"] = notes
    return measured


def _evaluation_edges(spec: ComparatorSpec) -> list[float]:
    """When each measured decision's evaluation edge passes 50 %, in s.

    :param spec: the comparator spec.
    :returns: one time per :data:`DECISIONS`, the discarded first decision
        left out.
    """
    return [START_S + spec.t_rise / 2 + k / spec.f_clk for k in range(1, DECISIONS + 1)]


def _read_decisions(t: np.ndarray, diff: np.ndarray,
                    spec: ComparatorSpec) -> tuple[list[float | None], int]:
    """Each measured decision's delay, and how many went the wrong way.

    :param t: the sample times.
    :param diff: ``outp − outn`` at those times.
    :param spec: the comparator spec.
    :returns: ``(delays, wrong)``: per decision the time from its evaluation
        edge until ``|outp − outn|`` reaches ``vdd/2`` (``None`` when it never
        does), and the number of decisions whose ``outp − outn`` is not more
        than ``vdd/2`` the input's way at the end of the evaluation phase.
    """
    half_period = spec.half_period
    delays, wrong = [], 0
    for sign, edge in zip(SIGNS[1:], _evaluation_edges(spec)):
        evaluating = (t >= edge) & (t < edge + half_period)
        split = crossings(t[evaluating], np.abs(diff[evaluating]), spec.vdd / 2, "rising")
        delays.append(float(split[0] - edge) if split.size else None)
        end = float(np.interp(edge + half_period - spec.t_rise, t, diff))
        wrong += sign * end <= spec.vdd / 2
    return delays, wrong


def _kickback_charge(t: np.ndarray, currents: list[np.ndarray],
                     spec: ComparatorSpec) -> float:
    """The most charge an input takes from its source over one evaluation phase.

    :param t: the sample times.
    :param currents: each input source's current at those times, in A.
    :param spec: the comparator spec.
    :returns: the charge in C, as a magnitude: the largest, over the inputs
        and the measured decisions, of an input's current summed from the
        start of the evaluation edge to the start of the reset edge.
    """
    half_period = spec.half_period
    starts = [edge - spec.t_rise / 2 for edge in _evaluation_edges(spec)]
    return max(abs(window_average(t, current, start, start + half_period)) * half_period
               for current in currents for start in starts)


def _input_cm_range(works, spec: ComparatorSpec) -> tuple[float | None, float | None,
                                                          str | None]:
    """The input common-mode range the comparator works over.

    Both rails and ``vcm`` are tried first.  A side that works at its rail
    reaches the rail.  On a side that does not, a bisection between ``vcm``
    and the rail finds where it stops working; the last common mode found
    working is reported.

    :param works: called with common modes in V; returns whether the
        comparator works at each, or ``None`` when the run failed.
    :param spec: the comparator spec.
    :returns: ``(lowest, highest, note)``: the range in V, or ``None`` for
        both with the reason they were not measured.
    """
    ends = works(np.array([spec.vss, spec.vcm, spec.vdd]))
    if ends is not None and not ends[1]:
        return None, None, ("Input common-mode range not measured: the comparator does "
                            "not decide right and in time at vcm")
    # [working, not working] per side still being searched.
    low, high = [spec.vcm, spec.vss], [spec.vcm, spec.vdd]
    searched = [] if ends is None else [side for side, at_rail in ((low, ends[0]),
                                                                   (high, ends[2]))
                                        if not at_rail]
    for _ in range(INPUT_CM_STEPS if searched else 0):
        middles = np.array([sum(side) / 2 for side in searched])
        found = works(middles)
        if found is None:
            ends = None
            break
        for side, middle, working in zip(searched, middles, found):
            side[0 if working else 1] = float(middle)
    if ends is None:
        return None, None, ("Input common-mode range not measured: a clocked transient "
                            "did not finish")
    return (spec.vss if ends[0] else low[0]), (spec.vdd if ends[2] else high[0]), None


def _works_at(tech: TechParams, name: str, ports: list[str], body: list[str],
              spec: ComparatorSpec, nmos_input: bool, vcms: np.ndarray,
              corner: str | None) -> np.ndarray | None:
    """Whether the comparator works at each input common mode: one copy per
    common mode, clocked through the main bench's decisions.

    :param tech: the technology.
    :param name: the comparator subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the comparator spec.
    :param nmos_input: whether it evaluates while ``clk`` is high.
    :param vcms: each copy's input common mode in V.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: per copy, whether every measured decision was right and within
        ``delay_max_s``; ``None`` when the run did not finish.
    """
    copies, probes = _copies(name, ports, spec,
                             [_input_sources(spec, float(v), str(k))
                              for k, v in enumerate(vcms)])
    step = 1.0 / spec.f_clk / POINTS_PER_PERIOD
    stop = START_S + spec.t_rise + (DECISIONS + 1) / spec.f_clk
    table = run(dut(tech, name, body, corner).replace("__PORTS__", " ".join(ports))
                + _supply_and_clock(spec, nmos_input, ports) + copies + _OPTIONS
                + f".control\ntran {step:g} {stop:g} 0 {step:g}\n"
                + f"wrdata __OUT__ {' '.join(probes)}\n.endc\n.end\n")
    if table is None:
        return None
    working = []
    for k in range(len(vcms)):
        delays, wrong = _read_decisions(table[:, 0], table[:, 2 * k + 1], spec)
        working.append(not wrong and None not in delays
                       and max(delays) <= spec.delay_max_s)
    return np.array(working)


def _copies(name: str, ports: list[str], spec: ComparatorSpec,
            input_sources: list[str]) -> tuple[str, list[str]]:
    """Several copies of the comparator in one deck, each with its own inputs,
    loads and outputs; the supply and the clock are shared.

    :param name: the comparator subcircuit's name.
    :param ports: its ports.
    :param spec: the comparator spec, for the loads.
    :param input_sources: per copy ``k``, the lines of the sources driving
        its ``inp<k>`` and ``inn<k>``.
    :returns: ``(lines, probes)``: the copies' deck lines, and per copy the
        vector of its ``outp − outn``.
    """
    lines, probes = "", []
    for k, sources in enumerate(input_sources):
        nets = {**_NETMAP, **{p: f"{p}{k}" for p in ("inp", "inn", "outp", "outn")}}
        lines += (sources + f"Cp{k} outp{k} 0 {spec.cl}\nCn{k} outn{k} 0 {spec.cl}\n"
                  f"Xdut{k} {' '.join(nets[p] for p in ports)} {name}\n")
        probes.append(f"v(outp{k},outn{k})")
    return lines, probes


def _input_sources(spec: ComparatorSpec, vcm: float, copy: str = "") -> str:
    """The two input sources of the main bench's pattern, around a common mode.

    :data:`SIGNS` as a pulse: ``+`` for two periods, ``−`` for two, flipping
    in mid-reset.

    :param spec: the comparator spec.
    :param vcm: the inputs' common mode in V.
    :param copy: the copy's suffix on the source and net names.
    :returns: the lines of the sources driving ``inp<copy>`` and ``inn<copy>``.
    """
    period = 1.0 / spec.f_clk
    flip = START_S + 1.75 * period
    half = spec.overdrive_v / 2
    return "".join(
        f"V{port}{copy} {port}{copy} 0 PULSE({vcm + s * half:.9g} {vcm - s * half:.9g} "
        f"{flip:g} {spec.t_rise:g} {spec.t_rise:g} {2 * period - spec.t_rise:g} "
        f"{4 * period:g})\n"
        for port, s in (("inp", 1), ("inn", -1)))


def _flip_sigma(decides_high, draws: int, bracket_v: float, steps: int, metric: str,
                drawn: str) -> tuple[float | None, str | None]:
    """The spread, over a set of draws, of the input at which the decision
    flips, by a bisection on each draw's input.

    Each draw starts bracketed by ``±bracket_v``.  A step puts every draw's
    input at the middle of its bracket and keeps the half the flip is in: the
    lower half when the draw decided high, the upper one otherwise.

    :param decides_high: called with one differential input per draw, in V;
        returns whether each draw decided ``outp`` above ``outn``, or ``None``
        when the run failed.
    :param draws: how many draws there are.
    :param bracket_v: the largest flip input the bisection can find, in V
        either side of zero.
    :param steps: the bisection steps, each halving a draw's bracket.
    :param metric: what the spread is, for the note: ``"Offset"`` or
        ``"Noise"``.
    :param drawn: what is drawn, for the note, e.g. ``"mismatch draws"``.
    :returns: ``(sigma, note)``: the standard deviation of the flip inputs in
        V, or ``None`` with the reason it was not measured.
    """
    low, high = np.full(draws, -bracket_v), np.full(draws, bracket_v)
    for _ in range(steps):
        middle = (low + high) / 2
        decided = decides_high(middle)
        if decided is None:
            return None, f"{metric} not measured: a clocked transient did not finish"
        low, high = np.where(decided, low, middle), np.where(decided, middle, high)
    flips = (low + high) / 2
    # A draw that decided the same way at every step ends at the bracket's
    # edge: its decision never flipped inside the bracket.
    outside = int(np.sum(np.abs(flips) > bracket_v - (high - low)))
    if outside:
        return None, (f"{metric} not measured: {outside} of {draws} {drawn} "
                      f"did not flip within ±{bracket_v * 1e3:.0f} mV")
    return float(np.std(flips, ddof=1)), None


def _decides_high(tech: TechParams, name: str, ports: list[str], body: list[str],
                  spec: ComparatorSpec, nmos_input: bool, inputs: np.ndarray,
                  corner: str | None, mismatch_seed: int | None = None,
                  noise: str = "") -> np.ndarray | None:
    """Clock one copy of the comparator per input and read which way each
    decides.

    Every copy has its own inputs and loads and shares the supply and the
    clock, which are ideal sources.  The copies decide twice and the second
    decision is read, at the instant the main bench reads a decision's sign.

    :param tech: the technology; with ``mismatch_seed`` it must have a
        mismatch model.
    :param name: the comparator subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the comparator spec.
    :param nmos_input: whether it evaluates while ``clk`` is high.
    :param inputs: each copy's constant differential input ``inp − inn`` in V.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :param mismatch_seed: gives every copy its own draw of the PDK's device
        mismatch, with this seed; ``None`` for identical copies.
    :param noise: the copies' noise sources (:func:`_noise_sources`).
    :returns: whether each copy's ``outp`` ended above its ``outn``; ``None``
        when the run did not finish.
    """
    period = 1.0 / spec.f_clk
    copies, probes = _copies(name, ports, spec, [
        f"Vinp{k} inp{k} 0 dc {spec.vcm + v_in / 2:.9g}\n"
        f"Vinn{k} inn{k} 0 dc {spec.vcm - v_in / 2:.9g}\n" for k, v_in in enumerate(inputs)])
    step = period / OFFSET_POINTS_PER_PERIOD
    read = START_S + spec.t_rise / 2 + 1.5 * period - spec.t_rise
    table = run(dut(tech, name, body, corner, mismatch_seed).replace("__PORTS__",
                                                                     " ".join(ports))
                + _supply_and_clock(spec, nmos_input, ports) + copies + noise + _OPTIONS
                + f".control\ntran {step:g} {START_S + spec.t_rise + 2 * period:g} 0 {step:g}\n"
                + f"wrdata __OUT__ {' '.join(probes)}\n.endc\n.end\n")
    if table is None:
        return None
    return np.array([np.interp(read, table[:, 0], table[:, 2 * k + 1]) > 0
                     for k in range(len(inputs))])


def _noise_sigma(tech: TechParams, name: str, ports: list[str], body: list[str],
                 spec: ComparatorSpec, nmos_input: bool,
                 corner: str | None) -> tuple[float | None, str | None]:
    """The input-referred noise: the spread of the flip input over
    :data:`NOISE_DRAWS` noise realisations.

    :param tech: the technology.
    :param name: the comparator subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the comparator spec.
    :param nmos_input: whether it evaluates while ``clk`` is high.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: ``(sigma, note)``: the standard deviation in V, or ``None``
        with the reason it was not measured.
    """
    period = 1.0 / spec.f_clk
    edge = START_S + period                    # the read decision's evaluation edge
    times = np.arange(edge - NOISE_LEAD_PERIODS * period,
                      edge + min(2.0 * spec.delay_max_s, spec.half_period),
                      period / NOISE_POINTS_PER_PERIOD)
    conductances = _channel_conductances(tech, name, ports, body, spec, nmos_input,
                                         times, corner)
    if conductances is None:
        return None, "Noise not measured: a clocked transient did not finish"
    noise = _noise_sources(body, ports, times, conductances, NOISE_DRAWS)
    return _flip_sigma(
        lambda inputs: _decides_high(tech, name, ports, body, spec, nmos_input, inputs,
                                     corner, noise=noise),
        NOISE_DRAWS, NOISE_BRACKET_V, NOISE_STEPS, "Noise", "noise draws")


def _mosfets(body: list[str]) -> list[tuple[str, str, str, str]]:
    """The MOSFETs of a comparator's body.

    :param body: the sized body lines.
    :returns: per MOSFET, ``(ref, drain net, source net, type)``.
    """
    return [(tok[0], tok[1], tok[3], tok[5]) for tok in (line.split() for line in body)
            if tok and tok[0][:1].lower() == "m"]


def _channel_conductances(tech: TechParams, name: str, ports: list[str], body: list[str],
                          spec: ComparatorSpec, nmos_input: bool, times: np.ndarray,
                          corner: str | None) -> dict[str, np.ndarray] | None:
    """What sets each MOSFET's thermal noise through one decision:
    ``γ·gm + gds`` at each instant, read from a noiseless run at the spec's
    overdrive.

    :param tech: the technology.
    :param name: the comparator subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the comparator spec.
    :param nmos_input: whether it evaluates while ``clk`` is high.
    :param times: the instants to read at, in s, within the bench's second
        period.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: MOSFET ref -> the conductance in A/V at each of ``times``;
        ``None`` when the run did not finish.
    """
    refs = [(ref, dev_prefix(tech, ref, dtype)) for ref, _d, _s, dtype in _mosfets(body)]
    probes = [f"{handle}[{quantity}]" for _ref, handle in refs for quantity in ("gm", "gds")]
    step = (1.0 / spec.f_clk) / POINTS_PER_PERIOD
    half = spec.overdrive_v / 2
    table = run(dut(tech, name, body, corner).replace("__PORTS__", " ".join(ports))
                + _supply_and_clock(spec, nmos_input, ports)
                + f"Vinp inp 0 dc {spec.vcm + half:.9g}\nVinn inn 0 dc {spec.vcm - half:.9g}\n"
                + f"Cp outp 0 {spec.cl}\nCn outn 0 {spec.cl}\n"
                + f"Xdut {' '.join(_NETMAP[p] for p in ports)} {name}\n" + _OPTIONS
                + f".control\nsave {' '.join(probes)}\n"
                + f"tran {step:g} {times[-1] + step:g} 0 {step:g}\n"
                + f"wrdata __OUT__ {' '.join(probes)}\n.endc\n.end\n")
    if table is None:
        return None
    read = {probe: np.interp(times, table[:, 0], np.abs(table[:, 2 * k + 1]))
            for k, probe in enumerate(probes)}
    return {ref: NOISE_GAMMA * read[f"{handle}[gm]"] + read[f"{handle}[gds]"]
            for ref, handle in refs}


def noise_current(times: np.ndarray, conductance: np.ndarray,
                  rng: np.random.Generator) -> np.ndarray:
    """One realisation of a conductance's thermal noise current, sampled.

    The noise has a spectral density of ``4kT·g``.  Samples a step ``Δt``
    apart with a variance of ``4kT·g/(2·Δt)``, joined by ramps, have that
    density at every frequency well under ``1/Δt``.

    :param times: the sample instants in s, evenly spaced.
    :param conductance: the conductance ``g`` in A/V at each instant.
    :param rng: the random generator the samples are drawn from.
    :returns: the current in A at each instant.
    """
    step = times[1] - times[0]
    return rng.standard_normal(len(times)) * np.sqrt(
        4.0 * THERMAL_ENERGY_J * conductance / (2.0 * step))


def _noise_sources(body: list[str], ports: list[str], times: np.ndarray,
                   conductances: dict[str, np.ndarray], draws: int) -> str:
    """A noise current source across every MOSFET of every copy
    (:func:`_copies`), each with its own realisation.

    :param body: the sized body lines.
    :param ports: the comparator's ports.
    :param times: the noise's sample instants in s.
    :param conductances: MOSFET ref -> ``γ·gm + gds`` at each instant
        (:func:`_channel_conductances`).
    :param draws: how many copies the deck holds.
    :returns: the source lines; each is zero outside ``times``.
    """
    def net(name: str, copy: int) -> str:
        """A body net as copy ``copy``'s deck sees it."""
        if name in ("inp", "inn", "outp", "outn"):
            return f"{name}{copy}"
        return _NETMAP[name] if name in ports else f"xdut{copy}.{name}"

    rng = np.random.default_rng(NOISE_SEED)
    step = times[1] - times[0]
    lines = []
    for copy in range(draws):
        for ref, drain, source, _dtype in _mosfets(body):
            points = " ".join(f"{t:.6e} {i:.4e}" for t, i in zip(
                times, noise_current(times, conductances[ref], rng)))
            lines.append(f"Inoise{copy}_{ref} {net(drain, copy)} {net(source, copy)} "
                         f"PWL({times[0] - step:.6e} 0 {points} {times[-1] + step:.6e} 0)\n")
    return "".join(lines)


def _supply_and_clock(spec: ComparatorSpec, nmos_input: bool, ports: list[str]) -> str:
    """The supply and the clocks every comparator bench shares.

    :param spec: the comparator spec.
    :param nmos_input: whether the comparator evaluates while ``clk`` is high.
    :param ports: the comparator's ports; with ``clkb`` among them the
        inverted clock is driven too.
    :returns: the source lines; the first evaluation edge starts at
        :data:`START_S`.
    """
    reset_level, evaluate_level = (0.0, spec.vdd) if nmos_input else (spec.vdd, 0.0)
    period = 1.0 / spec.f_clk
    sources = (f"Vsup vdd 0 dc {spec.vdd}\n"
               + pulse_source("Vclk", "clk", reset_level, evaluate_level, period,
                              spec.t_rise, START_S) + "\n")
    if _INVERTED_CLOCK in ports:
        sources += pulse_source("Vclkb", _INVERTED_CLOCK, evaluate_level, reset_level,
                                period, spec.t_rise, START_S) + "\n"
    return sources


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
    step = period / POINTS_PER_PERIOD
    stop = START_S + spec.t_rise + (DECISIONS + 1) * period
    return (dut(tech, name, body, corner).replace("__PORTS__", " ".join(ports))
            + _supply_and_clock(spec, nmos_input, ports)
            + _input_sources(spec, spec.vcm)
            + f"Cp outp 0 {spec.cl}\nCn outn 0 {spec.cl}\n"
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
