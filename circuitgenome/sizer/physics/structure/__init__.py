"""What the circuit is, before any number is attached to it.

:mod:`.conventions` holds the slot and net names the sizer relies on and the
questions those names settle.  :mod:`.circuit_view` turns a recognition result
into the per-slot device lists both sizers start from.  :mod:`.recognition`
answers the questions that need the wiring: which device is a mirror's
reference, where the signal path ends, what kind of load a slot holds.
"""
