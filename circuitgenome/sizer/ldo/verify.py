"""Measure a sized LDO in ngspice: one testbench per metric.

Every bench wraps the sized LDO in the same rig:

- the supply and the bias current (:func:`~circuitgenome.sizer.spice.rig.supply_and_bias`),
  the bias at the current the sizer chose (``result.ibias_a``); an LDO with
  an input supply of its own (an NMOS pass device's ``vin``) gets a second
  source there, at ``vdd``, and the first at the error amplifier's rail,
  ``ea_vdd``; an LDO without one runs from ``vdd`` alone, whatever the
  spec's ``vaux`` (:meth:`~.models.LdoSpec.without_unused_vaux`);
- ``vref`` from an ideal source;
- the load, an ideal current sink, and the output capacitor ``cl`` in series
  with its ``esr``;
- a ``.nodeset`` at the regulated levels, since the ideal sink has no DC path
  and ngspice can otherwise settle on a dead state far below ground;
- tight solver tolerances, since the regulation readings are millivolt
  differences.

The benches:

* **Loop gain and phase margin.**  The loop is broken at the error
  amplifier's ``fb`` input by a large inductor (closed at DC, open in AC),
  and the input is driven through a large capacitor; the loop gain is minus
  the voltage that comes back on ``fb``.  Read at :data:`LOOP_GAIN_HZ` and
  at every 0 dB crossing, at ``iload_min`` and ``iload_max``; the worse of
  each is reported.
* **Dropout and line regulation.**  A DC sweep of the input supply
  (:func:`_input_source`) down from above
  ``vdd`` at ``iload_max``.  Line regulation is the slope at ``vdd``;
  dropout is ``vin − vout`` where ``vout`` leaves the band 1 % either side
  of its value at ``vdd``: it falls when the pass device runs out of
  drive, and rises when the error amplifier runs out of headroom on the
  falling supply and drives the pass gate to its rail (#483).
* **Load regulation.**  A DC sweep of the load ±10 % around ``iload_max``.
* **PSRR.**  The loop closed, 1 V AC on the input supply, read at
  :data:`LOOP_GAIN_HZ`.
* **Quiescent current.**  The supplies' current at no external load.
* **Load-transient droop.**  A transient from the operating point at
  ``iload_min``: the load steps to ``iload_max`` and the bench follows
  ``vout`` for :data:`LOAD_STEP_WINDOWS` times ``cl·vout/Δiload``, the time
  the step alone would take to empty the output capacitor.  The step's edge
  is :data:`LOAD_STEP_EDGE_S`, shortened on a small capacitor so it stays
  short beside that window (:data:`LOAD_STEP_EDGE_WINDOW_FRACTION`).  The
  droop is how far ``vout`` dips below its level before the step.
* **Output error.**  The operating point at ``iload_min`` and at
  ``iload_max``: how far ``vout`` sits from its target (#482).
"""
from __future__ import annotations

import math
import re

import numpy as np

from ..models import SizingResult, TechParams
from ..spice.netlist import dut, inject_sizes, parse_subckt
from ..spice.ngspice import PRECISE_OPTIONS, run, run_capture
from ..spice.rig import iref_sink, supply_and_bias
from ..spice.waveform import pulse_source
from .models import LDO_METRICS, LdoSpec

#: The low frequency the DC-like AC readings (loop gain, PSRR) are taken at,
#: in Hz: below every LDO's dominant pole.
LOOP_GAIN_HZ = 1e-3

#: How far from its value at ``vdd``, either way, the output may move before
#: the supply counts as at dropout: 1 %.
DROPOUT_DROP = 0.01

#: How long the load-step transient follows the step, in units of
#: ``cl·vout/Δiload``, the time the step alone would take to empty the output
#: capacitor.
LOAD_STEP_WINDOWS = 5.0

#: The load step's rise time: this many seconds, or this fraction of the
#: transient's window where that is shorter.  Against a large output
#: capacitor 100 ns is far shorter than any loop here responds in, so the
#: step is as good as instant.  A capacitor-less LDO's output falls in
#: nanoseconds, so there the edge is tied to the window instead: the step
#: alone moves ``vout`` by 0.25 % while the load is still rising, whatever
#: the capacitor.
LOAD_STEP_EDGE_S, LOAD_STEP_EDGE_WINDOW_FRACTION = 100e-9, 1e-3

#: The loop break: an inductor that is closed at DC and open at every
#: frequency swept, and a capacitor that is open at DC and closed in AC.
_BREAK_L_H, _INJECT_C_F = 1e12, 1e3

