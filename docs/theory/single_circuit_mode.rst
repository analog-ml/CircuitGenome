Single-Circuit Mode
===================

*You have picked one circuit.  Which setting of the sizer's design knobs
gives its best design, and how is "best" weighed against meeting the spec?*

This page explains :mod:`circuitgenome.sizer.opamp.optimize`, decided in
issue #373.  Its main function,
:func:`~circuitgenome.sizer.opamp.optimize.optimize_knobs`, searches one
circuit's design knobs with CMA-ES, measuring each knob setting it tries in
ngspice, and returns the best design it found by one objective.
``circuitgenome optimize`` runs it from a netlist file
(:func:`~circuitgenome.designer.single_circuit.optimize` from Python).

----

What it is for
--------------

The :doc:`knob search <knob_search>` is a yield tool.  Inside ``design`` it
looks at many circuits, spends a few bench sets on each, and stops at the
first knob setting that meets the spec: any pass will do.

Single-circuit mode is the other way round.  You have already chosen a
circuit, and you want its *best* design, so it spends hundreds of bench sets
on that one circuit and keeps going after the first pass.  "Best" is one of
the designer's best-point criteria, the same table ``design`` picks its best
design points by:

.. literalinclude:: ../../circuitgenome/sizer/opamp/models.py
   :language: python
   :start-at: BEST_CRITERIA: dict[str, tuple[str | None, bool]] = {
   :end-at: }

The spec stays a hard constraint.  A design that meets it always beats one
that misses it, however good the miss is at the objective, so the result is
never a fast amplifier that blows the power budget.

It turns the same knobs as the knob search
(:mod:`~circuitgenome.sizer.opamp.knob_space`): each block's channel length,
the gm/Id of the blocks where it is a fixed choice, and the stage current
ratios, each from half to twice its default.  On GF180 a circuit has 5 knobs
(a one-stage op-amp) to 16 (a buffered three-stage fully-differential one).

----

CMA-ES, in plain words
----------------------

CMA-ES (the Covariance Matrix Adaptation Evolution Strategy) is a search that
needs only to *compare* designs, never a formula or a slope.  Think of a
search party walking over the knob box.  Each round, a *generation*, it sends
out a few scouts, scattered around its current centre.  It then moves the
centre towards the scouts that did best, and it learns the shape of the
scatter: it stretches it along directions that keep paying off, shrinks it
along directions that do not, and widens or narrows the whole step depending
on whether its recent moves agreed.

That suits the sizer.  Its predictions jump whenever a discrete design
choice flips, so there is no smooth slope to follow, and SPICE gives a
measurement, not a gradient.  CMA-ES uses only the ranking of each
generation's scouts.  Issue #373 chose pycma, a well-tested implementation,
rather than one written here.

**Where it searches.**  Every knob is one axis from 0 (its lowest value) to
1 (its highest), on its log scale, and pycma keeps every scout inside that
box.  The search starts at the default knob setting, which sizes the circuit
exactly as the sizer does on its own.

**How far it looks.**

.. literalinclude:: ../../circuitgenome/sizer/opamp/optimize.py
   :language: python
   :start-at: #: CMA-ES's first step size
   :end-at: TOLX = 1e-3

From a default in the middle of its range, three first steps of 0.2 reach
either end of the range, so every knob setting is within reach.  The scatter
is still narrower than spreading scouts evenly over the box, so the first
generations stay near the default, where the circuit is known to size.

**How many scouts.**  pycma's default, :math:`4 + \lfloor 3 \ln d \rfloor`
for :math:`d` knobs: 8 for a one-stage op-amp, 10 for a two-stage one with 9
knobs, 12 at 16 knobs.  Its learning rates are tuned for that number.  At the
default budget of 300 bench sets this leaves 25 to 37 generations.  A bigger
generation would fill more cores but leave fewer of them, too few for the
step size to settle.

----

Ranking the points: the spec first
----------------------------------

CMA-ES wants one number per point, lower is better, and only ever compares
the numbers of one generation.  So the number has to keep the right *order*;
its size does not matter.  A weighted sum such as "objective minus a penalty
times the shortfall" would not do: a large enough objective could outweigh a
small miss, and the spec would stop being a hard constraint.

Instead every point gets a **tier**, and a **goodness** within its tier
(:func:`~circuitgenome.sizer.opamp.optimize.point_rank`):

.. literalinclude:: ../../circuitgenome/sizer/opamp/optimize.py
   :language: python
   :pyobject: point_rank
   :start-at: if point.status in NOT_SIZED:

* **Tier 0** meets the spec and ranks by the objective.  For
  ``most_robust`` that is the worst normalised margin, the number the
  designer accepts a circuit by
  (:func:`~circuitgenome.sizer.opamp.models.worst_margin`).  For the other
  criteria it is the metric itself, as a logarithm for GBW and power, which
  span decades.
* **Tier 1** meets the spec too, but its bench could not read the objective's
  metric (possible only when the spec leaves that metric unconstrained).
* **Tier 2** misses, and the one that misses by less wins: the better worst
  margin.
* **Tier 3** had a constrained metric its bench could not read.  The designer
  cannot accept such a circuit ("unverified"), and a measurement with a hole
  in it is still worth more than none.
