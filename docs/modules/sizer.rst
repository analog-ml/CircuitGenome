Sizer
=====

Overview
--------

The **Sizer (SZ)** turns a circuit and a performance specification into device
sizes: W/L for every transistor, and the values of the resistors and
capacitors the circuit needs.  Each circuit type has its own sizer and its own
spec; the :ref:`Overview <overview-sizer>` lists what each type's spec can
bound.

This page describes the **op-amp sizer**.  It takes an FBR slot assignment plus
a performance specification and returns minimum transistor W/L values for every
device in the circuit.  It supports every op-amp topology template the
synthesizer produces and targets DC specs — gain, GBW, phase margin, slew rate,
CMRR, power, and output swing.

The other types' sizers work on the circuit the synthesizer built, inside a
design run (:doc:`designer`), and each has a theory page of its own:
:doc:`LDO <../theory/ldo_sizing>`,
:doc:`comparator <../theory/comparator_sizing>`,
:doc:`ring VCO <../theory/vco_sizing>`,
:doc:`active filter <../theory/filter_sizing>`,
:doc:`bandgap reference <../theory/bandgap_sizing>`,
:doc:`charge pump <../theory/charge_pump_sizing>` and
:doc:`sample-and-hold <../theory/sample_hold_sizing>`.  A type that contains an
op-amp (LDO, active filter, bandgap reference, sample-and-hold) sizes that
op-amp with the op-amp sizer described here, and its own parts around it.

The op-amp sizer has two paths, selected by technology:

- The card-less ``generic`` tech uses the **analytical square-law sizer**: a
  square-law device model whose ``gm`` constraints linearise into an integer
  program solved with **OR-Tools CP-SAT**.
- PTM nodes and foundry PDKs (e.g. GF180MCU) use the **gm/Id sizer**, which
  chooses geometry deterministically from a SPICE-characterised gm/Id lookup
  table, capturing moderate/weak-inversion and short-channel behaviour the
  square law misses.

Both paths are described below and derived in full on their theory pages.  Every
sized design is then checked in **ngspice** (see `SPICE verification`_).

Entry points
------------

- :func:`~circuitgenome.sizer.opamp.sizer.size_circuit` — size a circuit against a
  :class:`~circuitgenome.sizer.opamp.models.SizingSpec`.
- :func:`~circuitgenome.sizer.loader.load_tech` /
  :func:`~circuitgenome.sizer.opamp.loader.load_spec` — load a technology
  config or a performance spec.
- :func:`~circuitgenome.sizer.opamp.retarget.retarget_and_resize` — size a
  circuit again at corrected targets after ngspice measures a miss
  (:doc:`../theory/retarget_loop`).
- :func:`~circuitgenome.sizer.opamp.knob_search.knob_search` — search the
  sizer's own design knobs for a sizing ngspice accepts, for a miss the
  retarget loop cannot fix (:doc:`../theory/knob_search`);
  :func:`~circuitgenome.sizer.ldo.knob_search.knob_search_ldo` does the same
  for an LDO.

Performance specification
-------------------------

:class:`~circuitgenome.sizer.opamp.models.SizingSpec` bundles the **operating
point** (supply, bias, load, per-stage current ratios) with the **performance
targets** the sizer solves against:

.. list-table::
   :header-rows: 1
   :widths: 30 15 55

   * - Field
     - Unit
     - Description
   * - ``vdd`` / ``vss``
     - V
     - Supply rails
   * - ``ibias``
     - A
     - Tail bias current (each input device carries ``ibias/2``)
   * - ``cl``
     - F
     - Output load capacitance
   * - ``second_stage_current_ratio``
     - —
     - ``iDS_2 = ratio × ibias`` (default 2.0)
   * - ``third_stage_current_ratio``
     - —
     - ``iDS_3 = ratio × ibias`` (three-stage only; default 5.0)
   * - ``gain_min_db``
     - dB
     - Minimum open-loop DC voltage gain
   * - ``gbw_min_hz``
     - Hz
     - Minimum unity-gain bandwidth
   * - ``phase_margin_min_deg``
     - °
     - Minimum phase margin (dominant-pole model; RNMC three-stage uses the
       full transfer function, worst over every 0 dB crossing)
   * - ``slew_rate_min_vps``
     - V/s
     - Minimum slew rate — predicted as the slowest current-limited node:
       the tail current into ``Cc``, the last gain stage's current into ``CL``
       plus the Miller caps on its output, (nested Miller) the second stage
       into ``Cc2``, and a follower's current into ``CL``; the tail current
       into ``CL`` on a load-compensated single stage.  The sizer itself only
       bounds ``Cc ≤ k · ibias / SR``, ``k`` being the share of the tail
       current the first stage steers into ``Cc``: 1 with a mirror load, ½
       without
   * - ``cmrr_min_db``
     - dB
     - Minimum common-mode rejection ratio
   * - ``psrr_min_db``
     - dB
     - Minimum power-supply rejection ratio (positive supply).  The sizer
       does not size for it; a measured PSRR+ is checked against it
   * - ``power_max_w``
     - W
     - Maximum quiescent power
   * - ``output_swing_max_v`` / ``output_swing_min_v``
     - V
     - Output voltage swing limits
   * - ``vcm_v``
     - V
     - Input common mode (default: mid-supply).  The unity-feedback benches
       hold a single-ended output at the same level.  Single-ended
       amplifiers only: :func:`~circuitgenome.sizer.opamp.sizer.size_circuit`
       refuses any other level for a fully-differential one, whose output
       common mode stays at mid-supply
   * - ``vout_level_v``
     - V
     - Quiescent level of a single-ended output (default: the input common
       mode, where the unity-feedback benches hold it).  An LDO's error
       amplifier sets it to the pass device's gate level

A metric the model cannot support is **omitted** from
:attr:`~circuitgenome.sizer.models.SizingResult.metrics` rather than reported as
zero, so a caller can tell "this design fails the spec" from "this quantity was
not computed".  One such omission is topology-dependent and worth stating up
front.

.. _single-stage-phase-margin:

Single-stage phase margin
~~~~~~~~~~~~~~~~~~~~~~~~~

A single-stage OTA is *load* compensated: ``CL`` sets the dominant pole, and the
phase margin is fixed by the first **non-dominant** pole.  The sizer places that
pole at the current mirror's reference node, ``gm/(2π·ΣCgs)``.  The reference
device is found in one of two shapes:

* **diode-connected** — its gate is tied to its own drain (``active_load_*``,
  the plain telescopic and folded cascode loads);
* **closed through a cascode** — its gate is tied to the drain of the cascode
  stacked on it.  This is the wide-swing (Sooch) mirror in
  ``telescopic_cascode_load_wideswing_nmos`` / ``..._wideswing_pmos``, whose
  cascodes are gated from a level rail instead of a second diode.

The same test decides whether the load combines both halves of the input pair
into the single-ended output, which sets the first stage's gain and GBW.

``resistor_load_vdd`` / ``resistor_load_gnd`` are the one exception: they have
no internal node at all.  In this model the stage is genuinely single-pole, so
the answer would be exactly 90° for every sizing — a statement about the model,
not about the design — and ``phase_margin_deg`` is deliberately withheld.

The other eight variants report all seven metrics.  Gain, GBW, slew rate, CMRR
and PSRR are reported for all ten.

Analytical Sizer
----------------

The card-less ``generic`` tech sizes with a **square-law (Shichman-Hodges)
square-law model**.  Because each device's ``IDS`` is fixed by KCL and the bias
current before any geometry is chosen, the nonlinear ``gm ≥ gm_req`` constraint
linearises to ``2·µCox·IDS·W ≥ gm_req²·L`` — a linear constraint over the
discrete W/L grid, solved for minimum gate area with **OR-Tools CP-SAT**.  The
required transconductances are derived in a fixed CMRR → SR → GBW → gain → PM
order so the specs stay mutually consistent after the integer grid rounds values
up.

