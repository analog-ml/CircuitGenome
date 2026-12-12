"""The comparator sizer: a StrongARM latch sized from one tail current.

:func:`~.sizer.size_comparator` sizes a StrongARM to a
:class:`~.models.ComparatorSpec` and predicts its
:data:`~.models.COMPARATOR_METRICS`: the decision delay, the energy per
decision, the reset time, the input-referred offset (:mod:`~.timing`), the
input common-mode range and the kickback charge.  It
reads the gm/Id table for the input pair and the latch, the I–V table for the
switches, and the technology's mismatch coefficients for the offset.
:func:`~.verify.simulate_comparator` measures a sized StrongARM in ngspice.
"""
from .loader import load_comparator_spec
from .models import COMPARATOR_BEST_CRITERIA, COMPARATOR_METRICS, ComparatorSpec
from .sizer import size_comparator
from .verify import simulate_comparator

__all__ = ["COMPARATOR_BEST_CRITERIA", "COMPARATOR_METRICS", "ComparatorSpec",
           "load_comparator_spec", "simulate_comparator", "size_comparator"]
