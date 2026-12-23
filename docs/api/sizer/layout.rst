Package Layout
==============

*Where does each part of the sizer live, and in what order does it run?*

The sizer does one job in a fixed order: read the circuit, plan what every
transistor must deliver, choose each width and length, predict the
performance, and check it in SPICE.  When asked, it then corrects the sizing
from what SPICE measured, searches the sizer's own design knobs for a sizing
SPICE accepts, or searches them for one circuit's best design.  The package
has two halves.  A general toolbox at
the top of :mod:`circuitgenome.sizer` knows no circuit type: what one
transistor does, how a sized network of devices is read, and how SPICE text
is written and run.  Everything that knows it is sizing an op-amp is in
``opamp/``, and its folders are named after the steps above, so the directory
listing is already most of the map.  This page is the rest of it: the tree,
the order the pieces run in, one sizing followed from start to end, and the
rule for which folder may import which.

It describes where code *is*.  Why the sizer computes what it does is on the
:doc:`theory pages <theory>`.

----

The tree
--------

Read it top to bottom.  The first block is the front door and the general
toolbox: ``devices/``, ``network/`` and ``spice/`` hold for any circuit type
and never import the op-amp.  ``ldo/`` sizes an LDO, whose error
amplifier it hands to the op-amp sizer, ``comparator/`` a StrongARM or double-tail
comparator, ``vco/`` a ring VCO, current-starved or differential, and ``filter/`` an
active filter, whose op-amp it hands to the op-amp sizer too, as does
``bandgap/`` for a bandgap reference.  ``charge_pump/`` sizes a charge pump,
which has no op-amp inside, and ``sample_hold/`` a sample-and-hold, whose
follower it hands to the op-amp sizer.
``opamp/`` opens with what a caller of the
op-amp sizer touches; ``retarget.py``, ``knob_search.py`` and
``optimize.py`` in it run the sizer and the SPICE check in turn, and
``knob_space.py`` defines the knobs the two searches turn.
``opamp/physics/`` is the op-amp knowledge both sizing
pipelines share, ``gmid/`` and ``square_law/`` are the two pipelines, and
``verify/`` checks a finished design in ngspice.

