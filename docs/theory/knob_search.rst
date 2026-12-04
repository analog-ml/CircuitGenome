The Knob Search
===============

*What does the designer do with a circuit that misses its spec in a way the
retarget loop cannot fix, such as drawing too much power?*

This page explains :mod:`circuitgenome.sizer.opamp.knob_search`, decided in
issue #373.  Its main function,
:func:`~circuitgenome.sizer.opamp.knob_search.knob_search`, tries other
settings of the sizer's own design choices, sizes the circuit at each, and
measures the most promising ones in ngspice until one meets the spec.  The
designer runs it when ``design`` is called with ``knob_search_budget`` above
0 (``--knob-search-budget`` on the command line).

----

What it is for
--------------

The :doc:`retarget loop <retarget_loop>` fixes a near miss by asking the
sizer for a little more of what it fell short on.  That only works for a
target the sizer reads.  It never reads the power ceiling: power follows from
how much current each stage draws, and the sizer sets that by a fixed rule.
In the issue #364 run, 519 of the 568 simulated misses included power, so the
retarget loop skipped almost all of them.

The knob search changes those fixed rules instead.  If the retarget loop is
re-aiming a rifle whose sight is a little off, the knob search is trying a
different barrel or a different load: it changes what the sizer builds, not
what it aims at.

The knobs
---------

The sizer makes a few design choices on its own, the same for every circuit
(:mod:`~circuitgenome.sizer.opamp.knob_space`):

* the **channel length** of each kind of building block, as a multiple of the
  technology's shortest one (a longer channel gives more gain and less speed);
* the **gm/Id** of the blocks where it is a fixed choice, such as current
  sources and cascodes (how hard each transistor is driven);
* the **stage current ratios**: how much current the second and third stages
  draw compared with the input stage.  These set most of the power.

Each knob may move from half to twice its default, on a log scale, within
what the technology allows.  A circuit has 8 to 16 of them.  The defaults are
the technology's own choices, so the default knob setting sizes the circuit
exactly as the designer already did.  That sizing, already measured, is the
search's **start**.

----

The pool: size once, pick many times
------------------------------------

Every knob setting has to be sized before anything can be said about it, and
sizing is cheap but not free.  On the benchmark circuits below, one sizing
takes 10 to 140 ms on one core, and up to 440 ms for a three-stage
reversed-nested-Miller fully-differential op-amp.  One SPICE bench set (all
the testbenches of one circuit, about 16 ngspice runs) takes 0.6 to 4.8 s.
Sizing thousands of fresh settings for every pick would cost more than the
simulations.

So the search sizes a fixed **pool** once, at the start:

.. literalinclude:: ../../circuitgenome/sizer/opamp/knob_search.py
   :language: python
   :start-at: #: Knob settings sized per circuit
   :end-at: POOL_SIZE = 256

The settings come from a Latin hypercube: every knob's range is cut into 256
equal slices and each slice is used exactly once, so the pool covers the whole
box evenly while staying random.  The seed is a checksum of the netlist, so a
circuit always gets the same pool.

A pool setting the sizer itself rejects is dropped before any SPICE run: one
it cannot size, one whose own bias check fails, and one whose predicted gain
the analytic gain gate
(:func:`~circuitgenome.sizer.opamp.models.analytic_gain_gate`) already rules
out.  Every pick then comes from what is left.  Sizing the pool takes 3 to
113 s per circuit on the benchmark; on a circuit the search fixes in one or
two bench sets, that is most of its cost.

----

Predicting a measurement
------------------------

For each pool setting the sizer has already *predicted* every metric.  The
prediction is not what SPICE will measure: the difference, measured minus
predicted, is the **prediction error**.  The search predicts a measurement as

.. math::

   \text{expected measurement} = \text{prediction} + \text{expected prediction error}

on each metric's own scale: in dB, degrees and volts the error is added; for
GBW, slew rate and power, which span decades, it is a ratio, so the search
works with logarithms.  Each metric's row of the metric table says which
(``error_scale`` in :data:`~circuitgenome.sizer.opamp.models.OPAMP_METRICS`).

**At first, an average.**  After the start there is one measured error per
metric.  A model that read gain 2 dB high there likely reads it about 2 dB
high everywhere, so the search shifts every prediction by the mean error
measured so far.  This is the retarget loop's idea, applied to the whole
pool.

**Then a model of the error.**  The error is not quite the same everywhere in
the knob box.  Once 10 points are measured, a Gaussian process learns how it
varies: one per constrained metric, the model issue #370 validated
(:func:`~circuitgenome.sizer.opamp.knob_search.prediction_error_model`).  A
Gaussian process answers like a weather forecast.  It gives not one number
but a best guess and how unsure it is, and it is surest near points it has
seen.  From the guess :math:`\mu`, the spread :math:`\sigma` and the spec
limit :math:`L`, the chance a setting meets a floor is

.. math::

   p = \Phi\!\left(\frac{\mu - L}{\sigma}\right),

