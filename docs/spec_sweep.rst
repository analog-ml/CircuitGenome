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
(54,324 circuits when the sweep was run, before the cascoded gain stage of
#544 doubled the two- and three-stage templates), keeps the sweep to hours;
the acceptance rates are
estimates for each template, and a template with no accepted design in its
sample may still have a few among its unsampled circuits.

The tables and figures are a checked-in snapshot.  Re-render them with
``python scripts/gen_spec_sweep.py render`` (needs ``uv sync --group
docs-data``) and re-sample with its ``run`` command; see the script's
docstring.

Key observations
----------------

From the run recorded below (commit ``666a9dd``, whose ``circuitgenome``
package is ``43ecc36``'s; 17,556 circuit–spec evaluations, 1,184
accepted).  These notes are hand-written; re-check them when the snapshot
is regenerated.

* **Bandwidth (GBW) decides most outcomes.**  It is the most-missed target on
  9 of the 11 specs (on ``standard``, 68 % of compared circuits miss it);
  ``lowpower`` misses its 1 mW power budget more often (75 %) and
  ``ultragain`` its gain (68 %).  So the specs rank by their GBW
  target, not by how hard the table makes them look: ``highgain`` (2 MHz,
  273 accepted) and ``ultragain`` (1 MHz, 274) accept twice as many designs
  as ``standard`` (5 MHz, 132), and ``wideband`` (35 MHz) and ``tight``
  (20 MHz with a 20 V/µs slew rate) accept none.
* **At 5 MHz, single-ended designs miss GBW by a hair.**  The sizer sizes
  GBW to the target, and SPICE measures it a few percent lower — a median
  0.94× the target on two- and three-stage single-ended designs, the same
  −5 % shown on :doc:`prediction_error` — so about half land just short.
* **Above a few MHz, the 20 µA bias current is the ceiling.**  Each half of
  the input pair gets 10 µA, and the transconductance that buys is too small
  for the target GBW.  The sizer knows: it warns *"input-pair gm requirement
  exceeds the weak-inversion ceiling at ibias/2"* and predicts the shortfall
  that SPICE then measures (three two-stage FD designs: 2.94–3.02 MHz
  predicted, 2.95–3.10 MHz measured, on a 5 MHz target).
  Re-sizing 8 sampled circuits per template,
  the warning fires on every one at ``wideband`` on the five templates
  checked, and at ``standard`` on 8/8 three-stage FD, 5/8 two-stage FD and
  0/8 single-ended two- and three-stage designs.  Measured GBW at
  ``wideband`` is a median 0.38–0.39× the target on multi-stage templates.
  The eleven benchmark specs hold it at the GF180 example specs' 20 µA.
* **Five times the bias current does not rescue them.**  At 100 µA the
  single-ended designs reach much more GBW (two-stage at a median 1.16× the
  ``highspeed`` target, 0.70× the ``wideband`` one), but every branch
  current scales with ``ibias``, so power scales too: two-stage
  single-ended designs draw a median 3.4 mW and three-stage ones 6.5 mW,
  and 81–92 % of the compared circuits miss the 2.0–3.0 mW budgets.
  ``highspeed`` goes from 15 accepted to 17 (one- and two-stage designs
  only), ``wideband`` from 0 to 7 (all two-stage single-ended), and
  ``tight`` stays at 0.  70–87 circuits per spec fail the SPICE bias check:
  37–54 are fully differential with outputs that do not settle, and
  30–33 single-ended designs have their PMOS tail mirror in triode.  The
  100 µA was chosen from a sizer-only probe of 6 circuits each on five
  templates, where 200 µA broke the power budgets outright.
* **Fully-differential templates pass only** ``ultragain``.  At 1 MHz, the
  four three-stage FD templates accept 17–33 % of their sample; on every
  other spec they accept one design in total (``highspeed``).  Beyond GBW
  (a median 0.54× the 5 MHz target for two-stage FD, 0.61× for three-stage),
  three-stage FD designs draw a median 2.3 mW at ``standard`` (at least
  1.7 mW), over the 1.0–2.0 mW budgets of eight specs.
  Neither two-stage FD template accepts
  a design on any spec.
* **The nested-Miller three-stage single-ended template is the most
  versatile**, with accepted designs on 9 of the 11 specs; it supplies 13 of
  ``highspeed``'s 15.  At the other end, ``lowpower`` (1 mW) is met almost
  only by one- and two-stage single-ended designs (50 of 51).
* **One-stage designs reach 80 dB but not 100 dB**: 56 % of the one-stage
  sample meets ``highgain``, none meets ``precision`` or ``ultragain``.
* **Bias-infeasible designs are mostly fully differential** at
  ``wideband``, ``highcmrr`` and ``tight`` (30–54 each): their outputs do not
  settle after the SPICE bias check's disturbance.  The 109 *unverified*
  designs are mostly nested-Miller single-ended at ``wideband``, ``tight``
  and ``highspeed``, where the AC bench discarded an implausible phase at the
  0 dB crossing and so measured no GBW or phase margin.

.. include:: spec_sweep/tables.inc
