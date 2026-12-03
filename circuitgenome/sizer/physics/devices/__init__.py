"""What one transistor does: the device-model interface and its two backends.

:mod:`.device_model` is the interface every other part of the physics calls
(:class:`~.device_model.DeviceModel`).  :mod:`.square_law_model` implements it
from the textbook square law, and :mod:`.gmid_model` from a measured gm/Id
table, which :mod:`.gmid_lut` reads.
"""
