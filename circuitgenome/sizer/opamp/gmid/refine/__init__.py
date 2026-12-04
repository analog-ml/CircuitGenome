"""Plans re-made on the sized circuit, for the pipeline to size again.

:mod:`.two_stage` raises a two-stage amplifier's gm targets to
what its GBW and phase margin need in the open-loop model, and
:mod:`.rnmc` re-plans a reversed-nested-Miller inner loop on the
circuit's real gm and parasitics.  Each re-plan returns ``(plan, changed)``:
the :class:`~.plan.SizingPlan` to size against, and whether it differs from
the one passed in; each module's ``refine_*`` function re-plans and re-sizes
in rounds.  :data:`REFINERS` picks a circuit's by its compensation rules.
The search itself is in :mod:`circuitgenome.sizer.opamp.physics`.
"""
from ...physics.loop.compensation import REVERSED_NESTED_MILLER, TWO_STAGE_MILLER
from .rnmc import refine_rnmc
from .two_stage import refine_two_stage

#: The re-plan each compensation scheme gets on the sized circuit, by its
#: rules row (:attr:`~.circuit_view.CircuitView.compensation`).  Nested Miller
#: has none: its inner loop is planned from closed forms.
REFINERS = {
    TWO_STAGE_MILLER: refine_two_stage,
    REVERSED_NESTED_MILLER: refine_rnmc,
}
