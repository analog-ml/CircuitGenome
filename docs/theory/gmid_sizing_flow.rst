gm/Id Sizing Flow
=================

*Deterministic procedural pipeline for PTM nodes and foundry PDKs.*

This page documents the **block-based gm/Id sizing pipeline**
(:func:`~circuitgenome.sizer.opamp.gmid.pipeline.size_gmid`), the path
:func:`~circuitgenome.sizer.opamp.sizer.size_circuit` selects for technologies that
carry a gm/Id lookup table (the ``gmid_lut`` field of
:class:`~circuitgenome.sizer.models.TechParams`, e.g. ``ptm45`` or the
GF180MCU foundry PDK).  Unlike the square-law analytical flow — documented in
:doc:`sizing_flow`, which *searches* integer W/L with CP-SAT — the gm/Id path
**computes** geometry in a single deterministic forward pass: with ``Id`` fixed
by KCL and ``gm/Id`` chosen per device, the LUT turns ``Id/W`` straight into
``W``.

It walks the pipeline end to end as **five phases**, each with a runnable
snippet and its observed output, then explains the **role vs functional
building block** distinction that drives the per-device gm/Id choice.

----

Bootstrap
---------

The metrics this pipeline computes (Phase 5) are a fast, deterministic
sizing-quality signal; for PTM / foundry techs the CLI reports **ngspice-measured**
performance instead (see :doc:`sizing_flow`, *Feasibility verdict and SPICE
metrics*).  For how a technology selects this path versus the square-law path — and
the ``UnsupportedTechError`` case — see :doc:`../modules/sizer`, *Path selection*.

All snippets below assume this bootstrap (topology ``two_stage_opamp_single_ended``,
tech ``ptm45``, a 1.0 V spec):

.. code-block:: python

   from circuitgenome.recognizer import assign_slots, parse, recognize
   from circuitgenome.synthesizer.loader import load_modules, load_topologies
   from circuitgenome.synthesizer.synthesizer import enumerate_circuits
   from circuitgenome.synthesizer.netlist import to_flat_spice
   from circuitgenome.sizer.loader import load_tech
   from circuitgenome.sizer.opamp.models import SizingSpec

   topo = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
   # a mirror-loaded variant with a resistor tail — see the note below
   variants = {"input_pair": "differential_pair_pmos", "load": "active_load_nmos",
               "tail_current": "resistor_tail_vdd", "compensation": "miller_cap",
               "second_stage": "common_source_nmos"}
   circ = next(c for c in enumerate_circuits(topo, load_modules())
               if all(c.variant_map[slot].name == name for slot, name in variants.items()))
   parsed = parse(to_flat_spice(circ))
   fbr = assign_slots(recognize(parsed), topo)
   tech = load_tech("ptm45")
   spec = SizingSpec(vdd=1.0, vss=0.0, ibias=15e-6, cl=2e-12,
                     second_stage_current_ratio=2.5, gain_min_db=55, gbw_min_hz=1e6,
                     phase_margin_min_deg=60, slew_rate_min_vps=0.65e6, vcm_v=0.1)

.. note::

   ``enumerate_circuits`` yields every structural variant of the topology; the
   walkthrough picks one by its variants — a **current-mirror-loaded** two-stage
   with a PMOS input pair and a resistor tail — and puts its inputs near the
   bottom rail (``vcm_v=0.1``), where that pair biases soundly on a 1.0 V
   supply, so every phase below is one coherent, feasible run.  With the inputs
   at mid-supply the pair's 0.73 V ``|Vgs|`` would put its source above
   ``Vdd``: that, and other variants (resistor-loaded first stages, cascode
   tails), fail the Phase 4b bias check; see the failure call-out there.

----

Flow at a glance
----------------

.. code-block:: text

   size_circuit ──(tech.gmid_lut?)──► size_gmid
      │
      ├─ Phase 1  Analyze          (structure.py) ─► CircuitView
      │             slots, block view, dedupe, cascodes, topology check
      ├─ Phase 2  Bias currents    (physics/plan/currents.py) ─► CurrentPlan
      │             Ids by KCL, rail-referenced load resistors at the LUT's Vgs
      ├─ Phase 3  Plan             (plan.py)      ─► SizingPlan
      │             GmIdModel, gm requirements + Cc, per-device intent
      ├─ Phase 4  Size
      │             a. geometry (LUT→W/L, sym, mirror)   (size/geometry.py)  ◄── core
      │             b. DC bias check + tail repair       (size/headroom.py)
      │                RNMC only: inner-loop re-plan, re-size a–b  (refine/rnmc.py)
      │                two-stage: open-loop GBW/PM re-plan, re-size a–b  (refine/two_stage.py)
      │             c. non-load resistors                (size/resistors.py) ─► MetricModifiers
      └─ Phase 5  Evaluate         (evaluate.py)  ─► metrics/margins
                    cascode-aware rout, analytical gain/GBW/PM
                    ─► SizingResult(status="GMID")

The key design property: because current is fixed in Phase 2 and gm/Id is a
*choice* (Phase 3), geometry is computed, not searched — Phases 4–5 are a
straight line with one explicit repair (the tail re-size in Phase 4b, which
returns a new sizing rather than mutating).

----

Design intent hierarchy
-----------------------

The gm/Id choices are organised as an explicit three-level hierarchy so the flow
reads top-down (:mod:`circuitgenome.sizer.opamp.gmid.intent`):

.. code-block:: text

   Circuit intent (spec)         SizingSpec: gain, GBW, PM, swing, power …   (the *what*)
           │
           ▼
   Functional-block intent       BlockIntent: per building block — role, gm/Id
           │                      region, L multiple, and the *rationale*.
           ▼
   Transistor intent             TransistorIntent: the block intent resolved onto
                                  each device (role, gm/Id, L, block, why).

