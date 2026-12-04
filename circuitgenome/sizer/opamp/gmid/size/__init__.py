"""Choosing each W/L, and checking that the sized circuit can bias.

:mod:`.geometry` reads every width and length off the gm/Id table.  The DC
checks follow it and repair what they can: :mod:`.headroom` the tail and CMFB
headroom, :mod:`.stage_interface` the level at which the first stage
meets the next.  :mod:`.resistors` sizes the resistors that are not loads, and
:mod:`.bias_levels` tunes the bias generator's level devices.
"""
