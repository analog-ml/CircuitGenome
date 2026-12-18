Sizing Flow in Pseudocode
=========================

*What does the sizer do, step by step, and which function does each step?*

:doc:`layout` shows where the sizer's code is and lists the calls one sizing
makes.  This page shows the logic between those calls: what each step is
given, what it decides, which steps run again, and when the sizer gives up.
Every procedure below is a real function, written in plain words with its
bookkeeping left out.

It describes what the code *does*.  Why it works -- the equations behind a gm
target or a phase margin -- is on the :doc:`theory pages <theory>`.

----

The flow at a glance
--------------------

Both sizers run the same phases in the same order.  The phase names are the
ones :doc:`layout` uses for the folders.

.. code-block:: text

                  ┌─────────────── REFINE ◄───────────────┐
                  │  new targets, read off the sized      │
                  ▼  circuit; SIZE then runs again        │
   STRUCTURE ──► PLAN ──────────► SIZE ──────────────► EXTRACT ──► EVALUATE ──► SizingResult
   what the      what each        every W and L,       the sized   predicted
   circuit is    device must      and whether the      circuit as  metrics and
                 deliver          circuit can bias     gm, rout, C spec margins

Only SIZE differs between the two sizers.  The gm/Id sizer reads each width
from a measured table and then checks, and where it can repairs, the DC bias.
The square-law sizer hands every width and length to one integer program.

REFINE exists because PLAN works before any transistor has a size, from
estimates.  Once the circuit is sized, its real gm and capacitances are known,
and a target that turns out too low is raised and SIZE runs again.

----

How to read the pseudocode
--------------------------

* Each block opens with **procedure** and the function it describes.  The
  name is a link to that function's reference entry, which has a *[source]*
  link to the code.
* A linked name inside a block is a call the function really makes, and the
  calls are listed in the order the function makes them.
* ``x ← …`` gives ``x`` a value.  ``# …`` is a comment on the line below it.
* Arguments are shortened.  ``circuit`` stands for the recognised netlist
  (the arguments ``parsed``, ``sr_result`` and ``fbr_result``).  ``view``,
  ``currents``, ``requirements`` and ``plan`` each stand for whichever of
  their fields a call needs: ``requirements`` carries the gm targets, the
  Vdsat limits and the compensation caps, and ``plan`` adds the device model.
* No step changes a sizing in place.  A step that "repairs" returns a new
  one.
* A name in capitals, such as ``_PASSES``, is a constant of the module
  the block describes.

----

The dispatcher
--------------

*Which sizer does this technology get?*

``opamp/sizer.py`` -- :mod:`circuitgenome.sizer.opamp.sizer`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.sizer.size_circuit`\ (circuit, topology, tech, spec, intent = none)
       **if** tech has a gm/Id table **then**
           **if** intent is none **then**
               intent ← :obj:`~circuitgenome.sizer.opamp.gmid.intent.intent_for_tech`\ (tech.name)
           **return** :obj:`~circuitgenome.sizer.opamp.gmid.pipeline.size_gmid`\ (circuit, topology, tech, spec, intent)
       **if** tech has a SPICE model card **then**
           # a real process without a table: the square law would give wrong numbers
           **raise** :obj:`~circuitgenome.sizer.models.UnsupportedTechError`
       **if** intent is given **then**
           # the square law has no gm/Id knobs, so the intent would be ignored
           **raise** ValueError
       **return** :obj:`~circuitgenome.sizer.opamp.square_law.pipeline.size_square_law`\ (circuit, topology, tech, spec)

The ``intent`` is the design intent: the gm/Id and the channel length each
kind of block is designed at (:mod:`~circuitgenome.sizer.opamp.gmid.intent`).  A
caller may pass its own, for example to size one circuit under several
intents; without one, the circuit is sized at its technology's intent.

----

The gm/Id pipeline
------------------

*How does a circuit get from a spec to a size for every transistor?*

``opamp/gmid/pipeline.py`` -- :mod:`circuitgenome.sizer.opamp.gmid.pipeline`

The entry point does the two things that never repeat, then hands over to
the part that may.

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.pipeline.size_gmid`\ (circuit, topology, tech, spec, intent)
       # STRUCTURE: what the circuit is
       view ← :obj:`~circuitgenome.sizer.opamp.gmid.structure.analyze_circuit`\ (circuit, topology)
       # PLAN, first half: the currents, which follow from the spec alone;
       # a resistor load drops the gate voltage that turns a signal device on,
       # per polarity, read from the table
       turn_on ← :obj:`~circuitgenome.sizer.opamp.gmid.plan._load_seed_v`\ (tech, intent)
       currents ← :obj:`~circuitgenome.sizer.opamp.physics.plan.currents.assign_currents`\ (view, spec, tech, turn_on)

       **if** spec has no CMRR target **or not** :obj:`~circuitgenome.sizer.opamp.physics.extract.rejection.reports_nodal_rejection`\ (view) **then**
           **return** :obj:`~circuitgenome.sizer.opamp.gmid.pipeline._size_planned`\ (view, currents, spec, tech, intent)

       # this circuit's CMRR is only known once it is sized:
       # size it, read the CMRR, raise gm1, size it again
       model ← :obj:`~circuitgenome.sizer.opamp.gmid.plan._model_for`\ (tech, intent)
       **return** :obj:`~circuitgenome.sizer.opamp.physics.refine.cmrr.lift_nodal_cmrr`\ (size, view, model, spec)
           **where** size(gm1) = _size_planned(..., cmrr_gm1 = gm1)