Level 1 is :class:`~circuitgenome.sizer.opamp.models.SizingSpec`; Level 2 is the
:data:`~circuitgenome.sizer.opamp.gmid.intent.DEFAULT_BLOCK_INTENTS` registry of
:class:`~circuitgenome.sizer.opamp.gmid.intent.BlockIntent`; Level 3 is the per-device
:class:`~circuitgenome.sizer.opamp.gmid.intent.TransistorIntent`, carried on the
sizing plan (:class:`~circuitgenome.sizer.opamp.gmid.plan.SizingPlan` ``tintents``).

Roles vs functional building blocks
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

These are two different levels of description, and the distinction is the crux of
how gm/Id is chosen.

A **role** is the *sizing archetype* — one of exactly three ways gm/Id gets
decided, because gm/Id is essentially a one-dimensional design variable (it
selects the inversion region):

.. list-table::
   :header-rows: 1
   :widths: 20 20 60

   * - Role
     - gm/Id
     - How it is chosen
   * - ``SIGNAL``
     - **solved**
     - A transconductor (input pair, gain-stage driver). Its gm is *required* by
       the spec, and since ``gm = (gm/Id)·Id`` with ``Id`` already fixed, the
       gm/Id falls out as ``gm_req/Id`` — not a free knob (carries ``gm_id=None``).
   * - ``CURRENT_SOURCE``
     - free, low
     - A bias/load device gated from a bias net (tail, current-source load, bias
       gen). No gm target; biased to a low gm/Id (strong-ish inversion) for
       headroom, output resistance and matching.
   * - ``CASCODE``
     - free, lower
     - A stacked device that multiplies ``rout``; needs an even smaller ``Vdsat``
       to preserve the stacked headroom, so an even lower gm/Id.

A **functional building block** is the *semantic identity* of a device group
(input stage, gain stage, tail source, …).  It carries the human-readable
rationale and is the per-block override handle — but each block still resolves to
exactly one of the three roles for the actual sizing math.  The block adds
*which* stage/function; the role decides *how* gm/Id is picked.

Crucially, a block is keyed by **(slot, role)**, not by FBR slot alone, because
one slot can hold devices of different roles.  In the two-stage example the
``second_stage`` slot contains **both** the gain-stage signal driver *and* its
current-source load — they resolve to different blocks
(:func:`~circuitgenome.sizer.opamp.gmid.intent.functional_block`):

.. list-table:: Default block registry (``DEFAULT_BLOCK_INTENTS``)
   :header-rows: 1
   :widths: 20 18 12 50

   * - Building block
     - Role
     - gm/Id
     - Design rationale
   * - ``input_stage``
     - SIGNAL
     - solved
     - Convert differential voltage to current with high gm, low noise, matching.
   * - ``gain_stage``
     - SIGNAL
     - solved
     - Increase voltage gain while maintaining stability.
   * - ``output_stage``
     - SIGNAL
     - 15
     - Source-follower output buffer: isolate the last gain stage from the load.
   * - ``active_load``
     - CURRENT_SOURCE
     - 10
     - A first-stage load device gated from a bias net, such as a folded
       cascode's folding current source: high output resistance.
   * - ``stage_load``
     - CURRENT_SOURCE
     - 10
     - Current-source load of a gain/output stage: high ``rout`` for gain.
   * - ``tail_current``
     - CURRENT_SOURCE
     - 10
     - Set the input-pair bias current with headroom and high ``rout``.
   * - ``bias_generator``
     - CURRENT_SOURCE
     - 10
     - Stable, low-sensitivity reference currents for the mirrors it drives.
   * - ``cmfb``
     - CURRENT_SOURCE
     - 10
     - Regulate the output common-mode voltage.
   * - ``cascode``
     - CASCODE
     - 8
     - Increase output resistance with a small ``Vdsat``.
   * - ``stage_cascode``
     - CASCODE
     - 8
     - The cascode on a gain stage's signal device: the shortest channel, so
       the pole at its source stays above the Miller loop around the stage
       (:ref:`gmid-cascoded-stage`).

A current-mirror load is **not** an ``active_load``.  The gates of its devices
sit on the mirror's own diode node, which is a signal net, so
``functional_block`` reads them as signal devices, and a signal device in a
slot that is neither the input pair's nor a stage's is a ``gain_stage``
device.  The mirror therefore takes the signal channel length, not a current
source's longer one.  No gm is required of it, so the geometry pass sizes it
at the ``current_source`` block's gm/Id.  Retuning ``gain_stage`` moves a
mirror load together with the later stages' signal devices.  The same holds
for a load the CMFB loop drives and for the CMFB amplifier's own signal
devices.  The Phase 3 snippet prints the block of the walkthrough's
``m1_load``.

.. note::

   :class:`~circuitgenome.sizer.opamp.gmid.intent.GmIdIntent` carries the
   ``block_intents`` registry, so a caller or optimizer can retune a single block
   (e.g. push the ``tail_current`` gm/Id lower for more headroom) while the rest
   fall back to the defaults — the extension seam for gm/Id tuning and topology
   mutation.  The caller hands the retuned intent to
   :func:`~circuitgenome.sizer.opamp.sizer.size_circuit` as its ``intent`` argument.

   The registry is the only place an L or gm/Id choice is kept.  Where the
   device model needs one choice per *role* rather than per block — its ``gds``
   estimate before any size exists — it reads three blocks
   (:meth:`~circuitgenome.sizer.opamp.gmid.intent.GmIdIntent.role_policy`): a signal
   device the ``input_stage`` block, a current source the ``current_source``
   block and a cascode the ``cascode`` block.  A signal block's gm/Id is only
   solved later, so ``input_stage`` also carries the ``nominal_gm_id`` that
   estimate assumes.

