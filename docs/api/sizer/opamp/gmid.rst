gm/Id Sizer
===========

The deterministic gm/Id pipeline, used for PTM nodes and foundry PDKs.  With
current fixed by KCL and a ``gm/Id`` target chosen per device, a SPICE-characterised
LUT turns ``IDS/W`` straight into ``W``, so geometry is computed in one forward
pass rather than searched.  :doc:`gmid/pipeline` is the orchestrator
(:func:`~circuitgenome.sizer.opamp.gmid.pipeline.size_gmid`) that runs the five phases:
**Analyze** (:doc:`gmid/structure`) builds the structural view; **Plan**
(:doc:`gmid/plan`) assigns bias currents and per-device ``gm`` requirements;
**Size** (:doc:`gmid/size`) places geometry from the LUT, then checks and repairs
the DC bias, sizes the resistor network and tunes the bias levels; and
**Evaluate** (:doc:`gmid/evaluate`) computes the analytical metrics.
:doc:`gmid/refine` re-makes the plan on the sized circuit, after which Size runs
again.  :doc:`gmid/intent` holds the role/``gm-Id`` tagging that drives all of
it.  The full walk-through is in :doc:`../../../theory/gmid_sizing_flow`.

.. toctree::
   :maxdepth: 2

   gmid/pipeline
   gmid/intent
   gmid/structure
   gmid/plan
   gmid/size
   gmid/refine
   gmid/evaluate