Everything else is in ``_size_planned``.  Read it as three parts: plan and
size once, refine while a re-plan asks for it, then finish and evaluate.

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.pipeline._size_planned`\ (view, currents, spec, tech, intent, cmrr_gm1 = none)
       # PLAN, second half: a gm target per signal device, the compensation
       # caps, and a gm/Id and a length for every device
       plan ← :obj:`~circuitgenome.sizer.opamp.gmid.plan.plan_devices`\ (view, currents, spec, tech, intent, cmrr_gm1)

       # SIZE: one forward pass, run again after every re-plan
       **procedure** SIZE(plan)
           # every W and L from the table
           sizing, fits_swing ← :obj:`~circuitgenome.sizer.opamp.gmid.size.geometry.assign_geometry_gmid`\ (plan, currents, view, tech)
           # the tail has room to stay saturated; repaired when it does not
           sizing, tail_fits ← :obj:`~circuitgenome.sizer.opamp.gmid.size.headroom.check_dc_operating_point`\ (sizing, plan, view, spec, tech)
           # the first stage's output sits where its load needs it; repaired when not
           sizing, stages_fit ← :obj:`~circuitgenome.sizer.opamp.gmid.size.stage_interface.check_stage_interface`\ (sizing, plan, view, spec, tech)
           # each check's warnings come back with the sizing, those of a check
           # that failed first (:obj:`~circuitgenome.sizer.opamp.gmid.pipeline.failed_checks_first`)
           **return** sizing, (fits_swing **and** tail_fits **and** stages_fit)

       sizing, feasible ← SIZE(plan)

       # REFINE: the compensation scheme's re-plan on the sized circuit,
       # picked by its rules row: an RNMC inner loop, or a two-stage GBW and
       # phase margin; nested Miller has none
       REFINE ← :obj:`~circuitgenome.sizer.opamp.gmid.refine.REFINERS`\ [view.compensation]
       plan, sizing, feasible ← REFINE(view, currents, plan, sizing, feasible, spec, SIZE)

       # SIZE, the parts that need the final transistor sizes
       resistors, modifiers ← :obj:`~circuitgenome.sizer.opamp.gmid.size.resistors.size_resistors`\ (view, currents, sizing, plan, spec, intent)
       # the bias generator's level devices, and whether the PMOS-reference
       # mirror keeps room above its Vdsat
       sizing, level_resistors, pref_fits ← :obj:`~circuitgenome.sizer.opamp.gmid.size.bias_levels.tune_bias_levels`\ (view, currents, sizing, plan, spec, tech)
       # two swing limits no re-size can move: they only reject
       follower_fits ← :obj:`~circuitgenome.sizer.opamp.physics.extract.swing.check_follower_swing`\ (view, sizing, plan, spec)
       cmfb_fits ← :obj:`~circuitgenome.sizer.opamp.physics.extract.swing.check_cmfb_sense_swing`\ (view, sizing, spec)
       feasible ← feasible **and** follower_fits **and** cmfb_fits **and** pref_fits

       # EXTRACT and EVALUATE
       metrics, margins ←
           :obj:`~circuitgenome.sizer.opamp.gmid.evaluate.evaluate_circuit`\ (view, currents, plan, sizing, modifiers, spec, resistors)
       # a loop the open-loop model finds unstable: the AC bench cannot see
       # it, so it only rejects
       loop_stable ← :obj:`~circuitgenome.sizer.opamp.gmid.pipeline.check_loop_stability`\ (metrics)
       feasible ← feasible **and** loop_stable

       # every check's warnings, the advisories of the plan and the metrics, and
       # the devices the structure adopted; a rejection is reported by the
       # first warning, so those of the checks that failed go first
       warnings ← failed_checks_first(every check above, :obj:`~circuitgenome.sizer.opamp.physics.structure.circuit_view.adoption_warnings`\ (view))

       # a device wider than the widest the PDK allows becomes parallel fingers
       transistors ← :obj:`~circuitgenome.sizer.opamp.gmid.pipeline._with_fingers`\ (sizing, tech)
       capacitors ← :obj:`~circuitgenome.sizer.opamp.physics.plan.passives.size_compensation_caps`\ (view, plan)
       measurable ← :obj:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.open_loop_gain_measurable`\ (metrics)
       **return** :obj:`~circuitgenome.sizer.models.SizingResult`\ (transistors, resistors, capacitors, metrics, margins,
                           status "GMID", bias_feasible = feasible, measurable, warnings)

Three things in it are easy to miss.

* **A re-plan is kept only if it does not break the bias.**  Both refine
  loops (under Refine below) size the new plan and compare.  If the old
  sizing could bias and the new one cannot, the two-stage loop stops with
  the old one, and the RNMC loop tries once more with ``gm2`` held where it
  was.
* **A circuit that cannot bias is still returned.**  It comes back sized,
  with ``bias_feasible = False`` and a first warning that says why: the
  warnings of the checks that failed stand ahead of every advisory
  (:func:`~circuitgenome.sizer.opamp.gmid.pipeline.failed_checks_first`).  The
  caller decides what to do with it.
* **The checks after the loops only reject.**  A follower's level shift and a
  CMFB's sense range are set by voltages no width can change much, so
  :func:`~circuitgenome.sizer.opamp.physics.extract.swing.check_follower_swing` and
  :func:`~circuitgenome.sizer.opamp.physics.extract.swing.check_cmfb_sense_swing`
  have no repair.  Nor does the PMOS-reference mirror's check under Bias
  levels below: its tuning has already pushed the level as far as it goes.

How a sizing can end
~~~~~~~~~~~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - What happened
     - How the :class:`~circuitgenome.sizer.models.SizingResult` shows it
   * - Sized, and the bias is sound
     - ``bias_feasible`` is ``True``.  ``margins`` holds one entry per spec
       the caller set, zero or more when the spec is met.
   * - A bias check could not be repaired (gm/Id sizer)
     - ``bias_feasible`` is ``False`` and the first warning names the check.
       The sizes are still there, but the metrics assume currents that will
       not flow.
   * - A spec needs more gm than the device can give at its current
     - A warning (*"... exceeds the weak-inversion ceiling ..."*), and the
       shortfall shows in the margins.  ``bias_feasible`` is not affected.
   * - The integer program finds no sizes (square-law sizer)
     - ``transistors`` and ``metrics`` are empty, and ``solver_status`` is
       the solver's verdict, such as ``INFEASIBLE``.
   * - The technology, the compensation scheme or the input common mode is
       not supported
     - No result: :func:`~circuitgenome.sizer.opamp.sizer.size_circuit` raises
       :class:`~circuitgenome.sizer.models.UnsupportedTechError`, or
       ``ValueError`` for a three-stage scheme the sizer cannot model or for a
       fully-differential amplifier given an input common mode off
       mid-supply (``vcm_v``).

----

The steps of the gm/Id pipeline
-------------------------------

One block per step of ``_size_planned``, grouped by phase.

Structure
~~~~~~~~~

*What is this circuit made of?*

