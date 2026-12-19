"""The bandgap's start-up check: switch the supply on and see whether the
output arrives.

A bandgap's loop holds two nodes equal, and they are also equal when no
current flows anywhere and the output is at 0 V.  A circuit resting there
would be a reference that never switches on, whatever its other figures, so
a bandgap is first asked to start: the supply and the bias current rise from
zero together (:func:`~circuitgenome.sizer.spice.rig.ramped_supply_and_bias`)
over :data:`RAMP_S`, the bench waits :data:`WAIT_S`, and
:func:`read_startup` reads where the output went.

ngspice does not find the dead state in the bandgaps built here.  The
current sources' gate is not held at the supply when nothing flows: it sits
where leakage leaves it, the sources pass a little current, and the loop
pulls itself up.  At hand-set sizes every circuit whose op-amp can hold the
loop starts, the quickest in 75 µs and the slowest, an NMOS pair on a
resistor tail at −40 °C, in 13 ms; a DC solve told to begin at the dead
state lands on the working one.  So no start-up circuit is built, and the
check is a guard on a sized circuit, run where starting is slowest: cold.
Real chips usually carry a start-up circuit all the same, since device
mismatch can hold a loop down where typical devices do not.
"""
from __future__ import annotations

import numpy as np

from ..models import SizingResult, TechParams
from ..spice.netlist import dut, inject_sizes, parse_subckt
from ..spice.ngspice import run
from ..spice.rig import iref_sink, ramped_supply_and_bias
from ..spice.temperature import at_temperature

#: How long the supply and the bias current take to rise, in s.
RAMP_S = 100e-6
#: How long the bench waits for the output after the rise, in s: about four
#: times the slowest start seen.
WAIT_S = 50e-3
#: How many output points the transient is asked for.
POINTS = 1000
#: The output has started when it ends within this fraction of its target.
STARTED_BAND = 0.1
#: The output has settled when it stays within this fraction of where it
#: ends.
SETTLED_BAND = 0.01
#: The last part of the wait, as a fraction of the run, over which the output
#: must already be settled: a slow climb that only just reaches the band is
#: not a start.
SETTLED_TAIL = 0.1

#: The integration method of the transient.  The loop is fast (it crosses
#: 0 dB at tens of megahertz) and the wait is long, so the solver takes
#: steps far longer than the loop's own time, and ngspice's default method
#: (trapezoidal) then makes a settled output hop between two values a step
#: apart.  Gear's method damps that.
_METHOD = ".options method=gear\n"

#: The deck's net for each port of a bandgap subcircuit.
_NETMAP = {"ibias": "ibias", "vref": "vref", "vdd!": "vdd", "gnd!": "0"}


def read_startup(time_s: np.ndarray, vref_v: np.ndarray, target_v: float) -> dict:
    """Read a start-up transient: did the output arrive, where, and when.

    :param time_s: the transient's times in s, rising.
    :param vref_v: the output at those times, in V.
    :param target_v: the level the output should arrive at, in V.
    :returns: ``started``, whether the output ends within
        :data:`STARTED_BAND` of the target and was already settled over the
        last :data:`SETTLED_TAIL` of the run; ``vref_v``, where it ends; and
        ``startup_time_s``, the time after which it stays within
        :data:`SETTLED_BAND` of where it ends, ``None`` when it did not
        start.
    """
    end = float(vref_v[-1])
    outside = np.nonzero(np.abs(vref_v - end) > SETTLED_BAND * abs(end))[0]
    settled_at = float(time_s[outside[-1] + 1]) if len(outside) else float(time_s[0])
    span = time_s[-1] - time_s[0]
    started = (abs(end - target_v) <= STARTED_BAND * abs(target_v)
               and settled_at <= time_s[-1] - SETTLED_TAIL * span)
    return {"started": bool(started), "vref_v": end,
            "startup_time_s": settled_at if started else None}


def simulate_startup(netlist_text: str, result: SizingResult, tech: TechParams, *,
                     vdd: float, ibias: float, vref: float, cl: float,
                     temp_c: float | None = None, corner: str | None = None) -> dict:
    """Switch a sized bandgap on in ngspice and read whether it starts.

    :param netlist_text: the bandgap's flat, unsized netlist.
    :param result: its sizing.
    :param tech: the technology.
    :param vdd: the supply the ramp ends at, in V.
    :param ibias: the op-amp's bias current the ramp ends at, in A.
    :param vref: the level the output should arrive at, in V.
    :param cl: the load capacitor on the output, in F.
    :param temp_c: the temperature in °C; ``None`` for 27 °C.  Starting is
        slowest cold.
    :param corner: the PDK corner; ``None`` for the technology's nominal one.
    :returns: :func:`read_startup`'s entries.  When ngspice gives no result
        all three are ``None``: a run that failed says nothing about the
        circuit, so ``started`` is unknown, not ``False``.
    """
    name, ports, body = parse_subckt(netlist_text)
    body = inject_sizes(body, result)
    stop = RAMP_S + WAIT_S
    deck = (dut(tech, name, body, corner).replace("__PORTS__", " ".join(ports))
            + at_temperature(temp_c) + _METHOD
            + ramped_supply_and_bias(vdd, ibias, RAMP_S, sink=iref_sink(body))
            + f"Cl vref 0 {cl}\n"
            + f"Xdut {' '.join(_NETMAP[p] for p in ports)} {name}\n"
            + f".control\ntran {stop / POINTS:g} {stop:g}\n"
            + "wrdata __OUT__ v(vref)\n.endc\n.end\n")
    table = run(deck)
    if table is None:
        return {"started": None, "vref_v": None, "startup_time_s": None}
    return read_startup(table[:, 0], table[:, 1], vref)
