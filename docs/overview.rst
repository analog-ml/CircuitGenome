Overview
========

CircuitGenome builds analog circuits out of interchangeable building blocks,
sizes them to a performance specification, and checks the result in ngspice.
It started with op-amps and now covers **eight circuit types**
(:ref:`overview-circuit-types`), all built from one shared pool of blocks.

It is structured around six modules, each addressing a different direction of
the analog circuit design problem:

- :ref:`Topology Synthesizer (SYN) <overview-synthesizer>` — constructs
  circuits of every type from modular building blocks and emits SPICE
  netlists.
- :ref:`Subcircuit Recognizer (SR) <overview-recognizer>` — identifies
  structural subcircuits (differential pairs, cascode mirrors, etc.) in a flat
  op-amp SPICE netlist.
- :ref:`Functional Block Recognizer (FBR) <overview-recognizer>` — identifies
  the functional role of each part of a flat op-amp SPICE netlist (input
  stage, load, bias generation, etc.).
- :ref:`Sizer (SZ) <overview-sizer>` — computes the device sizes (transistor
  W/L, resistors, capacitors) that meet a performance specification.  Each
  circuit type has its own sizer and its own spec.
- :ref:`Designer (DES) <overview-designer>` — chains synthesis, sizing, and
  verification end to end to return designs that meet a target spec, for
  every circuit type.
- :ref:`Visualizer (VIS) <overview-visualizer>` — an interactive Streamlit UI
  for browsing op-amp topologies and module variants as block diagrams.

Together they form a forward flow — synthesize → size, chained end to end by the
Designer — alongside the inverse Recognizer that recovers a netlist's structure,
with the Visualizer for interactive exploration.

.. _overview-circuit-types:

Circuit types
-------------

A **circuit type** is a family of circuits that do the same job.  Each type
has its own topology templates, performance spec, sizer and ngspice test
benches, and is picked on the command line with ``--type``.

.. list-table::
   :header-rows: 1
   :widths: 20 14 66

   * - Circuit type
     - ``--type``
     - What it does, and what it is built from
   * - Op-amp
     - ``opamp``
     - Amplifies the difference between its two inputs.  One, two or three
       gain stages, single-ended or fully differential, with or without an
       output buffer.
   * - Low-dropout regulator (LDO)
     - ``ldo``
     - Holds its output voltage steady while the supply and the load current
       change.  An op-amp, as the error amplifier, driving a pass device, with
       a feedback network returning a fraction of the output.
   * - Clocked comparator
     - ``comparator``
     - Decides, once per clock period, which of its two inputs is higher.  The
       op-amp's input pair on a clocked tail, with a latch and reset switches:
       a StrongARM latch or a double-tail comparator.
   * - Ring VCO
     - ``vco``
     - Oscillates at a frequency set by a control voltage.  A ring of delay
       stages, current-starved or differential.
   * - Active filter
     - ``filter``
     - Passes signals on one side of a cutoff frequency and attenuates the
       rest.  An op-amp with a Sallen-Key or multiple-feedback network of
       resistors and capacitors around it, low-pass or high-pass.
   * - Bandgap reference
     - ``bandgap``
     - Gives a voltage near 1.2 V that barely moves with temperature or with
       the supply.  An op-amp steering PMOS current sources over a core of
       PNP transistors.
   * - Charge pump
     - ``charge_pump``
     - Pushes a fixed current into its output, or pulls it out, on the UP and
       DOWN signals of a phase-locked loop.  A current source from each rail,
       each with a switch.
   * - Sample-and-hold
     - ``sample_hold``
     - Takes a snapshot of a voltage and holds it.  A sampling switch, a hold
       capacitor and an op-amp follower.

.. rubric:: What works for which type

The synthesizer and the designer handle every type.  The steps that start
from a netlist handle op-amps only, because the recognizer knows only the
op-amp's blocks; every other type is sized from the circuit the synthesizer
built, inside a design run.

.. list-table::
   :header-rows: 1
   :widths: 34 30 12 24

   * - Step
     - Command
     - Op-amp
     - The other seven types
   * - Build circuits
     - ``synthesize``
     - Yes
     - Yes
   * - Recognize a netlist's blocks
     - ``recognize``
     - Yes
     - Not yet
   * - Size one netlist
     - ``size``
     - Yes
     - Not yet (sized by ``design``)
   * - Design to a spec
     - ``design``
     - Yes
     - Yes
   * - Re-size a design that misses its spec in ngspice
     - ``design --retarget-rounds``, ``--knob-search-budget``
     - Yes
     - LDO only
   * - Search one circuit for its best design
     - ``optimize``
     - Yes
     - Not yet
   * - Browse block diagrams
     - ``visualize``
     - Yes
     - Not yet

