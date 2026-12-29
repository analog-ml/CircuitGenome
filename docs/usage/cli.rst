CLI Usage
=========

The ``circuitgenome`` command has one subcommand per module, mirroring the
:doc:`Overview <../overview>`: ``synthesize`` (SYN), ``recognize`` (SR / FBR),
``size`` (SZ), ``design`` (DES), ``optimize`` (OPT), and ``visualize`` (VIS).  Each section below
opens with a quick command you can copy-paste, followed by the full options.

.. tip::
   If ``circuitgenome`` is not found, run it as
   ``python3 -m circuitgenome.cli <command> ...`` or see
   :doc:`../installation` for the PATH fix.

Topology Synthesizer (SYN)
--------------------------

``circuitgenome synthesize`` generates op-amp circuits from modular building
blocks and writes them as SPICE netlists.  ``--type ldo`` generates
low-dropout regulators instead (:ref:`synthesizer-ldo`), and
``--type comparator`` clocked StrongARM and double-tail comparators
(:ref:`synthesizer-comparator`), ``--type vco`` ring VCOs,
current-starved and differential (:ref:`synthesizer-vco`), ``--type
filter`` active low-pass and high-pass filters (:ref:`synthesizer-filter`), ``--type
bandgap`` bandgap references (:ref:`synthesizer-bandgap`), ``--type
charge_pump`` charge pumps (:ref:`synthesizer-charge-pump`), and ``--type
sample_hold`` sample-and-holds (:ref:`synthesizer-sample-hold`).

.. code-block:: bash

   # Quick: generate every valid 2-stage single-ended op-amp into ./circuits/
   circuitgenome synthesize --stages 2 --output-type single_ended --output-dir ./circuits/

   # Count first, without writing any files
   circuitgenome synthesize --stages 2 --dry-run

Listing available resources
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: bash

   # Show all topology templates
   circuitgenome synthesize --list-topologies

.. code-block:: text

     one_stage_opamp  (stages=1, output=single_ended)
     two_stage_opamp_single_ended  (stages=2, output=single_ended)
     two_stage_opamp_fully_differential  (stages=2, output=fully_differential)
     three_stage_opamp_nmc_single_ended  (stages=3, output=single_ended, compensation=nested_miller)
     three_stage_opamp_rnmc_single_ended  (stages=3, output=single_ended, compensation=reversed_nested_miller)
     three_stage_opamp_nmc_fully_differential  (stages=3, output=fully_differential, compensation=nested_miller)
     three_stage_opamp_rnmc_fully_differential  (stages=3, output=fully_differential, compensation=reversed_nested_miller)
     two_stage_opamp_buffered_single_ended  (stages=2, output=single_ended)
     two_stage_opamp_buffered_fully_differential  (stages=2, output=fully_differential)
     three_stage_opamp_nmc_buffered_single_ended  (stages=3, output=single_ended, compensation=nested_miller)
     three_stage_opamp_rnmc_buffered_single_ended  (stages=3, output=single_ended, compensation=reversed_nested_miller)
     three_stage_opamp_nmc_buffered_fully_differential  (stages=3, output=fully_differential, compensation=nested_miller)
     three_stage_opamp_rnmc_buffered_fully_differential  (stages=3, output=fully_differential, compensation=reversed_nested_miller)

.. code-block:: bash

   # Show all module variants, grouped by category
   circuitgenome synthesize --list-modules

.. code-block:: text

   [input_pair]
     differential_pair_pmos — PMOS Differential Pair
     differential_pair_nmos — NMOS Differential Pair
     ...

Generating circuits
~~~~~~~~~~~~~~~~~~~~~

