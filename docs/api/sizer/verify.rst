Verification API
================

ngspice verification of a *sized* design: re-simulate the circuit with the W/L
the sizer chose and measure what it actually delivers.

This is a peer of the sizers rather than a dependency of them — it consumes a
:class:`~circuitgenome.sizer.models.SizingResult` instead of helping to produce
one, and neither pipeline imports it.  Its entry points are re-exported from
:mod:`circuitgenome.sizer`, so callers write
``from circuitgenome.sizer import simulate_metrics``.

.. automodule:: circuitgenome.sizer.verify
   :members:
   :undoc-members:
   :show-inheritance:

Netlist
-------

.. automodule:: circuitgenome.sizer.verify.netlist
   :members:
   :private-members:
   :undoc-members:

Running ngspice
---------------

.. automodule:: circuitgenome.sizer.verify.ngspice
   :members:
   :private-members:
   :undoc-members:

Testbench rig
-------------

.. automodule:: circuitgenome.sizer.verify.rig
   :members:
   :private-members:
   :undoc-members:

Metric testbenches
------------------

.. automodule:: circuitgenome.sizer.verify.benches

AC: gain, GBW and phase margin
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. automodule:: circuitgenome.sizer.verify.benches.ac
   :members:
   :private-members:
   :undoc-members:

Quiescent power
~~~~~~~~~~~~~~~

.. automodule:: circuitgenome.sizer.verify.benches.power
   :members:
   :private-members:
   :undoc-members:

Slew rate
~~~~~~~~~

.. automodule:: circuitgenome.sizer.verify.benches.slew
   :members:
   :private-members:
   :undoc-members:

Output swing
~~~~~~~~~~~~

.. automodule:: circuitgenome.sizer.verify.benches.swing
   :members:
   :private-members:
   :undoc-members:

CMRR and PSRR
~~~~~~~~~~~~~

.. automodule:: circuitgenome.sizer.verify.benches.rejection
   :members:
   :private-members:
   :undoc-members:

Operating point & bias soundness
--------------------------------

.. automodule:: circuitgenome.sizer.verify.op
   :members:
   :private-members:
   :undoc-members:

Entry point
-----------

.. automodule:: circuitgenome.sizer.verify.simulate
   :members:
   :undoc-members:
