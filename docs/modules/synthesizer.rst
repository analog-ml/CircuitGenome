Topology Synthesizer
====================

The **Topology Synthesizer (SYN)** constructs circuits from modular functional
building blocks and emits SPICE netlists.  It models a circuit as a composition
of **module slots** (for an op-amp: input pair, load, tail current, bias,
compensation, amplification/output stage); each slot is filled by a concrete
**module variant**, and
:func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits`
iterates over every valid combination, wiring them together according to a
**topology template**.  Cross-slot *compatibility filters* prune combinations
that are non-functional or electrically invalid, so the enumeration yields only
structurally sound circuits — thousands of them, for dataset generation, design
exploration, or topology studies.

It builds eight circuit types (:ref:`overview-circuit-types`).  The op-amp
comes first on this page and takes most of it: it has the most slots, and the
other types reuse its blocks, its templates and its rules.  Each other type
then has a section of its own, on what it adds: `LDO circuits`_,
`Comparator circuits`_, `VCO circuits`_, `Active filter circuits`_,
`Bandgap reference circuits`_, `Charge pump circuits`_ and
`Sample-and-hold circuits`_.

The :doc:`../overview` gives the higher-level tour — the module summary, the
category figures, and the supported-template list with per-template circuit
counts.  This page holds the full detail: the complete variant catalogue, how
the topology templates wire those modules into circuits, the demand-driven bias
construction, the enumeration and compatibility analysis, the SPICE output
formats, and the section on each circuit type.

Entry points
------------

- :func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits` — generate
  every valid circuit for a topology template.
- :func:`~circuitgenome.synthesizer.synthesizer.synthesize` — generate every
  circuit of one circuit type (op-amps by default; ``circuit_type="ldo"``
  picks another).
- :func:`~circuitgenome.synthesizer.synthesizer.build_circuit` — build a single
  circuit from an explicit variant map.
- :func:`~circuitgenome.synthesizer.netlist.to_flat_spice` /
  :func:`~circuitgenome.synthesizer.netlist.to_hierarchical_spice` — export a
  :class:`~circuitgenome.synthesizer.models.SynthesizedCircuit` to SPICE.

Module categories
-----------------

.. role:: strike

Counts are shown as ``active + parked`` (the ``+ parked`` term is omitted where
there are none); parked variants are struck through and carry a symbol
explained below the table.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Category
     - Variants
   * - Input pair (4 + 1)
     - | PMOS differential pair
       | NMOS differential pair
       | PMOS with source degeneration
       | NMOS with source degeneration
       | :strike:`Inverter-based` †
   * - Load (13 + 1)
     - | Resistor (VDD-side)
       | Resistor (GND-side)
       | PMOS active (current mirror)
       | NMOS active (current mirror)
       | PMOS current source
       | NMOS current source
       | Folded cascode, NMOS-input, single-output
       | Folded cascode, PMOS-input, single-output
       | Folded cascode, NMOS-input, differential-output
       | Folded cascode, PMOS-input, differential-output
       | Telescopic cascode (PMOS), self-biased
       | :strike:`Telescopic cascode (NMOS), self-biased` ¶
       | Telescopic cascode (PMOS), wide-swing / Sooch
       | Telescopic cascode (NMOS), wide-swing / Sooch
   * - Tail current (6 + 2)
     - | Current mirror (PMOS)
       | Current mirror (NMOS)
       | Cascode current mirror (PMOS)
       | Cascode current mirror (NMOS)
       | Resistor (VDD-side)
       | Resistor (GND-side)
       | :strike:`Stacked-diode cascode mirror (PMOS)` ‡
       | :strike:`Stacked-diode cascode mirror (NMOS)` ‡
   * - CMFB (4)
     - | Resistive-sense amp, PMOS-mirror output
       | Resistive-sense amp, NMOS-mirror output
       | Differential-difference amplifier (DDA), PMOS-mirror output
       | Differential-difference amplifier (DDA), NMOS-mirror output
   * - Compensation (3)
     - | Miller capacitor
       | Miller cap with nulling resistor
       | Indirect compensation
   * - Amplification stage (6 + 1)
     - | Common-source (NMOS)
       | Common-source (PMOS)
       | Cascoded common-source (NMOS)
       | Cascoded common-source (PMOS)
       | Non-inverting current-mirror (NMOS-input)
       | Non-inverting current-mirror (PMOS-input)
       | :strike:`Differential OTA` §
   * - Output stage (2)
     - | Common-drain follower (PMOS)
       | Common-drain follower (NMOS)

Parked variants are excluded from the default enumeration but can be opted back
in with ``config={"include_unsupported": True}`` or
``config={"include_infeasible": True}`` (CLI ``--include-infeasible``):