----

Phase-by-phase walkthrough
--------------------------

Each phase below assumes the bootstrap above and the results of the prior
phases.  Each phase is one function with a typed result, so the orchestrator
(:func:`~circuitgenome.sizer.opamp.gmid.pipeline.size_gmid`) reads as this
walkthrough does.

Phase 1 — Analyze: the structural view
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

:func:`~circuitgenome.sizer.opamp.gmid.structure.analyze_circuit` derives everything the
later phases need to know about the circuit's *structure*, once, into a
:class:`~circuitgenome.sizer.opamp.gmid.structure.GmIdCircuitView`: the per-slot MOSFET and
resistor lists, the deduplicated ``ref → (Device, slot)`` map (a device
appearing in several slots is attributed to the highest-priority one), the
cascode device refs, and a topology-mismatch warning when a gain-stage slot
holds no signal transistor.  Later phases ask structural questions of the slot
lists through :mod:`~circuitgenome.sizer.opamp.physics.structure.conventions` and
:mod:`~circuitgenome.sizer.opamp.physics.structure.recognition` -- for example a
load's *kind* (MIRROR / CASCODE / RESISTOR / CURRENT_SOURCE,
:func:`~circuitgenome.sizer.opamp.physics.structure.recognition.classify_load`).

.. code-block:: python

   from circuitgenome.sizer.opamp.gmid.structure import analyze_circuit
   from circuitgenome.sizer.opamp.physics.structure.conventions import (
       gain_stage_count, is_fully_differential)
   from circuitgenome.sizer.opamp.physics.structure.recognition import classify_load
   view = analyze_circuit(fbr, topo)
   slots = view.slot_transistors
   print({k: [d.ref for d in v] for k, v in slots.items()})
   print(classify_load(slots["load"], view.slot_resistors.get("load", [])),
         gain_stage_count(slots), is_fully_differential(slots))
   print(view.warnings)
   print({r: (d.type, slot) for r, (d, slot) in view.all_transistors.items()})

.. code-block:: text

   {'input_pair': ['m1_input_pair','m2_input_pair'], 'load': ['m1_load','m2_load'],
    'bias_gen': ['mnref_bias_gen','mn5_bias_gen','mp5_bias_gen'],
    'second_stage': ['mn1_second_stage','mp1_second_stage']}
   LoadKind.MIRROR  2  False
   []
   {'m1_input_pair': ('pmos','input_pair'), 'm2_input_pair': ('pmos','input_pair'),
    'm1_load': ('nmos','load'), 'm2_load': ('nmos','load'),
    'mn1_second_stage': ('nmos','second_stage'), 'mp1_second_stage': ('pmos','second_stage'),
    'mnref_bias_gen': ('nmos','bias_gen'), 'mn5_bias_gen': ('nmos','bias_gen'),
    'mp5_bias_gen': ('pmos','bias_gen')}   # 9 unique devices

.. note::

   The slot names and bias-net conventions the whole sizer assumes about a
   template live in one place:
   :mod:`circuitgenome.sizer.opamp.physics.structure.conventions`.  A new topology whose slots
   follow those conventions needs no sizer changes; one that introduces new
   slot names is supported by extending the groups there.

Phase 2 — Bias currents: Ids by KCL + load resistors
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

