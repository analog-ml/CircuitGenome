Functional Block Recognizer
===========================

The **Functional Block Recognizer (FBR)** is the second half of the recognizer
pipeline (Layer 2).  It takes the — possibly overlapping — candidates reported
by the :doc:`Subcircuit Recognizer <subcircuit_recognizer>` and assigns each
recognized structure to its functional role, resolving ambiguity by
connectivity scoring.  It runs in two modes:

- **Topology mode**
  (:func:`~circuitgenome.recognizer.functional_block_recognizer.assign_slots`) —
  with a :class:`~circuitgenome.synthesizer.models.TopologyTemplate`, each
  template slot (``input_pair``, ``load``, …) is assigned its best-matching SR
  candidate, recovering the synthesizer's ``variant_map`` shape.
- **Topology-free mode**
  (:func:`~circuitgenome.recognizer.functional_block_recognizer.group_by_category`) —
  without a template, structures are grouped by ``circuit_block`` and
  ``category``, and the signal is followed from the circuit's inputs to tell
  the real blocks from the overlapping candidates, for recognition of
  arbitrary netlists with unknown net names.

Together, SR + FBR support round-trip recognition of every topology template
the synthesizer produces.

Entry points
------------

- :func:`~circuitgenome.recognizer.functional_block_recognizer.assign_slots` —
  topology-guided slot assignment.
- :func:`~circuitgenome.recognizer.functional_block_recognizer.group_by_category`
  — topology-free grouping.

Functional block recognition (Layer 2)
---------------------------------------

FBR operates in two modes depending on whether a topology template is available.

Topology mode
~~~~~~~~~~~~~~

:func:`~circuitgenome.recognizer.functional_block_recognizer.assign_slots` takes
SR's output plus a
:class:`~circuitgenome.synthesizer.models.TopologyTemplate` and assigns each
:class:`~circuitgenome.synthesizer.models.Slot` in ``topology.slots`` to its
best-matching SR candidate:

1. Filter SR's candidates to those whose ``category`` matches the slot's
   ``category``.
2. Score each remaining candidate by how many of its resolved ``pins`` agree
   with
   :meth:`~circuitgenome.synthesizer.models.TopologyTemplate.slot_connections`
   for that slot (the topology's static ``{port: expected global net}``
   wiring). A symmetric candidate (a differential pair, two matched load
   resistors) is scored every way round it fits its devices
   (:attr:`~circuitgenome.recognizer.models.RecognizedStructure.mirrors`),
   and its best way counts: scored the wrong way round, the right devices
   agree on no pin.
3. Assign the highest-scoring candidate, the way round that scored. A slot
   none of whose candidates agrees on a single pin is left empty: nothing in
   the netlist is wired as that slot, as with the tail of an op-amp whose
   input pair needs none.

Scoring every way round is what keeps the result from following the order of
the netlist's device lines: that order decides which way round SR meets a
symmetric match first, and nothing else about it.

Connectivity scoring runs even for categories with only one slot, since SR may
report multiple overlapping candidates per category regardless of how many slots
need that category. The output,
:class:`~circuitgenome.recognizer.models.FunctionalBlockRecognitionResult`, is
shaped like ``variant_map`` (``{slot_name: SlotAssignment}``), plus any
unassigned candidate structures and ``unrecognized_devices`` passed through from
SR:

.. code-block:: python

   FunctionalBlockRecognitionResult(
       slot_assignments={
           "input_pair":   SlotAssignment("input_pair",   "differential_pair_pmos",   ip_struct),
           "load":         SlotAssignment("load",         "active_load_nmos",         load_struct),
           "tail_current": SlotAssignment("tail_current", "current_mirror_tail_pmos", tail_struct),
           "bias_gen":     SlotAssignment("bias_gen",     "constructed_bias",         bias_struct),
       },
       unassigned_structures=[...],   # overlapping SR candidates that lost the scoring
       unrecognized_devices=[],       # empty on a clean round trip
   )

Each ``SlotAssignment`` carries the slot name, the winning pattern's name (equal
to the synthesized variant's name on a correct round trip), and the
:class:`~circuitgenome.recognizer.models.RecognizedStructure` itself (the
``*_struct`` placeholders above).

Topology-free mode
~~~~~~~~~~~~~~~~~~~

