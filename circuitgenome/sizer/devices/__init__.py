"""What one transistor does: the device-model interface and its two backends.

:mod:`.device_model` is the interface every other part of the physics calls
(:class:`~.device_model.DeviceModel`).  :mod:`.square_law_model` implements it
from the textbook square law, and :mod:`.gmid_model` from a measured gm/Id
table, which :mod:`.gmid_lut` reads.  :mod:`.iv_table` reads a second measured
table, the drain current over the whole ``Vgs`` × ``Vds`` range, for devices
the gm/Id table does not cover: switches driven fully on, and devices far
above threshold.  :mod:`.bjt_table` reads a third, of another device: the
unit PNP's voltage over current and temperature, for a bandgap reference.
"""
