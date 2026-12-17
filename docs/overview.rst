Overview
========

CircuitGenome is structured around six modules, each addressing a different
direction of the analog circuit design problem:

- :ref:`Topology Synthesizer (SYN) <overview-synthesizer>` — constructs op-amp
  circuits from modular building blocks and emits SPICE netlists.
- :ref:`Subcircuit Recognizer (SR) <overview-recognizer>` — identifies
  structural subcircuits (differential pairs, cascode mirrors, etc.) in a flat
  SPICE netlist.
- :ref:`Functional Block Recognizer (FBR) <overview-recognizer>` — identifies
  the functional role of each part of a flat SPICE netlist (input stage, load,
  bias generation, etc.).
- :ref:`Sizer (SZ) <overview-sizer>` — computes transistor W/L values that
  satisfy DC performance specifications (gain, GBW, phase margin, slew rate,
  CMRR), via either an analytical CP-SAT solver or a gm/Id lookup pipeline.
- :ref:`Designer (DES) <overview-designer>` — chains synthesis, sizing, and
  verification end to end to return designs that meet a target spec.
- :ref:`Visualizer (VIS) <overview-visualizer>` — an interactive Streamlit UI
  for browsing topologies and module variants as block diagrams.

Together they form a forward flow — synthesize → size, chained end to end by the
Designer — alongside the inverse Recognizer that recovers a netlist's structure,
with the Visualizer for interactive exploration.

.. _overview-synthesizer:

Topology Synthesizer (SYN)
--------------------------

The synthesizer models an op-amp as a composition of **module slots**.  Each
slot is filled by one **module variant** — a concrete circuit implementation
of a functional category.  The synthesizer iterates over all valid
combinations and wires them together according to a **topology template**.
It also builds low-dropout regulators (LDOs) the same way: an op-amp's
one-stage blocks as the error amplifier, plus a ``pass_device`` and a
``feedback_network`` (:ref:`synthesizer-ldo`), and clocked StrongARM and
double-tail comparators: the op-amp's input pair with a clocked tail, a latch
and reset switches (:ref:`synthesizer-comparator`), ring VCOs, current-starved
and differential (:ref:`synthesizer-vco`), active filters: an op-amp with a
Sallen-Key or multiple-feedback network around it (:ref:`synthesizer-filter`),
bandgap references: an op-amp steering PMOS current sources over a PNP
core (:ref:`synthesizer-bandgap`), charge pumps: a current source from
each rail, each with a switch (:ref:`synthesizer-charge-pump`), and
sample-and-holds: a sampling switch, a hold capacitor and an op-amp follower
(:ref:`synthesizer-sample-hold`).

Main components
~~~~~~~~~~~~~~~

An op-amp is assembled from these functional categories:

- **Input pair** — the differential input stage (PMOS/NMOS, optional source
  degeneration).
- **Load** — the first-stage load (resistor, active current-mirror,
  current-source, folded / telescopic cascode).
- **Tail current** — the input pair's bias current source (current mirror,
  cascode current mirror, resistor).
- **Bias generation** — constructed per combination from what the other slots
  consume on each bias rail (not enumerated).
- **CMFB** — common-mode feedback, present only for fully-differential loads;
  its output is a diode that current-mirrors into the load (low-gain CMFB).
- **Compensation** — Miller capacitor, Miller cap with nulling resistor, or
  indirect compensation.
- **Amplification stage** — the second / third gain stages (common-source,
  cascoded common-source or non-inverting current-mirror).
- **Output stage** — a source-follower buffer, used in the ``*_buffered_*``
  templates.

.. rubric:: Input pair

.. figure:: /images/module_input_pair.svg
   :alt: Input pair variants
   :width: 100%

.. rubric:: Load

.. figure:: /images/module_load.svg
   :alt: Load variants
   :width: 100%

.. rubric:: Tail current

.. figure:: /images/module_tail_current.svg
   :alt: Tail current variants
   :width: 100%

.. rubric:: CMFB

.. figure:: /images/module_cmfb.svg
   :alt: CMFB variants
   :width: 100%

   The amplifier cores.  Since issue #208 each amp's output device is
   diode-connected (PMOS) or feeds an added NMOS diode, and mirrors into the
   load; the drawing still shows the earlier high-gain mirror output.

