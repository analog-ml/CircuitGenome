"""The bandgap reference sizer: an op-amp, three current sources and a PNP
core.

:func:`~.sizer.size_bandgap` sizes a bandgap circuit to a
:class:`~.models.BandgapSpec` and predicts its
:data:`~.models.BANDGAP_METRICS`.  The core's resistors come from the PNP's
table (:mod:`~circuitgenome.sizer.bandgap.core`), the op-amp is sized by the
op-amp sizer (:mod:`~circuitgenome.sizer.opamp.embedded`), and the loop's
readings come from the whole sized circuit's node equations
(:mod:`~circuitgenome.sizer.bandgap.loop`).
:func:`~.verify.simulate_bandgap` measures a sized bandgap in ngspice,
after :func:`~.startup.simulate_startup` has switched it on and seen its
output arrive.
"""
from .loader import load_bandgap_spec
from .models import BANDGAP_BEST_CRITERIA, BANDGAP_METRICS, BandgapSpec
from .sizer import size_bandgap
from .startup import simulate_startup
from .verify import simulate_bandgap

__all__ = ["BANDGAP_BEST_CRITERIA", "BANDGAP_METRICS", "BandgapSpec", "load_bandgap_spec",
           "simulate_bandgap", "simulate_startup", "size_bandgap"]