.. code-block:: text

   circuitgenome/sizer/
   ├── __init__.py                  front door: every name the CLI and the designer import
   ├── models.py                    TechParams, TransistorSizing, SizingResult, MetricDef, margins, spec numbers
   ├── loader.py                    load_tech
   ├── config/                      technology files: tech_*.yaml, gm/Id, I–V and PNP tables, model cards
   ├── pdk/                         vendored foundry libraries (gf180, sky130)
   │
   ├── devices/                     TOOLBOX: what one transistor does
   │   ├── device_model.py          the DeviceModel interface, and what both backends share
   │   ├── square_law_model.py      the square-law formulas and SquareLawModel
   │   ├── gmid_model.py            GmIdModel: the same interface from a measured table
   │   ├── gmid_lut.py              GmIdLut: reads the gm/Id table
   │   ├── iv_table.py              IvTable: drain current over Vgs × Vds, for switches
   │   ├── bjt_table.py             BjtTable: the unit PNP's voltage over current × temperature
   │   └── thermal_noise.py         a channel's thermal noise: kT, γ and its spectral density
   ├── network/                     TOOLBOX: a sized network of devices
   │   ├── rails.py                 which nets are rails, and the level each sits at
   │   ├── stacks.py                the devices stacked between a net and a rail, and their bound
   │   ├── nodal.py                 a circuit as node equations, and its poles
   │   ├── frequency_response.py    a loop's gain sweep, 0 dB crossings and phase margins
   │   ├── node_levels.py           the DC level of each net
   │   ├── small_signal.py          a sized circuit's whole transistors in the node equations
   │   ├── rout.py                  cascode-aware output resistance
   │   └── transient.py             a sized circuit's nodes followed in time, from the I–V table
   ├── spice/                       TOOLBOX: SPICE text and the simulator
   │   ├── netlist.py               model cards, the DUT subcircuit, the sizes written in
   │   ├── rig.py                   the supply and bias sources every testbench starts from
   │   ├── ngspice.py               running ngspice under a CPU limit
   │   ├── waveform.py              clock and step sources, crossings and window averages
   │   ├── noise.py                 device noise in a transient: sampled noise current sources
   │   └── temperature.py           one temperature in a deck, or a sweep over it
   │
   ├── ldo/                         LDO: an error amplifier, a pass device and a divider
   │   ├── sizer.py                 size_ldo: the pass device, the error amplifier, the readings
   │   ├── models.py                LdoSpec and the LDO's metric table
   │   ├── loader.py                load_ldo_spec
   │   ├── pass_device.py           the pass device, saturated at dropout, and the divider
   │   ├── error_amp.py             the error amplifier's op-amp spec, sizing and output window
   │   ├── reach.py                 how high a resistor-loaded error amplifier lifts its output
   │   ├── buffer.py                the follower between the error amplifier and the pass gate
   │   ├── compensation.py          a two-stage error amplifier's compensation, sized for the loop
   │   ├── loop.py                  the whole loop's nodal equations: DC readings and phase margin
   │   ├── load_step.py             the predicted droop when the load steps from light to heavy
   │   ├── verify.py                simulate_ldo: one ngspice testbench per metric
   │   ├── retarget.py              retarget_ldo: the retarget loop with the LDO's sizer and benches
   │   └── knob_search.py           knob_search_ldo: the LDO's knobs, and the knob search over them
   │
   ├── comparator/                  COMPARATOR: a clocked comparator sized from one tail current
   │   ├── sizer.py                 size_comparator: the sizing rules and the search on I_peak
   │   ├── decision.py              one decision followed step by step: the delay and the offset
   │   ├── models.py                ComparatorSpec and the comparator's metric table
   │   ├── loader.py                load_comparator_spec
   │   ├── timing.py                the energy, reset-time and noise models
   │   ├── double_tail.py           the same three models for a double-tail comparator
   │   └── verify.py                simulate_comparator: a clocked transient, the offset's draws, the common-mode search
   │
   ├── vco/                         VCO: a ring oscillator sized from the current vctrl sets
   │   ├── sizer.py                 size_vco: the sizing rules and the starving-length search
   │   ├── models.py                VcoSpec and the VCO's metric table
   │   ├── loader.py                load_vco_spec
   │   ├── ring.py                  the closed-form frequency and power, the tuning curve's metrics, the jitter
   │   ├── oscillation.py           the sized ring followed step by step: its frequency, power and swing
   │   ├── differential.py          the same models for a differential ring of symmetric-load stages
   │   └── verify.py                simulate_vco: kicked transients at the ends of vctrl, along it, and at other supplies
   │
   ├── filter/                      FILTER: an op-amp and a resistor-capacitor network
   │   ├── sizer.py                 size_filter: the op-amp's spec, the resistance and bias searches
   │   ├── models.py                FilterSpec and the filter's metric table
   │   ├── loader.py                load_filter_spec
   │   ├── network.py               the network's values, and the ideal response they make
   │   ├── response.py              the sweep, the metrics read off it, and the predicted response
   │   └── verify.py                simulate_filter: one AC sweep and one operating point
   │
   ├── bandgap/                     BANDGAP: an op-amp, PMOS current sources and a PNP core
   │   ├── sizer.py                 size_bandgap: the core's resistors, the sources, the op-amp's spec
   │   ├── models.py                BandgapSpec and the bandgap's metric table
   │   ├── loader.py                load_bandgap_spec
   │   ├── core.py                  the PNP core at DC: its current, its resistors, the output over temperature
   │   ├── loop.py                  the whole loop's nodal equations: phase margin and line regulation
   │   ├── startup.py               simulate_startup: the supply ramped from 0 V, and whether the output arrives
   │   └── verify.py                simulate_bandgap: start-up, then supply and temperature sweeps and the loop
   │
   ├── charge_pump/                 CHARGE PUMP: a current source from each rail, each with a switch
   │   ├── sizer.py                 size_charge_pump: the sources, the switches, the trim
   │   ├── models.py                ChargePumpSpec and the charge pump's metric table
   │   ├── loader.py                load_charge_pump_spec
   │   ├── held_pump.py             the sized pump with its switches held: its currents over the output range
   │   └── verify.py                simulate_charge_pump: held sweeps, and three pulses in time
   │
   ├── sample_hold/                 SAMPLE-AND-HOLD: a sampling switch, a hold capacitor and a follower
   │   ├── sizer.py                 size_sample_hold: the follower's spec, the switch, the capacitor, the pedestal
   │   ├── models.py                SampleHoldSpec and the sample-and-hold's metric table
   │   ├── loader.py                load_sample_hold_spec
   │   ├── tracking.py              the sized circuit with its switch closed: tracking error, acquisition, power
   │   └── verify.py                simulate_sample_hold: five track-and-hold cycles in time
   │
   └── opamp/                       OP-AMP: everything that knows it sizes an op-amp
       ├── sizer.py                 size_circuit: picks the pipeline for a technology
       ├── retarget.py              retarget_and_resize: re-size from a SPICE measurement
       ├── knob_space.py            the knob search's knobs, their ranges, and the decode
       ├── knob_search.py           knob_search: search the knobs for a sizing SPICE accepts
       ├── optimize.py              optimize_knobs: one circuit's best design, by CMA-ES
       ├── embedded.py              the op-amp inside another circuit: rebuilt, recognised, sized
       ├── models.py                SizingSpec and the metric table
       ├── loader.py                load_spec
       ├── bench_limits.py          two limits of the AC bench that predictions also need
       │
       ├── physics/                 SHARED: op-amp circuit knowledge; never picks a width
       │   ├── __init__.py          re-exports the steps of the pipeline, in order
       │   ├── loop/                TOOLBOX: how the feedback loop responds
       │   │   ├── open_loop_response.py  GBW, phase margin and damping, solved numerically
       │   │   ├── compensation.py  one row of rules per compensation scheme
       │   │   └── rnmc.py          the search that keeps an RNMC amplifier stable
       │   ├── structure/           PHASE 1: what the circuit is (no numbers)
       │   │   ├── conventions.py   slot names and bias nets, and the questions they answer
       │   │   ├── circuit_view.py  CircuitView: the per-slot device lists
       │   │   └── recognition.py   questions the wiring answers: mirror, signal path, load kind
       │   ├── plan/                PHASE 2: before W/L exists, spec -> targets
       │   │   ├── currents.py      CurrentPlan: every transistor's current, and the load resistors
       │   │   ├── matching.py      matched devices and current-mirror ratios
       │   │   ├── passives.py      load resistors and compensation caps
       │   │   └── requirements.py  Requirements: a gm target and a Vdsat limit per device
       │   ├── extract/             PHASE 3: after W/L exists, circuit -> small-signal model
       │   │   ├── stage_chain.py   StageChain, and build_stage_chain that fills it
       │   │   ├── first_stage.py   how the network walks read the first stage
       │   │   ├── rejection.py     CMRR and PSRR: a DC solve, or two conductances
       │   │   ├── cmfb_coupling.py the common-mode feedback loop's gain and pole
       │   │   ├── swing.py         output swing, and the two swing checks
       │   │   └── supply.py        the current drawn from the supply
       │   ├── evaluate/            PHASE 4: small-signal model -> numbers
       │   │   ├── metrics.py       evaluate_sizing: predicted metrics and spec margins
       │   │   └── closed_forms.py  textbook gain, GBW, phase margin, slew, CMRR, PSRR
       │   └── refine/              PHASE 5: targets re-planned on the sized circuit
       │       ├── two_stage.py     the gm a two-stage needs for its GBW and phase margin
       │       └── cmrr.py          re-size until a CMRR target is met
       │
       ├── gmid/                    PIPELINE: gm/Id table, one forward pass
       │   ├── __init__.py          size_gmid and the design-intent types
       │   ├── pipeline.py          size_gmid: runs the phases in order
       │   ├── intent.py            design intent: gm/Id and length per block
       │   ├── structure.py         STRUCTURE: the view plus its cascode refs
       │   ├── plan.py              PLAN: SizingPlan, and the load resistors' turn-on voltage
       │   ├── size/                SIZE: pick W/L and check it can bias
       │   │   ├── geometry.py      W/L from the table
       │   │   ├── headroom.py      DC headroom check, tail repair
       │   │   ├── stage_interface.py  first-stage output level against the next stage
       │   │   ├── resistors.py     the resistors that are not loads
       │   │   └── bias_levels.py   bias-generator level devices
       │   ├── refine/              REFINE: the plan re-made on the sized circuit
       │   │   ├── two_stage.py     two-stage GBW and phase margin
       │   │   └── rnmc.py          the RNMC inner loop
       │   └── evaluate.py          EVALUATE: metrics from the sized circuit
       │
       ├── square_law/              PIPELINE: square law, CP-SAT search
       │   ├── pipeline.py          size_square_law: plan, solve, re-solve, evaluate
       │   └── constraints.py       SIZE: the CP-SAT model that picks W/L
       │
       └── verify/                  ngspice check of a sized op-amp
           ├── __init__.py          simulate_metrics, check_bias_soundness, bias_verdict
           ├── simulate.py          simulate_metrics: runs every testbench
           ├── rig.py               supplies, the device under test, feedback networks
           ├── op.py                operating point and the bias-soundness verdict
           └── benches/             one testbench per measurement
               ├── ac.py            gain, GBW and phase margin
               ├── power.py         quiescent power
               ├── slew.py          slew rate
               ├── swing.py         output swing
               └── rejection.py     CMRR and PSRR

