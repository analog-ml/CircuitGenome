# CircuitGenome — Ubiquitous Language

Shared vocabulary across synthesis, recognition, and gm/Id sizing of
operational-amplifier topologies and the other circuit types (see *Circuit
types*). Terms are grouped
by area; the amplifier **stage** roles especially pin down where positional and
structural notions are easy to conflate.

## Circuit types

**Circuit type**:
A family of circuits the synthesizer builds, the sizer sizes and the designer
designs: the op-amp, the LDO, the comparator, the VCO, the active filter, the bandgap reference, the charge pump or the sample-and-hold. Each has its own templates, spec, metric table
and best-point criteria; the designer reads them from one record per type
(`CircuitType` in `designer/circuit_types.py`). A design run designs one type.
_Avoid_: Circuit family, circuit kind, design class.

**LDO** (low-dropout regulator):
A circuit that holds its output `vout` at a fixed voltage, below its supply,
while the supply and the load current change: an **error amplifier** driving a
**pass device**, with a **feedback network** closing the loop.
_Avoid_: Regulator (without "LDO": a switching regulator is another type),
voltage regulator.

**Comparator**:
A clocked circuit that decides, once per clock period, whether `inp` is above
`inn`, and drives `outp`/`outn` to opposite rails accordingly. CircuitGenome's
are the **StrongARM** latch (a clocked tail switch, an input pair, a
cross-coupled latch and reset switches) and the **double-tail** comparator,
which splits that stack into a preamp and a latch stage, each on a clocked
tail of its own. A decision that does not follow the
input's sign is a **wrong decision**, which fails the design whatever its
metrics.
_Avoid_: Latch (the latch is one block of it), sense amplifier.

**VCO** (voltage-controlled oscillator):
A circuit whose output oscillates at a frequency set by a control voltage
`vctrl`. CircuitGenome's are the **current-starved ring**, an odd number of
inverters in a loop, each one's current limited by starving transistors that
`vctrl` gates, and the **differential ring**, whose stages are differential
pairs and which may have an even number of them. A ring whose output does not
swing rail to rail at both ends of the control range **does not oscillate**,
which fails the design whatever its metrics.
_Avoid_: Ring (without "VCO": a ring is its structure), oscillator (an LC or
relaxation oscillator is another type).

**Active filter**:
A circuit that passes signals on one side of its **cutoff** frequency and
holds back those on the other: one op-amp with a **network** of resistors
and capacitors around it. CircuitGenome's are second-order filters in two
shapes: the **Sallen-Key**, whose op-amp is a unity-gain follower, and the
**multiple-feedback**, whose op-amp inverts. Each shape comes as a
**low-pass** (passes below the cutoff) and a **high-pass** (passes above
it); a spec's `response` says which. The op-amp is built from the op-amp's
own blocks and sized by the op-amp sizer.
_Avoid_: Filter (alone in prose: a passive or switched-capacitor filter is
another circuit), MFB (in prose; it is in the template names only).

**Network** (of a filter):
The filter's resistors and capacitors, the `filter_network` slot. Its values
set the cutoff and the shape of the corner; its **resistance** is the one
free number, since any resistance gives the same ideal filter when the
capacitors scale against it.
_Avoid_: RC network (fine in prose), feedback network (that is the LDO's
divider).

**Cutoff**:
The frequency where a filter's response is 3 dB below its passband. The spec's
`f_cutoff_hz` is the network's natural frequency, which is the cutoff for the
default (Butterworth) corner; the **cutoff error** is how far the measured
cutoff sits from the ideal response's.
_Avoid_: Corner frequency, bandwidth (an op-amp's is another figure), −3 dB
point (fine in prose).

**Bandgap reference**:
A circuit whose output voltage, near 1.2 V, barely moves with temperature or
with the supply. It adds a PNP's voltage, which falls as the chip warms, to a
scaled-up difference between two PNP voltages, which rises. CircuitGenome's is
an op-amp steering three matched PMOS **current sources** over a **PNP core**;
the op-amp is built from the op-amp's own blocks and sized by the op-amp
sizer.
_Avoid_: Reference (alone: an LDO's `vref` input is one too), BGR, voltage
reference (fine in prose).

**PNP core**:
The bandgap's bipolar part, the `pnp_core` slot: one **unit PNP**, a group of
them under the resistor `r1`, and an output branch of the resistor `r2` over
one more. `r1` sets every branch's current and `r2` how flat the output is.
A PNP's size is a count of unit devices (`bjt_counts`), never a width.
_Avoid_: Bipolar core, diode core (the PNPs are diode-connected, but the table
and the device kind are the PNP's).

**Start-up check**:
The bandgap's must-work test: its supply ramped from 0 V, and its output seen
to arrive at its level. A bandgap that **does not start up** fails whatever
else could be read. A start-up run that gives no result is not that: the
bandgap is left unverified. No start-up *circuit* is built: in ngspice every bandgap
whose op-amp holds the loop starts by itself.
_Avoid_: Power-on reset, startup (one word, in prose).

**Charge pump**:
The block of a phase-locked loop that pushes a fixed current, the **pump
current** `icp`, into the capacitor on its output while UP is active and
pulls the same current out while DOWN is active. CircuitGenome's is a PMOS
current source from the supply and an NMOS current sink to ground, each with
a **switch**, at the source's drain (*drain-switched*) or at its source
(*source-switched*). UP arrives active low, on the port `upb`.
_Avoid_: CP (alone), charge pump for the switched-capacitor voltage
multiplier (a different circuit, not built here).

**Pulse charge**:
The charge one UP or one DOWN pulse of length `t_pulse` delivers to the
pump's output, ideally `icp · t_pulse`. The **pulse charge error** is how far
it sits from that; the **net charge** is what UP and DOWN pulsing together
leave. Both are measured only: the sizer does not predict them.
_Avoid_: Charge injection (that is one cause of the error, not the figure).

**Sample-and-hold**:
A circuit that takes a snapshot of a voltage: a **sampling switch**, a
**hold capacitor** and an op-amp wired as a unity-gain **follower**. While
the switch is closed the capacitor follows the input (**track**); once it
opens the capacitor keeps the last voltage (**hold**). `clk` is high while
tracking. The follower is a one-stage op-amp or a two-stage one.
_Avoid_: Track-and-hold (the same circuit; one name), S/H in prose, sampler.

**Acquisition time**:
How long after the sampling switch closes on a full-range step the output
takes to come and stay within `settle_tol` of where it ends tracking. A
circuit that has not settled when the track phase ends has none, and fails.
_Avoid_: Settling time (an op-amp's own figure), aperture time (the switch's
opening, a different thing).

**Pedestal**:
The jump in the held voltage when the sampling switch opens, from the charge
the switch dumps on the hold capacitor.
_Avoid_: Hold step, charge injection (the cause, not the figure).

**Error amplifier**:
The LDO's amplifier: compares the fed-back fraction of `vout` with `vref` and
drives the pass device's gate. In CircuitGenome it is a one-stage or a
two-stage op-amp, built from the op-amp's own blocks and sized by the op-amp
sizer.
_Avoid_: Op-amp (in prose about an LDO — it is the LDO's error amplifier).

**Pass device**:
The LDO's big transistor between the supply and `vout`: the valve whose gate
sets how much current flows to the output. A PMOS, or an NMOS source follower
in the `*_nmos_pass` templates. The `pass_device` slot.
_Avoid_: Pass transistor (fine in prose, but the slot is `pass_device`), power
transistor.

**Feedback network**:
The LDO's resistor divider from `vout` to ground, whose tap `fb` hands the error
amplifier the fraction `vref / vout` of the output. The `feedback_network` slot.
_Avoid_: Divider (fine in prose), feedback resistors.

**Dropout**:
The smallest `vin − vout` at which the LDO still regulates: the supply at which
`vout` has fallen 1 % below its value at the nominal supply, at full load. The
sizer sizes the pass device to stay saturated there.
_Avoid_: Headroom (the error amplifier's and stacks' own), dropout voltage
(fine, but the metric is `dropout_v`).

## Amplifier stages

**Input stage**:
The differential input pair that converts the differential input voltage to a
current. Always the first stage; the `input_pair` slot.
_Avoid_: First stage, diff pair (as a role name).

**Gain stage**:
A voltage-gain stage (A > 1) in the signal chain. The numbered signal slots
(`second_stage`, `third_stage`) are gain stages; the recognizer names them
positionally as `gain_stage_N`. Common-source by structure.
_Avoid_: Amplification stage (the code's category name — use "gain stage" in prose),
second/third stage (those are *positions*, not the role).

**Cascoded gain stage**:
A common-source gain stage with a **cascode** on each of its two devices: a
transistor gated from a bias rail between the device and the stage's output,
which multiplies the output resistance and so the gain
(`cascode_common_source_*`). The cascode on the signal device is the **stage
cascode**: the signal current passes through it, so it is sized short and fast.
It inverts once, like the plain common-source stage.
_Avoid_: Cascode stage (a cascode is one device, not the stage), telescopic
stage (that is a first-stage load), folded cascode.

**Output stage**:
A dedicated unity-gain (A ≈ 1) source-follower *buffer* placed after the last gain
stage to drive the load without adding gain — the `output_stage` slot, appearing only
in `*_buffered_*` topologies. This is a **structural** role (common-drain follower),
**not** "whichever stage drives the load."
_Avoid_: Output buffer, final stage, last stage — and never use "output stage" to mean
the last load-driving gain stage.

**Load-driving stage**:
Whichever stage's output is wired to the external output net — `second_stage` in a
2-stage amp, `third_stage` in a 3-stage, or the output-stage follower in a buffered
topology. A **positional** property, deliberately kept distinct from "output stage":
in an unbuffered amp the load-driving stage is a *gain stage*, not an output stage.
_Avoid_: Output stage (see above), final gain stage.

## Device models

**Square-law model**:
The textbook MOSFET equations (Shichman-Hodges, `Id ∝ (Vgs − Vth)²`), fed by a
technology's three fitted numbers `mu_cox`, `vth` and `lam` (`SquareLawModel`).
Used for the card-less `generic` technology, which the square-law sizer sizes with
CP-SAT. A *square-law tech* is a technology without a gm/Id lookup table.
_Avoid_: Level-1 (SPICE's model-card number, which reads like "tier 1"), SHM.

**gm/Id model**:
Device behaviour read from a lookup table measured on the real process
(`GmIdModel`). Used for PTM nodes and foundry PDKs.

## Sizing metrics

**Predicted metrics**:
Performance figures (gain, GBW, phase margin, slew rate, …) computed by the
sizer's device model — the square-law model or the gm/Id lookup table — with no
circuit simulation. Always what a sizing result carries, for every technology.
_Avoid_: Analytical metrics (collides with the square-law *analytical* sizer, yet gm/Id
results are predicted too), estimated metrics.

**Quiescent node level**:
The DC voltage of a net that a solved sizing implies, estimated without a
circuit solve from the rails, the input common mode, every device's planned
`|Vgs|` and every sized resistor's `I·R`. The predicted gain reads the first
stage's devices at the `Vds`/`Vsb` these give, not at the gm/Id table's single
characterisation point (`Vds = Vdd/2`, `Vsb = 0`).
_Avoid_: Operating point (that is the simulator's `.op` result), DC solution.

**Metric table**:
The one list of the metrics a circuit type's sizing reports (`OPAMP_METRICS` in
`sizer/opamp/models.py`, `LDO_METRICS` in `sizer/ldo/models.py`,
`COMPARATOR_METRICS` in `sizer/comparator/models.py`, `VCO_METRICS` in
`sizer/vco/models.py`, `FILTER_METRICS` in `sizer/filter/models.py`,
`BANDGAP_METRICS` in `sizer/bandgap/models.py`, `CHARGE_PUMP_METRICS` in
`sizer/charge_pump/models.py`, `SAMPLE_HOLD_METRICS` in
`sizer/sample_hold/models.py`): each row, a
`MetricDef`, holds a metric's key, the spec field that constrains it, whether
that field is a floor or a ceiling, and its label and display unit. Predicted
and measured metrics are keyed by its rows, and the designer and the CLI read
their tables from it.
_Avoid_: Spelling a metric's key, unit or spec field out in a second table.

**Measured metrics**:
The same performance figures read back from a SPICE (ngspice) simulation of the
sized circuit, at one process corner. The authority whenever it disagrees with the
predicted metrics.
_Avoid_: Simulated metrics, SPICE metrics.

**Prediction error**:
How far a predicted metric lands from its measured counterpart on the same sized
circuit, always signed **measured − predicted** — so a positive error means the
model under-predicted. Kept in the metric's own unit where that unit is already a
log or linear scale (dB, degrees, volts), and as a percentage of the predicted
value for figures that span decades (GBW, slew rate, power).
_Avoid_: Approximation error, model gap, delta.

## Frequency compensation

**Pole pair**:
Two non-dominant poles that arise together as the roots of one quadratic and
can therefore turn complex (`−σ ± jω`) and ring. Three-stage amplifiers (NMC,
RNMC) have one; single- and two-stage amplifiers have only a single real
non-dominant pole and cannot ring.
_Avoid_: Inner poles, inner loop (when the pole pair itself is meant), complex poles
(the pair may also be two real roots).

**Damping (ζ)**:
The damping ratio of a pole pair — `ζ = −Re(p)/|p|`, the cosine of the poles'
angle from the negative real axis. ζ ≥ 0.707 means no resonance peak; ζ = 0 rings
forever; ζ < 0 is unstable. A sizing target alongside phase margin, because
phase margin is read at the 0 dB crossing and cannot see a pair resonating
above it.
_Avoid_: Damping factor (in prose — same quantity), stability margin.

**Open-loop model**:
A multi-stage amplifier's open-loop response (two-stage Miller, nested Miller
or RNMC) solved from its nodal equations — parasitics, stage output
conductances, current mirrors and an output buffer included — as opposed to
the **closed forms**, the textbook formulas in `closed_forms.py`. It lives in
`open_loop_response.py`. The open-loop model decides; the closed forms explain
and seed the search.
_Avoid_: Full model (its old name: "full" next to what?), exact model,
numerical model, SPICE model (SPICE gives *measured metrics*).

**Compensation rules**:
What the sizer does differently for one compensation scheme (two-stage Miller,
nested Miller, RNMC), kept as one row per scheme in `compensation.py`: the
open-loop model's wiring row, plus the facts SPICE taught — what a
compensation series resistor is sized against, how the inner loop is planned
(nested Miller's damping rule, RNMC's search), which stages the swing targets
bound, and how a node's gate capacitance is read. A shared sizing step asks
the row instead of testing the scheme's name.
_Avoid_: Scheme config (`compensation_scheme` is only the topology-config
string that picks a row).

## Simulator-in-the-loop sizing

**Retarget loop**:
Fixes a circuit that SPICE says just misses its spec: it moves the targets the
sizer is given by the shortfall, then sizes and measures again, for a few
rounds (`sizer/opamp/retarget.py`). It changes only the targets, never the
sizer's own design choices.
_Avoid_: Tier 1, closed loop (reads as the op-amp's feedback loop).

**Knob**:
One design choice the sizer normally takes as given and that the knob search
may change: a block's channel-length multiple (`l_mult`), a block's gm/Id
where gm/Id is chosen rather than solved (current sources, cascodes, the output
follower), or a stage current ratio. Each knob has a default and a range, and a
knob setting decodes into the design intent and spec handed to the sizer
(`sizer/opamp/knob_space.py`).
_Avoid_: Parameter, design variable (too generic: the spec and the sizing have
parameters too).

**Knob search**:
A search over the knobs, where the sizer turns each knob setting into a sized
circuit and SPICE measures it (`sizer/opamp/knob_search.py`). It is for the
circuits the retarget loop cannot fix, such as a power miss.
_Avoid_: Tier 2, closed loop (reads as the op-amp's feedback loop).

**Single-circuit mode**:
The search for one chosen circuit's best design: CMA-ES turns its knobs, and
SPICE measures every knob setting it tries until a budget of bench sets is
spent (`circuitgenome optimize`, `sizer/opamp/optimize.py`). The spec is a
hard constraint, and "best" is one of the designer's best-point criteria. The
knob search, by contrast, stops at the first pass, on each of many circuits.
_Avoid_: Optimizer (too generic: every search here optimizes something), knob
search (the yield loop inside `design`), tier 3.
