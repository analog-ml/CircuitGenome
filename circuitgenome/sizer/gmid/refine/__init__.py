"""Plans re-made on the sized circuit, for the pipeline to size again.

:mod:`.two_stage` raises a two-stage amplifier's gm targets to
what its GBW and phase margin need in the open-loop model, and
:mod:`.rnmc` re-plans a reversed-nested-Miller inner loop on the
circuit's real gm and parasitics.  Each returns ``(plan, changed)``: the
:class:`~.plan.SizingPlan` to size against, and whether it differs from the
one passed in.  The search itself is in :mod:`circuitgenome.sizer.physics`.
"""