| **†** ``inverter_based_input`` — ``unsupported`` (issue #113): self-biased, so
  its quiescent current is set by W/L at the wiring-pinned gate voltage, not by
  ``spec.ibias``, and the gm/Id sizer has no fixed-Vgs path for it.
| **‡** ``stacked_cascode_current_mirror_tail_{pmos,nmos}`` — ``bias_infeasible``
  (issue #111): the output cascode's source sits a full ``|Vgs|`` from the rail,
  needing ``|Vgs|+Vdsat`` (~1.3 V at gf180) of tail compliance the default
  low-voltage spec class cannot provide. The wiring is valid; only the DC bias
  fails.
| **§** ``differential_ota_second_stage`` — ``unsupported`` (issue #114): despite
  the name it is two cascaded common-source stages, so its ``in`` → ``out``
  composite is non-inverting (Miller compensation around it is positive
  feedback), and its internal node is a second in-band pole the single-gm2
  sizer cannot model.
| **¶** ``telescopic_cascode_load_nmos`` — ``bias_infeasible`` (issue #189): its
  self-biased PMOS cascode stack fixes the level of the internal cascode node,
  which leaves the NMOS cascode on the input side too little ``Vds`` and puts
  it in triode. ``telescopic_cascode_load_wideswing_nmos``, whose cascode
  level is tunable, is the feasible equivalent.

.. admonition:: Bias generation — constructed, not enumerated
   :class: important

   The ``bias_generation`` slot carries **no enumerated variants**: it is
   *constructed* per combination from what the other slots consume on each bias
   rail — an NMOS master reference on ``ibias`` plus one typed leg per consumed
   rail.  `Demand-driven bias construction`_ below lists which slot each of
   the 13 rails feeds.

Topology templates
------------------

A **topology template** is a wiring blueprint.  It declares the **slots** a
circuit needs — each slot bound to a module *category* under a local *slot
name* — plus a list of **connections**: ``{slot, port, net}`` rules that attach
each module's canonical ports to global nets.  ``enumerate_circuits`` fills
every slot with each compatible variant of its category and stamps the *same*
connection list onto all of them, so one template over *N* variant
combinations yields *N* circuits with identical net structure.  The 13
templates live in ``config/opamp_topologies.yaml``.  The :doc:`Overview
<../overview>` lists every supported template name with its per-template
circuit count.

Signal-flow wiring
~~~~~~~~~~~~~~~~~~~

Every template threads the same trunk from the differential input to the
output; the bias network and (for differential-output loads) the CMFB loop
hang off it as side structures:

.. code-block:: text

   in1/in2 ─▶ input_pair ─▶ load ─▶ [amplification_stage] ─▶ [output_stage] ─▶ out
                  │            │             │                      │
              net_tail   net_loadout*    net_ampout           (final output)
                  │
             tail_current

   bias_generation ─▶ net_bias1..13  (feeds load / stages / tail)
   cmfb ─▶ load.bias_cmfb            (differential-output loads only)

- The **input_pair** converts the differential input into a current, sunk by
  the **tail_current** source on ``net_tail``.
- The **load** turns that current back into a voltage on the first-stage
  output node(s) — a single node in single-ended templates,
  ``net_loadout1``/``net_loadout2`` in fully-differential ones.
- Gain stages follow as needed: a two-stage template adds one
  **amplification_stage** (gm2); a three-stage template adds a second (gm3).
- **compensation** capacitors wrap the gain stage(s) for Miller pole-splitting
  (the nesting differs per scheme — see `Three-stage compensation schemes`_).
- **bias_generation** is the one slot *not* wired variant-by-variant: it is
  constructed per combination and drives the ``net_bias*`` rails (see
  `Demand-driven bias construction`_).
- **cmfb** senses the differential output and drives ``load.bias_cmfb``, present
  only when the load is a differential-output cascode.

Two families of template share this trunk: **plain** and **buffered**.

Plain templates
~~~~~~~~~~~~~~~~

The plain templates take the trunk as far as the gain path goes and tap the
output directly off the last gain stage:

- ``one_stage_opamp`` — input_pair + load + tail only; the load's output node
  *is* the output.
- ``two_stage_opamp_{single_ended,fully_differential}`` — add one gm2
  amplification stage and a Miller compensation capacitor.
- ``three_stage_opamp_{nmc,rnmc}_{single_ended,fully_differential}`` — add
  gm2 + gm3 and two compensation capacitors (nested per scheme).

Fully-differential templates duplicate the per-path slots (``comp_p``/
``comp_n``, ``second_stage_p``/``_n``) and add the ``cmfb`` slot.

Buffered templates
~~~~~~~~~~~~~~~~~~~

A **buffered** template is a plain template with a source-follower
**output_stage** slot inserted after the last gain stage (issue #125, PR #134).
The gain stage now drives an internal node ``net_ampout`` instead of the
output, the follower drives the final output, and the Miller compensation is
re-pointed to ``net_ampout`` so it still wraps the *gain* stage, not the
follower.

The design choice worth calling out: a source follower is a **unity-gain
buffer** (A ≈ 1), added for output drive strength and low output impedance, not
for gain.  The sizer's stage taxonomy deliberately keeps ``output_stage`` slots
out of the gain product, so a buffered circuit reports the **same** ``gain_db``
as its unbuffered sibling — buffering changes what the output can drive, not the
small-signal gain figure.  The six buffered templates enumerate alongside their
plain counterparts and reuse every compatibility filter unchanged.

Buffering does cost **output swing**: the follower's output sits one ``|Vgs|``
above (PMOS) or below (NMOS) the node driving it, so one edge of the swing ends
roughly a threshold voltage short of its rail.  The sizer models that level
shift and rejects buffered sizings whose swing spec it rules out (see
:doc:`../theory/sizing_flow`, *Output swing*).

Three-stage compensation schemes
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The 3-stage templates reuse the existing ``amplification_stage`` modules for
the second (gm2) and third (gm3) gain stages, and the existing
``compensation`` modules for the two Miller capacitors Cm1/Cm2. The NMC
scheme additionally needs a **non-inverting gm2**, because Cm1 wraps the
gm2+gm3 cascade and pole-splitting Miller feedback is negative only around
an inverting chain — with an inverting gm3, gm2 must be non-inverting. That
role is filled by the ``noninverting_stage_{nmos,pmos}`` variants (issue
#139).

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Scheme
     - Cm1 / Cm2 connections
   * - Nested Miller (NMC)
     - - Cm1 spans gm2+gm3 — gm1's output → final output (the outer loop).
       - Cm2 spans gm3 only — gm2's output → final output (the inner loop).
       - Both capacitors return to the final output node.
   * - Reversed Nested Miller (RNMC)
     - - Cm1 spans gm2+gm3 — gm1's output → final output (the outer loop,
         same as NMC).
       - Cm2 spans gm2 only — gm1's output → gm2's output (the inner loop,
         "reversed" onto gm2 instead of returning to the final output).
       - Both capacitors start at gm1's output; gm2 inverts and gm3 does
         not, so gm3 is a ``noninverting_stage_*`` variant.

       Cm2 never loads the output node, which keeps the output pole high.

.. _synthesizer-cascoded-stage:

The cascoded common-source stage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

``cascode_common_source_{nmos,pmos}`` (issue #544) is a common-source stage
with a **cascode** on each of its two devices: a second transistor, gated
from a bias rail, between the device and the stage's output.

.. literalinclude:: ../../circuitgenome/synthesizer/config/opamp_modules.yaml
   :language: yaml
   :start-at: - name: cascode_common_source_nmos
   :end-before: - name: cascode_common_source_pmos

A cascode holds the voltage across the device under it almost still, so
that device's current barely follows the output voltage.  Seen from the
output, each side's resistance is multiplied by the cascode's own gain, and
the stage's gain rises with it: by 13 to 25 dB over ``common_source_*`` on
GF180, as the sizer sizes it.  The cost is output swing: to keep that gain,
each side needs two devices saturated, about 0.2 V more per side.

The signal enters the amplifying device's gate and leaves through the
cascode, source to drain.  That hop does not invert, so the stage inverts
once, like the plain one, and it fits wherever a plain common-source stage
does: the second stage of a two-stage op-amp, the second stage under
reversed nested Miller and the third under nested Miller
(:ref:`compat-compensation`).  That doubles every two- and three-stage
template.

Its two cascode gates need bias levels of their own: ``bias_casc`` for the
amplifying device's cascode and ``bias_casc_load`` for the load's.  The
templates wire them to rails 10 and 11 for a second stage and 12 and 13 for
a third (`Demand-driven bias construction`_); both halves of a
fully-differential stage share them.

An LDO's two-stage error amplifier takes the stage too (issue #548), since
it is the two-stage op-amp.

Modular interface contract
~~~~~~~~~~~~~~~~~~~~~~~~~~~

Each module category defines a **canonical port signature** shared by all its
variants.  The topology template wires ports to global nets by name; the
internal device structure is invisible to the template.

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - Category
     - Canonical ports
   * - ``input_pair``
     - - ``in1`` / ``in2`` — differential signal inputs.
       - ``out1`` / ``out2`` — differential drain outputs (drive the load's
         folding nodes).
       - ``tail`` — shared source node, sunk by ``tail_current``.
       - ``vdd`` / ``gnd`` — supply rails.
   * - ``load``
     - - ``in1`` / ``in2`` — folding nodes, driven by
         ``input_pair.out1``/``out2``.
       - ``out1`` / ``out2`` — differential output nodes; wired to dedicated
         ``net_loadout1``/``net_loadout2`` in ``fully_differential`` topologies
         (distinct cascode-output devices), or merged back onto ``in1``/``in2``
         via ``alias_of`` for simple resistor/active/current-source loads.
       - ``out`` — single output node; mandatory only for single-output
         cascode loads (wired to the stage's single output node in
         ``single_ended`` topologies), optional/unused otherwise.
       - ``bias1`` / ``bias2`` / ``bias3`` / ``bias_cmfb`` — optional bias
         inputs; each variant declares only as many as it needs.
       - ``vdd`` / ``gnd`` — supply rails.

       Whichever of ``out``/``out1``/``out2`` is mandatory is declared via
       ``output_cardinality: "single" | "differential" | None``, checked
       against the topology's ``output_type`` by the output-cardinality
       compatibility filter.
   * - ``tail_current``
     - - ``out`` — tail node, sources/sinks the input pair's tail current.
       - ``bias`` — mirror bias; current-mirror / cascode-current-mirror
         variants wire it to ``net_bias7``, resistor-tail variants declare it
         ``optional`` and leave it unconnected.
       - ``bias_casc`` — wide-swing cascode-gate level (cascode-current-mirror
         variants only), wired to ``net_bias8``.
       - ``vdd`` / ``gnd`` — supply rails.
   * - ``bias_generation``
     - - ``ibias`` — external master reference current.
       - ``out1``..``out13`` — bias rails, consumed rails only;
         `Demand-driven bias construction`_ lists which port each one feeds.
       - ``vdd`` / ``gnd`` — supply rails.

       The variant is constructed per combination by
       :func:`~circuitgenome.synthesizer.bias_construction.construct_bias_generation`,
       with one typed leg per consumed rail.
   * - ``cmfb``
     - - ``in1`` / ``in2`` — differential sense inputs, wired to
         ``net_loadout1``/``net_loadout2`` (the ``load``'s cascode-output
         nodes).
       - ``vref`` — common-mode reference, wired to the external ``vcm_ref``
         port.
       - ``bias`` — tail-current bias, reuses ``net_bias4`` from
         ``bias_generation.out4``.
       - ``out`` — drives ``load.bias_cmfb`` via ``net_cmfb_out``.
       - ``vdd`` / ``gnd`` — supply rails.

       Two amps — ``resistive_sense_cmfb_*`` (resistive averager + pair)
       and ``dda_cmfb_*`` (differential-difference amplifier) — each in a
       ``*_pmos_mirror`` and ``*_nmos_mirror`` form: ``out`` is a
       diode-connected device that current-mirrors into the load's
       CMFB-gated devices (a low-gain CMFB whose loop crosses near GBW,
       issue #208), so its type must match theirs. Present only when
       ``load``'s ``output_cardinality`` is ``"differential"`` (see "CMFB
       compatibility filter" below); otherwise pruned to an empty placeholder
       and ``vcm_ref`` is dropped from ``external_ports`` (issue #18).
   * - ``compensation``
     - - ``in`` — stage-input side of the Miller capacitor.
       - ``out`` — stage-output side of the Miller capacitor.
   * - ``amplification_stage``
     - - ``in`` — stage input (gate of the signal device).
       - ``out`` — stage output.
       - ``bias`` — bias rail for the stage's current source.
       - ``bias_casc`` / ``bias_casc_load`` — the cascode gates of a
         cascoded stage (:ref:`synthesizer-cascoded-stage`); the other
         variants do not have these ports.
       - ``vdd`` / ``gnd`` — supply rails.

Supply ports (``vdd``, ``gnd``) are automatically connected to the global
rails ``vdd!`` / ``gnd!`` unless explicitly overridden in the topology
template.

Naming convention
~~~~~~~~~~~~~~~~~~

Every template name follows one grammar (PR #143):

.. code-block:: text

   <stages>_stage_opamp[_<comp>][_buffered]_<output>

- ``<stages>`` — ``one`` / ``two`` / ``three``, the number of gain stages.
- ``_stage_opamp`` — the literal token every template carries.
- ``<comp>`` — compensation scheme, present only on 3-stage templates:
  ``nmc`` (nested Miller) or ``rnmc`` (reversed nested Miller).
- ``_buffered`` — present iff the template has a source-follower
  ``output_stage`` (see `Buffered templates`_).
- ``<output>`` — the terminal token, ``single_ended`` or
  ``fully_differential``.

So ``three_stage_opamp_rnmc_buffered_fully_differential`` reads as *3 gain
stages, RNMC compensation, output buffer, differential output*.  The one
exception is ``one_stage_opamp``: with a single stage there is no compensation
and no buffer, and it is inherently single-ended, so it drops the trailing
``<output>`` token entirely.

Enumeration and compatibility
-----------------------------

The ``*_buffered_*`` templates add a source-follower ``output_stage`` after the
amplification stage (`Buffered templates`_ above); they run through every filter
below unchanged, so their combination counts follow directly from the plain
templates' (see the note at the end of this section).

``enumerate_circuits`` aims to emit only circuits worth sizing — ones that both
**build into a valid netlist** and can **plausibly close their DC bias**.  A few
variants are structurally valid but fail one of those; rather than delete them
(the recognizer and design-space exploration still want them) they stay in the
library under a **reason tag** that keeps them out of the default pool but can
be opted back in:

.. list-table::
   :header-rows: 1
   :widths: 22 48 30

   * - Tag
     - Marks a variant that…
     - Opt back in with
   * - ``unsupported``
     - builds, but the sizer has no valid path for it (self-biased or
       mis-modeled)
     - ``config={"include_unsupported": True}``
   * - ``bias_infeasible``
     - is functionally correct, but its DC bias will not close under the default
       low-voltage spec class
     - ``config={"include_infeasible": True}`` (CLI ``--include-infeasible``)

**Inverter-based input pair** (``inverter_based_input``, ``unsupported``, issue
#113) — self-biased: its quiescent current is set by W/L at the Vcm-pinned gate
voltage, not by ``spec.ibias``, and the gm/Id sizer has no fixed-Vgs path for
it.

**Differential-OTA second stage** (``differential_ota_second_stage``,
``unsupported``, issue #114) — despite its name it is two cascaded common-source
stages, so its ``in`` → ``out`` composite is *non-inverting*: Miller-family
compensation around it is positive feedback (a right-half-plane response whose
gain/GBW/PM cannot be measured), and its internal ``d1`` node is a second
in-band pole the sizer's single-gm2 model cannot see.  The non-inverting gm2
role that NMC needs is filled instead by the enumerable
``noninverting_stage_{nmos,pmos}`` (issue #139; see the ‖ filter below).

**Stacked-diode cascode tails** (``stacked_cascode_current_mirror_tail_*``,
``bias_infeasible``, issue #111) — the output cascode's source sits a full
``|Vgs|`` from the rail, so the tail needs ``|Vgs|+Vdsat`` (~1.3 V at gf180) of
compliance versus the wide-swing ``cascode_current_mirror_tail_*``'s
``2·Vdsat`` (~0.35 V).  The netlist is valid and sizes normally — it is simply
predicted to fail the DC bias gate, which is exactly the correct-but-infeasible
mutation seed design-space exploration wants.

**Self-biased NMOS telescopic load** (``telescopic_cascode_load_nmos``,
``bias_infeasible``, issue #189) — its stacked-diode PMOS cascode pins the
internal cascode node at a fixed level with no tunable rail, which leaves the
input-side NMOS cascode too little ``Vds`` to saturate at gf180.  The
wide-swing ``telescopic_cascode_load_wideswing_nmos``, whose cascodes are gated
from a bias rail, is the feasible equivalent.

Number of Combination Analysis
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The core first stage is one ``input_pair`` × ``load`` × ``tail_current``
combination.  Successive compatibility filters (marked with symbols and
explained below the tables) narrow the raw combinations to the structurally
valid ones:

.. list-table::
   :header-rows: 1
   :widths: 58 18 24

   * - Combinations
     - Count
     - Filter
   * - 4 ``input_pair`` × 13 ``load`` × 6 ``tail_current`` (raw)
     - 312
     - —
   * - compatible PMOS/NMOS polarities
     - 78
     - †
   * - valid for single-ended templates
     - 54
     - ‡
   * - valid for fully-differential templates
     - 48
     - ‡

The ``bias_generation`` slot adds no factor — it is constructed per combination
(see `Demand-driven bias construction`_ below), so every core combination
carries exactly one matched bias generator.  Fully-differential templates
additionally carry a **CMFB** slot: the ¶ filter keeps only the 24 core
combinations with a differential-cardinality load, each with both CMFB
variants, giving **48** effective ``load``/``cmfb`` combinations;
single-ended templates have no CMFB.  A fully-differential template also
duplicates its amplification and compensation slots — one per output path.
The †† filter makes both paths use the same amplification variant, so only
the compensation factor is squared.  Each template's circuit count then
follows from the slots it adds:

.. list-table::
   :header-rows: 1
   :widths: 46 34 20

   * - Template
     - Factors
     - Circuits
   * - ``one_stage_opamp``
     - 54 core
     - 54
   * - ``two_stage_opamp_single_ended``
     - 54 × 2 ``amplification_stage`` § × 3 ``compensation`` ‖
     - 324
   * - ``two_stage_opamp_fully_differential``
     - 48 ``load``/``cmfb`` ¶ × 2 ``amplification_stage`` § †† × (3 ``compensation`` ‖)²
     - 864
   * - ``three_stage_opamp_nmc_single_ended``
     - 54 × 1 gm2 § × 4 gm3 × 9 ``compensation`` ‖
     - 1,944
   * - ``three_stage_opamp_rnmc_single_ended``
     - 54 × 2 gm2 § × 2 gm3 × 9 ``compensation`` ‖
     - 1,944
   * - ``three_stage_opamp_{nmc,rnmc}_fully_differential``
     - 48 ``load``/``cmfb`` ¶ × 4 gm2/gm3 § †† × (9 ``compensation`` ‖)²
     - 15,552

**Compatibility filters** (section-local symbols):

| **†** :ref:`Polarity <compat-polarity>` — drops slot combinations that mix
  PMOS- and NMOS-tagged variants.
| **‡** :ref:`Output-cardinality <compat-output-cardinality>` — single-ended
  templates exclude the 24 differential-only loads (12 differential-output
  cascode + 12 ``current_source_load_*``); fully-differential templates exclude
  the 30 single-output cascode / telescopic loads. The
  :ref:`untapped-load-branch filter <compat-load-branch>` structurally
  co-guards the ``current_source_load_*`` exclusion (issue #112).
| **§** :ref:`Stage-interface <compat-stage-interface>` — the first-stage-sensing
  gain slot (gm2) is limited to the level-reachable ``amplification_stage``
  variants: the common-source stage, its cascoded form
  (:ref:`synthesizer-cascoded-stage`) and one non-inverting stage per
  input-pair polarity. (The gm3 slot in a 3-stage template keeps the
  variants of both polarities.)
| **¶** :ref:`CMFB <compat-cmfb>` — of the 48 fully-differential combinations,
  the 24 with a ``"differential"``-cardinality load keep both CMFB amps, each
  in the mirror form matching the load's gated devices (24 × 2 = 48 effective
  ``load``/``cmfb`` combinations).  The other 24 have
  no CMFB consumer, so nothing regulates their output common mode; they are
  skipped as bias-infeasible (issue #208) and return, collapsed to one CMFB
  variant each, only with ``config={"include_infeasible": True}``.
| **‖** :ref:`Compensation parity <compat-compensation>` — in the 2-stage
  template the single ``compensation`` slot wraps the second stage directly, so
  the non-inverting stage is rejected (positive feedback), leaving the two
  inverting stages per polarity, plain and cascoded. The 3-stage NMC scheme's
  nested ``Cm1`` instead *requires* a non-inverting gm2, supplied by the
  ``noninverting_stage_*`` variants (issue #139), and an inverting gm3: the
  plain or the cascoded stage, of either polarity (4).  RNMC is the mirror
  image: an inverting gm2 (2 level-reachable) and a non-inverting gm3 (2).
| **††** :ref:`Half-circuit symmetry <compat-symmetry>` — a fully-differential
  template's ``_p``/``_n`` amplification and output-stage slots must use the
  same variant; mixed halves sit at different DC levels and split the outputs
  apart (issue #208).  Compensation may still differ between the two paths.

.. note::

   ``54`` = 30 PMOS-pair + 24 NMOS-pair combinations, and ``78`` = 42 + 36:
   the NMOS pair has one load fewer, since ``telescopic_cascode_load_nmos`` is
   ``bias_infeasible`` (issue #189) and left out by default.

   A `Buffered templates`_ variant's follower ``output_stage`` slot multiplies
   the base count by its follower variants — **×2**, for single-ended (one
   follower slot) and fully-differential alike (one per output path, but both
   paths use the same follower, ††).
   Both compensation schemes stay identical, exactly as in the base templates:

   | ``two_stage_opamp_buffered_single_ended`` = 324 × 2 = **648**
   | ``two_stage_opamp_buffered_fully_differential`` = 864 × 2 = **1,728**
   | ``three_stage_opamp_{nmc,rnmc}_buffered_single_ended`` = 1,944 × 2 = **3,888**
   | ``three_stage_opamp_{nmc,rnmc}_buffered_fully_differential`` = 15,552 × 2 = **31,104**

   The full per-template table (all 13 templates) is in the
   :doc:`Overview <../overview>`.

Demand-driven bias construction
--------------------------------

The bias generator is not an enumerated module: ``enumerate_circuits``
*constructs* it per combination from what the other slots actually consume on
each of the bias rails (``out1``..``out4`` feed
``load.bias1``/``bias2``/``bias3``/``bias_cmfb``, ``out5`` feeds
``second_stage*.bias``, ``out6`` feeds ``third_stage*.bias`` or a buffered
two-stage template's ``output_stage*.bias``, ``out7`` feeds
``tail_current.bias``, ``out8`` feeds ``tail_current.bias_casc``, ``out9`` a
buffered three-stage template's ``output_stage*.bias``, ``out10``/``out11``
feed ``second_stage*.bias_casc``/``bias_casc_load`` and ``out12``/``out13``
``third_stage*.bias_casc``/``bias_casc_load``). Each rail is
independent, so the roles never share a bias voltage and are sized separately.

Rail kinds
~~~~~~~~~~

Each consumed rail is classified from its consumer's device connections into a
*kind* that fixes how the rail's bias *leg* is built:

- ``gate_vdd`` / ``gate_gnd`` -- the consumer is a MOSFET gate whose source sits
  on a supply, so the rail must hold a voltage one ``V_GS`` from that supply.
  The leg is an ``ibias``-derived mirror ending in a diode-connected device on
  the rail; that diode doubles as the *master* of its consumers, so the sizer
  sets their currents by W/L ratio rather than by matching voltages.
- ``current_source`` / ``current_sink`` -- the consumer already owns a reference
  diode (a current mirror's own tail diode), so the rail is a *current*
  interface and the leg is a bare mirror with no diode of its own. A second
  diode here would only split or fight the consumer's reference.
- ``cascode_gnd`` / ``cascode_vdd`` -- the consumer is a cascode gate (its source
  sits on an internal node), so the rail must hold its ``V_GS`` plus the
  saturation floor of the stack toward the back supply. The leg is a
  diode-connected device riding a small floor resistor (``out = V_GS + I × R``):
  the diode tracks the large, Vth-dependent ``V_GS`` over process and
  temperature, and the resistor covers the small Vdsat floor.
- ``tunable`` -- no level is structurally implied (conflicting demands on a
  shared rail), so the leg is a mirror into a resistor (``out = I_leg × R``),
  set per rail by the sizer.

The assembled variant (``constructed_bias``) always carries an NMOS master
reference on ``ibias``, adds a PMOS-side reference branch only when a leg needs
it, and emits a port and leg for consumed rails only -- an unconsumed rail
simply does not exist. Rail 4, for instance, gets a leg only when a real
``cmfb`` slot consumes it (``cmfb`` is pruned to an empty placeholder for
non-differential loads; see the :ref:`CMFB compatibility filter <compat-cmfb>`).
The leg templates live in ``config/bias_legs.yaml``; the demand analysis and
assembly in :mod:`circuitgenome.synthesizer.bias_construction`.

SPICE output formats
--------------------

**Flat** — every device inlined in one ``.subckt`` block.  Maximally
portable.

.. code-block:: spice

   .subckt circuit_0001 ibias in1 in2 out vdd! gnd!
   m1_input_pair net_diff1 in1 net_tail net_tail pmos
   m2_input_pair net_mid in2 net_tail net_tail pmos
   r1_load net_diff1 gnd! 1k
   r2_load net_mid gnd! 1k
   ...
   .ends

**Hierarchical** — one ``.subckt`` per module variant, top-level uses ``X``
instances.  Shared variants are defined only once.

.. code-block:: spice

   .subckt differential_pair_pmos in1 in2 out1 out2 tail vdd gnd
   m1 out1 in1 tail tail pmos
   m2 out2 in2 tail tail pmos
   .ends

   .subckt circuit_0001 ibias in1 in2 out vdd! gnd!
   Xinput_pair in1 in2 net_diff1 net_mid net_tail vdd! gnd! differential_pair_pmos
   ...
   .ends

.. _synthesizer-ldo:

LDO circuits
------------

The synthesizer also builds a second circuit type, the **low-dropout
regulator** (LDO): an error amplifier driving a pass device, with a feedback
network returning the divided-down output.  Ask for it with
``synthesize(circuit_type="ldo")`` or ``circuitgenome synthesize --type ldo``;
without a type the synthesizer builds op-amps exactly as before.  Each type's
files are listed in
:data:`~circuitgenome.synthesizer.loader.CIRCUIT_TYPE_FILES`.

**Modules.**  The error amplifier takes its blocks (``input_pair``, ``load``,
``tail_current``) from the op-amp's ``opamp_modules.yaml``.
``ldo_modules.yaml`` adds only the categories an LDO needs, and the loader
merges it over the op-amp's:

.. literalinclude:: ../../circuitgenome/synthesizer/config/ldo_modules.yaml
   :language: yaml
   :start-after: modules:

**Template.**  ``ldo_one_stage_ea`` embeds ``one_stage_opamp`` as its error
amplifier (:ref:`synthesizer-embeds`), so the error amplifier's devices carry
the same names (``<ref>_<slot>``) as in that op-amp, and adds ``pass_device``
and ``feedback_network``.  Its external ports are ``ibias``, ``vref``, ``vout``,
``vdd!`` and ``gnd!``: one rail, ``vdd!``, is the input supply for both the
error amplifier and the pass device.  The load current and the output
capacitor are not part of the circuit; a testbench adds them.

**Feedback sign.**  The PMOS pass device inverts: a higher gate passes less
current and lowers ``vout``.  So the loop is negative feedback only when
``fb`` drives the error amplifier's *non-inverting* input.  In
``one_stage_opamp``'s wiring that is ``in1``: ``in2``'s transistor has its
drain on the output node (directly, or through a common-gate cascode), so
``in2`` to the output is one inverting hop for every load, and ``in1``
reaches the output only through the tail or the current mirror.  The template
therefore wires ``fb`` to ``in1`` and ``vref`` to ``in2``.

**Buffered pass gate.**  ``ldo_one_stage_ea_buffered`` is the same LDO with a
source follower, an ``output_stage`` variant, between the error amplifier's
output (``net_ampout``) and the pass gate.  The follower's current source is
biased from rail 6 of the bias generator, which grows a leg for it.  Two
followers are on offer, but only the PMOS one is kept: an NMOS follower's
input sits one ``Vgs`` *above* the pass gate, which would be above ``vdd``
when the PMOS pass device is off (:ref:`compat-pass-gate`).
:doc:`../theory/ldo_sizing` explains what the buffer is for.

**Two-stage error amplifier.**  ``ldo_two_stage_ea`` embeds
``two_stage_opamp_single_ended`` instead: a second gain stage
(``second_stage``) between the first stage's output, ``net_mid``, and the
pass gate, with a ``compensation`` network across it.  The second stage
inverts once more, so the feedback sign flips: ``fb`` drives ``in2`` and
``vref`` drives ``in1``.  :ref:`ldo-two-stage-error-amp` explains how the
compensation is sized for the LDO's loop.

**Capacitor-less.**  ``ldo_one_stage_ea_capless`` is ``ldo_one_stage_ea``
with a ``compensation`` network across the pass device, from the pass gate
to ``vout``, for an output that has only a small on-chip capacitor.  The
feedback sign is unchanged.  :ref:`ldo-capless` explains how the network is
sized.

**NMOS pass device.**  ``ldo_one_stage_ea_nmos_pass`` is ``ldo_one_stage_ea``
with an NMOS source follower, a ``follower_pass_device`` variant, as the
pass device (#399).  Its drain sits on ``vin``, a sixth external port: the
input supply, apart from ``vdd!``, which then powers only the error
amplifier and the bias and may be higher.  The follower does not invert, so
``fb`` drives ``in2`` and ``vref`` drives ``in1``.  :ref:`ldo-nmos-pass`
explains why it needs the second rail.  ``ldo_two_stage_ea_nmos_pass``
(#478) puts ``ldo_two_stage_ea``'s error amplifier in front of the same
follower; its second stage inverts once more, so there ``fb`` drives
``in1``.

Every op-amp of the embedded template makes exactly one LDO, since
each pass-device category and ``feedback_network`` hold one variant each and
one follower fits; the capacitor-less template makes three, one per compensation
network:

.. include:: ../topology_counts_ldo.rst

.. _synthesizer-embeds:

A template that contains an op-amp
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

An LDO's error amplifier is an op-amp, and the op-amp's slots and wiring are
already written down, in its own template.  A template that contains an
op-amp therefore names that template in an ``embeds`` entry and lists only
what it adds:

.. literalinclude:: ../../circuitgenome/synthesizer/config/ldo_topologies.yaml
   :language: yaml
   :start-at: - name: ldo_one_stage_ea
   :end-before: # ── ONE-STAGE ERROR AMPLIFIER, BUFFERED PASS GATE

The loader (:func:`~circuitgenome.synthesizer.loader.load_topologies`) puts
the op-amp's slots first, followed by the template's own, and likewise its
connections, each on the net it has in the op-amp template except the ones
``nets`` renames: here the op-amp's two inputs and its output.  The op-amp's
internal nets, its ``ibias`` and its bias rails keep their names.  Once
loaded, the template is an ordinary
:class:`~circuitgenome.synthesizer.models.TopologyTemplate` with every slot
and connection in it, and its ``embeds`` field holds the op-amp template, so
the sizer can rebuild that op-amp from a circuit's variants and size it as
the op-amp it is (:mod:`circuitgenome.sizer.opamp.embedded`).

The embedded template is one of the built-in op-amp templates, and a
template embeds at most one: an op-amp placed twice would repeat its slot
names.

.. _synthesizer-comparator:

Comparator circuits
-------------------

The third circuit type is the clocked **comparator**: a StrongARM latch, or
a double-tail comparator.  It decides which of its two inputs is higher, once
per clock period: ask for it with ``synthesize(circuit_type="comparator")`` or
``circuitgenome synthesize --type comparator``.

A StrongARM draws no bias current.  It has two phases:

- **Reset.**  The clock turns the tail switch off and the reset switches on,
  which return the latch's nodes to a rail.
- **Evaluation.**  The clock turns the tail switch on.  The input pair then
  drains (NMOS input) or charges (PMOS input) the latch's nodes at a rate set
  by its input, until the cross-coupled latch amplifies the difference to the
  rails.

It therefore has no ``bias_generation`` slot and no ``ibias`` port.  An
NMOS-input StrongARM evaluates while ``clk`` is high; a PMOS-input one is its
mirror image and evaluates while ``clk`` is low.

**Modules.**  The input pair is the op-amp's ``input_pair``, so its polarity
tags decide every other slot's variant through the polarity filter.
``comparator_modules.yaml`` adds five categories, and the loader merges it
over the op-amp's:

.. literalinclude:: ../../circuitgenome/synthesizer/config/comparator_modules.yaml
   :language: yaml
   :start-after: modules:

**Templates.**  Both StrongARM templates have the external ports ``clk``,
``inp``, ``inn``, ``outp``, ``outn``, ``vdd!`` and ``gnd!``:

- ``strongarm_comparator`` takes its outputs straight from the latch;
- ``strongarm_comparator_buffered`` adds an inverter pair between the latch
  and the ports.

"No buffer" is a template rather than a variant, because a variant with no
devices cannot join two nets.  The clock and the output load are not part
of the circuit; a testbench adds them.

**Output sign.**  ``outp`` goes high when ``inp`` is above ``inn``.  The input
device on ``inp`` carries the larger current, so the latch node above it is
the one that falls.  The unbuffered template takes ``outn`` from that node;
the buffered one inverts it into ``outp``.

Each StrongARM template makes eight circuits: two input pairs (plain or
degenerated) and two resets (outputs only, or outputs and the pair's drains),
for each polarity.

**The double-tail comparator** (Schinkel, 2007) splits the StrongARM's one
stack into two stages, each with a clocked tail of its own.

- **The preamp** is the input pair on its clocked tail, with the reset
  switches on its drains.  During the reset they precharge the drains to a
  rail; in a decision the drains fall away from it, each at a rate set by its
  input.
- **The latch stage** (``latch_stage``) is a cross-coupled latch with two
  input devices and a tail switch on the opposite rail.  The input devices'
  gates are the preamp's drains.  While those are precharged the input
  devices hold both outputs at their rail; as the drains fall, they let go at
  slightly different moments, and the latch regenerates the difference.

The latch stage's tail must turn on when the preamp's does, and it is on the
other rail, so it needs the clock inverted.  The two templates,
``double_tail_comparator`` and ``double_tail_comparator_buffered``, therefore
have one more external port, ``clkb``.  Their ``reset`` slot wires only the
pair's drains, so only the two-switch reset variants fit
(:ref:`compat-wiring`).  Here the latch node the ``inp`` device controls is
the one that wins, so the unbuffered template takes ``outp`` from it.

Each double-tail template makes four circuits: two input pairs for each
polarity.

.. include:: ../topology_counts_comparator.rst

.. _synthesizer-vco:

VCO circuits
------------

The fourth circuit type is the **voltage-controlled oscillator** (VCO), a
current-starved ring: ``synthesize(circuit_type="vco")`` or
``circuitgenome synthesize --type vco``.

A ring of an odd number of inverters has no stable state: each stage flips
the next, and the last flips the first, so the ring oscillates.  Its frequency
is set by how fast each stage switches.  In a **current-starved** ring, extra
"starving" transistors between each inverter and the rails limit its
current, and the control voltage ``vctrl`` sets that limit.  More ``vctrl``
means more current, faster stages and a higher frequency.

**Modules.**  ``vco_modules.yaml`` holds the current-starved ring's
categories, then the differential ring's (below):

.. literalinclude:: ../../circuitgenome/synthesizer/config/vco_modules.yaml
   :language: yaml
   :start-after: modules:

``vctrl`` gates every NMOS starving device directly.  The ``vctrl_bias``
branch mirrors the current it sets into ``vbp``, the PMOS starving gates.
The output is a single inverter, ``output_inverter``, rather than the
comparator's ``output_buffer`` pair, since a ring has one output.

**Templates.**  ``ring_vco_3`` and ``ring_vco_5`` have three and five stages,
with the external ports ``vctrl``, ``out``, ``vdd!`` and ``gnd!``.  Every
stage holds the same variant, and a ring of NMOS-only stages drops the bias
branch that would feed nothing (:ref:`compat-ring`).  The load and the
start-up kick are not part of the circuit; a testbench adds them.

**Differential rings.**  ``ring_vco_diff_3`` and ``ring_vco_diff_4`` carry
the signal on two nets per stage, ``net_p<k>`` and ``net_n<k>``.  Their
stage is ``symmetric_load_cell``, a differential pair whose outputs swing a
fixed depth below the supply; ``replica_half_cell`` sets that depth, and
``differential_to_single_ended`` turns it into a rail-to-rail output.  A
stage does not invert, so the last one's outputs are crossed on their way
back to the first: that is the ring's one inversion, and it lets an even
number of stages oscillate.  :ref:`vco-differential` explains what the
differential ring is for.

Each current-starved template makes two circuits, one per delay cell, and
each differential template one:

.. include:: ../topology_counts_vco.rst

.. _synthesizer-filter:

Active filter circuits
----------------------

The fifth circuit type is the **active filter**: one op-amp with a network of
resistors and capacitors around it.  Ask for it with
``synthesize(circuit_type="filter")`` or ``circuitgenome synthesize --type
filter``.

Both shapes built here are second-order filters, each as a **low-pass** and
as a **high-pass**.  A low-pass passes a signal below a cutoff frequency and
attenuates it above, by 40 dB for every tenfold increase in frequency; a
high-pass does the reverse.  The network's resistors and capacitors set the
cutoff and the shape of the corner; the op-amp isolates the network from
whatever the filter drives.

**Modules.**  ``filter_modules.yaml`` adds one category per shape and
response, since each wires the op-amp's inputs and sets their DC level its
own way, and a template takes only the networks that fit its wiring:

.. literalinclude:: ../../circuitgenome/synthesizer/config/filter_modules.yaml
   :language: yaml
   :start-after: modules:

**Templates.**  Each template embeds an op-amp template
(:ref:`synthesizer-embeds`) and adds the ``filter_network`` slot:

- ``sallen_key_lowpass_one_stage``, ``sallen_key_lowpass_two_stage`` and
  ``sallen_key_lowpass_two_stage_buffered``: the **Sallen-Key** filter.  The op-amp is a unity-gain follower, its inverting
  input on its own output, and the network drives its other input.  Ports
  ``ibias``, ``in``, ``out``, ``vdd!`` and ``gnd!``.  The input's own DC level
  sets where the op-amp's inputs rest.
- ``mfb_lowpass_one_stage``, ``mfb_lowpass_two_stage`` and
  ``mfb_lowpass_two_stage_buffered``: the **multiple-feedback** filter.  The op-amp inverts: the network drives its
  inverting input, and its other input is on one more external port,
  ``vcm``, the level both inputs rest at.

.. literalinclude:: ../../circuitgenome/synthesizer/config/filter_topologies.yaml
   :language: yaml
   :start-at: - name: sallen_key_lowpass_one_stage
   :end-before: # ── SALLEN-KEY LOW-PASS, TWO-STAGE OP-AMP

**High-pass templates.**  Each low-pass template has a high-pass twin
(issue #546): ``sallen_key_highpass_one_stage``, ``_two_stage`` and
``_two_stage_buffered``, and ``mfb_highpass_one_stage``, ``_two_stage`` and
``_two_stage_buffered``.  The network is the low-pass one with every
resistor and capacitor swapped, and the op-amp is wired as in the low-pass
twin: a follower in a Sallen-Key, inverting in a multiple-feedback filter.

One thing changes.  Only a capacitor touches the input, and a capacitor
passes no DC, so the input no longer sets where the op-amp's inputs rest.
The Sallen-Key high-pass therefore has the ``vcm`` port too: the template
puts the network's reference node on it, so ``r2`` holds the op-amp's input
at ``vcm`` instead of at ground, where no op-amp input could work.  In the
multiple-feedback high-pass ``r2`` runs from the output to the inverting
input, and that DC feedback holds both at ``vcm``.

.. literalinclude:: ../../circuitgenome/synthesizer/config/filter_topologies.yaml
   :language: yaml
   :start-at: - name: sallen_key_highpass_one_stage
   :end-before: # ── SALLEN-KEY HIGH-PASS, TWO-STAGE OP-AMP

**Which input inverts.**  It follows from the op-amp template's wiring, not
from a setting.  In ``one_stage_opamp`` the device on ``in2`` has its drain
on the output node, so ``in2`` inverts and ``in1`` does not.  A two-stage
op-amp's second stage inverts once more, so there ``in1`` inverts.  The
templates' ``nets`` entries follow that: the one-stage Sallen-Key puts
``in2`` on ``out``, the two-stage one ``in1``.  The follower of a buffered
two-stage op-amp does not invert, so the ``_buffered`` templates use the
two-stage entries.

**One-stage op-amps.**  A one-stage op-amp has a high output resistance,
which shows in both shapes.  In a Sallen-Key, the signal leaks through ``c1``
past the op-amp's output, so above the cutoff the attenuation stops improving
at about the ratio of the network's resistors to that output resistance
(closed in a follower, about ``1/gm``).  In a multiple-feedback filter ``r2``
loads the output and takes its gain.  Large network resistors mend both, so
these circuits are built, and choosing the resistance is the filter sizer's
job (:doc:`../theory/filter_sizing`).

**Buffered two-stage op-amps.**  The ``_buffered`` templates embed
``two_stage_opamp_buffered_single_ended``: a two-stage op-amp with a source
follower on its output.  The follower, not the second stage, drives the load
and the network.  That suits the multiple-feedback filter, whose ``r2`` draws
signal current from the output; a Sallen-Key filter's output sees only
capacitors, so it gains less, and is built so that both shapes cover the same
op-amps.

Each shape and response has one network, so a template makes one filter per
op-amp of the template it embeds:

.. include:: ../topology_counts_filter.rst

.. _synthesizer-bandgap:

Bandgap reference circuits
--------------------------

The sixth circuit type is the **bandgap reference**: a circuit whose output
voltage, near 1.2 V, barely moves with temperature or with the supply.  Ask
for it with ``synthesize(circuit_type="bandgap")`` or ``circuitgenome
synthesize --type bandgap``.

It builds that voltage out of two that do move.  A PNP's base-emitter voltage
falls as it warms, by about 2 mV per degree.  The difference between two
PNPs carrying the same current at different current densities rises as they
warm.  Added in the right proportion, the two slopes cancel.

**Modules.**  ``bandgap_modules.yaml`` adds two categories, and the loader
merges it over ``opamp_modules.yaml``: the three matched PMOS current
sources, and the PNP core with its two resistors.  A PNP is a device kind of
its own (``pnp``), written into the netlist with its collector, base and
emitter; the technology supplies the unit device and the sizer sets how many
stand in parallel.

.. literalinclude:: ../../circuitgenome/synthesizer/config/bandgap_modules.yaml
   :language: yaml
   :start-after: modules:

**Template.**  ``bandgap_one_stage_ea`` embeds ``one_stage_opamp``
(:ref:`synthesizer-embeds`) and adds the ``current_sources`` and ``pnp_core``
slots.  Its ports are ``ibias``, ``vref``, ``vdd!`` and ``gnd!``: the op-amp
keeps its external bias current, and ``vref`` is the reference output.

.. literalinclude:: ../../circuitgenome/synthesizer/config/bandgap_topologies.yaml
   :language: yaml
   :start-at: - name: bandgap_one_stage_ea

**The loop.**  The op-amp holds the core's two nodes, ``net_unit`` and
``net_group``, at the same voltage by moving the current sources' gate.
That puts the difference between the two PNP voltages across ``r1``, which
sets the current in every branch; the third source copies it into the output
branch.  More current lifts both nodes, but ``net_group`` more, since it has
a resistor in series with its PNPs.  So ``net_group`` drives the op-amp's
non-inverting input, ``in1`` in ``one_stage_opamp``: when the current is too
high the gate rises and turns the PMOS sources down.

**Which op-amps.**  The op-amp's output must rest at the current sources'
gate, one ``|Vgs|`` below the supply.  An NMOS input pair's output reaches
that level; a PMOS pair's does not, unless its load is a folded cascode
(:ref:`compat-source-gate`).  Of the 54 one-stage op-amps that leaves 30:

.. include:: ../topology_counts_bandgap.rst

The six with a resistor load are built like the others, but their gain, near
20 dB, is too low to hold the loop; rejecting them is the bandgap sizer's
job (:doc:`../theory/bandgap_sizing`).

**Start-up.**  The loop's two nodes are also equal when no current flows
anywhere and the output is at 0 V, and a circuit resting there would never
switch on.  ngspice does not find that state in these circuits: the current
sources' gate is not held at the supply when nothing flows, so the sources
pass a little current and the loop pulls itself up.  No start-up circuit is
built.  A sized bandgap is instead switched on in a simulation, its supply
rising from 0 V, and one whose output does not arrive is rejected
(:mod:`~circuitgenome.sizer.bandgap.startup`).

.. _synthesizer-charge-pump:

Charge pump circuits
--------------------

The seventh circuit type is the **charge pump** of a phase-locked loop: a
block with two logic inputs, UP and DOWN, that pushes a fixed current into
the capacitor on its output while UP is active and pulls the same current out
while DOWN is active.  In a loop its output is the oscillator's control
voltage.  (It is not the switched-capacitor voltage multiplier of the same
name.)  Ask for it with ``synthesize(circuit_type="charge_pump")`` or
``circuitgenome synthesize --type charge_pump``.

A charge pump is two branches on one output.  The up branch is a PMOS current
source from ``vdd`` with a switch; the down branch is an NMOS current sink to
``gnd`` with a switch.  The two templates differ in where the switch sits.

**Ports.**  ``ibias``, ``upb``, ``dn``, ``out``, ``vdd!`` and ``gnd!``.
``upb`` is UP, active low: the up branch's switch is a PMOS, which conducts
while its gate is low.  ``dn`` is DOWN, active high.  A phase detector gives
both polarities, so the pump has no inverter of its own, which would delay UP
against DOWN.

**Modules.**  ``charge_pump_modules.yaml`` adds two categories, and the
loader merges it over ``opamp_modules.yaml``: the ``switch`` (one transistor,
its drain on the side toward the pump's output) and the
``switched_current_source`` (a mirror, or a cascode mirror, whose output
device has its source on a port instead of the rail).

.. literalinclude:: ../../circuitgenome/synthesizer/config/charge_pump_modules.yaml
   :language: yaml
   :start-after: modules:

**Switch at the drain.**  ``charge_pump_drain_switched`` puts each switch
between its current source and the output.  Its sources are the op-amp's
``tail_current`` mirrors, unchanged.  While a switch is off, its source pulls
the node between them to the rail; that node's charge goes to the output when
the switch closes, so a short pulse delivers more than the current times the
pulse's length.

.. literalinclude:: ../../circuitgenome/synthesizer/config/charge_pump_topologies.yaml
   :language: yaml
   :start-at: - name: charge_pump_drain_switched
   :end-before: # ── SWITCH AT THE SOURCE

**Switch at the source.**  ``charge_pump_source_switched`` puts each switch
between its rail and the source of the output device.  The output device
stands between the switch and the output, so less of the switching reaches
the output.

.. literalinclude:: ../../circuitgenome/synthesizer/config/charge_pump_topologies.yaml
   :language: yaml
   :start-at: - name: charge_pump_source_switched

This template cannot reuse the op-amp's mirrors.  Those keep the reference
device on the same rail port as the output device, so a switch there would
cut the reference too: its gate would drift while off, and the reference
current would find its way to the output.  In ngspice on GF180 such a 10 µA
pump delivers 20 µA at mid-range, and leaks 4 µA with both switches off.  A ``switched_current_source`` therefore leaves the reference
on the rail and switches only the output device.

A switch that is on still drops a few tens of millivolts, which the output
device loses from its gate drive; alone, that makes the current 9 to 12 %
low.  So the reference device sits on a copy of the switch that is always on
(``mrep``), and both devices lose the same.

**Bias.**  The constructed bias generator feeds the up source on rails 1 and
2 and the down sink on rails 3 and 4: the first of each pair is the mirror's
reference, the second the gate level of a cascode, built only for a cascode
variant.

**Which sources.**  Every block of the up branch must deliver its current
through a PMOS and every block of the down branch through an NMOS
(:ref:`compat-pump-branch`).  That leaves a mirror and a cascode mirror for
each branch, and drops the resistor tails:

.. include:: ../topology_counts_charge_pump.rst

.. _synthesizer-sample-hold:

Sample-and-hold circuits
------------------------

The eighth circuit type is the **sample-and-hold**: a circuit that takes a
snapshot of a voltage.  While its switch is closed the hold capacitor follows
the input (*track*).  When the switch opens the capacitor keeps the last
voltage (*hold*), and a follower lets the next circuit read it without
draining it.  Ask for it with ``synthesize(circuit_type="sample_hold")`` or
``circuitgenome synthesize --type sample_hold``.

**Modules.**  ``sample_hold_modules.yaml`` adds two categories, and the
loader merges it over ``opamp_modules.yaml``: the sampling switch, in three
variants, and the hold capacitor.

.. literalinclude:: ../../circuitgenome/synthesizer/config/sample_hold_modules.yaml
   :language: yaml
   :start-after: modules:

**The three switches.**  An NMOS switch conducts while its gate is high.  It
passes low inputs well and stops conducting as the input nears ``vdd`` less a
threshold, because the input is also its source.  A PMOS switch is the mirror
image: it conducts while its gate is low, and passes high inputs.  A
transmission gate is the two in parallel, and conducts over the whole supply
at the cost of a second device and a second clock phase.

**Templates.**  ``sample_hold_one_stage_buffer`` embeds ``one_stage_opamp``
(:ref:`synthesizer-embeds`) as a unity-gain follower and adds the
``sampling_switch`` and ``hold_capacitor`` slots.
``sample_hold_two_stage_buffer`` (issue #547) does the same around
``two_stage_opamp_single_ended``.

.. literalinclude:: ../../circuitgenome/synthesizer/config/sample_hold_topologies.yaml
   :language: yaml
   :start-at: - name: sample_hold_one_stage_buffer
   :end-before: # ── TWO-STAGE FOLLOWER

**The follower.**  The op-amp's output is tied to its inverting input, ``in2``
in ``one_stage_opamp``, so the output sits at the level of its other input:
the held node ``net_hold``.  A one-stage op-amp settles as a single
exponential and suits a capacitive load, which is why the follower is one.
Its input moves with the signal, so the op-amp's input range bounds the
signal range: an NMOS input pair covers the upper part of the supply and a
PMOS pair the lower.

**The two-stage follower.**  A second stage multiplies the op-amp's gain, so
the output rests closer to the held value: a tenth of a millivolt where a
mirror-loaded one-stage follower is several millivolts off.  The second
stage inverts once more, so the inverting input is ``in1`` and the template's
``nets`` entry is the other way round.  The op-amp's compensation capacitor
keeps it stable with its whole output fed back, and the sizer plans it for
that (:ref:`sample-hold-sizing-two-stage`).

**Ports.**  ``ibias``, ``clk``, ``clkb``, ``in``, ``out``, ``vdd!`` and
``gnd!``.  ``clk`` is high and ``clkb`` low while the circuit tracks.  Both
are ports of every circuit, whichever its switch reads, so one bench drives
them all: an NMOS switch leaves ``clkb`` unused and a PMOS switch ``clk``.

No rule of its own filters this type.  Every one-stage op-amp and every
two-stage single-ended op-amp is built with each switch:

.. include:: ../topology_counts_sample_hold.rst

Analysis
--------

.. toctree::
   :maxdepth: 1

   ../theory/compatibility_filters

API reference
-------------

.. toctree::
   :maxdepth: 1

   ../api/synthesizer
   ../api/models
   ../api/loader
   ../api/netlist
   ../api/bias_construction
   ../api/net_aliasing
