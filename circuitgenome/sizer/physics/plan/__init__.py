"""Before any width exists: what the spec asks of every device.

:mod:`.currents` gives each transistor its quiescent current from KCL and the
bias current.  :mod:`.passives` sizes the load resistors and assigns the
compensation caps.  :mod:`.requirements` turns the performance spec into a gm
target and a saturation-voltage limit per device, and picks the compensation
caps.  A sizer takes these and chooses the widths and lengths.
"""