* **Tier 4** was sized but stopped before its bench set: by the sizer's own
  bias check, the analytic gain gate, the SPICE ``.op`` check, or an error.
* **Tier 5** could not be sized at all.

The tiers then become one number:

.. literalinclude:: ../../circuitgenome/sizer/opamp/optimize.py
   :language: python
   :pyobject: objective_value
   :start-at: squashed =

:math:`g / (1 + |g|)` keeps the order of any goodness :math:`g`, infinite
ones included, but squeezes it between −1 and 1.  So tier :math:`k` fills
:math:`[k, k + 0.5]`, and no goodness can lift a point into a better tier:
the order is exact, with no "large constant" to choose.
``test_the_scalar_keeps_the_rank_order_exactly`` checks it.

**Why the failures are ranked too.**  It would be simpler to give every
failure one big penalty.  But pycma stops a run on *flat fitness*: when its
best value equals the value three quarters of the way down the generation,
two generations in a row.  If eight scouts of ten failed with the same
penalty, the run would end there.  A constant also gives no direction.
Ranked failures keep every value distinct and still point somewhere:

* a tier-4 point ranks by the worst margin of the sizer's own *prediction*
  against the spec, the one free clue it has.  For an ``.op`` failure the
  prediction does not know why the circuit did not bias; there, the tier
  itself does the steering, because a failure ranks below every measured
  point, so the search moves away from it;
* a tier-5 point has no prediction, so the nearer it is to the start, where
  the circuit sizes, the better.

----

What a point costs, and when a run stops
----------------------------------------

Every point goes through the knob search's own steps, so the two searches
judge a knob setting the same way: size it and screen it
(:func:`~circuitgenome.sizer.opamp.knob_search.size_knob_setting`), then the
``.op`` check and a bench set
(:func:`~circuitgenome.sizer.opamp.knob_search.measure_sizing`).  The bench
set is the expensive part: about 16 ngspice runs, roughly 1 s for a
single-ended op-amp and 3 to 4 s for a three-stage fully-differential one.

The default knob setting is measured first, on its own, as the run's
**start**.  The best point is never worse than it.

**The budget counts bench sets**, the start's included.  A point stopped
before its bench set costs none, but sizing it and checking its ``.op`` still
take time, so such points are capped too: a run stops at the first of

1. **budget**: the budget's bench sets are spent;
2. **unmeasured cap**: as many points as the budget were stopped before their
   bench, so a run never tries more than twice its budget in points, and a
   region where nothing biases cannot hold it forever;
3. **cma:<name>**: one of pycma's own stops, e.g. ``cma:tolx`` once every
   step is below ``TOLX``.  A knob value is kept to four significant digits,
   so a smaller step would only measure the same circuit again.

The budget is never exceeded: when a generation would overrun a limit, it is
cut to what is left, and the run ends after it.  CMA-ES cannot learn from
part of a generation, and it need not.

There is no "give up when nothing improves" rule.  CMA-ES often stalls for a
few generations while it learns the scatter's shape, and then improves; and
you chose the budget for this one circuit.

----

Parallel, and the same every time
---------------------------------

The points of a generation do not depend on each other, so with
``workers`` above 1 they are measured in parallel processes.  More workers
than points per generation (8 to 12) gain nothing.  The processes are
started fresh (``spawn``) rather than copied from the running one, so they
inherit no threads or locks, and each measures on one thread.

A run is **deterministic**: its seed fixes every scout, and the sizer and
ngspice give the same numbers every time.  CMA-ES draws from its own random
generator, so nothing else drawing random numbers can disturb it, and every
point is evaluated on one thread, so a multi-threaded sum cannot round
differently.  The same seed gives the same trace at any number of workers
(``test_workers_do_not_change_the_run``).  A different seed sends the scouts
elsewhere, which is the usual way to try CMA-ES again.

----

What it cannot do
-----------------

* **Reach past the knob box.**  The knobs move only from half to twice their
  defaults.  The knob search's online A/B in issue #373 found three-stage
  fully-differential op-amps whose power the box cannot bring within the
  harder budgets; no search over the same box can either.  Widening the
  ranges is a separate decision.
* **Use the sizer's prediction to choose.**  The knob search found nearly
  all its passes by trusting the sizer's prediction, corrected by the
  prediction error measured so far.  CMA-ES ranks only what it measured; the
  prediction only orders the points that never reached their bench.
* **Change the targets.**  It turns the sizer's design choices, not the spec
  handed to the sizer; that is the :doc:`retarget loop <retarget_loop>`.
* **Check other corners.**  Like the designer, it measures at the
  technology's nominal corner.

----

Using it
--------

On the command line (:doc:`../usage/cli`):

.. code-block:: bash

   circuitgenome optimize circuit_0026_flat.ckt \
     --topology two_stage_opamp_single_ended \
     --spec spec.yaml --output-dir best/ --workers 10

From Python (:doc:`../usage/python_api`), with
:func:`~circuitgenome.designer.single_circuit.optimize`.  Both write the best
point's sized netlist the way ``design`` writes its designs, and a
``<name>_trace.json`` with every point the run tried: its knob values,
status, metrics, margins and the number CMA-ES was given.  The best point is
written even when nothing meets the spec, so the closest miss can be
inspected; the trace and the printout say whether it meets the spec.  It
needs pycma::

   pip install 'circuitgenome[optimize]'
