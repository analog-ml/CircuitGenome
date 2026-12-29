Designer
========

Overview
--------

The **Designer (DES)** is the spec-driven top layer that chains the three lower
modules end to end.  :func:`~circuitgenome.designer.designer.design` enumerates
every valid circuit for the chosen template(s) with the
:doc:`synthesizer <synthesizer>`, sizes each with the :doc:`gm/Id sizer <sizer>`,
keeps the circuits whose ngspice-measured metrics meet the target spec, exports
the survivors as sized flat SPICE netlists, and returns a
:class:`~circuitgenome.designer.models.DesignReport` with per-template statistics
and the best design points.

Where the synthesizer answers *"what circuits can I build?"* and the sizer *"what
W/L makes this circuit meet a spec?"*, the Designer answers the end-to-end
question: *"given a spec, which topologies actually deliver it — and what are the
best ones?"*

A run designs one **circuit type**: op-amps (the default), LDOs,
comparators, VCOs, active filters, bandgap references, charge pumps or
sample-and-holds.  The type comes from the templates (``--topology ldo_one_stage_ea``)
or is named (``--all --type ldo``), and its record
(:mod:`~circuitgenome.designer.circuit_types`) supplies the spec class, the
metric table, the best-point criteria and the per-candidate evaluation
(`Designing LDOs`_, `Designing comparators`_, `Designing VCOs`_,
`Designing active filters`_, `Designing bandgap references`_,
`Designing charge pumps`_, `Designing sample-and-holds`_).

Entry points
------------

- :func:`~circuitgenome.designer.designer.design` — run the full
  enumerate → size → verify → export flow against a spec.
- :class:`~circuitgenome.designer.models.DesignReport` — the returned report of
  surviving designs and per-template statistics.
- :func:`~circuitgenome.designer.single_circuit.optimize` — single-circuit
  mode: search one chosen circuit's design knobs for its best design, and
  export it the same way (see `Optimizing one circuit`_).

How it works
------------

``design`` runs a two-level loop: over the selected **templates**, and within
each, over every enumerated **circuit variant**.  Each candidate passes through a
fixed gate, and the first stage it fails decides which bucket it lands in:

.. code-block:: text

   for each template (--topology NAME | --all):
     enumerate variants ─► for each circuit:
        1. recognize   FBR slot assignment                          ─► (structural)
        2. size        gm/Id sizer against the spec                 ─► sizing✗   if no sizing
        3. bias check  analytical + SPICE DC operating point        ─► bias✗     if it cannot bias
        4. simulate    ngspice-measure gain/GBW/PM/SR/power/swing   ─► unverif✗  if a spec is unmeasurable
           retarget    (opt-in) re-size a miss at corrected targets
           knob search (opt-in) search the sizer's knobs for a remaining miss
        5. spec gate   every constrained metric ≥ its target        ─► spec✗     if any target missed
                                                                     ─► accepted + export sized netlist

Only candidates that clear all five stages are exported (a sized flat SPICE
netlist per survivor) and recorded as a
:class:`~circuitgenome.designer.models.DesignSolution`.  The sizer runs at the
**gm/Id** path, so the Designer needs a technology with a gm/Id LUT (default
``gf180mcu``); see :doc:`sizer`, *Path selection*.

The per-candidate evaluation is independent, so ``--workers N`` fans the circuits
out across a bounded process pool; ``--workers 1`` (the default) runs in-process.
``--limit N`` caps evaluations per template for a quick sweep instead of an
exhaustive one.

Retargeting a missed spec
~~~~~~~~~~~~~~~~~~~~~~~~~

``--retarget-rounds N`` (``retarget_rounds=N``) turns on the retarget loop,
:func:`~circuitgenome.sizer.opamp.retarget.retarget_and_resize`, between steps 4
and 5.  A circuit that was simulated and missed only targets the sizer steers
on (gain, GBW, phase margin, CMRR, output swing, slew rate) is sized again
with those targets moved by the measured shortfall, up to ``N`` times, and
its best round goes on to the spec gate.  The gate still judges it against
the original spec.  A miss of power or PSRR, which the sizer never reads,
skips the loop.  The default, 0, turns it off.
:doc:`../theory/retarget_loop` explains the rule and when the loop stops.