Topology templates
~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 40 10 20 30

   * - Template name
     - Stages
     - Output type
     - Compensation
   * - ``one_stage_opamp``
     - 1
     - Single-ended
     - —
   * - ``two_stage_opamp_single_ended``
     - 2
     - Single-ended
     - —
   * - ``two_stage_opamp_fully_differential``
     - 2
     - Fully differential
     - —
   * - ``two_stage_opamp_buffered_single_ended``
     - 2
     - Single-ended
     - —
   * - ``two_stage_opamp_buffered_fully_differential``
     - 2
     - Fully differential
     - —
   * - ``three_stage_opamp_nmc_single_ended``
     - 3
     - Single-ended
     - Nested Miller (NMC)
   * - ``three_stage_opamp_rnmc_single_ended``
     - 3
     - Single-ended
     - Reversed Nested Miller (RNMC)
   * - ``three_stage_opamp_nmc_fully_differential``
     - 3
     - Fully differential
     - Nested Miller (NMC)
   * - ``three_stage_opamp_rnmc_fully_differential``
     - 3
     - Fully differential
     - Reversed Nested Miller (RNMC)
   * - ``three_stage_opamp_nmc_buffered_single_ended``
     - 3
     - Single-ended
     - Nested Miller (NMC)
   * - ``three_stage_opamp_rnmc_buffered_single_ended``
     - 3
     - Single-ended
     - Reversed Nested Miller (RNMC)
   * - ``three_stage_opamp_nmc_buffered_fully_differential``
     - 3
     - Fully differential
     - Nested Miller (NMC)
   * - ``three_stage_opamp_rnmc_buffered_fully_differential``
     - 3
     - Fully differential
     - Reversed Nested Miller (RNMC)

.. note::

   A ``*_buffered_*`` template is identical to its non-buffered counterpart but
   adds a **source-follower output stage** after the final gain stage.  The
   follower acts as a unity-gain buffer that drives heavier loads without
   loading the gain path; it does not change the number of gain stages or the
   compensation scheme.  See the :doc:`Topology Synthesizer module page
   <modules/synthesizer>` for the full output-stage catalogue.

.. _overview-circuit-counts:

.. rubric:: Circuits generated per circuit type

Counting every valid combination of every template, the synthesizer builds
more than 100,000 structurally distinct circuits.  Nearly all of them are
op-amps, since an op-amp has the most slots to vary; the other types reuse
the op-amp's blocks around a few parts of their own.  These are the circuits
the synthesizer can *build*.  How many of them meet a given spec is a
separate question, answered by a design run (:doc:`prediction_error`).

.. include:: circuit_counts.rst

