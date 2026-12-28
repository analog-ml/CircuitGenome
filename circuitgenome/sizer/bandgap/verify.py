"""Measure a sized bandgap in ngspice.

Every bench wraps the sized bandgap in the same rig: the supply and the
op-amp's bias current (:func:`~circuitgenome.sizer.spice.rig.supply_and_bias`),
the load capacitor ``cl`` on the output, and tight solver tolerances, since
the readings are fractions of a millivolt.  No starting hint is given: a DC
solve finds the working state by itself
(:mod:`~circuitgenome.sizer.bandgap.startup`).

* **Start-up** runs first, at the spec's lowest temperature, where starting
  is slowest (:func:`~.startup.simulate_startup`).  A bandgap whose output
  does not arrive has no other figure worth reading: every metric is left
  unmeasured and the notes say why.  So is one whose start-up run gave no
  result, under a note of its own (:data:`STARTUP_NOT_SIMULATED`): a failed
  simulator run is not a circuit that stays down.
* **Output error, supply current and line regulation.**  One DC sweep of the
  supply from the spec's lowest to its highest.  The output and the supply
  current are read at ``vdd``; the line regulation is the output's change
  between the two ends, per volt.
* **Temperature drift.**  One sweep of the temperature over the spec's
  range (:func:`~circuitgenome.sizer.spice.temperature.temperature_sweep`),
  read by the box method (:func:`~.core.drift_ppm_per_c`), the reader the
  sizer's prediction uses.
* **PSRR.**  The loop closed, 1 V AC on the supply, read at
  :data:`LOW_HZ`.
* **Phase margin.**  The loop is cut between the op-amp's output and the
  current sources' gates, the one place where it is a single path.  Both
  sides of the cut matter there: the gates' capacitance loads the op-amp's
  output, and sets the loop's main pole.  So the cut is not left open.  A
  test voltage is put in series with it, then a test current is fed into
  it, and the two readings are combined (Middlebrook's double injection)
  into the loop gain with both sides still loading each other.  The margin
  is the worst over every 0 dB crossing.
"""
from __future__ import annotations

import math

import numpy as np

from ..models import SizingResult, TechParams
from ..spice.netlist import dut, inject_sizes, parse_subckt
from ..spice.ngspice import PRECISE_OPTIONS, run
from ..spice.rig import iref_sink, supply_and_bias
from ..spice.temperature import read_sweep, temperature_sweep
from .core import TEMP_STEP_C, drift_ppm_per_c
from .models import BANDGAP_METRICS, BandgapSpec
from .startup import simulate_startup

#: The low frequency the PSRR is read at, in Hz: below every loop's main pole.
LOW_HZ = 1e-3
#: The loop sweep: its first and last frequency in Hz and its points a decade.
LOOP_SWEEP_HZ, LOOP_POINTS_PER_DECADE = (1e-2, 1e10), 50
#: How many steps the supply sweep takes between its two ends.
SUPPLY_STEPS = 20

#: The note of a bandgap whose start-up run gave no result to read.
STARTUP_NOT_SIMULATED = "start-up not simulated: ngspice gave no result"

#: The bandgap's ports as the rig names its nets.
_NETMAP = {"ibias": "ibias", "vref": "vref", "vdd!": "vdd", "gnd!": "0"}
#: The current sources' gate inside the bandgap, which stays the op-amp's
#: side of the loop bench's cut, and the net the gates move to.
_GATE, _GATE_SIDE = "net_gate", "sources_gate"


def _deck(tech: TechParams, name: str, ports: list[str], body: list[str],
          spec: BandgapSpec, ibias: float, control: str, corner: str | None,
          supply_ac: bool = False, rig: str = "") -> str:
    """A full deck around the sized bandgap.

    :param tech: the technology.
    :param name: the bandgap subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the bandgap spec (supply, load capacitor).
    :param ibias: the op-amp's bias current in A.
    :param control: the ``.control`` block's commands.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :param supply_ac: ride 1 V AC on the supply.
    :param rig: extra lines of the testbench, each ending in a newline.
    :returns: the deck text.
    """
    return (dut(tech, name, body, corner).replace("__PORTS__", " ".join(ports))
            + PRECISE_OPTIONS
            + supply_and_bias(spec.vdd, ibias, supply_ac, sink=iref_sink(body))
            + f"Cl vref 0 {spec.cl}\n" + rig
            + f"Xdut {' '.join(_NETMAP.get(p, p) for p in ports)} {name}\n"
            + f".control\n{control}\n.endc\n.end\n")


