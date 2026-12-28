Extending CircuitGenome
=======================

All module variants and topology templates are defined in plain YAML files
inside the package.  No code changes are required to add new variants or
topologies — edit (or replace) the YAML and the synthesizer picks them up
automatically.

Adding a module variant
-----------------------

Open ``circuitgenome/synthesizer/config/opamp_modules.yaml`` and append an
entry under the ``modules`` list.  A variant of an LDO-only category
(``pass_device``, ``follower_pass_device``, ``feedback_network``) goes in
``ldo_modules.yaml`` instead
(:ref:`synthesizer-ldo`), and one of a comparator-only category
(``clocked_tail``, ``latch``, ``reset``, ``latch_stage``, ``output_buffer``) in
``comparator_modules.yaml`` (:ref:`synthesizer-comparator`), one of a
VCO-only category (``delay_cell``, ``vctrl_bias``, ``output_inverter``,
``differential_delay_cell``, ``replica_bias``,
``differential_output_buffer``) in
``vco_modules.yaml`` (:ref:`synthesizer-vco`), a filter's network
(``sallen_key_network``, ``mfb_network``, ``sallen_key_highpass_network``,
``mfb_highpass_network``) in ``filter_modules.yaml``
(:ref:`synthesizer-filter`), one of a bandgap-only category
(``current_sources``, ``pnp_core``) in ``bandgap_modules.yaml``
(:ref:`synthesizer-bandgap`), one of a charge-pump-only category
(``switch``, ``switched_current_source``) in ``charge_pump_modules.yaml``
(:ref:`synthesizer-charge-pump`), and one of a sample-and-hold-only category
(``sampling_switch``, ``hold_capacitor``) in ``sample_hold_modules.yaml``
(:ref:`synthesizer-sample-hold`).

Required fields:

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Field
     - Description
   * - ``name``
     - Unique snake_case identifier.
   * - ``category``
     - One of the eight canonical categories: ``input_pair``, ``load``,
       ``tail_current``, ``bias_generation``, ``cmfb``, ``compensation``,
       ``amplification_stage`` (the voltage-gain stages that fill the
       ``second_stage``/``third_stage`` slots), and ``output_stage`` (the
       source followers that fill the ``output_stage`` slot in the buffered
       topologies).  ``bias_generation`` has no authored variants — the bias
       generator is constructed per combination (see *Demand-driven bias
       construction* on the :doc:`Topology Synthesizer page
       <modules/synthesizer>`).
   * - ``display_name``
     - Human-readable label shown in ``--list-modules``.
   * - ``ports``
     - List of port objects ``{name, role}``.  Must include all ports from
       the canonical interface for the category (see *Modular interface
       contract* on the :doc:`Topology Synthesizer page
       <modules/synthesizer>`).
   * - ``devices``
     - List of device objects (see below).

Optional variant tags (all default to *unset*; see
:doc:`theory/compatibility_filters` for the electrical rationale and the
filters that consume ``polarity`` and ``output_cardinality``, and *Enumeration
and compatibility* on the :doc:`Topology Synthesizer page
<modules/synthesizer>` for the two parking tags):