Every type designs on GF180MCU, the default technology; LDOs, comparators and
ring VCOs also on SkyWater sky130 (see the :doc:`Sizer (SZ) module page
<modules/sizer>` for the technologies).

.. _overview-synthesizer:

Topology Synthesizer (SYN)
--------------------------

The synthesizer models a circuit as a composition of **module slots**.  Each
slot is filled by one **module variant** — a concrete circuit implementation
of a functional category.  A **topology template** says which slots a circuit
has and how they are wired; the synthesizer iterates over all valid
combinations of variants and wires each one together according to its
template.

Every circuit type is built this way.  The op-amp has the most slots, and the
other types reuse its blocks around a few of their own: a template that
contains an op-amp names an op-amp template and lists only the slots it adds
(:ref:`synthesizer-embeds`).

Op-amp building blocks
~~~~~~~~~~~~~~~~~~~~~~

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

Blocks the other types add
~~~~~~~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 18 36 46

   * - Circuit type
     - Reused from the op-amp
     - Its own blocks
   * - LDO (:ref:`details <synthesizer-ldo>`)
     - A whole one-stage or two-stage op-amp, as the error amplifier; a
       source-follower output stage in the buffered template, and a
       compensation network in the capacitor-less one
     - ``pass_device`` (PMOS), ``follower_pass_device`` (NMOS),
       ``feedback_network``
   * - Comparator (:ref:`details <synthesizer-comparator>`)
     - The input pair
     - ``clocked_tail``, ``latch``, ``reset``, ``output_buffer``; the
       double-tail comparator's ``latch_stage``
   * - Ring VCO (:ref:`details <synthesizer-vco>`)
     - Nothing: a ring has no op-amp block in it
     - ``delay_cell``, ``vctrl_bias``, ``output_inverter``; the differential
       ring's ``differential_delay_cell``, ``replica_bias``,
       ``differential_output_buffer``
   * - Active filter (:ref:`details <synthesizer-filter>`)
     - A whole one-stage, two-stage or buffered two-stage op-amp
     - One resistor-capacitor network per shape and response:
       ``sallen_key_network``, ``mfb_network``,
       ``sallen_key_highpass_network``, ``mfb_highpass_network``
   * - Bandgap reference (:ref:`details <synthesizer-bandgap>`)
     - A whole one-stage op-amp
     - ``current_sources``, ``pnp_core``
   * - Charge pump (:ref:`details <synthesizer-charge-pump>`)
     - The bias generation; in the drain-switched template, the
       tail-current mirrors as its current sources
     - ``switch``, ``switched_current_source``
   * - Sample-and-hold (:ref:`details <synthesizer-sample-hold>`)
     - A whole one-stage or two-stage op-amp, as the follower
     - ``sampling_switch``, ``hold_capacitor``

Topology templates
~~~~~~~~~~~~~~~~~~

.. rubric:: Op-amp templates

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

.. rubric:: Templates of the other types