#: The LDO's ports as the rig names its nets.
_NETMAP = {"ibias": "ibias", "vref": "vref", "vout": "vout", "vin": "vin", "vdd!": "vdd",
           "gnd!": "0"}



def _deck(tech: TechParams, name: str, ports: list[str], body: list[str],
          spec: LdoSpec, ibias: float, iload: float, control: str,
          corner: str | None, supply_ac: bool = False,
          load_source: str | None = None) -> str:
    """A full deck around the sized LDO.

    :param tech: the technology.
    :param name: the LDO subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the LDO spec (supply, reference, output capacitor).
    :param ibias: the bias current in A.
    :param iload: the load current in A.
    :param control: the ``.control`` block's commands.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :param supply_ac: ride 1 V AC on the supply the pass device draws from
        (:func:`_input_source`).
    :param load_source: the load's source line, in place of the DC sink at
        ``iload``; it must be named ``Iload`` and sink from ``vout``.
    :returns: the deck text.
    """
    split = "vin" in ports        # the pass device has an input supply of its own
    return (dut(tech, name, body, corner).replace("__PORTS__", " ".join(ports))
            + supply_and_bias(spec.ea_vdd, ibias, supply_ac and not split,
                              sink=iref_sink(body))
            + (f"Vin vin 0 dc {spec.vdd}{' ac 1' if supply_ac else ''}\n" if split else "")
            + f"Vref vref 0 dc {spec.vref}\n"
            + (load_source or f"Iload vout 0 dc {iload}") + "\n"
            + (f"Cl vout cl_esr {spec.cl}\nResr cl_esr 0 {spec.esr}\n" if spec.esr > 0
               else f"Cl vout 0 {spec.cl}\n")
            + f".nodeset v(vout)={spec.vout} v(xdut.fb)={spec.vref}\n" + PRECISE_OPTIONS
            + f"Xdut {' '.join(_NETMAP[p] for p in ports)} {name}\n"
            + f".control\n{control}\n.endc\n.end\n")


def _input_source(ports: list[str]) -> str:
    """The source of the supply the pass device draws from: ``Vin`` when the
    LDO has an input supply apart from the error amplifier's rail, ``Vsup``
    otherwise.

    :param ports: the LDO subcircuit's ports.
    :returns: the source's name in the deck.
    """
    return "Vin" if "vin" in ports else "Vsup"


def _opened(body: list[str]) -> list[str]:
    """The body with the loop broken at the error amplifier's ``fb`` input.

    :param body: the sized body lines.
    :returns: the lines, the transistor gated by ``fb`` reading ``ea_in``
        instead, an inductor from ``fb`` to ``ea_in`` and the test source
        driving ``ea_in`` through a capacitor.
    """
    out = []
    for line in body:
        tok = line.split()
        if tok and tok[0][:1].lower() == "m" and len(tok) > 2 and tok[2] == "fb":
            tok[2] = "ea_in"
            line = " ".join(tok)
        out.append(line)
    return out + [f"Lbrk fb ea_in {_BREAK_L_H}", f"Cinj ea_in inj {_INJECT_C_F}",
                  "Vinj inj 0 dc 0 ac 1"]


def _loop(tech, name, ports, body, spec, ibias, iload, corner) -> tuple[float | None, float | None]:
    """The loop gain and phase margin at one load.

    :param tech: the technology.
    :param name: the LDO subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the LDO spec (supply, reference, loads, output
        capacitor).
    :param ibias: the bias current in A.
    :param iload: the load current in A.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: ``(loop gain in dB at LOOP_GAIN_HZ, phase margin in °)``: the
        margin is the worst over every 0 dB crossing, and ``None`` when
        the gain never reaches 0 dB; both are ``None`` when the run fails.
    """
    control = (f"ac dec 50 {LOOP_GAIN_HZ} 1e9\n"
               "let tl = -v(xdut.fb)/v(xdut.ea_in)\nwrdata __OUT__ real(tl) imag(tl)")
    table = run(_deck(tech, name, ports, _opened(body), spec, ibias, iload, control, corner))
    if table is None or table.shape[1] < 4:
        return None, None
    gain = table[:, 1] + 1j * table[:, 3]
    loop_db = 20.0 * math.log10(abs(gain[0])) if abs(gain[0]) > 0 else None
    phase = np.degrees(np.unwrap(np.angle(gain)))
    crossings = np.nonzero(np.diff(np.sign(np.abs(gain) - 1.0)))[0]
    pm = min(180.0 + float(phase[i]) for i in crossings) if len(crossings) else None
    return loop_db, pm