Searching the knobs of a remaining miss
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``--knob-search-budget N`` (``knob_search_budget=N``) turns on the knob
search, :func:`~circuitgenome.sizer.opamp.knob_search.knob_search`, after the
retarget loop (`Designing LDOs`_ has the LDO's).  A circuit that was simulated and still misses a spec -- the
retarget loop was off, skipped it (a power or PSRR miss) or did not fix it --
is searched over the sizer's own design knobs (channel lengths, gm/Id values,
stage current ratios), starting from its first sizing, with up to ``N`` bench
sets, the first sizing's included.  Its best point replaces the sizing when its
worst margin is better, and goes on to the spec gate, which judges it against
the original spec.  A circuit stopped by the bias check or the analytic gain
gate never reaches the search.  The default, 0, turns it off, and 10 is the
recommended budget; the search needs
``pip install 'circuitgenome[optimize]'``.  :doc:`../theory/knob_search`
explains how it picks, when it stops and why 10.

Optimizing one circuit
~~~~~~~~~~~~~~~~~~~~~~

``design`` keeps every circuit that meets the spec.  Once you have picked
one, ``circuitgenome optimize`` (``optimize()``) searches that circuit's
design knobs with CMA-ES for its best design by one of the best-point
criteria below, with the spec as a hard constraint, spending up to
``--budget`` bench sets (300 by default).  It writes the best point's sized
netlist as ``design`` does, plus a trace of every point it tried.  It needs
``pip install 'circuitgenome[optimize]'``.  :doc:`../theory/single_circuit_mode`
explains how it ranks designs and when it stops.

The design report
-----------------

:func:`~circuitgenome.designer.designer.design` returns a
:class:`~circuitgenome.designer.models.DesignReport`, and writes it as
``report.json`` alongside the sized netlists, also when no circuit is
accepted.  ``circuit_type`` says which metric table its numbers follow.  Two
parts matter most:

**Acceptance accounting** —
:class:`~circuitgenome.designer.models.TemplateStats` per template counts every
candidate into exactly one outcome, so a run is fully reconciled
(``enumerated = sizing_failed + bias_infeasible + spec_failed + unverified +
errors + accepted``):

.. list-table::
   :header-rows: 1
   :widths: 22 78

   * - Bucket
     - Meaning
   * - ``sizing_failed``
     - The sizer found no sizing for the circuit.
   * - ``bias_infeasible``
     - Sized, but the analytical or SPICE DC bias check rejected it.
   * - ``spec_failed``
     - Biased and simulated, but missed at least one measured spec.
   * - ``unverified``
     - A constrained spec could not be SPICE-measured (reported, not silently passed).
   * - ``errors``
     - Unexpected per-circuit exceptions.
   * - ``accepted``
     - Met every constrained, measured spec — exported.

``accepted_by_retarget`` counts the accepted circuits whose first sizing
missed the spec and a retarget round fixed; it is 0 unless the run used
``--retarget-rounds``.  ``accepted_by_knob_search`` counts those the knob
search fixed; it is 0 unless the run used ``--knob-search-budget``.

**Best design points** —
:attr:`~circuitgenome.designer.models.DesignReport.best_points` picks the winning
survivor per criterion of the circuit type: for an op-amp highest gain,
highest GBW, highest phase margin and lowest power; for an LDO lowest
quiescent current, lowest dropout, highest loop gain and highest phase
margin; for a comparator lowest delay and lowest energy; for a VCO lowest
power and highest frequency; for a filter lowest power, lowest cutoff error
and highest stopband attenuation; for a bandgap lowest drift, lowest supply
current and best line regulation; for a charge pump lowest up/down mismatch,
lowest pulse charge error and lowest power; for a sample-and-hold fastest
acquisition, lowest pedestal and lowest power; and for every type
*most robust* — the design whose ``worst_margin`` across
all constrained specs is largest.  Each accepted
:class:`~circuitgenome.designer.models.DesignSolution` also carries its measured
``metrics``, the normalized ``margins`` per spec, its ``worst_margin``, the
``netlist_path`` of its exported netlist, ``retarget_rounds``, the
retarget rounds it took (0 when its first sizing met the spec), and
``knob_search_sims``, the bench sets the knob search spent on it, its first
sizing's not counted (0 when the search did not run).  An LDO's also
carries ``ibias_a``, the bias current its sized netlist must run at: the LDO
sizer may raise it to meet the phase margin.

Running it
----------

``circuitgenome design`` exposes the flow on the command line — see
:doc:`../usage/cli` for the full flag list.  A quick sweep:

.. code-block:: bash

   circuitgenome design \
     --topology two_stage_opamp_single_ended \
     --spec examples/two_stage_se_specs/spec_gf180.yaml \
     --tech gf180mcu --limit 12 --workers 4 \
     --output-dir designs/

Example output
--------------