Without a template, FBR knows neither the circuit's net names nor which structure
fills which role — it has only SR's candidates, each tagged with a
``circuit_block`` and a ``category``. ``category`` says *what kind* of block a
structure is (``input_pair``, ``load``, ...); ``circuit_block`` says *which part
of the op-amp* it belongs to — the first stage (``gain_stage_1``), a later gain
stage (``gain_stage_2``), the bias network (``bias``), compensation
(``compensation``), CMFB (``cmfb``), or the output buffer
(``output_stage_block``). Both tags are authored statically on the SR pattern in
``opamp_patterns.yaml`` (the input-pair/load/tail patterns carry
``gain_stage_1``, the second-stage patterns ``gain_stage_2``) and copied onto
every match, so they are available with no template. Stage numbers beyond the
YAML tags — ``gain_stage_3`` and up — aren't authored; Pass 3 below derives them
by following the signal from one stage to the next.

:func:`~circuitgenome.recognizer.functional_block_recognizer.group_by_category`
buckets the candidates ``circuit_block`` → ``category`` and ranks the candidates
in each category so the first one is the best guess. SR's patterns overlap, so
most categories hold many candidates: a bias device and a second-stage device
also fit the differential-pair pattern, and a bias leg fits the common-source
one. Three passes tell the real blocks from these by **following the signal**
from the circuit's inputs to its output.

**Pass 1 — filter out gain stages fed from outside.** FBR drops any
``gain_stage_*`` candidate whose ``in`` or ``bias`` pin lands on an external
port — a real gain stage takes its input from an internal net (the previous
stage's output), not from ``ibias`` or a signal input.

.. admonition:: Example

   A bias-reference NMOS is re-matched by the ``common_source_nmos`` pattern with its
   gate (the ``in`` pin) on the external ``ibias`` port. A real gain stage's
   ``in`` is an internal net, so the candidate is dropped.

**Pass 2 — the first stage (gain_stage_1).** ``gain_stage_1`` holds three
categories at once — ``input_pair``, ``load``, ``tail_current`` — found in
dependency order:

1. **input_pair** — the one with the most of ``in1``/``in2`` on the circuit's
   **inputs**: the external ports that only gates connect to.  An output is driven by a drain, ``ibias`` feeds a diode-connected device's
   drain, and a supply carries sources; an input reaches nothing but gates.
   This needs no port names.
2. **load** — the candidate whose ``in1``/``in2`` are the input pair's
   ``out1``/``out2``.
3. **tail_current** — the candidate whose ``out`` is the input pair's ``tail``.
   An input pair with no ``tail`` pin (the inverter-based one) has no tail
   current.

.. admonition:: Example

   In a fully-differential op-amp the CMFB's sense pair also fits the
   differential-pair pattern, with its inputs on ``outp`` and ``outn``: two
   distinct external ports, like the real pair's ``in1`` and ``in2``. But the
   second stage's drains drive ``outp`` and ``outn``, so they are not inputs,
   and the real pair ranks first. A one-stage op-amp's load drains straight
   into the external ``out`` port: it is found as the block on the input pair's
   outputs.

**Pass 3 — follow the signal through the later stages.** The second stage is
the ``amplification_stage`` candidate whose ``in`` is on the first stage's
outputs (the load's ``out``, or its ``out1``/``out2``); the third is the one
driven by the second's ``out``; and so on.  Each step keeps both halves of a fully-differential stage and drops two kinds
of overlap: a pattern that matches only part of a larger stage's devices, and
one that reuses a device an earlier stage already holds. A candidate off the
chain is in no stage. An ``output_stage`` candidate is kept only where the
last gain stage drives it and its ``out`` is an external port: a CMFB device
sensing the outputs also fits the source-follower pattern, but drives nothing
outside. The gain stages come first in the result, in signal order.

.. admonition:: Example

   A three-stage op-amp's second stage is a non-inverting stage of four
   devices; two of them also fit the common-source pattern, with ``in`` on the
   first stage's output too. That pair is part of the larger match, so it is
   dropped, and the third stage is the common-source stage the non-inverting
   stage drives.

The output,
:class:`~circuitgenome.recognizer.models.CategoryGroupResult`, is the
``circuit_block → category → [candidates]`` mapping, best guess first in each
category.

API reference
-------------

.. toctree::
   :maxdepth: 1

   ../api/recognizer/functional_block_recognizer
