Sample-and-Hold
===============

The sample-and-hold sizer: a follower sized by the op-amp sizer, a sampling
switch and a hold capacitor chosen from the acquisition and pedestal bounds,
the track phase read from the whole sized circuit followed with its switch
closed, and the ngspice bench that measures it.  :doc:`../../theory/sample_hold_sizing` explains each step.

.. automodule:: circuitgenome.sizer.sample_hold

Sizer
-----

.. automodule:: circuitgenome.sizer.sample_hold.sizer
   :members:
   :undoc-members:

Spec and metrics
----------------

.. automodule:: circuitgenome.sizer.sample_hold.models
   :members:
   :undoc-members:

.. automodule:: circuitgenome.sizer.sample_hold.loader
   :members:

The track phase
---------------

.. automodule:: circuitgenome.sizer.sample_hold.tracking
   :members:
   :undoc-members:

SPICE benches
-------------

.. automodule:: circuitgenome.sizer.sample_hold.verify
   :members:
   :undoc-members:
