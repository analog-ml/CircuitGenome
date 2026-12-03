"""After a sizer has chosen every W/L: the small-signal model the circuit presents.

:mod:`.stage_chain` holds that model (:class:`~.stage_chain.StageChain`) and
the function that builds it.  The other modules each read one part of it off
the sized circuit: :mod:`.rout` an output resistance, :mod:`.node_levels` the
DC level of each net, :mod:`.rejection` CMRR and PSRR, :mod:`.cmfb_coupling`
the common-mode feedback loop, :mod:`.swing` the output swing, and
:mod:`.supply` the supply current.
"""
