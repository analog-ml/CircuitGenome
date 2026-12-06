The RNMC Stability Search
=========================

*What does the sizer's reversed-nested-Miller (RNMC) search do, step by step,
and why does the sizer need it?*

This page walks through :mod:`circuitgenome.sizer.opamp.physics.loop.rnmc`, and through
its main function,
:func:`~circuitgenome.sizer.opamp.physics.loop.rnmc.stabilize_rnmc`, one step at a time,
with the code of each step and two runs traced on test fixtures.  Three pages
explain the ideas it stands on:

* :doc:`rnmc_stability`: what the damping :math:`\zeta` of a pole pair is,
  and why the phase margin alone is not enough for RNMC;
* :doc:`compensation_design_rules`: the closed-form second-stage floor the
  search starts from;
* :doc:`open_loop_model`: the model that scores every candidate the search
  tries.

The page uses three analogies: a transistor is a valve, a capacitor is a
bucket, and the inner pole pair is a car's suspension.

----

What it is for
--------------

Its main purpose is to **stop a three-stage RNMC amplifier from oscillating,
while giving up as little DC gain as possible.**

The rest of the sizer cares about gain, so it makes the third stage strong
(high :math:`g_{m3}`) and leaves the second stage weak (low :math:`g_{m2}`).
For RNMC that combination is dangerous.  Its two fast internal poles act like
a car's suspension, and once the third stage overpowers the second,

.. math::

   g_{m3} > g_{m2}\,\bigl(1 + C_L/C_{c1}\bigr),

every bounce gets bigger and the amplifier oscillates instead of amplifying.
SPICE caught exactly this on a sized PTM45 fully-differential design before
the method existed.  The frozen fixture came out at :math:`g_{m2} \approx`
0.23 mS and :math:`g_{m3} \approx` 1.73 mS, so :math:`g_{m3} \approx 7.5\,
g_{m2}` where the rule allows :math:`5\,g_{m2}`.  The AC bench reported a
right-half-plane response and the settling check saw a rail-to-rail
oscillation, which is why
`PR #249 <https://github.com/analog-ml/CircuitGenome/pull/249>`_ added the
search.

``stabilize_rnmc`` is the repair step that runs after the gain-focused sizing:

1. It checks whether the amplifier is stable: damping ≥ 0.7, and the phase
   margin meets the spec.
