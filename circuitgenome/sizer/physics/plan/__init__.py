"""Before any width exists: what the spec asks of every device.

:mod:`.currents` gives each transistor its quiescent current from KCL and the
bias current, with the load resistors, as a ``CurrentPlan``, and
:mod:`.matching` says which devices must be sized alike:
matched sets, and current-mirror outputs in their current ratio.
:mod:`.passives` sizes the load resistors and assigns the
compensation caps.  :mod:`.requirements` turns the performance spec into a gm
target and a saturation-voltage limit per device, and picks the compensation
caps, as a ``Requirements``.  A sizer takes these and chooses the widths and
lengths.
"""
