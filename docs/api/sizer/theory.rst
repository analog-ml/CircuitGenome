Theory
======

The design derivations behind the two sizing paths — read these to understand
*why* the sizer computes what it does, not just the API surface.
:doc:`../../theory/sizing_flow` covers the analytical **square-law** path: the
square-law device equations, the CMRR → SR → GBW → gain → PM constraint order,
the CP-SAT integer linearisation, and a worked numerical example.
:doc:`../../theory/gmid_sizing_flow` covers the **gm/Id** path: the five-phase
procedural pipeline and the role vs functional-building-block tagging that fixes
each device's ``gm/Id``.  Three pages derive the closed-form phase margins step by step, starting
from one RC pole: :doc:`../../theory/single_stage_phase_margin`,
:doc:`../../theory/two_stage_phase_margin` (Miller) and
:doc:`../../theory/three_stage_phase_margin` (nested Miller).
:doc:`../../theory/compensation_design_rules` derives the RNMC second-stage
floor and the nulling resistor.  :doc:`../../theory/open_loop_model` explains
the numerical model that replaces those closed forms for the reported GBW and
phase margin — how any compensation scheme becomes one matrix equation and
how each number is read off it.  :doc:`../../theory/rnmc_stability` explains how a
reversed-nested-Miller loop is judged — poles, damping ζ and phase margin from
a small nodal model, :doc:`../../theory/rnmc_search` walks through the search
that keeps an RNMC amplifier stable, step by step and with its code, and
:doc:`../../theory/rnmc_buffered_oscillation` gives
the analog background for one case of it: why buffered RNMC op-amps
oscillated (issue #266) and how the sizer now avoids it.
:doc:`../../theory/retarget_loop` explains the loop that corrects a sizing
from its SPICE measurement, :doc:`../../theory/knob_search` the search
over the sizer's own design knobs for the misses that loop cannot fix, and
:doc:`../../theory/single_circuit_mode` the search over the same knobs for
one circuit's best design.  :doc:`../../theory/ldo_sizing` explains how an
LDO is sized: its pass device, its divider, its error amplifier (through the
op-amp sizer) and its loop, and :doc:`../../theory/comparator_sizing` how a
StrongARM comparator is sized from one tail current, and
:doc:`../../theory/vco_sizing` how a current-starved ring VCO is sized, and
:doc:`../../theory/filter_sizing` how an active filter's op-amp and network are
sized, and :doc:`../../theory/bandgap_sizing` how a bandgap reference's
resistors, current sources and op-amp are sized, and
:doc:`../../theory/charge_pump_sizing` how a charge pump's current sources
and switches are sized, and :doc:`../../theory/sample_hold_sizing` how a
sample-and-hold's follower, switch and hold capacitor are sized.  Which path runs for a given technology is decided in
:doc:`../../modules/sizer`, *Path selection*.

.. toctree::
   :maxdepth: 1

   ../../theory/sizing_flow
   ../../theory/gmid_sizing_flow
   ../../theory/single_stage_phase_margin
   ../../theory/two_stage_phase_margin
   ../../theory/three_stage_phase_margin
   ../../theory/compensation_design_rules
   ../../theory/open_loop_model
   ../../theory/rnmc_stability
   ../../theory/rnmc_search
   ../../theory/rnmc_buffered_oscillation
   ../../theory/retarget_loop
   ../../theory/knob_search
   ../../theory/single_circuit_mode
   ../../theory/ldo_sizing
   ../../theory/comparator_sizing
   ../../theory/vco_sizing
   ../../theory/filter_sizing
   ../../theory/bandgap_sizing
   ../../theory/charge_pump_sizing
   ../../theory/sample_hold_sizing