.. code-block:: bash

   # 1-stage, flat SPICE (default format), written to ./circuits/
   circuitgenome synthesize --stages 1 --output-dir ./circuits/

   # 2-stage single-ended, both flat and hierarchical SPICE
   circuitgenome synthesize \
     --stages 2 \
     --output-type single_ended \
     --format both \
     --output-dir ./circuits/

   # Fully differential topology only
   circuitgenome synthesize \
     --topology two_stage_opamp_fully_differential \
     --format hierarchical \
     --output-dir ./circuits/

   # 3-stage, Reversed Nested Miller Compensation, single-ended
   circuitgenome synthesize \
     --topology three_stage_opamp_rnmc_single_ended \
     --output-dir ./circuits/

   # Design-space exploration — also emit bias-infeasible (but functionally
   # correct) wirings, e.g. the stacked-diode cascode tails or FD circuits
   # whose load has no CMFB input
   circuitgenome synthesize --stages 2 --include-infeasible --dry-run

   # LDOs: an error amplifier of one or two stages, a pass device and a divider
   circuitgenome synthesize --type ldo --output-dir ./ldos/

   # StrongARM and double-tail comparators, with and without an output buffer
   circuitgenome synthesize --type comparator --output-dir ./comparators/

   # Ring VCOs: current-starved, and differential
   circuitgenome synthesize --type vco --output-dir ./vcos/

   # Active filters: Sallen-Key and multiple-feedback, low-pass and high-pass
   circuitgenome synthesize --type filter --output-dir ./filters/

   # Bandgap references: an op-amp, PMOS current sources and a PNP core
   circuitgenome synthesize --type bandgap --output-dir ./bandgaps/

   # Charge pumps: a current source from each rail, each with a switch
   circuitgenome synthesize --type charge_pump --output-dir ./charge_pumps/

   # Sample-and-holds: a sampling switch, a hold capacitor and a follower
   circuitgenome synthesize --type sample_hold --output-dir ./sample_holds/

Sample output (``--stages 2 --dry-run``)::

   Topology: two_stage_opamp_single_ended
     Generated 324 circuits

   Topology: two_stage_opamp_fully_differential
     Generated 864 circuits

   Topology: two_stage_opamp_buffered_single_ended
     Generated 648 circuits

   Topology: two_stage_opamp_buffered_fully_differential
     Generated 1728 circuits

   Total: 3564 circuits (dry run — no files written)

Each topology writes to its own folder under the output directory, for
example ``circuits/two_stage_opamp_single_ended/``.  Filenames follow the
pattern ``circuit_NNNN_flat.ckt`` / ``circuit_NNNN_hier.ckt``, numbered
sequentially within each topology.