.. code-block:: text

   Design summary (tech: gf180mcu_3v3, circuit type: opamp):
     template                                     evaluated  sizing✗  bias✗  spec✗  unverif✗  error  accepted
     two_stage_opamp_single_ended                        12        0      0      9         0      0         3

     3/12 circuits meet the spec (25.0%)  |  runtime 2.5s

     Top rejection reasons — two_stage_opamp_single_ended:
            9  missed spec(s): gain_db

   Best design points:
     Highest open-loop gain     two_stage_opamp_single_ended/circuit_0010  (81.21 dB)
     Highest GBW                two_stage_opamp_single_ended/circuit_0011  (8.13 MHz)
     Highest phase margin       two_stage_opamp_single_ended/circuit_0011  (112.93 °)
     Lowest quiescent power     two_stage_opamp_single_ended/circuit_0010  (0.37 mW)
     Most robust                two_stage_opamp_single_ended/circuit_0010  (worst-case margin +10%)

   Sized netlists + report.json written to designs/

Here 9 of the 12 variants biased and simulated cleanly but missed the gain
target, and the 3 survivors were exported.  ``report.json`` holds each survivor's
full record — measured metrics, per-spec margins, and its netlist path — and
names each best point ``<template>/<circuit>``, as the summary does: every
template numbers its circuits from ``circuit_0001``, and its netlists are in a
folder of its own:

.. code-block:: text

   "circuit_0010": gain_db 81.21, gbw_hz 7.47e6, phase_margin_deg 83.27,
                   worst_margin +0.098 (output_swing_max_v) → the binding spec

Designing LDOs
--------------

An LDO run takes an :class:`~circuitgenome.sizer.ldo.models.LdoSpec`
(``--spec`` YAML with its fields) and evaluates each candidate differently
from an op-amp:

.. code-block:: text

   for each LDO template (--topology ldo_one_stage_ea | --all --type ldo):
     enumerate variants ─► for each circuit:
        1. size        size_ldo from the synthesized circuit       ─► sizing✗   if it cannot be sized
        2. bias check  the sizer's own: the error amplifier biases
                       and reaches the pass gate's levels          ─► bias✗     if not
        3. simulate    simulate_ldo: dropout, loop gain, phase
                       margin, regulation, PSRR, quiescent current,
                       load-transient droop                        ─► unverif✗  if a spec is unmeasurable
           retarget    (opt-in) re-size a miss at corrected targets
           knob search (opt-in) search the sizer's knobs for a remaining miss
        4. spec gate   every constrained metric meets its target   ─► spec✗     if any target missed
                                                                    ─► accepted + export sized netlist

There is no LDO recognizer yet, so the LDO is sized from the circuit the
synthesizer built, not from its netlist, and there is no gain gate.  The
netlist commands ``size``,
``optimize`` and ``recognize`` refuse LDO templates for the same reason.
:doc:`../theory/ldo_sizing` explains the sizing and the benches.

``--retarget-rounds N`` turns on the retarget loop
(:func:`~circuitgenome.sizer.ldo.retarget.retarget_ldo`).  An LDO that was
simulated and missed only targets the LDO sizer steers on (dropout, loop
gain, phase margin, quiescent current) is sized again with those targets
moved by the measured shortfall, up to ``N`` times.
:ref:`retarget-loop-ldo` explains what differs from the op-amp's loop.

``--knob-search-budget N`` turns on the knob search
(:func:`~circuitgenome.sizer.ldo.knob_search.knob_search_ldo`) for an LDO
that still misses a spec after that.  Its knobs are the error amplifier's,
the pass device's, the buffer's, the compensation's and the bias current
(:ref:`knob-search-ldo`).

.. code-block:: bash

   circuitgenome design --all --type ldo --spec ldo_spec.yaml --output-dir ldos/

Designing comparators
---------------------

A comparator run takes a
:class:`~circuitgenome.sizer.comparator.models.ComparatorSpec` (``--spec``
YAML with its fields) and evaluates each comparator like an LDO, from its
synthesized circuit, with one more rejection:

.. code-block:: text

   for each comparator template (--all --type comparator):
     enumerate variants ─► for each circuit:
        1. size        size_comparator from the synthesized circuit ─► sizing✗   if no tail current meets the delay
        2. bias check  the input pair leaves the tail switch
                       headroom at vcm                              ─► bias✗     if not
        3. simulate    simulate_comparator: four clocked decisions,
                       delay, energy, reset time, kickback; the offset,
                       the noise and the input common-mode range when
                       the spec bounds them                         ─► unverif✗  if a spec is unmeasurable
        4. decisions   every decision follows the input's sign      ─► spec✗     if any goes the wrong way
        5. spec gate   every constrained metric meets its target    ─► spec✗     if any target missed
                                                                     ─► accepted + export sized netlist

