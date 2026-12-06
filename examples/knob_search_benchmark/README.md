# Knob-search benchmark (#364)

The knob search ([#373](https://github.com/analog-ml/CircuitGenome/issues/373))
would search the gm/Id knobs of a circuit that missed its spec and that the
retarget loop cannot fix: block channel lengths, block gm/Id values and stage
current ratios, with the sizer turning each proposal into geometry.
[#364](https://github.com/analog-ml/CircuitGenome/issues/364) gates the choice
of optimizer on one question:

> Does a surrogate fitted on part of the samples predict the held-out
> **prediction error** (SPICE-measured minus analytic-predicted metric) clearly
> better than a constant offset? If yes, BO for the many-circuit yield loop. If
> no, CMA-ES only.

In the yield loop each circuit can afford only tens of simulations, so what
matters is how good the surrogate is with few training points. This folder
holds the data that answers the question, the pre-registered rule that turns
it into a verdict, and the result. It is also the fixed benchmark the issue
asks for: whichever optimizer is built can be scored on the same circuits.

## Files

| File | What it holds |
|---|---|
| `pool.json` | The 20 circuits: template, enumeration index, spec, flat netlist, the metrics missed at the default sizing, why each is here, and the three specs' values. |
| `samples/<id>.json` | Per circuit, its knobs with their ranges and one row per knob vector: row 0 at the default knobs, rows 1-100 a Latin hypercube. Each row has the knob values, sizing status, bias verdict, predicted metrics (`SizingResult.metrics`), measured metrics (`simulate_metrics`) and how many sized components differ from the default sizing. Failures are kept. |
| `run.json` | What the samples depend on: commit, ngspice version, seed. |
| `results.json` | Every learning-curve cell and the verdict, written by `analyse`. |

All of it is written by [`scripts/gen_knob_search_benchmark.py`](../../scripts/gen_knob_search_benchmark.py):

```bash
# Sizes and simulates; about 2 minutes per single-ended circuit and 10 per
# three-stage fully-differential one, one process per circuit.  A circuit
# whose samples file exists is skipped.
PYTHONHASHSEED=0 uv run python scripts/gen_knob_search_benchmark.py run --workers 20
# Fits the surrogates (about 3 minutes on 12 processes) and rewrites
# results.json and the tables below; the fits are seeded, so a re-run on the
# same samples gives the same numbers.
uv run --group knob-search python scripts/gen_knob_search_benchmark.py analyse --workers 12
```

The data were drawn when the retarget loop and the knob search were still
called tier 1 and tier 2 ([#370](https://github.com/analog-ml/CircuitGenome/pull/370)):
this folder was `examples/tier2_gating/`, the script
`scripts/gen_tier2_gating.py`, the `retarget-unfixed` source label
`tier1-unfixed`, and the criterion below called the prediction error the
*gap*. Only the names have changed since. The commit that `run.json` and the
tables below record is kept as it was: it is where the data came from, and it
still has the old names.

## Setup

- **Technology:** gf180mcu. **Specs:** `spec_02_moderate`, `spec_03_hard` and
  `spec_04_very_hard` of the GF180 difficulty ladder; their values are copied
  into `pool.json`, so the data do not depend on the spec files.
- **Pool:** about 20 circuits, mixed across templates, each on gf180mcu,
  simulated at its default sizing, through the bias gate (`bias_feasible`,
  then `check_bias_soundness`) and the analytic gain gate, missing at least
  one spec, and one that the retarget loop cannot fix. They come from three
  sources:
  - `retarget-unfixed`: entered the retarget loop in the #364 A/B (first 50
    circuits of each template, retarget rounds 3) and still failed;
  - `ab-power`: rejected in the same A/B with a power miss, which the
    retarget loop skips because the sizer does not steer on power;
  - `random-sample`: one of 78 randomly sampled circuits (6 per template,
    seed 0), sized and simulated on the three specs; every pick of this
    source misses power, so the retarget loop skips it too.
- **No buffered template is in the pool.** None of the 36 random buffered
  circuits, and none of the first 50 of any buffered template in the A/B,
  passes the bias gate on these specs: the source-follower output's level
  shift keeps the high output edge below the 2.95-3.0 V the specs ask for,
  whatever its knobs. Rescuing bias-infeasible circuits is out of scope for
  the loop, so the pool covers the 7 unbuffered templates, 3 circuits each
  (2 for the two-stage fully-differential template: its first 50 circuits
  never reached SPICE in the A/B, and of its 6 random circuits the others
  were bias-infeasible, met every spec, or were stopped by the gain gate).
- **One-stage swing misses are left out.** The sizer predicts no output
  swing for a one-stage op-amp, so such a miss has no prediction error to
  model; the one-stage picks miss gain instead. Circuit c03 also misses the
  high swing edge, which is therefore not scored.
- **Knobs:** every block the circuit's devices resolve to gets an `l_mult`
  knob; a block whose gm/Id is a fixed choice (current sources, cascodes, the
  follower) also gets a `gm_id` knob, while a signal block's gm/Id is solved
  by the sizer and is no knob. Each stage current ratio the circuit has
  (`second_stage_current_ratio`, `third_stage_current_ratio`, `SizingSpec`
  fields) is a knob too; `ibias` is not. That gives 8 to 16 knobs per
  circuit. Each knob is sampled log-uniformly over [default ÷ 2, default × 2],
  clipped to the technology (L from L_min to the gm/Id table's longest L;
  gm/Id within the table). Knob values are rounded to 4 significant digits
  before sizing, so every row re-sizes exactly. This knob space is defined
  once, in the library:
  [`circuitgenome/sizer/opamp/knob_space.py`](../../circuitgenome/sizer/opamp/knob_space.py)
  holds the knobs, their ranges, how a knob vector becomes the sizer's
  input and the Latin hypercube sampler. The script imports it, so the
  benchmark and the knob search share one definition. The analysis below
  likewise fits the knob search's own Gaussian process
  ([`knob_search.py`](../../circuitgenome/sizer/opamp/knob_search.py)) on
  the metric table's error scales, and `tests/test_knob_search.py` replays
  the knob search on these samples.
- **Sampling:** per circuit, the default knobs plus a 100-point Latin
  hypercube seeded by `"0:<circuit id>"`. Each knob vector is sized through
  `size_circuit(..., intent=...)`; a bias-sound sizing is simulated with
  `simulate_metrics`. The analytic gain gate is only recorded
  (`gain_gated`): such a sample is still simulated, so its prediction error
  is known.

## Pre-registered criterion

Written and committed (commit `aea088d`) before the samples were drawn and
before any surrogate was fitted; only a 3-sample smoke test of the pipeline
on three circuits came first.

**Prediction error.** Per metric on its natural scale: additive (measured −
predicted) for gain (dB), phase margin (°) and the two swing edges (V);
log-ratio (ln measured/predicted) for GBW, slew rate and power.

**Data.** For one circuit and one metric, the Latin hypercube rows (not the
default row) that were simulated and have both a predicted and a measured
value; for gain, GBW and phase margin also a design the open-loop bench can
read (`open_loop_gain_measurable`).

**Learning curves.** For each circuit, each metric and each n in 10, 20, 40
and 70 with at least n + 10 such rows: 20 random splits, each training on n
rows and testing on all the others. The constant-offset baseline predicts the
mean prediction error of the same n training rows. The main surrogate is a
Gaussian process on the knobs normalised to [0, 1] on their log scale: a
Matérn 5/2 kernel with one length scale per knob (ARD), a fitted amplitude
and a white-noise term, on standardised prediction errors (scikit-learn, 2
optimizer restarts). A ridge regression on the same inputs is the cheap
sanity check. Squared errors are pooled over the 20 splits, and the
**ratio** is the surrogate's RMSE divided by the constant offset's. A cell
whose constant-offset RMSE is at or below a resolution floor (0.01 dB or °
for additive dB/degree metrics, 1 mV for the swing edges, 0.001 for
log-ratios) is *flat*: the offset is already exact, and the ratio counts
as 1.

**Score.** A circuit's score at n is the geometric mean of the GP ratio over
the metrics it missed at its default sizing (`missed` in `pool.json`): those
are the metrics that decide whether the yield loop can accept it.

**Decision.** At **n = 20**, about the budget a yield-loop run has when its
surrogate matters most:

- **BO for the yield loop** if the median score over circuits is **at most
  0.70**: the surrogate's held-out error is 30 % lower than a constant
  offset's, so its error variance is about half.
- **CMA-ES only** otherwise. Circuits with no scored metric at n = 20 are left
  out of the median; if fewer than half of the circuits have a score, the data
  cannot support BO, and the verdict is CMA-ES only.

Everything else below (n = 10, 40 and 70, the per-metric and per-template
medians, the ridge check, the sample outcomes) is reported to explain the
verdict, not to decide it. One row was added after the results were seen:
the GP score with the power misses left out, to check that the 15 circuits
that miss power do not decide the verdict alone.

## Results

<!-- BEGIN tables written by scripts/gen_knob_search_benchmark.py analyse -->

Samples from commit `aea088d`, ngspice-44.2, 2026-12-04; 100 Latin hypercube samples per circuit plus the default knobs, seed 0.

**Verdict: BO.** At n = 20 training samples the median circuit's score is **0.41** (BO needs ≤ 0.7).

### Pool

*Missed* lists the metrics each circuit missed at the default sizing (`pool.json`), the ones its score is taken over; *re-run* is what its default-knob row missed in this run.

| id | template | index | spec | missed | re-run | why |
|---|---|---|---|---|---|---|
| c01 | `one_stage` | 7 | hard | gain | gain | entered the retarget loop in the #364 A/B (first 50 circuits) and still failed; at the default sizing it missed gain -2.2% (normalised margin) |
| c02 | `one_stage` | 22 | very_hard | gain | gain | entered the retarget loop in the #364 A/B (first 50 circuits) and still failed; at the default sizing it missed gain -2.9% (normalised margin) |
| c03 | `one_stage` | 37 | very_hard | gain, GBW, swing high | gain, GBW, swing high | entered the retarget loop in the #364 A/B (first 50 circuits) and still failed; at the default sizing it missed gain -6.8%, GBW -18.8%, high swing edge -22.1% (normalised margin) |
| c04 | `two_stage_single_ended` | 28 | moderate | PM | PM | entered the retarget loop in the #364 A/B (first 50 circuits) and still failed; at the default sizing it missed phase margin -2.7% (normalised margin) |
| c05 | `two_stage_single_ended` | 34 | hard | PM | PM | entered the retarget loop in the #364 A/B (first 50 circuits) and still failed; at the default sizing it missed phase margin -3.8% (normalised margin) |
| c06 | `two_stage_single_ended` | 43 | very_hard | power | power | rejected in the #364 A/B (first 50 circuits) with a power miss, which the retarget loop skips; at the default sizing it missed power -1.0% (normalised margin) |
| c07 | `two_stage_fully_differential` | 201 | hard | power | power | one of the 78 randomly sampled circuits (6 per template, seed 0); its misses include power, which the retarget loop skips; at the default sizing it missed power -15.4% (normalised margin) |
| c08 | `two_stage_fully_differential` | 315 | very_hard | GBW, power | GBW, power | one of the 78 randomly sampled circuits (6 per template, seed 0); its misses include power, which the retarget loop skips; at the default sizing it missed GBW -6.5%, power -67.6% (normalised margin) |
| c09 | `three_stage_nmc_single_ended` | 1 | hard | GBW, power | GBW, power | rejected in the #364 A/B (first 50 circuits) with a power miss, which the retarget loop skips; at the default sizing it missed GBW -6.6%, power -19.6% (normalised margin) |
| c10 | `three_stage_nmc_single_ended` | 481 | very_hard | power | power | one of the 78 randomly sampled circuits (6 per template, seed 0); its misses include power, which the retarget loop skips; at the default sizing it missed power -89.5% (normalised margin) |
| c11 | `three_stage_nmc_single_ended` | 853 | very_hard | GBW, power | GBW, power | one of the 78 randomly sampled circuits (6 per template, seed 0); its misses include power, which the retarget loop skips; at the default sizing it missed GBW -1.3%, power -37.4% (normalised margin) |
| c12 | `three_stage_rnmc_single_ended` | 37 | hard | power | power | rejected in the #364 A/B (first 50 circuits) with a power miss, which the retarget loop skips; at the default sizing it missed power -33.9% (normalised margin) |
| c13 | `three_stage_rnmc_single_ended` | 695 | hard | GBW, power | GBW, power | one of the 78 randomly sampled circuits (6 per template, seed 0); its misses include power, which the retarget loop skips; at the default sizing it missed GBW -8.8%, power -19.8% (normalised margin) |
| c14 | `three_stage_rnmc_single_ended` | 120 | very_hard | power | power | one of the 78 randomly sampled circuits (6 per template, seed 0); its misses include power, which the retarget loop skips; at the default sizing it missed power -148.0% (normalised margin) |
| c15 | `three_stage_nmc_fully_differential` | 1 | moderate | power | power | rejected in the #364 A/B (first 50 circuits) with a power miss, which the retarget loop skips; at the default sizing it missed power -2.6% (normalised margin) |
| c16 | `three_stage_nmc_fully_differential` | 5948 | moderate | power | power | one of the 78 randomly sampled circuits (6 per template, seed 0); its misses include power, which the retarget loop skips; at the default sizing it missed power -0.3% (normalised margin) |
| c17 | `three_stage_nmc_fully_differential` | 6489 | hard | GBW, power | GBW, power | one of the 78 randomly sampled circuits (6 per template, seed 0); its misses include power, which the retarget loop skips; at the default sizing it missed GBW -3.5%, power -98.4% (normalised margin) |
| c18 | `three_stage_rnmc_fully_differential` | 7 | moderate | power | power | rejected in the #364 A/B (first 50 circuits) with a power miss, which the retarget loop skips; at the default sizing it missed power -24.6% (normalised margin) |
| c19 | `three_stage_rnmc_fully_differential` | 4641 | hard | GBW, power | GBW, power | one of the 78 randomly sampled circuits (6 per template, seed 0); its misses include power, which the retarget loop skips; at the default sizing it missed GBW -3.9%, power -143.5% (normalised margin) |
| c20 | `three_stage_rnmc_fully_differential` | 2947 | very_hard | power | power | one of the 78 randomly sampled circuits (6 per template, seed 0); its misses include power, which the retarget loop skips; at the default sizing it missed power -315.4% (normalised margin) |

### Learning curve

Median over circuits of the score (geometric mean, over the metrics the circuit missed, of surrogate RMSE ÷ constant-offset RMSE on held-out samples). Below 1 the surrogate beats the offset.

| n training samples | 10 | 20 | 40 | 70 |
|---|---|---|---|---|
| Gaussian process (ARD) | 0.74 | 0.41 | 0.26 | 0.18 |
| ridge (sanity check) | 0.84 | 0.56 | 0.43 | 0.42 |
| GP, power misses left out | 0.88 | 0.49 | 0.33 | 0.28 |
| circuits scored | 20 | 20 | 20 | 19 |
| circuits scored, power left out | 11 | 11 | 11 | 10 |

### Per metric

Median over circuits of the GP's RMSE ratio for every analysed metric, missed or not; in brackets, circuits with enough samples / flat cells (ratio 1).

| metric | error scale | n = 10 | n = 20 | n = 40 | n = 70 |
|---|---|---|---|---|---|
| gain | additive | 0.82 (20/0) | 0.51 (20/0) | 0.37 (20/0) | 0.26 (19/0) |
| GBW | log | 0.85 (20/0) | 0.50 (20/0) | 0.35 (20/0) | 0.29 (19/0) |
| PM | additive | 1.04 (20/0) | 0.77 (20/0) | 0.58 (20/0) | 0.44 (19/0) |
| slew | log | 0.86 (20/0) | 0.65 (20/0) | 0.46 (20/0) | 0.32 (16/0) |
| power | log | 0.59 (20/0) | 0.30 (20/0) | 0.18 (20/0) | 0.12 (19/0) |
| swing high | additive | 0.48 (17/0) | 0.40 (17/0) | 0.22 (17/0) | 0.15 (16/0) |
| swing low | additive | 0.78 (17/0) | 0.54 (17/0) | 0.37 (17/0) | 0.27 (16/0) |

### Per template

Median GP score at n = 20.

| template | median score |
|---|---|
| `one_stage` | 0.48 |
| `two_stage_single_ended` | 0.37 |
| `two_stage_fully_differential` | 0.33 |
| `three_stage_nmc_single_ended` | 0.38 |
| `three_stage_rnmc_single_ended` | 0.64 |
| `three_stage_nmc_fully_differential` | 0.39 |
| `three_stage_rnmc_fully_differential` | 0.38 |

### Per circuit

At n = 20: each missed metric's GP ratio and the constant offset's held-out RMSE (dB, °, V, or ln units), then the circuit's score.

| id | template | spec | missed metric: ratio, offset RMSE | score |
|---|---|---|---|---|
| c01 | `one_stage` | hard | gain: 0.44, offset RMSE 1.25 | 0.44 |
| c02 | `one_stage` | very_hard | gain: 0.48, offset RMSE 1.15 | 0.48 |
| c03 | `one_stage` | very_hard | gain: 0.67, offset RMSE 1.27; GBW: 0.37, offset RMSE 0.017; swing high: not scored, 0 samples with a prediction error | 0.49 |
| c04 | `two_stage_single_ended` | moderate | PM: 0.79, offset RMSE 2.53 | 0.79 |
| c05 | `two_stage_single_ended` | hard | PM: 0.37, offset RMSE 2.48 | 0.37 |
| c06 | `two_stage_single_ended` | very_hard | power: 0.21, offset RMSE 0.021 | 0.21 |
| c07 | `two_stage_fully_differential` | hard | power: 0.19, offset RMSE 0.0228 | 0.19 |
| c08 | `two_stage_fully_differential` | very_hard | GBW: 0.96, offset RMSE 0.0146; power: 0.22, offset RMSE 0.0255 | 0.46 |
| c09 | `three_stage_nmc_single_ended` | hard | GBW: 0.53, offset RMSE 0.0364; power: 0.34, offset RMSE 0.0234 | 0.42 |
| c10 | `three_stage_nmc_single_ended` | very_hard | power: 0.38, offset RMSE 0.0215 | 0.38 |
| c11 | `three_stage_nmc_single_ended` | very_hard | GBW: 0.42, offset RMSE 0.0155; power: 0.19, offset RMSE 0.0294 | 0.28 |
| c12 | `three_stage_rnmc_single_ended` | hard | power: 0.40, offset RMSE 0.022 | 0.40 |
| c13 | `three_stage_rnmc_single_ended` | hard | GBW: 1.08, offset RMSE 0.101; power: 0.50, offset RMSE 0.0425 | 0.73 |
| c14 | `three_stage_rnmc_single_ended` | very_hard | power: 0.64, offset RMSE 0.0306 | 0.64 |
| c15 | `three_stage_nmc_fully_differential` | moderate | power: 0.39, offset RMSE 0.0275 | 0.39 |
| c16 | `three_stage_nmc_fully_differential` | moderate | power: 0.45, offset RMSE 0.0296 | 0.45 |
| c17 | `three_stage_nmc_fully_differential` | hard | GBW: 0.37, offset RMSE 0.0148; power: 0.26, offset RMSE 0.0289 | 0.31 |
| c18 | `three_stage_rnmc_fully_differential` | moderate | power: 0.38, offset RMSE 0.0312 | 0.38 |
| c19 | `three_stage_rnmc_fully_differential` | hard | GBW: 1.20, offset RMSE 0.00609; power: 0.61, offset RMSE 0.0436 | 0.86 |
| c20 | `three_stage_rnmc_fully_differential` | very_hard | power: 0.38, offset RMSE 0.0269 | 0.38 |

### Sample outcomes

Latin hypercube samples only (the default-knob row of each circuit is left out). *Unchanged* counts samples whose sized geometry equals the default sizing's; *gain-gated* counts simulated samples the designer would have skipped for a low analytic gain.

| id | knobs | samples | simulated | sizing failed | bias ✗ sizer | bias ✗ SPICE | error | unchanged | gain-gated |
|---|---|---|---|---|---|---|---|---|---|
| c01 | 10 | 100 | 84 | 0 | 0 | 16 | 0 | 0 | 55 |
| c02 | 10 | 100 | 89 | 0 | 0 | 11 | 0 | 0 | 51 |
| c03 | 8 | 100 | 97 | 0 | 0 | 3 | 0 | 0 | 50 |
| c04 | 11 | 100 | 87 | 0 | 11 | 2 | 0 | 0 | 0 |
| c05 | 9 | 100 | 67 | 0 | 33 | 0 | 0 | 0 | 16 |
| c06 | 11 | 100 | 84 | 0 | 0 | 16 | 0 | 0 | 2 |
| c07 | 13 | 100 | 100 | 0 | 0 | 0 | 0 | 0 | 0 |
| c08 | 13 | 100 | 100 | 0 | 0 | 0 | 0 | 0 | 3 |
| c09 | 12 | 100 | 87 | 0 | 0 | 13 | 0 | 0 | 34 |
| c10 | 12 | 100 | 87 | 0 | 0 | 13 | 0 | 0 | 0 |
| c11 | 8 | 100 | 100 | 0 | 0 | 0 | 0 | 0 | 7 |
| c12 | 10 | 100 | 88 | 0 | 0 | 12 | 0 | 0 | 29 |
| c13 | 10 | 100 | 95 | 0 | 0 | 5 | 0 | 0 | 0 |
| c14 | 14 | 100 | 83 | 0 | 0 | 17 | 0 | 0 | 0 |
| c15 | 14 | 100 | 100 | 0 | 0 | 0 | 0 | 0 | 0 |
| c16 | 14 | 100 | 92 | 0 | 0 | 8 | 0 | 0 | 0 |
| c17 | 12 | 100 | 100 | 0 | 0 | 0 | 0 | 0 | 10 |
| c18 | 14 | 100 | 99 | 0 | 0 | 1 | 0 | 0 | 0 |
| c19 | 12 | 100 | 100 | 0 | 0 | 0 | 0 | 0 | 12 |
| c20 | 16 | 100 | 100 | 0 | 0 | 0 | 0 | 0 | 0 |
| **all** |  | **2000** | **1839** | **0** | **44** | **117** | **0** | **0** | **269** |
| share |  | 100% | 92% | 0% | 2% | 6% | 0% | 0% | 13% |

### Knob ranges

Every knob is sampled log-uniformly over [default ÷ 2, default × 2], clipped to the technology (L from L_min to the table's longest L; gm/Id within the table).

| knob | default | range | circuits |
|---|---|---|---|
| `input_stage.l_mult` | 2 | 1 – 4 | 20 |
| `gain_stage.l_mult` | 2 | 1 – 4 | 20 |
| `active_load.l_mult` | 4 | 2 – 8 | 12 |
| `active_load.gm_id` | 10 | 6 – 20 | 12 |
| `tail_current.l_mult` | 4 | 2 – 8 | 10 |
| `tail_current.gm_id` | 10 | 6 – 20 | 10 |
| `bias_generator.l_mult` | 4 | 2 – 8 | 20 |
| `bias_generator.gm_id` | 10 | 6 – 20 | 20 |
| `cascode.l_mult` | 3 | 1.5 – 6 | 15 |
| `cascode.gm_id` | 8 | 6 – 16 | 15 |
| `stage_load.l_mult` | 4 | 2 – 8 | 17 |
| `stage_load.gm_id` | 10 | 6 – 20 | 17 |
| `second_stage_current_ratio` | 2 | 1 – 4 | 17 |
| `cmfb.l_mult` | 4 | 2 – 8 | 8 |
| `cmfb.gm_id` | 10 | 6 – 20 | 8 |
| `third_stage_current_ratio` | 5 | 2.5 – 10 | 12 |

<!-- END tables written by scripts/gen_knob_search_benchmark.py analyse -->

## Reading the results

Written after the results.

- **The verdict is BO for the yield loop**, and it does not hang on one
  metric: power, which 15 of the 20 circuits miss, is the most learnable
  prediction error, but the score with the power misses left out also clears
  the bar (the *GP, power misses left out* row). Phase margin is the weakest
  metric, and GBW is not learned at all on three circuits: c08 and the two
  RNMC circuits c13 and c19.
- **The surrogate needs about 20 samples before it pays.** At n = 10 the
  median score is just above the bar; a constant offset is nearly as good
  there. A BO loop should therefore start from the analytic prediction plus
  an offset (what the retarget loop already does) and let the GP take over
  as samples arrive.
- **The gains are small in absolute terms for power.** The constant
  offset already predicts power within about 3 % (the per-circuit table's
  offset RMSE, in ln units); most power misses in the pool are 15 % to
  300 %, so what fixes them is the stage-ratio knobs, which the analytic
  model already prices well. The GP matters most for the near misses (c06,
  c15, c16) and for gain, GBW and phase margin, where the offset is off by
  about 1.2 dB, 1.5 % and 2.5° and the GP cuts that by 40 to 55 %.
- **Held-out error here is interpolation.** The splits are random within one
  Latin hypercube over the whole box, so test points sit among training
  points. A BO loop samples where its acquisition sends it, often toward the
  edge of the feasible region, where the surrogate is likely worse.
- **Each surrogate sees one circuit only.** Nothing is shared across
  circuits, so the 20 samples are paid again for every circuit; whether a
  prior learnt on other circuits would lower that is not tested here.
- **Wasted budget.** About 8 % of the samples were bias-infeasible (2 %
  caught by the sizer for free, 6 % by the SPICE `.op` check, which costs an
  `.op` run); c05 lost a third of its samples this way. No sample left the
  geometry unchanged, but every Latin hypercube sample moves all knobs at
  once; an optimizer that moves one knob at a time may see the DC headroom
  repair absorb a move. 13 % of the simulated samples would have been
  skipped by the designer's analytic gain gate, most of them on the
  one-stage circuits, c09 and c12; they were simulated anyway, so their
  prediction errors are in the data.