Package ``__init__.py`` files that hold only a docstring are left out.

----

One pipeline, two sizers
------------------------

Both sizers run the same five phases.  They differ in one place only: how the
width and length of each transistor are chosen.  So each phase has a shared
half in ``opamp/physics/`` and, where a sizer does something of its own, a
second half in that sizer's folder.  In ``gmid/`` that half has the phase's
name.

.. list-table::
   :header-rows: 1
   :widths: 14 24 32 30

   * - Phase
     - Shared half
     - gm/Id sizer
     - Square-law sizer
   * - 1 Structure
     - :mod:`~circuitgenome.sizer.opamp.physics.structure`
     - :mod:`~circuitgenome.sizer.opamp.gmid.structure` adds the cascode refs
     - none
   * - 2 Plan
     - :mod:`~circuitgenome.sizer.opamp.physics.plan`
     - :mod:`~circuitgenome.sizer.opamp.gmid.plan`, driven by
       :mod:`~circuitgenome.sizer.opamp.gmid.intent`
     - none
   * - Size
     - none: physics never picks a width
     - :mod:`~circuitgenome.sizer.opamp.gmid.size`
     - :mod:`~circuitgenome.sizer.opamp.square_law.constraints`
   * - 3 Extract
     - :mod:`~circuitgenome.sizer.opamp.physics.extract`
     - none
     - none
   * - 4 Evaluate
     - :mod:`~circuitgenome.sizer.opamp.physics.evaluate`
     - :mod:`~circuitgenome.sizer.opamp.gmid.evaluate`
     - none
   * - 5 Refine
     - :mod:`~circuitgenome.sizer.opamp.physics.refine`,
       :mod:`~circuitgenome.sizer.opamp.physics.loop.rnmc`
     - :mod:`~circuitgenome.sizer.opamp.gmid.refine`
     - inline in :mod:`~circuitgenome.sizer.opamp.square_law.pipeline`