def _supply_sweep(tech, name, ports, body, spec, ibias,
                  corner) -> tuple[float | None, float | None, float | None]:
    """The output and the supply current at ``vdd``, and the line regulation.

    :param tech: the technology.
    :param name: the bandgap subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the bandgap spec (supply range, load capacitor).
    :param ibias: the op-amp's bias current in A.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: ``(output in V, supply current in A, |Δvref/Δvdd| in V/V
        between the spec's lowest and highest supply)``; all ``None`` when
        the run fails.
    """
    low, high = spec.supply_low, spec.supply_high
    step = (high - low) / SUPPLY_STEPS
    control = f"dc Vsup {low} {high + step / 2} {step}\nwrdata __OUT__ v(vref) i(Vsup)"
    table = run(_deck(tech, name, ports, body, spec, ibias, control, corner))
    if table is None or len(table) < 2:
        return None, None, None
    vdd, vref, current = table[:, 0], table[:, 1], -table[:, 3]
    return (float(np.interp(spec.vdd, vdd, vref)), float(np.interp(spec.vdd, vdd, current)),
            abs(float(vref[-1] - vref[0])) / float(vdd[-1] - vdd[0]))


def _drift(tech, name, ports, body, spec, ibias, corner) -> float | None:
    """The temperature drift over the spec's range, at ``vdd``.

    :param tech: the technology.
    :param name: the bandgap subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the bandgap spec (supply, temperature range, load
        capacitor).
    :param ibias: the op-amp's bias current in A.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: the drift in ppm/°C (:func:`~.core.drift_ppm_per_c`), ``None``
        when the run fails.
    """
    control = temperature_sweep(spec.temp_min_c, spec.temp_max_c, TEMP_STEP_C, ["v(vref)"])
    table = run(_deck(tech, name, ports, body, spec, ibias, control, corner))
    if table is None or len(table) < 2:
        return None
    temps, (vref,) = read_sweep(table, 1)
    return drift_ppm_per_c(temps, vref)


def _psrr(tech, name, ports, body, spec, ibias, corner) -> float | None:
    """PSRR at :data:`LOW_HZ`, the loop closed.

    :param tech: the technology.
    :param name: the bandgap subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the bandgap spec (supply, load capacitor).
    :param ibias: the op-amp's bias current in A.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: ``−20·log10 |vref / vdd|`` in dB, ``None`` when the run fails.
    """
    control = f"ac lin 1 {LOW_HZ} {LOW_HZ}\nwrdata __OUT__ mag(v(vref))"
    table = run(_deck(tech, name, ports, body, spec, ibias, control, corner,
                      supply_ac=True))
    if table is None or table[0, 1] <= 0:
        return None
    return -20.0 * math.log10(float(table[0, 1]))


def _cut(body: list[str]) -> list[str]:
    """The body with the current sources' gates on a net of their own.

    :param body: the sized body lines.
    :returns: the lines, every transistor gated by the op-amp's output
        reading :data:`_GATE_SIDE` instead.
    """
    out = []
    for line in body:
        tok = line.split()
        if tok and tok[0][:1].lower() == "m" and len(tok) > 2 and tok[2] == _GATE:
            tok[2] = _GATE_SIDE
            line = " ".join(tok)
        out.append(line)
    return out


def read_loop(freq_hz: np.ndarray, voltage_ratio: np.ndarray,
              current_ratio: np.ndarray) -> tuple[float | None, float | None]:
    """A loop's phase margin from the two readings of a double injection.

    With a test voltage in series with the cut, ``voltage_ratio`` is minus
    the voltage on the driving side over the voltage on the driven side.
    With a test current fed into the cut, ``current_ratio`` is the current
    into the driving side over the current into the driven side.  Neither
    alone is the loop gain, since each side loads the other; together they
    give it: ``T = (Tv·Ti − 1) / (Tv + Ti + 2)``.

    :param freq_hz: the frequencies in Hz, rising.
    :param voltage_ratio: the voltage reading at each, complex.
    :param current_ratio: the current reading at each, complex.
    :returns: ``(loop gain in dB at the lowest frequency, phase margin in
        °)``: the margin is the worst over every 0 dB crossing, ``None``
        when the gain never crosses 0 dB.
    """
    gain = (voltage_ratio * current_ratio - 1.0) / (voltage_ratio + current_ratio + 2.0)
    loop_db = 20.0 * math.log10(abs(gain[0])) if abs(gain[0]) > 0 else None
    phase = np.degrees(np.unwrap(np.angle(gain)))
    crossings = np.nonzero(np.diff(np.sign(np.abs(gain) - 1.0)))[0]
    margin = min(180.0 + float(phase[i]) for i in crossings) if len(crossings) else None
    return loop_db, margin


