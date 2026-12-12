Comparator
==========

The comparator sizer: a StrongARM latch or a double-tail comparator sized
from one tail current, and its predicted delay, energy, reset time, offset, input common-mode range,
kickback charge and noise, and the ngspice bench that measures them.  :doc:`../../theory/comparator_sizing`
explains each step.

.. automodule:: circuitgenome.sizer.comparator

Sizer
-----

.. automodule:: circuitgenome.sizer.comparator.sizer
   :members:

Spec and metrics
----------------

.. automodule:: circuitgenome.sizer.comparator.models
   :members:
   :undoc-members:

.. automodule:: circuitgenome.sizer.comparator.loader
   :members:

The decision: delay and offset
------------------------------

.. automodule:: circuitgenome.sizer.comparator.decision
   :members:

Energy, reset time and noise
----------------------------

.. automodule:: circuitgenome.sizer.comparator.timing
   :members:
   :undoc-members:

The double-tail comparator's models
-----------------------------------

.. automodule:: circuitgenome.sizer.comparator.double_tail
   :members:
   :undoc-members:

Bench
-----

.. automodule:: circuitgenome.sizer.comparator.verify
   :members:
