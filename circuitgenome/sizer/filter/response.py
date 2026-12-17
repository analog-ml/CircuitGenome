"""A filter's response: the frequencies it is read at, the metrics read off
it, and the sizer's prediction of it.

:func:`sweep_frequencies` and :func:`read_response` are shared by the
prediction here and the ngspice bench, so both read the same metrics off the
same frequencies.  :func:`predicted_response` builds the sized filter as a
small-signal network from its whole transistors
(:mod:`~circuitgenome.sizer.network.small_signal`), the op-amp's as well as
the network's resistors and capacitors, drives its input and solves for its
output over frequency.  Nothing about the op-amp is summarised first: its
finite gain and speed, its output resistance and the capacitance of its
inputs are all in the equations.
"""
from __future__ import annotations

import math

import numpy as np

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.gmid_model import GmIdModel
from ..models import TransistorSizing
from ..network.frequency_response import driven_response
from ..network.nodal import Network
from ..network.node_levels import estimate_node_levels
from ..network.rails import RAILS, rail_level
from ..network.small_signal import small_signal_params, stamp_devices
from .models import FilterSpec
from .network import (
    AMP_IN,
    IN,
    MFB,
    MID,
    OUT,
    VCM,
    ideal_attenuation_db,
    ideal_cutoff_hz,
    ideal_peaking_db,
    is_highpass,
    shape_of,
)

#: The sweep: from two decades below the cutoff to four above it, where an
#: op-amp close to ringing in feedback shows its bump, at this many points a
#: decade.
DECADES_BELOW, DECADES_ABOVE, POINTS_PER_DECADE = 2, 4, 50

#: How far below the passband the cutoff is read, in dB.
CUTOFF_DROP_DB = 3.0


def sweep_frequencies(spec: FilterSpec) -> np.ndarray:
    """The frequencies a filter's response is read at.

    :param spec: the filter spec.
    :returns: the frequencies in Hz, rising on a log scale from
        :data:`DECADES_BELOW` the cutoff to :data:`DECADES_ABOVE` it, and a
        decade past the stopband frequency, or a high-pass filter's
        passband frequency, when that lies outside.
    """
    cutoff = math.log10(spec.f_cutoff_hz)
    start, stop = cutoff - DECADES_BELOW, cutoff + DECADES_ABOVE
    if spec.highpass:
        start = min(start, math.log10(spec.stopband_hz) - 1.0)
        stop = max(stop, math.log10(spec.passband_hz) + 1.0)
    else:
        stop = max(stop, math.log10(spec.stopband_hz) + 1.0)
    return np.logspace(start, stop, int(round((stop - start) * POINTS_PER_DECADE)) + 1)


def read_response(freq_hz: np.ndarray, gain_db: np.ndarray,
                  spec: FilterSpec) -> dict[str, float | None]:
    """The response metrics of a filter, read off its gain over frequency.

    The passband level is the gain at the lowest frequency for a low-pass.
    A high-pass has no such end to read: its op-amp stops amplifying
    somewhere above the cutoff.  Its level is the gain at the spec's
    passband frequency, plus the little the ideal response itself is still
    short of its passband there (0.09 dB a decade above the cutoff at a
    ``q`` of 0.5), and its cutoff is looked for below that frequency.

    :param freq_hz: the frequencies in Hz, rising
        (:func:`sweep_frequencies`).
    :param gain_db: the size of the gain at each, in dB.
    :param spec: the filter spec.
    :returns: the four response metrics by
        :data:`~.models.FILTER_METRICS` key:

        * ``gain_error_db``: how far the passband level is from the spec's
          ``gain``.
        * ``f_cutoff_error``: how far the frequency where the gain is
          :data:`CUTOFF_DROP_DB` below the passband (the first one going up
          for a low-pass, the first one going down from the passband
          frequency for a high-pass) is from the ideal response's
          (:func:`~.network.ideal_cutoff_hz`), as a fraction of it; ``None``
          when the gain never falls that far.
        * ``peaking_db``: how far the highest gain is above the passband,
          beyond the ideal response's own bump
          (:func:`~.network.ideal_peaking_db`); never negative.
        * ``stopband_atten_db``: how far below the passband the gain is at
          the spec's stopband frequency.
    """
    log_f = np.log10(freq_hz)
    if spec.highpass:
        # Read downwards from the passband frequency: the same reading as a
        # low-pass's, on the curve turned around.
        passband = (float(np.interp(math.log10(spec.passband_hz), log_f, gain_db))
                    + ideal_attenuation_db(spec.f_cutoff_hz, spec.q, spec.passband_hz, True))
        keep = freq_hz <= spec.passband_hz
        path_f, path_db = log_f[keep][::-1], gain_db[keep][::-1]
    else:
        passband, path_f, path_db = float(gain_db[0]), log_f, gain_db
    below = np.nonzero(path_db <= passband - CUTOFF_DROP_DB)[0]
    cutoff_error = None
    if len(below) and below[0] > 0:
        i = below[0]
        # Between two points the gain is taken as a straight line over log f.
        t = (passband - CUTOFF_DROP_DB - path_db[i - 1]) / (path_db[i] - path_db[i - 1])
        cutoff = 10.0 ** (path_f[i - 1] + t * (path_f[i] - path_f[i - 1]))
        ideal = ideal_cutoff_hz(spec.f_cutoff_hz, spec.q, spec.highpass)
        cutoff_error = float(abs(cutoff - ideal) / ideal)
    at_stopband = float(np.interp(math.log10(spec.stopband_hz), log_f, gain_db))
    return {
        "f_cutoff_error": cutoff_error,
        "gain_error_db": abs(passband - 20.0 * math.log10(spec.gain)),
        "peaking_db": max(0.0, float(np.max(gain_db)) - passband - ideal_peaking_db(spec.q)),
        "stopband_atten_db": passband - at_stopband,
    }