def _loop(tech, name, ports, body, spec, ibias, corner) -> float | None:
    """The loop's phase margin, by double injection at the op-amp's output.

    The cut's two sides leave the subcircuit as two extra ports, and the rig
    joins them through the test voltage ``Vcut`` and the ammeter ``Vgates``,
    with the test current ``Icut`` feeding the net between.

    :param tech: the technology.
    :param name: the bandgap subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the bandgap spec (supply, load capacitor).
    :param ibias: the op-amp's bias current in A.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: the margin in ° (:func:`read_loop`), ``None`` when the run
        fails or the gain never crosses 0 dB.
    """
    start, stop = LOOP_SWEEP_HZ
    sweep = f"ac dec {LOOP_POINTS_PER_DECADE} {start} {stop}\n"
    control = (sweep + f"let tv = -v({_GATE})/v(cut)\n"
               + "alter @Vcut[acmag] = 0\nalter @Icut[acmag] = 1\n"
               + sweep + "let ti = -i(Vcut)/i(Vgates)\n"
               + "wrdata __OUT__ real(ac1.tv) imag(ac1.tv) real(ti) imag(ti)")
    rig = (f"Vcut {_GATE} cut dc 0 ac 1\nVgates cut {_GATE_SIDE} dc 0\n"
           "Icut 0 cut dc 0 ac 0\n")
    table = run(_deck(tech, name, ports + [_GATE, _GATE_SIDE], _cut(body), spec, ibias,
                      control, corner, rig=rig))
    if table is None or table.shape[1] < 8:
        return None
    return read_loop(table[:, 0], table[:, 1] + 1j * table[:, 3],
                     table[:, 5] + 1j * table[:, 7])[1]


def simulate_bandgap(netlist_text: str, result: SizingResult, tech: TechParams,
                     spec: BandgapSpec, corner: str | None = None) -> dict:
    """Measure a sized bandgap's metrics in ngspice.

    :param netlist_text: the bandgap's flat, unsized netlist.
    :param result: its sizing
        (:func:`~circuitgenome.sizer.bandgap.sizer.size_bandgap`).
    :param tech: the technology.
    :param spec: the bandgap spec.
    :param corner: the PDK corner; ``None`` for the technology's nominal one.
    :returns: one entry per :data:`~.models.BANDGAP_METRICS` key, ``None``
        for a metric that could not be measured; ``started``, whether the
        output arrived in the start-up check; and ``notes`` explaining each
        ``None``.  A bandgap that does not start up has ``started`` false,
        every metric ``None`` and the one note ``"does not start up"``.
        When the start-up run itself gives no result, ``started`` is
        ``None``, every metric is ``None`` and the one note is
        :data:`STARTUP_NOT_SIMULATED`.
    """
    measured: dict = {m.key: None for m in BANDGAP_METRICS}
    ibias = result.ibias_a or spec.ibias
    measured["started"] = simulate_startup(
        netlist_text, result, tech, vdd=spec.vdd, ibias=ibias, vref=spec.vref, cl=spec.cl,
        temp_c=spec.temp_min_c, corner=corner)["started"]
    if not measured["started"]:
        measured["notes"] = [STARTUP_NOT_SIMULATED if measured["started"] is None
                             else "does not start up"]
        return measured
    name, ports, body = parse_subckt(netlist_text)
    args = (tech, name, ports, inject_sizes(body, result), spec, ibias, corner)
    vref, current, line = _supply_sweep(*args)
    measured.update({
        "vref_error_v": abs(vref - spec.vref) if vref is not None else None,
        "temp_drift_ppm_per_c": _drift(*args),
        "line_reg_v_per_v": line,
        "psrr_db": _psrr(*args),
        "supply_current_a": current,
        "phase_margin_deg": _loop(*args),
    })
    measured["notes"] = [f"{m.label} not measured" for m in BANDGAP_METRICS
                         if measured[m.key] is None]
    return measured
