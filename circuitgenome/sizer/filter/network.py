"""The filter's resistor-capacitor network: its shape, its ideal response and
its component values.

A second-order low-pass filter is fixed by two numbers: its natural frequency
``f0`` and its quality factor ``Q``.  With a perfect op-amp its gain at
frequency ``f`` is ``1 / (1 − (f/f0)² + j·(f/f0)/Q)`` times its passband
gain.  :func:`ideal_cutoff_hz`, :func:`ideal_peaking_db` and
:func:`ideal_attenuation_db` read off that formula what the metrics and the
sizer compare against, and
:func:`network_values` gives the resistors and capacitors that make it, at a
chosen resistance.

The formulas fix products and ratios only: any resistance works if the
capacitors scale with it.  The sizer chooses the resistance
(:mod:`~circuitgenome.sizer.filter.sizer`).
"""
from __future__ import annotations

import math

from circuitgenome.synthesizer.models import SynthesizedCircuit

from .models import FilterSpec

#: The two shapes, named by their network's category in ``filter_modules.yaml``.
SALLEN_KEY, MFB = "sallen_key_network", "mfb_network"

#: The slot the network fills, and the nets the templates give it: the
#: filter's input and output, the op-amp input the network drives, the
#: network's own middle node, and a multiple-feedback filter's rest level.
NETWORK_SLOT = "filter_network"
IN, OUT, AMP_IN, MID, VCM = "in", "out", "net_ampin", f"{NETWORK_SLOT}_mid", "vcm"


def shape_of(circuit: SynthesizedCircuit) -> str:
    """A filter circuit's shape.

    :param circuit: a filter circuit.
    :returns: :data:`SALLEN_KEY` or :data:`MFB`.
    """
    return circuit.variant_map[NETWORK_SLOT].category


def ideal_cutoff_hz(f0_hz: float, q: float) -> float:
    """Where an ideal second-order low-pass response is 3 dB below its
    passband: ``f0`` itself for the Butterworth ``q`` of ``1/√2``, above it
    for a sharper corner and below it for a softer one.

    :param f0_hz: the natural frequency in Hz.
    :param q: the quality factor.
    :returns: the −3 dB frequency in Hz.
    """
    k = 1.0 - 1.0 / (2.0 * q * q)
    return f0_hz * math.sqrt(k + math.sqrt(k * k + 1.0))


def ideal_peaking_db(q: float) -> float:
    """How far an ideal second-order low-pass response rises above its
    passband: nothing up to the Butterworth ``q`` of ``1/√2``, a bump near
    the corner above it.

    :param q: the quality factor.
    :returns: the peak above the passband level in dB, never negative.
    """
    if q <= 1.0 / math.sqrt(2.0):
        return 0.0
    return 20.0 * math.log10(q / math.sqrt(1.0 - 1.0 / (4.0 * q * q)))


def ideal_attenuation_db(f0_hz: float, q: float, f_hz: float) -> float:
    """How far below its passband an ideal second-order low-pass response
    is at one frequency: 40 dB a decade above ``f0``.

    :param f0_hz: the natural frequency in Hz.
    :param q: the quality factor.
    :param f_hz: the frequency in Hz.
    :returns: the attenuation in dB; negative inside a corner's bump.
    """
    x = f_hz / f0_hz
    return 20.0 * math.log10(math.hypot(1.0 - x * x, x / q))


def network_values(shape: str, spec: FilterSpec,
                   r_ohm: float) -> tuple[dict[str, float], dict[str, float]]:
    """The network's resistors and capacitors for the spec's cutoff and
    corner, at a chosen resistance.

    With ``ω0 = 2π·f_cutoff_hz``:

    * **Sallen-Key**, both resistors ``R``: ``c1 = 2·Q/(ω0·R)`` (the
      capacitor fed back from the output) and ``c2 = 1/(2·Q·ω0·R)`` (the one
      to ground).  The gain is 1 whatever the spec asks.
    * **Multiple-feedback**, gain ``H``: the feedback resistor ``r2 = R``,
      ``r1 = R/H`` (which sets the gain ``−r2/r1``) and ``r3 = R/(1 + H)``,
      the choice that needs the smallest capacitor ratio; then
      ``c1 = 2·Q·(1 + H)/(ω0·R)`` (to ground) and ``c2 = 1/(2·Q·ω0·R)``
      (fed back).

    :param shape: :data:`SALLEN_KEY` or :data:`MFB`.
    :param spec: the filter spec.
    :param r_ohm: the resistance ``R`` in Ω.
    :returns: ``(resistors in Ω, capacitors in F)``, each by device ref.
    """
    w0_r = 2.0 * math.pi * spec.f_cutoff_hz * r_ohm
    small = 1.0 / (2.0 * spec.q * w0_r)
    if shape == SALLEN_KEY:
        resistors = {"r1": r_ohm, "r2": r_ohm}
        capacitors = {"c1": 2.0 * spec.q / w0_r, "c2": small}
    else:
        resistors = {"r1": r_ohm / spec.gain, "r2": r_ohm, "r3": r_ohm / (1.0 + spec.gain)}
        capacitors = {"c1": 2.0 * spec.q * (1.0 + spec.gain) / w0_r, "c2": small}
    return ({f"{ref}_{NETWORK_SLOT}": value for ref, value in resistors.items()},
            {f"{ref}_{NETWORK_SLOT}": value for ref, value in capacitors.items()})