The phases are numbered as ``physics/`` numbers them.  "Size" has no number
because it is the one step physics leaves to the sizer.  Refine loops back:
it hands new targets to the Size step, which runs again.  The gm/Id pipeline
numbers its own steps 1 to 5 as well (Analyze, Bias currents, Plan, Size,
Evaluate), so a number alone is ambiguous, and its docstrings still call the
first step Analyze; the module and folder names are what match.

Under the phases sit three toolboxes that every phase may use.  Two belong
to the general toolbox: :mod:`~circuitgenome.sizer.devices` answers "what
does this transistor do at this size and current?", from the square law or
from a measured table behind one interface, and
:mod:`~circuitgenome.sizer.network` answers "what does a sized network of
devices do?": its rails, its stacks, its node equations, a loop's gain over
frequency, the DC level of each net and the resistance looking into a node.  The third,
:mod:`~circuitgenome.sizer.opamp.physics.loop`, answers "how does the op-amp's
feedback loop respond?".

----

One sizing, followed through the package
----------------------------------------

A GF180 two-stage op-amp has a gm/Id table, so
:func:`~circuitgenome.sizer.opamp.sizer.size_circuit` sends it to the gm/Id
pipeline.  The calls below are the ones
:func:`~circuitgenome.sizer.opamp.gmid.pipeline.size_gmid` makes, in order; the
indented lines are the shared physics each one reaches.