2. If not, it retunes three knobs in order of cost:

   * raise :math:`g_{m2}` (cheap),
   * then raise :math:`C_{c2}` (doesn't cost gain),
   * and only as a last resort lower :math:`g_{m3}`, which costs DC gain.

3. It returns the first setting that works.  If none works, it returns the
   closest one, and the sizer warns the user.

----

The picture
-----------

Think of a mechanic with three knobs and a test bench.  The test bench is the
open-loop model
(:class:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse`),
and it reads two gauges:

* **damping**: how well the suspension settles; it must reach
  ``DAMPING_TARGET`` = 0.7, where it settles with barely any overshoot (about
  5 %);
* **phase margin**: how far the loop is from oscillating; it must meet the
  spec.

Each knob has a price, so the mechanic tries them cheapest first:

.. list-table::
   :header-rows: 1
   :widths: 12 14 56 18

   * - Knob
     - Direction
     - What it costs
     - Tried
   * - :math:`g_{m2}`
     - up
     - A wider second-stage valve, whose bigger gate loads the first-stage
       output.  It has a ceiling: past it the valve cannot get any stronger.
     - first
   * - :math:`C_{c2}`
     - up
     - A bigger cap, never larger than :math:`C_{c1}`.  It often costs phase
       margin (run B below shows it).
     - second
   * - :math:`g_{m3}`
     - down
     - **DC gain**, the thing the amplifier exists for.
     - last

The model and the search are kept apart on purpose.
:mod:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response` is the calculator:
given a fully described circuit it returns GBW, phase margin and damping, for
any compensation scheme, and makes no sizing decisions.
:mod:`~circuitgenome.sizer.opamp.physics.loop.rnmc` is the mechanic using the
calculator, for one scheme.  The two-stage search is split the same way: it
lives in :func:`~circuitgenome.sizer.opamp.physics.refine.two_stage.two_stage_replan`, not in
the model.

Where it runs
~~~~~~~~~~~~~

.. code-block:: text

   square-law sizer   compute_requirements ─► stabilize_rnmc               (on estimates)
   gm/Id sizer        geometry ─► refine_rnmc ─► refine_rnmc_plan ─► stabilize_rnmc ─► re-size if changed
   both               evaluate_metrics ─► REVERSED_NESTED_MILLER.solve     (reported GBW and PM)

   stabilize_rnmc ─► score ─► REVERSED_NESTED_MILLER.solve ─► OpenLoopResponse

* The square-law sizer runs the search inside
  :func:`~circuitgenome.sizer.opamp.physics.plan.requirements.compute_requirements`, on
  estimated values, before any transistor has a size.  The RNMC rules row
  asks for it
  (:attr:`~circuitgenome.sizer.opamp.physics.loop.compensation.CompensationRules.inner_pair_search`).
* The gm/Id sizer runs it after geometry instead, in
  :func:`~circuitgenome.sizer.opamp.gmid.refine.rnmc.refine_rnmc_plan`, on the
  sized circuit's real values; its ``compute_requirements`` call passes
  ``search_on_estimates=False``.  Geometry moves the gms: the DC-bias repair can
  push the input pair's gm far from the estimate, so a search on estimates
  alone would be judging the wrong amplifier.
* The reported metrics read the same model the same way, through the RNMC
  compensation rules
  (:data:`~circuitgenome.sizer.opamp.physics.loop.compensation.REVERSED_NESTED_MILLER`,
  :meth:`~circuitgenome.sizer.opamp.physics.loop.compensation.CompensationRules.solve`),
  so the phase margin the sizer reports is the one the search aimed for.

----

What is in ``rnmc.py``
----------------------

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Name
     - What it is
   * - ``DAMPING_TARGET``, ``DAMPING_FLOOR``
     - The damping the search aims for (0.7), and the lowest it accepts when
       nothing reaches 0.7 (0.5: the pair still settles, with about 16 %
       overshoot).
   * - ``_CC2_STEPS``, ``_GM2_STEP``, ``_GM3_STEP``, ``_GM3_MAX_STEPS``
     - How far each knob moves per step (below).
   * - :class:`~circuitgenome.sizer.opamp.physics.loop.rnmc.RnmcAmplifier`
     - The amplifier the search starts from: an
       :class:`~circuitgenome.sizer.opamp.physics.loop.compensation.Amplifier` (its three
       stages, each a ``(gm, g, c)`` record: how strongly the valve reacts,
       how much it leaks, the bucket on its output; the two compensation caps
       as ``caps_f``; the load, an optional mirror pole and output buffer, and
       which caps carry a series resistor in each half), plus two rules for
       how the buckets change with :math:`g_{m2}` and :math:`g_{m3}`.
   * - :class:`~circuitgenome.sizer.opamp.physics.loop.rnmc.RnmcCandidate`
     - One setting of the three knobs and its score: ``gm2``, ``cc2_f``,
       ``gm3``, ``damping``, ``phase_margin_deg`` and ``meets_targets``.  A
       phase margin of ``None`` means the gain never reaches 0 dB; ``0.0``
       means the loop is unstable.
   * - :func:`~circuitgenome.sizer.opamp.physics.loop.rnmc.stabilize_rnmc`
     - The search.
   * - :func:`~circuitgenome.sizer.opamp.physics.loop.rnmc.candidate_advisories`
     - Up to two plain-language advisories, each in a slot of its own:
       third-stage gm capped (DC gain is lower), and targets not met.
       :func:`~circuitgenome.sizer.opamp.physics.loop.rnmc.candidate_warnings`
       returns the ones that apply as a list.

The search solves every candidate with the RNMC compensation rules
(:data:`~circuitgenome.sizer.opamp.physics.loop.compensation.REVERSED_NESTED_MILLER` in
``compensation.py``), the same ones the reported metrics use, so the phase
margin it scores is the one reported.  The halves of a fully-differential
amplifier can put a series resistor on different caps.  The rules build both
halves into one network, coupled by the CMFB, as the two-stage and
nested-Miller schemes do.  The damping is read on the same network without
the CMFB.  There the halves share no node, so its poles are each half's
poles, and one ringing half still fails the search.  With the CMFB the loop's
own poles join them, and those are not the pair the damping target is for
(see *Things worth knowing*).  Each resistor is the one ``size_resistors``
puts in the netlist.

Why the buckets move with the knobs
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

To get more gm out of a valve, the sizer widens it, and a wider valve has a
bigger gate.  That gate is a bucket on the node that drives it.  The second
stage's gate sits on the first stage's output, and the third stage's gate sits
on the second stage's output.  So raising :math:`g_{m2}` adds capacitance on
the first-stage output, and changing :math:`g_{m3}` changes the capacitance on
the second-stage output.  ``RnmcAmplifier.c1_of_gm2`` and ``c2_of_gm3`` tell
the search by how much.  The gm/Id sizer passes the exact rule from its lookup
table; the square-law sizer passes none, so the first bucket stays fixed and
the second scales in proportion to :math:`g_{m3}`.

----

``stabilize_rnmc``, step by step
--------------------------------

The search takes the amplifier and three limits:

* ``gm2_max``: the strongest the second stage can be made;
* ``gm3_min``: the weakest the third stage may be made;
* ``phase_margin_min_deg``: the phase-margin spec, ``None`` for "just
  positive".

How far each knob moves per step is set at the top of the module:

.. literalinclude:: ../../circuitgenome/sizer/opamp/physics/loop/rnmc.py
   :language: python
   :start-at: #: Target damping
   :end-at: _GM2_STEP = 1.15
   :lineno-match:

The code below is included from ``rnmc.py``, so it is always the current code,
and the line numbers are the file's.  The numbers quoted with each step come
from run B, traced in `Two runs on the test fixtures`_.

Step 1: Read the spec and unpack the stages
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: ../../circuitgenome/sizer/opamp/physics/loop/rnmc.py
   :language: python
   :start-at: pm_target = phase_margin_min_deg
   :end-at: first, second, third = amplifier.stages
   :dedent: 4
   :lineno-match:

Without a phase-margin spec the target is 0°, meaning "just don't oscillate".
The two caps and the three stages are named for the rest of the function.

*Run B:* the target is 60°, and the stages start at :math:`g_m` = 169 µS,
0.23 mS and 1.73 mS.

Step 2: A helper for the bucket that moves with gm3
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: ../../circuitgenome/sizer/opamp/physics/loop/rnmc.py
   :language: python
   :start-at: def c2_at(gm3: float)
   :end-at: return second.c * gm3 / third.gm
   :dedent: 4
   :lineno-match:

The capacitance on the second-stage output for a given :math:`g_{m3}`, from
the caller's rule when there is one, else in proportion to :math:`g_{m3}`.

*Run B:* there is no rule, so at :math:`g_{m3}` = 0.471 mS the bucket shrinks
from 160 fF to 160 fF × 0.471 / 1.73 ≈ 44 fF.

Step 3: A helper that scores one setting
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: ../../circuitgenome/sizer/opamp/physics/loop/rnmc.py
   :language: python
   :start-at: def score(gm2: float
   :end-at: return RnmcCandidate(gm2, cc2_f, gm3, damping, pm, meets_targets)
   :dedent: 4
   :lineno-match:

This is one run on the test bench:

1. ``c1_f``: the bucket on the first-stage output, for this :math:`g_{m2}`.
2. ``trial``: the amplifier with these knob values.  ``replace`` and
   ``_replace`` copy a record with some fields changed, so the starting
   amplifier is not modified.
3. ``damping``: solve the circuit without the CMFB (``cmfb=None``) and keep
   its least damped pole pair, which is the less damped half's.
4. ``pm``: solve the circuit the way the metrics read it, both halves
   coupled by the CMFB.  It is ``None`` if the gain never reaches 0 dB.
5. ``meets_targets``: damping ≥ 0.7 and the phase margin meets the target.
   The ``1e-9`` absorbs rounding, so a damping of 0.6999999999 counts as 0.7.

Step 4: If it is already stable, stop
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: ../../circuitgenome/sizer/opamp/physics/loop/rnmc.py
   :language: python
   :start-at: start = score(second.gm
   :end-at: return start
   :dedent: 4
   :lineno-match:

The amplifier is scored exactly as it came in.  If it passes, it comes back
unchanged: there is nothing to fix.

*Run B:* damping −0.08 and phase margin 0°.  The pair is in the right half
plane, so the search goes on.

Step 5: List the values each knob will try
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: ../../circuitgenome/sizer/opamp/physics/loop/rnmc.py
   :language: python
   :start-at: cc2_steps = list(
   :end-at: gm3_steps.append(
   :dedent: 4
   :lineno-match:

* :math:`C_{c2}` grows by ×1, 1.5, 2, 3 and 4, never above :math:`C_{c1}`.
  ``dict.fromkeys`` drops the duplicates when several steps hit that cap, and
  keeps the order.
* :math:`g_{m3}` shrinks 15 % per step.  It stops at ``gm3_min`` (the last
  step is clamped to it), with at most 21 entries.

*Run B:*

* :math:`C_{c2}`: 0.125, 0.1875, 0.25, 0.375 and 0.5 pF (the last equals
  :math:`C_{c1}`);
* :math:`g_{m3}`: 1.73, 1.47, 1.25, 1.06, 0.903, 0.768, 0.652, 0.555, 0.471
  and **0.450** mS (the last is clamped to ``gm3_min``).

Step 6: Search, cheapest knob first
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: ../../circuitgenome/sizer/opamp/physics/loop/rnmc.py
   :language: python
   :start-at: tried = [start]
   :end-at: gm2 = min(gm2 * _GM2_STEP, gm2_max)
   :dedent: 4
   :lineno-match:

The nesting is the priority order:

.. code-block:: text

   for gm3 ...          outer: the most expensive knob, changes least often
       for cc2 ...      middle
           gm2 climbs   inner: the cheapest knob, changes most often
               the first setting that passes is returned

Every :math:`g_{m2}` is tried before :math:`C_{c2}` moves, and every
:math:`C_{c2}` before :math:`g_{m3}` drops.

* **Where gm2 starts.**  ``floor`` is the textbook formula
  (:func:`~circuitgenome.sizer.opamp.physics.loop.compensation.rnmc_min_gm2_for_damping`)
  for the :math:`g_{m2}` that would reach damping 0.7 on an idealized
  circuit.  Starting there skips values that are hopeless anyway, and
  ``max(second.gm, floor)`` never lowers :math:`g_{m2}`.  Behind an output
  buffer the formula does not apply, so the climb starts from the current
  :math:`g_{m2}`.
* **Start above the ceiling.**  The start is capped at ``gm2_max``, so the
  ceiling is scored once, and returned if it passes.  The formula leaves out
  the leaks, the first-stage parasitic, the mirror pole and the series
  resistors, which the full model counts, so it can ask for more than the
  ceiling when the ceiling already passes
  (`issue #314 <https://github.com/analog-ml/CircuitGenome/issues/314>`_).
* **Normal climb.**  :math:`g_{m2}` rises 15 % per step, the last step clamped
  exactly to the ceiling.  The first setting that passes is returned at once.

Every setting scored is kept in ``tried``, for step 7.

*Run B:* at :math:`g_{m3}` = 1.73 mS the formula asks for 6.49 mS with the
starting :math:`C_{c2}`, far above the 0.9 mS ceiling, and for more than the
ceiling at every larger :math:`C_{c2}` too, so each :math:`C_{c2}` is scored
once at the ceiling.  At
:math:`g_{m3}` = 1.06 mS and :math:`C_{c2}` = 0.5 pF it asks for 0.85 mS, so
the climb scores 0.85 mS, then 0.90 mS.  Nothing passes in 127 scored
settings.

Step 7: Nothing passed, so pick the best near-miss
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. literalinclude:: ../../circuitgenome/sizer/opamp/physics/loop/rnmc.py
   :language: python
   :start-at: usable = [c for c in tried
   :end-at: return max(tried, key=lambda c: c.damping)
   :dedent: 4
   :lineno-match:

Three tiers, in order:

1. Among the settings that at least settle (damping ≥ ``DAMPING_FLOOR``,
   0.5), the best-damped one that meets the phase-margin spec.  The phase
   margin counts first because SPICE checks it, while damping 0.7 is a rule of
   thumb.
2. Else, among those, the one with the highest phase margin.
3. Else, the best-damped setting of all.

The result has ``meets_targets=False``, and
:func:`~circuitgenome.sizer.opamp.physics.loop.rnmc.candidate_warnings` turns it into a
message for the user.

----

Two runs on the test fixtures
-----------------------------

Both runs start from the second and third stages of the frozen PTM45 fixture
in ``tests/test_rnmc.py`` (:math:`g_{m2}` = 0.23 mS, :math:`g_{m3}` =
1.73 mS, 160 fF on the second-stage output), with :math:`C_{c1}` = 0.5 pF,
:math:`C_{c2}` = 0.125 pF, :math:`C_L` = 2 pF and a 60° phase-margin spec.

Run A: room to raise gm2
~~~~~~~~~~~~~~~~~~~~~~~~

The idealized circuit: a 20 µS input pair, no leaks and no mirror pole, with
:math:`g_{m2}` free to rise to 20 mS (``test_stabilize_raises_gm2_first``).  Two settings are
scored:

.. list-table::
   :header-rows: 1
   :widths: 6 12 12 12 12 10 36

   * - #
     - gm2
     - Cc2
     - gm3
     - damping
     - PM
     - What it shows
   * - 0
     - 0.23 mS
     - 0.125 pF
     - 1.73 mS
     - −0.07
     - 0°
     - The start: :math:`g_{m3}` is 7.5 × :math:`g_{m2}`, so each bounce grows.
   * - 1
     - 6.49 mS
     - 0.125 pF
     - 1.73 mS
     - 0.70
     - 89.2°
     - **Passes.**

The formula's starting :math:`g_{m2}` lands on damping 0.70 at once, because
this circuit is the idealized one the formula assumes.  :math:`C_{c2}` and
:math:`g_{m3}` are never touched.

Run B: gm2 runs out
~~~~~~~~~~~~~~~~~~~

The fixture as sized: its 169 µS input pair, its leaks, 1 fF on the
first-stage output and an 840 MHz mirror pole, with :math:`g_{m2}` capped at
0.9 mS and :math:`g_{m3}` floored at 0.45 mS
(``test_stabilize_caps_gm3_only_when_gm2_and_cc2_run_out``).  127 settings are
scored and none passes.  A few of them:

.. list-table::
   :header-rows: 1
   :widths: 6 12 12 12 12 10 36

   * - #
     - gm3
     - Cc2
     - gm2
     - damping
     - PM
     - What it shows
   * - 0
     - 1.73 mS
     - 0.125 pF
     - 0.23 mS
     - −0.08
     - 0°
     - Unstable start.
   * - 1
     - 1.73 mS
     - 0.125 pF
     - 0.90 mS
     - 0.06
     - −78.7°
     - :math:`g_{m2}` at its ceiling: barely damped, it rings hard enough to
       cross 0 dB again after the phase has passed −180°.
   * - 3
     - 1.73 mS
     - 0.25 pF
     - 0.90 mS
     - 0.19
     - 72.8°
     - More :math:`C_{c2}`: damping up.
   * - 5
     - 1.73 mS
     - 0.5 pF
     - 0.90 mS
     - 0.35
     - 52.0°
     - :math:`C_{c2}` at :math:`C_{c1}`: damping up, **phase margin down**.
   * - 29
     - 0.903 mS
     - 0.5 pF
     - 0.90 mS
     - 0.77
     - 37.4°
     - Damping passes only at a low :math:`g_{m3}` and a large
       :math:`C_{c2}`, where the phase margin is too low.
   * - 76
     - 0.471 mS
     - 0.125 pF
     - 0.90 mS
     - 0.574
     - 60.1°
     - **Chosen** by step 7.

The two gauges fight.  More :math:`C_{c2}` or less :math:`g_{m3}` raises the
damping but costs phase margin, so no setting reaches both 0.7 and 60°.  Of the
102 settings damped to at least 0.5, only #76 meets the 60° spec, so step 7's
first tier picks it.

The price is large: :math:`g_{m3}` drops from 1.73 to 0.471 mS, about 11 dB
less DC gain.  Both advisories fire:

.. code-block:: text

   RNMC compensation: third-stage gm capped at 0.471 mS — the second stage
   (gm 0.9 mS) cannot match more, and gm3 ≥ gm2·(1+CL/Cc1) puts the inner
   pole pair in the right half plane; DC gain is lower as a result.

   RNMC compensation: no gm2/Cc2/gm3 choice reaches ζ ≥ 0.7 and PM ≥ 60° at
   this bias (best: ζ = 0.57, PM 60.1°) — raise the second-stage current or
   the compensation cap Cc1.

----

Things worth knowing
--------------------

* **It is an ordered search, not an optimizer.**  It returns the first setting
  that passes in knob order, not the best one: the aim is to change as little
  as possible.
* **Cost.**  Every setting is two solves of the open-loop model, one
  without the CMFB and one with it.  Run B needed 127 settings.  The worst case is 21 :math:`g_{m3}` steps ×
  5 :math:`C_{c2}` steps × however many 15 % steps take :math:`g_{m2}` from its
  start to its ceiling.
* **It never changes the amplifier.**  It returns a candidate, and the caller
  applies it: ``compute_requirements`` updates the gm requirements and
  :math:`C_{c2}`, and ``refine_rnmc_plan`` returns a new plan, which its
  caller re-sizes when anything changed.
* **Phase margin from both halves, damping from each.**
  `Issue #315 <https://github.com/analog-ml/CircuitGenome/issues/315>`_
  compared two readings of a fully-differential amplifier whose halves are
  compensated differently, on the GF180 prediction-error sample (100 circuits
  per fully-differential RNMC template).  Read on its worse half alone, the
  phase margin missed SPICE's by a median 1.4° (unbuffered) and 2.6°
  (buffered), mostly on the low side, and by up to 4.1°.  Read with both
  halves coupled by the CMFB, it missed by 0.3° and 1.1°, and by up to 2.2°.
  The GBW error moved by under one percentage point.
  Reading the damping on the coupled network as well made it count the CMFB
  loop's own poles.  The search then moved 72 of the 100 unbuffered designs
  to a larger :math:`C_{c2}`, which SPICE measured ~5° lower.  It also
  reported 26 more buffered designs as missing their targets, though SPICE
  measured them unchanged.

Reference
---------

.. autodata:: circuitgenome.sizer.opamp.physics.loop.rnmc.DAMPING_TARGET
   :no-index:

.. autodata:: circuitgenome.sizer.opamp.physics.loop.rnmc.DAMPING_FLOOR
   :no-index:

.. autoclass:: circuitgenome.sizer.opamp.physics.loop.rnmc.RnmcAmplifier
   :no-index:

.. autoclass:: circuitgenome.sizer.opamp.physics.loop.rnmc.RnmcCandidate
   :no-index:

.. autofunction:: circuitgenome.sizer.opamp.physics.loop.rnmc.stabilize_rnmc
   :no-index:

.. autoclass:: circuitgenome.sizer.opamp.physics.loop.compensation.CompensationRules
   :members: solve
   :no-index:

.. autofunction:: circuitgenome.sizer.opamp.physics.loop.rnmc.candidate_advisories
   :no-index:

.. autofunction:: circuitgenome.sizer.opamp.physics.loop.rnmc.candidate_warnings
   :no-index:

Scope
-----

- **The code is included, not copied.**  Each step's excerpt is pulled from
  ``rnmc.py`` when the docs are built, anchored on the text of its first and
  last line.  If an anchor line changes, the build with warnings as errors
  fails rather than showing stale code.
- **The numbers come from test fixtures, not from a sizing run.**
  ``tests/test_rnmc.py::test_docs_rnmc_search`` checks every one of them.
- **What this page leaves out:** what damping is and how the model computes
  it (:doc:`rnmc_stability`), how the starting :math:`g_{m2}` is derived
  (:doc:`compensation_design_rules`), and how the model is built and read
  (:doc:`open_loop_model`).
