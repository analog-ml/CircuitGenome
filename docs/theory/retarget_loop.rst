The Retarget Loop
=================

*What does the designer do with a circuit that SPICE says just misses the
spec, and why does moving the target the sizer is given fix it?*

This page explains :mod:`circuitgenome.sizer.opamp.retarget`, planned in
issue #364.  Its main function,
:func:`~circuitgenome.sizer.opamp.retarget.retarget_and_resize`, measures a
sized circuit, moves the targets it missed by the shortfall, sizes it again
and measures again.  The designer runs it when ``design`` is called with
``retarget_rounds`` above 0 (``--retarget-rounds`` on the command line).

The page describes the loop on an op-amp.  The same loop runs on an LDO
(:func:`~circuitgenome.sizer.ldo.retarget.retarget_ldo`, issue #401);
:ref:`retarget-loop-ldo` says what differs.

----

What it is for
--------------

The sizer works from a device model: a table of how each transistor behaves,
or the square-law formulas.  It picks widths and lengths so that its
*predicted* metrics meet the spec.  ngspice then *measures* the sized
circuit, and the two disagree a little.  The
:doc:`prediction-error page <../prediction_error>` puts the typical gaps on
GF180 at about a dB of gain, about 5 % of GBW and a fraction of a degree of
phase margin.

The designer accepts a circuit only on the measurement.  So a circuit
predicted to clear a 92 dB gain floor that measures 90.5 dB is rejected,
although a slightly harder sizing would have passed.  Many near misses like
this one are the same few dB, or the same few percent, off every time.

That is the idea of the loop.  Think of a rifle whose sight is set a little
low: a shot aimed at the bullseye lands 2 cm under it.  The shooter does not
need to understand the sight.  Aiming 2 cm higher puts the next shot on
target.  The loop does the same with the spec it hands the sizer: when gain
lands 1.5 dB short, it asks the sizer for 1.5 dB more (plus a small safety
margin), and measures again.

The loop changes **only** the targets handed to the sizer.  The circuit, the
bias current ``ibias``, and the spec the result is judged against stay as
they were.  Every round is judged against the *original* spec, by the same
two rules the designer uses: the normalised margin
(:func:`~circuitgenome.sizer.opamp.models.normalized_margins`) and the DC bias
gate (:func:`~circuitgenome.sizer.opamp.verify.op.bias_verdict`).

----

The picture
-----------

.. code-block:: text

   spec ──► size ──► bias gate ──► measure ──► margins vs the original spec
              ▲                                          │
              │                            missed a target the sizer steers on?
              │                                          │
              └──── targets moved by the shortfall ◄─────┘

   stops when: every target is met · the new circuit fails the bias gate ·
               the worst margin did not improve · the round limit is reached
   returns:    the best round, or the starting sizing when none beat it

----

Which targets it may move
-------------------------

A target can only help if the sizer reads it.  The sizer steers on gain,
GBW, phase margin, CMRR, both output-swing edges and slew rate.  It never
reads ``power_max_w`` or ``psrr_min_db``, so moving those would change
nothing.  Each metric's row in the metric table says how its target moves,
in the field ``retarget_scale``:

.. literalinclude:: ../../circuitgenome/sizer/opamp/models.py
   :language: python
   :start-at: OPAMP_METRICS: tuple[MetricDef, ...] = (
   :end-before: #: :data:`OPAMP_METRICS` by key.

``None`` means the sizer does not steer on that target.  The two scales
follow how each metric is usually off:

* **additive** for metrics in dB, degrees and volts.  A model that reads gain
  1.5 dB high reads it 1.5 dB high at 80 dB and at 95 dB alike, so the
  shortfall is *added* to the target.
* **ratio** for metrics in Hz and V/s.  A model that reads GBW 5 % high reads
  it 5 % high at 1 MHz and at 10 MHz alike, so the target is *multiplied* by
  the shortfall.

Slew rate is steerable only in a weak sense: the sizer uses its target just to
cap the compensation capacitor (``Cc ≤ ibias / slew``), so few slew misses
can be fixed this way.

----

The rule
--------

For each steerable metric the last round missed, the loop first works out the
value it *wants* to measure: the one that would clear the spec by the guard
band, a named constant in normalised margin units:

.. literalinclude:: ../../circuitgenome/sizer/opamp/retarget.py
   :language: python
   :start-at: #: How far past the spec
   :end-at: GUARD_BAND = 0.02

A normalised margin is the margin as a fraction of the limit: ``0.02`` clears
the spec by 2 %.  For a 92 dB gain floor that is 92 × 1.02 = 93.84 dB.  For
the low output-swing edge, which is a *ceiling* (the output must get down to
at least 0.35 V), it is 0.35 × 0.98 = 0.343 V: past a ceiling means below it.
:meth:`~circuitgenome.sizer.models.MetricDef.value_at_margin` does this in
both directions.

The new target is the last target moved by the gap between that wanted
value and the measurement:

.. literalinclude:: ../../circuitgenome/sizer/opamp/retarget.py
   :language: python
   :pyobject: _retargeted
   :start-at: out = dict(targets)
   :end-at: return out
   :dedent: 4

Three things follow from it.

* **Corrections add up.**  The correction is applied to the *last* target,
  not the original one, so a sizer that delivers only part of each raise is
  asked for more again in the next round.
* **A met target is never loosened.**  A metric that cleared the spec keeps
  the target it had, even when it cleared it with room to spare.
* **Floors go up, ceilings go down.**  Because the wanted value lies past the
  limit on the metric's own side, a missed floor is always raised and a
  missed ceiling always lowered.

A worked example
~~~~~~~~~~~~~~~~

Take a hard GF180 spec (the one of the issue #364 A/B run: at least 92 dB of
gain and 5 MHz of GBW, the output down to 0.35 V), and a circuit whose gain
measures 1.5 dB below the prediction, whose GBW measures 5 % low and whose
output stops 50 mV above where the sizer said:

.. list-table::
   :header-rows: 1
   :widths: 22 18 18 18 24

   * - Metric
     - Round 0 measures
     - Margin
     - Wanted value
     - Round 1 target
   * - Gain (additive)
     - 90.5 dB
     - −1.6 %
     - 93.84 dB
     - 92 + (93.84 − 90.5) = 95.34 dB
   * - GBW (ratio)
     - 4.75 MHz
     - −5 %
     - 5.1 MHz
     - 5 × 5.1 / 4.75 = 5.368 MHz
   * - Swing low edge (additive, a ceiling)
     - 0.40 V
     - −14.3 %
     - 0.343 V
     - 0.35 + (0.343 − 0.40) = 0.293 V

If the gaps stay the same at the new targets, round 1 measures exactly the
wanted values, 93.84 dB, 5.1 MHz and 0.343 V, each 2 % clear of the spec, and
the loop stops.  ``tests/test_retarget.py::test_docs_retarget_loop`` runs
this example and checks every number in the table.

----

When it runs, and when it stops
-------------------------------

**It runs** only on a circuit that was simulated and missed at least one
metric.  If any miss is a metric the sizer does not steer on (power or PSRR),
it does not run at all: the loop cannot fix that miss, so the circuit would
be rejected anyway.

**Each round** sizes the circuit at the new targets, puts it through the
designer's bias gate, and only then measures it.  The round stops the loop
when:

1. **every target is met**: every constrained metric was measured and clears
   the original spec, so the designer will accept it;
2. **the re-sized circuit is not bias-sound**: it fails the bias gate, so
   there is nothing to measure.  A re-sizing that raises an error, for a
   target past what the sizer can handle, stops the loop the same way;
3. **the worst margin did not improve** on the last round: the loop is not
   getting closer, so more rounds would only cost simulations;
4. **the round limit** is reached.  The issue's plan is three rounds, at
   most four bench sets in all with the first.

**A round that sizes the same circuit is not measured again** (issue #371).
A moved target does not always change what the sizer picks, so it often
gives back exactly the circuit of the round before.  Before the bias gate,
the loop compares the new sizing with the last round's on everything the
netlist is built from: each transistor's width, length and finger count, the
resistors and the compensation capacitors.  When all of them are equal, the
netlist is the same, and so is its measurement.  The round then reuses the
last round's measurement, runs neither the bias gate nor the bench set, and
the trace marks it ``unchanged``.  Its worst margin ties the last round's,
so rule 3 stops the loop on it and the earlier round is kept, just as a new
bench set would have.  In the issue #364 A/B run, 44 of the 57 bench sets
the loop ran measured such a repeat.

The bias gate is skipped too because part of it would judge the circuit
against the moved targets.  The gate first asks the sizer's own verdict, and
the sizer's output-swing check reads the swing target it was given.  So a
circuit that passed the gate at the original targets can fail it at moved
ones, unchanged, and the loop would stop on it as not bias-sound.  The result
is the same either way: such a round is never the best one.

**It returns** the bias-sound round with the best worst margin.  If no round
beats the starting sizing, the starting sizing comes back unchanged, so
turning the loop on never makes a run accept fewer circuits.

A constrained metric that a round could not measure counts as the worst
possible miss (a worst margin of minus infinity): the designer does not
accept a circuit with an unmeasured spec, so such a round must not look better
than one where everything was measured.

Every round is recorded in the trace
(:class:`~circuitgenome.sizer.opamp.retarget.RetargetRound`): the targets the
sizer was given, the measurement, each margin, and whether the round reused
the last measurement, so the size of every miss is on record.  There is no
"near miss only" window yet: the loop runs on any miss of a steerable metric,
and the trace is there so a window can be set from data.

----

.. _retarget-loop-ldo:

On an LDO
---------

The loop itself knows no circuit type
(:func:`~circuitgenome.sizer.opamp.retarget.retarget`).  It is handed a metric
table, a sizer, a bias check and a bench set.
:func:`~circuitgenome.sizer.ldo.retarget.retarget_ldo` hands it the LDO's:
:data:`~circuitgenome.sizer.ldo.models.LDO_METRICS`,
:func:`~circuitgenome.sizer.ldo.sizer.size_ldo` and
:func:`~circuitgenome.sizer.ldo.verify.simulate_ldo`.  Three things differ
from the op-amp.

**The targets it may move** are the four the LDO sizer reads:

.. list-table::
   :header-rows: 1
   :widths: 26 14 60

   * - Target
     - Scale
     - What the sizer does with it
   * - ``phase_margin_min_deg``
     - additive
     - raises the error amplifier's bias current until the predicted margin
       reaches it
   * - ``loop_gain_min_db``
     - additive
     - sets the gain the error amplifier is sized to
   * - ``dropout_max_v``
     - additive
     - sets the pass device's ``Vdsat``, so its width
   * - ``iq_max_a``
     - ratio
     - caps the bias current the phase margin may take

A miss of the line or load regulation, the PSRR or the load-transient droop
skips the loop: the sizer reads none of those bounds.

**The bias gate is the sizer's own verdict.**  An LDO has no SPICE bias
gate.  A re-sized LDO is measured when the sizer found that its error
amplifier biases and reaches the pass gate's levels.

**The bias current moves.**  On an op-amp the loop never changes ``ibias``.
On an LDO the error amplifier's bias current is the sizer's own choice, made
from the phase-margin target, so a raised target raises it.

A worked example, from the LDO benchmark
(``examples/ldo_specs/spec_gf180.yaml``): the unbuffered LDO whose error
amplifier has a degenerated NMOS pair, a mirror load and a resistor tail.
The sizer predicts 50° at a 31.1 µA bias, and ngspice measures 41.7° against
the 45° floor.

.. list-table::
   :header-rows: 1
   :widths: 12 30 30 28

   * - Round
     - Phase-margin target
     - Measured
     - Outcome
   * - 0
     - 45.0°
     - 41.7°
     - missed
   * - 1
     - 45 + (45.9 − 41.7) = 49.2°
     - 44.9°
     - missed, closer
   * - 2
     - 49.2 + (45.9 − 44.9) = 50.2°
     - 46.2°
     - met

The wanted value is 45.9°, the floor plus the 2 % guard band.  Round 2's
sizing runs the error amplifier at 39.7 µA.
``tests/test_ldo_retarget.py::test_docs_retarget_loop_ldo_example`` runs this
example in ngspice.

----

What it cannot fix
------------------

* **Power and PSRR**: the sizer does not read their targets.
* **Most CMRR and PSRR misses**: they are steerable (CMRR) or not (PSRR), but
  the model is often 16 to 48 dB off for them, far more than a constant gap.
* **A circuit that cannot bias**: the loop starts only from a circuit that
  passed the bias gate, and a round that fails it ends the loop.
* **The bias current**: ``ibias`` is the current the circuit is given at its
  bias pin, a contract with whatever drives it, so the loop never changes it.
* **An LDO whose phase margin does not follow its bias current**: the LDO
  sizer's one lever on the margin is the error amplifier's bias, so a raised
  target changes nothing where the margin is set elsewhere.

For those, the designer can run the :doc:`knob search <knob_search>`
(#373): a search over the sizer's own knobs (block lengths, gm/Id values and
stage current ratios; on an LDO, also the pass device's, the buffer's and
the bias current).

----

Using it
--------

From Python, pass ``retarget_rounds`` to
:func:`~circuitgenome.designer.designer.design`; on the command line, pass
``--retarget-rounds``.  Both default to 0, which turns the loop off.  The
report then counts, per template, the circuits accepted only because of the
loop
(:attr:`TemplateStats.accepted_by_retarget <circuitgenome.designer.models.TemplateStats>`),
and each accepted design records how many rounds it took
(:attr:`DesignSolution.retarget_rounds <circuitgenome.designer.models.DesignSolution>`).
:doc:`../modules/designer` shows where the loop sits in the designer's flow,
and :doc:`../api/sizer/opamp/retarget` has the full API.  An LDO run takes
the same option; a comparator or VCO run refuses it.