.. code-block:: text

   size_circuit                                  opamp/sizer.py
   └─ size_gmid                                  opamp/gmid/pipeline.py
      │
      ├─ analyze_circuit                         opamp/gmid/structure.py         1 structure
      │    └─ analyze_circuit                    opamp/physics/structure/circuit_view.py
      │
      ├─ _load_seed_v                            opamp/gmid/plan.py              2 plan
      ├─ assign_currents                         opamp/physics/plan/currents.py
      │    ├─ assign_ids                         opamp/physics/plan/currents.py
      │    └─ size_load_resistors                opamp/physics/plan/passives.py
      ├─ plan_devices                            opamp/gmid/plan.py
      │    └─ compute_requirements               opamp/physics/plan/requirements.py
      │
      ├─ assign_geometry_gmid                    opamp/gmid/size/geometry.py     size
      ├─ check_dc_operating_point                opamp/gmid/size/headroom.py
      ├─ check_stage_interface                   opamp/gmid/size/stage_interface.py
      │
      ├─ refine_two_stage                        opamp/gmid/refine/two_stage.py  5 refine
      │    └─ refine_two_stage_plan              opamp/gmid/refine/two_stage.py
      │         ├─ build_stage_chain             opamp/physics/extract/stage_chain.py
      │         ├─ two_stage_replan              opamp/physics/refine/two_stage.py
      │         └─ raise_two_stage_gm            opamp/physics/refine/two_stage.py
      │    then geometry, bias and stage interface run again
      │
      ├─ size_resistors                          opamp/gmid/size/resistors.py    size
      ├─ tune_bias_levels                        opamp/gmid/size/bias_levels.py
      ├─ check_follower_swing                    opamp/physics/extract/swing.py
      ├─ check_cmfb_sense_swing                  opamp/physics/extract/swing.py
      │
      └─ evaluate_circuit                        opamp/gmid/evaluate.py          3 extract
           ├─ build_stage_chain                  opamp/physics/extract/stage_chain.py
           │    ├─ first_stage_walk              opamp/physics/extract/first_stage.py
           │    └─ node_rout                     network/rout.py
           └─ evaluate_sizing                    opamp/physics/evaluate/metrics.py
                ├─ vdd_supply_currents           opamp/physics/extract/supply.py
                ├─ output_swing_headroom         opamp/physics/extract/swing.py
                ├─ rejection_db                  opamp/physics/evaluate/metrics.py   4 evaluate
                └─ evaluate_metrics              opamp/physics/evaluate/metrics.py

The trace lists the calls.  :doc:`pseudocode` shows the logic between them:
the branches, the loops and what each step decides.

The result is a :class:`~circuitgenome.sizer.models.SizingResult`.  A caller
that wants it checked passes it to
:func:`~circuitgenome.sizer.opamp.verify.simulate.simulate_metrics`, which runs
one ngspice testbench per metric (:mod:`~circuitgenome.sizer.opamp.verify.benches`).

Two variations use the same folders.  The refine step is picked by the
circuit's compensation rules
(:data:`~circuitgenome.sizer.opamp.gmid.refine.REFINERS`): a three-stage
reversed-nested-Miller amplifier takes
:func:`~circuitgenome.sizer.opamp.gmid.refine.rnmc.refine_rnmc` in place of the
two-stage step, which runs
:func:`~circuitgenome.sizer.opamp.physics.loop.rnmc.stabilize_rnmc`, and a nested
Miller one takes none.  A CMRR target
on a single-ended amplifier wraps everything after the currents in
:func:`~circuitgenome.sizer.opamp.physics.refine.cmrr.lift_nodal_cmrr`, which sizes,
reads the CMRR the circuit reports, and sizes again.

The built-in ``generic`` technology has no table, so ``size_circuit`` sends it
to :func:`~circuitgenome.sizer.opamp.square_law.pipeline.size_square_law`
instead.  That function makes the same physics calls -- ``analyze_circuit``,
``assign_currents`` (with no turn-on voltage from a table),
``compute_requirements``, ``build_stage_chain``, ``evaluate_sizing`` -- and
replaces the whole Size block with one CP-SAT solve
(:func:`~circuitgenome.sizer.opamp.square_law.constraints.build_model`).

----

Who may import whom
-------------------

Imports only point downwards in this picture.  Nothing below the double line
imports anything above it.

.. code-block:: text

   __init__.py   ldo/   filter/   bandgap/              the front door, the LDO, filter and bandgap sizers
        │
        ▼
   opamp/retarget.py   opamp/sizer.py                   the retarget loop, the dispatcher
   opamp/optimize.py                                    single-circuit mode
   opamp/knob_search.py                                 the knob search
   opamp/knob_space.py                                  the knob search's knobs
   opamp/embedded.py                                    an op-amp inside another circuit
        │
        ▼
   opamp/gmid/   opamp/square_law/   opamp/verify/     two pipelines; the SPICE check
        │              │                   │
        ▼              ▼                   │
   opamp/physics/                          │            op-amp circuit knowledge
        │                                  │
        ▼                                  ▼
   opamp/models.py   opamp/loader.py   opamp/bench_limits.py   the spec, its loading, bench limits
   ════════════════════════════════════════════════════════════════════════════
   devices/   network/                  spice/          TOOLBOX: for any circuit type
        │         │                        │
        ▼         ▼                        ▼
   models.py   loader.py                                data, technology loading

Thirteen rules follow from it.

1. **The toolbox knows no circuit type.**  ``models.py``, ``loader.py``,
   ``devices/``, ``network/`` and ``spice/`` import nothing from ``opamp/``.
   Inside the toolbox, ``network/`` reads ``devices/``, and every part reads
   ``models.py``.  Code outside a toolbox part reads it through its public
   names only, never a ``_``-prefixed one.  That is what lets a second
   circuit type stand on the same toolbox without copying op-amp code.
2. **Op-amp physics knows no sizer.**  ``opamp/physics/`` imports nothing
   from ``gmid/``, ``square_law/`` or ``verify/``.  That is what lets both
   sizers use it.
3. **The pipelines do not know each other.**  ``gmid/`` and ``square_law/``
   import ``opamp/physics/`` and never one another, so one can change without
   the other.
4. **Verification stands apart.**  ``opamp/verify/`` imports neither physics
   nor a pipeline, nor the toolbox's ``devices/`` and ``network/``, and no
   pipeline imports it.  It takes a finished
   :class:`~circuitgenome.sizer.models.SizingResult` and measures it through
   ``spice/``, so a prediction and its SPICE check cannot lean on the same
   code.  The one thing they must agree on -- how much gain the AC bench can
   read -- is in :mod:`~circuitgenome.sizer.opamp.bench_limits`, which both
   read.
5. **Inside op-amp physics, a phase imports only what comes before it.**  The
   order is ``loop``, ``structure``, ``plan``, ``extract``, ``evaluate``,
   ``refine``.  ``plan`` may read the structure; ``structure`` may not read a
   plan.  A physics module names the folder it imports from; it never imports
   from the ``physics`` front door, which holds every phase at once.
6. **The retarget loop sits on top.**
   :mod:`~circuitgenome.sizer.opamp.retarget` imports the dispatcher,
   ``verify/`` and the models, and nothing in the sizer imports it but the
   front door and the LDO sizer.  It sizes and measures through the same
   calls a caller would, so it knows neither pipeline.  The loop itself
   (:func:`~circuitgenome.sizer.opamp.retarget.retarget`) is handed how to
   size, check and measure a circuit, so it knows no circuit type either.
