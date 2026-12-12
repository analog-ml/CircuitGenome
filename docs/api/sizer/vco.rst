VCO
===

The VCO sizer: a current-starved or differential ring sized from the current ``vctrl`` sets, and
its predicted frequency range, power, tuning curve, period jitter and phase
noise, and the ngspice bench that measures them.  :doc:`../../theory/vco_sizing`
explains each step.

.. automodule:: circuitgenome.sizer.vco

Sizer
-----

.. automodule:: circuitgenome.sizer.vco.sizer
   :members:

Spec and metrics
----------------

.. automodule:: circuitgenome.sizer.vco.models
   :members:
   :undoc-members:

.. automodule:: circuitgenome.sizer.vco.loader
   :members:

Frequency and power
-------------------

.. automodule:: circuitgenome.sizer.vco.ring
   :members:
   :undoc-members:

Differential ring
-----------------

.. automodule:: circuitgenome.sizer.vco.differential
   :members:
   :undoc-members:

Bench
-----

.. automodule:: circuitgenome.sizer.vco.verify
   :members:
