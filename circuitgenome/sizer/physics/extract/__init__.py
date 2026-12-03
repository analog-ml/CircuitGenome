"""After a sizer has chosen every W/L: the small-signal model the circuit presents.

:mod:`.stage_chain` holds the gain stages and the loop closed around them
(:class:`~.stage_chain.StageChain`) and the function that builds it, with
:mod:`.rout` reading an output resistance, :mod:`.node_levels` the DC level
of each net and :mod:`.cmfb_coupling` the common-mode feedback loop.  Three
modules read what the chain does not hold off the sized circuit:
:mod:`.rejection` what CMRR and PSRR need, :mod:`.swing` the output swing,
and :mod:`.supply` the supply current.
"""