where :math:`\Phi` is the normal distribution's cumulative probability (for
a ceiling, :math:`\mu - L` turns round).  A setting must meet every spec, so
its chance of passing is the product of these chances.  A metric the sizer
does not predict at all (the one-stage op-amp's output swing) is modelled on
its measured value directly.  A metric with fewer than three measured points
has no say yet.

**And a model of the bias check.**  About one setting in 16 sizes fine but
fails the SPICE ``.op`` check: its operating point rails, so there is nothing
to measure.  A Gaussian process classifier learns where in the box that
happens, and its chance that ``.op`` passes multiplies the product.  Such a
failure never trains the error models: there is no measurement to take an
error from.

----

How it picks
------------

.. code-block:: text

   start (already measured) ──► pool of 256 sized settings, rejects dropped
        │
        ├─ picks until 10 points are measured: the best worst margin of the
        │  prediction shifted by the mean error so far      ("prediction")
        │
        └─ then: the highest chance of passing every spec,
           times the chance .op passes                        ("model")

        each pick: .op check ──► bench set ──► judged against the spec

**Prediction picks.**  Until 9 points besides the start are measured, the
next pick is the setting whose shifted prediction has the best worst
normalised margin.  The shift is re-estimated after every pick.  This is a
change from issue #373's decision 5, which picked these points to fill the
knob box evenly.  A replay of the benchmark below, run while the search was
designed, showed that the evenly spread points tend to land in the box's
corners, where circuits fail more often: on the circuits that can pass they
needed a median of 8 picks to find a pass, against 3.6 in random order and 1
with the shifted prediction.

**Model picks.**  From the 10th measured point on, the Gaussian processes
take over, and the next pick is the setting with the highest chance of
passing.

Every pick is checked and measured as the designer would: its ``.op`` check
(:func:`~circuitgenome.sizer.opamp.verify.op.bias_verdict`), then a full
bench set.  It is judged by the designer's own rule: its worst normalised
margin (:func:`~circuitgenome.sizer.opamp.models.worst_margin`), which is at
least 0 exactly when the designer accepts the circuit.

----

When it stops
-------------

.. literalinclude:: ../../circuitgenome/sizer/opamp/knob_search.py
   :language: python
   :start-at: #: Points measured after the start by the prediction rule
   :end-at: OP_FAILURE_CAP = 10

The search stops at the first of these:

1. **met**: the last pick passes.  The search does not look for a better one;
   the designer accepts any pass.
2. **budget**: the budget is spent.  It counts measured points, *the start's
   included*, so a budget of 30 allows 29 new bench sets.  An ``.op``
   failure costs no bench set and does not count.
3. **.op cap**: 10 picks failed their ``.op`` check, so the search keeps
   landing where circuits do not bias.
4. **give up**: at least 20 points are measured and no setting left in the
   pool has more than a 1 % chance of passing.
5. **pool exhausted**: every usable setting was tried.

It returns the measured point with the best worst margin, the start when
none beats it, so turning the search on never makes a circuit look worse.
Each point is kept in the trace
(:class:`~circuitgenome.sizer.opamp.knob_search.KnobSearchRound`), with the
chance or shifted margin that picked it.  The start's entry also records the
best shifted margin in the whole pool, a forecast of how close the search can
get, so a later run can study whether hopeless circuits could be given up on
before any bench set.

----

The replay benchmark
--------------------

The knob-search benchmark (``examples/knob_search_benchmark/``, issue #370)
holds 20 circuits that missed their spec, each sized and measured at 100
random knob settings.  ``tests/test_knob_search.py`` replays the search on
them without SPICE.  Each circuit's settings that the live search could pick
form a fixed menu, and the recorded measurement stands in for the bench set.
The target is any setting that passes, or, on the 9 circuits where none does,
the setting with the best worst margin.

The search reaches its target in a median of **1 pick**.  A random order of
the same menu needs about **22** on average, capped at 30 picks as the
search's budget is.  This is a closed form: with :math:`N` settings of which
:math:`k` are targets, the expected picks are
:math:`\sum_{t=0}^{29} \binom{N-k}{t} / \binom{N}{t}`.
``test_docs_knob_search_replay_beats_random_order`` checks both numbers.

The benchmark is easy for anything that uses the sizer's prediction: on 17 of
the 20 circuits, the shifted prediction alone finds the target within 2
picks, before the Gaussian processes run.  So it shows the search beats blind
sampling, but says little about the Gaussian processes.  The online run
planned in issue #373 is their real test.

----

What it cannot do
-----------------

* **Unmeasured metrics.**  A setting whose bench could not measure a
  constrained metric cannot pass, as in the designer.  The search does not
  model how likely that is, so it can spend bench sets on such settings.  On
  two benchmark circuits the slew rate could not be read on about a quarter
  of the settings.
* **Circuits that cannot bias.**  The search starts only from a circuit that
  passed the bias check and the analytic gain gate.
* **Misses no knob reaches.**  A buffered op-amp's output follower caps the
  output swing whatever its knobs, and a three-stage op-amp 300 % over its
  power budget stays over it.  The search then gives up after 20 points.
* **Each circuit alone.**  Nothing learnt on one circuit carries to the next.

----

Using it
--------

From Python, pass ``knob_search_budget`` to
:func:`~circuitgenome.designer.designer.design`; on the command line, pass
``--knob-search-budget``.  Both default to 0, which turns the search off.
Issue #373 plans 30.  The search needs scikit-learn::

   pip install 'circuitgenome[optimize]'

A simulated circuit that still misses its spec after the retarget loop (off,
skipped or not fixed) goes to the search, starting from its first sizing.
The report then counts, per template, the circuits accepted only because of
the search
(:attr:`TemplateStats.accepted_by_knob_search <circuitgenome.designer.models.TemplateStats>`),
and each accepted design records the new bench sets it cost
(:attr:`DesignSolution.knob_search_sims <circuitgenome.designer.models.DesignSolution>`,
the start's not counted).  :doc:`../modules/designer` shows where the search
sits in the designer's flow, and :doc:`../api/sizer/opamp/knob_search` has the
full API.