.. list-table::
   :header-rows: 1
   :widths: 25 75

   * - Field
     - Description
   * - ``polarity``
     - ``"pmos_input"`` / ``"nmos_input"`` — the current-flow direction a
       variant is compatible with (``input_pair``/``load``/``tail_current``).
   * - ``output_cardinality``
     - ``load``-only: ``"single"`` / ``"differential"`` — which topology
       ``output_type`` the variant is usable with.
   * - ``unsupported``
     - Reason string that **parks** the variant: it stays loadable (recognizer,
       visualizer) but ``enumerate_circuits`` drops it unless
       ``config={"include_unsupported": True}``.  For unbuildable / mis-modeled
       variants.
   * - ``bias_infeasible``
     - Reason string for a variant whose wiring is *functionally correct* but
       whose DC bias does not close on the default (low-voltage) spec class
       (e.g. the stacked-diode cascode tails, issue #111).  Dropped from
       enumeration unless ``config={"include_infeasible": True}`` (CLI
       ``--include-infeasible``).  Unlike ``unsupported``, the circuit builds
       into a complete, valid netlist; it is kept for design-space exploration.

Device fields:

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Field
     - Values / description
   * - ``ref``
     - Reference designator within the module (e.g. ``m1``, ``r2``).  Its
       first letter is the SPICE device kind: ``m``, ``r``, ``c``, and ``q``
       for a bipolar transistor.
   * - ``type``
     - ``nmos``, ``pmos``, ``resistor``, ``capacitor``, or ``pnp``.
   * - MOSFET terminals
     - ``d`` (drain), ``g`` (gate), ``s`` (source), ``b`` (bulk).
   * - Resistor terminals
     - ``t1``, ``t2``.
   * - Capacitor terminals
     - ``p`` (plus), ``m`` (minus).
   * - PNP terminals
     - ``c`` (collector), ``b`` (base), ``e`` (emitter).  A ``pnp`` is the
       technology's unit PNP, a fixed shape: its size is how many are put in
       parallel.  Only a technology that names one in its ``device_map``
       (GF180MCU) can simulate it.

Terminal values are **local net names** inside the module.  Names that match
a port name are replaced by the global net during synthesis.  All other names
become internal nets prefixed with the slot name (e.g.
``input_pair_internal_node``).

Example — CMOS inverter-pair input stage
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

.. code-block:: yaml

   - name: cmos_inverter_pair
     category: input_pair
     display_name: "CMOS Inverter-Pair Input Stage"
     ports:
       - {name: in1,  role: input}
       - {name: in2,  role: input}
       - {name: out1, role: output}
       - {name: out2, role: output}
       - {name: tail, role: optional}
       - {name: vdd,  role: supply}
       - {name: gnd,  role: supply}
     devices:
       - {ref: mp1, type: pmos, d: out1, g: in1, s: vdd, b: vdd}
       - {ref: mn1, type: nmos, d: out1, g: in1, s: gnd, b: gnd}
       - {ref: mp2, type: pmos, d: out2, g: in2, s: vdd, b: vdd}
       - {ref: mn2, type: nmos, d: out2, g: in2, s: gnd, b: gnd}

Port roles
~~~~~~~~~~

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Role
     - Meaning
   * - ``input``
     - Signal input.
   * - ``output``
     - Signal output.
   * - ``supply``
     - Power rail (``vdd`` / ``gnd`` auto-connect to ``vdd!`` / ``gnd!``).
   * - ``supply_in``
     - Driven supply node (e.g. tail current output driving the diff pair).
   * - ``optional``
     - Port exists in the canonical interface but this variant does not use
       it.  Unconnected in the topology template.

Adding a topology template
--------------------------

Open ``circuitgenome/synthesizer/config/opamp_topologies.yaml`` and append an
entry under the ``topologies`` list (``ldo_topologies.yaml`` for an LDO).

Required fields:

.. list-table::
   :header-rows: 1
   :widths: 20 80

   * - Field
     - Description
   * - ``name``
     - Unique identifier.
   * - ``config``
     - Dict with ``stages`` (int), ``output_type`` (str), and optionally
       ``compensation_scheme`` (str).  Used for filtering via
       ``synthesize(config=...)``.  The sizer needs a three-stage template
       to declare a ``compensation_scheme`` it models (see
       :ref:`sizing-a-new-scheme`).
   * - ``external_ports``
     - Ordered list of top-level subcircuit port names (SPICE order).
   * - ``slots``
     - List of ``{name, category}`` objects — one per module slot.
   * - ``connections``
     - List of ``{slot, port, net}`` objects mapping each module port to a
       global net name.

Supply ports (``vdd`` / ``gnd``) on every slot auto-connect to ``vdd!`` /
``gnd!`` even if not listed in ``connections``.

.. note::

   Standard 3-stage op-amps using Nested Miller (NMC) and Reversed Nested
   Miller (RNMC) compensation already ship as built-in templates —
   ``three_stage_opamp_nmc_single_ended``,
   ``three_stage_opamp_rnmc_single_ended``, and their fully-differential
   counterparts.  See :doc:`overview` for details.  The example below shows
   a third compensation arrangement (one Miller cap per stage, in cascade)
   to illustrate the general schema for adding your own variants.

Example — 3-stage op-amp with cascade (single-Miller-per-stage) compensation
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

The template is in ``examples/custom_topologies/cascade_miller.yaml``:

.. literalinclude:: ../examples/custom_topologies/cascade_miller.yaml
   :language: yaml

It synthesizes like a built-in template, but the sizer refuses to size it
until the scheme has its rows (:ref:`sizing-a-new-scheme`).

Compensation slot names
~~~~~~~~~~~~~~~~~~~~~~~

The sizer tells a three-stage amplifier's two caps apart by slot name, not by
the nets they join: a slot whose name starts with ``comp1`` holds ``Cc1``, the
first cap of the scheme's ``cap_nodes``, and one starting with ``comp2`` holds
``Cc2``, the second
(:func:`~circuitgenome.sizer.opamp.physics.plan.passives.size_compensation_caps`).
A fully-differential template adds ``_p`` / ``_n`` for its halves
(``comp1_p``, ``comp2_n``, …).  Under other names the sizer does not tell the
caps apart.

.. _sizing-a-new-scheme:

Sizing a new compensation scheme
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A three-stage template must declare a ``compensation_scheme`` the sizer
models.  Any other name, or none, makes
:func:`~circuitgenome.sizer.opamp.sizer.size_circuit` raise ``ValueError`` before it
sizes anything
(:func:`~circuitgenome.sizer.opamp.physics.loop.compensation.rules_for`): sized as a
scheme it is not, the circuit would be reported with that scheme's wiring and
phase margin.  To model a new scheme, add:

1. Its wiring: a
   :class:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.CompensationScheme`
   row, which says which stages invert and which stage outputs each cap
   joins.  The open-loop model reads GBW and phase margin off it, and the slew
   limit reads which cap loads which stage.
2. Its rules: a
   :class:`~circuitgenome.sizer.opamp.physics.loop.compensation.CompensationRules`
   row, listed in
   :data:`~circuitgenome.sizer.opamp.physics.loop.compensation._THREE_STAGE_RULES`
   so ``rules_for`` finds it by name.  Every sizing step reads the row, not
   the name.  Its fields default to the plain rules: ``Cc2 = Cc1/4``, a swing
   floor on both later stages, gate caps read at each device's inversion
   level, no inner-pair search.  Set a field to reuse a rule another scheme
   uses, such as nested Miller's damped inner loop (``inner_gm_ratio``,
   ``inner_zeta``).
3. A re-plan on the sized circuit, if the gm/Id sizer needs one: a function
   in ``gmid/refine/``, listed in
   :data:`~circuitgenome.sizer.opamp.gmid.refine.REFINERS` under the scheme's row.

Adding a circuit type
---------------------

A new family of circuits (the LDO was the second, after the op-amp) is a
circuit type: the synthesizer builds it, the sizer sizes it and the designer
designs it.  It takes code as well as YAML, in four places:

1. **Its templates and module variants.**  A topologies YAML and a modules
   YAML holding only the categories it adds, listed under its name in
   :data:`~circuitgenome.synthesizer.loader.CIRCUIT_TYPE_FILES`; the loader
   merges its modules over the ones it reuses.  A template that contains an
   op-amp names the op-amp's template in an ``embeds`` entry instead of
   repeating its slots and wiring (:ref:`synthesizer-embeds`).
   ``synthesize(circuit_type=…)`` and ``synthesize --type`` then build it
   (:ref:`synthesizer-ldo`).
2. **Its sizer.**  A package under ``sizer/`` with its spec class, its metric
   table of :class:`~circuitgenome.sizer.models.MetricDef` rows and a sizing
   function that returns a :class:`~circuitgenome.sizer.models.SizingResult`
   (the LDO's: :mod:`circuitgenome.sizer.ldo`, :doc:`theory/ldo_sizing`).
3. **Its benches.**  A function that measures a sized circuit in ngspice and
   returns its metrics under the metric table's keys
   (:func:`~circuitgenome.sizer.ldo.verify.simulate_ldo`).
4. **Its record.**  One :class:`~circuitgenome.designer.circuit_types.CircuitType`
   in :data:`~circuitgenome.designer.circuit_types.CIRCUIT_TYPES`: its spec
   loader and class, metric table, best-point criteria, and an evaluate
   function that sizes, measures and judges one candidate, ending in the
   designer's shared judging step.

``design`` and ``circuitgenome design --all --type`` then design it, with the
same accounting, ranking and report as every other type.
``docs/adr/0003-circuit-types-are-records-drawn-from-two-cases.md`` records
why the record holds only what every type needs.

Using custom files at runtime
------------------------------

Pass paths directly to the Python API:

.. code-block:: python

   from circuitgenome.synthesizer.loader import load_modules, load_topologies
   from circuitgenome.synthesizer import enumerate_circuits

   modules = load_modules("my_modules.yaml")
   topologies = load_topologies("my_topologies.yaml")

   for circuit in enumerate_circuits(topologies[0], modules):
       print(circuit.name)