7. **The knob space reads the gm/Id pipeline's design intent.**
   :mod:`~circuitgenome.sizer.opamp.knob_space` imports the gm/Id
   pipeline's intent and structural view, the stage slot names from
   ``physics/``, the gm/Id table from ``devices/`` and the models, and
   nothing in the sizer imports it but the searches over it: the knob
   search, single-circuit mode and the LDO's knob search, which adds the
   LDO's own knobs to its error amplifier's.  Its knobs are
   fields of that intent, so it knows the gm/Id pipeline, but no pipeline
   knows it.
8. **The knob search sits on top, beside the retarget loop.**
   :mod:`~circuitgenome.sizer.opamp.knob_search` imports the knob space,
   the dispatcher, ``verify/`` and the models, and nothing in the sizer
   imports it but the front door, single-circuit mode and the LDO.  Like the
   retarget loop, it sizes and measures through the same calls a caller
   would, so it knows neither pipeline, and its core
   (:func:`~circuitgenome.sizer.opamp.knob_search.search_knobs`) is handed
   the knobs, how to size a knob setting and how to measure a sizing, so
   the LDO runs the same search.
9. **Single-circuit mode sits on top of the knob search.**
   :mod:`~circuitgenome.sizer.opamp.optimize` imports the knob search, the
   knob space, ``verify/`` and the models, and nothing in the sizer imports
   it but the front door.  It sizes and measures each knob setting through
   the knob search's own steps
   (:func:`~circuitgenome.sizer.opamp.knob_search.size_knob_setting`,
   :func:`~circuitgenome.sizer.opamp.knob_search.measure_sizing`), so the
   two searches judge a knob setting the same way, and it needs no
   dispatcher of its own.
