"""The VCO sizer: a ring oscillator sized from the current ``vctrl`` sets,
current-starved or differential.

:func:`~.sizer.size_vco` sizes a ring to a :class:`~.models.VcoSpec` and
predicts its :data:`~.models.VCO_METRICS`: the frequency at both ends of the
control range, the power, the tuning curve's gain, linearity and supply
sensitivity, and the period jitter and phase noise.  A current-starved ring's
devices are sized from a closed form (:mod:`~.ring`), and its frequency and
power read from the sized ring followed step by step (:mod:`~.oscillation`);
a differential ring's come from its own closed form (:mod:`~.differential`).
It reads the I–V table for every device's current and the gm/Id table for
the bias mirror.
:func:`~.verify.simulate_vco` measures a sized ring in ngspice.
"""
from .loader import load_vco_spec
from .models import VCO_BEST_CRITERIA, VCO_METRICS, VcoSpec
from .sizer import size_vco
from .verify import simulate_vco

__all__ = ["VCO_BEST_CRITERIA", "VCO_METRICS", "VcoSpec", "load_vco_spec", "simulate_vco",
           "size_vco"]