:func:`~circuitgenome.sizer.opamp.physics.plan.currents.assign_currents` fixes what
*cannot* be chosen.  It walks the bias current (``spec.ibias``) and the per-stage current
ratios to give every device its ``Id``
(:func:`~circuitgenome.sizer.opamp.physics.plan.currents.assign_ids`), and sets
rail-referenced load resistors so the first-stage output biases correctly
(:func:`~circuitgenome.sizer.opamp.physics.plan.passives.size_load_resistors`): one
``|Vgs|`` of the driven second-stage device from its rail or, on a single
stage, where that node is the amplifier output, at the input common mode.  The
square-law sizer runs the same step.  The gm/Id sizer differs only in the
``|Vgs|`` it passes, read from the LUT at the nominal signal gm/Id
(:func:`~circuitgenome.sizer.opamp.gmid.plan._load_seed_v`, issue #158).  This is
what makes the rest deterministic: with ``Id`` fixed, the LUT turns a chosen
gm/Id straight into geometry.

.. code-block:: python

   from circuitgenome.sizer.opamp.gmid.intent import DEFAULT_INTENT
   from circuitgenome.sizer.opamp.gmid.plan import _load_seed_v
   from circuitgenome.sizer.opamp.physics.plan.currents import assign_currents
   currents = assign_currents(view, spec, tech, seed_v=_load_seed_v(tech, DEFAULT_INTENT))
   print({r: round(i*1e6, 2) for r, i in currents.ids_map.items()})   # Ids in uA
   print(currents.load_resistors, currents.gd_load_r)

.. code-block:: text

   {'m1_input_pair': 7.5, 'm2_input_pair': 7.5, 'm1_load': 7.5, 'm2_load': 7.5,
    'mn1_second_stage': 37.5, 'mp1_second_stage': 37.5, 'mnref_bias_gen': 15.0,
    'mn5_bias_gen': 15.0, 'mp5_bias_gen': 15.0}
   {}  0.0

(ibias 15 µA splits 7.5 per input-pair half; the second stage carries 15 × 2.5 =
37.5; the bias devices carry 15.  This mirror-loaded variant has no rail-referenced
load resistors, so ``load_resistors`` is empty — its tail is a resistor, sized in
Phase 4c.)

Phase 3 — Plan: requirements + per-device intent
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

:func:`~circuitgenome.sizer.opamp.gmid.plan.plan_devices` derives what must be
*achieved* and what is *chosen*, into a
:class:`~circuitgenome.sizer.opamp.gmid.plan.SizingPlan`:

* It builds the :class:`~circuitgenome.sizer.devices.gmid_model.GmIdModel`
  (wrapping the :class:`~circuitgenome.sizer.devices.gmid_lut.GmIdLut` ``.npz``
  table) with the ``GmIdPolicy`` that
  :meth:`~circuitgenome.sizer.opamp.gmid.intent.GmIdIntent.role_policy` reads from
  the role blocks.  This is the only place the model is instantiated.
* :func:`~circuitgenome.sizer.opamp.physics.plan.requirements.compute_requirements` computes,
  from the spec (GBW, gain, phase margin, load cap), each signal device's
  required gm and the compensation caps ``cc_pf`` / ``cc2_pf``, emitting ceiling
  warnings if a required gm/Id exceeds the weak-inversion limit.  They come
  back as a :class:`~circuitgenome.sizer.opamp.physics.plan.requirements.Requirements`,
  the square-law sizer's plan too; ``SizingPlan`` extends it with the model,
  the per-device intent and the gm/Id-only refine fields.
* :func:`~circuitgenome.sizer.opamp.gmid.intent.resolve_transistor_intents` maps every
  device to its functional building block via
  :func:`~circuitgenome.sizer.opamp.gmid.intent.functional_block` (signal precedence,
  then cascode, then current-source), and reads the block's role, gm/Id region
  and L multiple from the registry.  Note the ``second_stage`` slot splitting by
  role: the signal driver → ``gain_stage``, its load → ``stage_load``.  The
  mirror load's ``m1_load`` reads as a signal device, so it is a ``gain_stage``
  device too (see `Roles vs functional building blocks`_).

.. code-block:: python

   from circuitgenome.sizer.opamp.gmid.plan import plan_devices
   from circuitgenome.sizer.opamp.gmid.intent import DEFAULT_INTENT
   intent = DEFAULT_INTENT
   plan = plan_devices(view, currents, spec, tech, intent)
   print({r: round(g*1e6, 1) for r, g in plan.gm_req_map.items()}, plan.cc_pf, plan.cc2_pf)
   print(plan.warnings)
   for r in ["m1_input_pair","m1_load","mn1_second_stage","mp1_second_stage","mnref_bias_gen"]:
       ti = plan.tintents[r]
       print(f"{r:18s} block={ti.block:14s} role={ti.role:14s} gm_id={ti.gm_id} l_mult={ti.l_mult}")

.. code-block:: text

   {'m1_input_pair': 3.1, 'm2_input_pair': 3.1, 'mn1_second_stage': 900.0, 'mp1_second_stage': 0.0}  0.5  None
   ['second-stage gm requirement exceeds the weak-inversion ceiling — increase second_stage_current_ratio/ibias or relax gain.']
   m1_input_pair      block=input_stage    role=signal         gm_id=None l_mult=2.0
   m1_load            block=gain_stage     role=signal         gm_id=None l_mult=2.0
   mn1_second_stage   block=gain_stage     role=signal         gm_id=None l_mult=2.0
   mp1_second_stage   block=stage_load     role=current_source gm_id=10.0 l_mult=4.0
   mnref_bias_gen     block=bias_generator role=current_source gm_id=10.0 l_mult=4.0

Phase 4a — Size: assign geometry (LUT → W/L, symmetry, mirror ratios)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

:func:`~circuitgenome.sizer.opamp.gmid.size.geometry.assign_geometry_gmid` is the core
forward pass, driven by each device's ``TransistorIntent``: (a) the LUT gives
per-device (W, L) from ``Id`` + the block's gm/Id region and L (signal devices
solve gm/Id from ``gm_req``); (b) snap W to grid via
:meth:`~circuitgenome.sizer.models.GridSpec.snap`, capped at the widest single
PDK device — except the plan's ``wide_refs``, second-stage signal devices of a
buffered RNMC amplifier whose gm the refinement raised past what one capped
device delivers (issue #266), which keep their full width as parallel fingers;
(c) *symmetry* — matched pairs
share the anchor's geometry; (d) *mirror ratios* — each output W = exact current
ratio × the diode reference's W, *not* capped
(:meth:`~circuitgenome.sizer.models.GridSpec.snap_total`): a mirror output's
current is its width ratio, so one wider than a single PDK device is built from
parallel fingers (``TransistorSizing.fingers``) rather than clamped to carry
less than planned.  Both sets come from
:mod:`~circuitgenome.sizer.opamp.physics.plan.matching`, which the square-law sizer's
CP-SAT constraints read too.  Returns
:class:`~circuitgenome.sizer.models.TransistorSizing` (W, L, Vgs, Vdsat).

.. code-block:: python

   from circuitgenome.sizer.opamp.gmid.size.geometry import assign_geometry_gmid
   sizing, geom_warn, geom_feasible = assign_geometry_gmid(
       plan.model, view.all_transistors, view.slot_transistors,
       currents.ids_map, plan.tintents, plan.gm_req_map, tech, vod_max_map=plan.vod_max_map)
   for r, s in sizing.items():
       print("%-18s W=%.2f L=%.3f Vgs=%.3f Vdsat=%.3f" % (r, s.w_um, s.l_um, s.vgs_v, s.vds_sat_v))

.. code-block:: text

   m1_input_pair      W=0.10 L=0.090 Vgs=-0.733 Vdsat=0.243
   m2_input_pair      W=0.10 L=0.090 Vgs=-0.733 Vdsat=0.243
   m1_load            W=0.10 L=0.090 Vgs=0.581 Vdsat=0.131
   m2_load            W=0.10 L=0.090 Vgs=0.581 Vdsat=0.131
   mn1_second_stage   W=97.30 L=0.090 Vgs=0.298 Vdsat=0.044
   mp1_second_stage   W=2.40 L=0.180 Vgs=-0.654 Vdsat=0.179
   mnref_bias_gen     W=0.35 L=0.180 Vgs=0.607 Vdsat=0.152
   mn5_bias_gen       W=0.35 L=0.180 Vgs=0.607 Vdsat=0.152
   mp5_bias_gen       W=0.95 L=0.180 Vgs=-0.655 Vdsat=0.180

Phase 4b — Size: DC bias feasibility (headroom + cascode budget)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

:func:`~circuitgenome.sizer.opamp.gmid.size.headroom.check_dc_operating_point` does two things:
a **headroom repair** checks the tail's saturation headroom and, when short,
re-sizes the tail mirror group to a higher gm/Id (lower ``Vdsat``) — keeping
mirror ratios consistent; then a **cascode-aware budget** sums a stacked tail's
series ``Vdsat`` (walking down from the tail node, which a source-degenerated
pair puts one resistor beyond its devices' sources) and flags infeasibility a
single-device check would miss.  It
returns the (possibly repaired) sizing, the warnings, and a ``bias_feasible``
verdict — the input sizing is never mutated.

.. code-block:: python

   from circuitgenome.sizer.opamp.gmid.size.headroom import check_dc_operating_point
   sizing, dc_warn, bias_feasible = check_dc_operating_point(
       plan.model, view.slot_transistors, view.slot_resistors,
       view.all_transistors, sizing, spec, tech)
   print(bias_feasible, dc_warn)

.. code-block:: text

   True  []

For this mirror-loaded variant the tail biases with headroom to spare, so Phase 4b
returns ``True`` with no warning and the sizing passes through unchanged (the "tail
already fit" row below).

.. admonition:: What a failure looks like
   :class: caution

   Not every variant is so lucky.  A **cascode tail** at this 1.0 V spec is
   headroom-starved — running the same phase on such a variant returns
   ``bias_feasible = False``:

   .. code-block:: text

      False  ['cascode tail current source cannot bias: needs 237 mV of stacked Vdsat
              but only 65 mV is available at Vcm=0.50 V — the input-pair current will
              collapse (use a non-cascode tail, lower the input common-mode, or raise
              the supply).']

   The repair could not fit the tail, so the design is rejected and the metrics must
   not be trusted (see the interpretation below).  Raising ``vdd`` (e.g. to 1.8 V),
   lowering the input common-mode, or flipping the input polarity clears it.

**Interpreting the verdict.**  Phase 4b *repairs first and warns only on failure*,
so the presence or absence of a warning maps to three outcomes:

.. list-table::
   :header-rows: 1
   :widths: 34 16 50

   * - Outcome
     - ``bias_feasible``
     - Meaning
   * - No warning, tail already fit
     - ``True``
     - DC bias is sound; the sizing is unchanged.
   * - No warning, tail repaired
     - ``True``
     - DC bias is sound, but the returned sizing has the tail mirror group
       re-sized to fit — a clean result does **not** mean nothing was adjusted.
   * - Warning emitted
     - ``False``
     - The repair could not fit the tail; it cannot stay saturated, so the assumed
       ``Id`` will not flow.

Every Phase-4b warning sets ``bias_feasible = False``.  When it does, the W/L values are
still internally consistent (they hit their gm/Id targets), but the **design is
infeasible**: the tail drops into triode, ``gm1 = (gm/Id)·Id`` collapses, and the
gain/GBW reported in `Phase 5 — Evaluate: analytical metrics`_ are *optimistic and
should not be trusted*.  It is a physical-feasibility failure, not a computation
error — treat a Phase-4b warning as "reject, and do not trust the metrics".

.. note::

   Not every result warning is a bias warning.  The gm-ceiling advisory from
   `Phase 3 — Plan: requirements + per-device intent`_
   (*"…exceeds the weak-inversion ceiling…"*) also means the design falls short, but for a
   different reason — the required gm is unreachable at the bias current — and it does
   **not** set ``bias_feasible``.  The verdict is the flag each check returns
   with its warnings, never the wording; the wording tells a reader which
   check failed: *"insufficient saturation headroom"*, *"cascode tail …
   cannot bias"* or *"resistor tail cannot bias"* ⇒ the bias is infeasible.
   On a rejected sizing the warnings of the checks that failed come first in
   ``result.warnings``, ahead of every advisory
   (:func:`~circuitgenome.sizer.opamp.gmid.pipeline.failed_checks_first`): the
   designer reports a bias rejection by that first warning.

.. note::

   This is a fast **analytical pre-check**, and it is tail-focused — the input
   pair's tail and, on fully-differential designs, the CMFB amp's tail (its pair's
   gates sit at the output CM; since issue #208 its branch current is mirrored into
   the load, so a starved CMFB tail starves the first stage).  A SPICE DC
   bias-soundness check
   (:func:`~circuitgenome.sizer.opamp.verify.check_bias_soundness`) grounds the final
   verdict for PTM / foundry techs.  So ``bias_feasible = True`` is *necessary but not
   sufficient* — it does not yet check, e.g., second-stage headroom.  Remedies for a
   failure: raise the supply, lower the input common-mode, flip the input polarity, or use
   a non-cascode tail.

.. note::

   **Reversed nested Miller (RNMC) templates** get one more step here.  The tail
   repair above can push the input pair deep into weak inversion, so the loop's
   real ``gm1`` can be many times what Phase 3 planned, and only the sized
   circuit shows the third stage's input gate capacitance.  Phase 3 therefore
   leaves the RNMC row's inner-pair search off
   (``compute_requirements(..., search_on_estimates=False)``), and
   :func:`~circuitgenome.sizer.opamp.gmid.refine.rnmc.refine_rnmc_plan` re-plans the
   inner loop on those real values — raise ``gm2``, then ``Cc2``, cap ``gm3``
   last — and Phases 4a–4b re-run against the new requirements (a ``gm2`` raise
   that breaks the stage-interface bias is undone).  See
   :ref:`the RNMC section of the analytical flow <rnmc-inner-pair>`.

   **Two-stage templates** get the same treatment against the open-loop model the
   metrics read (issue #274); :data:`~circuitgenome.sizer.opamp.gmid.refine.REFINERS`
   picks each template's re-plan by its compensation rules:
   :func:`~circuitgenome.sizer.opamp.gmid.refine.two_stage.refine_two_stage_plan`
   raises ``gm1`` to the least that meets GBW at the real 0 dB crossing, then
   ``gm2`` to the least that meets the phase margin (the closed form misses
   the bare Miller cap's right-half-plane zero and the first-stage node's
   gate capacitance, which it reads as the gm/Id table measured it by AC,
   overlap included, with the second stage's gate-drain capacitance added to
   ``Cc``), and
   Phases 4a–4b re-run; a re-size that breaks a sound bias is undone.

   On a ``*_buffered_*`` template one more check joins the verdict after the
   resistor phase: the source-follower output stage shifts one edge of the
   output swing a whole ``|Vgs|`` away from its rail, and
   :func:`~circuitgenome.sizer.opamp.physics.extract.swing.check_follower_swing` sets
   ``bias_feasible = False`` (warning *"…source-follower output stage cannot
   meet the swing spec…"*) when that edge misses the swing spec by more than
   0.2 V.  On gf180 at 3.3 V a PMOS follower cannot pull the output below
   ≈ 0.85 V and an NMOS follower cannot lift it above ≈ 2.2 V, so a
   0.3–3.0 V swing spec rules out every buffered candidate before SPICE.
   A fully-differential buffered design's outputs swing symmetrically about
   mid-supply, so there the shift bounds the mirrored edge as well and the
   check covers both.
   A fully-differential design with a difference-difference CMFB gets the
   same kind of check:
   :func:`~circuitgenome.sizer.opamp.physics.extract.swing.check_cmfb_sense_swing`
   rejects it (warning *"…difference-difference CMFB holds the output common
   mode only within ±…"*) when ``Vocm ± √2·Vdsat`` of its sense pairs misses
   the swing spec by more than 0.15 V.  On gf180 that range is
   ≈ 1.41–1.89 V, so DDA candidates are ruled out against any swing spec wider
   than ≈ 1.26–2.04 V (issue #272).

   A single-ended design whose bias generator builds the PMOS-reference
   (``pref``) branch gets one more check, after the bias-level tuning.  That
   branch's NMOS mirror (``mnpref``) has its drain held by a cascode, at the
   ``V_GS`` of the ``ncasc`` diode minus the cascode's own ``V_GS``.  The
   tuning runs the cascode at the weak-inversion end of the table, where its
   ``V_GS`` is lowest, and builds it from parallel fingers when that is wider
   than the widest single device (issue #369).  Capped at one device
   instead, the cascode left weak inversion as ``ibias`` grew, its ``V_GS``
   rose, and the mirror's drain sank toward its Vdsat: on #369's design
   SPICE found the mirror in triode from 90 µA.  Built from fingers, the
   same design keeps the cascode's ``V_GS`` at 0.561 V and plans 242 mV of
   room at every ``ibias`` from 20 to 120 µA, and at 100 µA SPICE puts the
   mirror's Vds at 0.313 V against a Vdsat of 0.174 V.  The price is gate
   width: the cascode takes 11 fingers (1,061 µm) at 20 µA and 54
   (5,304 µm) at 100 µA.

   The check:
   :func:`~circuitgenome.sizer.opamp.gmid.size.bias_levels.tune_bias_levels`
   sets ``bias_feasible = False`` (warning *"…PMOS-reference mirror is planned
   too close to triode…"*) when that planned Vds clears the planned Vdsat by
   less than
   :data:`~circuitgenome.sizer.opamp.gmid.size.bias_levels._PREF_MIRROR_MIN_MARGIN_V`.
   The plan overstates this Vds.  It reads the cascode's ``V_GS`` as if its
   source were grounded, but in the circuit the source sits on the mirror's
   drain while the body sits on ground, and that raises the cascode's
   threshold (the body effect).  The error grows with the Vds: about 60 mV
   while the cascode was capped (a Vds near 0.3 V), about 95 mV with it built
   from fingers (near 0.42 V).

   The numbers that set the margin were measured while the cascode was still
   capped at one device.  The margin was then about the largest that
   rejected nothing the SPICE bias check accepted: on #369's ibias sweep an
   80 µA design planned 51 mV and SPICE accepted it, and no single-ended
   point of the issue #373 knob-search A/B that SPICE accepted was rejected.
   It caught about two thirds (883 of 1,305) of the A/B's single-ended
   points whose mirror SPICE found in triode.  Re-sized with the cascode
   built from fingers, all 3,719 of the A/B's single-ended points with the
   ``pref`` branch plan at least 134 mV, the check flags none, and SPICE
   finds every mirror saturated, with at least 31 mV to spare.  The check
   still fires where the ``pref`` node has too little headroom for the
   ``ncasc`` level, such as a gf180 design at a 1.2 V supply.
   Fully-differential designs are not checked: the SPICE bias check gives no
   per-device verdict there, and, with the cascode capped, 7
   fully-differential knob-search accepts had the mirror in triode yet met
   every spec.

Phase 4c — Size: non-load resistors
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

:func:`~circuitgenome.sizer.opamp.gmid.size.resistors.size_resistors` sizes
source-degeneration, resistor-tail, resistor-bias and CMFB-sense resistors,
returning their small-signal effects as a
:class:`~circuitgenome.sizer.opamp.gmid.size.resistors.MetricModifiers`: ``gm1_factor``
(degeneration on input gm), ``gd_tail_override`` (resistor tail on CMRR),
``gd_out_extra`` (CMFB loading).

.. code-block:: python

   from circuitgenome.sizer.opamp.gmid.size.resistors import size_resistors
   extra_r, modifiers = size_resistors(
       view.slot_transistors, view.slot_resistors, currents.ids_map, sizing,
       plan.model, spec, tech, intent, cc_pf=plan.cc_pf, cc2_pf=plan.cc2_pf)
   resistors = {**currents.load_resistors, **extra_r}
   print(extra_r, modifiers)

.. code-block:: text

   {'r1_tail_current': 11152.774763633892} MetricModifiers(gm1_factor=1.0, gd_tail_override=8.966378512912526e-05, gd_out_extra=0.0)
   # this variant has a resistor tail (r1_tail_current): it drops the 0.167 V
   # between the pair's source (Vcm + |Vgs| = 0.833 V) and Vdd at ibias, and its
   # conductance sets gd_tail_override — the tail gds used for CMRR — but no
   # degeneration or CMFB

Phase 5 — Evaluate: analytical metrics
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

:func:`~circuitgenome.sizer.opamp.gmid.evaluate.evaluate_circuit` produces the
analytical, ngspice-free estimate of gain / GBW / PM / etc.  When the first-stage
load is a cascode it first computes the output resistance cascode-aware
(:func:`~circuitgenome.sizer.network.rout.node_rout` — the ``gm·ro·ro`` boost a
single-``gds`` estimate misses, treating the input-pair tail node as AC ground),
and it applies the Phase-4c :class:`~circuitgenome.sizer.opamp.gmid.size.resistors.MetricModifiers`.
The Phase-4c resistor *values* go in alongside them: a source-degeneration
resistor is degeneration in the same sense a cascode is, so it boosts the pair's
own ``ro`` by ``1 + gm·R`` — the other half of the effect ``gm1_factor``
derates, and one the modifiers cannot carry because it lands *inside* the
first stage's parallel combination rather than on top of it.  It builds that
chain and checks the resistor-load bias itself; the supply, swing and rejection
readings and the metrics come from
:func:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.evaluate_sizing`, the call
the square-law sizer makes too.

The first stage's walk reads each device at its **own** bias
rather than at the lookup table's single sweep point (``Vds = Vdd/2``,
``Vsb = 0``): :func:`~circuitgenome.sizer.network.node_levels.estimate_node_levels`
carries the rails and the input common mode through every device's planned
``|Vgs|`` and every sized resistor's ``I·R`` to a DC level per net, and the walk
reads ``gds`` at each device's ``Vds`` and adds ``gmb`` to a cascode's boost when
its source rides above its bulk.  The device under a cascode sits ~0.1 V above
its saturation knee, with 4-10x the table's ``gds``; at the single sweep point the
cascode gain ran 8-20 dB above ngspice (issue #273).

.. code-block:: python

   from circuitgenome.sizer.opamp.gmid.evaluate import evaluate_circuit
   metrics, margins, notes = evaluate_circuit(view, currents, plan, sizing, modifiers,
                                             spec, tech, resistor_ohms=extra_r)
   print({k: round(float(v), 2) for k, v in metrics.items()})

.. code-block:: text

   {'gain_db': 59.27, 'gbw_hz': 14136398.78, 'phase_margin_deg': 74.3, 'slew_rate_vps': 15000000.0,
    'power_w': 0.0, 'cmrr_db': 18.81, 'psrr_db': 44.88}

Gain (59.3 dB) and phase margin (74.3°) clear the spec's 55 dB / 60° targets.  The
poor ``cmrr_db`` traces straight back to Phase 4c: the resistor tail's finite
conductance (``gd_tail_override``) is a leaky current source, which the CMRR term
penalises heavily — a concrete example of a Phase-4c modifier shaping a Phase-5
metric.

.. _gmid-cascoded-stage:

A cascoded gain stage
~~~~~~~~~~~~~~~~~~~~~

``cascode_common_source_{nmos,pmos}`` (:ref:`synthesizer-cascoded-stage`,
issue #544) is sized like the plain common-source stage: the same gm
requirement on its signal device, the same current.  Its two cascodes add
gain on top.  Four things are read differently for it.

**Its output resistance is read at the cascode's drain.**  The stage's
output is no longer the signal device's drain but the cascode's
(:func:`~circuitgenome.sizer.opamp.physics.structure.conventions.stage_output_net`),
and the walk there is the cascode-aware one the first stage uses, with each
device at its own bias.  The stage's output level is added to the level
estimate for it: the amplifier's output level, or one follower ``|Vgs|``
away from it behind an output buffer.

**Its cascode adds a pole.**  The signal device's current reaches the output
through the cascode, and the node between them has the cascode's ``1/gm`` as
its resistance.  The current arrives behind a pole at ``gm / (2π·C)``, with
``C`` the cascode's gate-source capacitance and the signal device's drain
junction and gate-drain capacitance
(:attr:`~circuitgenome.sizer.opamp.physics.extract.stage_chain.Stage.pole_hz`).
The open-loop model puts that pole on the stage's transconductance
(:doc:`open_loop_model`).

**The cascode on the signal device is short.**  That pole sits inside the
Miller loop around the stage.  Behind an output follower the stage's output
carries only the follower's gate, so that loop is fast, hundreds of MHz, and
a slow cascode inside it makes the stage ring.  The cascode therefore has a
block of its own, ``stage_cascode``, at the shortest channel length, and so
does the bias generator's level diode on its gate rail, which it is a ratio
copy of.  The load's cascode is not in the signal path and keeps the
``cascode`` block's length.

.. admonition:: Example

   A PMOS pair into an NMOS mirror load, with a 1.25 pF Miller cap, sized on
   GF180 for 50 dB, 1 MHz and 55° at 20 µA into 5 pF.  With
   ``common_source_nmos`` the second stage's output resistance is 0.40 MΩ
   and its gain 44 dB; the op-amp's is 81.3 dB.  With
   ``cascode_common_source_nmos`` the cascode is 3.6 µm wide and 0.28 µm
   long, the output resistance is 3.2 MΩ and the stage's gain 63 dB; the
   op-amp's is 99.6 dB.  The cascode's pole is at 5.3 GHz, far above the
   6.8 MHz GBW, and the phase margin is the same 55.6°
   (``tests/test_stage_chain.py``).

**A search that raises the stage's gm sees the pole move.**  More gm at the
same current is a wider signal device, and a wider device loads the
cascode's node.  The reversed-nested-Miller search raises the second
stage's gm to damp its inner loop, so it is given the pole as a function of
that gm
(:func:`~circuitgenome.sizer.opamp.physics.extract.stage_chain.cascode_pole_of_gm`);
with a fixed pole it widened the device until the node was slower than the
loop it was trying to damp.

**A predicted oscillation is refused.**  When the open-loop model has a pole
in the right half plane, it reports a phase margin of exactly 0°.  The
open-loop AC bench cannot confirm that: it linearises the circuit at its
operating point, and a loop inside the amplifier that oscillates leaves the
swept gain looking healthy.  So the sizer marks such a sizing infeasible
itself
(:func:`~circuitgenome.sizer.opamp.gmid.pipeline.check_loop_stability`).
Most of the sizings it turns away are three-stage op-amps with this stage
behind an output follower; :doc:`../prediction_error` has the numbers.

Two things are left as they are for a plain stage:

- **The output swing.**  A cascoded stage needs two devices saturated on
  each side of its output, but the swing bench follows the output until the
  loop's slope falls to 0.7, and the stage's gain keeps the loop tracking
  past the cascode's knee.  The measured swing moves by about 0.05 V, so the
  estimate stays at one ``Vdsat`` from each rail.
- **The plan.**  The gain requirement is planned with the plain stage's
  output resistance, so the cascode's gain comes on top of the gain target.

What the model does not have: the signal device's ``gm`` at the low ``Vds``
the cascode leaves it (about 6 % under the table's on GF180, which reads
the phase margin of an unbuffered two-stage op-amp about 2.5° high), and an
NMOS cascode's substrate current when its drain sits above about 2 V.  That
current adds a conductance at the drain, about 0.07 µS in one measured
design, which no cascode multiplies; it sets a ceiling near 10 MΩ on the
stage's output resistance.  At the 3 to 5 MΩ the short cascode gives it
costs little.

Putting it together
~~~~~~~~~~~~~~~~~~~~

:func:`~circuitgenome.sizer.opamp.gmid.pipeline.size_gmid` runs exactly the five
phases above and packages a
:class:`~circuitgenome.sizer.models.SizingResult` with
``solver_status="GMID"``, the transistor sizings, resistors, compensation caps
(keyed by device ref), predicted metrics, the ``bias_feasible`` and
``open_loop_gain_measurable`` verdicts, and the accumulated warnings (topology + ceiling + geometry + DC,
those of a check that failed first).  In practice you
never assemble it by hand — the whole pipeline is one call:

.. code-block:: python

   from circuitgenome.sizer.opamp.gmid import size_gmid
   result = size_gmid(parsed, recognize(parsed), fbr, topo, tech, spec)
   print(result.solver_status, result.bias_feasible, len(result.transistors), len(result.warnings))

.. code-block:: text

   GMID  True  9  1

``bias_feasible`` is ``True`` and the design clears its gain and phase-margin
targets.  The single remaining warning is the Phase-3 weak-inversion *ceiling
advisory* (the second stage's required gm sits above the efficient inversion
region) — not a bias failure, and the gain spec is met regardless.

----

See also
--------

* :doc:`sizing_flow` — the square-law (Shichman-Hodges) analytical flow with CP-SAT,
  used for the card-less ``generic`` technology.
* :mod:`circuitgenome.sizer.opamp.gmid.intent` — the design-intent hierarchy
  (``GmIdIntent``, ``BlockIntent``, ``TransistorIntent``).
* :mod:`circuitgenome.sizer.opamp.physics.structure.conventions` — the slot/net naming conventions a
  circuit template must follow (the single point of extension for new templates).
* :func:`circuitgenome.sizer.opamp.sizer.size_circuit` — the technology-routing entry point.