.. list-table::
   :header-rows: 1
   :widths: 16 46 38

   * - Circuit type
     - Templates
     - How they differ
   * - LDO
     - ``ldo_one_stage_ea``, ``ldo_one_stage_ea_buffered``,
       ``ldo_one_stage_ea_capless``, ``ldo_one_stage_ea_nmos_pass``,
       ``ldo_two_stage_ea``, ``ldo_two_stage_ea_nmos_pass``
     - A one-stage or two-stage error amplifier; a PMOS or an NMOS pass
       device; a buffered pass gate; a capacitor-less output
   * - Comparator
     - ``strongarm_comparator``, ``strongarm_comparator_buffered``,
       ``double_tail_comparator``, ``double_tail_comparator_buffered``
     - A StrongARM latch or a double-tail comparator, with or without output
       inverters
   * - Ring VCO
     - ``ring_vco_3``, ``ring_vco_5``, ``ring_vco_diff_3``,
       ``ring_vco_diff_4``
     - A current-starved ring of three or five stages; a differential ring of
       three or four
   * - Active filter
     - ``sallen_key_lowpass_one_stage``, ``sallen_key_lowpass_two_stage``,
       ``sallen_key_lowpass_two_stage_buffered``,
       ``sallen_key_highpass_one_stage``, ``sallen_key_highpass_two_stage``,
       ``sallen_key_highpass_two_stage_buffered``,
       ``mfb_lowpass_one_stage``, ``mfb_lowpass_two_stage``,
       ``mfb_lowpass_two_stage_buffered``, ``mfb_highpass_one_stage``,
       ``mfb_highpass_two_stage``, ``mfb_highpass_two_stage_buffered``
     - Sallen-Key or multiple-feedback (``mfb``); low-pass or high-pass;
       around a one-stage, two-stage or buffered two-stage op-amp
   * - Bandgap reference
     - ``bandgap_one_stage_ea``
     - One template, around a one-stage op-amp
   * - Charge pump
     - ``charge_pump_drain_switched``, ``charge_pump_source_switched``
     - Each switch between its current source and the output, or between its
       rail and its current source
   * - Sample-and-hold
     - ``sample_hold_one_stage_buffer``, ``sample_hold_two_stage_buffer``
     - A one-stage or a two-stage op-amp as the follower

``circuitgenome synthesize --type <type> --list-topologies`` prints a type's
template names.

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

.. rubric:: Op-amp circuits generated per template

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

Generate circuits from the command line with ``circuitgenome synthesize``
(op-amps by default; ``--type`` picks another circuit type) or from Python.
See :doc:`usage/cli` and :doc:`usage/python_api` for worked examples, and the
:doc:`Topology Synthesizer module page <modules/synthesizer>` for the full
component catalogue, the enumeration and compatibility analysis, the
demand-driven bias construction, the modular interface contract, the SPICE
output formats, and a section on each circuit type.


.. _overview-recognizer:

Subcircuit & Functional Block Recognizer (SR / FBR)
---------------------------------------------------

The recognizer is the structural inverse of the synthesizer: given a flat SPICE
netlist, it recovers the modular building blocks that produced it.  It knows
the op-amp's blocks only.  The other circuit types have no recognizer yet, so
they are sized from the circuit the synthesizer built rather than from a
netlist.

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

Together, SR and FBR support round-trip recognition of every op-amp topology
template the synthesizer produces.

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

The sizer turns a circuit and a performance specification into device sizes:
W/L for every transistor, and the values of the resistors and capacitors the
circuit needs.  Each circuit type has its own sizer and its own spec.

- **Op-amps.**  The op-amp sizer takes the FBR result (slot assignments) plus
  a spec.  It has two sizing paths — an **analytical** square-law CP-SAT
  solver and a **gm/Id** lookup pipeline, selected by technology — and
  supports every op-amp topology template the synthesizer produces.
- **The other types.**  Each has a sizer that works on the circuit the
  synthesizer built, and runs inside a design run.  A type that contains an
  op-amp (LDO, active filter, bandgap reference, sample-and-hold) sizes that
  op-amp with the op-amp sizer, and its own parts around it.

Supported performance specs
~~~~~~~~~~~~~~~~~~~~~~~~~~~

A spec is a set of bounds the sized circuit must satisfy, each a minimum or a
maximum.  These are the quantities each type's spec can bound, all measured
in ngspice by a design run:

