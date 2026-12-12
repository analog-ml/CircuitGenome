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

From the run recorded below (commit ``8073930``, 1,254 circuits, 942
simulated).  These notes are hand-written; re-check them when the snapshot is
regenerated.

* **Fully-differential results cover only resistive-sense CMFB designs.**
  The sizer knows a difference-difference (DDA) CMFB holds the output
  common mode only within ±0.24 V of mid-supply (#276), so it rejects all 307
  sampled DDA designs against this page's 1.1 V / 2.0 V swing spec — they
  are the *Bias-infeasible (sizer)* column below.  Each fully-differential
  template keeps the 45–53 resistive-sense designs of its 100.
* **Every simulated circuit now counts for gain, GBW and phase margin**
  (942, was 617).  47 single-ended designs with a resistor first-stage load
  had their gain withheld by a railing check that misfired in weak inversion
  (#289), and 278 three-stage designs sat above a stale 150 dB open-loop
  bench ceiling that now follows each design's GBW (#292).
* **Gain lands within ~3 dB (median) on every template** (pooled −0.7 dB,
  p10 −5.2 dB).  One-stage designs moved from −3.1 to −1.4 dB once their
  resistor loads were biased at the input common mode (#288).  Buffered
  single-ended templates still read 2–3 dB low, and the buffered RNMC
  templates keep a tail to −11…−12 dB.
* **GBW is within 3.5–7 % (median) on every template** (pooled −5 %).  The
  one-stage tail is gone (p10 −8 %, worst −15 %; was −65 % and −92 %): it was
  the resistor-loaded designs' broken bias (#288).  42 single-ended designs
  with a resistor first-stage load now read the other way, measuring 10–25 %
  above the prediction; half of them are newly counted (#289).
* **Phase margin is within ±1.5° (median) on every multi-stage template**
  (pooled 0.0°, p10–p90 −2.2…+1.5°).  One-stage designs read 2.7° low.
  Fully-differential RNMC designs now read both halves together through the
  CMFB (#331): their medians move to +1.1° buffered and −0.1° unbuffered
  (were +1.4° and +0.8°), and their worst from +4.1° to +2.1°.  Three
  newly counted unbuffered NMC designs (#292) are predicted at 43–49° but
  measure 95–96° (worst +51°).
* **Slew rate is within ±5 % (median) on 10 of 13 templates** (pooled +2 %,
  p90 +11 %, worst +50 %; was +13 % and +70 %).  The bench now resolves fast
  edges and gives no slew rate to an output that oscillates after the step —
  5 unbuffered NMC designs (#295).  The misses — two-stage and unbuffered NMC
  single-ended at +8 % and +12 %, unbuffered RNMC single-ended at −6 % — come
  from multi-phase large-signal edges rather than a missing current limit.
  One-stage resistor-loaded designs now read up to ~30 % low (p10 −27 %),
  likely the current the load resistor itself draws during the edge.
* **Power is within 1–3 % (median) on every template** (pooled +1.7 %,
  p10–p90 +0.5…+3.7 %, worst +5.3 %; was −24 %).  The prediction now sums
  the current leaving the positive rail, as the bench measures it, instead
  of one branch per slot (#291); the off-chip reference current is left out
  of both.
* **Output swing is within 0.25 V (median) on every template**, and on the
  safe side: the model predicts slightly less swing than SPICE measures
  (pooled +0.15 V at the top, −0.16 V at the bottom).  Buffered
  fully-differential designs used to miss by 0.6–0.8 V on one side; their
  two outputs swing as mirror images around mid-supply, so the follower's
  tighter side bounds both, and the model now says so (#283).  The largest
  remaining misses, up to ~0.5 V, are single-ended NMC designs.
* **Single-ended CMRR and PSRR+ are within ~2 dB (median) on every
  single-ended template**, one-stage PSRR+ aside at −3.4 dB (were 16–48 dB
  and 17–27 dB under-predicted).  They now come
  from a DC solve of the whole sized circuit (#294): on the 430 single-ended
  designs without a telescopic cascode load, CMRR lands at −1.1 dB median
  (p10–p90 −18…+6 dB) and PSRR+ at −0.8 dB (−5…+4 dB).  The 219 telescopic
  designs are deliberately kept on the old closed form, which under-predicts
  them (+39 dB CMRR, +41 dB PSRR+ median) — the solve cannot see the ~1 mV
  drain imbalance that sets their floor and would over-predict them instead.
* **Fully-differential CMRR and PSRR stay under-predicted** by 27–34 dB and
  12–22 dB (median).  The bench reports the worst of eight PDK mismatch
  draws (#261); the model has no mismatch term, and the technology files
  carry no mismatch coefficients to build one from.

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
and re-sample with its ``run --type ldo``.

Key LDO observations
~~~~~~~~~~~~~~~~~~~~

From the run recorded below (commit ``a30ce50``, 432 LDOs, 172 simulated: 16
with a one-stage error amplifier and no pass-gate buffer, 18 with a buffer,
and 138 with a two-stage error amplifier).  These notes are hand-written;
re-check them when the snapshot is regenerated.  The first group is about the
two one-stage templates, the second about the two-stage one (#398).  The 162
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

* **The buffer lifts the cascode loop's phase margin from 6–10° to 38–40°,
  short of the 45° floor.**  The six buffered folded cascodes measure
  102–107 dB of loop gain, about 1 mV of droop and 73–94 dB of PSRR, and
  miss only the margin and the quiescent current.  Their margin does not
  move with the error amplifier's bias, so the bias-current loop spends the
  whole 200 µA budget on it and they measure 202–218 µA.
* **Finding: the bias loop should stop when a raise does not help.**  It
  raises the current as long as the margin is short and the budget allows.
  For a buffered cascode that only costs current; a loop that gave up after a
  raise that gained nothing would leave it under the quiescent-current bound.
* **The phase margin is read optimistically where a second pole sets
  it.**  On the unbuffered mirror-load error amplifiers, whose output
  resistance puts the pass-gate pole near the loop's crossover, the measured
  margin is 4.3–4.6° below the prediction, and 5.8–8.4° below with a
  degenerated input pair.  On the buffered cascodes, where the pole is at the
  error amplifier's own output, it is 5–8° below.  Where the pole is far
  from the crossover the error is small: 1–2° on the unbuffered cascode
  loads, none on the resistor loads.  The model's ``Cgd`` is ``Cgg − Cgs``,
  which understates the Miller capacitance, the side this error leans to.
  The sizer sizes to the floor plus a 5° design margin
  (``PM_MODEL_MARGIN_DEG``), enough for the plain mirror loads (both
  accepted, at 45.4° and 45.7°) but not the degenerated ones (44.3° and
  41.7°).
* **Finding: the gm/Id table needs a real Cgd.**  Characterising ``Cgd``
  from the PDK's models, next to the table's ``gm/gds`` and ``fT``, would
  close the phase-margin gap above and let the design margin shrink.
* **A buffered mirror load is stable but lets the supply through.**  The six
  PMOS-input mirror-load LDOs behind a buffer measure a 90° margin and 54 dB
  of loop gain, but only 28–31 dB of PSRR and 29–39 mV/V of line regulation.
  Their error amplifier's output is referred to ground, so the pass gate
  does not follow the supply as it does behind a PMOS mirror, and the loop
  has to correct all of it.  Their dropout reading, 0.69–0.94 V, is the same
  effect: the output is 1 % low long before the pass device runs out of
  headroom.
* **The predicted dropout misses in both directions.**  It is the pass
  device's ``Vdsat`` at the design point, 236 mV on every LDO.  An error
  amplifier whose output swings low (the mirror and telescopic loads, and
  every buffered cascode at 114 mV) pulls the pass gate far down and holds
  the output into triode: 63–67 mV measured without a buffer.  An unbuffered
  folded cascode's output cannot go as low: 0.38–0.46 V.  The resistor
  loads' 29–38 dB of loop gain lets the output drift with the supply, so it
  is 1 % low at 0.6–1.45 V.  A prediction from the error amplifier's output
  window and the loop gain would follow the measurement.
* **The load-transient droop is predicted within 16 % without a buffer.**
  Every unbuffered LDO measures 0.84–1.11 times its predicted droop, over
  droops from 6 mV to 0.52 V.  The mirror and cascode loads dip 6–13 mV and
  recover: the race for the pass gate sets their droop.  The resistor loads,
  with an error-amplifier gain of 1–3, settle 0.19–0.52 V low and miss the
  50 mV bound: holding the gate sets theirs.  The cascode loads read 7–16 %
  under the prediction, the side a pass gate that starts further off than
  the gm/Id table's edge would err on.
* **Behind a buffer the droop model is rougher.**  It takes the follower as
  instant.  The buffered mirror loads dip 14–16 mV, 1.3–1.4 times the
  prediction, the follower's own delay.  The buffered cascodes dip about
  1 mV, half the 1.7–2.0 mV predicted: at that size the capacitor's series
  resistance, 0.5 mV, is most of it.  The resistor loads stay within 12 %.
* **The droop does not see the phase margin.**  The unbuffered cascode loads
  dip little, at 6–10 mV, with a measured margin of 6–10°: they ring after
  the dip, which a droop bound alone does not catch.  The phase-margin floor
  rejects them.
* **Loop gain, regulation and quiescent current follow the measurement
  closely**: loop gain within about 1 dB except on the unbuffered cascode
  loads, which the model over-predicts by 2–5 dB; PSRR within 1 dB and
  quiescent current within 1.4 % at the median.  The buffered cascodes are
  the exception for PSRR: they measure 6–12 dB under their 86–101 dB
  prediction.
* **The benchmark accepts 2 of the 108 one-stage LDOs**, both unbuffered
  mirror loads, in ``design --all --type ldo``.
* **With** ``--retarget-rounds 3`` **it accepts 4.**  The two degenerated
  mirror loads, at 44.3° and 41.7°, clear the 45° floor after one and two
  rounds of a raised phase-margin target (#401), at 45.2° and 46.2°.  The
  loop also runs on the 14 cascode loads that miss the margin and fixes
  none: their margin does not follow the bias current.
* **With** ``--knob-search-budget 10`` **as well it accepts 9.**  The knob
  search (#401) fixes five of the six buffered folded cascodes, four at its
  first pick and one at its second.  They go from 38–40° and 202–218 µA to
  46–58° and 131–167 µA.  Every accepted pick puts the PMOS mirror at the
  error amplifier's output at nearly the shortest channel, which moves the
  pole at that node up; the loop gain falls from 102–107 dB to 86–96 dB,
  still far above the 40 dB floor.  The sixth, with a degenerated pair and a
  cascode tail, is still at 39.5° and 209 µA after its 9 bench sets.
* **The other 24 misses are out of the knobs' reach.**  The search gives up
  on each before any bench set: the best forecast in its pool is a worst
  margin of −0.6 or lower, against −0.25 to go on.  They are the 10 resistor
  loads (loop gain), the 6 buffered mirror loads (PSRR and line regulation)
  and the 8 unbuffered cascode loads, whose margin is 6–10°.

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
  resistor have no zero to place and measure 1–34°, 1.8° at the median.  The
  model reads their margin within 2.4° as well, so the sizer knows: it
  warns, and the 45° floor rejects all but the knob search's one find.
* **The droop is predicted within 9 % where the resistor sets it.**  With a
  series resistor the gate moves at once, and the dip is the gate's swing
  over the amplifier's flat gain: 0.91–1.07 times the prediction on 72 of
  the 92, at 5.5–6.4 mV.  The other 20 have a resistor-load first stage and
  dip 7.8–11.7 mV, 1.25–1.75 times the prediction.  Without the resistor
  the first stage has to charge the capacitor, and the model reads that
  race 0.69–1.11 times (0.76 at the median).
* **PSRR is read high on telescopic first stages.**  They measure 7–48 dB
  under their prediction.  The mirror, resistor and folded-cascode first
  stages are between 15 dB under and 8 dB over.
* **A PMOS-input error amplifier runs out of headroom before the pass
  device.**  Its pair needs the supply well above the 1.2 V reference, so as
  the supply falls the amplifier stops first: these LDOs read a dropout of
  0.68–1.73 V and miss the 0.3 V bound.  The NMOS-input ones hold the output
  into the pass device's triode region and read 0.04 V.
* **The benchmark accepts 47 of the 162**, every one with a series resistor,
  and **68 with** ``--retarget-rounds 3 --knob-search-budget 10``.  The knob
  search finds all 21 on its first pick; 20 of them missed only the
  quiescent-current bound.  The retarget loop finds none: a two-stage LDO
  that misses does not miss a target the sizer steers on by a small gap.
* **All four templates together: 49 of 432, and 77 with both searches.**

.. include:: prediction_error/ldo/tables.inc

Capacitor-less LDOs
-------------------

The same LDOs again, sized and measured at the capacitor-less benchmark
(``examples/ldo_specs/spec_gf180_capless.yaml``, #396): the LDO benchmark
with 100 pF and no series resistance on the output, and a 0.45 V droop
bound.  Errors are taken as in the LDO section.  Re-render with
``python scripts/gen_prediction_error.py render --type ldo-capless`` and
re-sample with its ``run --type ldo-capless``.

Key capacitor-less LDO observations
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

From the run recorded below (commit ``1ad47d9``, 432 LDOs, 219 simulated: 48
capacitor-less, 137 with a two-stage error amplifier, 16 one-stage without a
pass-gate buffer and 18 with one).  These notes are hand-written; re-check
them when the snapshot is regenerated.

* **114 of the 162 capacitor-less LDOs never reach SPICE**, for the plain
  one-stage LDO's reasons: 90 have a PMOS-input error amplifier that cannot
  swing the pass gate high enough, and 24 a cascode tail with no headroom.
* **The compensation rule holds the margin at 69–84°, and the model reads it
  within 3.5°.**  The 48 measure between 0.3° and 3.5° over their
  prediction, 1.8° at the median.  Their loop gain, 29–97 dB, reads 1.5 dB
  under at the median and at most 5.3 dB under.
* **The droop is the pass gate's swing, as predicted.**  They dip
  322–416 mV, 0.86–1.01 times the prediction (0.91 at the median).  The
  prediction is an instant step's; the bench's load takes 100 ns to step,
  and on 100 pF the output is already falling while it does.
* **The benchmark accepts 24 of the 162**, in
  ``design --all --type ldo --spec examples/ldo_specs/spec_gf180_capless.yaml``:
  the NMOS-input error amplifiers with a mirror or a wide-swing telescopic
  load, with each of the three compensation networks.  They measure
  62–95 dB of loop gain, a 70–76° margin and a 322–354 mV droop.  Of the
  other 24 that reach SPICE, the 12 resistor loads miss the loop gain and
  what follows from it, and the 12 folded cascodes miss only the dropout, at
  0.38–0.45 V.
* **No other template is stable or quick enough on 100 pF.**  None of the
  other 270 LDOs is accepted.

  - **One-stage, no buffer:** the 16 that reach SPICE measure a margin
    between 0° and 65°, and 15 miss the 45° floor.
  - **One-stage, buffered:** the loop is unstable on every one of the 18; 8
    cannot be measured at all.
  - **Two-stage:** the compensation rule still holds the margin on 87 of
    the 91 networks with a resistor, at 55–67°, but every one of the 137
    misses the droop.
    They dip 0.7 V or more, 1.2–6.7 times the prediction: the model has the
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

From the run recorded below (commit ``b50e2ed``, 24 comparators, 22 counted).
These notes are hand-written; re-check them when the snapshot is regenerated.
Unless it says otherwise, a note is about the 16 StrongARMs, of which 14
count; the eight double-tail comparators (#428) have their own notes at the
end.

* **Two decide the wrong way.**  The plain and the degenerated NMOS-input
  StrongARMs with the two-switch reset get two of the bench's four decisions
  wrong at 1 mV: the two that follow a decision the same way.  Their input
  pair's drains keep the previous decision's charge, which outweighs the
  input.  They are left out of the error tables, since the models describe a
  correct decision.
* **The offset is predicted within about 20 %.**  Every counted comparator
  measures 0.78–1.19 times its predicted offset, with a median 8 % under.
  The bench's own figure is uncertain by about 13 %, since it is the spread
  of 32 mismatch draws, so most of that range is the measurement's.
* **Finding: the latch's share is the rough part.**  The two comparators
  that measure furthest over, at 1.18 and 1.19 times, are the buffered
  NMOS-input ones with the four-switch reset, and they miss the 10 mV bound
  at 10.8 and 11.4 mV.  The model divides the latch's mismatch by the gain
  in front of it, ``1/A_v ≈ 0.10`` there.  Shifting one stacked latch
  device's threshold by 10 mV in ngspice, on the plain one of the two sized
  without an offset bound, moved the offset by 0.23 of the shift.  The two that measure
  furthest under, at 0.78 and 0.83 times, are PMOS-input ones whose latch
  counted 0.03–0.07 of a shift against the model's 0.15–0.22.
* **The common-mode range reaches the far rail, as predicted, and stops
  short on the tail's side.**  Eight comparators have a measured range.
  Away from the tail, seven reach the rail the model predicts.  On the
  tail's side the two plain buffered NMOS-input ones stop at 0.71 V and
  0.75 V, on the predicted 0.75 V.  The other six stop 0.2–0.45 V sooner
  than the headroom stack allows: the decision slows as the tail current
  falls, and passes the 1 ns bound before the tail switch runs out of
  headroom.
* **Finding: the delay model needs the input level.**  The predicted delay
  is the same at every common mode.  A tail current read at the input level,
  from the I–V table the sizer already has, would give the range a delay
  edge.
* **One stops below the far rail.**  The buffered, degenerated NMOS-input
  StrongARM with the two-switch reset works only up to 2.46 V, where the
  model sees no limit.
* **Six have no range**: they miss the delay bound at ``vcm`` itself.
* **The energy is under-predicted by about half, everywhere.**  Every counted
  comparator draws 1.8–2.1 times the predicted energy.  So uniform a gap points
  at something the model leaves out of every decision rather than a wrong
  capacitance.  The likely candidates are the winning side's swing (the model
  lets it dip by one threshold; both sides fall a long way before
  regeneration sorts them out) and the current that flows straight through
  the latch's inverters, and through the buffer's, while they switch.
* **The delay is read pessimistically for NMOS inputs.**  NMOS-input designs
  decide in 0.4–0.7 times the predicted delay.  The PMOS-input unbuffered
  ones take 1.05–1.6 times it, and all four miss the 1 ns bound.
* **The two-switch reset is slower than predicted.**  Without a buffer it
  takes 3 times the predicted reset time, and behind one 1.6–1.9 times.  Its
  outputs recharge the unreset internal nodes through the latch's stacked
  devices on the way up, a load the model does not see.  The four-switch
  resets land within 1.1–2 times their prediction.
* **The offset bound is paid for in energy.**  Meeting 10 mV widens the
  buffered designs' input devices from 0.4–2 µm to 4.5–6 µm, and their
  measured energy rises from 124–147 fJ to 183–283 fJ, against a 200 fJ
  bound.
* **The kickback charge is read about a tenth low.**  Every counted
  comparator takes 0.92–1.24 times its predicted charge, 8–26 fC, with a
  median 10 % over.  The prediction is the gate oxide charged to the input's
  level.  The NMOS-input ones with the four-switch reset are furthest over,
  at 1.23–1.24 times.
* **What the oxide term leaves out.**  One 5.1 µm NMOS input device, taken in
  ngspice from its reset state to its decided state, draws the 12.7 fC the
  comparator's input does.  Of that, 10.4 fC is the oxide term (10.3 fC
  predicted), 1.2 fC the drain's swing across the gate-drain overlap, and
  1.0 fC a tail node that floats to 2.0 V after the reset, above the 1.65 V
  input.
* **Finding: the PDK's NMOS takes more charge per micron above 10 µm.**  Its
  model card changes there: a 13.7 µm device draws 2.85 fC/µm against
  2.47 fC/µm at 5.1 µm, all of the difference in the drain's overlap.  None
  of the benchmark's NMOS input devices is that wide; one that is would
  measure about 1.4 times the prediction.
* **Behind a resistance the kick's height does not follow the charge.**  With
  1 kΩ in series with each input, the input nodes move 37–144 mV at the
  worse of the two clock edges.  The height follows how fast each edge moves
  the tail node: the largest, 130–144 mV, are the PMOS-input ones with the
  four-switch reset, at the reset edge.  The models predict the charge only.
* **The noise is read within about 40 % where the model's sequence holds.**
  The PMOS-input StrongARMs measure 0.58–1.38 times their predicted noise,
  the NMOS-input ones with the four-switch reset 1.19–1.48 times.  The
  figure is the spread of 32 noise realisations, itself uncertain by about
  13 %.
* **It is read low where an NMOS switch passes more than the rules'
  current.**  The buffered NMOS-input StrongARMs with the two-switch reset
  measure 1.34–1.67 times the prediction, and the two unbuffered ones, which
  also decide wrong, 2.5–3.0 times.  Splitting one buffered one's noise by
  device in ngspice: its input pair's share matches the model, and the
  stacked devices and the reset switches each add about as much again,
  which the model leaves out.
* **A buffer makes a StrongARM noisier.**  Behind a buffer the latch's nodes
  carry only the buffer's gates, a few fF, so they hold little signal
  charge per volt: the buffered StrongARMs measure 0.58–1.45 mV, the counted
  unbuffered ones 0.22–0.61 mV.
* **The benchmark accepts 1 of the 16 StrongARMs** in
  ``design --all --type comparator``: the buffered PMOS-input one with the
  four-switch reset, at 0.66 mV of noise.  Two more pass every other bound
  and miss the 1 mV noise bound, at 1.03 and 1.45 mV; without the noise
  bound it accepted 3, and without the offset bound 8.
  The common-mode bounds reject none: every measured range covers
  1.35–1.95 V.  The kickback bound rejects none on its own: the two that
  exceed 20 fC, at 25–26 fC, also miss the delay and the energy.

  - **Unbuffered designs, all rejected:** four PMOS-input ones miss the
    delay and the energy, two of them the kickback too; two NMOS-input full
    StrongARMs miss the energy alone, and two decide wrong.
  - **Buffered designs, seven rejected:** two miss the energy and the
    offset, one the energy and the noise, two the delay and the energy (one
    of them the noise too), and two the noise alone.

* **Double-tail: all eight decide right, and the delay is read within
  0.58–1.04 times.**  The PMOS-input ones land on their prediction, at
  1.00–1.04 times; the NMOS-input ones are faster than predicted, at
  0.58–0.84 times.
* **Double-tail: the energy is under-predicted as the StrongARMs' is.**
  They draw 1.55–2.36 times the prediction, 293–680 fJ.
* **Double-tail: the reset is read short.**  It takes 1.15–3.2 times the
  prediction, though every one resets in 237–553 ps, inside the 1 ns bound.
  The precharge switches also bring back the tail node and the input pair's
  channels, which the model's drain capacitance leaves out.
* **Double-tail: the offset is right for PMOS inputs and far off for NMOS
  inputs.**  The PMOS-input ones measure 8.8–11.4 mV, 1.01–1.28 times the
  prediction.  The NMOS-input ones measure 20.7–43.4 mV against a predicted
  8.7–8.9 mV, 2.4–4.9 times.
* **Finding: an NMOS-input double-tail's offset is set by its latch stage's
  PMOS cross-coupled devices.**  Shifting one device's threshold by 20 mV in
  ngspice, on the plain unbuffered comparator of each polarity, moved the
  offset by these fractions of the shift:

  .. list-table::
     :header-rows: 1
     :widths: 52 24 24

     * - Device shifted
       - NMOS input
       - PMOS input
     * - A latch-stage input device
       - 0.22
       - 0.11
     * - A cross-coupled device on the latch stage's tail
       - 1.77
       - 0.26
     * - A cross-coupled device on the outputs' reset rail
       - 0.11
       - 0.004

  The model has all three at a few hundredths or less.  On the NMOS-input
  one, the tail-side pair's own 13.8 mV of mismatch, times 1.77, is 24 mV.
* **Finding: the model needs the currents the switches really pass.**  Both
  tail switches are at or near the minimum width, where an NMOS switch passes
  several times the rules' current and a PMOS one less so.  On an NMOS-input
  double-tail the preamp is therefore fast and the latch stage slow: the
  input pair's drains cross the band in which the latch stage's input devices
  let go long before the outputs have risen, so those devices steer the
  outputs only briefly, and the cross-coupled devices feeding the outputs
  act all the while.  On a PMOS-input one the strengths are the other way
  round, and the model's sequence holds.
* **Double-tail: the common-mode range.**  The NMOS-input ones work lower
  than predicted, down to 0.71–0.88 V against 0.96–1.05 V, and the two
  unbuffered ones stop at 2.75–2.87 V, short of ``vdd``.  The two plain
  PMOS-input ones work only up to 1.65–1.66 V, ``vcm`` itself, against a
  predicted 2.19 V: their delay is at the bound there, so any slower
  decision misses it.  The two degenerated PMOS-input ones measure 1.03 ns at
  ``vcm`` and have no range.
* **Double-tail: the kickback charge** is read as the StrongARMs' is, at
  1.11–1.24 times the prediction.
* **Double-tail: the noise is right for PMOS inputs and far off for NMOS
  ones.**  The PMOS-input ones measure 0.40–0.51 mV, 0.92–1.14 times the
  prediction.  The NMOS-input ones measure 1.4–2.4 mV, 4.0–4.9 times: the
  same gap as their offset's.  Their preamp runs on several times the rules'
  current, so it holds less signal charge per volt than the model has, and
  the latch stage's own noise is divided by less gain.
* **The benchmark accepts none of the eight double-tails.**  All miss the
  200 fJ energy bound.  The four NMOS-input ones also miss the 10 mV offset
  and the 1 mV noise;
  the two plain PMOS-input ones the upper end of the common-mode range; the
  two degenerated PMOS-input ones the delay and the offset.  The run as a
  whole accepts 1 of 24.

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

From the run recorded below (commit ``598f0da``, 6 VCOs, 4 counted).  Unless
it says otherwise, a note is about the four current-starved rings; the two
differential rings (#432) have their own notes at the end.  These
notes are hand-written; re-check them when the snapshot is regenerated.

* **The frequency is read high.**  At ``vctrl_max`` every ring that runs
  measures 0.66–0.71 times its predicted frequency.  The model takes the
  starving device's current alone, at half the supply across it; in the
  circuit the inverter in series likely takes part of the drop, and the
  starving device spends part of each edge with less than that across it.  The sizer
  carries a 70 % design margin for it (``F_MARGIN``), so the measured
  frequency lands on the bound.
* **Finding: the model needs the series inverter.**  Modelling the inverter
  and the starving device as one stack, with its own drain voltage, would
  close most of that gap and let the design margin shrink.
* **Two rings do not swing rail to rail.**  The 3-stage NMOS-only ring
  oscillates over part of the supply at both ends, and the 3-stage ring
  starved on both rails at ``vctrl_min``.  Their inverters were widened to
  slow them to the target, and the widened pull-ups beat the starved
  pull-down.  They are left out of the error tables.
* **The NMOS-only rings' low end is read low.**  The 5-stage NMOS-only ring
  measures 1.49 times its predicted frequency at ``vctrl_min``.  Its pull-up,
  the inverter's own PMOS, is not starved; the likely cause is that the
  model's edge-time sum under-counts how much of the period it shortens at a
  low starving current.
* **The power is read low, by about half.**  Rings draw 1.44–1.75 times the
  predicted power.  The likely cause is current flowing straight through
  each inverter while it switches slowly; the model counts only the charge
  on the nodes.
* **The tuning gain is read high by as much as the frequency.**  The two
  5-stage rings tune 165 and 173 MHz/V at their steepest, 0.67 and 0.71
  times the predicted 244 and 242 MHz/V: the whole curve is scaled down, as
  the frequency at ``vctrl_max`` is.
* **The curve bends more than predicted, and on the NMOS-only ring the other
  way.**  Both rings measure a linearity of 0.73 against a predicted 0.80 and
  0.83.  The model has the curve shallowest at the low end, where the
  starving device is only just on, and the ring starved on both rails
  follows it.  The NMOS-only ring is steepest there instead, at 173 MHz/V,
  and flattens to 125 MHz/V at the top.
* **The supply sensitivity is right in kind on both rails and far off on the
  NMOS-only ring.**  The ring starved on both rails moves 94 MHz per volt of
  supply against a predicted 138, again 0.68 times.  The NMOS-only ring
  moves 13 MHz/V against a predicted 132.  Its pull-up is the inverter's own
  PMOS; the likely cause is that it conducts harder as the supply rises and
  cancels most of the slowdown the model predicts from the larger swing.
* **The period jitter is read low in seconds, and about right as a share of
  the period.**  Under the bench's injected device noise the two 5-stage
  rings show 885 fs and 567 fs of period jitter against a predicted 670 fs
  and 339 fs, 1.32 and 1.67 times.  The model's periods are too short by
  about as much, because it reads the frequency high.  As a share of the
  period the jitter measures 3.0 and 2.0 parts in ten thousand against a
  predicted 3.4 and 1.7: 0.87 and 1.17 times.
* **The phase noise is read within about 3 dB.**  It follows from the
  jitter's square and the frequency's cube, so the two errors pull against
  each other: −105.3 and −108.4 dBc/Hz at 1 MHz against a predicted −102.2
  and −108.2.
* **Starving on both rails costs phase noise.**  The ring starved on both
  rails is about 3 dB noisier than the NMOS-only one.  Its rising edges are
  set by PMOS starving devices that mirror the current at a gm/Id of 6, a
  far noisier way to set a current than the NMOS-only ring's fully-on
  inverter PMOS.
* **Differential: the frequency is read within 12 %.**  The 3-stage and the
  4-stage differential ring measure 370 and 317 MHz at ``vctrl_max`` against
  a predicted 360, 1.03 and 0.88 times, and 48 and 43 MHz at ``vctrl_min``
  against 41.  A stage that switches like a resistor charging a capacitor
  is a closer picture than the starved inverter's, so the sizer carries a
  20 % design margin for these rings instead of 70 %.
* **Differential: the supply moves the frequency a third as much.**  They
  measure 30.5 and 26.5 MHz per volt of supply, against 94 MHz/V for the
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
  0.57–0.89 ps.  The stages' input devices are wide and amplify while a
  stage switches, and the output buffer adds its own.  The model reads the
  4-stage ring's within 3 % and the 3-stage ring's 1.7 times low: at
  370 MHz its outputs are closer to sine waves than the model has, and the
  buffer follows them only part of the time.
* **The benchmark accepts neither differential ring.**  Both miss
  the 1.5 mW power bound and the −100 dBc/Hz phase-noise bound; they meet
  every other one.
* **The benchmark accepts 1 of 6** in ``design --all --type vco``: the
  5-stage ring starved on both rails, at 335 MHz and 0.96 mW.  It meets the
  three tuning-curve bounds, at 165 MHz/V, 0.73 and 94 MHz/V against
  200 MHz/V, 0.5 and 120 MHz/V, and the −100 dBc/Hz phase-noise bound, at
  −105.3.  The 5-stage
  NMOS-only ring misses the 50 MHz ceiling at ``vctrl_min``, and the two
  3-stage rings do not swing rail to rail.

.. include:: prediction_error/vco/tables.inc
