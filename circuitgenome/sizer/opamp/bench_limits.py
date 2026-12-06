"""Two limits of the open-loop AC bench that the sizer's predictions also need.

The SPICE bench (:mod:`~circuitgenome.sizer.opamp.verify.benches.ac`) reads DC gain at
the first point of its AC sweep, through a feedback loop that holds the
operating point.  Both set how much gain the bench can read, and the sizer
flags a prediction beyond that
(:func:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.open_loop_gain_measurable`).
The numbers live here, in a module that imports nothing from either side, so
the bench and the prediction read the same ones.
"""
from __future__ import annotations

import math

#: The single-ended bench's DC feedback loop, as written into its deck: the
#: inductor in H and the capacitor in F.
LOOP_L_H, LOOP_C_F = "1e12", "1e3"

#: First point of the open-loop AC sweep (Hz), where the gain bench reads DC
#: gain.  The sizer's open-loop-measurability ceiling derives from it.
AC_START_HZ = 1e-3

#: Open-loop gain (dB) at which the single-ended bench's DC feedback loop
#: closes at :data:`AC_START_HZ`.  ``Lfb`` and ``Cfb`` feed back a fraction
#: ``β = 1/(ω²·Lfb·Cfb)`` of the output there (2.5e-11 at 1 mHz), so the loop
#: gain ``A0·β`` reaches 1 at ``A0 = ω²·Lfb·Cfb``: ≈ 212 dB.  The sizer caps its
#: measurability ceiling here.
AC_LOOP_LIMIT_DB = 20.0 * math.log10(
    (2.0 * math.pi * AC_START_HZ) ** 2 * float(LOOP_L_H) * float(LOOP_C_F))