10. **The LDO sizer sits on top of the op-amp's dispatcher.**
    :mod:`~circuitgenome.sizer.ldo` imports the toolbox (its benches run
    through ``spice/``), the dispatcher
    (its error amplifier is an op-amp, sized by
    :func:`~circuitgenome.sizer.opamp.sizer.size_circuit`), the op-amp's
    models, the gm/Id pipeline's design intent, the retarget loop
    (:func:`~circuitgenome.sizer.ldo.retarget.retarget_ldo` runs it with the
    LDO's sizer and benches) and the knob search with its knob space
    (:func:`~circuitgenome.sizer.ldo.knob_search.knob_search_ldo` runs it
    over the LDO's knobs), and nothing in the sizer imports it but the
    front door.  It sizes the error amplifier through
    the same call a caller would, so it knows neither pipeline.
11. **An op-amp inside another circuit is sized as the op-amp it is.**
    :mod:`~circuitgenome.sizer.opamp.embedded` imports the dispatcher, the
    gm/Id pipeline's design intent and the models, and nothing in the
    sizer imports it but the circuit types whose templates embed an
    op-amp: the LDO, for its error amplifier, the active filter and the bandgap
    reference.  It rebuilds that
    op-amp from the host circuit's own variants and sizes it through the
    same call a caller would, so a circuit type that contains an op-amp
    copies no op-amp code.
12. **The filter sizer sits on top of the embedded op-amp.**
    :mod:`~circuitgenome.sizer.filter` imports the toolbox (its predicted
    response is the whole circuit's node equations, from ``network/``, and
    its bench runs through ``spice/``),
    the embedded op-amp, the op-amp's models and the gm/Id pipeline's
    design intent, and nothing in the sizer imports it.  It never calls
    the dispatcher itself: the op-amp inside is sized through
    :mod:`~circuitgenome.sizer.opamp.embedded`.
13. **The bandgap sizer sits on top of the embedded op-amp too.**
    :mod:`~circuitgenome.sizer.bandgap` imports the toolbox (the PNP's
    table from ``devices/``, its loop's node equations from ``network/``,
    its start-up check through ``spice/``), the embedded op-amp, the
    op-amp's models and the gm/Id pipeline's design intent, and nothing in
    the sizer imports it.  It shares no code with the LDO or the filter:
    what the three have in common is in the toolbox.
14. **The charge pump sizer borrows one pass from the gm/Id pipeline.**
    :mod:`~circuitgenome.sizer.charge_pump` imports the toolbox (the two
    tables from ``devices/``, the time-stepping network from ``network/``,
    its bench through ``spice/``), the op-amp's models and the gm/Id pipeline: a charge pump has the same
    constructed bias generator as an op-amp, and its level devices are
    tuned by the pipeline's own pass
    (:func:`~circuitgenome.sizer.opamp.gmid.size.bias_levels.tune_bias_levels`).
    It has no op-amp inside, so it does not import the embedded op-amp, and
    nothing in the sizer imports it.
15. **The sample-and-hold sizer sits on top of the embedded op-amp.**
    :mod:`~circuitgenome.sizer.sample_hold` imports the toolbox (the two
    tables from ``devices/``, the time-stepping network from ``network/``,
    the settling reader and its bench from ``spice/``), the embedded op-amp and the
    op-amp's models, and nothing in the sizer imports it.  Its follower is
    sized through :mod:`~circuitgenome.sizer.opamp.embedded`, like the
    filter's and the bandgap's op-amps.

The fifth rule is why
:mod:`~circuitgenome.sizer.opamp.physics.loop.rnmc` sits in ``loop/`` although
it is a refine step: the square-law sizer runs it while planning, and ``plan``
cannot import from ``refine``.

A sizer takes the pipeline steps from the physics front door
(``from ..physics import build_stage_chain``) and a building block from its
own module (``from ..physics.structure.conventions import SECOND_STAGE_SLOTS``).

----

Where to look
-------------

.. list-table::
   :header-rows: 1
   :widths: 46 54

   * - To change ...
     - open ...
   * - a slot name or a bias net the op-amp sizer relies on
     - :mod:`~circuitgenome.sizer.opamp.physics.structure.conventions`
   * - which nets are supply rails, and the level each sits at
     - :mod:`~circuitgenome.sizer.network.rails`
   * - how a kind of load, a mirror or a cascode is recognised
     - :mod:`~circuitgenome.sizer.opamp.physics.structure.recognition`
   * - how a spec turns into a gm target or a compensation cap
     - :mod:`~circuitgenome.sizer.opamp.physics.plan.requirements`
   * - how a metric is predicted
     - :mod:`~circuitgenome.sizer.opamp.physics.evaluate.metrics`, then the module
       in :mod:`~circuitgenome.sizer.opamp.physics.extract` that reads its input
   * - what a compensation scheme does differently
     - :mod:`~circuitgenome.sizer.opamp.physics.loop.compensation`
   * - how a width is read from the gm/Id table
     - :mod:`~circuitgenome.sizer.opamp.gmid.size.geometry`
   * - the gm/Id or channel length a kind of block is designed at
     - :mod:`~circuitgenome.sizer.opamp.gmid.intent`
   * - which knobs the knob search turns, and how far
     - :mod:`~circuitgenome.sizer.opamp.knob_space`
   * - how the knob search picks the next knob setting, and when it stops
     - :mod:`~circuitgenome.sizer.opamp.knob_search`
   * - how single-circuit mode ranks a design, and when a run stops
     - :mod:`~circuitgenome.sizer.opamp.optimize`
   * - how a metric is measured in ngspice
     - its module in :mod:`~circuitgenome.sizer.opamp.verify.benches`
   * - a technology's parameters
     - its ``tech_*.yaml`` in ``config/``, read by
       :func:`~circuitgenome.sizer.loader.load_tech`

----

Reference
---------

The general toolbox's pages are :doc:`models`, :doc:`loader`,
:doc:`devices`, :doc:`network` and :doc:`spice`.  The op-amp's are under
:doc:`opamp`: one per folder, with every module under it
(:doc:`opamp/physics`, :doc:`opamp/gmid`, :doc:`opamp/square_law` and
:doc:`opamp/verify`), and :doc:`opamp/sizer`, :doc:`opamp/retarget`,
:doc:`opamp/knob_space`, :doc:`opamp/knob_search`, :doc:`opamp/optimize`,
:doc:`opamp/embedded`, :doc:`opamp/models`,
:doc:`opamp/loader` and
:doc:`opamp/bench_limits` for its top-level modules.

Scope
-----

This page covers the ``sizer`` package only.  The tree, every module and
function it names, and the import rules are checked against the code by
``tests/test_sizer_layout.py``, so a file that moves without this page
following fails the test suite.  The one-line descriptions in the tree are
prose; the docstring at the top of each module is the full description.
