# Tier-2 gating experiment (#364)

Tier 2 of the closed sizing loop ([#364](https://github.com/analog-ml/CircuitGenome/issues/364))
would search the gm/Id knobs of a circuit that missed its spec: block channel
lengths, block gm/Id values and stage current ratios, with the sizer turning
each proposal into geometry. The issue gates the choice of optimizer on one
question:

> Does a surrogate fitted on part of the samples predict the held-out **gap**
> (SPICE-measured minus analytic-predicted metric) clearly better than a
> constant offset? If yes, BO for the many-circuit yield loop. If no, CMA-ES
> only.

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

All of it is written by [`scripts/gen_tier2_gating.py`](../../scripts/gen_tier2_gating.py):

```bash
uv sync --group tier2-gating
PYTHONHASHSEED=0 uv run python scripts/gen_tier2_gating.py run --workers 20   # sizes and simulates; minutes per circuit
uv run python scripts/gen_tier2_gating.py analyse --workers 10                 # fits the surrogates, rewrites results.json and the tables below
```

## Setup

- **Technology:** gf180mcu. **Specs:** `spec_02_moderate`, `spec_03_hard` and
  `spec_04_very_hard` of the GF180 difficulty ladder; their values are copied
  into `pool.json`, so the data do not depend on the spec files.
- **Pool:** about 20 circuits, mixed across templates, each on gf180mcu,
  simulated at its default sizing, through the bias gate (`bias_feasible`,
  then `check_bias_soundness`) and the analytic gain gate, missing at least
  one spec, and one that tier 1 cannot fix. They come from three sources:
  - `tier1-unfixed`: entered the tier-1 retarget loop in the #364 A/B (first
    50 circuits of each template, retarget rounds 3) and still failed;
  - `ab-power`: rejected in the same A/B with a power miss, which tier 1
    skips because the sizer does not steer on power;
  - `random-sample`: one of 78 randomly sampled circuits (6 per template,
    seed 0), sized and simulated on the three specs; every pick of this
    source misses power, so tier 1 skips it too.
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
  swing for a one-stage op-amp, so such a miss has no gap to model; the
  one-stage picks miss gain instead. Circuit c03 also misses the high swing
  edge, which is therefore not scored.
- **Knobs:** every block the circuit's devices resolve to gets an `l_mult`
  knob; a block whose gm/Id is a fixed choice (current sources, cascodes, the
  follower) also gets a `gm_id` knob, while a signal block's gm/Id is solved
  by the sizer and is no knob. Each stage current ratio the circuit has
  (`second_stage_current_ratio`, `third_stage_current_ratio`, `SizingSpec`
  fields) is a knob too; `ibias` is not. That gives 8 to 16 knobs per
  circuit. Each knob is sampled log-uniformly over [default ÷ 2, default × 2],
  clipped to the technology (L from L_min to the gm/Id table's longest L;
  gm/Id within the table). Knob values are rounded to 4 significant digits
  before sizing, so every row re-sizes exactly.
- **Sampling:** per circuit, the default knobs plus a 100-point Latin
  hypercube seeded by `"0:<circuit id>"`. Each knob vector is sized through
  `size_circuit(..., intent=...)`; a bias-sound sizing is simulated with
  `simulate_metrics`. The analytic gain gate is only recorded
  (`gain_gated`): such a sample is still simulated, so its gap is known.

## Pre-registered criterion

Written and committed before any surrogate was fitted.

**Gap.** Per metric on its natural scale: additive (measured − predicted) for
gain (dB), phase margin (°) and the two swing edges (V); log-ratio
(ln measured/predicted) for GBW, slew rate and power.

**Data.** For one circuit and one metric, the Latin hypercube rows (not the
default row) that were simulated and have both a predicted and a measured
value; for gain, GBW and phase margin also a design the open-loop bench can
read (`open_loop_gain_measurable`).

**Learning curves.** For each circuit, each metric and each n in 10, 20, 40
and 70 with at least n + 10 such rows: 20 random splits, each training on n
rows and testing on all the others. The constant-offset baseline predicts the
mean gap of the same n training rows. The main surrogate is a Gaussian process
on the knobs normalised to [0, 1] on their log scale: a Matérn 5/2 kernel
with one length scale per knob (ARD), a fitted amplitude and a white-noise
term, on standardised gaps (scikit-learn, 2 optimizer restarts). A ridge
regression on the same inputs is the cheap sanity check. Squared errors are
pooled over the 20 splits, and the **ratio** is the surrogate's RMSE divided
by the constant offset's. A cell whose constant-offset RMSE is at or below a
resolution floor (0.01 dB or ° for additive dB/degree metrics, 1 mV for the
swing edges, 0.001 for log-ratios) is *flat*: the offset is already exact,
and the ratio counts as 1.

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
verdict, not to decide it.

## Results

<!-- BEGIN tables written by scripts/gen_tier2_gating.py analyse -->

Not run yet.

<!-- END tables written by scripts/gen_tier2_gating.py analyse -->
