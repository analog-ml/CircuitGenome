"""The sample-and-hold sizer: a sampling switch, a hold capacitor and an
op-amp follower.

:func:`~.sizer.size_sample_hold` sizes a sample-and-hold circuit to a
:class:`~.models.SampleHoldSpec` and predicts its
:data:`~.models.SAMPLE_HOLD_METRICS`.  The follower is sized by the op-amp
sizer (:mod:`~circuitgenome.sizer.opamp.embedded`), the switch and the hold
capacitor from the acquisition and pedestal bounds
(:mod:`~circuitgenome.sizer.sample_hold.sizer`), and the track phase's
readings come from the whole sized circuit followed with its switch closed
(:mod:`~circuitgenome.sizer.sample_hold.tracking`).
:func:`~.verify.simulate_sample_hold` measures a sized circuit in ngspice
over five track-and-hold cycles.
"""
from .loader import load_sample_hold_spec
from .models import SAMPLE_HOLD_BEST_CRITERIA, SAMPLE_HOLD_METRICS, SampleHoldSpec
from .sizer import size_sample_hold
from .verify import simulate_sample_hold

__all__ = ["SAMPLE_HOLD_BEST_CRITERIA", "SAMPLE_HOLD_METRICS", "SampleHoldSpec",
           "load_sample_hold_spec", "simulate_sample_hold", "size_sample_hold"]
