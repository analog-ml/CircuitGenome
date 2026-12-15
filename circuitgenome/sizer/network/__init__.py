"""A sized network of devices, whatever the circuit is for.

:mod:`.rails` says which nets are supply rails and the level each sits at,
and :mod:`.stacks` finds the devices stacked between a net and a rail.
:mod:`.nodal` writes a small-signal circuit as node equations and reads its
poles, and :mod:`.frequency_response` reads a loop's gain over frequency off
them: its 0 dB crossings and phase margins.  :mod:`.node_levels` estimates
the DC level of each net from a solved sizing, :mod:`.small_signal` puts a
sized circuit's whole transistors into the node equations at those levels,
and :mod:`.rout` reads the output resistance at a node, cascodes included.  :mod:`.transient` follows a
sized circuit's nodes in time, from the I–V table.  Nothing here knows a slot
name or a spec.
"""
