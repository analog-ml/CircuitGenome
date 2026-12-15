"""Measure a sized active filter in ngspice: one AC sweep and one operating
point.

The filter's input rests at the spec's ``vcm`` and carries the 1 V AC
stimulus; a multiple-feedback filter's ``vcm`` port is held at the same
level, and the load capacitor ``cl`` is on the output.

* **The response metrics** (cutoff error, passband gain error, peaking and
  stopband attenuation) are read off one AC sweep by
  :func:`~.response.read_response`, over the frequencies of
  :func:`~.response.sweep_frequencies`: the reader and the sweep the sizer's
  prediction uses, so a prediction and its measurement differ only in how
  the gain was obtained.
* **Power** is the supply current at the operating point, times ``vdd``.

The bench is small-signal: it does not show how large a signal the filter
takes.
"""
from __future__ import annotations

from ..models import SizingResult, TechParams
from ..spice.netlist import dut, inject_sizes, parse_subckt
from ..spice.ngspice import run
from ..spice.rig import iref_sink, supply_and_bias
from .models import FILTER_METRICS, FilterSpec
from .network import IN, OUT, VCM
from .response import POINTS_PER_DECADE, read_response, sweep_frequencies

#: The deck's net for each port of a filter subcircuit.
_NETMAP = {"ibias": "ibias", IN: IN, OUT: OUT, VCM: VCM, "vdd!": "vdd", "gnd!": "0"}


def _deck(tech: TechParams, name: str, ports: list[str], body: list[str],
          spec: FilterSpec, ibias: float, control: str, corner: str | None) -> str:
    """A full deck around the sized filter.

    :param tech: the technology.
    :param name: the filter subcircuit's name.
    :param ports: its ports.
    :param body: its sized body lines.
    :param spec: the filter spec (supply, rest level, load capacitor).
    :param ibias: the op-amp's bias current in A.
    :param control: the ``.control`` block's commands.
    :param corner: the PDK corner; ``None`` for the nominal one.
    :returns: the deck text.
    """
    return (dut(tech, name, body, corner).replace("__PORTS__", " ".join(ports))
            + supply_and_bias(spec.vdd, ibias, sink=iref_sink(body))
            + f"Vin {IN} 0 dc {spec.vcm_v} ac 1\n"
            + (f"Vcm {VCM} 0 dc {spec.vcm_v}\n" if VCM in ports else "")
            + f"Cl {OUT} 0 {spec.cl}\n"
            + f"Xdut {' '.join(_NETMAP[p] for p in ports)} {name}\n"
            + f".control\n{control}\n.endc\n.end\n")


def simulate_filter(netlist_text: str, result: SizingResult, tech: TechParams,
                    spec: FilterSpec, corner: str | None = None) -> dict:
    """Measure a sized filter's metrics in ngspice.

    :param netlist_text: the filter's flat, unsized netlist.
    :param result: its sizing
        (:func:`~circuitgenome.sizer.filter.sizer.size_filter`); its
        ``ibias_a`` is the bias current the bench supplies, the spec's
        ``ibias`` when it has none.
    :param tech: the technology.
    :param spec: the filter spec.
    :param corner: the PDK corner; ``None`` for the technology's nominal one.
    :returns: one entry per :data:`~.models.FILTER_METRICS` key, ``None``
        for a metric that could not be measured, and ``notes`` explaining
        each ``None``.
    """
    name, ports, body = parse_subckt(netlist_text)
    body = inject_sizes(body, result)
    ibias = result.ibias_a if result.ibias_a is not None else spec.ibias
    measured: dict = {m.key: None for m in FILTER_METRICS}
    notes = []

    freq_hz = sweep_frequencies(spec)
    sweep = run(_deck(tech, name, ports, body, spec, ibias,
                      f"ac dec {POINTS_PER_DECADE} {freq_hz[0]} {freq_hz[-1]}\n"
                      f"wrdata __OUT__ vdb({OUT})", corner))
    if sweep is None:
        notes.append("the AC sweep did not finish")
    else:
        measured.update(read_response(sweep[:, 0], sweep[:, 1], spec))
        if measured["f_cutoff_error"] is None:
            notes.append("the gain never falls 3 dB below the passband")

    supply = run(_deck(tech, name, ports, body, spec, ibias,
                       "op\nwrdata __OUT__ i(Vsup)", corner))
    if supply is None:
        notes.append("the operating point did not converge")
    else:
        measured["power_w"] = abs(float(supply[0, 1])) * spec.vdd
    return {**measured, "notes": notes}