Options
~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 35 45 20

   * - Flag
     - Description
     - Default
   * - ``--stages 1|2|3``
     - Filter to topologies with this many stages
     - all
   * - ``--output-type``
     - ``single_ended`` or ``fully_differential``
     - all
   * - ``--topology NAME``
     - Use one specific topology by name
     - all
   * - ``--format flat|hierarchical|both``
     - SPICE output format
     - ``flat``
   * - ``--output-dir PATH``
     - Parent directory for the per-topology output folders (created if absent)
     - ``.``
   * - ``--dry-run``
     - Count circuits without writing files
     - off
   * - ``--include-infeasible``
     - Also enumerate ``bias_infeasible`` variants — functionally-correct
       wiring the default (low-voltage) spec class cannot bias (e.g. the
       stacked-diode cascode tails, issue #111), and fully-differential
       circuits whose load has no CMFB input (issue #208). For design-space
       exploration.
     - off
   * - ``--list-topologies``
     - Print topology names and exit
     - —
   * - ``--list-modules``
     - Print module variants and exit
     - —

Subcircuit & Functional Block Recognizer (SR / FBR)
---------------------------------------------------

Given a flat SPICE netlist (e.g. generated by ``circuitgenome synthesize``),
``circuitgenome recognize`` identifies the functional building blocks and,
optionally, maps them to a topology's named slots.

.. code-block:: bash

   # Quick: recognize a netlist, grouping structures by circuit block
   circuitgenome recognize path/to/circuit.ckt

   # Topology mode — also assign structures to named topology slots
   circuitgenome recognize path/to/circuit.ckt \
     --topology two_stage_opamp_single_ended

Sample output (topology-free, a two-stage circuit with an active load; abridged
at ``...``):

.. code-block:: text

   Netlist: circuit_0001_flat.ckt

   Recognized structures (61):
     [None]  pmos  (devices: m1_input_pair)
     [None]  pmos  (devices: m2_input_pair)
     ...
     [input_pair]  differential_pair_pmos  (devices: m1_input_pair, m2_input_pair)
     [input_pair]  differential_pair_pmos  (devices: m2_tail_current, mp1_second_stage)
     ...

   Unrecognized devices: none

   Functional block groups (topology-free):

     [gain_stage_1]
       input_pair                        differential_pair_pmos  (devices: m1_input_pair, m2_input_pair)
       load                              active_load_nmos  (devices: m1_load, m2_load)
       tail_current                      current_mirror_tail_pmos  (devices: m1_tail_current, m2_tail_current)

     [gain_stage_2]
       amplification_stage               common_source_nmos  (devices: mn1_second_stage, mp1_second_stage)

     [bias]
       bias_generation                   diode_connected_mosfet_bias  (devices: mnref_bias_gen, mn5_bias_gen, mp5_bias_gen, mn7_bias_gen, m1_tail_current)

     [compensation]
       compensation                      miller_cap  (devices: c1_compensation)

*Recognized structures* is every match SR found: each device's one-device
primitive (``[None]``), and the overlapping candidates, such as a "pair" of a
tail device and a second-stage device.  *Unrecognized devices* are the devices
no functional block covers.  The groups keep the blocks on the signal chain,
best guess first (:doc:`../modules/functional_block_recognizer`).  A
three-stage circuit's later stages follow the chain too: the second stage is
the one the first stage's outputs drive, the third the one the second drives:

.. code-block:: text

   Functional block groups (topology-free):

     [gain_stage_1]
       input_pair                        differential_pair_pmos  (devices: m1_input_pair, m2_input_pair)
       load                              resistor_load_gnd  (devices: r1_load, r2_load)
       tail_current                      current_mirror_tail_pmos  (devices: m1_tail_current, m2_tail_current)

     [gain_stage_2]
       amplification_stage               noninverting_stage_nmos  (devices: mn1_second_stage, mp1_second_stage, mp2_second_stage, mn2_second_stage)

     [gain_stage_3]
       amplification_stage               common_source_nmos  (devices: mn1_third_stage, mp1_third_stage)
     ...

Sample output (topology mode, the same two-stage circuit; abridged at ``...``):

.. code-block:: text

   Slot assignments (topology: two_stage_opamp_single_ended):
     input_pair                        differential_pair_pmos  (devices: m1_input_pair, m2_input_pair)
     load                              active_load_nmos  (devices: m1_load, m2_load)
     tail_current                      current_mirror_tail_pmos  (devices: m1_tail_current, m2_tail_current)
     bias_gen                          diode_connected_mosfet_bias  (devices: mnref_bias_gen, mn5_bias_gen, mp5_bias_gen, mn7_bias_gen, m1_tail_current)
     compensation                      miller_cap  (devices: c1_compensation)
     second_stage                      common_source_nmos  (devices: mn1_second_stage, mp1_second_stage)

   Unassigned structures (55):
     ...

A netlist the parser cannot read is reported as an error, with the parser's
reason, and the command exits with status 1.

Options
~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 35 45 20

   * - Argument / Flag
     - Description
     - Default
   * - ``NETLIST``
     - Path to the flat SPICE netlist file
     - (required)
   * - ``--topology NAME``
     - Topology name for named-slot FBR assignment; omit for topology-free
       grouped output
     - (topology-free)

Sizer (SZ)
----------

``circuitgenome size`` sizes the transistors in a flat SPICE netlist to meet a
set of DC performance specifications.  It needs the topology name (for FBR slot
assignment) and a YAML spec file.  It sizes op-amps: it starts from the
recognizer, which knows no LDO, comparator, VCO, filter, bandgap, charge
pump or sample-and-hold yet, so ``size``,
``optimize`` and ``recognize`` refuse their templates and point to
``design --topology``.

.. code-block:: bash

   # Quick: size a 2-stage single-ended netlist against a generic-tech spec
   circuitgenome size \
     circuits/two_stage_opamp_single_ended/circuit_0001_flat.ckt \
     --topology two_stage_opamp_single_ended \
     --spec examples/two_stage_se_specs/spec_generic.yaml

Sample output (``generic`` tech — square-law analytical path):

.. code-block:: text

   Netlist: circuit_0001_flat.ckt  |  Topology: two_stage_opamp_single_ended
   Tech: generic_parameterized

   Solver: OPTIMAL
   ⚠ second-stage gm requirement exceeds the weak-inversion ceiling — increase second_stage_current_ratio/ibias or relax gain.

   Transistor sizing:
     m1_input_pair      W=3.000µm   L=1.000µm  IDS=5.00µA    VGS=-0.692V  VDS_sat=0.192V
     ...
     mp1_second_stage   W=20.000µm  L=1.000µm  IDS=100.00µA  VGS=-0.833V  VDS_sat=0.333V
     c1_compensation    C=1.43pF
     r1_load            R=130.00kΩ

   Feasibility: MARGINAL — biases, but does not meet spec (see ⚠ above)

   Performance metrics:
     Open-loop gain     59.17 dB   [spec ≥ 80.00 dB]    margin -20.83 dB   ✗
     GBW                2.71 MHz   [spec ≥ 2.50 MHz]    margin +0.21 MHz   ✓
     Phase margin       79.61 °    [spec ≥ 60.00 °]     margin +19.61 °    ✓
     Slew rate          3.50 V/µs  [spec ≥ 3.50 V/µs]   margin +0.00 V/µs  ✓
     Quiescent power    0.65 mW    [spec ≤ 1.00 mW]     margin +0.35 mW    ✓
     CMRR               40.10 dB
     PSRR+              35.59 dB

The verdict line is **FEASIBLE**, **MARGINAL** (biases but misses a spec — failing
rows are marked ``✗``, as the gain row is here), or **INFEASIBLE** (bias point
cannot be established — the metrics table is suppressed).  For the ``generic`` tech
the metrics are the square-law analytical estimates.

Options
~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 35 45 20

   * - Argument / Flag
     - Description
     - Default
   * - ``NETLIST``
     - Path to the flat SPICE netlist file
     - (required)
   * - ``--topology NAME``
     - Topology name (used for FBR slot assignment)
     - (required)
   * - ``--spec PATH``
     - Path to the YAML performance specification file
     - (required)
   * - ``--tech NAME``
     - Built-in config name or path to a technology YAML
     - ``generic``
   * - ``--simulate``
     - Cross-check the sized circuit in ngspice (analytical vs SPICE). Redundant
       for PTM, whose metrics are already ngspice-measured.
     - off
   * - ``--time-limit S``
     - CP-SAT solver time limit, seconds (square-law path only)
     - ``30``

``--tech`` accepts either a path to a technology YAML or the short name of a
built-in config: ``generic`` (default); ``ptm45`` (ASU Predictive Technology
Model 45 nm planar-bulk node); ``gf180mcu`` (GlobalFoundries GF180MCU 180 nm
open PDK, 3.3 V core); or ``sky130`` (SkyWater SKY130 130 nm open PDK, 1.8 V
core).  See *Supported technologies* on the
:doc:`Sizer (SZ) module page </modules/sizer>` for details and how to add a node
with ``scripts/extract_tech.py``.

.. code-block:: bash

   circuitgenome size circuit_0001_flat.ckt \
     --topology two_stage_opamp_single_ended \
     --spec examples/two_stage_se_specs/spec_ptm45.yaml --tech ptm45

PTM / foundry PDK technologies (gm/Id path)
^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^

For a PTM node or a foundry PDK the sizer uses the gm/Id pipeline (not the square-law
CP-SAT solver), and the performance section reports metrics **measured in ngspice**
(BSIM4) rather than the analytical estimates — so ngspice must be on ``PATH`` (the
command errors otherwise).  Gain, GBW, phase margin, slew rate, power, CMRR,
PSRR+ and output swing are all measured.  A metric ngspice cannot extract is
shown as ``n/a`` with ``[ngspice could not extract this metric]`` in place of
its spec.  The command above prints, for the resistor-loaded first circuit:

.. code-block:: text

   Solver: GMID

   ... (warnings, transistor sizing) ...

   Feasibility: MARGINAL — biases, but does not meet spec

   Performance metrics (ngspice / BSIM4):
     Open-loop gain     47.89 dB    [spec ≥ 60.00 dB]    margin -12.11 dB   ✗
     GBW                11.61 MHz   [spec ≥ 2.50 MHz]    margin +9.11 MHz   ✓
     Phase margin       77.75 °     [spec ≥ 59.00 °]     margin +18.75 °    ✓
     Slew rate          4.65 V/µs   [spec ≥ 0.50 V/µs]   margin +4.15 V/µs  ✓
     Quiescent power    0.07 mW     [spec ≤ 0.50 mW]     margin +0.43 mW    ✓
     CMRR               20.69 dB
     PSRR+              20.59 dB
     Output swing max   0.90 V      [spec ≥ 0.80 V]      margin +0.10 V     ✓
     Output swing min   0.03 V      [spec ≤ 0.10 V]      margin +0.07 V     ✓

A PTM/SPICE-model node *without* a characterized gm/Id LUT is rejected with
``UnsupportedTechError`` (the square-law numbers are not valid there).

**Foundry PDKs and process corners.**  ``--tech gf180mcu`` selects the GF180MCU
open PDK: its devices are PDK **subcircuits** (``nmos_3p3``/``pmos_3p3``) and a
process corner is selected with ``.lib "<file>" <corner>``.  Sizing is done at the
nominal (``typical``) corner; after the typical-corner metrics the CLI re-measures
the sized design across ``{typical, ss, ff, sf, fs}`` and prints a
corner-verification table (sizing itself stays at ``typical``).  The same
circuit against ``examples/two_stage_se_specs/spec_gf180.yaml``:

.. code-block:: text

   Feasibility: MARGINAL — biases, but does not meet spec

   Performance metrics (ngspice / BSIM4):
     Open-loop gain     52.34 dB   [spec ≥ 60.00 dB]   margin -7.66 dB    ✗
     GBW                3.41 MHz   [spec ≥ 2.00 MHz]   margin +1.41 MHz   ✓
     ...

   Corner verification (re-measured; sized at typical):
     metric             typical        ss        ff        sf        fs
     Gain (dB)            52.34     51.87     52.66     52.71     51.90
     GBW (MHz)             3.41      3.23      3.55      3.54      3.26
     PM (deg)             81.81     82.07     81.70     81.36     82.28
     Slew (V/µs)           6.37      7.05      5.48      6.97      5.70
     Power (mW)            0.38      0.37      0.38      0.38      0.38
     CMRR (dB)            39.15     35.31     40.49     40.53     37.54
     PSRR+ (dB)           34.99     31.98     36.47     35.34     34.32
     Swing hi (V)          3.20      3.21      3.11      3.22      3.13
     Swing lo (V)          0.07      0.07      0.07      0.07      0.07

Designer (DES)
--------------

``circuitgenome design`` runs the full flow — synthesize → size → SPICE-verify →
export — against a target spec, keeping only the designs whose ngspice-measured
metrics meet it.  It needs a technology with a gm/Id LUT (default ``gf180mcu``),
so ngspice must be on ``PATH``.

.. code-block:: bash

   # Quick: design 2-stage single-ended op-amps for a GF180MCU spec,
   # evaluating up to 100 candidates across 4 worker processes
   circuitgenome design \
     --topology two_stage_opamp_single_ended \
     --spec examples/two_stage_se_specs/spec_gf180.yaml \
     --output-dir designs/ --limit 100 --workers 4

   # Design every topology template
   circuitgenome design --all \
     --spec examples/gf180_difficulty_specs/spec_01_easy.yaml \
     --output-dir designs/

   # Re-size a circuit that misses the spec at corrected targets,
   # up to three times, before rejecting it
   circuitgenome design \
     --topology two_stage_opamp_single_ended \
     --spec examples/two_stage_se_specs/spec_gf180.yaml \
     --output-dir designs/ --limit 50 --retarget-rounds 3

   # Then search the sizer's design knobs of a circuit that still misses,
   # spending up to 10 bench sets on it, the recommended budget
   # (needs circuitgenome[optimize])
   circuitgenome design \
     --topology two_stage_opamp_single_ended \
     --spec examples/two_stage_se_specs/spec_gf180.yaml \
     --output-dir designs/ --limit 50 --retarget-rounds 3 \
     --knob-search-budget 10

   # LDOs instead of op-amps: every LDO template, to an LDO spec
   circuitgenome design --all --type ldo --spec ldo_spec.yaml --output-dir ldos/

   # ... re-sizing an LDO that misses the spec, up to three times, then
   # searching its design knobs
   circuitgenome design --all --type ldo --spec ldo_spec.yaml --output-dir ldos/ \
       --retarget-rounds 3 --knob-search-budget 10

   # Capacitor-less LDOs: the same run, to a spec with only 100 pF on the output
   circuitgenome design --all --type ldo \
       --spec examples/ldo_specs/spec_gf180_capless.yaml --output-dir capless_ldos/

   # StrongARM and double-tail comparators, to a comparator spec
   circuitgenome design --all --type comparator --spec comparator_spec.yaml \
       --output-dir comparators/

   # Ring VCOs, to a VCO spec
   circuitgenome design --all --type vco --spec vco_spec.yaml --output-dir vcos/

   # Active filters, to a filter spec: the low-pass templates to a low-pass
   # spec, the high-pass ones to a spec whose response is highpass
   circuitgenome design --all --type filter --spec examples/filter_specs/spec_gf180.yaml \
       --output-dir filters/
   circuitgenome design --all --type filter \
       --spec examples/filter_specs/spec_gf180_highpass.yaml --output-dir highpass_filters/

   # Bandgap references, to a bandgap spec
   circuitgenome design --all --type bandgap --spec examples/bandgap_specs/spec_gf180.yaml \
       --output-dir bandgaps/

   # Charge pumps, to a charge pump spec
   circuitgenome design --all --type charge_pump \
       --spec examples/charge_pump_specs/spec_gf180.yaml --output-dir charge_pumps/

   # Sample-and-holds, to a sample-and-hold spec
   circuitgenome design --all --type sample_hold \
       --spec examples/sample_hold_specs/spec_gf180.yaml --output-dir sample_holds/

The surviving sized netlists and a ``report.json`` (per-template statistics and
the best design points) are written to the output directory.  With
``--retarget-rounds``, the summary also says how many of the accepted circuits
were accepted only after retargeting
(:doc:`../theory/retarget_loop`), and with ``--knob-search-budget``, how many
only after the knob search (:doc:`../theory/knob_search`).

Options
~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 30 50 20

   * - Flag
     - Description
     - Default
   * - ``--topology NAME`` / ``--all``
     - Design one template by name, or every template of ``--type`` —
       exactly one is required
     - (required)
   * - ``--type opamp|ldo|comparator|vco|filter|bandgap|charge_pump|sample_hold``
     - With ``--all``, the circuit type to design; with ``--topology``, read
       from the template and only checked.  An LDO, comparator, VCO, filter,
       bandgap, charge pump or sample-and-hold run takes its own spec; of the
       seven only an LDO run has a retarget loop and a knob search
       (:doc:`../modules/designer`, *Designing LDOs*, *Designing comparators*,
       *Designing VCOs*, *Designing active filters*, *Designing bandgap
       references*, *Designing charge pumps*, *Designing sample-and-holds*)
     - ``opamp``
   * - ``--spec PATH``
     - Path to the YAML performance specification file
     - (required)
   * - ``--output-dir PATH`` / ``-o``
     - Directory for the sized netlists and ``report.json``
     - (required)
   * - ``--tech NAME``
     - Technology config or built-in name (must carry a gm/Id LUT)
     - ``gf180mcu``
   * - ``--limit N``
     - Evaluate at most N circuits per template
     - exhaustive
   * - ``--workers N``
     - Parallel worker processes
     - ``1``
   * - ``--include-infeasible``
     - Also evaluate ``bias_infeasible`` variants (design-space exploration;
       expected to be rejected at the DC bias gate)
     - off
   * - ``--retarget-rounds N``
     - Re-size a simulated circuit that missed only targets the sizer steers
       on, at targets moved by the measured shortfall, up to N times; for
       op-amps and LDOs
     - ``0`` (off)
   * - ``--knob-search-budget N``
     - Search the sizer's design knobs of a simulated circuit that still
       misses the spec, spending up to N bench sets on it, its first sizing's
       included; for op-amps and LDOs; 10 is recommended
       (:doc:`../theory/knob_search`); needs
       ``pip install 'circuitgenome[optimize]'``
     - ``0`` (off)

Single-circuit mode (OPT)
-------------------------

``circuitgenome optimize`` takes one circuit you have chosen and searches its
design knobs (channel lengths, gm/Id values, stage current ratios) with
CMA-ES for its best design, measuring every knob setting it tries in
ngspice.  The spec is a hard constraint: a design that meets it always beats
one that misses it, and among designs that meet it, ``--objective`` decides.
It needs a technology with a gm/Id LUT, ngspice on ``PATH``, and
``pip install 'circuitgenome[optimize]'``.  :doc:`../theory/single_circuit_mode`
explains how it ranks designs and when it stops.

.. code-block:: bash

   # Write the circuits of a template, then find circuit 26's most robust design,
   # measuring each generation's points in 10 processes
   circuitgenome synthesize --topology two_stage_opamp_single_ended --output-dir circuits/
   circuitgenome optimize circuits/two_stage_opamp_single_ended/circuit_0026_flat.ckt \
     --topology two_stage_opamp_single_ended \
     --spec spec.yaml --output-dir best/ --workers 10

   # Its lowest-power design that still meets the spec, on a smaller budget
   circuitgenome optimize circuits/two_stage_opamp_single_ended/circuit_0026_flat.ckt \
     --topology two_stage_opamp_single_ended \
     --spec spec.yaml --output-dir best_power/ --objective lowest_power --budget 100

It prints a line per generation, then the best point against the spec and
the knobs it moved from their defaults.  On circuit 26 against a hard GF180
spec, where its default sizing draws too much power, a run found a design
that meets the spec in its third generation and spent the rest of the budget
making it more robust:

.. code-block:: text

   circuit_0026 (two_stage_opamp_single_ended, gf180mcu_3v3): 11 knobs, 11 points per generation, objective most_robust, budget 300 bench sets, seed 0
     start: misses the spec, worst margin -11.4% (power_w)
     generation   1:   11 bench sets, best so far: misses the spec, worst margin -2.8% (power_w)
     generation   2:   20 bench sets, best so far: misses the spec, worst margin -0.3% (power_w)
     generation   3:   30 bench sets, best so far: meets the spec, worst margin +0.7%
     ...
     generation  37:  299 bench sets, best so far: meets the spec, worst margin +1.8%

   Stopped (budget): 299 bench sets, 402 points; stopped before their bench: 63 .op failed, 29 not bias-feasible, 11 analytic gain gate
   Best point: #292 (generation 27), meets the spec, worst margin +1.8%
     Open-loop gain         122.11 dB       [spec ≥ 92.00 dB]     +32.7% ✓
     GBW                    7.21 MHz        [spec ≥ 5.00 MHz]     +44.2% ✓
     Phase margin           81.29 °         [spec ≥ 66.00 °]      +23.2% ✓
     Slew rate              3.62 V/µs       [spec ≥ 0.60 V/µs]    +502.9% ✓
     Quiescent power        0.59 mW         [spec ≤ 0.60 mW]      +1.8% ✓
     CMRR                   84.11 dB
     PSRR+                  96.16 dB
     Output swing max       3.30 V          [spec ≥ 2.95 V]       +11.8% ✓
     Output swing min       0.00 V          [spec ≤ 0.35 V]       +99.7% ✓
     knobs moved: input_stage.l_mult 2 → 1.263, ..., second_stage_current_ratio 2 → 1.002

   Best sized netlist + trace written to best/

The output directory gets the best point's sized netlist,
``<name>_sized.ckt`` (with ``<name>_sized.<tech>.spice`` on a foundry PDK, as
``design`` writes them), and ``<name>_trace.json``: the run's settings, why it
stopped, and every point it tried with its knob values, status, metrics,
margins and the number CMA-ES was given.  ``<name>`` is the netlist file's
name without its extension, ``circuit_0026_flat`` above.  When no point meets
the spec, the closest one is written anyway and the last line says so; the
command still exits 0, as ``design`` does.

Options
~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 30 50 20

   * - Flag
     - Description
     - Default
   * - ``NETLIST``
     - The circuit's flat, unsized SPICE netlist (e.g. from ``synthesize``)
     - (required)
   * - ``--topology NAME``
     - The topology template the circuit was built from
     - (required)
   * - ``--spec PATH``
     - Path to the YAML performance specification file; a hard constraint
     - (required)
   * - ``--output-dir PATH`` / ``-o``
     - Directory for the best sized netlist and the trace JSON
     - (required)
   * - ``--tech NAME``
     - Technology config or built-in name (must carry a gm/Id LUT)
     - ``gf180mcu``
   * - ``--objective NAME``
     - What the best design is best at, among those that meet the spec:
       ``highest_gain``, ``highest_gbw``, ``highest_phase_margin``,
       ``lowest_power`` or ``most_robust`` (the largest worst-case margin)
     - ``most_robust``
   * - ``--budget N``
     - Spend at most N bench sets, the start's included.  Points stopped
       before their bench set (by the sizer or the ``.op`` check) cost none,
       but at most N of them are tried
     - ``300``
   * - ``--workers N``
     - Parallel worker processes.  Up to the 8 to 12 points of a generation
       speed a run up; the result does not depend on it
     - ``1``
   * - ``--seed N``
     - Seed of the search; the same seed gives the same run
     - ``0``

Visualizer (VIS)
----------------

``circuitgenome visualize`` launches a Streamlit web UI for browsing topologies
and module variants.

.. code-block:: bash

   pip install circuitgenome[viz]   # one-time: the visualizer needs the viz extra
   circuitgenome visualize

See :ref:`Visualizer <overview-visualizer>` in the Overview for a screenshot and
description.
