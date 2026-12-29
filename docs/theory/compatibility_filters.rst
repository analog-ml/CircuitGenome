Compatibility Filters
=====================

:func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits` yields the
valid members of the Cartesian product of every slot's candidate variants.
Most of that product's combinations are not circuits worth emitting: some
assemble into an electrically **non-functional** netlist (a node with no DC
path, a stage that cannot be biased), and others are exact **duplicates**
that differ only in a variant this combination never references. A set of
small, pure-function *compatibility filters* rejects those combinations
before they are assembled, one slot-level rule per filter.

The product itself is never walked in full. The slots are filled one at a
time and the filters are asked after each one, so a choice they reject is
dropped at once, with every combination that would have been built on it. A
fully-differential three-stage op-amp has 131 million combinations and 15,552
circuits; a single-output load in it is rejected once, not once for each of
the 2.5 million ways of filling the slots after it. This is why every
filter accepts a *partial* combination: a slot that is not filled yet imposes
no constraint, and a filter that rejects a partial combination says that no
choice for the remaining slots can make it valid.

.. admonition:: Example

   A self-biased ``inverter_based_input`` pair ignores its ``tail`` port, so
   all six ``tail_current`` variants would produce the identical netlist.

This page explains the electrical *why* behind each filter and links its API.
Each filter section links its module inline, and the `Per-module API
reference`_ section collects the ``automodule`` docs.

----

Two types of filter
-------------------

**Pure filters** expose a single ``is_*_compatible`` predicate that returns
``False`` for a combination that should be dropped. Assembly is skipped;
nothing else changes.

**Filter + prune pairs** handle a subtler case: a slot whose variant choice is
*irrelevant* for the rest of the combination (its output drives nothing, or
its port is never referenced). Enumerating all of that slot's variants would
produce N identical circuits. The ``is_*_compatible`` filter collapses the
choice to a single canonical variant, and the paired ``prune_*`` transform then
empties that variant's ports and devices so it contributes no dead devices and
stops "needing" its bias rail
(see :func:`~circuitgenome.synthesizer.bias_construction.required_rail_kinds`).
The :ref:`CMFB <compat-cmfb>` and :ref:`tail-current <compat-tail-current>`
filters are the op-amp's two filter + prune pairs.

.. admonition:: Example

   A ``load`` that does not consume ``bias_cmfb`` leaves the ``cmfb`` slot
   driving nothing, so every ``cmfb`` choice would emit the same circuit — the filter keeps the canonical one and the
   prune empties it.

Two kinds of check
------------------

**Structural** checks inspect *actual device-terminal references* — what a
variant's transistors and resistors really connect to — and need no metadata.
They classify new variants automatically: the
:ref:`stage-interface <compat-stage-interface>`,
:ref:`compensation-parity <compat-compensation>`,
:ref:`half-circuit symmetry <compat-symmetry>`, and
:ref:`untapped-load-branch <compat-load-branch>` filters are structural.

**Tag-based** checks read a declared field from ``opamp_modules.yaml``
(``polarity``, ``output_cardinality``). Supporting a new variant is then a
one-line YAML tag, no code change: the :ref:`polarity <compat-polarity>`,
:ref:`output-cardinality <compat-output-cardinality>`, and the load side of
the :ref:`CMFB <compat-cmfb>` filter are tag-based.

The filters at a glance
-----------------------

.. list-table::
   :header-rows: 1
   :widths: 26 12 12 50

   * - Filter
     - Shape
     - Check
     - Rejects / collapses
   * - :ref:`Polarity <compat-polarity>`
     - filter
     - tag
     - Combinations whose ``load``/``tail_current`` polarity contradicts the
       ``input_pair`` (a shared node left with no DC current path).
   * - :ref:`Stage-interface <compat-stage-interface>`
     - filter
     - structural
     - Stage interfaces where the next stage's required gate level falls
       outside the input pair's reachable output window (unbiasable).
   * - :ref:`Compensation parity <compat-compensation>`
     - filter
     - structural
     - Miller compensation wrapped around a non-inverting stage chain *with
       gain* (positive feedback, immeasurable AC response).
   * - :ref:`Half-circuit symmetry <compat-symmetry>`
     - filter
     - structural
     - Fully-differential ``_p``/``_n`` stage slots holding different
       variants (the halves sit at different DC levels; outputs split).
   * - :ref:`Output-cardinality <compat-output-cardinality>`
     - filter
     - tag
     - ``load`` ``output_cardinality`` that does not match the topology's
       ``output_type`` (a mandatory output port left floating).
   * - :ref:`Untapped-load-branch <compat-load-branch>`
     - filter
     - structural
     - Single-ended loads whose untapped branch node is left high-impedance
       between two series current sources (no DC definition).
   * - :ref:`CMFB <compat-cmfb>`
     - filter + prune
     - tag
     - The ``cmfb`` variant choice when the ``load`` does not consume it;
       prune empties the placeholder so rail 4 is not needed.  For a
       consuming load, a ``cmfb`` whose output diode does not match the
       gated devices' type (it is their mirror reference).
   * - :ref:`Tail-current <compat-tail-current>`
     - filter + prune
     - structural
     - The ``tail_current`` variant choice when the ``input_pair`` never
       references ``tail``; prune empties it so rail 7 is not needed.
   * - :ref:`Ring-oscillator <compat-ring>`
     - filter + prune
     - structural
     - Rings whose ``delay_cell`` slots hold different variants; prune
       empties a ``vctrl_bias`` branch whose ``vbp`` no stage reads.
   * - :ref:`Pass-gate buffer <compat-pass-gate>`
     - filter
     - structural
     - A follower on an LDO's pass gate that is not of the pass device's
       type (it could never turn the pass device off).
   * - :ref:`Current-source gate <compat-source-gate>`
     - filter
     - structural
     - A bandgap's op-amp whose output cannot reach the level its current
       sources' gate needs.
   * - :ref:`Charge-pump branch <compat-pump-branch>`
     - filter
     - structural
     - A charge-pump block of the wrong transistor type for its branch.
   * - :ref:`Unwired port <compat-wiring>`
     - filter
     - structural
     - A variant with a port its devices use and the template leaves
       unwired.

Where they run
--------------

The filters run in a fixed order, both while
:func:`~circuitgenome.synthesizer.synthesizer.enumerate_circuits` fills the
slots (after each slot, on the combination so far) and once more on the
complete combination, before the circuit is assembled: polarity →
stage-interface → compensation → half-circuit symmetry → ring-oscillator →
pass-gate buffer → current-source gate → charge-pump branch → unwired port →
output-cardinality → untapped-load-branch → CMFB → tail-current. The prunes
follow the filters, ring-oscillator → CMFB → tail-current, and must precede
:func:`~circuitgenome.synthesizer.bias_construction.construct_bias_generation`
so that emptied placeholders demand no bias rail. The synthesizer's
:doc:`API reference <../api/synthesizer>` and the :doc:`../overview` document the full
pipeline and the enumeration counts that these filters produce.

----

.. _compat-polarity:

Polarity compatibility filter
-----------------------------

This filter operates on the ``input_pair`` / ``load`` / ``tail_current``
combination: a circuit only has a real DC current path if the three agree on
polarity. For example, ``differential_pair_nmos``
draws current out of ``out1``/``out2`` into the tail, so it needs a ``load``
that *sources* current into ``out1``/``out2`` from vdd and a
``tail_current`` that *sinks* the tail node to gnd — pairing it with
``active_load_nmos`` (which also sinks to gnd) or ``current_mirror_tail_pmos``
(which also sources into the tail) leaves a node with no current path.

Each ``input_pair``, ``load``, and ``tail_current`` variant declares a
``polarity`` field in ``opamp_modules.yaml``: ``pmos_input``, ``nmos_input``,
or omitted for variants that work with either polarity
(``inverter_based_input``).
``enumerate_circuits`` skips any combination where ``load``'s or
``tail_current``'s ``polarity`` (if set) doesn't match ``input_pair``'s
(:mod:`~circuitgenome.synthesizer.compatibility.polarity`).

.. _compat-stage-interface:

Stage-interface compatibility filter
------------------------------------

An ``amplification_stage`` variant is structurally unbiasable against the
first stage when the gate level its *signal device* (the transistor whose gate
is the ``in`` port) requires falls outside the input pair's reachable output
window: an NMOS pair confines its output node to the upper part of the
supply range (its floor is the tail node, and vdd-referenced loads confine
it further), a PMOS pair mirrors that low — when the required level and
the window are disjoint, no sizing can establish the interface DC level
(mirror-type loads let the feedback loop drag the node to the boundary and
pin the pair in triode; range-limited loads rail outright).

The required level follows from the signal device's *source terminal*: a
common-source stage (source on a supply) puts the gate one ``V_GS`` from that
supply, so it suits the **opposite**-polarity pair — an NMOS pair's high output
suits a PMOS-gate CS stage, and vice versa.

``enumerate_circuits`` therefore skips any combination where an
``amplification_stage``-category slot whose ``in`` net is one of the load's
output nets (``load.out``/``out1``/``out2``) requires a pair type other than
the ``input_pair``'s — that is the second (gm2) stage, the one wired directly
to the load output. The check is structural (which device gates ``in`` and
where its source sits — no YAML tags), so new ``amplification_stage`` variants
are classified automatically. The 3-stage templates' ``third_stage`` slot
senses the *second* stage's output instead — a wide-swing common-source node
that can meet either gate level — and is deliberately left unconstrained, as
are combinations using the untagged ``inverter_based_input`` (its output level
sits near mid-rail, reachable by either gate type). Source followers now live
in the ``output_stage`` category, wired after the gain stages (their ``in`` is
``net_ampout``, never a load-output net), so this filter does not apply to them
(:mod:`~circuitgenome.synthesizer.compatibility.stage_interface`).

.. _compat-compensation:

Compensation parity filter
--------------------------

Every ``compensation`` variant couples its ``in`` port to its ``out`` port
through a capacitor (Miller family). Wired across a stage chain, that
coupling is *negative* feedback — pole splitting — only when the chain is
inverting; around a non-inverting chain *with gain* the same capacitor is
positive feedback, and the AC response develops a right-half-plane
character whose gain/GBW/PM cannot be measured (issue #114:
``differential_ota_second_stage``, two cascaded common-source stages,
measured PM 270–281°).

A chain's parity is its number of common-source inversions — each
gate-to-drain hop inverts. A cascode in the chain is passed through without
counting: the signal goes in at its source and out at its drain, which does
not invert, so a cascoded common-source stage counts one inversion, like the
plain one (:ref:`synthesizer-cascoded-stage`). ``enumerate_circuits`` skips only combinations
where a ``compensation`` slot wraps a chain whose total inversion count is a
*positive even* number. The check composes across slots: in the NMC
3-stage topologies ``comp1`` wraps the second+third stage cascade, so two
common-source stages (non-inverting composite with gain) are rejected —
standard nested-Miller sign structure requires a non-inverting second
stage and an inverting output stage. RNMC is the mirror image: its ``comp1``
wraps the same cascade but its ``comp2`` wraps the second stage alone, so
the second stage must invert and the third must not (issue #236). The check
is structural (device terminal walks, no YAML tags), so new
``amplification_stage`` and ``compensation`` variants are classified
automatically; anything
unclassifiable imposes no constraint. Source followers (``output_stage``
slots in the buffered topologies) sit after the gain stages and outside the
compensation wrap, so they are not part of any chain this filter checks
(:mod:`~circuitgenome.synthesizer.compatibility.compensation`).

.. _compat-symmetry:

Half-circuit symmetry filter
----------------------------

A ``fully_differential`` topology builds its two output paths from separate
``<name>_p``/``<name>_n`` slots (``second_stage_p``/``_n``,
``third_stage_p``/``_n``, ``output_stage_p``/``_n``), each filled
independently from the same pool. A mixed pairing is not a differential
amplifier: a common-source NMOS stage on one path and a PMOS one on the other,
or a PMOS follower on one output and an NMOS follower on the other, puts the
two halves at different DC levels. The CMFB still centres the *average*
output at Vcm, but at zero differential input the outputs sit ~2.3 V apart
(issue #208, gf180), and the DC bias gate rejects the circuit.

``enumerate_circuits`` therefore requires every ``_p``/``_n`` pair of
``amplification_stage``/``output_stage`` slots to use the same variant.
Compensation slots are exempt: ``comp_p ≠ comp_n`` changes only the AC
network, not the operating point
(:mod:`~circuitgenome.synthesizer.compatibility.symmetry`).

.. _compat-output-cardinality:

Output-cardinality compatibility filter
---------------------------------------

Some ``load`` variants declare a *mandatory* output-side port that only one
``output_type`` wires, so pairing them with the other kind of topology would
leave that port floating:

- ``folded_cascode_load_*_input_single_output`` and
  ``telescopic_cascode_load_{pmos,nmos}`` declare ``out`` as mandatory, which
  only ``single_ended`` topologies wire.
- ``folded_cascode_load_*_input_differential_output`` declare ``out1``/``out2``
  as mandatory, which only ``fully_differential`` topologies wire.

These loads carry an ``output_cardinality`` field in ``opamp_modules.yaml`` —
``"single"`` or ``"differential"`` — and ``enumerate_circuits`` skips any
combination where it doesn't match the topology's ``output_type``. Untagged
loads (``output_cardinality: None``, the resistor/active loads) work with
either output type. ``current_source_load_{pmos,nmos}`` also carry the
``"differential"`` tag, for an *electrical* reason rather than a port-wiring
one: their branch devices are plain current sources gated by ``bias_cmfb``, so
the load only has a defined operating point when the CMFB loop drives that
gate, which only ``fully_differential`` topologies provide (issue #112)
(:mod:`~circuitgenome.synthesizer.compatibility.output`).

.. _compat-load-branch:

Untapped-load-branch compatibility filter
-----------------------------------------

In a ``single_ended`` topology only one of the first stage's two branch nodes
is tapped (``load.out``/``out2`` → the stage-output net); the other
(``load.in1``/``out1``, ``net_diff1``) is untapped — nothing outside the first
stage senses or drives it, so its DC voltage must be defined by the load
itself. ``current_source_load_*`` put a plain current source on that branch
(both gates on a single shared node, no diode connection), leaving the node
high-impedance between two series current sources — the load device on one
side, the input-pair half plus tail on the other. No sizing can absorb the
inevitable current mismatch, and one device always leaves saturation
(issue #112), so ``enumerate_circuits`` skips these combinations.

The check is structural (no YAML tags): the ``in1`` node counts as DC-defined
when the load puts a diode-connected MOSFET on it (``active_load_*``), a
resistor touching it (``resistor_load_*``), or a MOSFET source terminal on it
(the cascode loads' folding/cascode devices). Only the bare rail-referenced
current source fails all three.

``fully_differential`` topologies tap both branches, so this filter does not
constrain them — defining the output common mode there is the CMFB loop's job.

With the current module library the filter prunes nothing on its own:
``current_source_load_*`` are already excluded from single-ended templates by
their ``output_cardinality`` tag, so it stands as the structural guard for any
future rail-gated load branch
(:mod:`~circuitgenome.synthesizer.compatibility.load_branch`).

.. _compat-cmfb:

CMFB compatibility filter
-------------------------

``fully_differential`` topologies have a ``cmfb`` slot, wired
``cmfb.out -> net_cmfb_out -> load.bias_cmfb``. Of the 14 ``load`` variants,
only the 4 tagged ``output_cardinality: "differential"`` declare
``bias_cmfb`` as a real ``role: input`` consumer:
``folded_cascode_load_*_input_differential_output`` (gating ``mn3``/``mn4``
or ``mp1``/``mp2``) and ``current_source_load_{pmos,nmos}`` (gating both
branch devices; issue #112). The other 10 declare it ``role: optional`` and
never reference it, so ``net_cmfb_out`` would drive nothing.

For a consuming load the CMFB's output stage must match it. Each CMFB amp's
``out`` is a diode-connected device that current-mirrors into the load's
CMFB-gated devices (issue #208): the CM loop's transconductance is then about
the CMFB pair's ``gm/2``, so it crosses near the differential GBW and
inherits the Miller compensation's margin. The earlier high-gain amps drove
those gates as a voltage, putting the CM crossover tens of times above GBW —
27 of 28 sampled gf180 FD circuits oscillated in common mode — and a
compensation cap on ``net_cmfb_out`` only made it worse (a second slow pole).
A diode mirrors only into devices of its own type, so the filter keeps a
``*_pmos_mirror`` CMFB for PMOS-gated loads and a ``*_nmos_mirror`` one for
NMOS-gated loads, both read structurally from the devices' gate connections.

For a ``load`` whose ``output_cardinality`` isn't ``"differential"``, only the
canonical ``resistive_sense_cmfb_pmos_mirror`` variant is allowed through --
the other ``cmfb`` choices would otherwise be enumerated as duplicate no-op
circuits. That canonical variant is then pruned to an empty placeholder (no
ports, no devices), so it contributes no devices to the assembled circuit and
``cmfb.bias`` is no longer counted as a needed bias rail. Because
``cmfb.vref`` is the only connection referencing the ``vcm_ref`` external port,
that port is dropped from these circuits' ``external_ports`` (issue #18,
:func:`~circuitgenome.synthesizer.synthesizer._external_ports_for`) so the
``.subckt`` interface has no unconnected pin
(:mod:`~circuitgenome.synthesizer.compatibility.cmfb`).

Such a combination has nothing regulating its output common mode: the
outputs sit wherever two opposing current sources happen to balance, which
in SPICE is a rail, a split, or an arbitrary off-centre level (issue #208 —
216/216 of the two-stage ``cmfb_absent`` circuits failed the DC bias gate on
gf180). ``enumerate_circuits`` therefore treats these combinations as
bias-infeasible
(:func:`~circuitgenome.synthesizer.compatibility.cmfb.has_cm_control`): they
are skipped by default and enumerated only with
``config={"include_infeasible": True}`` (CLI ``--include-infeasible``), where
the collapse and prune above still apply.

.. _compat-tail-current:

Tail-current compatibility filter
---------------------------------

Every topology has a ``tail_current`` slot, wired ``input_pair.tail ->
net_tail <- tail_current.out``. Of the 5 ``input_pair`` variants, only the 4
``differential_pair_*`` variants reference their ``tail`` port from a device
terminal (``s``/``b: tail`` on the tail transistor, or ``t2: tail`` on the
degenerated variants' tail resistor). ``inverter_based_input`` -- two
back-to-back CMOS inverters -- is self-biased by design and never references
``tail``, so without this filter ``net_tail`` would be a floating,
single-terminal node and ``tail_current`` would drive nothing.

For an ``input_pair`` that doesn't reference ``tail``, only the canonical
``current_mirror_tail_pmos`` variant is allowed through -- the other 5
``tail_current`` choices would otherwise be enumerated as duplicate no-op
circuits. That canonical variant is then pruned to an empty placeholder (no
ports, no devices), so it contributes no devices to the assembled circuit,
``net_tail`` is no longer floating, and ``tail_current.bias`` is no longer
counted as a needed bias rail
(:mod:`~circuitgenome.synthesizer.compatibility.tail_current`).

.. admonition:: Example

   ``inverter_based_input`` yields a single circuit per ``load`` instead of
   six identical ones: whichever ``tail_current`` was chosen, the prune leaves
   the same tail-less netlist.

.. _compat-ring:

Ring-oscillator rules
---------------------

A VCO template is a ring of ``delay_cell`` slots (:ref:`synthesizer-vco`).
Its frequency is set by its stage delay, so every stage must hold the same
variant: a ring of mixed stages would have a different delay per stage, and no
single sizing rule would hold for them all
(:func:`~circuitgenome.synthesizer.compatibility.ring.is_ring_uniform`).

The ``vctrl_bias`` branch turns ``vctrl`` into ``vbp``, the gate level of the
PMOS starving devices.  A ring of NMOS-only starved inverters has no PMOS
starving device, so nothing reads ``vbp`` and the branch would only burn
current.  For those rings it is pruned to an empty placeholder
(:func:`~circuitgenome.synthesizer.compatibility.ring.prune_vctrl_bias`).

.. _compat-pass-gate:

Pass-gate buffer rule
---------------------

An LDO template may put a source follower between the error amplifier and
the pass device's gate (:ref:`synthesizer-ldo`).  A follower shifts the level
by one ``Vgs``: a PMOS follower's input sits one ``|Vgs|`` below its output,
an NMOS follower's one ``Vgs`` above.

A PMOS pass device is turned down by a gate within about a threshold of
``vdd``.  An NMOS follower would need its input above ``vdd`` to hold the
gate there, and no error amplifier's output goes that high.  So a follower
on the pass gate must be of the pass device's own type
(:func:`~circuitgenome.synthesizer.compatibility.pass_gate.is_pass_gate_buffer_compatible`).
The check is structural: it compares the device gated by the follower's
``in`` port with the one gated by the pass device's ``gate`` port.

.. admonition:: Example

   ``ldo_one_stage_ea_buffered`` offers ``common_drain_pmos`` and
   ``common_drain_nmos`` for its follower; with the PMOS pass device only the
   first builds, so the template makes 54 circuits, not 108.

.. _compat-source-gate:

Current-source gate rule
------------------------

A bandgap's op-amp drives the gate of its PMOS current sources
(:ref:`synthesizer-bandgap`).  That gate sits one ``|Vgs|`` below ``vdd``,
about 2.1 V on a 3.3 V supply, while the op-amp's inputs rest on the PNP
core, at 0.5 to 0.8 V.  Whether the op-amp's output can rise to the gate's
level follows from its first stage, as for a second stage's gate
(:ref:`compat-stage-interface`):

- An **NMOS pair** confines its output above its tail node, toward ``vdd``,
  so the gate's level is inside its window.
- A **PMOS pair** confines its output below its own source, which sits one
  ``|Vgs|`` above the inputs, near 1.5 V.  The gate's level is out of reach:
  the loop settles with the op-amp's inputs tens of millivolts apart and the
  output far from 1.2 V.
- A **folded cascode** is the exception.  Its pair's drains land on folding
  nodes that a cascode device of the other type holds near the far rail, and
  the output hangs between two cascode stacks, free of the pair's window.

:func:`~circuitgenome.synthesizer.compatibility.source_gate.is_source_gate_reachable`
keeps a combination when the pair is of the type the gate's level suits, or
when the load folds.  The check is structural.  The gate's level is read from
the device the ``gate`` port drives, with the stage-interface filter's own
rule.  A load folds when one of its devices, of the other channel type than
the pair, has its source on a node the pair's drains feed; a telescopic
load's cascode there is of the pair's own type, and a mirror load has no
device source there at all.

Starving the current sources until their gate falls inside a PMOS pair's
window does close the loop, but poorly: the gate must then follow the supply
volt for volt from inside a first stage that is referred to ground, and the
output moves about 100 mV per volt of supply.

.. admonition:: Example

   ``bandgap_one_stage_ea`` embeds ``one_stage_opamp``, which has 54
   circuits: 24 with an NMOS pair and 30 with a PMOS pair, 6 of those into a
   folded cascode.  The rule keeps the 24 and the 6, so the template makes 30
   bandgaps.

.. _compat-pump-branch:

Charge-pump branch rule
-----------------------

A charge pump has an up branch, which pushes current from ``vdd`` into the
output, and a down branch, which pulls it from the output to ``gnd``
(:ref:`synthesizer-charge-pump`).  Each branch is a current source and a
switch.  A transistor passes current from a rail only when it is of the type
that rail suits: a PMOS from ``vdd``, an NMOS to ``gnd``.  The other type
would need its gate beyond the rail to conduct.

:func:`~circuitgenome.synthesizer.compatibility.pump_branch.is_pump_branch_valid`
keeps a combination only when every block of the up branch delivers its
current through a PMOS, and every block of the down branch through an NMOS.
The check is structural.  The device a block delivers its current through is
the one with its drain on the block's ``out`` port, and the branch is read
from the slot's name, ``up_*`` or ``down_*``.

The same check keeps the resistor tails out.  A resistor passes a current
that follows the output voltage, where a pump must deliver a fixed one, and
it has no transistor on its output.

.. admonition:: Example

   ``charge_pump_drain_switched`` offers six ``tail_current`` variants for
   each source and two switches for each branch.  The rule keeps the two PMOS
   mirrors and the PMOS switch for the up branch, and the two NMOS mirrors
   and the NMOS switch for the down branch: 4 circuits out of 144.

.. _compat-wiring:

Unwired-port rule
-----------------

A template wires a slot's ports by name, and a variant may have a port the
template does not wire.  The four-switch ``reset`` variants have ``int1`` and
``int2``, for the input pair's drains; the double-tail comparator's templates
give their ``reset`` slot only ``out1`` and ``out2``
(:ref:`synthesizer-comparator`).  The two extra switches would hang between
the supply and nets nothing else touches.  The circuit would behave exactly
as the one built from the two-switch variant, so it would be a duplicate
carrying dead devices.

:func:`~circuitgenome.synthesizer.compatibility.wiring.is_fully_wired` drops
a combination when one of its variants has a port that a device uses and the
template leaves unwired.  The check is structural.  It skips the supplies,
ports declared ``role: optional`` and ports declared ``alias_of`` another
port, which the synthesizer resolves by its own rules.

.. admonition:: Example

   ``double_tail_comparator`` offers four ``reset`` variants; the two with
   four switches are dropped, so the template makes 4 circuits, not 8.  Every
   other template's count is unchanged: the only other combinations the rule
   catches are single-output loads in fully-differential templates, which
   the output-cardinality filter already drops.

----

Per-module API reference
------------------------

Signatures and members for each filter module. The electrical rationale is in
the sections above; these pages are the API surface (import from the
``compatibility`` subpackage, not the individual modules).

.. toctree::
   :maxdepth: 1

   ../api/compatibility/polarity
   ../api/compatibility/stage_interface
   ../api/compatibility/compensation
   ../api/compatibility/symmetry
   ../api/compatibility/output
   ../api/compatibility/load_branch
   ../api/compatibility/cmfb
   ../api/compatibility/tail_current
   ../api/compatibility/ring
   ../api/compatibility/pass_gate
   ../api/compatibility/source_gate
   ../api/compatibility/pump_branch
   ../api/compatibility/wiring