def quiescent_levels(circuit: SynthesizedCircuit, model: GmIdModel,
                     sizing: dict[str, TransistorSizing],
                     resistor_ohms: dict[str, float], spec: FilterSpec) -> dict[str, float]:
    """The DC level of each net of the filter at rest.

    With the input at its rest level no current flows in the network, so the
    input, the network's nodes and the output all sit there.  The one
    exception is the middle node of a multiple-feedback high-pass, which
    only capacitors and a resistor to ground touch: it sits at ground.

    :param circuit: the filter circuit.
    :param model: the gm/Id model.
    :param sizing: every MOSFET's sizing.
    :param resistor_ohms: every sized resistor's value by ref.
    :param spec: the filter spec.
    :returns: net -> level in V for every net the estimate reaches
        (:func:`~circuitgenome.sizer.network.node_levels.estimate_node_levels`).
    """
    devices = [d for _, d in circuit.devices]
    pinned = {net: rail_level(net, spec.vdd, spec.vss) for net in RAILS}
    pinned.update({net: spec.vcm_v for net in (IN, OUT, AMP_IN, MID, VCM)})
    if is_highpass(circuit) and shape_of(circuit) == MFB:
        pinned[MID] = spec.vss
    return estimate_node_levels(
        [d for d in devices if d.type in ("nmos", "pmos")],
        [d for d in devices if d.type == "resistor"],
        resistor_ohms, sizing, model, pinned)


def predicted_response(circuit: SynthesizedCircuit, model: GmIdModel,
                       sizing: dict[str, TransistorSizing],
                       resistor_ohms: dict[str, float], capacitor_f: dict[str, float],
                       spec: FilterSpec) -> tuple[np.ndarray, np.ndarray]:
    """The sized filter's gain over frequency, from its small-signal network.

    The rails, the input and the ``vcm`` port are held; the input is driven
    with 1 V, through the resistor or the capacitor the network puts on it,
    and the load capacitor ``cl`` is on the output.

    :param circuit: the filter circuit.
    :param model: the gm/Id model.
    :param sizing: every MOSFET's sizing.
    :param resistor_ohms: every sized resistor's value by ref.
    :param capacitor_f: every sized capacitor's value by ref.
    :param spec: the filter spec.
    :returns: ``(frequencies in Hz, size of the gain in dB)``
        (:func:`sweep_frequencies`).
    :raises numpy.linalg.LinAlgError: when the network is singular.
    """
    devices = [d for _, d in circuit.devices]
    levels = quiescent_levels(circuit, model, sizing, resistor_ohms, spec)
    params = small_signal_params(devices, model, sizing, levels)
    net = Network()
    for name in sorted({n for d in devices for n in d.terminals.values()} - set(RAILS) - {IN, VCM}):
        net.node(name)
    stamp_devices(net, devices, params, resistor_ohms, capacitor_f)
    net.cap(OUT, None, spec.cl)
    drive = ({IN: 1.0},)
    G, C, b = net.matrices(drive)
    freq_hz = sweep_frequencies(spec)
    gain = driven_response(G, C, b[:, 0], net.capacitive_stimulus(drive)[:, 0],
                           net.named[OUT], 2.0 * math.pi * freq_hz)
    return freq_hz, 20.0 * np.log10(np.abs(gain))