Each type's count per template is on the :doc:`Topology Synthesizer module
page <modules/synthesizer>`; the op-amp's follows.

.. rubric:: Circuits generated per template

A **topology template** fixes the *skeleton* of an op-amp — which module slots
it has and how they are wired — but not which variant fills each slot.
Enumerating a template fills every slot with each compatible module variant and
counts the combinations that form a valid circuit, so a single template expands
into the many concrete op-amps counted below.  For how each count arises — the
compatibility filtering that prunes non-functional combinations and the
per-template derivation — see the :doc:`Topology Synthesizer module page
<modules/synthesizer>`.

.. include:: topology_counts.rst

How to use it
~~~~~~~~~~~~~

Generate circuits from the command line with ``circuitgenome synthesize`` or
from Python.  See :doc:`usage/cli` and :doc:`usage/python_api` for worked
examples, and the
:doc:`Topology Synthesizer module page <modules/synthesizer>` for the full
component catalogue, the enumeration and compatibility analysis, the
demand-driven bias construction, the modular interface contract, and the SPICE
output formats.


.. _overview-recognizer:

Subcircuit & Functional Block Recognizer (SR / FBR)
---------------------------------------------------

The recognizer is the structural inverse of the synthesizer: given a flat SPICE
netlist, it recovers the modular building blocks that produced it.

What it does
~~~~~~~~~~~~

It is organized as a 3-layer pipeline:

1. **Netlist parsing (Layer 0)** — reads the flat SPICE text back into a
   structured netlist of devices, external ports, and internal nets.
2. **Subcircuit Recognizer (SR, Layer 1)** — matches a library of structural
   patterns (differential pairs, current mirrors, cascode loads, bias legs)
   against the parsed devices and reports every matching candidate, leaving the
   disambiguation to the next layer.
3. **Functional Block Recognizer (FBR, Layer 2)** — assigns each recognized
   structure to its functional role, either against a known topology template
   (recovering the exact set of module variants) or topology-free (grouping the
   structures by functional block for a netlist of unknown origin).

Together, SR and FBR support round-trip recognition of every topology template
the synthesizer produces.

How to use it
~~~~~~~~~~~~~

Recognize a netlist from the command line with ``circuitgenome recognize`` or
from Python.  See :doc:`usage/cli` and :doc:`usage/python_api` for worked
examples, and the
:doc:`Subcircuit Recognizer (SR) <modules/subcircuit_recognizer>` and
:doc:`Functional Block Recognizer (FBR) <modules/functional_block_recognizer>`
module pages for the netlist parser, pattern library, hooks, and the
topology-free disambiguation algorithm.

.. _overview-sizer:

Sizer (SZ)
----------

The sizer takes the FBR result (slot assignments) plus a performance
specification and returns W/L values for every transistor in the circuit.  It
has two sizing paths — an **analytical** square-law CP-SAT solver and a **gm/Id**
lookup pipeline, selected by technology — and supports every op-amp topology
template the synthesizer produces.

Supported performance specs
~~~~~~~~~~~~~~~~~~~~~~~~~~~

The sizer solves against these DC performance targets, each a bound the sized
circuit must satisfy:

- Open-loop DC gain (minimum)
- Gain–bandwidth product, GBW (minimum)
- Phase margin (minimum)
- Slew rate (minimum)
- CMRR (minimum)
- Quiescent power (maximum)
- Output swing (minimum / maximum)

Alongside these targets you also give the sizer an operating point — supply
rails, tail bias current, and load capacitance.  See the
:doc:`Sizer (SZ) module page <modules/sizer>` for the complete input
specification.

How to use it
~~~~~~~~~~~~~

Size a circuit from the command line with ``circuitgenome size`` or from
Python.  See :doc:`usage/cli` and :doc:`usage/python_api` for worked examples,
and the :doc:`Sizer (SZ) module page <modules/sizer>` for the sizing algorithm,
technology configurations, and SPICE verification.

.. _overview-designer:

Designer (DES)
--------------

The Designer is the spec-driven top layer: it chains the three lower modules
end to end.  Given a target performance specification, it enumerates every valid
circuit for the chosen template(s), sizes each one, keeps only those whose
SPICE-measured metrics meet the spec, and exports the survivors as sized
netlists — turning a one-line specification into a set of ready-to-simulate
op-amp designs.

What it does
~~~~~~~~~~~~

- **End-to-end search** — runs the full synthesize → size → SPICE-verify →
  export flow for every candidate, so you start from a spec rather than a
  hand-written netlist.
- **Spec-driven acceptance** — keeps only the designs whose SPICE-measured
  metrics satisfy the target, and records why each rejected candidate failed.
- **Multi-template** — searches across one or several topology templates in a
  single run, in parallel.
- **Ranked results** — returns per-template statistics and the best design
  points, with the sized netlists written out for further simulation.
- **One circuit's best design** — for a circuit you have picked,
  ``circuitgenome optimize`` searches the sizer's design knobs for the design
  that is best by one criterion while still meeting the spec.

How to use it
~~~~~~~~~~~~~

Run the full flow from the command line with ``circuitgenome design``.  See the
:doc:`Designer module page <modules/designer>` for the Python API and the
report structure.

.. _overview-visualizer:

Visualizer (VIS)
----------------

The Visualizer is an interactive Streamlit web UI for exploring the topology
space by hand.  It renders any topology and module-variant combination as a
block diagram — and, for valid combinations, the assembled SPICE netlist — so
you can see how the modular building blocks fit together without writing any
code.

Two tabs
~~~~~~~~

- **Topology Explorer** — pick a topology and swap each slot's module variant;
  the block diagram and netlist update live.  Invalid combinations show why the
  synthesizer rejected them.
- **Module Browser** — lists every module variant by category, with its ports
  and device count.

.. figure:: /images/topology_visualizer.png
   :alt: Topology Explorer screenshot
   :width: 100%

   The Topology Explorer tab: pick a topology and module variants in the
   sidebar, and the block diagram updates live.

How to use it
~~~~~~~~~~~~~

Launch the Visualizer from the command line — see :doc:`usage/cli` for how to
run it and the ``viz`` extra it needs.