def _supply_sweep(tech, name, ports, body, spec, ibias, corner) -> tuple[float | None, float | None]:
    """Line regulation and dropout from a DC sweep of the supply at ``iload_max``.

    :param tech: the technology.
    :param name: the LDO subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the LDO spec (supply, reference, loads, output
        capacitor).
    :param ibias: the bias current in A.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: ``(line regulation in V/V, dropout in V)``; ``None`` when the
        run fails or the output never leaves its 1 % band within the sweep.
    """
    step = 5e-3
    control = (f"dc {_input_source(ports)} {spec.vdd + 0.1} {spec.vout - 0.2} {-step}\n"
               "wrdata __OUT__ v(vout)")
    table = run(_deck(tech, name, ports, body, spec, ibias, spec.iload_max, control, corner))
    if table is None:
        return None, None
    vin, vout = table[::-1, 0], table[::-1, 1]                 # ascending supply
    at = lambda v: float(np.interp(v, vin, vout))              # noqa: E731
    line = abs(at(spec.vdd + 0.1) - at(spec.vdd - 0.1)) / 0.2
    nominal = at(spec.vdd)
    outside = np.nonzero(np.abs(vout - nominal) > DROPOUT_DROP * nominal)[0]
    if not len(outside) or outside[-1] + 1 >= len(vin):
        return line, None
    i = outside[-1]                                            # last point out of the band
    target = (1.0 + np.sign(vout[i] - nominal) * DROPOUT_DROP) * nominal
    x = vin[i] + (target - vout[i]) * (vin[i + 1] - vin[i]) / (vout[i + 1] - vout[i])
    return line, float(x - target)


def _vout_error(tech, name, ports, body, spec, ibias, corner) -> float | None:
    """How far ``vout`` sits from its target at DC, the worse of
    ``iload_min`` and ``iload_max``.

    :param tech: the technology.
    :param name: the LDO subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the LDO spec (supply, reference, loads, output
        capacitor).
    :param ibias: the bias current in A.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: ``max |vout − spec.vout|`` in V, ``None`` when a run fails
        or settles ``vout`` outside ground and ``vdd``: ngspice's dead state,
        which the output cannot physically reach.
    """
    errors = []
    for iload in (spec.iload_min, spec.iload_max):
        out = run_capture(_deck(tech, name, ports, body, spec, ibias, iload,
                                "op\nprint v(vout)", corner))
        found = re.search(r"v\(vout\)\s*=\s*([-\d.e+]+)", out or "")
        if found is None or not 0.0 <= float(found.group(1)) <= spec.vdd:
            return None
        errors.append(abs(float(found.group(1)) - spec.vout))
    return max(errors)


def _load_sweep(tech, name, ports, body, spec, ibias, corner) -> float | None:
    """Load regulation from a DC sweep of the load ±10 % around ``iload_max``.

    :param tech: the technology.
    :param name: the LDO subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the LDO spec (supply, reference, loads, output
        capacitor).
    :param ibias: the bias current in A.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: ``|Δvout/Δiload|`` in Ω, ``None`` when the run fails.
    """
    lo, hi = 0.9 * spec.iload_max, 1.1 * spec.iload_max
    control = f"dc Iload {lo} {hi} {(hi - lo) / 2}\nwrdata __OUT__ v(vout)"
    table = run(_deck(tech, name, ports, body, spec, ibias, spec.iload_max, control, corner))
    if table is None or len(table) < 2:
        return None
    return abs(float(table[-1, 1] - table[0, 1])) / (hi - lo)


def _psrr(tech, name, ports, body, spec, ibias, corner) -> float | None:
    """PSRR at :data:`LOOP_GAIN_HZ`, the loop closed, at ``iload_max``.

    :param tech: the technology.
    :param name: the LDO subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the LDO spec (supply, reference, loads, output
        capacitor).
    :param ibias: the bias current in A.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: ``−20·log10 |vout / vdd|`` in dB, ``None`` when the run fails.
    """
    control = f"ac lin 1 {LOOP_GAIN_HZ} {LOOP_GAIN_HZ}\nwrdata __OUT__ mag(v(vout))"
    table = run(_deck(tech, name, ports, body, spec, ibias, spec.iload_max, control,
                      corner, supply_ac=True))
    if table is None or table[0, 1] <= 0:
        return None
    return -20.0 * math.log10(float(table[0, 1]))


