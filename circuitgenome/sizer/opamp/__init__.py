"""The op-amp sizer: everything that knows it is sizing an op-amp.

The op-amp's spec and metric table (:mod:`.models`, :mod:`.loader`), the
dispatcher that picks a pipeline (:mod:`.sizer`), the retarget loop
(:mod:`.retarget`), the knob search (:mod:`.knob_search`) and the knobs it
turns (:mod:`.knob_space`), single-circuit mode (:mod:`.optimize`), the
op-amp physics both pipelines share (:mod:`.physics`), the two pipelines
(:mod:`.gmid`, :mod:`.square_law`) and
the SPICE benches that check a sized op-amp (:mod:`.verify`).  It stands on
the general toolbox one level up (:mod:`circuitgenome.sizer.devices`,
:mod:`circuitgenome.sizer.network`, :mod:`circuitgenome.sizer.spice`), which
never imports it.  Callers import from :mod:`circuitgenome.sizer`;
:doc:`/api/sizer/layout` shows the whole package.
"""
