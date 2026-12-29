Predicted vs. measured metrics
==============================

How far the gm/Id sizer's **predicted metrics** land from the ngspice
**measured metrics** of the same sized circuit, across every topology template
on GF180MCU.  Every number on this page is a **prediction error**, signed
*measured − predicted*: a positive error means the model under-predicted.
Gain, CMRR and PSRR errors are in dB, phase margin in degrees, output swing in
volts, and GBW, slew rate and power as a percentage of the predicted value —
those span decades across templates, so an absolute error would mean little.

Each table gives the **median** (the model's systematic bias), the **p10–p90**
spread, and the **worst** single error.  The `interactive explorer
<prediction_error_explorer/index.html>`__ plots every circuit's predicted
against measured value per metric; hover a point to see which circuit — and
which slot variants — it is.

The tables and figures are a checked-in snapshot.  Re-render them with
``python scripts/gen_prediction_error.py render`` (needs ``uv sync --group
docs-data``) and re-sample with its ``run`` command; see the script's
docstring.

Key observations
----------------

From the run recorded below (commit ``74feba7``, 1,254 circuits, 910
simulated).  These notes are hand-written; re-check them when the snapshot is
regenerated.  Every circuit is sized as in the run before it (commit
``4b0236f``), and every measurement the two runs share agrees to 14 digits.
Three things moved.  Two are predictions: the output swing of an unbuffered
three-stage amplifier (#560), and the PSRR+ of a fully-differential or
telescopic-load amplifier with a cascoded second stage (#561).  The third is
one verdict: a buffered nested-Miller fully-differential design whose
outputs the SPICE bias check found oscillating, 39 mV peak to peak, under
ngspice 44.2 passes the check under 45.2, and is measured.

* **Fully-differential results cover only resistive-sense CMFB designs.**
  The sizer knows a difference-difference (DDA) CMFB holds the output
  common mode only within ±0.24 V of mid-supply (#276), so it rejects all 311
  sampled DDA designs against this page's 1.1 V / 2.0 V swing spec — they
  are most of the *Bias-infeasible (sizer)* column below.  Each
  fully-differential template keeps 38–54 resistive-sense designs of its
  100.
* **Half of the multi-stage sample has the cascoded gain stage** (#544,
  :ref:`gmid-cascoded-stage`): 616 of the 1,200 two- and three-stage
  circuits, 423 of them simulated, against 433 of the 584 without it.  The
  stage measures a median gain of 138 dB where the plain stage's designs
  measure 120 dB, and it is read as closely: gain −0.2 dB at the median
  (p10 −3.8 dB), GBW −5 %, phase margin −0.5° (p10–p90 −3.0…+1.0°), power
  +1.3 %, output swing within 0.15 V.  Three things are particular to it:

  - The sizer turns away 29 of its sizings because its open-loop model
    predicts an oscillation: 13 nested-Miller and 4 reversed-nested-Miller
    buffered single-ended designs, and 5 and 7 of their fully-differential
    forms.  Behind an output follower the stage's output carries almost no
    capacitance, the Miller loop around the stage is fast, and the
    cascode's pole falls inside it.
  - 27 of the 423 simulated designs do not settle after the slew bench's
    step, so they have no slew rate, though the open-loop sweep reads a
    healthy phase margin.  Nine are unbuffered nested-Miller designs, each
    with a bare Miller capacitor around the cascoded third stage (all 36
    such designs with a resistor in series with that capacitor settle);
    16 are buffered three-stage designs, the one new to this run among
    them, and 2 are unbuffered fully-differential nested-Miller ones.
  - Five unbuffered nested-Miller designs measure a phase margin far under
    their prediction: four predicted at 98° measure 28–39°, and one
    predicted at 34° measures 12°.
* **Every simulated circuit counts for gain and GBW** (910), and 898 for
  phase margin: 12 one-stage designs with a resistor load have no mirror
  pole to place one from.  No design sits above the open-loop bench
  ceiling, which follows each design's GBW (#292); the highest measured
  gain is 190 dB.
* **Gain lands within ~2.4 dB (median) on every template** (pooled −0.5 dB,
  p10 −4.1 dB), from −2.1 dB and −2.4 dB on the buffered two-stage and
  nested-Miller fully-differential templates to +1.4 dB on unbuffered RNMC
  single-ended.
  One-stage designs read 1.4 dB low.  A buffered design's prediction now
  counts its output follower's gain, 0.2 to 1.1 dB under 1 (#544): the
  buffered single-ended templates read 1.3, 1.8 and 0.2 dB low (were 2–3 dB).
  The buffered RNMC templates keep a tail to −11…−13 dB.
* **GBW is within 3–7 % (median) on every template** (pooled −5 %).  The
  5 % does not come from the gate capacitances: reading each gate's
  AC-measured ``Cgs``, overlaps included, in place of the intrinsic one from
  ``fT``, and a two-stage amplifier's second-stage ``Cgd`` across ``Cc``,
  moves no template's median by more than 0.3 points (#469).  37
  single-ended designs with a resistor first-stage load read the other
  way, measuring 10–25 % above the prediction.
* **Phase margin is within ±1.8° (median) on every template** (pooled
  −0.4°, p10–p90 −2.6…+1.2°).  One-stage designs read 1.8° low.  Unbuffered
  two-stage designs read 1.7° low, and it is the cascoded stage's doing:
  3.1° low with it and 0.8° without on the single-ended template, because
  the signal device under a cascode has about 6 % less ``gm`` than the
  table says (:ref:`gmid-cascoded-stage`).  Five unbuffered nested-Miller
  designs with the plain stage are predicted at 40–45° but measure 93–94°
  (worst +55°).  The bench now measures phase from the true DC phase
  (#544): its sweep starts at 1 mHz, and a design above about 160 dB
  already lags there, which used to read its margin 1° or more high.
* **Slew rate is within ±5 % (median) on 10 of 13 templates** (pooled +3 %,
  p90 +10 %, worst +57 %).  The bench gives no slew rate to an output that
  oscillates after the step: 4 one-stage designs and the 27 with the
  cascoded stage above.  The misses — two-stage and unbuffered NMC
  single-ended at +8 % and +12 %, unbuffered RNMC single-ended at −7 % — come
  from multi-phase large-signal edges rather than a missing current limit.
  One-stage resistor-loaded designs read up to ~30 % low (p10 −27 %),
  likely the current the load resistor itself draws during the edge.
* **Power is within 1.3–2.3 % (median) on every template** (pooled +1.8 %,
  p10–p90 +0.6…+3.5 %, worst +5.3 %).  The prediction sums the current
  leaving the positive rail, as the bench measures it (#291); the off-chip
  reference current is left out of both.
* **Output swing is within 0.22 V (median) on every template**, and on the
  safe side: the model predicts slightly less swing than SPICE measures
  (pooled +0.15 V at the top, −0.16 V at the bottom).  An unbuffered
  three-stage amplifier's swing is now read off the devices of its output
  branch, where it was read off its second stage's (#560).  On those 299
  designs the error, 10th to 90th percentile, went from +0.06…+0.27 V to
  +0.08…+0.22 V at the top and from −0.27…−0.03 V to −0.22…−0.09 V at the
  bottom; the nested-Miller single-ended template's median went from
  +0.24 V to +0.15 V.  A buffered
  fully-differential design's two outputs swing as mirror images around
  mid-supply, so the follower's tighter side bounds both (#283).  The
  cascoded stage is read like the plain one: the bench follows the output
  past the cascode's knee, and its swing moves by about 0.05 V.  The
  largest misses, 0.37–0.50 V, are five nested-Miller single-ended designs,
  two of them buffered.
* **Single-ended CMRR and PSRR+ are within ~2 dB (median) on every
  single-ended template**, one-stage PSRR+ aside at −3.4 dB.  They come
  from a DC solve of the whole sized circuit (#294): on the 416 single-ended
  designs without a telescopic cascode load, CMRR lands at −1.0 dB median
  (p10–p90 −19…+8 dB) and PSRR+ at −0.7 dB (−5…+4 dB).  The 217 telescopic
  designs are deliberately kept on the old closed form: the solve cannot
  see the ~1 mV drain imbalance that sets their floor and would
  over-predict them.  The closed form under-predicts their CMRR by 40 dB at
  the median, and the PSRR+ of the 148 with a plain second stage by 41 dB.
* **A cascoded second stage's PSRR+ is now read too high.**  The closed
  form reads the stage's load through its cascode since #561, which lifts
  the predicted PSRR+ of the 164 simulated designs it applies to by
  52–57 dB, to 103–120 dB.  The bench does not follow.  The 69 telescopic
  single-ended ones measure 67–133 dB (93 dB at the median): the prediction
  was 33 dB under at the median and is now 24 dB over, and 46 dB over at
  the 10th percentile.  The 95 fully-differential ones measure 31–82 dB
  (70 dB at the median), about what the designs with a plain second stage
  measure, and every one is over-predicted, by 22–88 dB and 43 dB at the
  median.  What bounds both groups, a drain imbalance and device mismatch,
  is in the bench and not in the closed form.
* **Fully-differential CMRR stays under-predicted** by 27–35 dB (median),
  and so does the PSRR of the 182 fully-differential designs with a plain
  second stage, by 21 dB.  The bench reports the worst of eight PDK
  mismatch draws (#261); the model has no mismatch term, and the technology
  files carry no mismatch coefficients to build one from.  With the
  cascoded second stage read high, the fully-differential templates' median
  PSRR error runs from −27 dB to −22 dB on the four templates that have the
  stage second (two-stage and reversed nested-Miller) and is +22 dB and
  +24 dB on the two nested-Miller ones, where it can only be third.

.. include:: prediction_error/tables.inc

LDO regulators
--------------

The same comparison for the LDO circuit type (:doc:`theory/ldo_sizing`):
every LDO the synthesizer builds, sized by ``size_ldo`` and measured by
``simulate_ldo`` at the LDO benchmark (``examples/ldo_specs/spec_gf180.yaml``,
#392, with the 50 mV droop bound of #395).  Errors are *measured −
predicted*, as above: dropout in volts, loop gain and PSRR in dB, phase
margin in degrees, and line regulation, load regulation, quiescent current
and load-transient droop as a percentage of the prediction.
Re-render with ``python scripts/gen_prediction_error.py render --type ldo``
and re-sample with its ``run --type ldo --n 324``.

Key LDO observations
~~~~~~~~~~~~~~~~~~~~

From the run recorded below (commit ``db629f4``, 972 LDOs, 568 simulated: 16
with a one-stage error amplifier and no pass-gate buffer, 18 with a buffer,
276 with a two-stage error amplifier, and with an NMOS pass device 24 behind
a one-stage and 234 behind a two-stage error amplifier).  These notes are hand-written;
re-check them when the snapshot is regenerated.  The first group is about the
two one-stage templates, the second about the two-stage one (#398), and the
third about the 324 two-stage LDOs whose second stage is the cascoded one
(#548).  The first two groups count the 648 LDOs without that stage, 340 of
them simulated: their rows are the same, to the last digit, as before it
was let in.  The 162
capacitor-less LDOs (#396) never reach SPICE at this benchmark: its 1 µF
output capacitor is no small one, and the sizer turns every one of them away
for needing hundreds of nF across the pass device.  They have a benchmark of
their own, below.

* **74 of the 108 one-stage LDOs never reach SPICE**, rejected by the sizer's
  own checks.

  - **Without a buffer, 38 of 54:** the 30 with a PMOS-input error
    amplifier cannot swing the pass gate high enough to turn the pass device
    down at light load (their output tops out near ``vref + |Vgs|``), and 8
    have a cascode tail with no headroom at the 1.2 V reference.
  - **With a buffer, 36 of 54:** the follower sits the error amplifier's
    output 0.78 V below the pass gate, which swaps the usable half.  16 with
    an NMOS-input error amplifier cannot go low enough to turn the pass
    device fully on at dropout, 12 PMOS-input telescopic ones still fall
    short at the top, and the same 8 cascode tails have no headroom (their
    NMOS-input amplifiers could not go low enough either).

* **The buffer lifts the cascode loop's phase margin from 5–6° to 38–40°,
  short of the 45° floor.**  The six buffered folded cascodes measure
  102–107 dB of loop gain, about 1 mV of droop and 73–94 dB of PSRR.  Four
  of them miss only the margin, at 177–198 µA of quiescent current.  The two
  with a cascode tail carry 215 µA at the spec's own bias, and measure
  218 µA against the 200 µA bound.
* **The bias loop no longer spends current on a margin that does not
  follow it** (#459).  A buffered cascode's margin does not move with the
  error amplifier's bias, and the loop used to raise the bias until the
  200 µA budget was spent: those four measured 202–203 µA.  It now drops a raise
  that gains under half of what its two-pole estimate promised.  The
  unbuffered cascode loads stay at the spec's bias too, at 87–168 µA where
  they measured 196–204 µA; their margin is 5–6° either way.
* **The phase margin follows the measurement within 2° on most LDOs, where
  a second pole sets it too** (#459).  The gm/Id table now holds the gate's
  capacitances as an AC signal sees them, the overlaps over the source and
  the drain included; before, the model left those out and read these
  margins 4–8° high.  On the unbuffered mirror-load error amplifiers, whose
  output resistance puts the pass-gate pole near the loop's crossover, the
  measured margin is 1.3–1.7° above the prediction, and 1.0–3.6° below with
  a degenerated input pair.  On the buffered cascodes, where the pole is at
  the error amplifier's own output, it is within 1.4° either way; on the
  unbuffered cascode loads within 0.6°, and on the resistor loads within
  0.5°.  The sizer sizes to the floor plus a 2° design margin
  (``PM_MODEL_MARGIN_DEG``, 5° before), enough for the plain mirror loads
  (48.8° and 49.2°) and one degenerated one (46.6°) but not the other
  (44.0°).
* **A buffered mirror load is stable but lets the supply through.**  The six
  PMOS-input mirror-load LDOs behind a buffer measure a 90° margin and 54 dB
  of loop gain, but only 28–31 dB of PSRR and 29–39 mV/V of line regulation.
  Their error amplifier's output is referred to ground, so the pass gate
  does not follow the supply as it does behind a PMOS mirror, and the loop
  has to correct all of it.  Their dropout reading, 0.69–0.94 V, is the same
  effect: the output is 1 % low long before the pass device runs out of
  headroom.
* **The predicted dropout follows the bench** (#483).  The sizer now
  settles the error amplifier at lowered supplies and finds where the output
  leaves its 1 % band (:func:`~circuitgenome.sizer.ldo.reach.dropout`); it
  used to give the pass device's ``Vdsat``, 236 mV on every LDO.  Without a
  buffer, the mirror and telescopic loads pull the pass gate far down and
  hold the output into triode: 64–67 mV measured, read within 3 mV (one,
  which does not settle, keeps the ``Vdsat``).  An unbuffered folded
  cascode's output cannot go as low: 0.38–0.45 V, read 0.12–0.13 V low.  The
  resistor loads' 29–38 dB of loop gain lets the output drift with the
  supply, so it is 1 % low at 0.60–1.45 V, read within 0.19 V.  The
  buffered mirror and cascode loads, PMOS-input, run their input pair out of
  headroom on the falling supply first: 0.65–0.94 V of dropout, read
  33–124 mV low.  The bench caught only a falling output before, and read
  the buffered cascodes at 114 mV.
* **The load-transient droop is predicted within 22 % without a buffer.**
  Every unbuffered LDO measures 0.78–1.12 times its predicted droop, over
  droops from 9 mV to 0.52 V.  The mirror and cascode loads dip 9–12 mV and
  recover: the race for the pass gate sets their droop.  The resistor loads,
  with an error-amplifier gain of 1–3, settle 0.19–0.52 V low and miss the
  50 mV bound: holding the gate sets theirs.  The mirror loads read 10–12 %
  and the cascode loads 17–22 % under the prediction, the side a pass gate
  that starts further off than the gm/Id table's edge would err on.
* **Behind a buffer the droop model is rougher.**  It takes the follower as
  instant.  The buffered mirror loads dip 14–16 mV, 1.3–1.4 times the
  prediction, the follower's own delay.  The buffered cascodes dip about
  1 mV, half the 1.9–2.2 mV predicted: at that size the capacitor's series
  resistance, 0.5 mV, is most of it.  The resistor loads stay within 13 %.
* **The droop does not see the phase margin.**  The unbuffered cascode loads
  dip little, at 9–12 mV, with a measured margin of 5–6°: they ring after
  the dip, which a droop bound alone does not catch.  The phase-margin floor
  rejects them.
* **Loop gain, regulation and quiescent current follow the measurement
  closely**: loop gain within about 1 dB except on the unbuffered cascode
  loads, which the model over-predicts by 2–5.5 dB; PSRR within 1 dB and
  quiescent current within 1.8 % at the median.  The buffered cascodes are
  the exception for PSRR: they measure 6–12 dB under their 86–101 dB
  prediction.
* **The benchmark accepts 3 of the 108 one-stage LDOs**, all unbuffered
  mirror loads, in ``design --all --type ldo``.
* **With** ``--retarget-rounds 3`` **it accepts 4.**  The other degenerated
  mirror load, at 44.0°, clears the 45° floor after one round of a raised
  phase-margin target (#401), at 46.5°.  The loop also runs on the 14
  cascode loads that miss the margin and fixes none: their margin does not
  follow the bias current.
* **With** ``--knob-search-budget 10`` **as well it still accepts 4.**  The
  knob search used to fix five of the six buffered folded cascodes, from
  38–40° to 46–58°, but all six also miss the dropout: their PMOS input pair
  runs out of headroom as the one supply falls, at 0.65–0.83 V, which the
  bench used to miss (#483).  No knob moves it that far.
* **The other misses are out of the knobs' reach.**  They are the 10
  resistor loads (loop gain and the output error), the 6 buffered mirror
  loads (PSRR, line regulation, the output error and the dropout), the 6
  buffered folded cascodes (the dropout) and the 8 unbuffered cascode loads,
  whose margin is 5–6° (the 4 folded ones miss the dropout too).

The two-stage error amplifier (``ldo_two_stage_ea``):

* **A second stage gets 138 of the 162 to SPICE.**  Its common-source output
  swings nearly rail to rail, so no LDO is turned away for an error amplifier
  that cannot reach the pass gate.  The 24 the sizer still rejects have a
  cascode tail with no headroom at the 1.2 V reference.
* **The compensation rule holds the margin near 71°, and the model follows
  it.**  The 92 LDOs whose compensation has a series resistor measure
  69–74°, between 2.9° under and 0.6° over the prediction (1.3° under at the
  median).  Their loop gain, 68–147 dB, reads 1.7 dB under at the median and
  at most 3.9 dB under.
* **A plain Miller capacitor leaves almost no margin.**  The 46 with no
  resistor have no zero to place and measure 1–26°, 1.2° at the median.  The
  model reads their margin within 2.7° as well, so the sizer knows: it
  warns, and the 45° floor rejects all but the knob search's one find.
* **The droop is predicted within 8 % where the resistor sets it.**  With a
  series resistor the gate moves at once, and the dip is the gate's swing
  over the amplifier's flat gain: 0.92–1.08 times the prediction on 72 of
  the 92, at 5.5–6.4 mV.  The other 20 have a resistor-load first stage and
  dip 7.8–11.7 mV, 1.26–1.76 times the prediction.  Without the resistor
  the first stage has to charge the capacitor, and the model reads that
  race 0.75–1.09 times (0.79 at the median).
* **PSRR is read high on telescopic first stages.**  They measure 7–48 dB
  under their prediction.  The mirror, resistor and folded-cascode first
  stages are between 15 dB under and 8 dB over.
* **A PMOS-input folded cascode or resistor load runs out of headroom
  before the pass device.**  Its pair needs the supply well above the 1.2 V
  reference, so as the supply falls the amplifier stops first: these LDOs
  read a dropout of 0.68–1.34 V and miss the 0.3 V bound, and the sizer
  reads it within 86 mV.  The mirror and telescopic loads, of either input,
  hold the output into the pass device's triode region and read 0.04 V,
  predicted within 3 mV.
* **The benchmark accepts 40 of the 162**, every one with a series resistor,
  and **60 with** ``--retarget-rounds 3 --knob-search-budget 10``.  The
  resistor-load first stages miss the output-error bound (#482).  The knob
  search finds 20, 19 of them at its first pick.  The retarget loop finds
  none: a two-stage LDO that misses does not miss a target the sizer steers
  on by a small gap.
* **The NMOS pass device (#399) runs here from one supply.**  This benchmark
  has no auxiliary rail, so its error amplifier shares the 3.3 V supply with
  the pass device; 24 of the 54 reach SPICE.  Their phase margin is read
  within 3° (0.1° at the median), their loop gain 6 dB high at the median
  (at most 8 dB), and their line regulation about half what they measure.
  None is accepted, with or without the searches: the follower's gain is
  under one, and a one-stage error amplifier does not make up the 40 dB of
  loop gain (:ref:`ldo-nmos-pass`).
* **A two-stage error amplifier makes the NMOS pass device work** (#478).
  144 of the 162 reach SPICE.  With a series resistor in the compensation
  they measure 72–75°, and the model reads the margin within 0.3° at the
  median (0.5° under to 1.0° over), the loop gain 1.6 dB high and the droop
  0.91–1.23 times; behind a plain Miller capacitor the margin is 2–87°, read
  within 0.1° at the median.  Line regulation is read about 1.7 times low.
  The benchmark accepts **40 of the 162**, and **75** with
  ``--retarget-rounds 3 --knob-search-budget 10`` (35 after the knob
  search, none after retargeting); the 20 more with a resistor-load first
  stage miss the output-error bound (#482).
* **The output's DC level sets the resistor loads apart** (#482).  Each of
  the 82 LDOs with a resistor-load error amplifier holds the output
  45–345 mV off its 1.8 V target, 2.5–19 %, and misses the 18 mV (1 %)
  bound; so do the 6 buffered NMOS-mirror ones, at 32–39 mV.  The other 252
  sit within 10 mV.  A resistor load's gain is a few, so the error
  amplifier's inputs part by tens of millivolts to put the pass gate where
  it must be.  The sizer reads the level on 335 of the 340
  (:func:`~circuitgenome.sizer.ldo.reach.output_error`): within 1.2 mV on
  the mirror and cascode loads, within 3.2 mV on the buffered mirrors, and
  the resistor loads measure 0.76–1.16 times the prediction, except behind
  a one-stage amplifier and an NMOS pass device, where it reads 2 of 6,
  55–90 mV high.  One cascode load does not settle on the I–V table.
* **All six templates together: 83 of 648, and 139 with both searches.**

The cascoded second stage (#548), in ``ldo_two_stage_ea`` and
``ldo_two_stage_ea_nmos_pass``:

* **The LDO sizer takes it as it is.**  Behind a PMOS pass device the same
  138 of 162 reach SPICE as with the plain stage, and the same 24 cascode
  tails are turned away.  The compensation rule gives the plain stage's
  network, and the margin is read as closely: 0.6° over the measurement at
  the median, between 1.4° over and 0.4° under from the 10th to the 90th
  percentile, where the plain stage's is 0.9° over.
* **It adds 16 dB of loop gain nobody needs, read 3.4 dB high.**  The
  median loop gain goes from 132 dB to 148 dB.  The model reads a cascoded
  stage's gain high, as in the op-amp: 3.4 dB at the median against 1.7 dB
  for the plain stage, and 7 dB behind an NMOS pass device.
* **Its two bias legs cost 60 µA at the median, and the benchmark's 200 µA
  bound decides.**  The median quiescent current goes from 169 µA to
  229 µA; 121 of the 138 are over the bound, against 59.  The benchmark
  accepts **8 of the 162**, all on a resistor tail, which has no bias leg of
  its own, where it accepts 40 with the plain stage.  For four of the eight
  the sizer has no output-error prediction (their operating point does not
  settle on the I–V table), so their predicted verdict is a miss.
* **Behind an NMOS pass device it loses reach.**  The pass gate of a
  follower has to go up to 2.93 V here, and a cascode in the stage's
  pull-up takes headroom from the top of its swing: 54 more are turned
  away for an output that stops at 2.80 V or 2.90 V, 90 of 162 reach SPICE
  against 144, and the benchmark accepts **4**.
* **Three lose their operating point in the loop-gain bench.**  Their loop
  gain reads −65 dB and no phase margin, while the LDOs that differ from
  them only in the compensation network, and so have the same DC circuit,
  measure 118 to 152 dB.  At 150 dB of loop gain ngspice's operating point
  is fragile; the designer counts the three as not verified, never as
  accepted.
* **With it: 95 of 972.**  The searches were not re-run on the cascoded
  stage's LDOs.

.. include:: prediction_error/ldo/tables.inc

Capacitor-less LDOs
-------------------

The same LDOs again, sized and measured at the capacitor-less benchmark
(``examples/ldo_specs/spec_gf180_capless.yaml``, #396): the LDO benchmark
with 100 pF and no series resistance on the output, and a 0.45 V droop
bound.  Errors are taken as in the LDO section.  Re-render with
``python scripts/gen_prediction_error.py render --type ldo-capless`` and
re-sample with its ``run --type ldo-capless --n 324``.

Key capacitor-less LDO observations
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

From the run recorded below (commit ``74feba7``, 972 LDOs, 616 simulated: 48
capacitor-less, 276 with a two-stage error amplifier, 16 one-stage without a
pass-gate buffer, 18 with one, and with an NMOS pass device 24 behind a
one-stage and 234 behind a two-stage error amplifier).  These notes are hand-written; re-check
them when the snapshot is regenerated.  The counts "of the 162" below are of
the LDOs without the cascoded second stage (#548).  This run differs from
the one before it (commit ``db629f4``) in one column, the droop: the bench
now steps the load in a thousandth of the 180 ns it follows a 100 pF output
for, where it took 100 ns (#564).  Every other measurement and every
prediction agrees with that run's to eight digits.

* **114 of the 162 capacitor-less LDOs never reach SPICE**, for the plain
  one-stage LDO's reasons: 90 have a PMOS-input error amplifier that cannot
  swing the pass gate high enough, and 24 a cascode tail with no headroom.
* **The compensation rule holds the margin at 68–84°, and the model reads it
  within 3.2°.**  The 48 measure between 0.6° and 3.2° over their
  prediction, 1.8° at the median.  Their loop gain, 29–97 dB, reads 1.6 dB
  under at the median and at most 5.5 dB under.
* **The droop is the pass gate's swing, as predicted.**  They dip
  365–447 mV, 0.96–1.09 times the prediction (1.08 at the median), and all
  48 stay under the 0.45 V bound.  The 16 with the capacitor alone in the
  network measure 0.96–0.99 times.  The 32 with a resistor in series with it
  measure 1.07–1.09 times: the prediction has the capacitor pull the pass
  gate as fast as the output falls, and the resistor slows that pull
  (:ref:`ldo-capless`).  With the 100 ns edge of the run before this one
  they read 322–415 mV, 0.86–0.99 times: on 100 pF the output was already
  falling while the load was still stepping.
* **The benchmark accepts 24 of the 162**, in
  ``design --all --type ldo --spec examples/ldo_specs/spec_gf180_capless.yaml``:
  the NMOS-input error amplifiers with a mirror or a wide-swing telescopic
  load, with each of the three compensation networks.  They measure
  62–95 dB of loop gain, a 70–76° margin and a 365–419 mV droop.  Of the
  other 24 that reach SPICE, the 12 resistor loads miss the loop gain and
  what follows from it, and the 12 folded cascodes miss only the dropout, at
  0.38–0.45 V.
* **The NMOS pass device behind a two-stage error amplifier works on 100 pF
  too** (#478): it accepts **40 of the 162** (the resistor-load first stages
  miss the output-error bound, #482).  With the searches the run before
  this one accepted 72; they were not run again on the new load step.  A
  follower drives the output from a low resistance, ``1/gm``, so the
  output's pole stays fast on a small capacitor, and the error amplifier's
  compensation sets the loop.  With a series resistor they measure
  105–118°, read 1.0° high at the median, and dip 0.23–0.29 V, under the
  0.45 V bound.
* **The cascoded second stage changes none of this** (#548).  Behind an
  NMOS pass device it is accepted on 4 of its 162, for the quiescent
  current its two bias legs add; behind a PMOS pass device all 138 that
  reach SPICE miss the droop, as with the plain stage.
* **No other template is stable or quick enough on 100 pF.**  None of the
  other 486 LDOs is accepted; the 24 with an NMOS pass device behind a
  one-stage error amplifier that reach SPICE miss the loop gain, the phase
  margin or both.

  - **One-stage, no buffer:** the 16 that reach SPICE measure a margin
    between 2° and 65°, and 13 miss the 45° floor.  On this small capacitor
    a higher bias current costs a mirror-load loop margin, and the bias loop
    used to raise it all the same: three of them measured 33–42° at
    178–203 µA, and now measure 41–51° at 31–107 µA (#459).  All 16 miss
    the droop as well, at 0.88–1.76 V; the 100 ns edge had read five of
    them at 0.40–0.44 V, inside the bound.
  - **One-stage, buffered:** no loop is stable enough: 13 of the 18 measure
    a negative margin, one 9.5°, and 4 cannot be measured at all.
  - **Two-stage:** the compensation rule still holds the margin on the 91
    networks with a resistor the bench can read, at 52–68°, but every one of
    the 138 misses the droop.
    They dip 0.93 V or more, 1.3–7.1 times the prediction: the model has the
    resistor move the gate at once, and on 100 pF the output has fallen
    before the second stage can.

.. include:: prediction_error/ldo_capless/tables.inc

Comparators
-----------

The same comparison for the comparators, StrongARM and double-tail (:doc:`theory/comparator_sizing`):
every comparator the synthesizer builds, sized by ``size_comparator`` and
measured by ``simulate_comparator`` at the comparator benchmark
(``examples/comparator_specs/spec_gf180.yaml``, #418, with the 10 mV offset
bound of #424, the 1.35–1.95 V input common-mode range of #427, the 20 fC
kickback bound of #426 and the 1 mV noise bound of #425).  Errors
are *measured − predicted*: as a percentage of the prediction for the delay,
energy, reset time, offset, kickback charge and noise, and in volts for the
two ends of the input common-mode range.  Re-render with
``python scripts/gen_prediction_error.py render --type comparator`` and
re-sample with its ``run --type comparator``.

Key comparator observations
~~~~~~~~~~~~~~~~~~~~~~~~~~~

From the run recorded below (commit ``424cf28``, 24 comparators, 17 counted).
These notes are hand-written; re-check them when the snapshot is regenerated.
This is the first run with the delay and the offset read from the sized
comparator's decision (#459): the sizer follows one decision through the
clock's edge with the currents the devices really pass, instead of working
both out from the current the rules size for
(:ref:`comparator-decision`).  Unless it says otherwise, a note is about the
16 StrongARMs, of which 11 count; the eight double-tail comparators (#428)
have their own notes at the end.

.. note::

   This run predates #565 for the StrongARMs' predicted energy.  The model
   then counted one of the input pair's two drains.  Counting both raises
   the predictions by 21–29 %, so the eleven counted StrongARMs draw
   1.57–1.81 times their prediction, not the 1.90–2.26 times the energy
   notes and the table below give.  Nothing else in the run moves.

* **Five do not size, and two decide the wrong way.**  The sizer now knows
  which comparators cannot meet the 1 ns delay with its margin and the 10 mV
  offset together, and refuses them: the two PMOS-input StrongARMs with the
  four-switch reset and no buffer, the buffered degenerated PMOS-input one
  with that reset, and the two buffered PMOS-input double-tails.  The two
  PMOS-input StrongARMs with the two-switch reset and no buffer size, but
  only with input devices 71 and 104 µm wide, and those get two of the
  bench's four decisions wrong: their reset takes 2.8 and 4.1 ns, not the
  1 ns the reset rule sized for.  They are left out of the error tables,
  since the models describe a correct decision.
* **The offset is predicted within 15 %.**  Every counted comparator
  measures 0.85–1.06 times its predicted offset, with a median 6 % under.
  The bench's own figure is uncertain by about 13 %, since it is the spread
  of 32 mismatch draws.  The sizer aims at 9 mV, the bound less its margin,
  and every counted comparator measures 6.9–9.5 mV, inside the 10 mV bound.
  In the previous run two buffered StrongARMs missed it, at 10.8 and
  11.4 mV.
* **The two-switch reset hides the stacked devices' mismatch.**  The
  buffered StrongARMs with the two-switch reset are predicted at 8.1–8.4 mV
  and measure 6.9–7.9 mV, nearly all of it the input pair's 7.8 mV.  Their
  input pair's drains are recharged through the latch's stacked devices,
  each until its own device turns off, so a stacked device's threshold error
  is already in its node when the next decision starts.
* **The delay is read 7–27 % short.**  Every counted StrongARM takes
  1.07–1.27 times its predicted delay, with a median of 1.14.  The previous
  model read NMOS-input ones at 0.4–0.7 times and PMOS-input ones at up to
  1.6 times.  The decision model leaves out the capacitance between a gate
  and its drain; the sizer carries a 20 % delay margin for it.
* **Finding: the delay needs the gate-drain capacitance.**  A gate-drain
  capacitance in the technology's tables (#459, item 4) would let the
  decision model carry it, and the delay margin shrink.
* **The common-mode range stops short on the tail's side, and two stop
  short of the far rail.**  Away from the tail, nine of eleven reach the
  rail the model predicts.  The two unbuffered NMOS-input ones with the
  two-switch reset work only up to 1.72 and 1.79 V, short of the 1.95 V the
  benchmark asks for.  On the tail's side the buffered NMOS-input ones stop
  at 0.71–0.88 V, around the predicted 0.75–0.79 V; the unbuffered ones
  stop at 0.99–1.08 V, 0.2–0.3 V sooner than the headroom stack allows.
  The PMOS-input ones stop at 2.14–2.26 V against a predicted 2.37–2.40 V.
* **Finding: the range needs the decision.**  The predicted range reads only
  the headroom stack.  Following a decision at each input level, as the
  delay now is at ``vcm``, would give the range its delay edge.
* **The energy is under-predicted by about half, everywhere.**  Every counted
  comparator draws 1.90–2.26 times the predicted energy.  So uniform a gap
  points at something the closed form leaves out of every decision rather
  than a wrong capacitance.  The likely candidates are the winning side's
  swing (the model lets it dip by one threshold; both sides fall a long way
  before regeneration sorts them out) and the current that flows straight
  through the latch's inverters, and through the buffer's, while they
  switch.
* **Finding: the energy could be read from the decision too.**  The decision
  model already follows every node through a decision and the reset after
  it.  Adding up what the supply delivers along the way would replace the
  closed form.
* **The two-switch reset is slower than predicted.**  It takes 1.5–2.8 times
  the predicted reset time: its outputs recharge the unreset internal nodes
  through the latch's stacked devices on the way up, a load the reset rule
  does not see.  The four-switch resets land within 1.2–1.5 times their
  prediction.
* **The kickback charge is read about a tenth low.**  Every counted
  comparator takes 0.97–1.24 times its predicted charge, 11–16 fC, with a
  median 9 % over.  The prediction is the gate oxide charged to the input's
  level.  The NMOS-input ones with the four-switch reset are furthest over,
  at 1.24 times: the drain's swing reaches the gate through the gate-drain
  overlap, and after a reset the tail node floats past the input's level.
* **Finding: the PDK's NMOS takes more charge per micron above 10 µm.**  Its
  model card changes there: a 13.7 µm device draws 2.85 fC/µm against
  2.47 fC/µm at 5.1 µm, all of the difference in the drain's overlap.  None
  of the counted comparators' NMOS input devices is that wide.
* **Behind a resistance the kick's height does not follow the charge.**  With
  1 kΩ in series with each input, the input nodes move by a height that
  follows how fast each clock edge moves the tail node (37–144 mV in the
  run before this one).  The models predict the charge only.
* **The noise is read within about 25 % where the reset is complete.**  The
  nine StrongARMs with a buffer or the four-switch reset measure 0.75–1.14
  times their predicted noise.  The closed form now reads the input pair's
  ``gm`` at the current the tail switch really passes; with the rules'
  current it read the NMOS-input ones up to 1.7 times low.
* **It is read low on the unbuffered two-switch reset.**  The two unbuffered
  NMOS-input StrongARMs with that reset measure 1.69 and 1.77 times the
  prediction.  The stacked devices and the reset switches each add noise the
  closed form leaves out.
* **A buffer makes a StrongARM noisier.**  Behind a buffer the latch's nodes
  carry only the buffer's gates, a few fF, so they hold little signal
  charge per volt: the buffered StrongARMs measure 0.64–1.73 mV, the
  unbuffered ones 0.43–1.17 mV.
* **The benchmark accepts 1 of the 16 StrongARMs**: the buffered PMOS-input
  one with the four-switch reset, at 186 fJ, 9.3 mV of offset and 0.68 mV of
  noise.  It is the one the previous run accepted.  The delay, the reset,
  the offset and the kickback bounds now reject none of the eleven that
  count.

  - **Unbuffered designs, all rejected:** the four NMOS-input ones miss the
    200 fJ energy bound at 248–271 fJ; the two with the two-switch reset
    also miss the upper end of the common-mode range, and one of them the
    noise.  Two decide wrong and two do not size.
  - **Buffered designs, six rejected and one not sized:** the four with the
    two-switch reset miss the 1 mV noise bound at 1.47–1.73 mV, two of them
    the energy too, at 206–208 fJ; the two NMOS-input ones with the
    four-switch reset miss the energy alone, at 242 and 252 fJ.

* **Finding: the energy and the noise now decide the benchmark.**  Both are
  judged, not sized to.  The energy is read at half its value, so the sizer
  cannot tell that 248–271 fJ designs miss a 200 fJ bound.  A sizer that
  held the latch's nodes to the noise bound would widen the four two-switch
  buffered designs' latches.
* **Double-tail: all six that size decide right, and the delay is read
  23–35 % short.**  They take 1.23–1.35 times the predicted delay.  The two
  unbuffered PMOS-input ones, predicted at 0.79 ns, take 1.04 and 1.05 ns
  and miss the 1 ns bound: the 20 % margin does not cover them.
* **Double-tail: the offset is right for both polarities.**  The six measure
  8.8–9.5 mV against a predicted 9.0 mV, 0.98–1.06 times.  In the previous
  run the NMOS-input ones measured 20.7–43.4 mV against a predicted
  8.7–8.9 mV, 2.4–4.9 times: the model let the latch stage's input devices
  steer the outputs for the whole of their rise.
* **Double-tail: what the offset costs.**  The decision model gives the
  cross-coupled devices on the latch stage's tail a weight of 0.5–0.6 on an
  NMOS-input one: they feed the outputs all the while those rise.  To hold
  10 mV the search grows the latch stage until those devices are 4.4–7.7 µm
  wide, where the previous sizing left them at 1.7 µm.  The energy rises
  with them, to 576–865 fJ.
* **Double-tail: the energy is under-predicted as the StrongARMs' is.**
  They draw 1.65–1.87 times the prediction, 576–1167 fJ.
* **Double-tail: the reset is read short.**  It takes 2.2–2.9 times the
  prediction, though every one resets in 355–627 ps, inside the 1 ns bound.
  The precharge switches also bring back the tail node and the input pair's
  channels, which the model's drain capacitance leaves out.
* **Double-tail: the common-mode range.**  The NMOS-input ones work lower
  than predicted, down to 0.86–0.92 V against 0.96–1.05 V, and three of the
  four stop at 3.15–3.29 V, short of ``vdd``.  The two PMOS-input ones miss
  the delay at ``vcm`` itself and have no range.
* **Double-tail: the kickback charge** is read as the StrongARMs' is, at
  1.12–1.25 times the prediction.
* **Double-tail: the noise is read within a factor of 1.7.**  The six
  measure 0.35–0.60 mV, 0.90–1.64 times the prediction, and all are inside
  the 1 mV bound.  In the previous run the NMOS-input ones measured
  1.4–2.4 mV, 4.0–4.9 times the prediction: their latch stage was small
  against a preamp that ran on several times the rules' current.
* **The benchmark accepts none of the eight double-tails.**  All six that
  size miss the 200 fJ energy bound; the two unbuffered PMOS-input ones
  miss the delay and have no common-mode range.  The run as a whole accepts
  1 of 24.

.. include:: prediction_error/comparator/tables.inc

VCOs
----

The same comparison for the current-starved ring VCOs (:doc:`theory/vco_sizing`):
every VCO the synthesizer builds, sized by ``size_vco`` and measured by
``simulate_vco`` at the VCO benchmark (``examples/vco_specs/spec_gf180.yaml``,
#423, with the tuning-curve bounds of #431 and the phase-noise bound of
#430).  Errors are *measured − predicted*, as a percentage of the
prediction, except the tuning linearity's, which is a difference of two
ratios, and the phase noise's, which is in dB.  Re-render with
``python scripts/gen_prediction_error.py render --type vco`` and re-sample with
its ``run --type vco``.

Key VCO observations
~~~~~~~~~~~~~~~~~~~~

From the run recorded below (commit ``93e099b``, 6 VCOs, 3 counted).  Unless
it says otherwise, a note is about the four current-starved rings; the two
differential rings (#432) have their own notes at the end.  These
notes are hand-written; re-check them when the snapshot is regenerated.
This is the first run with a current-starved ring's frequency and power read
from the sized ring followed step by step (#459,
:doc:`theory/vco_sizing`), instead of from the closed form the sizing rules
work from.

* **The frequency at** ``vctrl_max`` **is read within 3 % on a ring starved
  on both rails.**  The 3-stage and the 5-stage one measure 353 and 350 MHz
  against a predicted 359, 0.98 and 0.97 times.  The closed form read them
  at 0.66–0.71 times: it has a stage switch on one constant current, where
  both of its branches conduct while its input is between the rails.
* **The design margin fell from 70 % to 20 %.**  The sizer aims the followed
  frequency 20 % above the bound (``F_MARGIN``).  The NMOS-only ring is the
  one that needs it: it measures 308 MHz against a predicted 358, 0.86
  times.
* **One ring no longer sizes.**  The 3-stage NMOS-only ring does not swing
  rail to rail at any starving length when followed, so the sizer turns it
  away.  In the previous run it was sized and then did not oscillate in
  ngspice.
* **Two rings still do not swing rail to rail at** ``vctrl_min``.  The
  3-stage ring starved on both rails and the 5-stage NMOS-only ring stop
  short of a rail at 1 V in ngspice, where the followed ring lets them
  through.  The followed ring reads the swing up to 0.4 V off, so it only
  rules out a ring that stays far from a rail.  They are left out of the
  error tables.
* **The low end is read 12 % low.**  The 5-stage ring starved on both rails
  measures 32.5 MHz at ``vctrl_min`` against a predicted 28.9.  The sizer
  now lengthens the NMOS-only ring's starving devices to bring its low end
  under the 50 MHz ceiling, which the closed form read 1.49 times low; at
  that length the ring stops short of a rail there.
* **The power is read a fifth low.**  Rings draw 1.21–1.29 times the
  predicted power; the closed form read them 1.44–1.75 times low.  The
  followed ring counts the current that flows straight through a stage while
  both its branches conduct.  What is left is likely the capacitance between
  a gate and a drain, which it leaves out.
* **The tuning curve is read within 5 %.**  The 5-stage ring starved on both
  rails tunes 172 MHz/V at its steepest, 0.96 times the predicted 180, with
  a linearity of 0.73 against 0.71.
* **The supply sensitivity is read within 5 % on both rails, and the
  NMOS-only ring's is now right in kind.**  The two rings starved on both
  rails move 96 and 137 MHz per volt of supply against a predicted 101 and
  134.  The NMOS-only ring moves 10 MHz/V against a predicted 1.5: its
  pull-up, the inverter's own PMOS, conducts harder as the supply rises and
  makes up nearly all of the slowdown, which the followed ring sees and the
  closed form, at 132 MHz/V, did not.
* **The period jitter is read within 7 % on the ring that counts.**  Under
  the bench's injected device noise the 5-stage ring starved on both rails
  shows 903 fs of period jitter against a predicted 971 fs, and
  −104.6 dBc/Hz at 1 MHz against −103.6.  The jitter is the closed form's
  share of its own period, at the followed period.  The other two rings
  that reach ``vctrl_max`` show 1.17 and 1.37 times their prediction.
* **Starving on both rails costs phase noise.**  The ring starved on both
  rails is about 5 dB noisier than the NMOS-only one.  Its rising edges are
  set by PMOS starving devices that mirror the current at a gm/Id of 6, a
  far noisier way to set a current than the NMOS-only ring's fully-on
  inverter PMOS.
* **Differential: the frequency is read within 12 %.**  The 3-stage and the
  4-stage differential ring measure 370 and 317 MHz at ``vctrl_max`` against
  a predicted 360, 1.03 and 0.88 times, and 48 and 43 MHz at ``vctrl_min``
  against 41.  A stage that switches like a resistor charging a capacitor
  is a close enough picture to size from as it is, with a 20 % design
  margin.
* **Differential: the supply moves the frequency a third as much.**  They
  measure 30.5 and 26.5 MHz per volt of supply, against 96 MHz/V for the
  5-stage ring starved on both rails.  The model predicts 10 MHz/V: it lets
  the supply in only through the tail device.
* **Differential: the tuning curve is straighter.**  They measure a
  linearity of 0.92 and 0.87 against the starved rings' 0.73, and tune 167
  and 144 MHz/V at their steepest against a predicted 170.
* **Differential: more power, read a fifth low.**  Every stage draws its
  tail current all the time: 1.64 and 2.03 mW, 1.27 times the predicted
  1.29 and 1.59 mW, against 0.96 mW for the starved ring.
* **Differential: more jitter.**  They show 4.45 and 2.65 ps of period
  jitter, −90.0 and −96.5 dBc/Hz at 1 MHz, against the starved rings'
  0.63–1.10 ps.  The stages' input devices are wide and amplify while a
  stage switches, and the output buffer adds its own.  The model reads the
  4-stage ring's within 3 % and the 3-stage ring's 1.7 times low: at
  370 MHz its outputs are closer to sine waves than the model has, and the
  buffer follows them only part of the time.
* **The benchmark accepts neither differential ring.**  Both miss
  the 1.5 mW power bound and the −100 dBc/Hz phase-noise bound; they meet
  every other one.
* **The benchmark accepts 1 of 6** in ``design --all --type vco``: the
  5-stage ring starved on both rails, at 350 MHz and 0.96 mW.  It meets the
  three tuning-curve bounds, at 172 MHz/V, 0.73 and 96 MHz/V against
  200 MHz/V, 0.5 and 120 MHz/V, and the −100 dBc/Hz phase-noise bound, at
  −104.6.  The 5-stage NMOS-only ring and the 3-stage ring starved on both
  rails do not swing rail to rail at ``vctrl_min``, and the 3-stage
  NMOS-only ring does not size.

.. include:: prediction_error/vco/tables.inc

Active filters
--------------

The same comparison for the active filters (:doc:`theory/filter_sizing`):
every low-pass filter the synthesizer builds, sized by ``size_filter`` and measured by
``simulate_filter`` at the filter benchmark
(``examples/filter_specs/spec_gf180.yaml``, #495).  Errors are *measured −
predicted*: the cutoff error's in percentage points (the metric is itself a
fraction of the cutoff), the passband gain error's, the peaking's and the
stopband attenuation's in dB, and the power's as a percentage of the
prediction.  Re-render with ``python scripts/gen_prediction_error.py render
--type filter`` and re-sample with its ``run --type filter --n 648``.

Key filter observations
~~~~~~~~~~~~~~~~~~~~~~~

From the run recorded below (commit ``74feba7``, 2,052 filters, all 2,052
simulated).  These notes are hand-written; re-check them when the snapshot is
regenerated.  This is the first run with the sizer keeping no raise of the
bias current past the power bound (#564).  The run before it (commit
``4b0236f``) sized 779 of these filters one raise further, to a predicted
2.0 mW or more; they now carry a third less current.  The other 1,273 are
sized as before, and measure the same to the last digit.

* **The response is read closely.**  Over all 2,052 filters the cutoff error
  is measured 0.32 points above its prediction at the median, and +0.05 to
  +0.96 points between the 10th and 90th percentiles.  Between the same
  percentiles the stopband attenuation is within 0.35 dB, and the passband
  gain error and the peaking within 0.02 dB.  The
  prediction is the whole sized circuit's node equations, and the bench
  reads its sweep with the same function, so little is left to differ.
* **The model is slightly optimistic about the cutoff.**  The measured
  cutoff error is the larger of the two in 1,935 of the 2,052 filters.  The
  benchmark's 5 % bound sits close above where the sizer leaves a
  multiple-feedback filter it can fit: the 314 two-stage ones predicted to
  meet the spec are predicted at 4.4 % at the median and measure 4.6 %.  So
  a fraction of a point matters: 81 filters are predicted to meet the spec
  and measured to miss it, 53 of them two-stage multiple-feedback (45 of
  those buffered), and 3 the other way.  For the other 1,968 the prediction
  and the measurement agree on the verdict.
* **A one-stage op-amp's leak in a Sallen-Key filter is read 0.2 dB low.**
  The stopband attenuation of the one-stage Sallen-Key filters is measured
  0.2 dB under its prediction at the median and 2 dB at worst.  It is the
  signal leaking through ``c1`` past the op-amp's output, which the model
  has, a little too small.
* **An op-amp that rings in feedback is seen, but its height is misread.**
  Seventy-two two-stage Sallen-Key filters (24 unbuffered, 48 buffered),
  all with a resistor load and a resistor tail in their op-amp, are
  predicted to peak by 4–11 dB and measured to peak by 4–24 dB: 57 higher
  than predicted, by 1–15 dB, and 15 lower, by 2–6 dB.  They carry the worst
  errors of the run: +30 points of cutoff error, +5.6 dB of gain error,
  +15 dB of peaking.  In all, 124 filters are off by more than 2 points of
  cutoff error or 0.5 dB of gain error or peaking, every one two-stage with
  a resistor-loaded op-amp, and none changes its verdict: 119 are rejected
  and 5 accepted on either reading.
* **The power is read 1.7 % low**, +0.4 to +2.9 % between the 10th and 90th
  percentiles.  The filters whose op-amp has a resistor tail are the ones
  read high, by up to 10 %: their current is set by a resistor, not mirrored
  from the bias current.
* **The benchmark accepts 1,103 of 2,052, and the shape of the op-amp
  decides.**  A design run (``design --all --type filter``) accepts 272 of
  the 324 two-stage Sallen-Key filters and 565 of the 648 buffered ones,
  139 of the 324 two-stage multiple-feedback filters and 122 of the 648
  buffered ones, 5 of the 54 one-stage Sallen-Key filters and none of the
  54 one-stage multiple-feedback filters.  At 1 MHz a one-stage op-amp
  needs more bias current than the 2 mW bound allows.  The sizer raises the
  current by half at a time and keeps the last raise inside the bound, so a
  filter still short of its response can stop a third under it: the
  one-stage filters draw 1.4 mW at the median, and their cutoff error is
  still 10 % (Sallen-Key) or 17 % (multiple-feedback).  A two-stage
  Sallen-Key filter meets the spec at a median of 0.80 mW.
* **A filter that fails now fails on its response.**  No filter measures
  over 2 mW; the highest is 1.99 mW.  All 185 two-stage multiple-feedback
  filters that fail miss the cutoff, where the run before this one had 162
  of them over the power bound.  The change moves five verdicts.  Three
  two-stage multiple-feedback filters that measured 1.995 mW, inside the
  bound, at a predicted 2.005 mW are no longer accepted: one step lower
  they miss the cutoff at 6.6–7.4 %.  Two buffered Sallen-Key filters that
  measured 2.97 mW are accepted at 1.98 mW, with a cutoff error predicted
  at 5.4 % and measured at 4.4 %.
* **At this benchmark the output follower costs more than it gives**
  (#545).  The follower's branch adds current: a buffered Sallen-Key filter
  draws 1.0 mW at the median against 0.80 mW, and a buffered
  multiple-feedback filter 1.7 mW against 1.5 mW.  It does not bring the
  cutoff closer: the multiple-feedback median is 7.5 % against 6.4 %.  So
  122 of the 648 buffered multiple-feedback filters meet the 5 % bound,
  where 139 of the 324 unbuffered ones do; 577 of the 648 buffered
  Sallen-Key filters meet it.  All 526 buffered multiple-feedback filters
  that fail miss the cutoff.  The follower's type matters there: 96 of the
  324 with a PMOS
  follower are accepted, and 26 of the 324 with an NMOS one.  The resistor
  the follower is there to drive is 32 kΩ or more at this cutoff, which a
  second stage drives without help.  A smaller resistor, or a resistive
  load on the filter's output, is where a follower would earn its current;
  this benchmark has neither.
* **A cascoded second stage costs power and changes little else** (#544).
  Half of the two-stage filters have the cascoded common-source stage
  (:ref:`synthesizer-cascoded-stage`) in their op-amp: 507 of those 972 are
  accepted, against 596 of the 1,080 without it.  The gain it adds does
  nothing for a filter whose op-amp already has 80 dB.  Its two cascode
  bias legs draw about 0.2 mW: a two-stage Sallen-Key filter takes 0.89 mW
  at the median with it and 0.68 mW without.  The Sallen-Key filters can
  spare that (128 of 162 accepted against 144, and 282 of 324 buffered
  against 283).  The multiple-feedback filters, which want all the current
  the 2 mW bound allows, cannot (57 of 162 against 82, and 40 of 324
  buffered against 82).
  The response is read as closely as without it, with one difference: the
  stopband attenuation of the unbuffered Sallen-Key filters that have it is
  measured 0.5 dB under its prediction at the median.

.. include:: prediction_error/filter/tables.inc

High-pass filters
~~~~~~~~~~~~~~~~~

The high-pass filters (#546) are sized and measured against a benchmark of
their own (``examples/filter_specs/spec_gf180_highpass.yaml``): a 300 kHz
Butterworth high-pass, its passband gain read at 3 MHz.  The sample is every
high-pass filter the synthesizer builds; the low-pass benchmark above
samples the low-pass ones.  Re-render with ``python
scripts/gen_prediction_error.py render --type filter-highpass`` and
re-sample with its ``run --type filter-highpass --n 648``.

From the run recorded below (commit ``74feba7``, 2,052 filters, all 2,052
simulated).  As in the low-pass run, the sizer keeps no raise of the bias
current past the power bound (#564): the run before this one (commit
``b779f18``) sized 710 of these filters one raise further, and the other
1,342 measure as they did then.

* **The benchmark accepts 1,002 of 2,052.**  A high-pass filter passes
  everything above its cutoff until its op-amp stops amplifying, so the
  op-amp must be fast beside 3 MHz, ten times the cutoff.  A one-stage
  op-amp is not, inside 2 mW: 8 of the 54 one-stage Sallen-Key filters are
  accepted and none of the 54 multiple-feedback ones.  Of the two-stage
  filters the multiple-feedback shape does better here, the reverse of the
  low-pass benchmark: 219 of 324 and 419 of 648 buffered, against 144 of
  324 and 212 of 648 buffered for the Sallen-Key.  The Sallen-Key filters
  need more current for the same response (1.5 mW at the median against
  1.0 mW, 1.6 mW against 1.1 mW buffered): the sizer cannot fit the
  response of 504 of the 972 inside the 2 mW bound, against 143 of the 972
  multiple-feedback ones.  No filter measures over 2 mW.  One of the 144
  two-stage filters whose op-amp has both a resistor load and a resistor
  tail is accepted, a buffered multiple-feedback one.
* **The power bound moved five verdicts.**  Three buffered
  multiple-feedback filters that measured 2.5–2.9 mW are accepted at
  1.7–1.9 mW: one step lower their passband gain error is predicted at
  0.53–0.57 dB, over the 0.5 dB bound, and measures 0.16–0.34 dB.  Two
  Sallen-Key filters that measured 1.995 mW at a predicted 2.005 mW are no
  longer accepted.
* **The cutoff is read less closely than a low-pass filter's.**  The
  measured cutoff error is 0.7 points above its prediction at the median
  and 3.5 points at the 90th percentile; the buffered multiple-feedback
  filters are the worst, at 1.9 and 4.7 points.  A high-pass filter's
  cutoff is found 3 dB under its passband level, and that level is read at
  3 MHz, where the op-amp has little gain to spare: what the model misses
  of the op-amp's speed, it misses there.  In four of the six templates the
  misread cutoff moves with the misread passband gain (correlation 0.6 to
  0.8).  Against a 5 % bound this changes verdicts: 308 filters predicted
  to meet the spec miss it on the bench (259 on the cutoff alone, 48 on
  the cutoff and the passband gain, 1 on the gain), and 6 go the other way.
  The passband gain itself is read within 0.3 dB (10th to 90th percentile),
  the stopband attenuation is measured 0.09 dB under its prediction at the
  median, and the peaking is read within 0.13 dB.
* **An op-amp that rings in feedback shows in the passband.**  The same 72
  two-stage Sallen-Key op-amps that ring in the low-pass filters (a
  resistor load and a resistor tail; 24 unbuffered, 48 buffered) are
  predicted to peak by 4–18 dB and measured to peak by 1–19 dB: 54 higher
  than predicted, by 2–9 dB, and 18 lower, by 2–15 dB.  All 72 are rejected
  on either reading.
* **A cascoded second stage costs acceptance here too** (#544): 450 of the
  972 two-stage filters with it are accepted, against 544 of the 972
  without.  The buffered multiple-feedback filters are indifferent (211 of
  324 with it and 208 without); the others lose (99 against 120 of 162, 59
  against 85 of 162, and 81 against 131 of 324 for the buffered
  Sallen-Key).
* **The follower's type matters little**: a PMOS follower is accepted in
  122 of 324 buffered Sallen-Key filters and an NMOS one in 90; in the
  buffered multiple-feedback filters 202 and 217.
* **The power is read 1.7 % low**, +0.5 to +2.8 % between the 10th and 90th
  percentiles, as for the low-pass filters.

.. include:: prediction_error/filter_highpass/tables.inc

Bandgap references
------------------

The same comparison for the bandgap references (:doc:`theory/bandgap_sizing`):
every bandgap the synthesizer builds, sized by ``size_bandgap`` and measured
by ``simulate_bandgap`` at the bandgap benchmark
(``examples/bandgap_specs/spec_gf180.yaml``, #503).  Errors are *measured −
predicted*: the output error's in volts, the PSRR's in dB and the phase
margin's in degrees, and the drift's, the line regulation's and the supply
current's as a percentage of the prediction.  Re-render with ``python
scripts/gen_prediction_error.py render --type bandgap`` and re-sample with its
``run --type bandgap``.

Key bandgap observations
~~~~~~~~~~~~~~~~~~~~~~~~

From the run recorded below (commit ``732ca28``, 30 bandgaps, 24 simulated).
These notes are hand-written; re-check them when the snapshot is regenerated.

* **Six bandgaps do not start up, and are not measured further.**  All six
  have a resistor-load op-amp.  Its gain, about 20 dB, cannot hold the loop,
  so the output never arrives at 1.2 V.  The sizer still predicts metrics for
  them, since it takes the op-amp as ideal for the output and the drift.
* **The supply current is read within 3 %**, and within 1.5 % between the
  10th and 90th percentiles.
* **The output is read 3 mV high.**  The prediction is the PNP's alone,
  1.2104 V for every bandgap.  The measured outputs sit up to 4 mV below it,
  3 mV at the median:
  the output branch's current source has more voltage across it than the
  other two, and carries a little less current.
* **The drift is the PNP's part only.**  Every bandgap is predicted to drift
  8.7 ppm/°C, the bow the PNP leaves.  The cascode op-amps measure 13 to
  24 ppm/°C and the plain mirrors 46 to 61.  The rest is the transistors':
  the op-amp's input error and the sources' currents move with temperature,
  and the transistor tables hold one temperature.
* **The line regulation is read within 21 % with an NMOS input pair.**  The
  18 such bandgaps are predicted at 0.6 to 1.1 mV/V and measured at 0.5 to
  1.3.  The six with a PMOS pair into a folded cascode are read low: 0.4 to
  0.6 mV/V predicted, 0.8 to 1.2 measured, and 2.3 and 3.2 for the two on a
  resistor tail, the worst errors of the run (+789 %, and −19 dB of PSRR).
  A resistor tail's current follows the supply, which the small-signal
  network has as a resistor but the planned bias point does not.
* **The phase margin is read 10° high**, 6° to 14° across the run.  The loop
  crosses 0 dB at 20 to 30 MHz, where the PNPs' own capacitance adds delay
  the model lacks.
* **The benchmark accepts 13 of 30, and the op-amp decides.**  A design run
  (``design --all --type bandgap``) accepts 5 of the 6 bandgaps with an NMOS
  pair into a wide-swing telescopic load, 5 of the 6 with an NMOS pair into a
  folded cascode, 2 of the 6 with a PMOS pair into a folded cascode, and 1 of
  the 6 with an NMOS pair into a PMOS mirror.  Five mirror bandgaps miss the
  50 ppm/°C drift bound, five miss the 45° phase margin (one of them the
  line regulation too) and one misses the line regulation alone.
* **The predicted verdict is right for 19 of 30.**  All 24 bandgaps that
  start are predicted to meet the spec, and 13 do.  The 11 others are the
  ones above: the drift the tables cannot see, the phase margin read high
  where it sits near 45°, and the two resistor tails.  None is predicted to
  fail and measured to pass.

.. include:: prediction_error/bandgap/tables.inc

Charge pumps
------------

The same comparison for the charge pumps (:doc:`theory/charge_pump_sizing`):
every charge pump the synthesizer builds, sized by ``size_charge_pump`` and
measured by ``simulate_charge_pump`` at the charge pump benchmark
(``examples/charge_pump_specs/spec_gf180.yaml``, #508).  Errors are *measured
− predicted*: the current error's and the up/down mismatch's in percentage
points, the power's as a percentage of the prediction.  Re-render with
``python scripts/gen_prediction_error.py render --type charge_pump`` and
re-sample with its ``run --type charge_pump``.

Key charge pump observations
~~~~~~~~~~~~~~~~~~~~~~~~~~~~

From the run recorded below (commit ``cc1c86b``, 8 charge pumps, 8 simulated).
These notes are hand-written; re-check them when the snapshot is regenerated.

* **The currents are read 1.6 points too well.**  The sizer trims each
  branch until its own reading of the current is on target, so it predicts a
  current error of 0.0 to 0.6 %.  ngspice measures 1.5 to 2.2 %.  The
  difference is how closely the I–V table follows the simulator's device
  model, and it is the same on every pump: 1.5 to 1.6 points.
* **The up/down mismatch is read within 1.6 points.**  Predicted 0.1 to
  4.1 %, measured 0.7 to 5.0 %.  A cascode in both branches measures 0.7 %
  (source-switched) and 1.7 % (drain-switched); a plain mirror in both
  measures 4.3 % and 5.0 %, the tilt of a mirror's current with the output
  voltage.
* **The power is read within 0.1 %.**  It is the bias generator's alone:
  about 169 µW with no cascode, 202 µW with one and 236 µW with two.
* **The pulse charge is measured only, and the up branch decides it.**  With
  100 ns pulses a drain-switched pump's UP pulse delivers 6.9 % too much
  charge with a mirror up source and 10.6 % with a cascode one.  A
  source-switched pump's is off by 3.6 % and 5.3 %.  The up branch is the
  PMOS one, about four times as wide as the NMOS one for the same current, so more
  charge sits on its inner nodes; a cascode adds a node.  The sizer has no
  model of this (:doc:`theory/charge_pump_sizing`, *What is left out*).
* **The net charge is 160 to 382 fC**, against 5 pC a pulse: what UP and
  DOWN pulsing together leave on the output.  It is measured only too.
* **The benchmark accepts 4 of 8.**  A design run (``design --all --type
  charge_pump``) accepts one drain-switched pump (mirror up, cascode down)
  and three source-switched ones (every one with a cascode somewhere).  The
  two pumps with a plain mirror in both branches miss the 4 % mismatch
  bound.  The two drain-switched pumps with a cascode up source miss the 8 %
  pulse charge bound and the 300 fC net charge bound.
* **The predicted verdict is right for 5 of 8.**  On the three metrics it
  predicts, the sizer expects seven pumps to pass.  Three of them fail in
  ngspice: one on the mismatch, predicted 3.5 % and measured 5.0 %, and two
  on the pulse charge, which has no prediction.  The one it expects to fail
  does.

.. include:: prediction_error/charge_pump/tables.inc

Sample-and-holds
----------------

The same comparison for the sample-and-holds
(:doc:`theory/sample_hold_sizing`): every sample-and-hold the synthesizer
builds, sized by ``size_sample_hold`` and measured by
``simulate_sample_hold`` at the sample-and-hold benchmark
(``examples/sample_hold_specs/spec_gf180.yaml``, #513).  Errors are *measured
− predicted*, each as a percentage of the prediction.  Re-render with
``python scripts/gen_prediction_error.py render --type sample_hold`` and
re-sample with its ``run --type sample_hold --n 972``.

Key sample-and-hold observations
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

From the run recorded below (commit ``b6b9cca``, 1,134 sample-and-holds, all
simulated: 162 with a one-stage follower and 972 with a two-stage one,
#547).  These notes are hand-written; re-check them when the snapshot is
regenerated.  The first group is about the one-stage followers, whose 162
rows are the same, to the last digit, as before the two-stage template was
added; the second about the two-stage ones.

.. note::

   This run predates #565.  The acquisition was then followed in a fixed
   number of time steps over the track phase, 0.67 ns each at this
   benchmark's 1 µs; the steps now start at 0.1 ns and each is 0.25 % longer
   than the one before.  On the theory page's ten circuits that moves nine
   predictions by 3 % or less, and the two-stage mirror load's from 76 to
   86 ns, against a measured 89 ns
   (:doc:`theory/sample_hold_sizing`).  The bench now also runs at tight
   solver tolerances; at this benchmark that moves its readings of those
   ten circuits by 0.2 ns or less.

* **The acquisition time is read within 11 %**, and within 7 % between the
  10th and 90th percentiles, with a median of +1 %.  The prediction follows
  the sized circuit through the step in time, so it sees the followers that
  are slow as well as the fast ones: the folded cascodes and the mirror
  loads settle in 79 to 138 ns, the telescopic cascodes in 252 to 497 ns and
  the resistor loads in 190 to 309 ns.
* **The tracking error is read within 1.9 mV.**  As a percentage the errors
  look larger, up to +49 %, because the folded cascodes' errors are a tenth
  of a millivolt.  A folded cascode rests 0.05 to 0.21 mV from its input, a
  telescopic cascode 2.3 to 6.5 mV, a mirror load 8.7 to 12.7 mV and a
  resistor load 45 to 224 mV.
* **The power is read within 2 %** between the 10th and 90th percentiles,
  and within 10 % at worst.
* **The pedestal is measured at 0.4 to 1.5 times its prediction.**  It is the same
  for every follower in the prediction, which takes the switch's charge
  alone: 1.44 mV for an NMOS switch, 12.3 mV for a PMOS switch and 1.06 mV
  for a transmission gate.  ngspice measures 0.60 to 1.29 mV, 6.8 to 14.9 mV
  and 0.66 to 1.63 mV.  The spread across followers is the follower's own
  input capacitance, which shares the switch's charge with the hold
  capacitor and is not in the model.
* **The benchmark accepts 40 of 162.**  A design run (``design --all --type
  sample_hold``) accepts 16 folded-cascode followers and 24 mirror-load
  ones, half behind an NMOS switch and half behind a transmission gate.  Of
  the 122 others, 90 are too slow (every telescopic and resistor-load
  follower), 54 leave too large a pedestal (every PMOS switch), 36 rest too
  far from their input (the resistor loads) and 12 draw too much power (the
  folded cascodes on a cascode tail); many miss more than one bound.
* **The predicted verdict is right for all 162.**  Every circuit predicted
  to meet the spec does, and none predicted to miss it passes.  The
  pedestal's error does not change a verdict here: an NMOS switch
  and a transmission gate are under the 2 mV bound in both, and a PMOS switch
  far over it in both.

The 972 two-stage followers (``sample_hold_two_stage_buffer``):

* **A second stage takes the tracking error away.**  A two-stage follower
  with a mirror load rests 0.06 to 0.9 mV from its input, where the
  one-stage one is 8.7 to 12.7 mV off; with a telescopic load 0.03 to
  2.4 mV, and with a folded cascode 0.03 to 0.12 mV.  The prediction is
  within 0.25 mV on all 756 of them.
* **It is fast.**  The mirror loads settle in 59 to 109 ns and the
  telescopic loads in 56 to 147 ns, where a one-stage telescopic follower
  takes 252 to 497 ns: the first stage no longer has to swing its own
  output across the input range.  The acquisition time is read 2 % low at
  the median, between 3.5 % high and 12 % low from the 10th to the 90th
  percentile, and off by more than 20 % on 14 circuits (22 % high to 43 %
  low).  A two-stage follower rings a little before it settles, and how
  long that takes is harder to read than a single exponential.
* **The resistor loads rest 0.1 to 1.3 V off, and the prediction says so.**
  A resistor load drops a fixed voltage, and the second stage's gate needs
  a voltage of its own; the two differ by 0.1 to 0.2 V
  (:ref:`sample-hold-sizing-two-stage`).  The follower makes up for it with
  an offset between input and output, at least 0.1 V on all 216 and up to
  the whole range where a resistor tail's current also moves with the
  input.  The prediction reads it within 11 mV.  None is accepted.
* **The power is the bound that decides.**  A second stage adds its branch,
  0.2 mW here, and the benchmark's 600 µW was set for one stage: 657 of the
  972 are over it, every folded cascode among them (0.67 to 0.94 mW).  The
  power is read within 2.1 % between the 10th and 90th percentiles, and
  within 12 % at worst.
* **The pedestal is the switch's, as with one stage**: 1.27 to 1.30 mV
  measured behind an NMOS switch against 1.44 mV predicted, 1.62 mV behind a
  transmission gate against 1.06 mV, and 14.5 to 14.9 mV behind a PMOS
  switch against 12.3 mV (the resistor loads aside, whose output moves too
  far for the reading to be the switch's alone).
* **The benchmark accepts 120 of 972**: 72 with a mirror load and 48 with a
  telescopic one, half behind an NMOS switch and half behind a transmission
  gate, spread evenly over the three compensation networks.  Only 12 have
  the cascoded second stage (#544), whose two bias legs lift the median
  power from 0.59 mW to 0.74 mW.
* **The predicted verdict is right for 960 of 972.**  The twelve it gets
  wrong are within 1 % of the power bound: six predicted to fit it that do
  not, and six the other way.

.. include:: prediction_error/sample_hold/tables.inc
