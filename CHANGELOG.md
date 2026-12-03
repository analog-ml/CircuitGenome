# Changelog

All notable changes to CircuitGenome are documented here. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Each entry is a one-line summary linking the pull request that made the change;
open the PR for the full root-cause / design detail. Emoji legend:
✨ feature · 🐛 fix · ♻️ refactor · ⚡ performance · 🔥 removal · 📝 docs ·
🧪 tests · 🔧 chore/build.

## [Unreleased]

### Fixed

- 🐛 Fully-differential RNMC op-amps now read phase margin and GBW from both halves in one model, coupled through the CMFB, like the other schemes ([#315](https://github.com/analog-ml/CircuitGenome/issues/315)) ([#331](https://github.com/analog-ml/CircuitGenome/pull/331)).
- 🧪 Fourteen tests that skipped on every machine now run; each builds its circuit from named module variants instead of reading a missing file ([#213](https://github.com/analog-ml/CircuitGenome/issues/213)) ([#330](https://github.com/analog-ml/CircuitGenome/pull/330)).
- 🐛 The open-loop model no longer calls a stable amplifier unstable when a compensation cap has a series resistor and its node has no capacitance ([#308](https://github.com/analog-ml/CircuitGenome/issues/308)) ([#328](https://github.com/analog-ml/CircuitGenome/pull/328)).
- 🐛 A three-stage template with a missing or unsupported `compensation_scheme` is now refused with a `ValueError` instead of being sized as nested Miller ([#316](https://github.com/analog-ml/CircuitGenome/issues/316)) ([#325](https://github.com/analog-ml/CircuitGenome/pull/325)).
- 🐛 The RNMC stability search now returns a passing design that has the second stage at its strongest, instead of skipping it ([#314](https://github.com/analog-ml/CircuitGenome/issues/314)) ([#326](https://github.com/analog-ml/CircuitGenome/pull/326)).
- 🐛 A CMRR target (`cmrr_min_db`) on a single-ended op-amp is now sized against the CMRR the sizer reports, without costing other specs ([#296](https://github.com/analog-ml/CircuitGenome/issues/296)) ([#297](https://github.com/analog-ml/CircuitGenome/pull/297)).
- 🐛 The SPICE slew-rate bench now reads fast edges accurately and reports no slew rate for an output that keeps oscillating ([#295](https://github.com/analog-ml/CircuitGenome/pull/295)).
- 🐛 Three-stage op-amps above 150 dB of predicted gain are no longer flagged as unmeasurable; the limit now follows each design's GBW ([#292](https://github.com/analog-ml/CircuitGenome/pull/292)).
- 🐛 Single-ended CMRR and PSRR+ are now predicted from a DC solve of the whole circuit, within a few dB of SPICE ([#294](https://github.com/analog-ml/CircuitGenome/pull/294)).
- 🐛 Predicted quiescent power now matches SPICE: it adds up every device connected to the positive supply ([#291](https://github.com/analog-ml/CircuitGenome/pull/291)).
- 🐛 Single-ended op-amps with a resistor first-stage load keep their predictions when the second stage runs in weak inversion ([#289](https://github.com/analog-ml/CircuitGenome/pull/289)).
- 🐛 One-stage op-amps with a resistor load are now biased with their output at mid-supply, so gain and GBW match SPICE ([#284](https://github.com/analog-ml/CircuitGenome/issues/284)) ([#288](https://github.com/analog-ml/CircuitGenome/pull/288)).
- 🐛 Buffered fully-differential op-amps now get an accurate output-swing prediction on both edges ([#283](https://github.com/analog-ml/CircuitGenome/pull/283)).
- 🐛 GBW and phase margin from the full small-signal model no longer depend on how far the frequency sweep reaches ([#282](https://github.com/analog-ml/CircuitGenome/pull/282)).
- 🐛 Multi-stage GBW and phase margin are now predicted from a full small-signal model and match SPICE; two-stage designs are sized to meet them ([#278](https://github.com/analog-ml/CircuitGenome/issues/278)) ([#279](https://github.com/analog-ml/CircuitGenome/pull/279)).
- 🐛 Fully-differential op-amps with a difference-difference (DDA) CMFB now get an accurate output-swing prediction ([#276](https://github.com/analog-ml/CircuitGenome/pull/276)).
- 🐛 Cascode loads no longer over-predict gain by 8–20 dB; each transistor is now read at its own bias voltages ([#277](https://github.com/analog-ml/CircuitGenome/pull/277)).
- 🐛 SPICE power for single-ended op-amps is now measured in unity feedback, not with the output stuck at a supply rail ([#275](https://github.com/analog-ml/CircuitGenome/pull/275)).
- 🐛 Unbuffered reversed-nested-Miller (RNMC) op-amps no longer sit on the edge of oscillation unnoticed ([#270](https://github.com/analog-ml/CircuitGenome/pull/270)).
- 🐛 The fully-differential settling check no longer misses a fast oscillation; its time step is now capped at 0.5 ns ([#267](https://github.com/analog-ml/CircuitGenome/pull/267)).
- 🐛 Buffered RNMC op-amps with a PMOS second stage and a bare inner Miller cap no longer oscillate ([#268](https://github.com/analog-ml/CircuitGenome/pull/268)).
- 🐛 The RNMC phase-margin model no longer reports 0° for a stable loop whose dominant pole is too slow to resolve ([#265](https://github.com/analog-ml/CircuitGenome/pull/265)).
- 🐛 Fully-differential CMRR/PSRR are now measured from PDK device mismatch (gf180, sky130) instead of simulator rounding error ([#261](https://github.com/analog-ml/CircuitGenome/pull/261)).
- 🐛 A cascode tail under a source-degenerated input pair is now checked for headroom ([#263](https://github.com/analog-ml/CircuitGenome/pull/263)).
- 🐛 Current mirrors wider than the PDK's 100 µm limit are built from parallel copies, so they carry their planned current ([#259](https://github.com/analog-ml/CircuitGenome/pull/259)).
- 🐛 Buffered RNMC op-amps no longer oscillate because of an oversized nulling resistor ([#264](https://github.com/analog-ml/CircuitGenome/pull/264)).
- 🐛 SPICE results no longer depend on machine load: ngspice runs single-threaded and is stopped by CPU time, not wall-clock time ([#257](https://github.com/analog-ml/CircuitGenome/pull/257)).
- 🐛 Predicted slew rate now uses the slowest current-limited stage, not just the input stage, and matches ngspice closely ([#258](https://github.com/analog-ml/CircuitGenome/pull/258)).
- 🐛 RNMC three-stage op-amps are now sized to be stable, with their own sizing rules ([#249](https://github.com/analog-ml/CircuitGenome/pull/249)).
- 🐛 Nested-Miller (NMC) three-stage op-amps no longer ring: the last stage is sized well stronger than the middle one ([#247](https://github.com/analog-ml/CircuitGenome/pull/247)).
- 🐛 Buffered op-amps (`*_buffered_*`) now get an accurate output-swing prediction that includes the output follower's level shift ([#246](https://github.com/analog-ml/CircuitGenome/pull/246)).
- 🐛 `design` no longer crashes when one candidate raises an unexpected exception; it is counted as an error and the run continues ([#244](https://github.com/analog-ml/CircuitGenome/pull/244)).
- 🐛 Fully-differential templates no longer generate circuits that can never bias (no CMFB input, or mismatched halves) ([#239](https://github.com/analog-ml/CircuitGenome/pull/239)).
- 🐛 Fully-differential op-amps no longer oscillate in common mode, and the DC check now rejects designs that keep ringing ([#239](https://github.com/analog-ml/CircuitGenome/pull/239)).
- 🐛 Fully-differential designs now have their output swing and slew rate measured, so they can be accepted ([#239](https://github.com/analog-ml/CircuitGenome/pull/239)).
- 🐛 Wide-swing telescopic loads are now recognised as current mirrors, so they report phase margin and the right bandwidth ([#248](https://github.com/analog-ml/CircuitGenome/pull/248)).
- 🐛 Folded-cascode op-amps no longer under-report their gain by 21–32 dB ([#245](https://github.com/analog-ml/CircuitGenome/pull/245)).
- 🐛 Single-stage op-amps with a cascode load are now measured at their real output, fixing low gain and missing PSRR ([#229](https://github.com/analog-ml/CircuitGenome/pull/229)).
- 🐛 The SPICE bias check no longer rejects healthy op-amps that have a source-follower output stage ([#243](https://github.com/analog-ml/CircuitGenome/pull/243)).
- 🐛 RNMC three-stage op-amps are now wired correctly: both compensation capacitors start at the first stage ([#238](https://github.com/analog-ml/CircuitGenome/pull/238)).
- 🐛 An unstable fully-differential op-amp now reports its measured gain, bandwidth and negative phase margin, with a note ([#238](https://github.com/analog-ml/CircuitGenome/pull/238)).
- 🐛 ngspice verification now connects the spec's load capacitor (`cl`) to the output; before, every design was measured driving nothing ([#237](https://github.com/analog-ml/CircuitGenome/pull/237)).
- 🐛 Two-stage fully-differential circuits with a current-mirror load now put that load, not the tail mirror, in the `load` slot ([#234](https://github.com/analog-ml/CircuitGenome/pull/234)).
- 🔧 The package no longer ships `sizer/shared/eval_engines/`, a local example folder included in 0.3.0 by accident ([#233](https://github.com/analog-ml/CircuitGenome/pull/233)).
- 🐛 Single-stage op-amps now report GBW, phase margin, slew rate and PSRR ([#223](https://github.com/analog-ml/CircuitGenome/pull/223)).
- 🐛 Source-degenerated input pairs no longer under-report gain by a flat 3.5 dB ([#227](https://github.com/analog-ml/CircuitGenome/pull/227)).
- 🐛 CMRR is now reported for source-degenerated input pairs ([#225](https://github.com/analog-ml/CircuitGenome/pull/225)).

### Docs

- 📝 The prediction-error page is regenerated after #331 and #326; 104 three-stage designs change, and every key observation still holds ([#333](https://github.com/analog-ml/CircuitGenome/pull/333)).
- 📝 New page, *Sizing Flow in Pseudocode*: what the sizer does step by step, one block per function, checked against the code by a test ([#332](https://github.com/analog-ml/CircuitGenome/pull/332)).
- 📝 New page, *Package Layout*: where each part of the `sizer` package lives and in what order it runs, checked against the code by tests ([#322](https://github.com/analog-ml/CircuitGenome/pull/322)).
- 📝 New theory page, *The RNMC Stability Search*: what `stabilize_rnmc` does, step by step, with two worked runs ([#313](https://github.com/analog-ml/CircuitGenome/pull/313)).
- 📝 The module docstrings of `gmid_lut.py` and `device_model.py` match the code again ([#311](https://github.com/analog-ml/CircuitGenome/pull/311)).
- 📝 The `psrr_db_approx` docstring now shows where its formula comes from and why the estimate is rough ([#309](https://github.com/analog-ml/CircuitGenome/pull/309)).
- 📝 New theory page, *The Open-Loop Model*: how GBW, phase margin and pole damping are computed, with no circuit background assumed ([#307](https://github.com/analog-ml/CircuitGenome/pull/307)).
- 📝 New *Predicted vs. measured metrics* page: how close the gm/Id sizer's predictions are to ngspice on 1,254 GF180 circuits ([#256](https://github.com/analog-ml/CircuitGenome/pull/256)).
- 📝 `SizingResult.margins` is documented correctly, and the Level-1 walkthrough matches the code again ([#251](https://github.com/analog-ml/CircuitGenome/pull/251)).
- 📝 Six walkthrough pages for `sizer/verify/`, covering the ngspice bench from building the deck to the final verdict ([#218](https://github.com/analog-ml/CircuitGenome/pull/218)).
- 📝 New theory page, *RNMC Stability: Phase Margin and Damping*; every `equations.py` docstring now names its parameters and return values ([#252](https://github.com/analog-ml/CircuitGenome/pull/252)).

### Changed

- ♻️ `StageChain` now holds only the gain stages and their loop; CMRR/PSRR, power and output swing are read off the sized circuit instead ([#329](https://github.com/analog-ml/CircuitGenome/pull/329)).
- ♻️ `StageChain` has 16 fields instead of 20, grouped by what they are read for, and `build_stage_chain` is much shorter; sizing is unchanged ([#327](https://github.com/analog-ml/CircuitGenome/pull/327)).
- ♻️ `sizer/verify` now has one module per SPICE measurement, under `verify/benches/`; only module paths change ([#324](https://github.com/analog-ml/CircuitGenome/pull/324)).
- ♻️ **Breaking:** the two sizing pipelines get new module paths, and `sizer/analytical` becomes `sizer/square_law`; function names and results are unchanged ([#323](https://github.com/analog-ml/CircuitGenome/pull/323)).
- ♻️ `sizer/physics` is reorganised into seven folders, in the order a sizer uses them; sizing results are unchanged ([#322](https://github.com/analog-ml/CircuitGenome/pull/322)).
- ♻️ `sizer/physics/preprocess.py` is shorter, and `compute_requirements` no longer takes the unused `ids_map` argument ([#320](https://github.com/analog-ml/CircuitGenome/pull/320)).
- ♻️ The two sizers now share the last steps of the two-stage re-plan (`raise_two_stage_gm`, `widest_gm`) ([#321](https://github.com/analog-ml/CircuitGenome/pull/321)).
- ♻️ The sizer now answers structural questions about a circuit in one place, `sizer/physics/taxonomy.py`, instead of in ten files ([#319](https://github.com/analog-ml/CircuitGenome/pull/319)).
- ♻️ Each compensation scheme is now one row of rules in `sizer/physics/compensation.py`, instead of checks on the scheme's name ([#317](https://github.com/analog-ml/CircuitGenome/pull/317)).
- ♻️ `sizer/physics/rnmc.py` is shorter and has clearer names (`find_stable_rnmc_design` → `stabilize_rnmc`, `RnmcLoop` → `RnmcAmplifier`) ([#313](https://github.com/analog-ml/CircuitGenome/pull/313)).
- ♻️ `circuit_view.py` reads each slot's devices with one function instead of three near-identical copies ([#312](https://github.com/analog-ml/CircuitGenome/pull/312)).
- ♻️ `GmIdPolicy` lists its length multipliers first and its gm/Id values after them ([#310](https://github.com/analog-ml/CircuitGenome/pull/310)).
- ♻️ The open-loop model is now one class, `OpenLoopResponse`, with one row per compensation scheme, replacing five separate functions ([#306](https://github.com/analog-ml/CircuitGenome/pull/306)).
- ♻️ `equations.py` is split in two: the textbook formulas stay, and the numerical open-loop model moves to `open_loop_response.py` ([#300](https://github.com/analog-ml/CircuitGenome/pull/300)).
- ♻️ The "Level-1" sizer is renamed the square-law sizer (`Level1Model` → `SquareLawModel`, `size_level1` → `size_square_law`) ([#299](https://github.com/analog-ml/CircuitGenome/pull/299)).
- 🧪 Only 6 tests are marked `slow` now (was 69), so `-m "not slow"` runs nearly every test in under two minutes ([#255](https://github.com/analog-ml/CircuitGenome/pull/255)).
- 🧪 `test_three_stage_pmos_cs_metrics_present` drops from 33 minutes to 2 seconds by building its circuit directly ([#253](https://github.com/analog-ml/CircuitGenome/pull/253)).
- ⚡ Circuit recognition is up to 1,000× faster on large netlists, with identical results ([#254](https://github.com/analog-ml/CircuitGenome/pull/254)).
- 🔧 The tests now run on a fresh checkout with `uv run pytest tests/`; pytest was missing from the dependencies ([#235](https://github.com/analog-ml/CircuitGenome/pull/235)).
- ♻️ `gmid/blocks.py` is folded into `gmid/analyze.py`, and four unused accessors are removed; behaviour is unchanged ([#230](https://github.com/analog-ml/CircuitGenome/pull/230)).
- ♻️ `sizer/shared/` is split into `physics/` (what both sizers use) and `verify/` (the ngspice bench); public imports are unchanged ([#215](https://github.com/analog-ml/CircuitGenome/pull/215)).
- ♻️ **Breaking:** simpler `SizingResult`: a `capacitors` dict replaces `cc_pf`/`cc2_pf`, `open_loop_measurable` becomes `open_loop_gain_measurable`, and `transistor_intents` is removed ([#251](https://github.com/analog-ml/CircuitGenome/pull/251)).
- ♻️ The RNMC full model is now written as nodal equations solved with numpy, instead of hand-expanded polynomials; results are unchanged ([#252](https://github.com/analog-ml/CircuitGenome/pull/252)).

### Added

- 🔧 Continuous integration on GitHub Actions: every pull request runs the full test suite and a wheel check, and a version tag publishes to PyPI ([#213](https://github.com/analog-ml/CircuitGenome/issues/213)) ([#330](https://github.com/analog-ml/CircuitGenome/pull/330)).
- ✨ The ngspice verification functions (`simulate_metrics`, `check_bias_soundness` and others) can now be imported from `circuitgenome.sizer` ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).

### Changed

- ♻️ A circuit's structure is now worked out once, by `analyze_circuit` in `shared/circuit_view.py`, instead of in four separate calls ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- ♻️ Metrics are now computed from an explicit stage chain (`shared/stage_chain.py`), replacing a 14-parameter function ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- ♻️ The sizer no longer checks which device model it has; each model answers `realized_gm()` itself, with unchanged results ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).

### Removed

- 🔥 The hand-written HTML code walkthroughs are removed; code documentation now lives only in docstrings and the Sphinx site ([#318](https://github.com/analog-ml/CircuitGenome/pull/318)).
- 🔥 `build_device_model()` is removed; nothing called it ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- 🔥 **Breaking:** `circuitgenome.sizer.shared.spice_sim` is removed; import the same names from `circuitgenome.sizer` instead ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- 🔥 **Breaking:** `equations.rnmc_stable` and `equations.rnmc_inner_damping` are removed; use `rnmc_pole_damping` instead ([#252](https://github.com/analog-ml/CircuitGenome/pull/252)).

## [0.3.0] – 2026-08-24

A second real PDK and the fully-differential campaign: SKY130 1.8 V for the
gm/Id sizer with a per-tech intent registry, the FD correctness work that took
fully-differential circuits from a mis-sensed CMFB to SPICE-verified open-loop
gain, CMRR and PSRR, and a recognizer that now reads *sized* netlists.

### Added

- ✨ The recognizer now reads *sized* SPICE netlists, with transistor sizes and foundry model names ([#169](https://github.com/analog-ml/CircuitGenome/pull/169)).
- ✨ SKY130 1.8 V PDK support for the gm/Id sizer ([#159](https://github.com/analog-ml/CircuitGenome/pull/159)).
- ✨ Per-tech gm/Id design intent, so each technology can override the default sizing choices; ships a working sky130 spec ([#187](https://github.com/analog-ml/CircuitGenome/pull/187)).
- ✨ Optional body-effect coefficients (`gamma`/`phi`) in the tech configs, fitted by `extract_tech.py --body-effect`, for a future body-effect-aware model ([#106](https://github.com/analog-ml/CircuitGenome/issues/106)).

### Changed

- ♻️ `vcm` and `rail_v` are now defined once, on `SizingSpec`, instead of copied across the gm/Id modules ([#207](https://github.com/analog-ml/CircuitGenome/pull/207)).
- ♻️ Grid snapping is now defined once, as `GridSpec.snap`, replacing five copies ([#206](https://github.com/analog-ml/CircuitGenome/pull/206)).
- ♻️ gm/Id techs no longer need the square-law parameters (`vth`, `mu_cox`, `lam`) in their config ([#195](https://github.com/analog-ml/CircuitGenome/pull/195)).
- ♻️ The stage-interface compatibility filter is renamed from `second_stage` to `stage_interface`; behaviour is unchanged ([#178](https://github.com/analog-ml/CircuitGenome/pull/178)).

### Fixed

- 🐛 The sizer now warns when it has to place a transistor the recognizer could not assign to a slot ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- 🐛 The analytical sizer now counts the cascode boost in output resistance, raising reported gain and CMRR on cascode circuits ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- 🐛 Three-stage designs whose predicted gain is too high to measure in SPICE are now flagged with `open_loop_measurable` ([#194](https://github.com/analog-ml/CircuitGenome/pull/194)).
- 🐛 The gm/Id `output_stage` block now means only the source-follower buffer; a third gain stage maps to `gain_stage` ([#172](https://github.com/analog-ml/CircuitGenome/pull/172)).
- 🐛 Fully-differential circuits without a CMFB no longer carry an unconnected `vcm_ref` pin ([#180](https://github.com/analog-ml/CircuitGenome/pull/180)).
- 🐛 The unused `cascoded_differential_pair_pmos` pattern is removed from the recognizer library ([#192](https://github.com/analog-ml/CircuitGenome/pull/192)).
- 🐛 `telescopic_cascode_load_nmos` can never bias, so it is tagged `bias_infeasible` and left out of default enumeration ([#189](https://github.com/analog-ml/CircuitGenome/issues/189)).
- 🐛 The SPICE slew-rate measurement now reads the steepest part of the edge instead of the slow settling tail ([#186](https://github.com/analog-ml/CircuitGenome/pull/186)).
- 🧪 `test_analytic_gain_gate_skips_spice` is repaired so it tests the gain gate again ([#186](https://github.com/analog-ml/CircuitGenome/pull/186)).
- 🐛 Fully-differential load resistors now land in the `load` slot and get sized, instead of keeping a 1 kΩ placeholder ([#163](https://github.com/analog-ml/CircuitGenome/pull/163)).
- 🐛 The fully-differential CMFB now senses the real outputs with the right loop polarity; the output common mode was unregulated before ([#167](https://github.com/analog-ml/CircuitGenome/pull/167)).
- 🐛 The stage-interface check now handles fully-differential circuits whose interface voltage is set by the CMFB ([#164](https://github.com/analog-ml/CircuitGenome/pull/164)).
- 🐛 The DC bias check now works on fully-differential circuits and reports railed or split outputs ([#166](https://github.com/analog-ml/CircuitGenome/pull/166)).
- 🐛 Fully-differential SPICE benches now use the standard open-input setup; the old cross-feedback ties gave wrong readings ([#170](https://github.com/analog-ml/CircuitGenome/pull/170)).
- 🐛 The five `ptm45` example specs are re-tuned so each sizes with every margin met, with a test to keep them that way ([#74](https://github.com/analog-ml/CircuitGenome/issues/74)).

### Docs

- 📝 SKY130 designer survey (`examples/sky130_results/`): how many topologies per template meet a SKY130 1.8 V spec in ngspice ([#205](https://github.com/analog-ml/CircuitGenome/pull/205)).
- 📝 The `equations.py` walkthrough is restructured around the square law, deriving every formula from it once ([#204](https://github.com/analog-ml/CircuitGenome/pull/204)).
- 📝 34 hand-written HTML code walkthroughs of the sizer and recognizer internals, shipped alongside the Sphinx docs ([#173](https://github.com/analog-ml/CircuitGenome/pull/173)).
- 📝 The HTML code walkthroughs are updated to match recent code changes ([#198](https://github.com/analog-ml/CircuitGenome/pull/198)).
- 📝 Documented why the fully-differential follower slots are left out of `_FD_PAIRS`, with a test guarding it ([#177](https://github.com/analog-ml/CircuitGenome/pull/177)).
- 📝 The gm/Id `blocks.py` walkthrough now derives the cascode input-resistance formula ([#176](https://github.com/analog-ml/CircuitGenome/pull/176)).
- 📝 The `intent.py` walkthrough is updated for the follower `output_stage` ([#174](https://github.com/analog-ml/CircuitGenome/pull/174)).
- 📝 Restructure this changelog to the Keep a Changelog + SemVer format (one line per PR).
- 📝 Clarify the overview template table and buffered op-amps ([#154](https://github.com/analog-ml/CircuitGenome/pull/154)).

### Internal / Build

- 🔧 Ignore `.claude/` and the `bsim4v5.out` ngspice scratch output, keeping local scratch files out of the untracked list ([#200](https://github.com/analog-ml/CircuitGenome/pull/200)).
- 🧪 New test locks in the measured fully-differential CMRR/PSRR (`test_fd_cmrr_psrr_measured`) ([#197](https://github.com/analog-ml/CircuitGenome/pull/197)).
- 🧪 New test checks that bias resistors appear only on cascode and tunable rails ([#188](https://github.com/analog-ml/CircuitGenome/pull/188)).
- 🧪 SPICE slew-rate and output-swing tests now also run on the real device techs (ptm45, gf180mcu) ([#185](https://github.com/analog-ml/CircuitGenome/pull/185)).
- 🧪 New tests lock in fully-differential open-loop AC metrics: two-stage passing, three-stage as an `xfail` ([#182](https://github.com/analog-ml/CircuitGenome/pull/182)).
- 🧪 The three-stage fully-differential AC test now passes with a ~66 dB assertion; its `xfail` came from a stale install ([#183](https://github.com/analog-ml/CircuitGenome/pull/183)).
- 🧪 Test coverage of the stage-interface reject path is restored (`test_stage_interface_rejects_unclosable_gap`) ([#124](https://github.com/analog-ml/CircuitGenome/issues/124)).
- 🔧 A test now pins that the untapped-load-branch filter is redundant with the `output_cardinality` filter; it stays as a safety net ([#193](https://github.com/analog-ml/CircuitGenome/pull/193)).

## [0.2.0] – 2026-07-08

The Sizer (Layer 3) and Designer (Layer 4): CP-SAT and gm/Id transistor sizing,
ngspice verification, the GF180MCU PDK, demand-driven bias construction, and the
railed-bias correctness campaign that took the GF180 benchmark from 0 accepted
cores to hundreds.

### Added

- ✨ Initial sizing module — Layer 3, OR-Tools CP-SAT W/L solver ([#52](https://github.com/analog-ml/CircuitGenome/pull/52)).
- ✨ Fully-differential two-stage op-amp sizing ([#53](https://github.com/analog-ml/CircuitGenome/pull/53)).
- ✨ Three-stage op-amp sizing — NMC + RNMC, SE + FD ([#54](https://github.com/analog-ml/CircuitGenome/pull/54)).
- ✨ PTM 45/32/22/16 nm technology configs, ngspice-extracted ([#58](https://github.com/analog-ml/CircuitGenome/pull/58)).
- ✨ ngspice metric verification — analytical vs SPICE via `--simulate` ([#60](https://github.com/analog-ml/CircuitGenome/pull/60)).
- ✨ gm/Id-based sizing for PTM technologies ([#72](https://github.com/analog-ml/CircuitGenome/pull/72)).
- ✨ gm/Id cascode-aware output resistance + `CASCODE` sizing role (phase 2a) ([#82](https://github.com/analog-ml/CircuitGenome/pull/82)).
- ✨ gm/Id sizing of degeneration / tail / bias resistors (phase 2b) ([#83](https://github.com/analog-ml/CircuitGenome/pull/83)).
- ✨ gm/Id CMFB sizing + FD/three-stage coverage (phase 3) ([#84](https://github.com/analog-ml/CircuitGenome/pull/84)).
- ✨ PTM gm/Id-only dispatch + bias-aware metric reporting ([#85](https://github.com/analog-ml/CircuitGenome/pull/85)).
- ✨ gm/Id redesign — block-based PTM pipeline + SPICE-grounded metrics ([#86](https://github.com/analog-ml/CircuitGenome/pull/86)).
- ✨ GF180MCU foundry PDK for the gm/Id sizer ([#87](https://github.com/analog-ml/CircuitGenome/pull/87)).
- ✨ Export the synthesizer public API from the package root ([#88](https://github.com/analog-ml/CircuitGenome/pull/88)).
- ✨ Expose recognizer and sizer public APIs from the package root ([#89](https://github.com/analog-ml/CircuitGenome/pull/89)).
- ✨ Structure design intent as a Spec → Block → Transistor hierarchy ([#92](https://github.com/analog-ml/CircuitGenome/pull/92)).
- ✨ Designer (Layer 4) — spec-driven synthesis + sizing + SPICE verification ([#95](https://github.com/analog-ml/CircuitGenome/pull/95)).
- ✨ SPICE measurement of CMRR, PSRR+, output swing and two-edge slew rate ([#97](https://github.com/analog-ml/CircuitGenome/pull/97)).
- ✨ Honest rejection diagnostics + SPICE measurement-gap fixes ([#98](https://github.com/analog-ml/CircuitGenome/pull/98)).
- ✨ Demand-driven bias construction from a typed leg library ([#103](https://github.com/analog-ml/CircuitGenome/pull/103)).
- ✨ Cascode leg kinds + cascoded `pref` branch (bias phase 2) ([#107](https://github.com/analog-ml/CircuitGenome/pull/107)).
- ✨ Deliberate current margin for knife-edge current-source loads ([#115](https://github.com/analog-ml/CircuitGenome/pull/115)).
- ✨ Stage-interface level compatibility filter + PMOS common-source second stage ([#118](https://github.com/analog-ml/CircuitGenome/pull/118)).
- ✨ Re-wire `common_drain` as a true follower + add the NMOS complement ([#119](https://github.com/analog-ml/CircuitGenome/pull/119)).
- ✨ Wide-swing telescopic loads + cascode-leg bias-anchor fix ([#133](https://github.com/analog-ml/CircuitGenome/pull/133)).
- ✨ `output_stage` category + buffered op-amp topologies (un-park #125 followers) ([#134](https://github.com/analog-ml/CircuitGenome/pull/134)).
- ✨ Re-add stacked-diode cascode tails behind `bias_infeasible`/`include_infeasible` for DSE ([#136](https://github.com/analog-ml/CircuitGenome/pull/136)).
- ✨ Non-inverting current-mirror stage to unlock the NMC templates ([#140](https://github.com/analog-ml/CircuitGenome/pull/140)).

### Changed

- ♻️ Separate gm/Id sizing into its own block-based pipeline (phase 1) ([#81](https://github.com/analog-ml/CircuitGenome/pull/81)).
- ♻️ Restructure the sizing workflow as 5 phases with typed hand-offs ([#94](https://github.com/analog-ml/CircuitGenome/pull/94)).
- ♻️ Rename `common_source`/`common_drain` to explicit polarity suffixes ([#135](https://github.com/analog-ml/CircuitGenome/pull/135)).
- ♻️ Group the compatibility filters into a subpackage + split docs ([#137](https://github.com/analog-ml/CircuitGenome/pull/137)).
- ♻️ Unify the buffered-topology naming convention ([#143](https://github.com/analog-ml/CircuitGenome/pull/143)).

### Fixed

- 🐛 CLI printed sub-micron W/L as `0µm` — now 3 decimals ([#59](https://github.com/analog-ml/CircuitGenome/pull/59)).
- 🐛 Size and model resistor loads (was a hardcoded 1 kΩ placeholder) ([#66](https://github.com/analog-ml/CircuitGenome/pull/66)).
- 🐛 Enforce current-mirror ratios so the bias network produces the assumed currents ([#68](https://github.com/analog-ml/CircuitGenome/pull/68)).
- 🐛 Cap modeled gm at the weak-inversion ceiling `gm ≤ Id/(n·φt)` ([#70](https://github.com/analog-ml/CircuitGenome/pull/70)).
- 🐛 Close the gm/Id gain/GBW analytical-vs-SPICE gap ([#78](https://github.com/analog-ml/CircuitGenome/pull/78)).
- 🐛 Honest `--simulate` reporting — measured gain + bias diagnostic instead of `n/a` ([#79](https://github.com/analog-ml/CircuitGenome/pull/79)).
- 🐛 Discard AC extractions with an implausible phase margin ([#96](https://github.com/analog-ml/CircuitGenome/pull/96)).
- 🐛 Resolve spurious bias infeasibility — rig ibias direction + bias-flavor pruning ([#101](https://github.com/analog-ml/CircuitGenome/pull/101)).
- 🐛 Size the `tunable` bias legs per consumer ([#104](https://github.com/analog-ml/CircuitGenome/pull/104)).
- 🐛 Plan cascode-load currents from KCL at the folding node ([#105](https://github.com/analog-ml/CircuitGenome/pull/105)).
- 🐛 Pick Cc from the stability floor + size compensation resistors ([#116](https://github.com/analog-ml/CircuitGenome/pull/116)).
- 🐛 Re-wire cascode tails as wide-swing mirrors on a new cascode-level rail ([#120](https://github.com/analog-ml/CircuitGenome/pull/120)).
- 🐛 Define the untapped differential branch for current-source loads ([#121](https://github.com/analog-ml/CircuitGenome/pull/121)).
- 🐛 Park `inverter_based_input` as unsupported pending a fixed-Vgs sizing path ([#123](https://github.com/analog-ml/CircuitGenome/pull/123)).
- 🐛 Park `differential_ota_second_stage` + compensation inversion-parity filter ([#127](https://github.com/analog-ml/CircuitGenome/pull/127)).
- 🐛 Stage-interface window check + gm/Id repair for cascode loads ([#128](https://github.com/analog-ml/CircuitGenome/pull/128)).
- 🐛 Park follower second stages + gate on the analytic gain estimate ([#130](https://github.com/analog-ml/CircuitGenome/pull/130)).
- 🐛 Fold grid steps into the CP-SAT coefficients; clean up the analytical path ([#131](https://github.com/analog-ml/CircuitGenome/pull/131)).
- 🐛 Swing-aware gm/Id floors + fixed-CM swing bench ([#132](https://github.com/analog-ml/CircuitGenome/pull/132)).
- 🐛 Make analytical CMRR cascode-aware for cascode tails ([#146](https://github.com/analog-ml/CircuitGenome/pull/146)).
- 🐛 Gate resistor-loaded gain when the inter-stage bias is invalid ([#149](https://github.com/analog-ml/CircuitGenome/pull/149)).

### Removed

- 🔥 Drop the PTM 32/22/16 nm nodes (no gm/Id LUT), keep ptm45 ([#138](https://github.com/analog-ml/CircuitGenome/pull/138)).

### Docs

- 📝 Restructure `docs/papers` + `examples/acst_results`; fix doc & test references ([#55](https://github.com/analog-ml/CircuitGenome/pull/55)).
- 📝 Slim the README, enrich references, add a Contributing section ([#56](https://github.com/analog-ml/CircuitGenome/pull/56)).
- 📝 Correct the Initial Sizer scope in the overview (all seven topologies) ([#57](https://github.com/analog-ml/CircuitGenome/pull/57)).
- 📝 gm/Id sizing-workflow theory page (roles vs functional blocks) ([#93](https://github.com/analog-ml/CircuitGenome/pull/93)).
- 📝 Show the number of generated circuits per template ([#139](https://github.com/analog-ml/CircuitGenome/pull/139)).
- 📝 Add GF180MCU difficulty-ladder sizing specs ([#142](https://github.com/analog-ml/CircuitGenome/pull/142)).
- 📝 Overhaul the Sphinx docs — Furo nav, per-module pages, theory, landing page ([#144](https://github.com/analog-ml/CircuitGenome/pull/144)).
- 📝 Simplify the README and point detail to the Sphinx docs ([#152](https://github.com/analog-ml/CircuitGenome/pull/152)).

### Internal / Build

- 🔧 Release 0.2.0 — complete package data + numpy dependency ([#153](https://github.com/analog-ml/CircuitGenome/pull/153)).
- 🧪 Include the cascode saturation margin in bias-level test expectations ([#117](https://github.com/analog-ml/CircuitGenome/pull/117)).
- 🔧 Track `uv.lock`; add an explanation guideline to CLAUDE.md ([#122](https://github.com/analog-ml/CircuitGenome/pull/122)).
- 🔧 Ignore `.mem/` and `.copilot/` directories ([#90](https://github.com/analog-ml/CircuitGenome/pull/90)).

## [0.1.0] – 2026-06-20

The Synthesizer (topology enumeration) and the Subcircuit / Functional Block
Recognizer (Phase 1 + Phase 2 MVP): all seven op-amp templates, the 7-rail bias
model, CMFB for fully-differential outputs, the SR/FBR round-trip pipeline, and
the `recognize` CLI.

### Added

- ✨ Analog circuit topology synthesizer — Phase 1 ([#1](https://github.com/analog-ml/CircuitGenome/pull/1)).
- ✨ Three-stage op-amp topologies — NMC and RNMC compensation ([#4](https://github.com/analog-ml/CircuitGenome/pull/4)).
- ✨ Polarity compatibility filter for input_pair/load/tail_current ([#8](https://github.com/analog-ml/CircuitGenome/pull/8)).
- ✨ `output_cardinality` tag + output-compatibility filter for cascode loads ([#13](https://github.com/analog-ml/CircuitGenome/pull/13)).
- ✨ CMFB module for fully-differential op-amps + `vcm_ref` port (Phase B) ([#14](https://github.com/analog-ml/CircuitGenome/pull/14)).
- ✨ Distinct load in/out nets merged via `alias_of` (`net_aliasing`) ([#16](https://github.com/analog-ml/CircuitGenome/pull/16)).
- ✨ Topology visualizer — Streamlit + pyvis explorer (Phase 1) ([#22](https://github.com/analog-ml/CircuitGenome/pull/22)).
- ✨ PyPI packaging metadata + `__version__` ([#25](https://github.com/analog-ml/CircuitGenome/pull/25)).
- ✨ Read the Docs build configuration ([#26](https://github.com/analog-ml/CircuitGenome/pull/26)).
- ✨ Subcircuit Recognizer + Functional Block Recognizer — Phase 2 MVP ([#37](https://github.com/analog-ml/CircuitGenome/pull/37)).
- ✨ SR pattern coverage for all `one_stage_opamp` variants (24 patterns) + R/C parsing ([#38](https://github.com/analog-ml/CircuitGenome/pull/38)).
- ✨ SR patterns for `two_stage_opamp_single_ended` (compensation + second_stage) ([#39](https://github.com/analog-ml/CircuitGenome/pull/39)).
- ✨ SR patterns + round-trip tests for `two_stage_opamp_fully_differential` (34 patterns) ([#40](https://github.com/analog-ml/CircuitGenome/pull/40)).
- ✨ Round-trip tests for all four three-stage topologies ([#41](https://github.com/analog-ml/CircuitGenome/pull/41)).
- ✨ `circuitgenome recognize` CLI subcommand ([#42](https://github.com/analog-ml/CircuitGenome/pull/42)).
- ✨ Multi-level SR recognition with primitive patterns ([#44](https://github.com/analog-ml/CircuitGenome/pull/44)).
- ✨ Topology-free FBR via `circuit_block` grouping ([#46](https://github.com/analog-ml/CircuitGenome/pull/46)).
- ✨ Show device refs in FBR CLI output ([#47](https://github.com/analog-ml/CircuitGenome/pull/47)).

### Changed

- ♻️ Redesign the load category — canonical interface; fix folded/telescopic cascode ([#5](https://github.com/analog-ml/CircuitGenome/pull/5)).
- ♻️ Split `tail_current` into PMOS/NMOS variant pairs ([#6](https://github.com/analog-ml/CircuitGenome/pull/6)).
- ♻️ `bias_generation`: ladder-based diode/resistor generators ([#7](https://github.com/analog-ml/CircuitGenome/pull/7)).
- ♻️ Prune unused `bias_generation` output rails per circuit ([#10](https://github.com/analog-ml/CircuitGenome/pull/10)).
- ♻️ Unify `bias_generation` leg structure + add the tail-current bias rail ([#11](https://github.com/analog-ml/CircuitGenome/pull/11)).
- ♻️ Static 7-rail `bias_generation` base with independent rails ([#12](https://github.com/analog-ml/CircuitGenome/pull/12)).
- ♻️ Gate the `cmfb` slot by load `output_cardinality` ([#15](https://github.com/analog-ml/CircuitGenome/pull/15)).
- ♻️ Rename `compatibility.py` → `polarity_compatibility.py` ([#20](https://github.com/analog-ml/CircuitGenome/pull/20)).

### Fixed

- 🐛 Swapped polarity/display_name for telescopic cascode loads ([#9](https://github.com/analog-ml/CircuitGenome/pull/9)).
- 🐛 Prune `tail_current`/rail-7 for `inverter_based_input` ([#19](https://github.com/analog-ml/CircuitGenome/pull/19)).
- 🐛 SPICE device-ref naming — suffix the slot name instead of prefixing it ([#24](https://github.com/analog-ml/CircuitGenome/pull/24)).
- 🐛 Correct `gain_stage_1` candidate ranking in topology-free FBR ([#49](https://github.com/analog-ml/CircuitGenome/pull/49)).

### Docs

- 📝 Add the README ([#2](https://github.com/analog-ml/CircuitGenome/pull/2)).
- 📝 Add Sphinx documentation (Alabaster theme) ([#3](https://github.com/analog-ml/CircuitGenome/pull/3)).
- 📝 Add the module gallery and embed `all.svg` in the module-categories docs ([#23](https://github.com/analog-ml/CircuitGenome/pull/23)).
- 📝 Fix stale bias-rail and circuit-count docs after the 7-rail refactor ([#27](https://github.com/analog-ml/CircuitGenome/pull/27)).
- 📝 SR Milestone 2 design doc — primitive patterns & multi-level composition ([#43](https://github.com/analog-ml/CircuitGenome/pull/43)).
- 📝 Remove MVP references and update recognizer coverage ([#50](https://github.com/analog-ml/CircuitGenome/pull/50)).

[Unreleased]: https://github.com/analog-ml/CircuitGenome/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/analog-ml/CircuitGenome/releases/tag/v0.3.0
[0.2.0]: https://github.com/analog-ml/CircuitGenome/releases/tag/v0.2.0
[0.1.0]: https://github.com/analog-ml/CircuitGenome/releases/tag/v0.1.0