A wrong decision fails the comparator whatever its metrics: a comparator
that is fast but wrong is no comparator.  As for an LDO there is no gain
gate, and the netlist commands refuse its templates; there is
no retarget loop and no knob search either.  :doc:`../theory/comparator_sizing` explains the sizing and the
bench.

.. code-block:: bash

   circuitgenome design --all --type comparator --spec comparator_spec.yaml \
       --output-dir comparators/

Designing VCOs
--------------

A VCO run takes a :class:`~circuitgenome.sizer.vco.models.VcoSpec`
(``--spec`` YAML with its fields) and evaluates each ring like a comparator,
from its synthesized circuit, with its own must-work check:

.. code-block:: text

   for each VCO template (--all --type vco):
     enumerate variants ─► for each circuit:
        1. size        size_vco from the synthesized circuit       ─► sizing✗   if no starving length keeps f_low under its ceiling
        2. bias check  vctrl_min turns the starving devices on     ─► bias✗     if not
        3. simulate    simulate_vco: a kicked transient at each
                       end of vctrl, frequency and power; along
                       vctrl, at other supplies and under device
                       noise when the spec bounds the tuning
                       curve or the jitter                         ─► unverif✗  if a spec is unmeasurable
        4. oscillation the output swings rail to rail wherever
                       it was run                                  ─► spec✗     if not
        5. spec gate   every constrained metric meets its target   ─► spec✗     if any target missed
                                                                    ─► accepted + export sized netlist

A ring that does not oscillate rail to rail fails whatever its metrics: an
oscillator whose output never switches drives nothing.
:doc:`../theory/vco_sizing` explains the sizing and the bench.

.. code-block:: bash

   circuitgenome design --all --type vco --spec vco_spec.yaml --output-dir vcos/

Designing active filters
------------------------

A filter run takes a :class:`~circuitgenome.sizer.filter.models.FilterSpec`
(``--spec`` YAML with its fields) and evaluates each filter from its
synthesized circuit:

.. code-block:: text

   for each filter template (--all --type filter):
     enumerate variants ─► for each circuit:
        1. size        size_filter from the synthesized circuit:
                       the op-amp by the op-amp sizer, then the
                       network's resistance and the bias current
                       on the predicted response                   ─► sizing✗   if no network fits the cutoff, or the op-amp cannot be sized
        2. bias check  the op-amp sizer's own                      ─► bias✗     if its op-amp cannot bias
        3. simulate    simulate_filter: one AC sweep and one
                       operating point, at the bias current the
                       sizer kept                                  ─► unverif✗  if a spec is unmeasurable
        4. spec gate   every constrained metric meets its target   ─► spec✗     if any target missed
                                                                    ─► accepted + export sized netlist

A filter has no must-work check of its own: one that does not filter misses
its cutoff or its stopband bound.  The sizer may raise the op-amp's bias
current above the spec's ``ibias``; an accepted design's ``ibias_a`` is the
current its netlist must be run at.  :doc:`../theory/filter_sizing` explains
the sizing and the bench.

.. code-block:: bash

   circuitgenome design --all --type filter --spec examples/filter_specs/spec_gf180.yaml \
       --output-dir filters/

Designing bandgap references
----------------------------

A bandgap run takes a :class:`~circuitgenome.sizer.bandgap.models.BandgapSpec`
(``--spec`` YAML with its fields) and evaluates each bandgap from its
synthesized circuit:

.. code-block:: text

   for each bandgap template (--all --type bandgap):
     enumerate variants ─► for each circuit:
        1. size        size_bandgap from the synthesized circuit:
                       the core's resistors from the PNP's table,
                       the current sources, then the op-amp by
                       the op-amp sizer                            ─► sizing✗   if the op-amp cannot be sized
                                                                    ─► sizing✗   if the PNP table does not cover the spec
        2. start-up    simulate_bandgap switches it on, its
                       supply rising from 0 V at the lowest
                       temperature                                 ─► spec✗     if the output does not arrive
                                                                    ─► unverif✗  if the run gives no result
        3. simulate    a supply sweep, a temperature sweep, an
                       AC run on the supply and the loop           ─► unverif✗  if a spec is unmeasurable
        4. spec gate   every constrained metric meets its target   ─► spec✗     if any target missed
                                                                    ─► accepted + export sized netlist

