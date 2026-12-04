"""Targets re-planned on the sized circuit, and handed back to the sizer.

The first plan (:mod:`~circuitgenome.sizer.opamp.physics.plan`) works from estimates.
Once a circuit is sized, its real gm and parasitics are known, and a spec the
estimates left short can be closed: :mod:`.two_stage` finds the gm a two-stage
amplifier needs for its GBW and phase margin, and :mod:`.cmrr` raises the
input pair's gm until a CMRR target is met.  The sizer then sizes again.
"""
