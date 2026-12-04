Package Layout
==============

*Where does each part of the sizer live, and in what order does it run?*

The sizer does one job in a fixed order: read the circuit, plan what every
transistor must deliver, choose each width and length, predict the
performance, and check it in SPICE.  When asked, it then corrects the sizing
from what SPICE measured.  The folders of
:mod:`circuitgenome.sizer` are named after those steps, so the directory
listing is already most of the map.  This page is the rest of it: the tree,
the order the pieces run in, one sizing followed from start to end, and the
rule for which folder may import which.

It describes where code *is*.  Why the sizer computes what it does is on the
:doc:`theory pages <theory>`.

----

The tree
--------

Read it top to bottom.  The first block is what a caller touches;
``closed_loop.py`` in it runs the sizer and the SPICE check in turn.
``physics/`` is the knowledge both sizing pipelines share, ``gmid/`` and
``square_law/`` are the two pipelines, and ``verify/`` checks a finished
design in ngspice.

.. code-block:: text

   circuitgenome/sizer/
   ├── __init__.py                  front door: every name the CLI and the designer import
   ├── sizer.py                     size_circuit: picks the pipeline for a technology
   ├── closed_loop.py               retarget_and_resize: re-size from a SPICE measurement
   ├── models.py                    TechParams, SizingSpec, SizingResult, the metric table
   ├── loader.py                    load_tech, load_spec
   ├── bench_limits.py              two limits of the AC bench that predictions also need
   ├── config/                      technology files: tech_*.yaml, gm/Id tables, model cards
   ├── pdk/                         vendored foundry libraries (gf180, sky130)
   │
   ├── physics/                     SHARED: circuit knowledge; never picks a width
   │   ├── __init__.py              re-exports the steps of the pipeline, in order
   │   ├── devices/                 TOOLBOX: what one transistor does
   │   │   ├── device_model.py      the DeviceModel interface, and what both backends share
   │   │   ├── square_law_model.py  the square-law formulas and SquareLawModel
   │   │   ├── gmid_model.py        GmIdModel: the same interface from a measured table
   │   │   └── gmid_lut.py          GmIdLut: reads the gm/Id table
   │   ├── loop/                    TOOLBOX: how the feedback loop responds
   │   │   ├── nodal.py             a circuit as node equations, and its poles
   │   │   ├── open_loop_response.py  GBW, phase margin and damping, solved numerically
   │   │   ├── compensation.py      one row of rules per compensation scheme
   │   │   └── rnmc.py              the search that keeps an RNMC amplifier stable
   │   ├── structure/               PHASE 1: what the circuit is (no numbers)
   │   │   ├── conventions.py       slot and net names, and the questions they answer
   │   │   ├── circuit_view.py      CircuitView: the per-slot device lists
   │   │   └── recognition.py       questions the wiring answers: mirror, signal path, load kind
   │   ├── plan/                    PHASE 2: before W/L exists, spec -> targets
   │   │   ├── currents.py          CurrentPlan: every transistor's current, and the load resistors
   │   │   ├── matching.py          matched devices and current-mirror ratios
   │   │   ├── passives.py          load resistors and compensation caps
   │   │   └── requirements.py      Requirements: a gm target and a Vdsat limit per device
   │   ├── extract/                 PHASE 3: after W/L exists, circuit -> small-signal model
   │   │   ├── stage_chain.py       StageChain, and build_stage_chain that fills it
   │   │   ├── rout.py              cascode-aware output resistance
   │   │   ├── node_levels.py       the DC level of each net
   │   │   ├── rejection.py         CMRR and PSRR: a DC solve, or two conductances
   │   │   ├── cmfb_coupling.py     the common-mode feedback loop's gain and pole
   │   │   ├── swing.py             output swing, and the two swing checks
   │   │   └── supply.py            the current drawn from the supply
   │   ├── evaluate/                PHASE 4: small-signal model -> numbers
   │   │   ├── metrics.py           evaluate_sizing: predicted metrics and spec margins
   │   │   └── closed_forms.py      textbook gain, GBW, phase margin, slew, CMRR, PSRR
   │   └── refine/                  PHASE 5: targets re-planned on the sized circuit
   │       ├── two_stage.py         the gm a two-stage needs for its GBW and phase margin
   │       └── cmrr.py              re-size until a CMRR target is met
   │
   ├── gmid/                        PIPELINE: gm/Id table, one forward pass
   │   ├── __init__.py              size_gmid and the design-intent types
   │   ├── pipeline.py              size_gmid: runs the phases in order
   │   ├── intent.py                design intent: gm/Id and length per block
   │   ├── structure.py             STRUCTURE: the view plus its cascode refs
   │   ├── plan.py                  PLAN: SizingPlan, and the load resistors' turn-on voltage
   │   ├── size/                    SIZE: pick W/L and check it can bias
   │   │   ├── geometry.py          W/L from the table
   │   │   ├── headroom.py          DC headroom check, tail repair
   │   │   ├── stage_interface.py   first-stage output level against the next stage
   │   │   ├── resistors.py         the resistors that are not loads
   │   │   └── bias_levels.py       bias-generator level devices
   │   ├── refine/                  REFINE: the plan re-made on the sized circuit
   │   │   ├── two_stage.py         two-stage GBW and phase margin
   │   │   └── rnmc.py              the RNMC inner loop
   │   └── evaluate.py              EVALUATE: metrics from the sized circuit
   │
   ├── square_law/                  PIPELINE: square law, CP-SAT search
   │   ├── pipeline.py              size_square_law: plan, solve, re-solve, evaluate
   │   └── constraints.py           SIZE: the CP-SAT model that picks W/L
   │
   └── verify/                      ngspice check of a sized design
       ├── __init__.py              simulate_metrics, check_bias_soundness, sized_netlist
       ├── simulate.py              simulate_metrics: runs every testbench
       ├── netlist.py               model cards, the DUT subcircuit, the sizes written in
       ├── ngspice.py               running ngspice under a CPU limit
       ├── rig.py                   supplies, the device under test, feedback networks
       ├── op.py                    operating point and the bias-soundness verdict
       └── benches/                 one testbench per measurement
           ├── ac.py                gain, GBW and phase margin
           ├── power.py             quiescent power
           ├── slew.py              slew rate
           ├── swing.py             output swing
           └── rejection.py         CMRR and PSRR

Package ``__init__.py`` files that hold only a docstring are left out.

----

One pipeline, two sizers
------------------------

Both sizers run the same five phases.  They differ in one place only: how the
width and length of each transistor are chosen.  So each phase has a shared
half in ``physics/`` and, where a sizer does something of its own, a second
half in that sizer's folder.  In ``gmid/`` that half has the phase's name.

.. list-table::
   :header-rows: 1
   :widths: 14 24 32 30

   * - Phase
     - Shared half
     - gm/Id sizer
     - Square-law sizer
   * - 1 Structure
     - :mod:`~circuitgenome.sizer.physics.structure`
     - :mod:`~circuitgenome.sizer.gmid.structure` adds the cascode refs
     - none
   * - 2 Plan
     - :mod:`~circuitgenome.sizer.physics.plan`
     - :mod:`~circuitgenome.sizer.gmid.plan`, driven by
       :mod:`~circuitgenome.sizer.gmid.intent`
     - none
   * - Size
     - none: physics never picks a width
     - :mod:`~circuitgenome.sizer.gmid.size`
     - :mod:`~circuitgenome.sizer.square_law.constraints`
   * - 3 Extract
     - :mod:`~circuitgenome.sizer.physics.extract`
     - none
     - none
   * - 4 Evaluate
     - :mod:`~circuitgenome.sizer.physics.evaluate`
     - :mod:`~circuitgenome.sizer.gmid.evaluate`
     - none
   * - 5 Refine
     - :mod:`~circuitgenome.sizer.physics.refine`,
       :mod:`~circuitgenome.sizer.physics.loop.rnmc`
     - :mod:`~circuitgenome.sizer.gmid.refine`
     - inline in :mod:`~circuitgenome.sizer.square_law.pipeline`

The phases are numbered as ``physics/`` numbers them.  "Size" has no number
because it is the one step physics leaves to the sizer.  Refine loops back:
it hands new targets to the Size step, which runs again.  The gm/Id pipeline
numbers its own steps 1 to 5 as well (Analyze, Bias currents, Plan, Size,
Evaluate), so a number alone is ambiguous, and its docstrings still call the
first step Analyze; the module and folder names are what match.

