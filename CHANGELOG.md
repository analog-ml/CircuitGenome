# Changelog

All notable changes to CircuitGenome are documented here. The format is based
on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and this project
adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

Each entry is a one-line summary linking the pull request that made the change;
open the PR for the full root-cause / design detail. Emoji legend:
✨ feature · 🐛 fix · ♻️ refactor · ⚡ performance · 🔥 removal · 📝 docs ·
🧪 tests · 🔧 chore/build.

## [Unreleased]

## [0.6.0] – 2026-12-30

A release of fixes, with no new feature. Reviews of the code found bugs in the
sizers, the ngspice benches, the recognizer and the command line, and 34 are
fixed here: targets the sizer ignored, predictions that left a device out,
benches that read the wrong value, and specs that crashed the sizer instead of
being refused. Several fixes are for Windows: every text file is read and
written as UTF-8, and `optimize` and the PDK export no longer fail on Windows
paths. The benchmark pages are re-run on the fixed code, and the docs are
brought back in line with it. Two output names change: `optimize` names its
files after the netlist file (`circuit_0026_flat_sized.ckt`), and `report.json`
names each best point as `<template>/<circuit>`.

### Changed

- ⚡ Fully-differential three-stage op-amps enumerate in seconds, not tens of minutes ([#570](https://github.com/analog-ml/CircuitGenome/pull/570)).
- 🔧 CI gives the test suite 90 minutes; on slower runners it took over 60 ([#565](https://github.com/analog-ml/CircuitGenome/pull/565)).

### Fixed

- 🐛 A phase-margin target of 90° or more no longer crashes the op-amp sizer ([#570](https://github.com/analog-ml/CircuitGenome/pull/570)).
- 🐛 Bandgap, filter and sample-and-hold specs refuse a zero bound the sizer divides by ([#570](https://github.com/analog-ml/CircuitGenome/pull/570)).
- 🐛 A mirror-loaded circuit meets the generic example specs, slew rate included ([#569](https://github.com/analog-ml/CircuitGenome/pull/569)).
- 🐛 Spec files take numbers like `20e-6`, and an error names a value that is not one ([#568](https://github.com/analog-ml/CircuitGenome/pull/568)).
- 🐛 **Breaking:** `optimize` names its sized netlist and trace after the netlist file ([#568](https://github.com/analog-ml/CircuitGenome/pull/568)).
- 🐛 A PDK netlist can be written to another Windows drive than the package's ([#568](https://github.com/analog-ml/CircuitGenome/pull/568)).
- 🐛 `load_tech("sky130")` works next to a folder named `sky130` ([#568](https://github.com/analog-ml/CircuitGenome/pull/568)).
- 🐛 `extract_tech.py` updates only the values it measured, and no longer crashes ([#568](https://github.com/analog-ml/CircuitGenome/pull/568)).
- 🐛 `recognize` without `--topology` finds the real load and stages, no phantom ones ([#567](https://github.com/analog-ml/CircuitGenome/pull/567)).
- 🐛 `unrecognized_devices` lists the devices no functional block covers ([#567](https://github.com/analog-ml/CircuitGenome/pull/567)).
- 🐛 The netlist parser reads `*` comments, `+` continuations and upper-case keywords ([#567](https://github.com/analog-ml/CircuitGenome/pull/567)).
- 🐛 `recognize` and `size` print the parser's reason as an error, not a traceback ([#567](https://github.com/analog-ml/CircuitGenome/pull/567)).
- 🐛 `build_circuit` accepts the variants of a circuit it built with a pruned slot ([#567](https://github.com/analog-ml/CircuitGenome/pull/567)).
- 🐛 **Breaking:** `report.json` names each best point by its template and circuit ([#567](https://github.com/analog-ml/CircuitGenome/pull/567)).
- 🐛 The visualizer explains a combination the compensation filter rejects ([#567](https://github.com/analog-ml/CircuitGenome/pull/567)).
- 🐛 An LDO with no `vin` net leaves `vaux` out, in the sizer and in the bench alike ([#565](https://github.com/analog-ml/CircuitGenome/pull/565)).
- 🐛 A StrongARM's predicted energy counts both of its input pair's drains ([#565](https://github.com/analog-ml/CircuitGenome/pull/565)).
- 🐛 A sample-and-hold's predicted acquisition no longer grows with `t_track` ([#565](https://github.com/analog-ml/CircuitGenome/pull/565)).
- 🐛 The sample-and-hold bench reads the same acquisition time on a longer phase ([#565](https://github.com/analog-ml/CircuitGenome/pull/565)).
- 🐛 `size_vco` raises `ValueError`, not `TypeError`, for a ring that does not swing ([#565](https://github.com/analog-ml/CircuitGenome/pull/565)).
- 🐛 The filter sizer no longer returns a bias current past the power bound ([#564](https://github.com/analog-ml/CircuitGenome/pull/564)).
- 🐛 A bandgap spec outside the PNP table or under 5 °C wide is refused, not mis-sized ([#564](https://github.com/analog-ml/CircuitGenome/pull/564)).
- 🐛 A failed start-up run is no longer reported as a bandgap that does not start up ([#564](https://github.com/analog-ml/CircuitGenome/pull/564)).
- 🐛 The LDO load-step bench no longer under-reads the droop on a small capacitor ([#564](https://github.com/analog-ml/CircuitGenome/pull/564)).
- 🐛 A bias rejection is reported with the warning of the check that failed ([#562](https://github.com/analog-ml/CircuitGenome/pull/562)).
- 🐛 The swing bench drives the output over the whole supply at any `vcm_v` ([#562](https://github.com/analog-ml/CircuitGenome/pull/562)).
- 🐛 The Miller cap is no longer grown past the slew-rate target's ceiling ([#561](https://github.com/analog-ml/CircuitGenome/pull/561)).
- 🐛 A one-stage GBW target and a three-stage gain target are no longer ignored ([#561](https://github.com/analog-ml/CircuitGenome/pull/561)).
- 🐛 A cascoded second stage's predicted PSRR+ counts its cascode ([#561](https://github.com/analog-ml/CircuitGenome/pull/561)).
- 🐛 A resistor tail with no room under its rail is rejected instead of sized ([#560](https://github.com/analog-ml/CircuitGenome/pull/560)).
- 🐛 An unbuffered three-stage amplifier's swing is read off its output devices ([#560](https://github.com/analog-ml/CircuitGenome/pull/560)).
- 🐛 The Miller cap is planned for the slew rate the first stage really delivers ([#560](https://github.com/analog-ml/CircuitGenome/pull/560)).
- 🐛 The recognizer fills a netlist's slots the same way in any device-line order ([#559](https://github.com/analog-ml/CircuitGenome/pull/559)).
- 🐛 Read and write every text file as UTF-8, so the package runs on Windows ([#558](https://github.com/analog-ml/CircuitGenome/pull/558)).

### Docs

- 📝 The benchmark pages and the knob-search samples are re-run on the fixed sizer ([#566](https://github.com/analog-ml/CircuitGenome/pull/566)).
- 📝 The comparator, sample-and-hold and spec-sweep benchmarks are rerun on current code ([#571](https://github.com/analog-ml/CircuitGenome/pull/571)).
- 📝 Every function's docstring names its parameters and result, and a test keeps it so ([#570](https://github.com/analog-ml/CircuitGenome/pull/570)).
- 📝 Comments and counts that no longer matched the code are corrected ([#570](https://github.com/analog-ml/CircuitGenome/pull/570)).
- 📝 The sizing theory page gives the Cc rule the sizer uses and a tested example ([#569](https://github.com/analog-ml/CircuitGenome/pull/569)).
- 📝 The Python API page's snippets run as written and give the current circuit count ([#569](https://github.com/analog-ml/CircuitGenome/pull/569)).
- 📝 The CLI page shows current sample outputs, with CMRR, PSRR and swing measured ([#569](https://github.com/analog-ml/CircuitGenome/pull/569)).
- 📝 The recognizer and synthesizer pages give the current pattern and variant counts ([#569](https://github.com/analog-ml/CircuitGenome/pull/569)).
- 📝 The install page lists every dependency and ngspice, and the test suite's real time ([#569](https://github.com/analog-ml/CircuitGenome/pull/569)).
- 📝 The README's first command runs from a PyPI install, without `examples/` ([#569](https://github.com/analog-ml/CircuitGenome/pull/569)).
- 🔥 The synthesizer's `CLAUDE.md` explainer is gone; the Sphinx pages cover it ([#569](https://github.com/analog-ml/CircuitGenome/pull/569)).
- 🧪 Tests pin the numbers the theory, Python API and module pages quote ([#569](https://github.com/analog-ml/CircuitGenome/pull/569)).
- 📝 The docs say a mirror load is sized as a `gain_stage` device, as the code does ([#563](https://github.com/analog-ml/CircuitGenome/pull/563)).

## [0.5.0] – 2026-12-17

Seven circuit types join the op-amp: low-dropout regulators (LDOs), clocked
comparators, ring VCOs, active filters, bandgap references, charge pumps and
sample-and-holds. Each one is synthesized, sized, measured in ngspice and
designed to a spec (`synthesize --type`, `design --type`), and has a benchmark
section on the predicted vs. measured page. A cascoded gain stage doubles the
two- and three-stage op-amps, so the eight types now build more than 100,000
circuits. LDOs, comparators and ring VCOs also run on sky130. `synthesize`
writes each topology into its own folder, which moves its output files.

### Added

- ✨ `synthesize --type ldo` also builds LDOs with the cascoded gain stage, 972 in all ([#554](https://github.com/analog-ml/CircuitGenome/pull/554)).
- ✨ `synthesize --type sample_hold` also builds a two-stage follower, 1,134 circuits ([#553](https://github.com/analog-ml/CircuitGenome/pull/553)).
- ✨ `size_sample_hold` sizes a two-stage follower, compensated for unity gain ([#553](https://github.com/analog-ml/CircuitGenome/pull/553)).
- ✨ `synthesize --type filter` also builds high-pass filters, 4,104 filters in all ([#552](https://github.com/analog-ml/CircuitGenome/pull/552)).
- ✨ A filter spec's `response: highpass` sizes and measures a high-pass filter ([#552](https://github.com/analog-ml/CircuitGenome/pull/552)).
- ✨ A high-pass filter benchmark spec, and its predicted vs. measured page section ([#552](https://github.com/analog-ml/CircuitGenome/pull/552)).
- ✨ A cascoded common-source gain stage doubles the two- and three-stage op-amps ([#551](https://github.com/analog-ml/CircuitGenome/pull/551)).
- ✨ `synthesize --type filter` also builds filters around buffered two-stage op-amps ([#550](https://github.com/analog-ml/CircuitGenome/pull/550)).
- ✨ A sample-and-hold benchmark spec, and its predicted vs. measured page section ([#542](https://github.com/analog-ml/CircuitGenome/pull/542)).
- ✨ `design --type sample_hold` designs sample-and-holds to a sample-and-hold spec ([#541](https://github.com/analog-ml/CircuitGenome/pull/541)).
- ✨ `simulate_sample_hold` measures a sized sample-and-hold over five cycles in ngspice ([#540](https://github.com/analog-ml/CircuitGenome/pull/540)).
- ✨ `size_sample_hold` sizes a sample-and-hold and predicts its four metrics ([#538](https://github.com/analog-ml/CircuitGenome/pull/538)).
- ✨ `synthesize --type sample_hold`: a sampling switch, a hold capacitor and a follower ([#536](https://github.com/analog-ml/CircuitGenome/pull/536)).
- ✨ A charge pump benchmark spec, and the pumps' predicted vs. measured page section ([#535](https://github.com/analog-ml/CircuitGenome/pull/535)).
- ✨ `design --type charge_pump` designs charge pumps to a charge pump spec ([#534](https://github.com/analog-ml/CircuitGenome/pull/534)).
- ✨ `simulate_charge_pump` measures a sized charge pump's currents and pulse charges ([#533](https://github.com/analog-ml/CircuitGenome/pull/533)).
- ✨ `size_charge_pump` sizes a charge pump and predicts its currents and power ([#532](https://github.com/analog-ml/CircuitGenome/pull/532)).
- ✨ `synthesize --type charge_pump`: PLL charge pumps, switched at the drain or source ([#531](https://github.com/analog-ml/CircuitGenome/pull/531)).
- ✨ A bandgap benchmark spec, and the bandgaps' predicted vs. measured page section ([#530](https://github.com/analog-ml/CircuitGenome/pull/530)).
- ✨ `design --type bandgap` designs bandgap references to a bandgap spec ([#529](https://github.com/analog-ml/CircuitGenome/pull/529)).
- ✨ `simulate_bandgap` measures a sized bandgap in ngspice, after a start-up check ([#528](https://github.com/analog-ml/CircuitGenome/pull/528)).
- ✨ `size_bandgap` sizes a bandgap reference and predicts its six metrics ([#527](https://github.com/analog-ml/CircuitGenome/pull/527)).
- ✨ A bandgap start-up check: the supply ramps from 0 V and the output must arrive ([#525](https://github.com/analog-ml/CircuitGenome/pull/525)).
- ✨ `synthesize --type bandgap`: bandgap references over a PNP core ([#524](https://github.com/analog-ml/CircuitGenome/pull/524)).
- ✨ A deck can run at one temperature or sweep it, with tight solver tolerances ([#523](https://github.com/analog-ml/CircuitGenome/pull/523)).
- ✨ A PNP is a device kind: GF180's unit PNP in netlists and decks, with its table ([#522](https://github.com/analog-ml/CircuitGenome/pull/522)).
- ✨ A filter benchmark spec, and the filters' predicted vs. measured page section ([#521](https://github.com/analog-ml/CircuitGenome/pull/521)).
- ✨ `design --type filter` designs active filters to a filter spec ([#520](https://github.com/analog-ml/CircuitGenome/pull/520)).
- ✨ `simulate_filter` measures a sized active filter's response and power in ngspice ([#519](https://github.com/analog-ml/CircuitGenome/pull/519)).
- ✨ `size_filter` sizes an active filter's op-amp and network and predicts its response ([#518](https://github.com/analog-ml/CircuitGenome/pull/518)).
- ✨ `synthesize --type filter`: Sallen-Key and multiple-feedback low-pass filters ([#516](https://github.com/analog-ml/CircuitGenome/pull/516)).
- ✨ LDOs report how far the output sits from its target, and the benchmarks bound it ([#485](https://github.com/analog-ml/CircuitGenome/pull/485)).
- ✨ `ldo_two_stage_ea_nmos_pass`: an NMOS-pass LDO with a two-stage error amplifier ([#480](https://github.com/analog-ml/CircuitGenome/pull/480)).
- ✨ `ldo_one_stage_ea_nmos_pass`: an LDO with an NMOS pass device and a second rail ([#477](https://github.com/analog-ml/CircuitGenome/pull/477)).
- ✨ LDOs size and measure on sky130, with a 1.8 V benchmark spec ([#473](https://github.com/analog-ml/CircuitGenome/pull/473)).
- ✨ Comparators size and measure on sky130, with its mismatch and a 1.8 V benchmark ([#471](https://github.com/analog-ml/CircuitGenome/pull/471)).
- ✨ Ring VCOs size and measure on sky130, with a 1.8 V benchmark spec ([#470](https://github.com/analog-ml/CircuitGenome/pull/470)).
- ✨ Comparators report the kickback charge on their inputs, with a spec bound ([#455](https://github.com/analog-ml/CircuitGenome/pull/455)).
- ✨ Comparators report their input-referred noise, with a spec bound `noise_max_v` ([#461](https://github.com/analog-ml/CircuitGenome/pull/461)).
- ✨ VCOs report tuning gain, linearity and supply sensitivity, each with a spec bound ([#453](https://github.com/analog-ml/CircuitGenome/pull/453)).
- ✨ VCOs report period jitter and phase noise from thermal noise, with spec bounds ([#462](https://github.com/analog-ml/CircuitGenome/pull/462)).
- ✨ `ring_vco_diff_3` and `ring_vco_diff_4`: differential ring VCOs with replica bias ([#464](https://github.com/analog-ml/CircuitGenome/pull/464)).
- ✨ `design --retarget-rounds` also re-sizes LDOs that miss the spec in ngspice ([#456](https://github.com/analog-ml/CircuitGenome/pull/456)).
- ✨ `design --knob-search-budget` also searches the knobs of LDOs that miss the spec ([#458](https://github.com/analog-ml/CircuitGenome/pull/458)).
- ✨ `ldo_two_stage_ea`: an LDO template with a two-stage error amplifier ([#460](https://github.com/analog-ml/CircuitGenome/pull/460)).
- ✨ `ldo_one_stage_ea_capless`: an LDO template for an output with no large capacitor ([#463](https://github.com/analog-ml/CircuitGenome/pull/463)).
- ✨ `size_comparator` predicts offset, sizes to `offset_max_v`; the bench measures it ([#449](https://github.com/analog-ml/CircuitGenome/pull/449)).
- ✨ `synthesize`, `size_comparator` and `design` gain a double-tail comparator ([#457](https://github.com/analog-ml/CircuitGenome/pull/457)).
- ✨ `design --type vco` designs ring VCOs, rejecting any that does not swing fully ([#446](https://github.com/analog-ml/CircuitGenome/pull/446)).
- ✨ `simulate_vco` measures ring VCOs and reports any that fail to swing rail to rail ([#445](https://github.com/analog-ml/CircuitGenome/pull/445)).
- ✨ `size_vco` sizes ring VCOs and predicts their frequency range and power ([#444](https://github.com/analog-ml/CircuitGenome/pull/444)).
- ✨ LDOs get a load-transient droop: predicted, measured and bounded by `droop_max_v` ([#450](https://github.com/analog-ml/CircuitGenome/pull/450)).
- ✨ `synthesize --type vco` builds current-starved ring VCOs of three and five stages ([#443](https://github.com/analog-ml/CircuitGenome/pull/443)).
- ✨ `ldo_one_stage_ea_buffered` puts a source follower in front of the LDO's pass gate ([#451](https://github.com/analog-ml/CircuitGenome/pull/451)).
- ✨ `design --type comparator` designs StrongARMs, rejecting any that decides wrong ([#441](https://github.com/analog-ml/CircuitGenome/pull/441)).
- ✨ `simulate_comparator` measures StrongARMs in ngspice and counts wrong decisions ([#440](https://github.com/analog-ml/CircuitGenome/pull/440)).
- ✨ `size_comparator` sizes StrongARMs and predicts delay, energy and reset time ([#439](https://github.com/analog-ml/CircuitGenome/pull/439)).
- ✨ GF180 ships an I–V table for switches and devices far above threshold ([#438](https://github.com/analog-ml/CircuitGenome/pull/438)).
- ✨ `synthesize --type comparator` builds 16 clocked StrongARM comparators ([#437](https://github.com/analog-ml/CircuitGenome/pull/437)).
- ✨ Comparators report the input common-mode range they work over, with spec bounds ([#452](https://github.com/analog-ml/CircuitGenome/pull/452)).
- ✨ The SPICE toolbox can write clock pulses and read crossings and averages ([#435](https://github.com/analog-ml/CircuitGenome/pull/435)).
- ✨ `design --all --type ldo` designs LDOs end to end ([#411](https://github.com/analog-ml/CircuitGenome/pull/411)).
- ✨ `simulate_ldo` measures a sized LDO's metrics in ngspice ([#409](https://github.com/analog-ml/CircuitGenome/pull/409)).
- ✨ `size_ldo` predicts phase margin and raises the error amp's bias to meet it ([#408](https://github.com/analog-ml/CircuitGenome/pull/408)).
- ✨ `size_ldo` sizes an LDO and predicts its dropout, loop gain and regulation ([#407](https://github.com/analog-ml/CircuitGenome/pull/407)).
- ✨ `synthesize --type ldo` builds low-dropout regulators (LDOs) ([#405](https://github.com/analog-ml/CircuitGenome/pull/405)).
- ✨ A sizing spec can set a single-ended output's quiescent level (`vout_level_v`) ([#406](https://github.com/analog-ml/CircuitGenome/pull/406)).
- ✨ A sizing spec can set a single-ended op-amp's input common mode (`vcm_v`) ([#402](https://github.com/analog-ml/CircuitGenome/pull/402)).

### Changed

- ♻️ The time-stepping network settles a held circuit; waveforms get a settling reader ([#537](https://github.com/analog-ml/CircuitGenome/pull/537)).
- ♻️ A loop's phase-margin reading is shared in `network/`, for any circuit type ([#526](https://github.com/analog-ml/CircuitGenome/pull/526)).
- ♻️ The whole-transistor small-signal network the LDO reads is shared in `network/` ([#517](https://github.com/analog-ml/CircuitGenome/pull/517)).
- ♻️ A template names the op-amp it embeds in one entry; LDO templates use it ([#515](https://github.com/analog-ml/CircuitGenome/pull/515)).
- ♻️ The op-amp model reads each gate's AC-measured capacitance, as the LDO does ([#474](https://github.com/analog-ml/CircuitGenome/pull/474)).
- ✨ Comparator delay and offset follow the currents the sized switches really pass ([#465](https://github.com/analog-ml/CircuitGenome/pull/465)).
- ✨ Ring VCO frequency and power are read from the sized ring followed step by step ([#467](https://github.com/analog-ml/CircuitGenome/pull/467)).
- ✨ LDO phase margin reads real gate capacitances, overlaps included; design margin 2° ([#468](https://github.com/analog-ml/CircuitGenome/pull/468)).
- ♻️ Metric definitions and margin rules move to the shared sizer toolbox ([#410](https://github.com/analog-ml/CircuitGenome/pull/410)).
- ♻️ The SPICE netlist and ngspice helpers the benches use are now public ([#404](https://github.com/analog-ml/CircuitGenome/pull/404)).
- ♻️ Loop gain-sweep and phase-margin readers move to the shared sizer toolbox ([#403](https://github.com/analog-ml/CircuitGenome/pull/403)).

### Fixed

- 🐛 The AC bench reads phase margin from the true DC phase at very high gain ([#551](https://github.com/analog-ml/CircuitGenome/pull/551)).
- 🐛 A buffered op-amp's predicted gain counts its output follower's gain ([#551](https://github.com/analog-ml/CircuitGenome/pull/551)).
- 🐛 The sizer turns away a sizing whose open-loop model predicts an oscillation ([#551](https://github.com/analog-ml/CircuitGenome/pull/551)).
- 🐛 Settling the time-stepping network no longer stalls on a node with no capacitance ([#539](https://github.com/analog-ml/CircuitGenome/pull/539)).
- 🐛 LDO dropout is predicted from the whole loop, and measured when the output rises ([#486](https://github.com/analog-ml/CircuitGenome/pull/486)).
- 🐛 `size_ldo` reads the pass gate's light-load level from the I–V table ([#484](https://github.com/analog-ml/CircuitGenome/pull/484)).
- 🐛 `size_ldo` turns away an LDO whose resistor load cannot lift the gate at light load ([#479](https://github.com/analog-ml/CircuitGenome/pull/479)).
- 🐛 `size_ldo` turns away an LDO whose estimated node levels go past a supply rail ([#475](https://github.com/analog-ml/CircuitGenome/pull/475)).
- 🐛 `size_ldo` drops a bias-current raise that gains too little phase margin ([#466](https://github.com/analog-ml/CircuitGenome/pull/466)).
- 🐛 `size_comparator` picks the smallest current, not the largest, when both are fast ([#454](https://github.com/analog-ml/CircuitGenome/pull/454)).
- 🐛 **Breaking:** `synthesize` puts each topology in its own folder, so none is lost ([#436](https://github.com/analog-ml/CircuitGenome/pull/436)).

### Docs

- 📝 The Overview and landing pages describe all eight circuit types, not only op-amps ([#556](https://github.com/analog-ml/CircuitGenome/pull/556)).
- 📝 The README leads with 100,000+ circuits; the docs count them per circuit type ([#555](https://github.com/analog-ml/CircuitGenome/pull/555)).
- 📝 The README lists all eight supported circuit types, not only op-amps ([#543](https://github.com/analog-ml/CircuitGenome/pull/543)).
- 📝 The LDO docs list narrow devices and starved current sources as known gaps ([#487](https://github.com/analog-ml/CircuitGenome/pull/487)).
- 📝 The prediction-error page gains a VCO section; the VCO benchmark accepts 1 of 4 ([#447](https://github.com/analog-ml/CircuitGenome/pull/447)).
- 📝 The prediction-error page gains a comparator section; the benchmark accepts 8 of 16 ([#442](https://github.com/analog-ml/CircuitGenome/pull/442)).
- 📝 The prediction-error page gains an LDO section; the LDO benchmark accepts 2 of 54 ([#412](https://github.com/analog-ml/CircuitGenome/pull/412)).

## [0.4.0] – 2026-12-07

Simulator-in-the-loop sizing and SPICE-accurate predictions: `design
--retarget-rounds` and `--knob-search-budget` re-size a circuit that misses
its spec in ngspice, and `circuitgenome optimize` searches one circuit's knobs
with CMA-ES. Predicted gain, GBW, phase margin, power, swing, CMRR and PSRR
now match SPICE across the templates. The sizer package is reorganised
(`sizer/opamp`, `sizer/square_law`), which breaks some import paths.
Continuous integration now tests every pull request and publishes releases.

### Added

- ✨ `circuitgenome optimize` finds one circuit's best design by CMA-ES over its knobs ([#380](https://github.com/analog-ml/CircuitGenome/pull/380)).
- ✨ The knob search gives up at once on a hopeless forecast; budget 10 is recommended ([#378](https://github.com/analog-ml/CircuitGenome/pull/378)).
- ✨ `design --knob-search-budget` searches the sizer's knobs to fix a SPICE miss ([#377](https://github.com/analog-ml/CircuitGenome/pull/377)).
- 🧪 New benchmark dataset to choose the knob search's optimizer ([#370](https://github.com/analog-ml/CircuitGenome/pull/370)).
- ✨ `design --retarget-rounds` re-sizes a circuit that misses its spec in SPICE ([#366](https://github.com/analog-ml/CircuitGenome/pull/366)).
- ✨ `size_circuit` now takes an `intent`, to size a circuit at your own gm/Id choices ([#365](https://github.com/analog-ml/CircuitGenome/pull/365)).
- 🔧 Continuous integration: every pull request now runs the tests and a wheel check ([#330](https://github.com/analog-ml/CircuitGenome/pull/330)).
- ✨ The ngspice verification functions can now be imported from `circuitgenome.sizer` ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).

### Changed

- ⚡ The retarget loop skips the bench when re-sizing gives back the same circuit ([#381](https://github.com/analog-ml/CircuitGenome/pull/381)).
- ♻️ The knob search's knobs and ranges move from the benchmark script to the library ([#376](https://github.com/analog-ml/CircuitGenome/pull/376)).
- ♻️ The retarget loop and knob search replace "tier 1/2" in names, files and docs ([#375](https://github.com/analog-ml/CircuitGenome/pull/375)).
- ♻️ **Breaking:** op-amp code moves to `sizer/opamp`, apart from the general toolbox ([#374](https://github.com/analog-ml/CircuitGenome/pull/374)).
- ♻️ The CMRR/PSRR and CMFB solves now share one transistor stamp on `Network` ([#363](https://github.com/analog-ml/CircuitGenome/pull/363)).
- ♻️ **Breaking:** both sizers now pass their plans and metrics in one shared shape ([#362](https://github.com/analog-ml/CircuitGenome/pull/362)).
- ♻️ **Breaking:** `GmIdIntent` keeps its L and gm/Id choices in block intents only ([#361](https://github.com/analog-ml/CircuitGenome/pull/361)).
- ♻️ A sized transistor is now read through one `SizedDevice` record ([#359](https://github.com/analog-ml/CircuitGenome/pull/359)).
- ♻️ The gm/Id sizer walks a transistor stack to its rail with one shared function ([#358](https://github.com/analog-ml/CircuitGenome/pull/358)).
- ♻️ Every SPICE bench now takes one `Bench` record in place of eight arguments ([#357](https://github.com/analog-ml/CircuitGenome/pull/357)).
- ♻️ Metric names, units and spec fields now come from one table, `OPAMP_METRICS` ([#356](https://github.com/analog-ml/CircuitGenome/pull/356)).
- ♻️ Small circuit lookups the sizer repeated are now each written once ([#355](https://github.com/analog-ml/CircuitGenome/pull/355)).
- ♻️ The gm/Id sizer no longer decides a bias verdict by reading its own warning text ([#354](https://github.com/analog-ml/CircuitGenome/pull/354)).
- ♻️ The gm/Id sizer re-sizes a device at a new gm/Id through one function ([#353](https://github.com/analog-ml/CircuitGenome/pull/353)).
- ♻️ Both sizers now share one rule for matched devices and current mirrors ([#352](https://github.com/analog-ml/CircuitGenome/pull/352)).
- ♻️ **Breaking:** the gm/Id sizer reads the slot maps; its block view is removed ([#351](https://github.com/analog-ml/CircuitGenome/pull/351)).
- ♻️ **Breaking:** sizing steps read each compensation scheme's rules, not its name ([#350](https://github.com/analog-ml/CircuitGenome/pull/350)).
- ♻️ `StageChain` now holds only the gain stages and the loop around them ([#329](https://github.com/analog-ml/CircuitGenome/pull/329)).
- ♻️ `StageChain` has 16 fields instead of 20, and `build_stage_chain` is shorter ([#327](https://github.com/analog-ml/CircuitGenome/pull/327)).
- ♻️ `sizer/verify` now has one module per SPICE measurement, in `verify/benches/` ([#324](https://github.com/analog-ml/CircuitGenome/pull/324)).
- ♻️ **Breaking:** the sizing pipelines get new module paths (`sizer/square_law`) ([#323](https://github.com/analog-ml/CircuitGenome/pull/323)).
- ♻️ `sizer/physics` is reorganised into seven folders, in pipeline order ([#322](https://github.com/analog-ml/CircuitGenome/pull/322)).
- ♻️ `compute_requirements` no longer takes the unused `ids_map` argument ([#320](https://github.com/analog-ml/CircuitGenome/pull/320)).
- ♻️ The two sizers now share the last steps of the two-stage re-plan ([#321](https://github.com/analog-ml/CircuitGenome/pull/321)).
- ♻️ The sizer now answers structural questions in one place, `taxonomy.py` ([#319](https://github.com/analog-ml/CircuitGenome/pull/319)).
- ♻️ Each compensation scheme is now one row of rules in `compensation.py` ([#317](https://github.com/analog-ml/CircuitGenome/pull/317)).
- ♻️ `rnmc.py` is shorter with clearer names (`stabilize_rnmc`, `RnmcAmplifier`) ([#313](https://github.com/analog-ml/CircuitGenome/pull/313)).
- ♻️ `circuit_view.py` reads each slot's devices with one function instead of three ([#312](https://github.com/analog-ml/CircuitGenome/pull/312)).
- ♻️ `GmIdPolicy` lists its length multipliers first, then its gm/Id values ([#310](https://github.com/analog-ml/CircuitGenome/pull/310)).
- ♻️ The open-loop model is now one class, `OpenLoopResponse`, not five functions ([#306](https://github.com/analog-ml/CircuitGenome/pull/306)).
- ♻️ The open-loop model moves out of `equations.py` into `open_loop_response.py` ([#300](https://github.com/analog-ml/CircuitGenome/pull/300)).
- ♻️ The "Level-1" sizer is renamed the square-law sizer (`SquareLawModel`) ([#299](https://github.com/analog-ml/CircuitGenome/pull/299)).
- 🧪 Only 6 tests are marked `slow` now (was 69) ([#255](https://github.com/analog-ml/CircuitGenome/pull/255)).
- 🧪 `test_three_stage_pmos_cs_metrics_present` drops from 33 minutes to 2 seconds ([#253](https://github.com/analog-ml/CircuitGenome/pull/253)).
- ⚡ Circuit recognition is up to 1,000× faster on large netlists ([#254](https://github.com/analog-ml/CircuitGenome/pull/254)).
- 🔧 The tests now run on a fresh checkout with `uv run pytest tests/` ([#235](https://github.com/analog-ml/CircuitGenome/pull/235)).
- ♻️ `gmid/blocks.py` is folded into `gmid/analyze.py`; behaviour is unchanged ([#230](https://github.com/analog-ml/CircuitGenome/pull/230)).
- ♻️ `sizer/shared/` is split into `physics/` and `verify/`; public imports are kept ([#215](https://github.com/analog-ml/CircuitGenome/pull/215)).
- ♻️ **Breaking:** `SizingResult` is simpler; `capacitors` replaces `cc_pf`/`cc2_pf` ([#251](https://github.com/analog-ml/CircuitGenome/pull/251)).
- ♻️ The RNMC full model is now written as nodal equations solved with numpy ([#252](https://github.com/analog-ml/CircuitGenome/pull/252)).
- ♻️ A circuit's structure is now worked out once, by `analyze_circuit` ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- ♻️ Metrics are now computed from an explicit stage chain (`stage_chain.py`) ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- ♻️ Each device model now answers `realized_gm()` itself; results are unchanged ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).

### Removed

- 🔥 Unused examples, `gallery/` and `docs/papers/` are gone; `tools/` is now `scripts/` ([#367](https://github.com/analog-ml/CircuitGenome/pull/367)).
- 🔥 **Breaking:** unused sizer code is removed, such as `unstable_needs_crossing` ([#360](https://github.com/analog-ml/CircuitGenome/pull/360)).
- 🔥 The hand-written HTML code walkthroughs are removed ([#318](https://github.com/analog-ml/CircuitGenome/pull/318)).
- 🔥 `build_device_model()` is removed; nothing called it ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- 🔥 **Breaking:** `sizer.shared.spice_sim` removed; import from `circuitgenome.sizer` ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- 🔥 **Breaking:** `rnmc_stable`/`rnmc_inner_damping` removed; use `rnmc_pole_damping` ([#252](https://github.com/analog-ml/CircuitGenome/pull/252)).

### Fixed

- 🐛 The bias generator's reference mirror now stays saturated at high bias currents ([#382](https://github.com/analog-ml/CircuitGenome/pull/382)).
- 🐛 The sizer now rejects a bias reference mirror it plans too close to triode ([#379](https://github.com/analog-ml/CircuitGenome/pull/379)).
- 🐛 Fully-differential RNMC now models both halves together for phase margin and GBW ([#331](https://github.com/analog-ml/CircuitGenome/pull/331)).
- 🧪 Fourteen tests that skipped on every machine now run ([#330](https://github.com/analog-ml/CircuitGenome/pull/330)).
- 🐛 The open-loop model no longer reports some stable amplifiers as unstable ([#328](https://github.com/analog-ml/CircuitGenome/pull/328)).
- 🐛 Three-stage templates with an unsupported `compensation_scheme` are now refused ([#325](https://github.com/analog-ml/CircuitGenome/pull/325)).
- 🐛 The RNMC stability search no longer skips a design that already passes ([#326](https://github.com/analog-ml/CircuitGenome/pull/326)).
- 🐛 A single-ended CMRR target is now sized against the CMRR the sizer reports ([#297](https://github.com/analog-ml/CircuitGenome/pull/297)).
- 🐛 The SPICE slew-rate bench now reads fast edges and rejects oscillating outputs ([#295](https://github.com/analog-ml/CircuitGenome/pull/295)).
- 🐛 Three-stage op-amps above 150 dB of gain are no longer flagged as unmeasurable ([#292](https://github.com/analog-ml/CircuitGenome/pull/292)).
- 🐛 Single-ended CMRR and PSRR+ predictions now come from a whole-circuit DC solve ([#294](https://github.com/analog-ml/CircuitGenome/pull/294)).
- 🐛 Predicted quiescent power now matches SPICE ([#291](https://github.com/analog-ml/CircuitGenome/pull/291)).
- 🐛 Resistor-loaded single-ended op-amps keep their predictions in weak inversion ([#289](https://github.com/analog-ml/CircuitGenome/pull/289)).
- 🐛 Resistor-loaded one-stage op-amps are now biased with their output at mid-supply ([#288](https://github.com/analog-ml/CircuitGenome/pull/288)).
- 🐛 Buffered fully-differential op-amps now get an accurate output-swing prediction ([#283](https://github.com/analog-ml/CircuitGenome/pull/283)).
- 🐛 GBW and phase margin no longer depend on how far the frequency sweep reaches ([#282](https://github.com/analog-ml/CircuitGenome/pull/282)).
- 🐛 Multi-stage GBW and phase-margin predictions now match SPICE ([#279](https://github.com/analog-ml/CircuitGenome/pull/279)).
- 🐛 Fully-differential op-amps with a DDA CMFB now get an accurate swing prediction ([#276](https://github.com/analog-ml/CircuitGenome/pull/276)).
- 🐛 Cascode loads no longer over-predict gain by 8–20 dB ([#277](https://github.com/analog-ml/CircuitGenome/pull/277)).
- 🐛 SPICE power for single-ended op-amps is now measured in unity feedback ([#275](https://github.com/analog-ml/CircuitGenome/pull/275)).
- 🐛 Unbuffered RNMC op-amps no longer sit on the edge of oscillation unnoticed ([#270](https://github.com/analog-ml/CircuitGenome/pull/270)).
- 🐛 The fully-differential settling check no longer misses a fast oscillation ([#267](https://github.com/analog-ml/CircuitGenome/pull/267)).
- 🐛 Buffered RNMC op-amps with a PMOS second stage no longer oscillate ([#268](https://github.com/analog-ml/CircuitGenome/pull/268)).
- 🐛 The RNMC phase-margin model no longer reports 0° for a slow but stable loop ([#265](https://github.com/analog-ml/CircuitGenome/pull/265)).
- 🐛 Fully-differential CMRR/PSRR are now measured from PDK device mismatch ([#261](https://github.com/analog-ml/CircuitGenome/pull/261)).
- 🐛 A cascode tail under a source-degenerated input pair is now checked for headroom ([#263](https://github.com/analog-ml/CircuitGenome/pull/263)).
- 🐛 Current mirrors wider than 100 µm are now built from parallel copies ([#259](https://github.com/analog-ml/CircuitGenome/pull/259)).
- 🐛 Buffered RNMC op-amps no longer oscillate from an oversized nulling resistor ([#264](https://github.com/analog-ml/CircuitGenome/pull/264)).
- 🐛 SPICE results no longer depend on machine load ([#257](https://github.com/analog-ml/CircuitGenome/pull/257)).
- 🐛 Predicted slew rate now uses the slowest stage, not just the input stage ([#258](https://github.com/analog-ml/CircuitGenome/pull/258)).
- 🐛 RNMC three-stage op-amps are now sized to be stable ([#249](https://github.com/analog-ml/CircuitGenome/pull/249)).
- 🐛 Nested-Miller (NMC) three-stage op-amps no longer ring ([#247](https://github.com/analog-ml/CircuitGenome/pull/247)).
- 🐛 Buffered op-amps now get an accurate output-swing prediction ([#246](https://github.com/analog-ml/CircuitGenome/pull/246)).
- 🐛 `design` no longer crashes when one candidate raises an unexpected exception ([#244](https://github.com/analog-ml/CircuitGenome/pull/244)).
- 🐛 Fully-differential templates no longer generate circuits that can never bias ([#239](https://github.com/analog-ml/CircuitGenome/pull/239)).
- 🐛 Fully-differential op-amps no longer oscillate in common mode ([#239](https://github.com/analog-ml/CircuitGenome/pull/239)).
- 🐛 Fully-differential designs now have output swing and slew rate measured ([#239](https://github.com/analog-ml/CircuitGenome/pull/239)).
- 🐛 Wide-swing telescopic loads are now recognised as current mirrors ([#248](https://github.com/analog-ml/CircuitGenome/pull/248)).
- 🐛 Folded-cascode op-amps no longer under-report gain by 21–32 dB ([#245](https://github.com/analog-ml/CircuitGenome/pull/245)).
- 🐛 Single-stage cascode-load op-amps are now measured at their real output ([#229](https://github.com/analog-ml/CircuitGenome/pull/229)).
- 🐛 The SPICE bias check no longer rejects healthy op-amps with a follower output ([#243](https://github.com/analog-ml/CircuitGenome/pull/243)).
- 🐛 RNMC three-stage op-amps are now wired correctly ([#238](https://github.com/analog-ml/CircuitGenome/pull/238)).
- 🐛 An unstable fully-differential op-amp now reports its measured metrics ([#238](https://github.com/analog-ml/CircuitGenome/pull/238)).
- 🐛 ngspice verification now connects the load capacitor (`cl`) to the output ([#237](https://github.com/analog-ml/CircuitGenome/pull/237)).
- 🐛 Two-stage fully-differential mirror loads now land in the `load` slot ([#234](https://github.com/analog-ml/CircuitGenome/pull/234)).
- 🔧 The package no longer ships the stray `sizer/shared/eval_engines/` folder ([#233](https://github.com/analog-ml/CircuitGenome/pull/233)).
- 🐛 Single-stage op-amps now report GBW, phase margin, slew rate and PSRR ([#223](https://github.com/analog-ml/CircuitGenome/pull/223)).
- 🐛 Source-degenerated input pairs no longer under-report gain by 3.5 dB ([#227](https://github.com/analog-ml/CircuitGenome/pull/227)).
- 🐛 CMRR is now reported for source-degenerated input pairs ([#225](https://github.com/analog-ml/CircuitGenome/pull/225)).

### Docs

- 📝 New page, *Spec sweep*: which templates meet eleven benchmark specs ([#368](https://github.com/analog-ml/CircuitGenome/pull/368)).
- 📝 The prediction-error page is regenerated after #331 and #326 ([#333](https://github.com/analog-ml/CircuitGenome/pull/333)).
- 📝 New page, *Sizing Flow in Pseudocode*: what the sizer does, step by step ([#332](https://github.com/analog-ml/CircuitGenome/pull/332)).
- 📝 New page, *Package Layout*: where each part of the `sizer` package lives ([#322](https://github.com/analog-ml/CircuitGenome/pull/322)).
- 📝 New theory page, *The RNMC Stability Search*: `stabilize_rnmc` step by step ([#313](https://github.com/analog-ml/CircuitGenome/pull/313)).
- 📝 The `gmid_lut.py` and `device_model.py` module docstrings match the code again ([#311](https://github.com/analog-ml/CircuitGenome/pull/311)).
- 📝 The `psrr_db_approx` docstring now shows where its formula comes from ([#309](https://github.com/analog-ml/CircuitGenome/pull/309)).
- 📝 New theory page, *The Open-Loop Model*: how GBW and phase margin are computed ([#307](https://github.com/analog-ml/CircuitGenome/pull/307)).
- 📝 New *Predicted vs. measured metrics* page: sizer predictions against ngspice ([#256](https://github.com/analog-ml/CircuitGenome/pull/256)).
- 📝 `SizingResult.margins` is now documented correctly ([#251](https://github.com/analog-ml/CircuitGenome/pull/251)).
- 📝 Six walkthrough pages for `sizer/verify/`, the ngspice bench ([#218](https://github.com/analog-ml/CircuitGenome/pull/218)).
- 📝 New theory page, *RNMC Stability: Phase Margin and Damping* ([#252](https://github.com/analog-ml/CircuitGenome/pull/252)).

## [0.3.0] – 2026-08-24

A second real PDK and the fully-differential campaign: SKY130 1.8 V for the
gm/Id sizer with a per-tech intent registry, the FD correctness work that took
fully-differential circuits from a mis-sensed CMFB to SPICE-verified open-loop
gain, CMRR and PSRR, and a recognizer that now reads *sized* netlists.

### Added

- ✨ The recognizer now reads *sized* SPICE netlists ([#169](https://github.com/analog-ml/CircuitGenome/pull/169)).
- ✨ SKY130 1.8 V PDK support for the gm/Id sizer ([#159](https://github.com/analog-ml/CircuitGenome/pull/159)).
- ✨ Per-tech gm/Id design intent, with a working sky130 spec ([#187](https://github.com/analog-ml/CircuitGenome/pull/187)).
- ✨ Optional body-effect coefficients (`gamma`/`phi`) in the tech configs ([#106](https://github.com/analog-ml/CircuitGenome/issues/106)).

### Changed

- ♻️ `vcm` and `rail_v` are now defined once, on `SizingSpec` ([#207](https://github.com/analog-ml/CircuitGenome/pull/207)).
- ♻️ Grid snapping is now defined once, as `GridSpec.snap` ([#206](https://github.com/analog-ml/CircuitGenome/pull/206)).
- ♻️ gm/Id techs no longer need square-law parameters in their config ([#195](https://github.com/analog-ml/CircuitGenome/pull/195)).
- ♻️ The `second_stage` compatibility filter is renamed `stage_interface` ([#178](https://github.com/analog-ml/CircuitGenome/pull/178)).

### Fixed

- 🐛 The sizer now warns when it places a transistor the recognizer could not slot ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- 🐛 The analytical sizer now counts the cascode boost in output resistance ([#214](https://github.com/analog-ml/CircuitGenome/pull/214)).
- 🐛 Three-stage designs with gain too high to measure in SPICE are now flagged ([#194](https://github.com/analog-ml/CircuitGenome/pull/194)).
- 🐛 The gm/Id `output_stage` block now means only the source-follower buffer ([#172](https://github.com/analog-ml/CircuitGenome/pull/172)).
- 🐛 Fully-differential circuits without a CMFB drop the unconnected `vcm_ref` pin ([#180](https://github.com/analog-ml/CircuitGenome/pull/180)).
- 🐛 The unused `cascoded_differential_pair_pmos` pattern is removed ([#192](https://github.com/analog-ml/CircuitGenome/pull/192)).
- 🐛 `telescopic_cascode_load_nmos` is tagged `bias_infeasible`; it can never bias ([#189](https://github.com/analog-ml/CircuitGenome/issues/189)).
- 🐛 The SPICE slew-rate measurement now reads the edge, not the settling tail ([#186](https://github.com/analog-ml/CircuitGenome/pull/186)).
- 🧪 `test_analytic_gain_gate_skips_spice` is repaired to test the gain gate again ([#186](https://github.com/analog-ml/CircuitGenome/pull/186)).
- 🐛 Fully-differential load resistors now land in the `load` slot and get sized ([#163](https://github.com/analog-ml/CircuitGenome/pull/163)).
- 🐛 The fully-differential CMFB now senses the real outputs ([#167](https://github.com/analog-ml/CircuitGenome/pull/167)).
- 🐛 The stage-interface check now handles CMFB-set fully-differential interfaces ([#164](https://github.com/analog-ml/CircuitGenome/pull/164)).
- 🐛 The DC bias check now works on fully-differential circuits ([#166](https://github.com/analog-ml/CircuitGenome/pull/166)).
- 🐛 Fully-differential SPICE benches now use the standard open-input setup ([#170](https://github.com/analog-ml/CircuitGenome/pull/170)).
- 🐛 The five `ptm45` example specs are re-tuned so every margin is met ([#74](https://github.com/analog-ml/CircuitGenome/issues/74)).

### Docs

- 📝 SKY130 designer survey: how many topologies per template meet a 1.8 V spec ([#205](https://github.com/analog-ml/CircuitGenome/pull/205)).
- 📝 The `equations.py` walkthrough is restructured around the square law ([#204](https://github.com/analog-ml/CircuitGenome/pull/204)).
- 📝 34 hand-written HTML code walkthroughs of the sizer and recognizer internals ([#173](https://github.com/analog-ml/CircuitGenome/pull/173)).
- 📝 The HTML code walkthroughs are updated to match recent code changes ([#198](https://github.com/analog-ml/CircuitGenome/pull/198)).
- 📝 Documented why the follower slots are left out of `_FD_PAIRS` ([#177](https://github.com/analog-ml/CircuitGenome/pull/177)).
- 📝 The `blocks.py` walkthrough now derives the cascode input-resistance formula ([#176](https://github.com/analog-ml/CircuitGenome/pull/176)).
- 📝 The `intent.py` walkthrough is updated for the follower `output_stage` ([#174](https://github.com/analog-ml/CircuitGenome/pull/174)).
- 📝 This changelog now follows Keep a Changelog and SemVer, one line per PR ([#156](https://github.com/analog-ml/CircuitGenome/pull/156)).
- 📝 Clarify the overview template table and buffered op-amps ([#154](https://github.com/analog-ml/CircuitGenome/pull/154)).

### Internal / Build

- 🔧 Ignore `.claude/` and the `bsim4v5.out` ngspice scratch output in git ([#200](https://github.com/analog-ml/CircuitGenome/pull/200)).
- 🧪 New test locks in the measured fully-differential CMRR/PSRR ([#197](https://github.com/analog-ml/CircuitGenome/pull/197)).
- 🧪 New test checks that bias resistors appear only on cascode and tunable rails ([#188](https://github.com/analog-ml/CircuitGenome/pull/188)).
- 🧪 SPICE slew-rate and swing tests now also run on ptm45 and gf180mcu ([#185](https://github.com/analog-ml/CircuitGenome/pull/185)).
- 🧪 New tests lock in fully-differential open-loop AC metrics ([#182](https://github.com/analog-ml/CircuitGenome/pull/182)).
- 🧪 The three-stage fully-differential AC test now passes with a ~66 dB assertion ([#183](https://github.com/analog-ml/CircuitGenome/pull/183)).
- 🧪 Test coverage of the stage-interface reject path is restored ([#124](https://github.com/analog-ml/CircuitGenome/issues/124)).
- 🔧 A test now pins that the untapped-load-branch filter is redundant but kept ([#193](https://github.com/analog-ml/CircuitGenome/pull/193)).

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
- ✨ Re-add stacked-diode cascode tails behind the `bias_infeasible` tag, for DSE ([#136](https://github.com/analog-ml/CircuitGenome/pull/136)).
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

[Unreleased]: https://github.com/analog-ml/CircuitGenome/compare/v0.6.0...HEAD
[0.6.0]: https://github.com/analog-ml/CircuitGenome/releases/tag/v0.6.0
[0.5.0]: https://github.com/analog-ml/CircuitGenome/releases/tag/v0.5.0
[0.4.0]: https://github.com/analog-ml/CircuitGenome/releases/tag/v0.4.0
[0.3.0]: https://github.com/analog-ml/CircuitGenome/releases/tag/v0.3.0
[0.2.0]: https://github.com/analog-ml/CircuitGenome/releases/tag/v0.2.0
[0.1.0]: https://github.com/analog-ml/CircuitGenome/releases/tag/v0.1.0