See :doc:`../theory/sizing_flow` for the full derivation, the CP-SAT integer
linearisation, the CMRR/GBW/SR compatibility limits, and a worked numerical
example.

gm/Id Sizer
-----------

PTM nodes and foundry PDKs size through the **gm/Id pipeline** instead.  With
``IDS`` fixed by KCL and a ``gm/Id`` target chosen per device, a
SPICE-characterised lookup table turns ``IDS/W`` straight into ``W`` — geometry
is *computed* in a single deterministic forward pass rather than searched, so it
captures the moderate/weak-inversion and short-channel behaviour the square law
misses.

See :doc:`../theory/gmid_sizing_flow` for the five-phase pipeline, the role vs
functional-building-block device tagging that drives the per-device ``gm/Id``
choice, and runnable per-phase snippets.

Supported technologies
----------------------

The sizer reads its device parameters from a technology YAML, selected with
``circuitgenome size --tech <file>`` (default: the built-in
``tech_generic``).  Built-in configs live in
``circuitgenome/sizer/config/``:

.. list-table::
   :header-rows: 1
   :widths: 32 16 52

   * - Config
     - Node
     - Notes
   * - ``tech_generic``
     - ~0.25 µm
     - Illustrative defaults; the built-in fallback.  Sizes with the analytical
       square-law path.
   * - ``tech_ptm45``
     - 45 nm
     - Planar-bulk BSIM4 from the ASU Predictive Technology Model (see
       :doc:`../references`).  Sizes through the gm/Id pipeline from a
       SPICE-characterised gm/Id LUT; ships ``models/ptm45_gmid.npz``.
   * - ``tech_gf180mcu``
     - 180 nm
     - GlobalFoundries **GF180MCU** open PDK, 3.3 V core (``nmos_3p3``/``pmos_3p3``).
       A foundry PDK: devices are subcircuits and a process corner is selected with
       ``.lib <file> <corner>``.  Sizes from a gm/Id LUT (characterized at the
       ``typical`` corner); ships ``models/gf180mcu_gmid.npz``, and a
       large-signal I–V table, ``models/gf180mcu_iv.npz``, for switches and
       devices far above threshold (:mod:`~circuitgenome.sizer.devices.iv_table`).
       The one technology with a bipolar transistor: its unit PNP is
       ``vpnp_10x10``, with a table of its voltage over current and
       temperature, ``models/gf180mcu_bjt.npz``
       (:mod:`~circuitgenome.sizer.devices.bjt_table`).
   * - ``tech_sky130``
     - 130 nm
     - SkyWater **SKY130** open PDK, 1.8 V core
       (``sky130_fd_pr__nfet_01v8``/``__pfet_01v8``).  A foundry PDK like
       GF180MCU, with ``w``/``l`` in microns.  Ships ``models/sky130_gmid.npz``
       (``tt`` corner) and ``models/sky130_iv.npz``; ring VCOs, comparators
       and LDOs size and measure on it (:ref:`vco-sky130`,
       :ref:`comparator-sky130`, :ref:`ldo-sky130`).

A PTM node or foundry PDK sizes from its gm/Id LUT (LUT-accurate
``gm``/``gds``/``Vdsat`` from the BSIM4 device), while the card-less ``generic``
tech uses *effective* square-law fits.  FinFET nodes (≤16 nm in silicon)
need a different device model and are not covered.  Add another PTM node — or
regenerate an existing one's LUT — with ``scripts/extract_tech.py`` (requires
ngspice); see :doc:`../references` for the ASU Predictive Technology Model
citation.

Path selection
--------------

:func:`~circuitgenome.sizer.opamp.sizer.size_circuit` picks the path from the
technology:

- ``tech.gmid_lut`` present (``ptm45``, GF180MCU, SKY130) → the **gm/Id sizer**.
- card-less ``generic`` (no LUT) → the **analytical square-law sizer**.
- a PTM/SPICE-model node **without** a characterised LUT → ``UnsupportedTechError``:
  the square law is not valid there, and the gm/Id path needs a table the tech
  does not provide.

SPICE verification
------------------

Analytical and gm/Id sizing are both **model-based, first-order estimates**, so
every sized design is checked in **ngspice** before it is trusted: to confirm it
actually establishes its DC bias point, and to measure the real metrics on the
device model rather than reading them back from the sizing formulas.  ngspice
runs in two roles, using the model from the tech: a BSIM4 ``.pm`` card for the
PTM nodes (``spice_model``), a foundry corner library for a PDK (``spice_lib`` →
``.lib "<file>" <corner>``, e.g. GF180MCU), or a synthesised square-law ``.model``
from ``mu_cox``/``vth``/``lam`` for ``generic``:

* **PTM and foundry PDKs (default report).**  For a node with a real device model,
  ``circuitgenome size`` reports ngspice-**measured** metrics directly (BSIM4),
  grounded by a SPICE DC bias-soundness check that yields the INFEASIBLE /
  MARGINAL / FEASIBLE verdict.  ngspice is **required** here — the command errors
  if it is missing.  A foundry PDK additionally re-measures the sized design across
  its configured process corners (``{typical, ss, ff, sf, fs}`` for GF180MCU) and
  prints a corner-verification table; sizing itself stays at the nominal corner.
* **``--simulate`` (generic cross-check).**  On the square-law ``generic`` tech,
  ``circuitgenome size --simulate`` prints the analytical metrics next to the
  SPICE-measured ones with the delta — a sanity check on the formulas.  It is
  redundant for PTM / PDK techs (already SPICE-measured).

Measurement is **best-effort**, not sign-off.  Gain/GBW/PM come from an open-loop
AC-coupled-feedback testbench; power from the DC operating point (single-ended: in
unity feedback, with the output settled at Vcm); slew rate from a
unity-gain pulse centred on Vcm (the min of the rising and falling edges, each read
within 10–90 % of its swing, with the pulse re-run at a width fitted to the
first reading; none when the output oscillates instead of settling after a
step); output swing from an
inverting −1 DC sweep that asks the output for every level between the rails,
wherever the input common mode sits (fully-differential designs: a
differential-only −1 rig, both per output); CMRR and PSRR+ from the same
feedback loop with the AC
stimulus riding on the input common mode / the positive supply.  A
fully-differential design's CMRR/PSRR+ come from device mismatch instead: a
perfectly matched one turns neither into a differential output, so on a PDK
with mismatch models (GF180MCU, sky130; ``spice_lib.mismatch_switch``) both are
the worst of 8 seeded mismatch draws, measured with a DC servo that cancels each
draw's input offset, and on PTM / generic techs they are ``n/a``.  Every bench
loads each output (both, on a fully-differential design) with the spec's ``cl``
to ground — the load the analytical metrics are predicted against.  Single-ended
op-amps are the most robust; fully-differential AC metrics (which depend on the
on-chip CMFB operating point) and any non-converging measurement are reported as
``n/a`` rather than as wrong numbers.  A fully-differential design must also
*settle*: the DC bias check kicks one output and rejects a design whose common
mode or differential output keeps ringing (issue #208).

How far the gm/Id sizer's predicted metrics land from these measurements, for a
random sample of every template on GF180MCU, is tabulated and plotted on
:doc:`../prediction_error`.

Example output
--------------

A two-stage single-ended op-amp sized on the ``generic`` tech::

    circuitgenome size circuit_0001_flat.ckt \
        --topology two_stage_opamp_single_ended \
        --spec examples/two_stage_se_specs/spec_generic.yaml

.. code-block:: text

   Netlist: circuit_0001_flat.ckt  |  Topology: two_stage_opamp_single_ended
   Tech: generic_parameterized

   Solver: OPTIMAL
   ⚠ second-stage gm requirement exceeds the weak-inversion ceiling — increase second_stage_current_ratio/ibias or relax gain.

   Transistor sizing:
     m1_input_pair                   W=3.000µm  L=1.000µm  IDS=5.00µA  VGS=-0.692V  VDS_sat=0.192V
     m2_input_pair                   W=3.000µm  L=1.000µm  IDS=5.00µA  VGS=-0.692V  VDS_sat=0.192V
     m1_tail_current                 W=1.000µm  L=1.000µm  IDS=10.00µA  VGS=-0.971V  VDS_sat=0.471V
     m2_tail_current                 W=1.000µm  L=1.000µm  IDS=10.00µA  VGS=-0.971V  VDS_sat=0.471V
     mn1_second_stage                W=116.000µm  L=1.000µm  IDS=100.00µA  VGS=0.580V  VDS_sat=0.080V
     mp1_second_stage                W=20.000µm  L=1.000µm  IDS=100.00µA  VGS=-0.833V  VDS_sat=0.333V
     mnref_bias_gen                  W=1.000µm  L=1.000µm  IDS=10.00µA  VGS=0.772V  VDS_sat=0.272V
     mn5_bias_gen                    W=1.000µm  L=1.000µm  IDS=10.00µA  VGS=0.772V  VDS_sat=0.272V
     mp5_bias_gen                    W=2.000µm  L=1.000µm  IDS=10.00µA  VGS=-0.833V  VDS_sat=0.333V
     mn7_bias_gen                    W=1.000µm  L=1.000µm  IDS=10.00µA  VGS=0.772V  VDS_sat=0.272V
     c1_compensation                 C=1.43pF
     r1_load                         R=130.00kΩ
     r2_load                         R=130.00kΩ

   Feasibility: MARGINAL — biases, but does not meet spec (see ⚠ above)

   Performance metrics:
     Open-loop gain         59.17 dB          [spec ≥ 80.00 dB]               margin -20.83 dB  ✗
     GBW                    2.71 MHz          [spec ≥ 2.50 MHz]               margin +0.21 MHz  ✓
     Phase margin           79.61 °           [spec ≥ 60.00 °]                margin +19.61 °  ✓
     Slew rate              3.50 V/µs         [spec ≥ 3.50 V/µs]              margin +0.00 V/µs  ✓
     Quiescent power        0.65 mW           [spec ≤ 1.00 mW]                margin +0.35 mW  ✓
     Output swing max       4.67 V            [spec ≥ 4.60 V]                 margin +0.07 V  ✓
     Output swing min       0.08 V            [spec ≤ 0.40 V]                 margin +0.32 V  ✓
     CMRR                   40.10 dB
     PSRR+                  35.59 dB

The verdict and per-metric margin columns make the trade-off explicit: this
circuit biases and meets every spec except open-loop gain.  Its resistor load
leaves the first stage little gain, and the second stage cannot supply the
rest: its gm requirement is clamped at the weak-inversion ceiling, which is
what the warning flags.  The same spec is met in full by a circuit with a
current-mirror load (:ref:`sizing-flow-example-sized`).

Further reading
---------------

.. toctree::
   :maxdepth: 2

   ../api/sizer/theory
   ../prediction_error
   ../api/sizer/layout
   ../api/sizer/pseudocode
   ../api/sizer/models
   ../api/sizer/loader
   ../api/sizer/devices
   ../api/sizer/network
   ../api/sizer/spice
   ../api/sizer/opamp
   ../api/sizer/ldo
   ../api/sizer/comparator
   ../api/sizer/vco
   ../api/sizer/filter
   ../api/sizer/bandgap
   ../api/sizer/charge_pump
   ../api/sizer/sample_hold
