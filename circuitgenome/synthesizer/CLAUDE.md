# circuitgenome/synthesizer — Topology Synthesizer

This package is the **Topology Synthesizer** (Phase 1 of CircuitGenome, the
only currently-implemented module). It enumerates op-amp circuits by combining
**module variants** (concrete circuit implementations of a functional
category) according to **topology templates** (wiring blueprints), and emits
SPICE netlists.

## File map

### Core pipeline & data model

- `models.py` — plain dataclasses, no logic: `Device`, `PortDef`,
  `ModuleVariant`, `Slot`, `Connection`, `TopologyTemplate`,
  `SynthesizedCircuit`. **None are frozen** — `dataclasses.replace()` is the
  standard way to derive a modified copy (used by the pruning passes).
- `loader.py` — YAML → dataclasses. `Device.terminals` is built from *all*
  YAML device-entry keys except `ref`/`type` (so `d/g/s/b` for MOSFETs,
  `t1/t2` for resistors, `p/m` for capacitors — whatever the YAML uses).
- `config/opamp_modules.yaml` — module variant definitions, grouped by
  category (input_pair, load, tail_current, cmfb, compensation,
  amplification_stage — the voltage-gain stages common_source_nmos/
  common_source_pmos/cascode_common_source_nmos/cascode_common_source_pmos/
  noninverting_stage_nmos/noninverting_stage_pmos/
  differential_ota_second_stage — and output_stage — the
  source followers common_drain_pmos/common_drain_nmos). The bias_generation
  category has **no** variants here — the bias generator is constructed per
  combination (see below). Note: the `second_stage`/`third_stage`/
  `second_stage_p`/`_n`/`third_stage_p`/`_n` topology *slot* names carry
  category `amplification_stage`; the new `output_stage`/`output_stage_p`/`_n`
  slots (in the `*_buffered_*` topologies) carry category `output_stage`.
- `config/bias_legs.yaml` — the typed bias-leg library (multi-reference
  core + one leg template per rail kind) consumed by `bias_construction.py`;
  loaded by `load_bias_legs` into a `BiasLegLibrary`.
- `config/opamp_topologies.yaml` — topology templates: slots (which
  categories are needed, and under what local slot name) + `{slot, port,
  net}` connection rules.