.. list-table::
   :header-rows: 1
   :widths: 16 22 44 18

   * - Circuit type
     - Spec class
     - What a spec can bound
     - How it is sized
   * - Op-amp
     - :class:`~circuitgenome.sizer.opamp.models.SizingSpec`
     - Open-loop gain, gain–bandwidth product (GBW), phase margin, slew rate,
       CMRR, PSRR, quiescent power, output swing
     - :doc:`theory/sizing_flow`, :doc:`theory/gmid_sizing_flow`
   * - LDO
     - :class:`~circuitgenome.sizer.ldo.models.LdoSpec`
     - Dropout, loop gain, phase margin, line and load regulation, quiescent
       current, PSRR, load-transient droop, output error
     - :doc:`theory/ldo_sizing`
   * - Comparator
     - :class:`~circuitgenome.sizer.comparator.models.ComparatorSpec`
     - Decision delay, energy per decision, reset time, offset, noise, input
       common-mode range, kickback charge
     - :doc:`theory/comparator_sizing`
   * - Ring VCO
     - :class:`~circuitgenome.sizer.vco.models.VcoSpec`
     - Frequency at each end of the control voltage, power, tuning gain and
       linearity, supply sensitivity, period jitter, phase noise
     - :doc:`theory/vco_sizing`
   * - Active filter
     - :class:`~circuitgenome.sizer.filter.models.FilterSpec`
     - Cutoff error, passband gain error, peaking, stopband attenuation, power
     - :doc:`theory/filter_sizing`
   * - Bandgap reference
     - :class:`~circuitgenome.sizer.bandgap.models.BandgapSpec`
     - Output error, temperature drift, line regulation, PSRR, supply
       current, phase margin
     - :doc:`theory/bandgap_sizing`
   * - Charge pump
     - :class:`~circuitgenome.sizer.charge_pump.models.ChargePumpSpec`
     - Current error, up/down mismatch, pulse charge error, net charge, power
     - :doc:`theory/charge_pump_sizing`
   * - Sample-and-hold
     - :class:`~circuitgenome.sizer.sample_hold.models.SampleHoldSpec`
     - Acquisition time, pedestal, tracking error, power
     - :doc:`theory/sample_hold_sizing`

Alongside these targets a spec also gives the operating point — for an
op-amp, the supply rails, tail bias current, and load capacitance.  See the
:doc:`Sizer (SZ) module page <modules/sizer>` for the op-amp's complete input
specification, and each spec class for the other types' fields.

How to use it
~~~~~~~~~~~~~

Size an op-amp netlist from the command line with ``circuitgenome size`` or
from Python.  See :doc:`usage/cli` and :doc:`usage/python_api` for worked
examples, and the :doc:`Sizer (SZ) module page <modules/sizer>` for the sizing
algorithm, technology configurations, and SPICE verification.  The other
circuit types are sized by ``circuitgenome design``, below.

.. _overview-designer:

Designer (DES)
--------------

The Designer is the spec-driven top layer: it chains the lower modules end to
end.  Given a target performance specification, it enumerates every valid
circuit for the chosen template(s), sizes each one, keeps only those whose
SPICE-measured metrics meet the spec, and exports the survivors as sized
netlists — turning a one-line specification into a set of ready-to-simulate
designs.  A run designs one circuit type: op-amps by default, or any of the
other seven.

What it does
~~~~~~~~~~~~

- **End-to-end search** — runs the full synthesize → size → SPICE-verify →
  export flow for every candidate, so you start from a spec rather than a
  hand-written netlist.
- **Every circuit type** — the type comes from the templates you name
  (``--topology ldo_one_stage_ea``) or from ``--all --type ldo``, and brings
  its own spec, sizer and ngspice benches.
- **Spec-driven acceptance** — keeps only the designs whose SPICE-measured
  metrics satisfy the target, and records why each rejected candidate failed.
- **Must-work checks** — some types must first do their job at all, whatever
  their numbers: a comparator must decide the right way, a VCO must oscillate
  rail to rail, a bandgap reference must start up, and a sample-and-hold must
  settle before its switch opens.
- **Multi-template** — searches across one or several topology templates in a
  single run, in parallel.
- **Ranked results** — returns per-template statistics and the best design
  points, with the sized netlists written out for further simulation.
- **A second try for a miss** — for op-amps and LDOs, ``--retarget-rounds``
  sizes a circuit again at corrected targets after ngspice measures a miss,
  and ``--knob-search-budget`` searches the sizer's design knobs for a miss
  that remains.
- **One circuit's best design** — for an op-amp you have picked,
  ``circuitgenome optimize`` searches the sizer's design knobs for the design
  that is best by one criterion while still meeting the spec.

How to use it
~~~~~~~~~~~~~

Run the full flow from the command line with ``circuitgenome design``.  See the
:doc:`Designer module page <modules/designer>` for the Python API, the report
structure, and how each circuit type is evaluated.

.. _overview-visualizer:

Visualizer (VIS)
----------------

The Visualizer is an interactive Streamlit web UI for exploring the op-amp
topology space by hand.  It renders any op-amp topology and module-variant
combination as a block diagram — and, for valid combinations, the assembled
SPICE netlist — so you can see how the modular building blocks fit together
without writing any code.  It does not show the other circuit types yet.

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
