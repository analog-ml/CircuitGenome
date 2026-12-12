"""Device noise in an ngspice transient.

ngspice does not simulate device noise in a transient, so a bench that needs
it adds it: a current source of white Gaussian noise across each MOSFET, as a
piecewise-linear waveform (:func:`noise_source`).  A noiseless run first
reads each device's ``gm`` and ``gds`` at every instant (:func:`gm_gds_probes`),
which set the noise's density there.  Every source's samples come from a
seeded generator, so a run with the same seed repeats the same noise.
"""
from __future__ import annotations

import numpy as np

from ..models import TechParams
from .netlist import dev_prefix


def mosfets(body: list[str]) -> list[tuple[str, str, str, str]]:
    """The MOSFETs of a subcircuit's body.

    :param body: the body lines.
    :returns: per MOSFET, ``(ref, drain net, source net, type)``.
    """
    return [(tok[0], tok[1], tok[3], tok[5]) for tok in (line.split() for line in body)
            if tok and tok[0][:1].lower() == "m"]


def gm_gds_probes(tech: TechParams, body: list[str]) -> dict[str, tuple[str, str]]:
    """The vectors that read each MOSFET's ``gm`` and ``gds`` inside ``Xdut``.

    Name them in a ``save`` before the transient and in its ``wrdata``.

    :param tech: the technology the deck is built for.
    :param body: the subcircuit's body lines.
    :returns: MOSFET ref -> ``(gm vector, gds vector)``.
    """
    handles = {ref: dev_prefix(tech, ref, dtype) for ref, _d, _s, dtype in mosfets(body)}
    return {ref: (f"{handle}[gm]", f"{handle}[gds]") for ref, handle in handles.items()}


def white_noise_current(times: np.ndarray, density: np.ndarray,
                        rng: np.random.Generator) -> np.ndarray:
    """One realisation of a white noise current, sampled.

    Samples a step ``Δt`` apart with a variance of ``S/(2·Δt)``, joined by
    ramps, have the spectral density ``S`` at every frequency well under
    ``1/Δt``.

    :param times: the sample instants in s, evenly spaced.
    :param density: the spectral density ``S`` in A²/Hz at each instant.
    :param rng: the random generator the samples are drawn from.
    :returns: the current in A at each instant.
    """
    step = times[1] - times[0]
    return rng.standard_normal(len(times)) * np.sqrt(density / (2.0 * step))


def noise_source(name: str, plus: str, minus: str, times: np.ndarray,
                 current: np.ndarray) -> str:
    """A current source that plays sampled noise.

    :param name: the source's name; it must start with ``I``.
    :param plus: the net the current leaves.
    :param minus: the net it enters.
    :param times: the sample instants in s, evenly spaced.
    :param current: the current in A at each instant.
    :returns: the source's line: a piecewise-linear waveform through the
        samples, zero a step before the first and a step after the last.
    """
    step = times[1] - times[0]
    points = " ".join(f"{t:.6e} {i:.4e}" for t, i in zip(times, current))
    return (f"{name} {plus} {minus} "
            f"PWL({times[0] - step:.6e} 0 {points} {times[-1] + step:.6e} 0)\n")
