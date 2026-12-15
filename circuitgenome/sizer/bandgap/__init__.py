"""The bandgap reference: its start-up check.

:func:`~.startup.simulate_startup` switches a sized bandgap on in ngspice,
its supply rising from 0 V, and reports whether the output arrives at its
level.  The bandgap's spec, sizer and other benches are not built yet.
"""
from .startup import simulate_startup

__all__ = ["simulate_startup"]