Under the phases sit two toolboxes that every phase may use.
:mod:`~circuitgenome.sizer.physics.devices` answers "what does this
transistor do at this size and current?", from the square law or from a
measured table behind one interface.
:mod:`~circuitgenome.sizer.physics.loop` answers "how does the feedback loop
respond?".

----

One sizing, followed through the package
----------------------------------------

A GF180 two-stage op-amp has a gm/Id table, so
:func:`~circuitgenome.sizer.sizer.size_circuit` sends it to the gm/Id
pipeline.  The calls below are the ones
:func:`~circuitgenome.sizer.gmid.pipeline.size_gmid` makes, in order; the
indented lines are the shared physics each one reaches.

.. code-block:: text

   size_circuit                                  sizer.py
   └─ size_gmid                                  gmid/pipeline.py
      │
      ├─ analyze_circuit                         gmid/structure.py         1 structure
      │    └─ analyze_circuit                    physics/structure/circuit_view.py
      │
      ├─ _load_seed_v                            gmid/plan.py              2 plan
      ├─ assign_currents                         physics/plan/currents.py
      │    ├─ assign_ids                         physics/plan/currents.py
      │    └─ size_load_resistors                physics/plan/passives.py
      ├─ plan_devices                            gmid/plan.py
      │    └─ compute_requirements               physics/plan/requirements.py
      │
      ├─ assign_geometry_gmid                    gmid/size/geometry.py     size
      ├─ check_dc_operating_point                gmid/size/headroom.py
      ├─ check_stage_interface                   gmid/size/stage_interface.py
      │
      ├─ refine_two_stage                        gmid/refine/two_stage.py  5 refine
      │    └─ refine_two_stage_plan              gmid/refine/two_stage.py
      │         ├─ build_stage_chain             physics/extract/stage_chain.py
      │         ├─ two_stage_replan              physics/refine/two_stage.py
      │         └─ raise_two_stage_gm            physics/refine/two_stage.py
      │    then geometry, bias and stage interface run again
      │
      ├─ size_resistors                          gmid/size/resistors.py    size
      ├─ tune_bias_levels                        gmid/size/bias_levels.py
      ├─ check_follower_swing                    physics/extract/swing.py
      ├─ check_cmfb_sense_swing                  physics/extract/swing.py
      │
      └─ evaluate_circuit                        gmid/evaluate.py          3 extract
           ├─ build_stage_chain                  physics/extract/stage_chain.py
           └─ evaluate_sizing                    physics/evaluate/metrics.py
                ├─ vdd_supply_currents           physics/extract/supply.py
                ├─ output_swing_headroom         physics/extract/swing.py
                ├─ rejection_db                  physics/evaluate/metrics.py   4 evaluate
                └─ evaluate_metrics              physics/evaluate/metrics.py

The trace lists the calls.  :doc:`pseudocode` shows the logic between them:
the branches, the loops and what each step decides.

The result is a :class:`~circuitgenome.sizer.models.SizingResult`.  A caller
that wants it checked passes it to
:func:`~circuitgenome.sizer.verify.simulate.simulate_metrics`, which runs
one ngspice testbench per metric (:mod:`~circuitgenome.sizer.verify.benches`).

Two variations use the same folders.  The refine step is picked by the
circuit's compensation rules
(:data:`~circuitgenome.sizer.gmid.refine.REFINERS`): a three-stage
reversed-nested-Miller amplifier takes
:func:`~circuitgenome.sizer.gmid.refine.rnmc.refine_rnmc` in place of the
two-stage step, which runs
:func:`~circuitgenome.sizer.physics.loop.rnmc.stabilize_rnmc`, and a nested
Miller one takes none.  A CMRR target
on a single-ended amplifier wraps everything after the currents in
:func:`~circuitgenome.sizer.physics.refine.cmrr.lift_nodal_cmrr`, which sizes,
reads the CMRR the circuit reports, and sizes again.

The built-in ``generic`` technology has no table, so ``size_circuit`` sends it
to :func:`~circuitgenome.sizer.square_law.pipeline.size_square_law`
instead.  That function makes the same physics calls -- ``analyze_circuit``,
``assign_currents`` (with no turn-on voltage from a table),
``compute_requirements``, ``build_stage_chain``, ``evaluate_sizing`` -- and
replaces the whole Size block with one CP-SAT solve
(:func:`~circuitgenome.sizer.square_law.constraints.build_model`).

