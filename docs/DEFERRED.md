# Deferred follow-ups

Ideas set aside while the active filter, the bandgap reference, the charge
pump and the sample-and-hold are built (#488, #489). Each line is a candidate
GitHub issue: tick it when it has been filed or done, and add the issue number.
Lines are added when a type's benchmark step shows what matters.

## Op-amp

- [ ] Current-mirror (symmetrical) OTA: a `load` variant that copies the pair's
      currents through mirrors to a separate output branch. The one common OTA
      shape `one_stage_opamp` does not build. Needs the mirror ratio in the
      sizer and a recognizer pattern.
- [ ] Gm cell: an OTA specified by its transconductance and linear input
      range, used without feedback. Needed before a Gm-C filter.
- [ ] Placing an op-amp more than once in a circuit. Slot and device names
      collide today; needed for multi-op-amp filters and a closed-loop
      sample-and-hold.
- [ ] The cascoded common-source stage behind an output follower in a
      three-stage op-amp (#544). The follower leaves the stage's output with
      almost no capacitance, so the Miller loop around the stage is fast and
      the cascode's pole falls inside it. The sizer refuses the sizings its
      model finds unstable; fewer of these circuits design than of their
      plain twins. A wider-band cascode, or a small capacitor on the stage's
      output, is open.
- [ ] A transient stability check for single-ended op-amps (#544). The
      open-loop AC bench does not see a loop inside the amplifier that
      oscillates; the fully-differential bias gate has a settling check and
      the single-ended one has none. The slew bench returns nothing for such
      a circuit, which rejects it only when the spec bounds the slew rate.
- [ ] An NMOS cascode's substrate current in the gain model (#544). With its
      drain above about 2 V the current through the drain-bulk junction
      (impact ionisation) puts a ceiling near 10 MΩ on a cascoded stage's
      output resistance on GF180; the tables carry only the channel's
      conductance. It matters once the stage's cascode is made longer.
- [ ] A bare Miller capacitor around the cascoded stage (#544). In the
      benchmark 9 of the 14 nested-Miller designs with one do not settle
      after a step, and all 36 with a resistor in series with it do; the
      open-loop model predicts a healthy margin for both. A rule that keeps
      the bare capacitor off the stage, or the missing term in the model,
      is open.
- [ ] A signal device's gm at the low Vds a cascode leaves it (#544): about
      6 % under the table's on GF180, which reads the phase margin of an
      unbuffered two-stage op-amp about 2.5° high.
- [ ] A resistor-loaded first stage's voltage drop is seeded before the
      second stage is settled, and can end 0.1–0.2 V from the gate voltage
      that stage needs. The op-amp makes up for it with an input offset,
      which no op-amp bench reads; a sample-and-hold's two-stage follower
      rests 94–301 mV off its input because of it (#547). Re-seeding the
      resistor from the settled second stage would close it.
- [ ] A three-stage op-amp's output swing is read from its second stage's
      devices, not from the stage that drives the output
      (`_stage_swing_headroom`); noticed in #544, left as it was.

## LDO

- [ ] The loop-gain bench loses the operating point on three GF180 LDOs
      with the cascoded second stage (#548): it reads −65 dB of loop gain
      where the LDOs with the same DC circuit and another compensation
      network read 118 to 152 dB. A `.nodeset` on the pass gate, from the
      sizer's own level, is the likely fix.

## Active filter

- [x] Buffered two-stage op-amps (`two_stage_opamp_buffered_single_ended`,
      648 more circuits). The natural fit for multiple-feedback, whose
      resistor loads the op-amp's output. (#545)
- [x] High-pass versions: the same networks with resistors and capacitors
      swapped. (#546)
- [ ] A high-pass filter's cutoff is predicted less closely than a
      low-pass filter's: its passband level is read a decade above the
      cutoff, where the op-amp has little gain to spare. At the 300 kHz
      benchmark 308 of 2,052 filters are predicted to meet the spec and miss
      it on the bench. A retarget loop for filters would catch them. (#546)
- [ ] Tow-Thomas biquad and higher orders (need an op-amp placed more than
      once).
- [ ] Gm-C filter (needs the Gm cell).
- [ ] Noise, with the resistors' own noise added to the bench.
- [ ] Distortion and the largest clean signal (a transient bench and the
      op-amp's large-signal behaviour).
- [ ] Sensitivity to resistor and capacitor spread (Monte Carlo, measured only
      when the spec bounds it).
- [ ] Retarget loop and knob search on measured metrics.  The benchmark run
      gives the case for it: 81 of 2,052 filters are predicted to meet the spec
      and measured to miss it, most by a fraction of a point of cutoff error.
      A design margin on the cutoff error would be the cheaper first step.
- [ ] The height of the peak of an op-amp that rings in feedback is misread:
      72 two-stage Sallen-Key filters with a resistor load and a resistor
      tail (24 unbuffered, 48 buffered) are predicted to peak by 4–11 dB and
      measured to peak by 4–24 dB.
- [ ] One-stage op-amps at a high cutoff: at the 1 MHz benchmark none of the
      54 one-stage multiple-feedback filters and 5 of the 54 one-stage
      Sallen-Key filters meet the response inside the 2 mW bound.  A filter
      spec for them, or a power-aware choice of op-amp, is open.
- [ ] The output follower at the benchmark (#545): it adds current and does
      not bring the cutoff closer, so 122 of the 648 buffered
      multiple-feedback filters are accepted against 139 of the 324
      unbuffered ones, and only 26 of the 324 with an NMOS follower.  A benchmark with
      a resistive load on the output, and a look at how the follower's
      current is chosen, are open.
- [ ] sky130.

## Bandgap reference

- [ ] Spread from device mismatch (first follow-up). The op-amp's input offset
      reaches the output multiplied by about 10; no v1 metric sees it. Monte
      Carlo as for the comparator's offset, the library's PNP mismatch
      included, measured only when the spec bounds it.
- [ ] Banba current-mode template: adjustable output, low supply.
- [ ] Two-stage op-amp as the error amplifier (needs its own compensation
      rule, as `ldo_two_stage_ea` did).
- [ ] Resistor drift coefficients: the tech file's two numbers per resistor
      kind, written on each resistor and included in the prediction. Changes
      nothing at 27 °C.
- [ ] Real PDK resistor devices, sized by length and width (touches every type
      with a resistor).
- [ ] Self-biased op-amp: the op-amp biased from the bandgap's own current
      instead of the external `ibias`.
- [ ] Noise on the output.
- [ ] Minimum supply: the lowest `vdd` at which it still regulates.
- [ ] Start-up circuit (a `startup` slot). Left out of v1: in ngspice every
      regulating circuit starts from a supply ramp, the slowest in 13 ms at
      −40 °C, and a DC solve begun at the dead state lands on the working
      one. With device mismatch on, 1 of 80 draws settled at 0.5 V, so the
      case for it comes with the mismatch spread above. Two NMOS and a
      resistor that pull the current sources' gate down while the output is
      low would do; about 0.5 µA left over once started.
- [ ] Start-up time as a metric. The start-up check already reads it, but a
      loop that climbs on leakage starts at a time the solver's steps move
      (75 µs to 13 ms here), so it needs a start-up circuit first.
- [ ] Self-biased bandgap without an op-amp.
- [ ] Line regulation of a PMOS pair on a resistor tail: predicted 0.4 mV/V
      and measured 2.3 and 3.2 at the benchmark. The tail's current follows
      the supply; the planned bias point does not.
- [ ] The output branch's current: its source has more voltage across it than
      the other two, so the output is measured up to 4 mV below the PNP-only
      prediction. The sources' output conductance is in the tables.
- [ ] Transistor tables at other temperatures, so the op-amp's and the current
      sources' part of the drift is predicted. Today the prediction is the
      PNP's alone, 8.7 ppm/°C at 10 µA, against 13–24 measured with a cascode
      op-amp and 46–61 with a plain mirror.
- [ ] The PNP's capacitance in the loop model (a capacitance column in the
      PNP table). The loop crosses 0 dB at 20–30 MHz and the model reads the
      phase margin 6–14° high.
- [ ] Retarget loop and knob search on measured metrics. At the benchmark 11
      of the 30 bandgaps are predicted to meet the spec and measured to miss
      it (drift, phase margin near 45°, two resistor tails); none the other
      way.
- [ ] A rule that keeps resistor-load op-amps out of the bandgap template.
      The six built today never start up: their gain, about 20 dB, cannot
      hold the loop. The designer rejects them; a rule would leave 24
      circuits that all start, and needs the count page and the benchmark
      section regenerated.

## Charge pump

- [ ] Current-steering pump with a unity-gain buffer. Needs an op-amp with a
      rail-to-rail input.
- [ ] Leakage with both switches off (the tables are poor near zero current).
- [ ] Current noise.
- [ ] Up/down mismatch from device spread (Monte Carlo, measured only when the
      spec bounds it).
- [ ] Supply sensitivity.
- [ ] Fully differential pump.
- [ ] sky130.
- [ ] An inverter on UP, for a pump driven by active-high logic on both
      inputs. Today `upb` is active low and the phase detector supplies it.
- [ ] Dummy devices on the switches, to take up the charge a switch dumps as
      it opens.
- [ ] Predicting the two pulse-charge metrics. They are measured only: the
      time-stepping network (`network/transient.py`) has no gate-to-drain
      capacitance and keeps a gate's whole capacitance on the source even
      when the device is off. At a 10 ns pulse ngspice shows +70 % charge on
      a drain-switched up branch and −40 to −55 % on a source-switched one;
      the network reads a third less of the first and loses nearly all of the
      second. Region-dependent gate capacitances there would also serve the
      comparator and the VCO, whose predictions would shift.
- [ ] A load capacitor in the spec (`cl`). The plan listed it; nothing reads
      it, since the pump is measured into a held output voltage.
- [ ] Retarget loop and knob search on measured metrics. At the benchmark 3
      of the 8 pumps are predicted to meet the spec and measured to miss it.
- [ ] Device length as a sizing choice. Every current source is built at the
      technology's one current-source length (1.12 µm on GF180), which makes
      the up branch wide and its pulse charge error 7 to 11 % at 100 ns
      drain-switched. A shorter device would trade mismatch for charge, and
      needs the pulse-charge prediction above to steer by.
- [ ] The 1.6 points by which the I–V table reads the currents too well
      (table against simulator model), the same on every pump.
- [ ] A limit on the unit device's width. A range that leaves a cascode
      0.2 V sends the unit to the weak end of the table, hundreds of µm wide.

## Sample-and-hold

- [ ] Switch with a dummy device that absorbs the dumped charge (first
      follow-up).
- [x] Two-stage op-amps as the buffer (486 more circuits). (#547)
- [ ] Fully differential switched-capacitor (flip-around) sample-and-hold,
      with a clock-phase generator.
- [ ] Closed-loop sample-and-hold (needs an op-amp placed more than once).
- [ ] Distortion on a sampled sine wave (long simulations and a spectrum
      analysis).
- [ ] Noise: the capacitor's thermal noise and the buffer's.
- [ ] Droop while holding, and feedthrough from the input (both set by
      near-zero leakage currents).
- [ ] Raising the bias current when the follower is too slow for the
      acquisition bound, as the filter sizer does. Today a slow follower is
      reported and the spec's `ibias` kept.
- [ ] The pedestal of a transmission gate. Its two devices' charges partly
      cancel, and the prediction is about half the measured value (0.30 mV
      against 0.45 to 0.66); a single-device switch is read within 20 %.
      The clock's edge time and the split of the channel charge are not
      modelled.
- [ ] Sizing a transmission gate for cancellation (equal charges) instead of
      equal conductance mid-range.
- [ ] The follower's input capacitance in the pedestal. It shares the
      switch's charge with the hold capacitor, so the measured pedestal
      varies with the follower (0.60 to 1.29 mV behind one NMOS switch at
      the benchmark) where the prediction has one value, 1.44 mV.
- [ ] Choosing the switch for the range. At the benchmark every PMOS switch
      misses the pedestal bound; nothing steers a design away from it before
      SPICE except its own predicted pedestal.
- [ ] Retarget loop and knob search on measured metrics. At the benchmark
      the predicted verdict already matches the measured one for all 162.
- [ ] sky130.

## Other circuit types considered

- [ ] Current reference (beta-multiplier): would replace the ideal `ibias`
      every type takes. Reuses the bandgap's temperature sweep and start-up
      check; predicting its drift needs transistor tables at several
      temperatures.
- [ ] Continuous-time comparator: an op-amp run without feedback.