- `config/ldo_modules.yaml` / `config/ldo_topologies.yaml` — the LDO circuit
  type (issue #388): only the categories an LDO adds (`pass_device`,
  `feedback_network`), merged over `opamp_modules.yaml`, and the
  `ldo_one_stage_ea` template, which embeds `one_stage_opamp` (its `embeds`
  entry: the loader puts that op-amp's slots and wiring first, on the nets the
  entry names, and keeps the op-amp template in `TopologyTemplate.embeds`) so
  error-amp device names match the op-amp's.
  `fb` drives `in1`, the non-inverting input (the PMOS pass device inverts).
  `ldo_one_stage_ea_buffered` (issue #397) adds an `output_stage` follower
  between the error amplifier's output (`net_ampout`) and the pass gate, its
  bias on rail 6; `compatibility/pass_gate.py`
  (`is_pass_gate_buffer_compatible`) keeps only a follower of the pass
  device's type, since the other could never turn the pass device off.
  `ldo_two_stage_ea` (issue #398) embeds `two_stage_opamp_single_ended`
  instead; its second stage inverts once more, so there `fb` drives `in2`.
  Neither two-stage LDO template takes the cascoded gain stage yet
  (`compatibility/error_amplifier.py`, issue #548), so each stays at 162.
  `ldo_one_stage_ea_capless` (issue #396) is `ldo_one_stage_ea` with a
  `compensation` slot from the pass gate to `vout`.
  `loader.CIRCUIT_TYPE_FILES` maps each circuit type to its files;
  `load_circuit_type` / `synthesize(circuit_type=...)` load them.
- `config/comparator_modules.yaml` / `config/comparator_topologies.yaml` — the
  comparator circuit type (issue #414): StrongARM latches. Reuses the op-amp's
  `input_pair` and adds `clocked_tail`, `latch`, `reset`, `output_buffer`
  (polarity-tagged except the buffer). Templates `strongarm_comparator` and
  `strongarm_comparator_buffered` (no-buffer is a template, since an empty
  variant cannot join nets); no `bias_generation`, no `ibias`, and no `load`
  or `tail_current` slot, so the load/tail filters and the alias pass skip
  them. NMOS input evaluates while `clk` is high, PMOS input while it is low.
  The double-tail comparator (issue #428) adds the `latch_stage` category (a
  latch with its own tail switch on `clkb` and two input devices gated by the
  pair's drains) and the templates `double_tail_comparator` /
  `double_tail_comparator_buffered`, with the extra port `clkb`. Their `reset`
  slot wires only `out1`/`out2` (the pair's drains), so
  `compatibility/wiring.py` (`is_fully_wired`) drops the four-switch reset
  variants: a variant with a port its devices use and the template leaves
  unwired is never built (supplies, `optional` and `alias_of` ports excepted).
- `config/vco_modules.yaml` / `config/vco_topologies.yaml` — the VCO circuit
  type (issue #419): current-starved rings. Categories `delay_cell` (starved
  on both rails, or the NMOS side only), `vctrl_bias` (vctrl → `vbp` mirror)
  and `output_inverter` (one inverter; the comparator's buffer is a pair).
  Templates `ring_vco_3` / `ring_vco_5`, ports `[vctrl, out, vdd!, gnd!]`.
  `compatibility/ring.py`: `is_ring_uniform` (every stage the same variant)
  and `prune_vctrl_bias` (empty bias for an NMOS-only ring, whose `vbp`
  nothing reads).  Differential rings (issue #432): categories
  `differential_delay_cell` (`symmetric_load_cell`), `replica_bias` and
  `differential_output_buffer`; templates `ring_vco_diff_3` /
  `ring_vco_diff_4`, each stage on `net_p<k>`/`net_n<k>`, the last stage's
  outputs crossed (a stage does not invert).
- `config/filter_modules.yaml` / `config/filter_topologies.yaml` — the active
  filter circuit type (issue #491): one op-amp with a resistor-capacitor
  network. Categories `sallen_key_network` and `mfb_network` (one per shape,
  since each shape wires the op-amp's inputs its own way), both with ports
  `in`, `amp_in`, `out`, `gnd`. Templates `sallen_key_lowpass_one_stage` /
  `_two_stage` (the op-amp a unity-gain follower; ports `[ibias, in, out,
  vdd!, gnd!]`) and `mfb_lowpass_one_stage` / `_two_stage` (the op-amp
  inverting, its other input on the extra port `vcm`), each embedding
  `one_stage_opamp` or `two_stage_opamp_single_ended` through `embeds`. The
  inverting input is `in2` in a one-stage op-amp and `in1` in a two-stage one
  (the second stage inverts once more), so the `nets` entries differ.
  `sallen_key_lowpass_two_stage_buffered` / `mfb_lowpass_two_stage_buffered`
  (issue #545) embed `two_stage_opamp_buffered_single_ended` with the
  two-stage `nets` entries (the output follower does not invert). Each
  low-pass template has a high-pass twin (issue #546, `…_highpass_…`):
  categories `sallen_key_highpass_network` and `mfb_highpass_network`, the
  networks with resistors and capacitors swapped. A capacitor on `in`
  blocks DC, so the Sallen-Key high-pass also has the `vcm` port and wires
  the network's `gnd` port to it (its `r2` sets the op-amp input's level).
  A template builds one filter per op-amp of the template it embeds, the
  cascoded second stage of issue #544 included: 54 / 324 / 648 per shape
  and response, 4,104 filters in all.
- `config/bandgap_modules.yaml` / `config/bandgap_topologies.yaml` — the
  bandgap reference circuit type (issue #498): an op-amp steering three
  matched PMOS current sources over a PNP core. Categories `current_sources`
  (ports `gate`, `out1..out3`) and `pnp_core` (ports `unit`, `group`, `vref`;
  devices of type `pnp`, terminals `c/b/e`, plus `r1`/`r2`). Template
  `bandgap_one_stage_ea` embeds `one_stage_opamp`, ports `[ibias, vref, vdd!,
  gnd!]`; `net_group` (the node with the resistor) drives `in1`, the
  non-inverting input. `compatibility/source_gate.py`
  (`is_source_gate_reachable`) keeps only an op-amp whose output reaches the
  sources' gate, one `|Vgs|` below `vdd`: an NMOS pair, or a PMOS pair into a
  folded cascode (a load device of the other type with its source on
  `in1`/`in2`), so 30 of the 54 one-stage op-amps build.
- `config/charge_pump_modules.yaml` / `config/charge_pump_topologies.yaml` —
  the charge pump circuit type (issue #504): a PMOS current source from `vdd`
  and an NMOS sink to `gnd`, each with a switch, on one output. Categories
  `switch` (one device, drain on the port `out`, the side toward the pump's
  output) and `switched_current_source` (a mirror or cascode mirror whose
  output device has its source on the port `src`; the reference device stays
  on the rail, on an always-on copy of the switch, `mrep`). Templates
  `charge_pump_drain_switched` (slots `up_source`/`down_sink` of category
  `tail_current`, the op-amp's mirrors unchanged; switch between source and
  output) and `charge_pump_source_switched` (the new category; switch between
  rail and `src`), ports `[ibias, upb, dn, out, vdd!, gnd!]` (`upb` active
  low). Bias rails 1/2 feed the up source (reference, cascode level), 3/4 the
  down sink. `compatibility/pump_branch.py` (`is_pump_branch_valid`): each
  `up_*` slot's device with its drain on `out` must be a PMOS, each
  `down_*` slot's an NMOS, which also drops the resistor tails; 8 circuits.
- `config/sample_hold_modules.yaml` / `config/sample_hold_topologies.yaml` —
  the sample-and-hold circuit type (issue #509): a sampling switch, a hold
  capacitor and an op-amp as a unity-gain follower. Categories
  `sampling_switch` (NMOS on `clk`, PMOS on `clkb`, transmission gate on
  both; the phase a variant does not read is declared `optional`) and
  `hold_capacitor` (`c1` from the port `top` to ground). Template
  `sample_hold_one_stage_buffer` embeds `one_stage_opamp` with `in1` on the
  held node `net_hold` and `in2`, the inverting input, on `out`; ports
  `[ibias, clk, clkb, in, out, vdd!, gnd!]` (`clk` high while tracking).
  `sample_hold_two_stage_buffer` (issue #547) embeds
  `two_stage_opamp_single_ended` with the inputs the other way round (`in2`
  on `net_hold`, `in1` on `out`: the second stage inverts once more). No
  rule of its own: 3 switches × 54 one-stage op-amps = 162 circuits, and
  3 × 324 two-stage ones = 972; 1,134 in all.
- `synthesizer.py` — `enumerate_circuits`/`synthesize`, the orchestration
  pipeline. **Primary integration point for any new per-combination
  filter/transform.**
- `netlist.py` — `to_flat_spice` / `to_hierarchical_spice` serializers.
- `__init__.py` — public API surface (`__all__`); the `compatibility`
  subpackage and `bias_construction` are intentionally **not** exported (see
  pattern below).

### Pipeline filters & pruning (internal, not in `__all__`)

- `compatibility/` — subpackage of one-rule-per-module cross-slot filters,
  re-exported from `compatibility/__init__.py` (the single import surface;
  `from .compatibility import is_cmfb_compatible, ...`). Submodules:
  - `compatibility/polarity.py` — polarity compatibility filter
    (`is_combination_valid`).
  - `compatibility/stage_interface.py` — stage-interface level compatibility
    filter (`is_stage_interface_compatible`).
  - `compatibility/compensation.py` — compensation inversion-parity filter
    (`is_compensation_compatible`, helper `stage_inversions`).
  - `compatibility/symmetry.py` — FD half-circuit symmetry filter
    (`is_half_symmetric`).
  - `compatibility/output.py` — output-cardinality compatibility filter
    (`is_output_type_compatible`).
  - `compatibility/load_branch.py` — untapped-load-branch compatibility filter
    (`is_load_branch_compatible`, helper `untapped_branch_is_dc_defined`).
  - `compatibility/cmfb.py` — cmfb-slot compatibility filter and pruning
    (`is_cmfb_compatible`, `prune_cmfb`), plus the FD output-CM-control
    predicate `has_cm_control` (bias-infeasible gate, issue #208).
  - `compatibility/tail_current.py` — tail_current-slot compatibility filter
    and pruning (`is_tail_current_compatible`, `prune_tail_current`).
  - `compatibility/error_amplifier.py` — error-amplifier stage rule
    (`is_error_amplifier_stage_supported`, helper `is_cascoded`): a template
    with a pass device (an LDO) does not take a cascoded gain stage until the
    LDO sizer is checked against it (issue #548).
- `bias_construction.py` — demand-driven bias construction
  (`required_rail_kinds`, `construct_bias_generation`; helper
  `rail_flavor_from_diode`). Not a filter: it *builds* the bias_generation
  slot's variant from the other slots' demands.
- `net_aliasing.py` — net-merge pass for `load` ports declared `alias_of`
  another `load` port (`compute_alias_net_rename`, `apply_net_rename`).

These ten modules all follow the same shape (see "Pattern for small internal
pure-function modules" below) and are invoked, in this order, from
`enumerate_circuits` (see "pipeline order" below).

## Module categories & canonical ports

Every variant in a category exposes the same **canonical port signature** —
the topology wires ports to global nets by name only; internal device
structure is invisible to the template. The full per-category port table and
variant list live in `docs/overview.rst` ("Module categories" / "Modular
interface contract") — check there (or the YAML) rather than assuming this
list is current.

## Net-naming & wiring conventions (synthesizer.py)

- `TopologyTemplate.connections` maps `(slot, port) -> global net`.
- `_resolve_devices`: device refs get **suffixed** `{ref}_{slot_name}` (e.g.
  `m1_input_pair`) so the leading character of the global ref still matches
  SPICE's type-inference convention (`m`/`mn`/`mp`→MOSFET, `r`→resistor,
  `c`→capacitor, ...); any device terminal whose local net is *not* a
  connected port gets **prefixed** `{slot_name}_{local_net}` (internal node)
  -- refs and internal-node net names follow different (opposite) ordering.
- A port declared `role: optional` that the topology does **not** wire gets
  `{slot_name}_{port}_nc` (explicit not-connected placeholder) for any device
  terminal that references it.
- `vdd`/`gnd` ports auto-connect to `vdd!`/`gnd!` unless the topology
  overrides them.
- **Bias rails**: the topology YAML statically wires `bias_gen`'s 8
  output rails (`out1..out8`) to one role each (the constructed variant
  only declares ports for consumed rails, so unconsumed connections are
  simply unused): `net_bias1..4`
  connect `out1-4` to `load.bias1/bias2/bias3/bias_cmfb` (same index);
  `net_bias5`/`net_bias6` connect `out5`/`out6` to `second_stage*.bias`/
  `third_stage*.bias` (shared by `_p`/`_n` instances in fully-differential
  topologies); `net_bias7` connects `out7` to `tail_current.bias`;
  `net_bias8` connects `out8` to `tail_current.bias_casc` (the cascode
  tails' wide-swing cascode-gate level, issue #111); `net_bias9` connects
  `out9` to a buffered three-stage template's `output_stage*.bias`;
  `net_bias10`/`net_bias11` connect `out10`/`out11` to
  `second_stage*.bias_casc`/`bias_casc_load` and `net_bias12`/`net_bias13`
  connect `out12`/`out13` to `third_stage*.bias_casc`/`bias_casc_load`, the
  cascode gates of a cascoded common-source stage (issue #544; only that
  variant has the ports, so the rails get a leg only for it). All of
  these connections are static (no per-combination rewiring).
  `resistor_tail_vdd/gnd` declare `bias` as `optional` and are never wired.
  In `fully_differential` topologies, `net_bias4` also feeds the `cmfb`
  slot's `bias` port; `load.bias_cmfb` itself is repointed to
  `net_cmfb_out` (the `cmfb` slot's `out`), not `net_bias4` directly.
  `cmfb.vref` is wired to `vcm_ref`, a new external port present only on
  `fully_differential` topologies. However, `cmfb` is only a real consumer
  of rail 4 when `load.output_cardinality == "differential"` (see "CMFB
  compatibility filter" below) -- otherwise `cmfb` is pruned to an empty
  placeholder, rail 4 is not needed, and `vcm_ref` is dropped from that
  combination's `external_ports` (issue #18, `_external_ports_for`) so the
  `.subckt` interface has no unconnected pin.
- **`load` in/out nets**: `load.in1`/`in2` (folding nodes fed by
  `input_pair.out1`/`out2`) and `load.out`/`out1`/`out2` (the load's output
  node(s)) are wired to *separate* nets by every topology -- `net_loadout1`/
  `net_loadout2` (FD topologies, sensed by `cmfb`/`second_stage*`/`comp*`) or
  the stage-output net (SE/1-stage topologies, via `load.out`/`out2`); SE
  topologies additionally introduce `net_fold2` for `load.in2`/
  `input_pair.out2`. A net-merge pass (`net_aliasing.py`, run at the end of
  `enumerate_circuits`) then collapses any `load` port declared `alias_of`
  another `load` port (`out1`/`out2` on the 6 resistor/active/current-source
  loads, aliased to `in1`/`in2`) back onto its target's net -- restoring the
  single shared in/out node those variants' devices assume, while leaving the
  8 cascode loads' distinct in/out nets intact.

## Polarity compatibility filter (`compatibility/polarity.py`)

Each `input_pair`/`load`/`tail_current` variant declares
`polarity: pmos_input | nmos_input | None`. `input_pair` is the reference:
`is_combination_valid` rejects a combination if any other tagged variant's
polarity doesn't match `input_pair`'s (untagged variants, e.g.
`inverter_based_input` and all `bias_generation` variants, impose no
constraint). To support a new/edited variant, just add the right `polarity:`
tag in YAML — no code changes needed.

## Stage-interface compatibility filter (`compatibility/stage_interface.py`)

A `second_stage` variant is structurally unbiasable against the first stage
when the gate level its *signal device* (the transistor whose gate is the
`in` port) requires falls outside the input pair's reachable output window
(issue #109; follower classification: issue #110): an NMOS pair's window is
confined high (its floor is the tail node), a PMOS pair's low — when the
required level and the window are disjoint, no sizing can bias the
interface (mirror-type loads pin the pair in triode, range-limited loads
rail). The required level follows from the signal device's *source
terminal*: common-source stages (source on a supply) put the gate one
`Vgs` from that supply and suit the **opposite**-polarity pair; followers
(source on the output node) put the gate one `Vgs` beyond the output,
toward the device's back rail, and suit the **same**-polarity pair
(`required_pair_type`). `is_stage_interface_compatible` detects all of this
structurally (no YAML tags) and only constrains `second_stage`-category
slots whose `in` net is one of the load's output nets
(`load.out`/`out1`/`out2`) — the 3-stage topologies' `third_stage` slot
senses the second stage's wide-swing output instead and is deliberately
unconstrained. Untagged input pairs (`inverter_based_input`) impose no
constraint. New `second_stage` variants are classified automatically by
whichever device gates `in` and where its source sits.

## Compensation parity filter (`compatibility/compensation.py`)

Every `compensation` variant couples `in` to `out` through a capacitor
(Miller family). That coupling is negative feedback (pole splitting) only
around an *inverting* stage chain; around a non-inverting chain **with
gain** it is positive feedback — a right-half-plane AC response whose
gain/GBW/PM cannot be measured (issue #114:
`differential_ota_second_stage`, two cascaded common-source stages, PM
measured 270–281°). Chain parity = the number of common-source inversions
along the `in -> out` device path (`stage_inversions`: gate→drain hop
inverts, a follower's gate→source hop doesn't; a diode-connected device is
skipped at a fork, so the walk follows a current mirror's *output* device —
issue #139; a net that gates nothing but is a device's source is a cascode's,
and the walk steps through to that device's drain without counting, so
`cascode_common_source_*` counts 1 — issue #544); `is_compensation_compatible`
rejects a combination when a compensation slot's wrapped chain has a
**positive even** inversion count. Followers alone (zero inversions, zero
gain — the Miller cap bootstraps to ~0, benign) are deliberately allowed: a
strict odd-parity rule would ban the issue #110 followers from every
2-stage topology. The chain composes across slots via the topology's
`in`/`out` nets, so in NMC 3-stage topologies `comp1` (wrapping the
second+third stage cascade) rejects CS+CS composites — standard NMC
requires a non-inverting second stage and an inverting output stage. That
non-inverting second stage is supplied by the `noninverting_stage_{nmos,pmos}`
variants (CS input + current-mirror active load, `stage_inversions` = 2,
issue #139): they make comp1's wrapped cascade odd (2 gm2 + 1 gm3), so the
NMC templates enumerate again (they were empty when the only non-inverting
option, the OTA, was parked). Structural (no YAML tags); anything
unclassifiable (a comp variant that doesn't couple `in`/`out`, a chain the
walk can't follow) imposes no constraint.

## Output-cardinality compatibility filter (`compatibility/output.py`)

Each `load` variant declares `output_cardinality: "single" | "differential" |
None`. `"single"` (folded-cascode single-output and telescopic-cascode loads)
declares `out` as mandatory, which only a `single_ended` topology wires (to
the stage-output net); `"differential"` (folded-cascode differential-output
loads) declares `out1`/`out2` as mandatory cascode-output nodes, which only a
`fully_differential` topology wires (to `net_loadout1`/`net_loadout2`).
`is_output_type_compatible` rejects a combination if `load`'s
`output_cardinality` (if set) doesn't match the topology's `output_type` --
otherwise the mandatory port(s) would be left floating (unconnected).
`current_source_load_*` carry the `"differential"` tag for an electrical
reason instead: their `bias_cmfb`-gated branch devices need the CMFB loop
that only `fully_differential` topologies wire (issue #112). Untagged loads
(resistor/active) impose no constraint -- their `out1`/`out2` are
`alias_of in1`/`in2` and merged back by `net_aliasing.py` regardless of
`output_type`. To support a new/edited `load` variant, just add the right
`output_cardinality:` tag in YAML — no code changes needed.

## Untapped-load-branch compatibility filter (`compatibility/load_branch.py`)

In every `single_ended` topology only one first-stage branch node is tapped
(`load.out`/`out2` → the stage-output net); `load.in1`/`out1` (`net_diff1`)
is untapped, so its DC voltage must be defined by the load itself. A plain
rail-referenced current-source branch (`current_source_load_*`: gate on a
bias rail, no diode connection) leaves that node high-impedance between two
series current sources — no sizing can absorb the load-vs-tail current
mismatch, and one device always leaves saturation (issue #112).
`is_load_branch_compatible` detects this structurally (no YAML tags, like
`compatibility/stage_interface`): the `in1` node counts as DC-defined when the
load has a diode-connected MOSFET on it (`active_load_*`), a resistor
touching it (`resistor_load_*`), or a MOSFET source terminal on it (the
cascode loads' folding/cascode devices); loads that never put a MOSFET drain
on `in1` are unconstrained. `fully_differential` topologies tap both
branches and are out of scope (CM definition there is the CMFB loop's job).
New `load` variants are classified automatically by what their devices
connect to `in1`. Note: `current_source_load_*` are also tagged
`output_cardinality: "differential"` (their gates are CMFB-driven), so the
cardinality filter already excludes them from single-ended topologies —
this filter is the structural guard for any future rail-gated load branch.

## CMFB compatibility filter & pruning (`compatibility/cmfb.py`)

Of the 14 `load` variants, only the 4 tagged `output_cardinality:
"differential"` (the 2 differential-output folded-cascode loads and the 2
`current_source_load_*`, whose branch devices are gated by `bias_cmfb` —
issue #112) declare `bias_cmfb` as a real `role: input` consumer; the
other 8 declare it `role: optional` and never reference it, so
`cmfb.out -> net_cmfb_out -> load.bias_cmfb` drives nothing.
`is_cmfb_compatible` rejects combinations where `load`'s
`output_cardinality` isn't `"differential"` and `cmfb` isn't
`CANONICAL_CMFB_VARIANT` (`resistive_sense_cmfb_pmos_mirror`) -- this collapses the
otherwise-duplicate choice between `cmfb` variants for those loads down to
one. `prune_cmfb` then replaces that canonical variant with an empty
placeholder (`name="cmfb_absent"`, no ports, no devices) for the same loads,
so it contributes nothing and `cmfb.bias` is not counted by
`needed_bias_outputs`. To support a new/edited `load` variant as a genuine
`cmfb` consumer, tag it `output_cardinality: "differential"` and give it a
real `bias_cmfb: role: input` -- no code changes needed here.

**Low-gain CMFB (issue #208).** Every CMFB variant's `out` is a
diode-connected device that current-mirrors into the load's CMFB-gated
devices, so the CM loop's transconductance is ~`gm_cmfb/2` and it crosses
near GBW. (The old amps drove those gates as a voltage: 27/28 sampled gf180
FD circuits oscillated in CM, and a cap on `net_cmfb_out` made it worse.)
Each amp (`resistive_sense_cmfb_*`, `dda_cmfb_*`) therefore comes in a
`*_pmos_mirror` and `*_nmos_mirror` form, and for a consuming load
`is_cmfb_compatible` keeps only the form whose output diode type
(`_output_diode_type`: `d == g == out`) matches the load devices gated by
`bias_cmfb` (`_gated_device_types`) — structural, no tags. The gate swap in
`orient_cmfb` is form-independent (stock: sense up → out up in both). The
sizer plans CMFB currents by KCL (`opamp/physics/plan/currents._cmfb_current_plan`)
so the gm/Id mirror pass sizes the load as a ratio copy of the diode, and
repairs the CMFB tail's headroom like the input tail's (`gmid/size/headroom.py`).
Recognizer note: `current_source_load_*` patterns expose `out1`/`out2`
(alias pins) — without them the NMOS output diode plus one load device
out-scored the real load pair as an `active_load`.

The `cmfb_absent` combinations (first paragraph) have nothing regulating their output common
mode, so SPICE puts the outputs at a rail, split apart, or at an arbitrary
off-centre level (issue #208: 216/216 two-stage FD `cmfb_absent` circuits
failed the `.op` bias gate on gf180). `has_cm_control` flags them, and
`enumerate_circuits` skips them unless `config={"include_infeasible": True}`
— the same opt-in as the `bias_infeasible` variant tag, but decided per
combination, before `build_circuit`, so the collapse/prune above still
applies when they are included.

## Half-circuit symmetry filter (`compatibility/symmetry.py`)

FD topologies fill `<name>_p`/`<name>_n` slots (`second_stage_*`,
`third_stage_*`, `output_stage_*`) independently. A mixed pairing (e.g. CS
NMOS on one path, CS PMOS on the other; PMOS follower on one output, NMOS on
the other) puts the halves at different DC levels: the CMFB centres the
average, but the outputs split ~2.3 V apart at zero differential input
(issue #208). `is_half_symmetric` requires each `amplification_stage`/
`output_stage` `_p`/`_n` pair to use the same variant; compensation slots are
exempt (`comp_p != comp_n` only changes the AC network).

## Tail-current compatibility filter & pruning (`compatibility/tail_current.py`)

Of the 5 `input_pair` variants, only the 4 `differential_pair_*` variants
reference their `tail` port from a device terminal (`s`/`b: tail` on the
tail transistor, or `t2: tail` on the degenerated variants' tail resistor);
`inverter_based_input` -- two back-to-back CMOS inverters -- is self-biased
and never references `tail`, so `input_pair.tail -> net_tail <-
tail_current.out` drives nothing. `is_tail_current_compatible` rejects
combinations where `input_pair` doesn't reference `tail` and `tail_current`
isn't `CANONICAL_TAIL_CURRENT_VARIANT` (`current_mirror_tail_pmos`) -- this
collapses the otherwise-duplicate choice between the 6 `tail_current`
variants for `inverter_based_input` down to one. `prune_tail_current` then
replaces that canonical variant with an empty placeholder
(`name="tail_current_absent"`, no ports, no devices) for the same
`input_pair`, so it contributes nothing, `net_tail` is no longer floating,
and `tail_current.bias` is not counted by `needed_bias_outputs`. To support
a new/edited `input_pair` variant as a genuine `tail_current` consumer, wire
one of its device terminals to `tail` -- no code changes needed here.

## Demand-driven bias construction (`bias_construction.py`)

The bias generator is **constructed**, not enumerated: `bias_generation` is
excluded from the slot product, and `build_circuit` calls
`construct_bias_generation` after `prune_cmfb`/`prune_tail_current` (so
emptied placeholders demand nothing). `required_rail_kinds` classifies every
*consumed* rail structurally (actual device references, no YAML tags):

- a consumer gate whose source sits on a supply → `gate_vdd`/`gate_gnd`
  (the leg's diode-connected device is the mirror **master** of its
  consumers — sizing by W/L ratio, not voltage matching);
- a diode-connected consumer on the rail (mirror tails, incl. the cascode
  tails' stacked diode) → `current_source`/`current_sink` (the rail is a
  current interface; the leg is a **bare** mirror — no bias-side diode to
  duplicate or fight the tail's reference, issue #99's rail-7 classes);
- a consumer gate whose source is an **internal** node (cascode gates) →
  `cascode_gnd`/`cascode_vdd` (a level leg: diode-connected device riding a
  small floor resistor to the back supply, `out = V_GS + I·R`; the diode
  covers the Vth-tracking `V_GS` part, the resistor only the small Vdsat
  floor — both sized per rail by the sizer's `bias_levels` pass from the
  consumer stack, issue #99's formerly-parked cascode class);
- conflicting votes → `tunable` (mirror into a resistor, per-rail sizable).

`construct_bias_generation` assembles the variant (`constructed_bias`) from
`config/bias_legs.yaml`: an NMOS master diode on `ibias` (always), a `pref`
branch deriving the PMOS-side reference (only when a leg references `pref`;
`pref` is not a port, so it resolves to a slot-internal net), and one leg
per consumed rail (per-leg nets `out`/`mid` → `out{i}`/`mid{i}`, refs
suffixed with the rail index). The pref branch is **cascoded**: a wide-swing
`ncasc` level branch (PMOS mirror into a narrow diode) gates a cascode that
pins the branch mirror's Vds near the master's, closing most of the
extra-mirror-hop λ error (#103's A/B vs `magic_battery_bias`). The `ncasc`
branch mirrors `feed_pref` — a small uncascoded feeder copy of the pref
derivation — NOT `pref` itself: gating it from `pref` closes a loop with a
degenerate all-off operating point that ngspice measurably converges to on
some circuits (the classic wide-swing startup hazard). The
`feed_pref`/`prefsrc`/`ncasc` nets are slot-internal like `pref`, and gates
on `*_pref`/`*_ncasc` are excluded from `is_signal_device` (sizer taxonomy;
`feed_pref` is named so its prefixed form ends in `_pref`).
Only consumed rails get ports/legs, so the old flavor filter
(`is_bias_flavor_compatible`), rail pruning (`prune_bias_generation`), and
redundant-diode prune (`prune_redundant_tail_diode`) are all subsumed —
mismatches are unconstructable rather than filtered (decision record for the
retired filter: issue #102; redesign: the issue #99 follow-up discussion).

Recognizer coupling: the `constructed_bias` pattern + `constructed_bias_legs`
hook (recognizer) discover the constructed shape per leg, including the
cascode legs (diode + floor resistor) and the cascoded pref chain; purely
NMOS-referenced diode/mirror shapes still resolve to the historical
`diode_connected_mosfet_bias` pattern (its hook finds the identical device
set — a cascode leg or pref cascode counts as constructed-only evidence),
and the legacy monolith patterns remain for external netlists.

## Pattern for small internal pure-function modules

`compatibility/polarity.py`, `bias_construction.py`, and `net_aliasing.py` all
follow the same template — use it for future per-combination
filters/transforms:

1. Small, dependency-light, pure functions over `ModuleVariant`/
   `TopologyTemplate`/`variant_map`.
2. Docstrings explain the *electrical rationale*, not just the mechanics.
3. Called internally from `synthesizer.py::enumerate_circuits`.
4. **Not** added to `circuitgenome/synthesizer/__init__.py`'s `__all__`
   (internal-only).
5. Documented via a dedicated `docs/api/<name>.rst` (`automodule` directive),
   linked from `docs/index.rst`'s API Reference toctree.

## Unsupported (parked) variants

A variant tagged `unsupported: <reason>` in `opamp_modules.yaml` stays
loadable (recognizer patterns, visualizer, and hand-built variant maps keep
working) but is dropped from every slot's candidate pool by
`enumerate_circuits` before the product is formed;
`config={"include_unsupported": True}` opts back in (used by the recognizer
round-trip tests). Currently parked:

- `inverter_based_input` (issue #113): self-biased — quiescent current set
  by W/L at the Vcm-pinned gate voltage, not `spec.ibias` — and the gm/Id
  sizer has no fixed-Vgs sizing path, so every candidate shipped mA-scale
  crowbar currents (gf180: 90/90 bias✗). Un-park by adding that sizing
  path and removing the tag.
- `differential_ota_second_stage` (issue #114): not the folded-cascode OTA
  its name claims — two cascaded common-source stages, so the composite is
  non-inverting and every Miller-family compensation wrap is positive
  feedback (also independently rejected by the compensation parity filter),
  and its internal `d1` node is a second gain stage/pole the sizer's
  single-gm2 stage model (`compute_requirements`' `ids_2`/`rout2`) cannot
  see. Note the opt-in only restores it where the parity filter permits —
  in 2-stage topologies every comp slot wraps it directly, so it stays
  unbuildable even with `include_unsupported`; in NMC 3-stage chains
  (ota + CS = 3 inversions) it builds, which is how the recognizer
  round-trip tests keep covering its pattern (via `include_unsupported` in
  the *buffered* NMC topologies). The plain NMC topologies now enumerate on
  their own via the `noninverting_stage_*` variants (issue #139, see below),
  which are the feasible replacement for the ota's non-inverting role — same
  parity, but their second inversion sits at a low-Z current-mirror node
  (out-of-band pole) instead of the ota's in-band `d1`.

The two source followers `common_drain_pmos` / `common_drain_nmos` (issue #125)
are **no longer parked**: they moved out of the amplification pool into the
new `output_stage` category and enumerate — un-parked — in the
`*_buffered_*` topologies, where a follower fills the `output_stage`/
`output_stage_p`/`_n` slot after the amplification stage (the amp stage
drives `net_ampout`, the follower drives the final output). A follower can no
longer be a gain (`second_stage`/`third_stage`) stage. History for the
plain NMC 3-stage topologies: issue #114's parity filter rejects comp1
wrapping a second+third CS+CS cascade (non-inverting with gain), and the
followers that once satisfied that outer loop are no longer gain stages, so
for a while `three_stage_opamp_nmc_*` and `three_stage_opamp_nmc_buffered_*`
enumerated **zero**. That is now fixed by the `noninverting_stage_{nmos,pmos}`
amplification variants (issue #139): a CS input device + current-mirror
active load, non-inverting with gain (`stage_inversions` = 2) but with a
single dominant pole (the mirror's second inversion is at a low-Z diode
node, out-of-band). Used as gm2 they make comp1's wrapped cascade odd
(2 + 1), so all four NMC templates enumerate again (SE 1080, buffered SE
2160, both FD non-empty; the non-inverting stage is filtered *out* of
2-stage slots and RNMC's gm2, where a single comp wraps it directly → even →
positive feedback).

RNMC is the mirror image (issue #236): both caps start at the first-stage
output — comp1 wraps gm2 + gm3 to the output, comp2 wraps gm2 alone — so gm2
must invert (CS) and gm3 must not (`noninverting_stage_*`). Until #236 the
templates started comp1 at gm2's output instead, leaving no cap around the
whole chain: CS+CS enumerated, and no sizing could compensate it (SPICE PM
−15° plain, 10–25° with a nulling resistor; ~90° once rewired). Counts are
unchanged by #236 (972 / 1,944 SE; FD since cut by #208's filters) — only
gm3's variant flips.

## Bias-infeasible (DSE-only) variants

A separate, softer tag `bias_infeasible: <reason>` marks a variant whose
wiring is *functionally correct* but whose DC bias does not close under the
default (low-voltage) spec class's headroom. It uses the same drop-by-default
machinery as `unsupported` but a distinct opt-in key:
`config={"include_infeasible": True}` (CLI `--include-infeasible`, threaded
through `designer.design(include_infeasible=...)`). The distinction is
intent, not mechanism — an `unsupported` variant is unbuildable/mis-modeled
(don't ship it); a `bias_infeasible` one builds into a complete, valid
netlist and would size normally, it is just predicted to be rejected at the
DC bias gate (the designer's `"bias_infeasible"` outcome). It is kept for
**design-space exploration**, which wants the full set of correct wirings —
including correct-but-infeasible ones — as mutation seeds.

The same opt-in also restores the FD `cmfb_absent` *combinations* (issue
#208, see "CMFB compatibility filter" above) — a combination-level rather
than variant-level tag. Currently tagged variants:

- `stacked_cascode_current_mirror_tail_pmos` / `_nmos` (issue #111): the
  classic self-biased stacked-diode cascode mirror. Its output cascode's
  source is pinned a full `|Vgs|` from the rail, so the tail needs
  `|Vgs|+Vdsat` (~1.3 V at gf180) of compliance vs the wide-swing
  `cascode_current_mirror_tail_*`'s `2·Vdsat` (~0.35 V). It self-biases its
  cascode gate from the reference stack, so it declares **no `bias_casc`
  port** and consumes only rail 7 (a `current_source`/`current_sink`
  interface — the rail-7 diode vote wins over the output cascode's gate vote
  in `_device_votes`, so bias construction builds an `out7` leg and no `out8`
  leg with zero classifier changes). The wide-swing
  `cascode_current_mirror_tail_*` is the feasible equivalent that occupies
  the same topological niche on low-voltage specs; the stacked pair is the
  intended mutation *source* for a wide-swing *target* (issue #111
  discussion — the long-term home for these is a mutation operator, not a
  catalog entry). Recognizer patterns for the 4-device stacked shape live
  alongside the 3-device wide-swing patterns in `opamp_patterns.yaml`.

## `enumerate_circuits` pipeline order

1. `itertools.product` over per-slot candidate variants → `variant_map`
   (the `bias_generation` slot is excluded from the product — its variant
   is constructed in step 11; variants tagged `unsupported` are dropped
   from the pool unless `config={"include_unsupported": True}`, and variants
   tagged `bias_infeasible` unless `config={"include_infeasible": True}`,
   see "Unsupported (parked) variants" / "Bias-infeasible (DSE-only)
   variants" above). Without `include_infeasible`, FD combinations failing
   `has_cm_control` are skipped here too, before `build_circuit`.
2. `is_combination_valid(variant_map)` — skip on polarity mismatch. (After
   the pass-gate rule, `is_error_amplifier_stage_supported(topology,
   variant_map)` skips an LDO whose error amplifier has a cascoded gain
   stage, `is_source_gate_reachable(topology, variant_map)`
   skips a bandgap whose op-amp output cannot reach the current sources'
   gate, `is_pump_branch_valid(topology, variant_map)` skips a charge pump
   with a block of the wrong transistor type for its branch, and
   `is_fully_wired(topology, variant_map)` skips a combination with a used
   port the template leaves unwired.)
3. `is_stage_interface_compatible(topology, variant_map)` — skip on
   stage-interface level mismatch (see "Stage-interface compatibility
   filter" above).
4. `is_compensation_compatible(topology, variant_map)` — skip if a
   compensation slot wraps a non-inverting stage chain with gain (see
   "Compensation parity filter" above); then
   `is_half_symmetric(topology, variant_map)` — skip FD `_p`/`_n` stage
   slots with mismatched variants (see "Half-circuit symmetry filter").
5. `is_output_type_compatible(topology, variant_map)` — skip on
   output-cardinality mismatch.
6. `is_load_branch_compatible(topology, variant_map)` — skip if a
   `single_ended` topology's untapped branch node would be left
   high-impedance by the load (see "Untapped-load-branch compatibility
   filter" above).
7. `is_cmfb_compatible(variant_map)` — skip if `cmfb`'s variant choice is
   irrelevant for this `load` (see "CMFB compatibility filter" above).
8. `prune_cmfb(variant_map["cmfb"], variant_map["load"])`, replacing
   `variant_map["cmfb"]` (only if the topology has a `cmfb` slot).
9. `is_tail_current_compatible(variant_map)` — skip if `tail_current`'s
   variant choice is irrelevant for this `input_pair` (see "Tail-current
   compatibility filter" above).
10. `prune_tail_current(variant_map["tail_current"], variant_map["input_pair"])`,
    replacing `variant_map["tail_current"]` (only if the topology has a
    `tail_current` slot).
11. `construct_bias_generation(topology, variant_map, bias_legs)` →
    `variant_map[bias_gen_slot]` (see "Demand-driven bias construction"
    above; must run after the cmfb/tail_current prunes so placeholders
    demand nothing).
12. For each slot: `slot_connections = topology.slot_connections(slot.name)`,
    then `_build_port_net_map` + `_resolve_devices` → `all_devices`. The
    `load` slot's `port_net_map` is captured separately as
    `load_port_net_map`.
13. `compute_alias_net_rename(variant_map["load"], load_port_net_map,
    topology.external_ports)` → `apply_net_rename(all_devices, rename)` —
    net-merge pass for `load` ports declared `alias_of` another `load` port
    (see "Net-naming & wiring conventions" above); skipped when the topology
    has no `load` slot.
14. Yield `SynthesizedCircuit(name, topology, variant_map, external_ports,
    devices)`, where `external_ports = _external_ports_for(topology,
    variant_map)` — `topology.external_ports` minus `vcm_ref` when the `cmfb`
    slot was pruned to an empty placeholder (issue #18), so the interface has
    no unconnected pin. Static per topology for every other case.

Any new per-combination transform should slot in between steps 7 and 12,
following the same "compute once from `variant_map`, then overwrite the
relevant slot's entry in `variant_map`" pattern.

## Testing conventions (`tests/test_synthesizer.py`)

- Deterministic structural tests build a restricted `modules` dict (exactly
  one variant per category) and call `next(enumerate_circuits(topo,
  simple_modules))` for a fully deterministic single circuit.
- Broad coverage uses `pytest.mark.parametrize` over variant names / expected
  sets.
- Full-enumeration count tests are exact for 1- and 2-stage topologies; the
  3-stage fully-differential topology (15,552 circuits) is only checked via
  `next()` (non-empty) for speed, never materialized in full.
