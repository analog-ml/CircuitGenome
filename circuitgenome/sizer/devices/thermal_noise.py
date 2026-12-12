"""A MOSFET channel's thermal noise.

The electrons in a conducting channel move at random, so the drain current
carries white noise.  Its spectral density is ``4kT·γ·gm`` while the
transistor amplifies (saturation) and ``4kT·gds``, a resistor's, while it
conducts as a switch (triode).  :func:`channel_noise_density` adds the two,
so it follows a transistor through both.

The comparator's and the VCO's noise models, and the benches that add the
noise to an ngspice transient, read the same constants.
"""
from __future__ import annotations

#: ``kT`` in J at 300.15 K, ngspice's default temperature (27 °C).
THERMAL_ENERGY_J = 1.380649e-23 * 300.15
#: The channel's noise factor ``γ``: 2/3 for a long channel in saturation,
#: and close to that in weak inversion.
NOISE_GAMMA = 2.0 / 3.0


def channel_noise_density(gm, gds):
    """The spectral density of a MOSFET channel's noise current.

    :param gm: the transconductance in A/V, a number or an array.
    :param gds: the output conductance in A/V, the same shape.
    :returns: ``4kT·(γ·gm + gds)`` in A²/Hz.
    """
    return 4.0 * THERMAL_ENERGY_J * (NOISE_GAMMA * gm + gds)
