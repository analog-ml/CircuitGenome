Active Filter
=============

The filter sizer: an op-amp sized by the op-amp sizer, and a
resistor-capacitor network chosen for the cutoff and the corner, with the
predicted response of the whole circuit and the ngspice bench that measures
it.  :doc:`../../theory/filter_sizing`
explains each step.

.. automodule:: circuitgenome.sizer.filter

Sizer
-----

.. automodule:: circuitgenome.sizer.filter.sizer
   :members:
   :undoc-members:

Spec and metrics
----------------

.. automodule:: circuitgenome.sizer.filter.models
   :members:
   :undoc-members:

.. automodule:: circuitgenome.sizer.filter.loader
   :members:

The network and the ideal response
----------------------------------

.. automodule:: circuitgenome.sizer.filter.network
   :members:
   :undoc-members:

The response: its sweep, its metrics and its prediction
-------------------------------------------------------

.. automodule:: circuitgenome.sizer.filter.response
   :members:
   :undoc-members:

Bench
-----

.. automodule:: circuitgenome.sizer.filter.verify
   :members:
