Spec sweep
==========

Which topology templates the :doc:`designer <modules/designer>` can turn into
a working op-amp for each of eleven benchmark specs — from a ``standard``
55 dB / 5 MHz amplifier to a 140 dB ``ultragain`` one — on GF180MCU, plus
the three high-bandwidth specs again at five times the bias current
(``*_100ua``).  Every
spec is run through the same gate as ``circuitgenome design``: size the
circuit with the gm/Id sizer, check that it biases, measure it in ngspice, and
**accept** it only if every measured metric meets its target.

The same random sample of circuits (100 per template) is tried against every
spec, so the specs compare like for like.  A sample, not the full enumeration
(the op-amp count in :doc:`overview`), keeps the sweep to hours;
the acceptance rates are
estimates for each template, and a template with no accepted design in its
sample may still have a few among its unsampled circuits.

The tables and figures are a checked-in snapshot.  Re-render them with
``python scripts/gen_spec_sweep.py render`` (needs ``uv sync --group
docs-data``) and re-sample with its ``run`` command; see the script's
docstring.

Key observations
----------------

From the run recorded below (commit ``c1cea19``; 17,556 circuit–spec
evaluations, 1,261 accepted).  These notes are hand-written; re-check them
when the snapshot is regenerated.

* **Bandwidth (GBW) decides most outcomes.**  It is the most-missed target on
  8 of the 11 specs (on ``standard``, 67 % of compared circuits miss it);
  ``lowpower`` misses its 1 mW power budget more often (77 %),
  ``ultragain`` its gain (53 %) and ``tight`` its phase margin (70 %).  So
  the specs rank by their GBW
  target, not by how hard the table makes them look: ``highgain`` (2 MHz,
  270 accepted) and ``ultragain`` (1 MHz, 366) accept two to three times as
  many designs as ``standard`` (5 MHz, 119), and ``wideband`` (35 MHz) and
  ``tight`` (20 MHz with a 20 V/µs slew rate) accept 1 and 5.
* **At 5 MHz, single-ended designs miss GBW by a hair.**  The sizer sizes
  GBW to the target, and SPICE measures it a few percent lower — a median
  0.94× the target on two- and three-stage single-ended designs, the same
  −5 % shown on :doc:`prediction_error` — so 59 % of them land short.
* **Above a few MHz, the 20 µA bias current is the ceiling.**  Each half of
  the input pair gets 10 µA, and the transconductance that buys is too small
  for the target GBW.  The sizer knows: it warns *"input-pair gm requirement
  exceeds the weak-inversion ceiling at ibias/2"* and predicts the shortfall
  that SPICE then measures (five two-stage FD designs: 3.78–4.00 MHz
  predicted, 3.79–3.94 MHz measured, on a 5 MHz target).
  Re-sizing the first 8 sampled circuits of each template at ``standard``,
  that warning fires on all 8 one-stage designs, on 5–8 of the 8 on each
  fully-differential template, and on no single-ended two- or three-stage
  design.  At ``wideband`` the single-ended ones are warned too, all 8 on
  each template: there the gm a later stage needs is over the same
  ceiling.  Measured GBW at ``wideband`` is a median 0.50× the target on
  single-ended multi-stage designs and 0.74× on fully-differential ones.
  The eleven benchmark specs hold it at the GF180 example specs' 20 µA.
* **Five times the bias current does not rescue them.**  At 100 µA the
  single-ended designs reach much more GBW (two-stage at a median 1.13× the
  ``highspeed`` target, 0.72× the ``wideband`` one), but every branch
  current scales with ``ibias``, so power scales too: two-stage
  single-ended designs draw a median 3.7–4.0 mW and three-stage ones 6.7 mW,
  and 85–94 % of the compared circuits miss the 2.0–3.0 mW budgets.
  ``highspeed`` stays at 17 accepted (one- and two-stage designs
  only), ``wideband`` goes from 1 to 4 (all two-stage single-ended), and
  ``tight`` from 5 to 0.  151–236 circuits per spec stop at the bias gate:
  112–152 on the right-half-plane pole of the last note, 11–46
  fully-differential ones on outputs that do not settle in SPICE, and
  24–29 single-ended ones with their PMOS tail mirror in triode.  The
  100 µA was chosen from a sizer-only probe of 6 circuits each on five
  templates, where 200 µA broke the power budgets outright.
* **Fully-differential templates pass almost only** ``ultragain``.  At
  1 MHz, the four three-stage FD templates accept 11–54 % of their sample
  and the two two-stage ones 13–17 %; on every other spec they accept seven
  designs in total (five on ``highspeed``, one each on ``highgain`` and
  ``highpsrr``).  Beyond GBW
  (a median 0.77× the 5 MHz target for two-stage FD, 0.85× for three-stage),
  three-stage FD designs draw a median 2.4 mW at ``standard`` (at least
  1.7 mW), over the 1.0–2.0 mW budgets of eight specs.
* **The nested-Miller three-stage single-ended template is the most
  versatile**, with accepted designs on 10 of the 11 specs, every one but
  ``lowpower``.  It supplies 9 of ``highspeed``'s 17 and all six accepted
  at ``wideband`` and ``tight``, each with the cascoded third stage of
  #544.  At the other end, ``lowpower`` (1 mW) is met only by one- and
  two-stage single-ended designs.
* **One-stage designs reach 80 dB but not 100 dB**: 56 % of the one-stage
  sample meets ``highgain``, none meets ``precision`` or ``ultragain``.
* **Most bias-infeasible designs never reach SPICE.**  Of the 1,634, the
  sizer stops 1,258: three-stage designs whose open-loop model has a
  right-half-plane pole, so a loop inside the amplifier is predicted to
  oscillate.  871 of them are fully differential, and ``wideband`` and
  ``tight`` have the most (212 and 198).  The SPICE bias check stops the
  other 376: 218 fully-differential designs whose outputs do not settle
  after its disturbance, 111 single-ended ones with a device in triode and
  47 whose operating point rails.  Of the 204 *unverified* designs, 121 are
  nested-Miller single-ended, 100 of those at ``wideband``, ``tight`` and
  ``highspeed``.  On 135 the AC bench discarded the phase it read at the
  0 dB crossing and so measured no GBW or phase margin; on the other 69 it
  could not measure the slew rate.

.. include:: spec_sweep/tables.inc