----

Who may import whom
-------------------

Imports only point downwards in this picture.

.. code-block:: text

   __init__.py   closed_loop.py   sizer.py     the front door, the retarget loop, the dispatcher
        │
        ▼
   gmid/      square_law/        verify/   two pipelines; the SPICE check
        │         │                 │
        ▼         ▼                 │
   physics/                         │      shared circuit knowledge
        │                           │
        ▼                           ▼
   models.py   loader.py   bench_limits.py     data, technology loading, bench limits

Five rules follow from it.

1. **Physics knows no sizer.**  ``physics/`` imports nothing from ``gmid/``,
   ``square_law/`` or ``verify/``.  That is what lets both sizers use it.
2. **The pipelines do not know each other.**  ``gmid/`` and ``square_law/``
   import ``physics/`` and never one another, so one can change without the
   other.
3. **Verification stands apart.**  ``verify/`` imports neither physics nor a
   pipeline, and no pipeline imports it.  It takes a finished
   :class:`~circuitgenome.sizer.models.SizingResult` and measures it, so a
   prediction and its SPICE check cannot lean on the same code.  The one
   thing they must agree on -- how much gain the AC bench can read -- is in
   :mod:`~circuitgenome.sizer.bench_limits`, which both read.
4. **Inside physics, a phase imports only what comes before it.**  The order
   is ``devices``, ``loop``, ``structure``, ``plan``, ``extract``,
   ``evaluate``, ``refine``.  ``plan`` may read the structure;
   ``structure`` may not read a plan.  A physics module names the folder it
   imports from; it never imports from the ``physics`` front door, which
   holds every phase at once.
5. **The retarget loop sits on top.**
   :mod:`~circuitgenome.sizer.closed_loop` imports the dispatcher,
   ``verify/`` and ``models.py``, and nothing in the sizer imports it but the
   front door.  It sizes and measures through the same calls a caller
   would, so it knows neither pipeline.

The fourth rule is why
:mod:`~circuitgenome.sizer.physics.loop.rnmc` sits in ``loop/`` although it
is a refine step: the square-law sizer runs it while planning, and ``plan``
cannot import from ``refine``.

A sizer takes the pipeline steps from the physics front door
(``from ..physics import build_stage_chain``) and a building block from its
own module (``from ..physics.structure.conventions import RAILS``).

----

Where to look
-------------

.. list-table::
   :header-rows: 1
   :widths: 46 54

   * - To change ...
     - open ...
   * - a slot name or a net name the sizer relies on
     - :mod:`~circuitgenome.sizer.physics.structure.conventions`
   * - how a kind of load, a mirror or a cascode is recognised
     - :mod:`~circuitgenome.sizer.physics.structure.recognition`
   * - how a spec turns into a gm target or a compensation cap
     - :mod:`~circuitgenome.sizer.physics.plan.requirements`
   * - how a metric is predicted
     - :mod:`~circuitgenome.sizer.physics.evaluate.metrics`, then the module
       in :mod:`~circuitgenome.sizer.physics.extract` that reads its input
   * - what a compensation scheme does differently
     - :mod:`~circuitgenome.sizer.physics.loop.compensation`
   * - how a width is read from the gm/Id table
     - :mod:`~circuitgenome.sizer.gmid.size.geometry`
   * - the gm/Id or channel length a kind of block is designed at
     - :mod:`~circuitgenome.sizer.gmid.intent`
   * - how a metric is measured in ngspice
     - its module in :mod:`~circuitgenome.sizer.verify.benches`
   * - a technology's parameters
     - its ``tech_*.yaml`` in ``config/``, read by
       :func:`~circuitgenome.sizer.loader.load_tech`

----

Reference
---------

Each folder has its own page, with every module under it:
:doc:`physics`, :doc:`gmid`, :doc:`square_law` and :doc:`verify`.  The
top-level modules are :doc:`sizer`, :doc:`closed_loop`, :doc:`models`,
:doc:`loader` and :doc:`bench_limits`.

Scope
-----

This page covers the ``sizer`` package only.  The tree, every module and
function it names, and the five import rules are checked against the code by
``tests/test_sizer_layout.py``, so a file that moves without this page
following fails the test suite.  The one-line descriptions in the tree are
prose; the docstring at the top of each module is the full description.
