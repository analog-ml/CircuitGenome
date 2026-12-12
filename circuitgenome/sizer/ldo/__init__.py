"""The LDO sizer: an error amplifier of one or two stages, a pass device and
a feedback divider.

:func:`~.sizer.size_ldo` sizes an LDO circuit to an :class:`~.models.LdoSpec`
and predicts its :data:`~.models.LDO_METRICS`.  The error amplifier is sized
by the op-amp sizer (:mod:`~.error_amp`), a two-stage one's compensation
for the LDO's loop (:mod:`~.compensation`); the pass device and divider here
(:mod:`~.pass_device`); and the whole loop is read from its nodal equations
(:mod:`~.loop`).  :func:`~.verify.simulate_ldo` measures a sized LDO in
ngspice; :func:`~.retarget.retarget_ldo` re-sizes one whose measurement
missed the spec, and :func:`~.knob_search.knob_search_ldo` searches the
sizer's design knobs for one that meets it.
"""
from .knob_search import knob_search_ldo
from .loader import load_ldo_spec
from .models import LDO_BEST_CRITERIA, LDO_METRICS, LdoSpec
from .retarget import retarget_ldo
from .sizer import LdoIntent, size_ldo
from .verify import simulate_ldo

__all__ = ["LDO_BEST_CRITERIA", "LDO_METRICS", "LdoIntent", "LdoSpec", "knob_search_ldo",
           "load_ldo_spec", "retarget_ldo", "simulate_ldo", "size_ldo"]
