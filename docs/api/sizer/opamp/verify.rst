Verification API
================

ngspice verification of a *sized* design: re-simulate the circuit with the W/L
the sizer chose and measure what it actually delivers.

This is a peer of the sizers rather than a dependency of them — it consumes a
:class:`~circuitgenome.sizer.models.SizingResult` instead of helping to produce
one, and neither pipeline imports it.  Its entry points are re-exported from
:mod:`circuitgenome.sizer`, so callers write
``from circuitgenome.sizer import simulate_metrics``.  The sized netlist and
the ngspice runner it builds on know no circuit type; they are in
:doc:`../spice`.

.. automodule:: circuitgenome.sizer.opamp.verify
   :members:
   :undoc-members:
   :show-inheritance:

Testbench rig
-------------

.. automodule:: circuitgenome.sizer.opamp.verify.rig
   :members:
   :private-members:
   :undoc-members:

Metric testbenches
------------------

.. automodule:: circuitgenome.sizer.opamp.verify.benches

AC: gain, GBW and phase margin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: circuitgenome.sizer.opamp.verify.benches.ac
   :members:
   :private-members:
   :undoc-members:

Quiescent power
~~~~~~~~~~~~~~~

.. automodule:: circuitgenome.sizer.opamp.verify.benches.power
   :members:
   :private-members:
   :undoc-members:

Slew rate
~~~~~~~~~

.. automodule:: circuitgenome.sizer.opamp.verify.benches.slew
   :members:
   :private-members:
   :undoc-members:

Output swing
~~~~~~~~~~~~

.. automodule:: circuitgenome.sizer.opamp.verify.benches.swing
   :members:
   :private-members:
   :undoc-members:

CMRR and PSRR
~~~~~~~~~~~~~

.. automodule:: circuitgenome.sizer.opamp.verify.benches.rejection
   :members:
   :private-members:
   :undoc-members:

Operating point & bias soundness
--------------------------------

.. automodule:: circuitgenome.sizer.opamp.verify.op
   :members:
   :private-members:
   :undoc-members:

Entry point
-----------

.. automodule:: circuitgenome.sizer.opamp.verify.simulate
   :members:
   :undoc-members:
