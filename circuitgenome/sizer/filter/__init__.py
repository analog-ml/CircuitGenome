"""The active filter sizer: an op-amp and a resistor-capacitor network.

:func:`~.sizer.size_filter` sizes a filter circuit to a
:class:`~.models.FilterSpec` and predicts its
:data:`~.models.FILTER_METRICS`.  The op-amp is sized by the op-amp sizer
(:mod:`~circuitgenome.sizer.opamp.embedded`); the network's values follow
from the cutoff and the corner (:mod:`~.network`), and the response of the
whole sized circuit is read from its node equations (:mod:`~.response`).
:func:`~.verify.simulate_filter` measures a sized filter in ngspice.
"""
from .loader import load_filter_spec
from .models import FILTER_BEST_CRITERIA, FILTER_METRICS, FilterSpec
from .sizer import size_filter
from .verify import simulate_filter

__all__ = ["FILTER_BEST_CRITERIA", "FILTER_METRICS", "FilterSpec", "load_filter_spec",
           "simulate_filter", "size_filter"]