``opamp/gmid/structure.py`` -- :mod:`circuitgenome.sizer.opamp.gmid.structure`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.structure.analyze_circuit`\ (circuit, topology)
       # the devices of every slot, each transistor counted once; a three-stage
       # circuit whose compensation scheme is unknown is refused here
       view ← :obj:`physics.analyze_circuit <circuitgenome.sizer.opamp.physics.structure.circuit_view.analyze_circuit>`\ (circuit, topology)
       # the stacked devices: they get the cascode's gm/Id and length
       cascodes ← :obj:`~circuitgenome.sizer.opamp.physics.structure.recognition.cascode_device_refs`\ (view)
       **return** :obj:`~circuitgenome.sizer.opamp.gmid.structure.GmIdCircuitView`\ (view, cascodes)

Plan
~~~~

*What must each device deliver, before any of them has a size?*

The currents come first, because nothing about them is a choice.  Both
sizers share this step.  The gm/Id sizer passes the turn-on voltage its table
gives; the square-law sizer passes none.

``opamp/physics/plan/currents.py`` -- :mod:`circuitgenome.sizer.opamp.physics.plan.currents`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.physics.plan.currents.assign_currents`\ (view, spec, tech, turn_on = none)
       # every device's current, from spec.ibias and the per-stage current ratios
       ids ← :obj:`~circuitgenome.sizer.opamp.physics.plan.currents.assign_ids`\ (view, spec)
       single_stage ← (:obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.gain_stage_count`\ (view) = 1)
       # a resistor load drops what the next stage's gate needs: turn_on, or an
       # estimate from the threshold voltage without one; on a single stage
       # it holds the output at the input common mode instead
       load_resistors ← :obj:`~circuitgenome.sizer.opamp.physics.plan.passives.size_load_resistors`\ (view, spec, tech, turn_on, single_stage)
       **return** :obj:`~circuitgenome.sizer.opamp.physics.plan.currents.CurrentPlan`\ (ids, load_resistors, the conductance they add)

Then the targets.

``opamp/gmid/plan.py`` -- :mod:`circuitgenome.sizer.opamp.gmid.plan`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.plan.plan_devices`\ (view, currents, spec, tech, intent, cmrr_gm1)
       # the gm/Id table behind the interface every device question goes through
       model ← :obj:`~circuitgenome.sizer.opamp.gmid.plan._model_for`\ (tech, intent)
       # a scheme that searches its inner pole pair (RNMC) does not search
       # here: it is re-planned on the sized circuit
       requirements ←
           :obj:`~circuitgenome.sizer.opamp.physics.plan.requirements.compute_requirements`\ (view, tech, spec, model, currents,
                                view.compensation, search_on_estimates = false, cmrr_gm1)
       # per device: its block, its role, and the gm/Id and length of that block
       intents ← :obj:`~circuitgenome.sizer.opamp.gmid.intent.resolve_transistor_intents`\ (view, intent)
       # the requirements, with what only the gm/Id sizer adds
       **return** :obj:`~circuitgenome.sizer.opamp.gmid.plan.SizingPlan`\ (requirements, model, intents)

``compute_requirements`` is shared by both sizers.  It works the spec
backwards through the amplifier: each target sets a lower bound on one
stage's gm, and a stage takes the largest bound it is given.  The formulas
are derived on :doc:`../../theory/sizing_flow`.  Where the compensation
schemes differ, it reads the scheme's rules row
(:class:`~circuitgenome.sizer.opamp.physics.loop.compensation.CompensationRules`),
not its name.

``opamp/physics/plan/requirements.py`` --
:mod:`circuitgenome.sizer.opamp.physics.plan.requirements`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.physics.plan.requirements.compute_requirements`\ (view, tech, spec, model, gd_load_r, rules, search_on_estimates, cmrr_gm1)
       stages ← :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.gain_stage_count`\ (view)
       second, third ← the devices of each later stage (:obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.first_present_devices`)

       # no width exists yet, so an output resistance is an estimate
       # at the planned current
       role ← signal **if** :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.is_signal_device`\ (device) **else** current source
       gds ← :obj:`model.gds_estimate <circuitgenome.sizer.devices.device_model.DeviceModel.gds_estimate>`\ (device type, current, role)
       rout1, rout2, rout3 ← :obj:`~circuitgenome.sizer.opamp.physics.plan.requirements.rout`\ (the gds of each stage's two sides)
       # 1/2 when the load does not fold both halves of the pair into the output
       k_fs ← :obj:`~circuitgenome.sizer.opamp.physics.structure.recognition.first_stage_gain_factor`\ (view)

       gm1 ← 0;  gm2 ← 0;  gm3 ← 0
       **if** spec has a CMRR target **and** cmrr_gm1 is none **then**
           gm1 ← what the CMRR target needs against the tail's leakage

       # weak inversion caps the gm a device gives at its current
       ceiling of a stage ← :obj:`model.gm_ceiling <circuitgenome.sizer.devices.device_model.DeviceModel.gm_ceiling>`\ (its signal device, its current)

       **if** stages ≥ 2 **then**
           # the smallest stable Miller cap: _CC_STABILITY_RATIO of the load,
           # no larger than the slew-rate target allows on the part of the
           # tail current the first stage steers into it
           slew current ← :obj:`~circuitgenome.sizer.opamp.physics.structure.recognition.first_stage_tail_share`\ (view) × spec.ibias
           Cc ← that cap, kept within the technology's capacitor limits
           **if** spec has a GBW target **then**
               gm1 ← max(gm1, what GBW needs at this Cc)
               # moves only if CMRR raised gm1 above what GBW needs: Cc grows to
               # hold GBW on target at the gm1 the pair can reach, and no
               # further than the slew-rate target allows
               reachable gm1 ← min(gm1, the pair's ceiling)
               Cc ← max(Cc, min(the Cc that puts GBW on target at the reachable gm1, the slew-rate cap))
       **if** cmrr_gm1 is given and above zero **then**
           # a floor found on the sized circuit: it keeps the Cc planned for GBW
           gm1 ← max(gm1, cmrr_gm1)

       **if** stages = 3 **then**
           Cc2 ← a quarter of Cc
           # nested Miller's row damps the inner loop
           **if** rules.inner_gm_ratio is set **then** Cc2 ← the cap that damps it to rules.inner_zeta
           gm2, gm3 ← what the phase margin needs, split between the two later poles
           # with no gm2 so far (only a phase-margin target sets one), or no
           # gm1 either, the stages still open share the gain evenly
           gm3 ← max(gm3, what the gain target leaves for the third stage)
           **if** rules.inner_gm_ratio is set **then**
               # at least that ratio times the gm2 the second stage
               # will really deliver
               gm3 ← max(gm3, that ratio × :obj:`model.realized_gm <circuitgenome.sizer.devices.device_model.DeviceModel.realized_gm>`\ (gm2))
       **else if** stages = 2 **then**
           # with no gm1 target so far, the two stages share the gain evenly
           gm2 ← what the gain target leaves for the second stage
           gm2 ← max(gm2, what the phase margin needs at the gm1 the pair will deliver)
       **else**
           gm1 ← max(gm1, what the gain target needs from the one stage)
           # the load is the compensation: GBW = k_fs·gm1 / (2π·CL)
           gm1 ← max(gm1, what the GBW target needs into the load)

       gm1, gm2, gm3 ← each at most its stage's ceiling, with a warning when cut

       # reversed nested Miller's row searches its inner pair;
       # the gm/Id sizer passes search_on_estimates = false
       **if** rules.inner_pair_search **and** search_on_estimates **then**
           # raise gm2, then Cc2, and lower gm3 last, until the inner loop is damped
           gm2, Cc2, gm3 at the third stage's input ← :obj:`~circuitgenome.sizer.opamp.physics.loop.rnmc.stabilize_rnmc`\ (...)

       gm_targets ← gm1 on the input pair; gm2, gm3 on the signal device of their stage
       # reversed nested Miller's lowered gm3 goes to the third stage's input device only
       gm3 at :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.third_stage_input_refs`\ (view) ← the lowered gm3, when the search set one
       # how much saturation voltage the swing target leaves each output device
       # of the load and of the stages rules.swing_limited_stages names
       vdsat_limits ← :obj:`~circuitgenome.sizer.opamp.physics.plan.requirements._swing_vdsat_limits`\ (view, spec, rules.swing_limited_stages)
       **return** :obj:`~circuitgenome.sizer.opamp.physics.plan.requirements.Requirements`\ (gm_targets, vdsat_limits, Cc, Cc2, warnings)

Size
~~~~

*Which width and length give each device what the plan asks, and can the
result bias?*

**Geometry.**  With the current fixed and the gm/Id chosen, the table gives
the current a device carries per micron of width, so the width is a division,
not a search.

``opamp/gmid/size/geometry.py`` -- :mod:`circuitgenome.sizer.opamp.gmid.size.geometry`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.size.geometry.assign_geometry_gmid`\ (plan, currents, view, tech)
       # the slots whose devices touch the amplifier's output
       output_slots ← :obj:`~circuitgenome.sizer.opamp.gmid.size.geometry._output_stage_slots`\ (view)
       # devices whose width a mirror ratio will overwrite below
       mirror_outputs ← :obj:`~circuitgenome.sizer.opamp.gmid.size.geometry._mirror_tied_refs`\ (view)
       feasible ← true

       # each device on its own
       **for each** device **do**
           length ← :obj:`model.length_for <circuitgenome.sizer.devices.gmid_model.GmIdModel.length_for>`\ (its block's length multiple)
           floor ← none
           **if** device has a Vdsat limit **and** is in output_slots
                   **and** is not in mirror_outputs
                   **and** is not a signal device under a cascode load **then**
               # the lowest gm/Id whose Vdsat leaves the swing its room
               floor, fits ← :obj:`~circuitgenome.sizer.opamp.gmid.size.geometry.swing_gm_id_floor`\ (model, device, length, its Vdsat limit)
               **if not** fits **then** feasible ← false, with a warning
           # a signal device takes gm/Id = its gm target / its current; any other
           # device takes its block's gm/Id; neither goes below the floor
           W, L ← :obj:`model.geometry_for <circuitgenome.sizer.devices.gmid_model.GmIdModel.geometry_for>`\ (device, its current, role, gm target, length, floor)
           # one device is at most the PDK's widest, unless the plan lists it as wide
           W ← W on the width grid
           warn **if** the gm target asked for more gm/Id than weak inversion has

       # devices that must agree with each other:
       # a matched pair takes one device's W and L
       :obj:`~circuitgenome.sizer.opamp.gmid.size.geometry._apply_symmetry`\ (W, L, view, currents)
       # a mirror output takes the reference's L, and its W times the current ratio
       :obj:`~circuitgenome.sizer.opamp.gmid.size.geometry._apply_mirror_ratios`\ (W, L, view, currents)
       # a single-ended current-source load gets :obj:`~circuitgenome.sizer.opamp.gmid.size.geometry._LOAD_CS_MARGIN` more width
       :obj:`~circuitgenome.sizer.opamp.gmid.size.geometry._apply_load_current_margin`\ (W, view)

       # Vgs and Vdsat from the table
       sizing ← per device: :obj:`~circuitgenome.sizer.devices.device_model.sized_transistor`\ (model, device, W, L, current)
       **for each** device in output_slots and mirror_outputs **do**
           **if** its Vdsat is over its limit **then** feasible ← false, with a warning
       **return** sizing, warnings, feasible

**Tail headroom.**  The tail current source needs its saturation voltage
between the supply rail and the input pair's source.  When it does not have
it, the tail leaves saturation and the pair gets less current than planned.

``opamp/gmid/size/headroom.py`` -- :mod:`circuitgenome.sizer.opamp.gmid.size.headroom`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.size.headroom.check_dc_operating_point`\ (sizing, plan, view, spec, tech)
       # the same repair twice: under the input pair, whose gates sit at the
       # input common mode, and under the CMFB amplifier's pair, at mid-supply
       sizing, warnings, fits ← :obj:`~circuitgenome.sizer.opamp.gmid.size.headroom._apply_headroom`\ (sizing, plan, view, spec, tech)
       sizing, more, cmfb_fits ← :obj:`~circuitgenome.sizer.opamp.gmid.size.headroom._apply_cmfb_headroom`\ (sizing, plan, view, spec, tech)
       # a resistor tail has no device to repair: it only needs room to drop
       more, resistor_fits ← :obj:`~circuitgenome.sizer.opamp.gmid.size.headroom._check_resistor_tail`\ (view, sizing, spec)
       feasible ← fits **and** cmfb_fits **and** resistor_fits

       # a stacked (cascode) tail needs room for every device of the stack
       **if** :obj:`~circuitgenome.sizer.opamp.physics.structure.recognition.has_cascode`\ (the tail's devices) **then**
           tail_net ← :obj:`~circuitgenome.sizer.opamp.physics.structure.recognition.tail_drain_net`\ (the pair's source, its degeneration resistors)
           # from the rail to the pair's source
           room ← :obj:`~circuitgenome.sizer.opamp.gmid.size.headroom.tail_headroom`\ (the pair, its Vgs, spec.vcm, spec)
           stack ← :obj:`~circuitgenome.sizer.opamp.gmid.size.headroom._tail_stack_to_rail`\ (the tail's devices, tail_net)
           **if** the whole stack's Vdsat > room **then**
               feasible ← false, with a warning
       **return** sizing, warnings, feasible

Both repairs are one search.  It moves devices toward weak inversion, where
the same current needs less voltage, and takes the first combination that
fits.

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.size.headroom._repair_tail_headroom`\ (model, pair, tail, view, sizing, spec, tech, vcm, label)
       # from the rail to the pair's source, which sits one pair Vgs from vcm
       headroom ← :obj:`~circuitgenome.sizer.opamp.gmid.size.headroom.tail_headroom`\ (the pair, its Vgs, vcm, spec)
       **if** headroom ≥ the tail's Vdsat **then return** sizing, no warning, fits

       # the pair as sized, then at every table gm/Id that leaves the tail more room
       # (:obj:`model.resize <circuitgenome.sizer.devices.gmid_model.GmIdModel.resize>`);
       # a gm target is a minimum, so a pair in weaker inversion still meets it
       **for each** candidate for the pair **do**
           # the lowest gm/Id whose Vdsat fits the headroom with a little slack
           tail_gm_id ← :obj:`~circuitgenome.sizer.opamp.gmid.size.headroom._tail_gm_id_for_headroom`\ (model, tail, the candidate's headroom)
           **if** no gm/Id fits **then continue**
           # the tail's whole mirror group moves together: its current ratios hold
           repaired ← the pair at the candidate, the tail's mirror group at tail_gm_id
           **if** the re-sized tail's Vdsat fits the headroom **then return** repaired, no warning, fits
           remember the first such attempt
       # nothing fitted: the remembered attempt, or sizing as it came
       **return** it with an "insufficient saturation headroom" warning, does not fit

**Stage interface.**  The second stage's gate holds the first stage's output
at a voltage of its own choosing.  A cascode load only works while that
voltage is inside a window.  The synthesizer already drops the pairings no
sizing could fix (:ref:`compat-stage-interface`).  This step handles the ones
that depend on the sizes.

``opamp/gmid/size/stage_interface.py`` --
:mod:`circuitgenome.sizer.opamp.gmid.size.stage_interface`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.size.stage_interface.check_stage_interface`\ (sizing, plan, view, spec, tech)
       **if** :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.is_fully_differential`\ (view) **then**
           # there the CMFB sets the level: the gate voltage must match it
           **return** :obj:`~circuitgenome.sizer.opamp.gmid.size.stage_interface._check_fd_interface`\ (sizing, plan, view, spec, tech)
       # any other single-ended load has room to spare
       **if not** :obj:`~circuitgenome.sizer.opamp.physics.structure.recognition.has_cascode`\ (the load) **then return** sizing, feasible
       # the second stage's signal device: its gate is the node in question
       second ← :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.next_stage_signal_device`\ (view)

       # where the load's output leg stays saturated:
       # above its NMOS stack, below its PMOS stack
       window ← :obj:`~circuitgenome.sizer.network.stacks.stack_bound`\ (...) for each side
       # where the second stage's gate holds the node
       pin ← :obj:`~circuitgenome.sizer.opamp.gmid.size.stage_interface._pin_level`\ (second)
       **if** pin is inside the window by :obj:`~circuitgenome.sizer.opamp.gmid.size.stage_interface._MARGIN_V` **then return** sizing, feasible

       # repair: try other inversion levels, and take the first that fits
       mirrors ← :obj:`~circuitgenome.sizer.opamp.gmid.size.stage_interface._mirror_group_devs`\ (the load) on each side the pin is too close to
       **for each** mirror gm/Id: as sized, then every table value **do**
           # the second stage may only move where it still meets its gm target
           **for each** second-stage gm/Id: as sized, then every allowed table value **do**
               candidate ← sizing with those devices re-sized (:obj:`model.resize <circuitgenome.sizer.devices.gmid_model.GmIdModel.resize>`)
               **if** its pin is inside its window by the margin **then return** candidate, feasible
               remember the candidate with the most room
       # inside the window but short of the margin: keep it, and let SPICE decide
       **if** the best candidate's pin is inside its window **then return** it, feasible
       **return** sizing, a "stage interface cannot bias" warning, not feasible

**Resistors.**  Each kind of resistor is sized by the job it does.  A circuit
has only some of them.

``opamp/gmid/size/resistors.py`` -- :mod:`circuitgenome.sizer.opamp.gmid.size.resistors`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.size.resistors.size_resistors`\ (view, currents, sizing, plan, spec, intent)
       **if** the input pair has degeneration resistors **then**
           R ← intent.degeneration_factor / the pair's gm (:obj:`~circuitgenome.sizer.devices.device_model.SizedDevice`)
           # what is left of the pair's gm
           gm1_factor ← 1 / (1 + intent.degeneration_factor)
       **if** the tail is a resistor **then**
           # it drops the room from its rail to the pair's source,
           # one pair Vgs, as its sizing records it, from the input common mode
           room ← :obj:`~circuitgenome.sizer.opamp.gmid.size.headroom.tail_headroom`\ (the pair, its Vgs, spec.vcm, spec)
           # with no room it stays unsized: the bias check rejects the circuit
           **if** room > 0 **then**
               R ← room / spec.ibias
               # a resistor is a leaky current source
               gd_tail_override ← 1 / R
       **for each** bias-leg resistor **do**
           # the voltage the gates on its rail need; when that cannot be worked
           # out, a bias device's Vgs (:obj:`~circuitgenome.sizer.opamp.gmid.size.resistors._representative_bias_vgs`)
           level ← :obj:`~circuitgenome.sizer.opamp.gmid.size.resistors._bias_rail_target_v`\ (its rail, the devices it biases)
           R ← level / spec.ibias
       **if** the CMFB senses the outputs through resistors **then**
           R ← intent.cmfb_sense_r
           # they load the output
           gd_out_extra ← 1 / R
       **if** the compensation has a series resistor **and** a cap is planned **then**
           # the last gain stage
           gm_out ← :obj:`~circuitgenome.sizer.opamp.gmid.size.resistors._output_stage_gm`\ (view, sizing, model)
           # under some schemes' rules the output buffer's gate instead
           C ← spec.cl, **or** :obj:`~circuitgenome.sizer.opamp.gmid.size.resistors._output_buffer_cgs`\ (view, sizing, model)
           # the value that puts the compensation zero on the output pole
           R ← :obj:`~circuitgenome.sizer.opamp.physics.loop.compensation.nulling_resistor_ohm`\ (the cap beside it, C, gm_out)
       **return** the resistors, :obj:`~circuitgenome.sizer.opamp.gmid.size.resistors.MetricModifiers`\ (gm1_factor, gd_tail_override, gd_out_extra)

The three modifiers are how a resistor's side effect reaches the metrics:
``evaluate_circuit`` below passes them on.

**Bias levels.**  Two kinds of device in the bias generator set a voltage,
not a current ratio, so the geometry pass has no rule for them.

``opamp/gmid/size/bias_levels.py`` -- :mod:`circuitgenome.sizer.opamp.gmid.size.bias_levels`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.size.bias_levels.tune_bias_levels`\ (view, currents, sizing, plan, spec, tech)
       **if** the circuit has no bias generator **then return** sizing, no resistors, fits
       # a cascode's bias rail: its diode is re-sized to the Vgs of the cascodes it
       # biases, and the resistor under it carries their saturation floor
       :obj:`~circuitgenome.sizer.opamp.gmid.size.bias_levels._tune_cascode_legs`\ (bias generator, its consumers, sizing, plan, spec, tech)
       # the cascode in the PMOS-reference branch: it keeps that branch's mirror
       # at the drain voltage the master reference has; it runs in weak
       # inversion, from parallel fingers when wider than one device; returns
       # the mirror's planned Vds and Vdsat
       levels ← :obj:`~circuitgenome.sizer.opamp.gmid.size.bias_levels._tune_pref_cascode`\ (bias generator, sizing, plan, spec, tech)
       # single-ended only: a mirror with too little room above its Vdsat
       # may sit in triode, so the circuit cannot bias
       pref_fits ← :obj:`~circuitgenome.sizer.opamp.gmid.size.bias_levels._check_pref_mirrors`\ (levels, view)
       **return** the tuned sizing, the floor resistors, pref_fits

How much room the mirror needs, and why fully-differential circuits are not
checked, is explained in :doc:`../../theory/gmid_sizing_flow`, *Phase 4b*.

Refine
~~~~~~

*Now that the circuit is sized, was a target set too low?*

A compensation scheme gets at most one re-plan, picked by its rules row in
:data:`~circuitgenome.sizer.opamp.gmid.refine.REFINERS`:

* two-stage Miller: :func:`~circuitgenome.sizer.opamp.gmid.refine.two_stage.refine_two_stage`;
* reversed nested Miller: :func:`~circuitgenome.sizer.opamp.gmid.refine.rnmc.refine_rnmc`;
* nested Miller: none, its inner loop is planned from closed forms.

Each runs a loop of re-plans.  A re-plan reads the sized circuit's
small-signal model
(:func:`~circuitgenome.sizer.opamp.physics.extract.stage_chain.build_stage_chain`)
and returns a new plan plus a flag; the loop runs SIZE again when the flag
is set.

``opamp/gmid/refine/rnmc.py`` -- :mod:`circuitgenome.sizer.opamp.gmid.refine.rnmc`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.refine.rnmc.refine_rnmc`\ (view, currents, plan, sizing, feasible, spec, SIZE)
       hold_gm2 ← false
       **repeat at most** :obj:`~circuitgenome.sizer.opamp.gmid.refine.rnmc._PASSES` + 1 **times**
           new_plan, changed ← :obj:`~circuitgenome.sizer.opamp.gmid.refine.rnmc.refine_rnmc_plan`\ (view, currents, plan, sizing, spec, hold_gm2)
           **if not** changed **then return** new_plan, sizing, feasible
           new_sizing, new_feasible ← SIZE(new_plan)
           **if** feasible **and not** new_feasible **and not** hold_gm2 **then**
               # raising gm2 broke a bias that worked: go again with gm2 held,
               # so that Cc2 and gm3 do the damping
               hold_gm2 ← true; **continue**
           plan, sizing, feasible ← new_plan, new_sizing, new_feasible
       **return** plan, sizing, feasible

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.refine.rnmc.refine_rnmc_plan`\ (view, currents, plan, sizing, spec, hold_gm2)
       **if** both caps are not planned **then**
           **return** plan, unchanged
       # the gm, output resistance and node capacitance each stage really has
       chain ← :obj:`~circuitgenome.sizer.opamp.physics.extract.stage_chain.build_stage_chain`\ (view, sizing, plan, spec, currents)
       **if** chain has fewer than three working stages **then return** plan, unchanged
       # the third stage's device whose gate is the second stage's output
       third ← the first sized device of :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.third_stage_input_refs`\ (view)
       second ← :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.sized_signal_device`\ (view, sizing, the second-stage slots)

       # how far each knob may move
       gm2_max ← the gm2 it has **if** hold_gm2 **else** :obj:`model.gm_ceiling <circuitgenome.sizer.devices.gmid_model.GmIdModel.gm_ceiling>`\ (second)
       # or the gm3 it has, once an earlier pass has already lowered its target
       gm3_min ← the least gm the table gives the third stage at its current
       # the cascode on the second stage's signal device, when it has one
       second_stage ← :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.first_present_devices`\ (view, the second-stage slots)
       cascode ← :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.stage_cascode`\ (second, second_stage)
       # re-sizing a device changes its gate capacitance, and so the node it loads
       c1_of_gm2, c2_of_gm3 ← :obj:`~circuitgenome.sizer.opamp.gmid.refine.rnmc._node_cap_at`\ (second), _node_cap_at(third)
       # a wider second-stage device also loads the cascode's node, which lowers its pole
       pole2_of_gm2 ← :obj:`~circuitgenome.sizer.opamp.physics.extract.stage_chain.cascode_pole_of_gm`\ (second, cascode)
       amplifier ← :obj:`~circuitgenome.sizer.opamp.physics.loop.rnmc.RnmcAmplifier`\ (chain's stages, the caps, spec.cl, c1_of_gm2, c2_of_gm3, pole2_of_gm2)

       # raise gm2 first, then Cc2, and lower gm3 only as a last resort
       candidate ← :obj:`~circuitgenome.sizer.opamp.physics.loop.rnmc.stabilize_rnmc`\ (amplifier, gm2_max, gm3_min, the phase-margin target)
       changed ← candidate has a higher gm2, a larger Cc2 **or** a lower gm3
       new_plan ← plan with the second stage's gm target raised, Cc2 replaced,
                  the third-stage input device's gm target lowered,
                  and the advisories of :obj:`~circuitgenome.sizer.opamp.physics.loop.rnmc.candidate_advisories`
       **return** new_plan, changed

:doc:`../../theory/rnmc_search` walks through ``stabilize_rnmc`` itself.

``opamp/gmid/refine/two_stage.py`` -- :mod:`circuitgenome.sizer.opamp.gmid.refine.two_stage`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.refine.two_stage.refine_two_stage`\ (view, currents, plan, sizing, feasible, spec, SIZE)
       # raise gm1 and gm2 to what the open-loop model needs
       **repeat at most** :obj:`~circuitgenome.sizer.opamp.gmid.refine.two_stage._PASSES` **times**
           new_plan, changed ← :obj:`~circuitgenome.sizer.opamp.gmid.refine.two_stage.refine_two_stage_plan`\ (view, currents, plan, sizing, spec)
           **if not** changed **then stop**
           new_sizing, new_feasible ← SIZE(new_plan)
           # keep the sizing whose bias works
           **if** feasible **and not** new_feasible **then stop**
           plan, sizing, feasible ← new_plan, new_sizing, new_feasible
       **return** plan, sizing, feasible

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.refine.two_stage.refine_two_stage_plan`\ (view, currents, plan, sizing, spec)
       **if** no Miller cap is planned **then**
           **return** plan, unchanged
       second ← :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.sized_signal_device`\ (view, sizing, the second-stage slots)
       chain ← :obj:`~circuitgenome.sizer.opamp.physics.extract.stage_chain.build_stage_chain`\ (view, sizing, plan, spec, currents)
       **if** chain is not two stages **then return** plan, unchanged

       # a stronger second stage is a wider one, and its gate loads the first
       # stage's output: that node's capacitance with the second stage re-sized for gm2
       c1_at(gm2) ← :obj:`~circuitgenome.sizer.devices.device_model.node_cap_at`\ (model, second, the node's capacitance now, its gate capacitance)
       pair ← :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.sized_signal_device`\ (view, sizing, the input pair)
       # what the widest single device gives
       gm1_max ← :obj:`~circuitgenome.sizer.devices.device_model.widest_gm`\ (the input pair)
       # the weak-inversion limit
       gm2_max ← :obj:`model.gm_ceiling <circuitgenome.sizer.devices.gmid_model.GmIdModel.gm_ceiling>`\ (second)
       gm1, gm2 ← :obj:`~circuitgenome.sizer.opamp.physics.refine.two_stage.two_stage_replan`\ (chain, spec, c1_at, gm1_max, gm2_max)
       **if** neither needs a raise **then return** plan, unchanged
       gm_targets, raised ← :obj:`~circuitgenome.sizer.opamp.physics.refine.two_stage.raise_two_stage_gm`\ (plan.gm_targets, view, gm1, gm2)
       # a raised second stage may be built wider than one device, from fingers
       **return** plan with gm_targets and the raised devices added to wide_refs; changed

The search itself is shared with the square-law sizer.

``opamp/physics/refine/two_stage.py`` --
:mod:`circuitgenome.sizer.opamp.physics.refine.two_stage`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.physics.refine.two_stage.two_stage_replan`\ (chain, spec, c1_at, gm1_max, gm2_max)
       **if** chain is not two stages with a Miller cap **then return** none, none
       # the GBW and phase margin the open-loop model reads with these two gm
       loop(gm1, gm2) ← :obj:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.open_loop_gbw_pm`\ (chain with gm1, gm2 and c1_at(gm2))
       # found by bisection
       least(lo, hi, ok) ← the smallest value from lo to hi that passes ok; none if hi fails

       gm1, gm2 ← the chain's own
       # GBW first: a stronger input pair moves the crossing up
       **if** loop(gm1, gm2) is under the GBW target **then**
           gm1 ← least(gm1, gm1_max, loop meets the GBW target with _GBW_AIM to spare)
       # then phase margin at that gm1: a stronger second stage moves the output pole out
       **if** loop(gm1, gm2) is under the phase-margin target **then**
           gm2 ← least(gm2, gm2_max, loop meets that target with _PM_AIM_DEG to spare)
       # none for one that needs no raise, or that no value up to its maximum fixes
       **return** the raised gm1, the raised gm2

Evaluate
~~~~~~~~

*What will the sized circuit deliver, and by how much does it clear each
spec?*

``opamp/gmid/evaluate.py`` -- :mod:`circuitgenome.sizer.opamp.gmid.evaluate`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.gmid.evaluate.evaluate_circuit`\ (view, currents, plan, sizing, modifiers, spec, resistors)
       # EXTRACT: per stage its gm, output resistance, current and node capacitance,
       # with the first stage's devices read at their own bias voltages
       chain ← :obj:`~circuitgenome.sizer.opamp.physics.extract.stage_chain.build_stage_chain`\ (view, sizing, plan, spec, currents, resistors, modifiers)
       # a resistor load that cannot turn the next stage on leaves no working point
       railed, notes ← :obj:`~circuitgenome.sizer.opamp.gmid.evaluate._resistor_load_bias`\ (view, currents, sizing, spec)
       # the gain-derived metrics are left out when railed
       metrics, margins ←
           :obj:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.evaluate_sizing`\ (view, sizing, plan, spec, chain, currents, resistors,
                           bias_aware = true, modifiers, **not** railed)
       **return** metrics, margins, notes

The rest is shared by both sizers.  The arguments after ``chain`` are the
ones only the gm/Id sizer sets, apart from the load resistors' conductance.

``opamp/physics/evaluate/metrics.py`` -- :mod:`circuitgenome.sizer.opamp.physics.evaluate.metrics`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.evaluate_sizing`\ (view, sizing, model, spec, chain, gd_load_r, resistors,
                           bias_aware, gd_tail_override, gain_measurable)
       # EXTRACT, the readings off the sized circuit beyond its chain
       supply ← :obj:`~circuitgenome.sizer.opamp.physics.extract.supply.vdd_supply_currents`\ (view, sizing)
       headroom ← :obj:`~circuitgenome.sizer.opamp.physics.extract.swing.output_swing_headroom`\ (view, sizing, model, spec)
       cmrr, psrr ← :obj:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.rejection_db`\ (view, sizing, model, spec, chain, gd_load_r, resistors,
                                bias_aware, gd_tail_override)

       # EVALUATE: gain, GBW, phase margin, slew rate, power, swing, CMRR and PSRR,
       # with a margin for each one the spec constrains
       **return** :obj:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.evaluate_metrics`\ (chain, spec, supply, headroom, (cmrr, psrr), gain_measurable)

:doc:`../../theory/open_loop_model` explains how GBW and phase margin are
read off the chain.

----

A CMRR target
-------------

*How is a target met when no formula gives it before the circuit is sized?*

On a single-ended amplifier whose load is not a telescopic cascode, the
predicted CMRR comes from a DC solve of the whole sized circuit.  It cannot
be turned into a gm target up front, so both pipelines wrap their
``_size_planned`` in this loop.

``opamp/physics/refine/cmrr.py`` -- :mod:`circuitgenome.sizer.opamp.physics.refine.cmrr`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.physics.refine.cmrr.lift_nodal_cmrr`\ (size, view, model, spec)
       # the first sizing takes no CMRR floor
       best ← size(0)
       **repeat at most** _CMRR_PASSES **times**
           **if** best reports no CMRR **or** its CMRR meets the target **then stop**
           pair ← :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.sized_signal_device`\ (view, best's sizing, the input pair)
           # the gm the pair has, and the most one device can give
           gm1 ← :obj:`~circuitgenome.sizer.devices.device_model.clamped_gm`\ (model, pair as sized in best)
           gm1_max ← :obj:`~circuitgenome.sizer.devices.device_model.widest_gm`\ (model, pair as sized in best)
           **if** gm1 ≥ gm1_max **then stop**
           # CMRR is roughly proportional to gm1, so raise gm1 by the shortfall
           trial ← size(min(gm1 × the shortfall as a ratio, gm1_max))
           # keep a re-size only if CMRR went up, the bias held,
           # and no other spec got worse
           **if not** :obj:`~circuitgenome.sizer.opamp.physics.refine.cmrr._lifts_cmrr`\ (trial, best) **then stop**
           best ← trial
       **return** best

A target that stays out of reach is not an error.  It shows as a negative
``cmrr_db`` margin on the result.

----

The square-law pipeline
-----------------------

*What changes when there is no table to read a width from?*

``opamp/square_law/pipeline.py`` -- :mod:`circuitgenome.sizer.opamp.square_law.pipeline`

The built-in ``generic`` technology has formulas, not a table.  The phases
are the same and so are the physics calls.  Only SIZE is different: instead
of a forward pass with repairs, one integer program picks every width and
length together.

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.square_law.pipeline.size_square_law`\ (circuit, topology, tech, spec, time_limit)
       # STRUCTURE
       view ← :obj:`~circuitgenome.sizer.opamp.physics.structure.circuit_view.analyze_circuit`\ (circuit, topology)
       # PLAN, first half: the gm/Id pipeline's step, with no turn-on voltage
       currents ← :obj:`~circuitgenome.sizer.opamp.physics.plan.currents.assign_currents`\ (view, spec, tech)
       model ← :obj:`~circuitgenome.sizer.devices.square_law_model.SquareLawModel`\ (tech)

       **if** spec has no CMRR target **or not** :obj:`~circuitgenome.sizer.opamp.physics.extract.rejection.reports_nodal_rejection`\ (view) **then**
           **return** :obj:`~circuitgenome.sizer.opamp.square_law.pipeline._size_planned`\ (view, currents, model, tech, spec, time_limit)
       **return** :obj:`~circuitgenome.sizer.opamp.physics.refine.cmrr.lift_nodal_cmrr`\ (size, view, model, spec)
           **where** size(gm1) = _size_planned(..., cmrr_gm1 = gm1)

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.square_law.pipeline._size_planned`\ (view, currents, model, tech, spec, time_limit, cmrr_gm1)
       # PLAN, second half: the call the gm/Id pipeline makes,
       # here with the inner-pair search run on the estimates
       requirements ←
           :obj:`~circuitgenome.sizer.opamp.physics.plan.requirements.compute_requirements`\ (view, tech, spec, model, currents,
                                view.compensation, search_on_estimates = true, cmrr_gm1)
       warnings ← requirements.warnings + :obj:`~circuitgenome.sizer.opamp.physics.structure.circuit_view.adoption_warnings`\ (view)
       capacitors ← :obj:`~circuitgenome.sizer.opamp.physics.plan.passives.size_compensation_caps`\ (view, requirements)

       # SIZE: one integer program for every W and L
       **procedure** SOLVE(gm_targets)
           program ← :obj:`~circuitgenome.sizer.opamp.square_law.constraints.build_model`\ (view, currents, gm_targets, requirements, tech)
           run the CP-SAT solver on program for at most time_limit
           **if** it finds no assignment **then return** its status, none
           # Vgs and Vdsat from the formulas
           **return** its status, per device: :obj:`~circuitgenome.sizer.devices.device_model.sized_transistor`\ (model, device, W, L, current)

       gm_targets ← requirements.gm_targets
       status, sizing ← SOLVE(gm_targets)
       **if** sizing is none **then**
           # the targets do not fit the grid, or the time ran out
           **return** :obj:`~circuitgenome.sizer.models.SizingResult`\ (no transistors, no metrics, status, warnings)

       # EXTRACT
       chain ← :obj:`~circuitgenome.sizer.opamp.physics.extract.stage_chain.build_stage_chain`\ (view, sizing, model, spec, requirements, currents)

       # REFINE, two-stage only: the gm/Id pipeline's search, then solve again
       **repeat at most** :obj:`~circuitgenome.sizer.opamp.square_law.pipeline._TWO_STAGE_PASSES` **times**
           # the signal devices of the second stage and the input pair
           second, pair ← :obj:`~circuitgenome.sizer.opamp.physics.structure.conventions.sized_signal_device`\ (view, sizing, the stage's slots) for each
           **if** either is missing **or** chain is not two stages **then stop**
           # square law: a device's width, and so its gate, grows as its gm squared
           c1_at(gm2) ← the first-stage node's capacitance with the second stage at gm2
           gm1_max, gm2_max ← :obj:`~circuitgenome.sizer.devices.device_model.widest_gm`\ (pair), widest_gm(second)
           gm1, gm2 ← :obj:`~circuitgenome.sizer.opamp.physics.refine.two_stage.two_stage_replan`\ (chain, spec, c1_at, gm1_max, gm2_max)
           **if** neither needs a raise **then stop**
           gm_targets ← :obj:`~circuitgenome.sizer.opamp.physics.refine.two_stage.raise_two_stage_gm`\ (gm_targets, view, gm1, gm2)
           new_status, new_sizing ← SOLVE(gm_targets)
           # keep the last sizing that solved
           **if** new_sizing is none **then stop**
           status, sizing ← new_status, new_sizing
           chain ← build_stage_chain of the new sizing

       # EXTRACT and EVALUATE: the call the gm/Id pipeline makes, with only
       # the load resistors' conductance set
       metrics, margins ← :obj:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.evaluate_sizing`\ (view, sizing, model, spec, chain, currents)
       measurable ← :obj:`~circuitgenome.sizer.opamp.physics.evaluate.closed_forms.open_loop_gain_measurable`\ (metrics)
       **return** SizingResult(sizing, currents.load_resistors, capacitors, metrics, margins,
                           status, measurable, warnings)

There is no bias check and no bias repair on this path: ``bias_feasible``
stays ``True``, and the SPICE check below is the only bias verdict.

The integer program is the whole of SIZE here.  Each constraint is one rule
the gm/Id sizer applies as a step: a gm target, a swing limit, a matched pair,
a mirror ratio.

``opamp/square_law/constraints.py`` --
:mod:`circuitgenome.sizer.opamp.square_law.constraints`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.square_law.constraints.build_model`\ (view, ids, gm_targets, vdsat_limits, tech)
       # unknowns: W and L of every transistor, as whole numbers of grid steps
       # between the technology's smallest and largest
       # the square law makes the first two rules straight lines in W and L;
       # :obj:`~circuitgenome.sizer.opamp.square_law.constraints._coeff` scales their coefficients to whole numbers
       **for each** device with a gm target:    its gm ≥ the target
       **for each** device with a Vdsat limit:  its Vdsat ≤ the limit
       # matched: same slot, type and current, or the two halves of a differential stage
       **for each** set of :obj:`~circuitgenome.sizer.opamp.physics.plan.matching.matched_groups`\ (view, ids):  the same W and the same L
       **for each** output of :obj:`~circuitgenome.sizer.opamp.physics.plan.matching.mirror_ratios`\ (view, ids):  the reference's L; W in the ratio of the currents
       minimise the sum of every W
       **return** the program and its unknowns

:doc:`../../theory/sizing_flow` derives the two inequalities and works one
example by hand.

----

The SPICE check
---------------

*Does the sized circuit do in ngspice what the sizer predicted?*

Neither pipeline runs a simulator.  A caller that wants the result checked,
such as the CLI or the :doc:`designer <../../modules/designer>`, passes it
on.  The bias verdict comes first, because a circuit that does not bias has
no metrics worth measuring.

``opamp/verify/op.py`` -- :mod:`circuitgenome.sizer.opamp.verify.op`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.verify.op.check_bias_soundness`\ (netlist, result, tech, spec)
       # no simulator, no verdict: this check only ever turns a pass into a fail
       **if not** :obj:`~circuitgenome.sizer.spice.ngspice.ngspice_available`\ () **then return** sound
       # the DC operating point; a single-ended amplifier is put in unity feedback
       op ← :obj:`~circuitgenome.sizer.opamp.verify.op._read_op`\ (netlist, result, tech, spec)
       **if** there is no operating point **then**
           **return** not sound: it railed, or did not converge

       # read from the netlist's ports (:obj:`~circuitgenome.sizer.spice.netlist.parse_subckt`, :obj:`~circuitgenome.sizer.opamp.verify.rig._Topo`)
       **if** the circuit is fully differential **then**
           # kick the outputs and watch whether they settle
           ring ← :obj:`~circuitgenome.sizer.opamp.verify.op._fd_ringing`\ (netlist, result, tech, spec)
           **if** they keep ringing **then return** not sound: a loop is unstable
           **return** sound

       triode, starved ← :obj:`~circuitgenome.sizer.opamp.verify.op._op_bias_problems`\ (op)
       **if** a device is starved of current or out of saturation **then**
           **return** not sound, naming the devices
       **return** sound

Then one testbench per metric.

``opamp/verify/simulate.py`` -- :mod:`circuitgenome.sizer.opamp.verify.simulate`

.. parsed-literal::

   **procedure** :obj:`~circuitgenome.sizer.opamp.verify.simulate.simulate_metrics`\ (netlist, result, tech, spec, corner)
       name, ports, body ← :obj:`~circuitgenome.sizer.spice.netlist.parse_subckt`\ (netlist)
       # a transistor the result has no size for is noted, not fatal
       unsized ← :obj:`~circuitgenome.sizer.spice.netlist.unsized_mos_refs`\ (body, result)
       # the sizer's W, L, R and C written into the netlist
       body ← :obj:`~circuitgenome.sizer.spice.netlist.inject_sizes`\ (body, result)
       # the device under test, with the technology's model cards
       dut ← :obj:`~circuitgenome.sizer.spice.netlist.dut`\ (tech, name, body, corner)
       # which port is which, and whether the circuit is fully differential
       topo ← :obj:`~circuitgenome.sizer.opamp.verify.rig._Topo`\ (ports)
       # what every bench is handed: the DUT, and the spec's supply, bias current, load and common mode
       bench ← :obj:`~circuitgenome.sizer.opamp.verify.rig.Bench`\ (dut, topo, spec)

       # every bench runs on its own:
       # one that fails leaves its metric empty and adds a note
       power ← :obj:`~circuitgenome.sizer.opamp.verify.benches.power._measure_power`\ (bench)
       gain, GBW, phase margin, polarity ← :obj:`~circuitgenome.sizer.opamp.verify.benches.ac._measure_ac`\ (bench)
       **if** the AC sweep could not be read **then**
           add :obj:`~circuitgenome.sizer.opamp.verify.op._bias_diagnostic`\ (netlist, result, tech, spec) to the notes
       slew rate ← :obj:`~circuitgenome.sizer.opamp.verify.benches.slew._measure_sr`\ (bench, polarity)
       swing max, swing min ← :obj:`~circuitgenome.sizer.opamp.verify.benches.swing._measure_swing`\ (bench, polarity)

       # CMRR and PSRR are ratios to the differential gain,
       # so they need a clean AC reading
       **if** the AC reading is clean **then**
           **if** topo is fully differential **then**
               # a perfectly matched circuit rejects everything, so measure
               # under the PDK's device mismatch and keep the worst of several
               # random draws; skipped on a technology with no mismatch model
               CMRR, PSRR ← :obj:`~circuitgenome.sizer.opamp.verify.benches.rejection._measure_fd_rejection`\ (bench, the dut under each draw, polarity)
           **else**
               CMRR ← :obj:`~circuitgenome.sizer.opamp.verify.benches.rejection._measure_cmrr`\ (bench, polarity, gain)
               PSRR ← :obj:`~circuitgenome.sizer.opamp.verify.benches.rejection._measure_psrr`\ (bench, polarity, gain)
       **return** the metrics, none for one not measured, and the notes

The keys of the returned metrics are the ones the sizer predicts, so a
prediction and its measurement compare key by key.  :doc:`../../prediction_error`
shows how far apart they land.

----

Steps this page does not expand
-------------------------------

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Step
     - Where it is explained
   * - :func:`~circuitgenome.sizer.opamp.physics.plan.currents.assign_ids`,
       :func:`~circuitgenome.sizer.opamp.physics.plan.passives.size_load_resistors`
     - :doc:`../../theory/gmid_sizing_flow`, *Phase 2*
   * - :func:`~circuitgenome.sizer.opamp.physics.extract.stage_chain.build_stage_chain`,
       :func:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.evaluate_metrics`
     - :doc:`../../theory/open_loop_model`
   * - :func:`~circuitgenome.sizer.opamp.physics.loop.rnmc.stabilize_rnmc`
     - :doc:`../../theory/rnmc_search` and :doc:`../../theory/rnmc_stability`
   * - :func:`~circuitgenome.sizer.opamp.physics.extract.swing.check_follower_swing`,
       :func:`~circuitgenome.sizer.opamp.physics.extract.swing.check_cmfb_sense_swing`
     - :doc:`../../theory/gmid_sizing_flow`, *Phase 4b*
   * - the choice of gm/Id and length per block
     - :doc:`../../theory/gmid_sizing_flow`, *Design intent hierarchy*

----

Reference
---------

Every name linked above leads to its entry on the page of its module:
:doc:`opamp/sizer`, :doc:`opamp/gmid`, :doc:`opamp/square_law`,
:doc:`opamp/physics` and :doc:`opamp/verify`, and for the general toolbox they
stand on, :doc:`devices` and :doc:`spice`.  The helpers whose names start
with an underscore are listed there too.

Scope
-----

This page covers the two sizing pipelines and the SPICE check, one level
below their entry points.  A block says which calls a function makes and
what it decides between them.  It gives no formulas, and it names a tuning
constant instead of quoting its value: those are in the code and on the
theory pages, and each has one place to change.

``tests/test_sizer_pseudocode.py`` checks every block against its function:
each linked call is one the function makes, the calls are in the function's
order, and no public function of the sizer that it calls is left out.  The
words between the calls are prose, and the docstring of each function is the
full description.