def _iq(tech, name, ports, body, spec, ibias, corner) -> float | None:
    """The supply current at no external load.

    :param tech: the technology.
    :param name: the LDO subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the LDO spec (supply, reference, loads, output
        capacitor).
    :param ibias: the bias current in A.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: ``|I(vdd)|``, plus ``|I(vin)|`` on an LDO with an input
        supply of its own, in A; ``None`` when the run fails.
    """
    sources = ["Vsup", "Vin"] if "vin" in ports else ["Vsup"]
    control = "op\nwrdata __OUT__ " + " ".join(f"i({s})" for s in sources)
    table = run(_deck(tech, name, ports, body, spec, ibias, 0.0, control, corner))
    if table is None:
        return None
    return sum(abs(float(i)) for i in table[0, 1::2])


def _load_step(tech, name, ports, body, spec, ibias, corner) -> float | None:
    """The droop of ``vout`` when the load steps from ``iload_min`` to
    ``iload_max``.

    The edge is :data:`LOAD_STEP_EDGE_S`, or
    :data:`LOAD_STEP_EDGE_WINDOW_FRACTION` of the window when that is
    shorter, so the step is as good as instant on any output capacitor.

    :param tech: the technology.
    :param name: the LDO subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the LDO spec (supply, reference, loads, output
        capacitor).
    :param ibias: the bias current in A.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: how far ``vout`` dips below its level before the step, in V
        (0 when it never does); ``None`` when the run fails or stops before
        the step.
    """
    window = LOAD_STEP_WINDOWS * spec.cl * spec.vout / (spec.iload_max - spec.iload_min)
    start, step = window / 100.0, window / 4000.0
    edge = min(LOAD_STEP_EDGE_S, LOAD_STEP_EDGE_WINDOW_FRACTION * window)
    # One long pulse: the load stays at iload_max to the end of the window.
    load = pulse_source("Iload", "vout", spec.iload_min, spec.iload_max,
                        4.0 * (start + window), edge, start)
    control = f"tran {step:g} {start + window:g} 0 {step:g}\nwrdata __OUT__ v(vout)"
    table = run(_deck(tech, name, ports, body, spec, ibias, spec.iload_min, control,
                      corner, load_source=load))
    if table is None:
        return None
    t, vout = table[:, 0], table[:, 1]
    after = vout[t >= start]
    if after.size == 0:
        return None
    return max(float(np.interp(start, t, vout)) - float(after.min()), 0.0)


def simulate_ldo(netlist_text: str, result: SizingResult, tech: TechParams,
                 spec: LdoSpec, corner: str | None = None) -> dict:
    """Measure a sized LDO's metrics in ngspice.

    :param netlist_text: the LDO's flat, unsized netlist.
    :param result: its sizing (:func:`~circuitgenome.sizer.ldo.sizer.size_ldo`);
        the rig biases it at ``result.ibias_a`` (``spec.ibias`` when unset).
    :param tech: the technology.
    :param spec: the LDO spec; its ``vaux`` is left out for an LDO with no
        ``vin`` port, as the sizer leaves it out.
    :param corner: the PDK corner; ``None`` for the technology's nominal one.
    :returns: one entry per :data:`~.models.LDO_METRICS` key, ``None`` for a
        metric that could not be measured, and ``notes`` explaining each
        ``None``.
    """
    name, ports, body = parse_subckt(netlist_text)
    body = inject_sizes(body, result)
    spec = spec.without_unused_vaux("vin" in ports)
    ibias = result.ibias_a or spec.ibias
    args = (tech, name, ports, body, spec, ibias)
    loops = [_loop(*args, iload, corner) for iload in (spec.iload_min, spec.iload_max)]
    gains = [g for g, _ in loops]
    margins = [pm for _, pm in loops]
    line, dropout = _supply_sweep(*args, corner)
    measured = {
        "dropout_v": dropout,
        "loop_gain_db": min(gains) if None not in gains else None,
        "phase_margin_deg": min(margins) if None not in margins else None,
        "line_reg_v_per_v": line,
        "load_reg_v_per_a": _load_sweep(*args, corner),
        "iq_a": _iq(*args, corner),
        "psrr_db": _psrr(*args, corner),
        "droop_v": _load_step(*args, corner),
        "vout_error_v": _vout_error(*args, corner),
    }
    labels = {m.key: m.label for m in LDO_METRICS}
    measured["notes"] = [f"{labels[k]} not measured" for k, v in measured.items()
                         if v is None]
    return measured
