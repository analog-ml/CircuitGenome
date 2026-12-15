Bandgap Reference
=================

The bandgap sizer: the PNP core's two resistors read from the PNP's table,
three matched current sources, and an op-amp sized by the op-amp sizer, with
the predicted metrics and the ngspice benches that measure them.
:doc:`../../theory/bandgap_sizing` explains each step.

.. automodule:: circuitgenome.sizer.bandgap

Sizer
-----

.. automodule:: circuitgenome.sizer.bandgap.sizer
   :members:
   :undoc-members:

Spec and metrics
----------------

.. automodule:: circuitgenome.sizer.bandgap.models
   :members:
   :undoc-members:

.. automodule:: circuitgenome.sizer.bandgap.loader
   :members:

The PNP core
------------

.. automodule:: circuitgenome.sizer.bandgap.core
   :members:
   :undoc-members:

The loop
--------

.. automodule:: circuitgenome.sizer.bandgap.loop
   :members:
   :undoc-members:

SPICE benches
-------------

.. automodule:: circuitgenome.sizer.bandgap.verify
   :members:
   :undoc-members:

Start-up check
--------------

.. automodule:: circuitgenome.sizer.bandgap.startup
   :members:
   :undoc-members:
