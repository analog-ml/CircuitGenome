"""How the feedback loop responds, and the compensation schemes it is solved for.

:mod:`~circuitgenome.sizer.network.nodal` writes a small-signal circuit as
node equations.
:mod:`.open_loop_response` builds an amplifier's open loop from them and reads
GBW, phase margin and pole damping off the solution.  :mod:`.compensation`
keeps one row of rules per compensation scheme, with the closed-form rules
that size a scheme's parts, and :mod:`.rnmc` searches for a stable
reversed-nested-Miller design.
"""