A bandgap that **does not start up** fails whatever else could be read: a
reference that never switches on is no reference.  A resistor-load op-amp,
whose gain cannot hold the loop, is rejected here.  A start-up run that
gives no result (ngspice failed or ran out of time) is a different thing:
nothing is known about the circuit, so it is counted as unverified, not as
a bandgap that stays down.

There is no bias check between sizing and simulation.  The op-amp's inputs
rest at a PNP's voltage, about 0.7 V, where the op-amp sizer's own headroom
check doubts a cascode tail under an NMOS pair; in ngspice those bandgaps
regulate like the others, so the measurement decides.

An accepted design's netlist carries how many unit PNPs the group has
(``m=8`` on ``q2_pnp_core``).  :doc:`../theory/bandgap_sizing` explains the
sizing and the predictions.

.. code-block:: bash

   circuitgenome design --all --type bandgap --spec examples/bandgap_specs/spec_gf180.yaml \
       --output-dir bandgaps/

Designing charge pumps
----------------------

A charge pump run takes a
:class:`~circuitgenome.sizer.charge_pump.models.ChargePumpSpec` (``--spec``
YAML with its fields) and evaluates each pump from its synthesized circuit:

.. code-block:: text

   for each charge pump template (--all --type charge_pump):
     enumerate variants ─► for each circuit:
        1. size        size_charge_pump from the synthesized
                       circuit: the current sources, the switches,
                       the bias generator's levels, then a trim on
                       the currents it predicts                    ─► sizing✗   if a branch has no room
        2. bias check  the bias generator's own mirrors stay
                       saturated                                   ─► bias✗     if not
        3. simulate    the output swept with each switch held,
                       then three pulses in time                   ─► unverif✗  if a spec is unmeasurable
        4. spec gate   every constrained metric meets its target   ─► spec✗     if any target missed
                                                                    ─► accepted + export sized netlist

A pump whose output range **leaves a branch no room** fails sizing, and the
rejection says which branch: between its rail and the far end of the range
the branch must fit its switch's drop and its stacked devices' saturation
voltages.

Two of the five metrics, the pulse charge error and the net charge, have no
prediction: the sizer predicts the currents and the power only
(:doc:`../theory/charge_pump_sizing`).  They are measured like the others,
and a bound on them is judged on that measurement.

.. code-block:: bash

   circuitgenome design --all --type charge_pump \
       --spec examples/charge_pump_specs/spec_gf180.yaml --output-dir charge_pumps/

Designing sample-and-holds
--------------------------

A sample-and-hold run takes a
:class:`~circuitgenome.sizer.sample_hold.models.SampleHoldSpec` (``--spec``
YAML with its fields) and evaluates each circuit from its synthesized
circuit:

.. code-block:: text

   for each sample-and-hold template (--all --type sample_hold):
     enumerate variants ─► for each circuit:
        1. size        size_sample_hold from the synthesized
                       circuit: the follower by the op-amp sizer,
                       then the switch and the hold capacitor     ─► sizing✗   if the follower cannot be sized
        2. bias check  the follower's bias is feasible            ─► bias✗     if not
        3. simulate    five track-and-hold cycles in time, the
                       input stepping across its range            ─► unverif✗  if the run fails
        4. settles?    the output has settled when the track
                       phase ends                                  ─► spec✗     if not
        5. spec gate   every constrained metric meets its target   ─► spec✗     if any target missed
                                                                    ─► accepted + export sized netlist

A circuit that **does not settle within the track phase** fails whatever
else could be read, with or without an acquisition bound: it would sample a
voltage that is still moving.

No step fails a follower for its input range.  One whose input pair or load
cannot work over the whole range settles slowly or rests away from its
input, and misses the acquisition or the tracking-error bound
(:doc:`../theory/sample_hold_sizing`).

An accepted design's netlist carries the hold capacitor the sizer chose
(``c1_hold_capacitor``).

.. code-block:: bash

   circuitgenome design --all --type sample_hold \
       --spec examples/sample_hold_specs/spec_gf180.yaml --output-dir sample_holds/

Further reading
---------------

Which templates meet eleven benchmark specs, from a standard op-amp to a
140 dB ultra-high-gain one, on a random sample of every template on GF180MCU:

.. toctree::
   :maxdepth: 1

   ../spec_sweep

API reference
-------------

.. toctree::
   :maxdepth: 1

   ../api/designer/designer
   ../api/designer/circuit_types
   ../api/designer/single_circuit
   ../api/designer/models
