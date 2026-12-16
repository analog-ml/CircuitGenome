Charge Pump
===========

The charge pump sizer: two current sources sized from the gm/Id table, two
switches from the I–V table, the pump's currents read from the whole sized
circuit with its switches held, and the ngspice bench that measures it.
:doc:`../../theory/charge_pump_sizing` explains each step.

.. automodule:: circuitgenome.sizer.charge_pump

Sizer
-----

.. automodule:: circuitgenome.sizer.charge_pump.sizer
   :members:
   :undoc-members:

Spec and metrics
----------------

.. automodule:: circuitgenome.sizer.charge_pump.models
   :members:
   :undoc-members:

.. automodule:: circuitgenome.sizer.charge_pump.loader
   :members:

The held pump
-------------

.. automodule:: circuitgenome.sizer.charge_pump.held_pump
   :members:
   :undoc-members:

SPICE benches
-------------

.. automodule:: circuitgenome.sizer.charge_pump.verify
   :members:
   :undoc-members:
