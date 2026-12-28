Python API
==========

The public API mirrors the modules in the :doc:`Overview <../overview>`.  The
sections below cover each module's entry points; a full pipeline chains them —
synthesize a circuit, recover its structure with the recognizer, size it, or run
the whole flow at once with the designer.

Topology Synthesizer (SYN)
--------------------------

The simplest entry point is
:func:`~circuitgenome.synthesizer.synthesizer.synthesize`.  It loads the
built-in YAML configs, applies your filters, and returns a list of
:class:`~circuitgenome.synthesizer.models.SynthesizedCircuit` objects.

.. code-block:: python

   from circuitgenome import synthesize
   from circuitgenome.synthesizer import to_flat_spice, to_hierarchical_spice

   # Every valid 2-stage single-ended op-amp, with and without an output buffer
   circuits = synthesize({"stages": 2, "output_type": "single_ended"})
   print(f"{len(circuits)} circuits")  # 972

   # Serialize the first circuit
   print(to_flat_spice(circuits[0], name="my_ota"))
   print(to_hierarchical_spice(circuits[0], name="my_ota_hier"))

Supported filter keys for ``synthesize(config)``:

.. list-table::
   :header-rows: 1
   :widths: 25 20 55

   * - Key
     - Type
     - Description
   * - ``topology``
     - str
     - Exact topology name (e.g. ``"one_stage_opamp"``)
   * - ``stages``
     - int
     - Number of amplifier stages (``1``, ``2``, or ``3``)
   * - ``output_type``
     - str
     - ``"single_ended"`` or ``"fully_differential"``
   * - ``compensation_scheme``
     - str
     - 3-stage only: ``"nested_miller"`` or ``"reversed_nested_miller"``

.. code-block:: python

   # All 3-stage single-ended circuits using Reversed Nested Miller Compensation
   circuits = synthesize({
       "stages": 3,
       "output_type": "single_ended",
       "compensation_scheme": "reversed_nested_miller",
   })

   # LDOs instead of op-amps (see the synthesizer page's "LDO circuits")
   ldos = synthesize(circuit_type="ldo")

   # StrongARM and double-tail comparators (see the synthesizer page's "Comparator circuits")
   comparators = synthesize(circuit_type="comparator")

   # Ring VCOs, current-starved and differential (see the synthesizer page's "VCO circuits")
   vcos = synthesize(circuit_type="vco")

   # Sallen-Key and multiple-feedback filters (see "Active filter circuits")
   filters = synthesize(circuit_type="filter")

   # Bandgap references (see "Bandgap reference circuits")
   bandgaps = synthesize(circuit_type="bandgap")

   # Charge pumps (see "Charge pump circuits")
   charge_pumps = synthesize(circuit_type="charge_pump")

   # Sample-and-holds (see "Sample-and-hold circuits")
   sample_holds = synthesize(circuit_type="sample_hold")

Inspecting a circuit
~~~~~~~~~~~~~~~~~~~~~

.. code-block:: python

   c = circuits[0]

   print(c.topology)      # "two_stage_opamp_single_ended"
   print(c.external_ports)  # ["ibias", "in1", "in2", "out", "vdd!", "gnd!"]

   for slot_name, variant in c.variant_map.items():
       print(f"  {slot_name}: {variant.display_name}")

   # Flat device list (after net substitution)
   for ref, device in c.devices:
       print(ref, device.type, device.terminals)

Streaming with ``enumerate_circuits``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For large enumerations, use the iterator API to avoid building the full list
in memory at once:

.. code-block:: python

   from circuitgenome.synthesizer.loader import load_modules, load_topologies
   from circuitgenome.synthesizer import enumerate_circuits, to_flat_spice
   from pathlib import Path

   modules = load_modules()
   topology = next(
       t for t in load_topologies()
       if t.name == "two_stage_opamp_single_ended"
   )

   out_dir = Path("./circuits")
   out_dir.mkdir(exist_ok=True)

   for i, circuit in enumerate(enumerate_circuits(topology, modules), start=1):
       (out_dir / f"circuit_{i:04d}.ckt").write_text(to_flat_spice(circuit))

``enumerate_circuits`` also takes an optional ``config`` dict that opts parked
variants back into the candidate pool:

.. list-table::
   :header-rows: 1
   :widths: 30 15 55

   * - Key
     - Type
     - Description
   * - ``include_unsupported``
     - bool
     - Also enumerate ``unsupported`` variants (unbuildable / mis-modeled,
       e.g. ``inverter_based_input``). Intended for recognizer round-trips.
   * - ``include_infeasible``
     - bool
     - Also enumerate ``bias_infeasible`` variants — functionally-correct
       wiring the default (low-voltage) spec class cannot bias (e.g. the
       stacked-diode cascode tails, issue #111) — and the fully-differential
       combinations whose load has no CMFB input (issue #208). Intended for design-space
       exploration: the circuits build into complete, valid netlists but are
       expected to be rejected at the DC bias gate. See the
       :doc:`Topology Synthesizer module page <../modules/synthesizer>` for the
       tag's semantics.

.. code-block:: python

   # Design-space exploration: keep the functionally-correct but
   # bias-infeasible wirings (stacked-diode cascode tails, etc.)
   dse = enumerate_circuits(topology, modules, config={"include_infeasible": True})
   for circuit in dse:
       ...

(The high-level ``synthesize(config)`` helper only selects topologies; use
``enumerate_circuits`` directly for these enumeration-pool options.)

Using custom YAML definitions
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Pass explicit file paths to load your own module or topology definitions:

.. code-block:: python

   from circuitgenome.synthesizer.loader import load_modules, load_topologies
   from circuitgenome.synthesizer import enumerate_circuits

   modules = load_modules("my_modules.yaml")
   topologies = load_topologies("my_topologies.yaml")

   for circuit in enumerate_circuits(topologies[0], modules):
       print(circuit.name)

See :doc:`../extending` for the YAML schema.

Subcircuit & Functional Block Recognizer (SR / FBR)
---------------------------------------------------

:mod:`circuitgenome.recognizer` recovers a circuit's ``variant_map`` from its
flat SPICE netlist — the structural inverse of ``synthesize`` + ``to_flat_spice``.
It supports every topology template the synthesizer produces, via a 3-layer
pipeline:

**Topology mode** — requires a known topology, recovers the ``variant_map``:

.. code-block:: python

   from circuitgenome.synthesizer.loader import load_modules, load_topologies
   from circuitgenome.synthesizer.synthesizer import enumerate_circuits
   from circuitgenome.synthesizer.netlist import to_flat_spice
   from circuitgenome.recognizer import parse, recognize, assign_slots

   modules = load_modules()
   topology = next(t for t in load_topologies() if t.name == "two_stage_opamp_single_ended")
   circuit = next(enumerate_circuits(topology, modules))

   parsed = parse(to_flat_spice(circuit))
   sr_result = recognize(parsed)
   assert sr_result.unrecognized_devices == []

   fbr_result = assign_slots(sr_result, topology)

   for slot_name, variant in circuit.variant_map.items():
       if variant.category == "bias_generation":
           continue                       # constructed, not a named variant: see below
       recovered = fbr_result.slot_assignments[slot_name].pattern_name
       assert recovered == variant.name

The bias generator is the one slot whose name can differ.  The synthesizer
constructs it per circuit and always calls it ``constructed_bias``.  When all
its legs hang off the NMOS reference, as here, it has the same devices and
wiring as the older ``diode_connected_mosfet_bias`` generator, and the
recognizer reports it under that name; the devices it assigns to the slot are
the same.

**Topology-free mode** — no topology needed; groups structures by functional block:

.. code-block:: python

   from circuitgenome.recognizer import parse, recognize, group_by_category

   netlist_text = to_flat_spice(circuit)          # or any flat op-amp netlist
   parsed = parse(netlist_text)
   sr_result = recognize(parsed)
   fbr_result = group_by_category(sr_result, parsed)

   for circuit_block, categories in fbr_result.groups.items():
       for category, candidates in categories.items():
           print(f"[{circuit_block}] {category}: {candidates[0].name}")

**Sized netlists** — :func:`~circuitgenome.recognizer.netlist_parser.parse` also
accepts the sized dialect real design flows (and CircuitGenome's own sizer) emit:
MOSFET ``W=``/``L=``/``nf=``/``m=`` parameters, real process model names, and
resistor/capacitor value tokens. Sizes ride along on
:attr:`~circuitgenome.synthesizer.models.Device.params`; recognition still matches
on topology, so ``recognize()`` behaves identically to the bare ``nmos``/``pmos``
equivalent:

.. code-block:: python

   from circuitgenome.recognizer import parse, recognize

   netlist = """
   .subckt ota5t in1 in2 out ibias vdd! gnd!
   m3 n1   n1    vdd! vdd! sky130_fd_pr__pfet_01v8 W=6u L=0.5u
   m4 out  n1    vdd! vdd! sky130_fd_pr__pfet_01v8 W=6u L=0.5u
   m1 n1   in1   tail gnd! sky130_fd_pr__nfet_01v8 W=4u L=0.5u nf=2
   m2 out  in2   tail gnd! sky130_fd_pr__nfet_01v8 W=4u L=0.5u nf=2
   m5 tail ibias gnd! gnd! sky130_fd_pr__nfet_01v8 W=8u L=1u
   .ends
   """

   parsed = parse(netlist)

   m1 = next(d for d in parsed.devices if d.ref == "m1")
   print(m1.type)      # "nmos"  — mapped from sky130_fd_pr__nfet_01v8
   print(m1.params)    # {"W": "4u", "L": "0.5u", "nf": "2"}

   names = {s.name for s in recognize(parsed).structures}
   assert "differential_pair_nmos" in names
   assert "current_mirror_pmos" in names

Model names are resolved through
:data:`~circuitgenome.recognizer.netlist_parser.DEFAULT_MODEL_MAP`, which covers the
bare ``nmos``/``pmos`` tokens, the SKY130 primitives, and the GF180MCU core
subcircuits. Pass ``model_map`` to teach the parser process-specific names — your
entries win over the defaults:

.. code-block:: python

   parsed = parse(netlist_text, model_map={"my_fab__nfet_lvt": "nmos"})

See the :doc:`Subcircuit Recognizer (SR) <../modules/subcircuit_recognizer>`
and :doc:`Functional Block Recognizer (FBR) <../modules/functional_block_recognizer>`
module pages for the pattern schema, hooks, and the topology-free
disambiguation algorithm.

Sizer (SZ)
----------

The sizer takes the FBR result (from :func:`~circuitgenome.recognizer.functional_block_recognizer.assign_slots`)
plus a :class:`~circuitgenome.sizer.opamp.models.SizingSpec` and returns minimum
W/L values for every transistor.

.. code-block:: python

   from circuitgenome.synthesizer.loader import load_modules, load_topologies
   from circuitgenome.synthesizer import enumerate_circuits, to_flat_spice
   from circuitgenome.recognizer import parse, recognize
   from circuitgenome.recognizer.functional_block_recognizer import assign_slots
   # Public API is re-exported from the package root (internals live under
   # circuitgenome.sizer.opamp.physics / .square_law / .gmid).
   from circuitgenome.sizer import size_circuit, load_tech, SizingSpec

   # 1. Build / load a netlist and run SR + FBR
   topology = next(
       t for t in load_topologies()
       if t.name == "two_stage_opamp_single_ended"
   )
   circuit = next(enumerate_circuits(topology, load_modules()))
   netlist_text = to_flat_spice(circuit)

   parsed = parse(netlist_text)
   sr_result = recognize(parsed)
   fbr_result = assign_slots(sr_result, topology)

   # 2. Define performance specification
   spec = SizingSpec(
       vdd=5.0,
       vss=0.0,
       ibias=10e-6,          # 10 µA tail current
       cl=20e-12,            # 20 pF load
       second_stage_current_ratio=10.0,
       gain_min_db=80,
       gbw_min_hz=2.5e6,     # 2.5 MHz
       phase_margin_min_deg=60,
       slew_rate_min_vps=3.5e6,  # 3.5 V/µs
       power_max_w=1e-3,
   )

   # 3. Load technology and run the sizer
   tech = load_tech("generic")                # built-in config name, or a YAML path
   result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)

   print(result.solver_status)                # e.g. "OPTIMAL" / "FEASIBLE" / "GMID"
   for ref, s in result.transistors.items():
       print(f"  {ref:30s}  W={s.w_um:.2f} µm  L={s.l_um:.2f} µm  IDS={s.ids_a*1e6:.1f} µA")
   for ref, farads in result.capacitors.items():  # empty when uncompensated
       print(f"  {ref:30s}  C={farads*1e12:.2f} pF")
   print(result.metrics, result.bias_feasible)

``result.metrics`` holds **predicted** metrics — computed from the device model,
never simulated.  SPICE-measured metrics come from ``simulate_metrics`` as a
separate dict; for PTM the ``circuitgenome size`` CLI shows those instead (see
:doc:`cli`).  Pass
``--tech ptm45`` to exercise the gm/Id path.

The spec YAML file (used by the CLI) mirrors ``SizingSpec`` field names
directly.  See ``examples/two_stage_se_specs/spec_generic.yaml`` for an annotated
example.

gm/Id sizing with a foundry PDK (GF180MCU)
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

A technology that carries a gm/Id LUT — the PTM nodes and the foundry PDKs,
**GF180MCU** here — sizes through the gm/Id pipeline instead of the square-law CP-SAT solver: the
same :func:`~circuitgenome.sizer.opamp.sizer.size_circuit` call, just a different
:func:`~circuitgenome.sizer.loader.load_tech` name.  Performance is then
**measured in ngspice** (BSIM4) across process corners rather than estimated
analytically.

.. code-block:: python

   from circuitgenome.sizer import (
       size_circuit, load_tech, SizingSpec, ngspice_available, simulate_metrics,
   )

   # Reuse `parsed`, `sr_result`, `fbr_result`, `topology`, `netlist_text`
   # built in the example above.
   tech = load_tech("gf180mcu")          # GF180MCU 180nm core 3.3V (gm/Id LUT)

   spec = SizingSpec(
       vdd=3.3, vss=0.0, ibias=40e-6, cl=2e-12,
       second_stage_current_ratio=2.0,
       gain_min_db=45, gbw_min_hz=8e5,
       phase_margin_min_deg=60, slew_rate_min_vps=2e5,
   )

   result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec)
   assert result.solver_status == "GMID"        # gm/Id pipeline (LUT present)
   for ref, s in result.transistors.items():
       print(f"  {ref:30s}  W={s.w_um:.2f} µm  L={s.l_um:.2f} µm")
   print("bias_feasible:", result.bias_feasible)

   # Measure performance in ngspice (requires ngspice on PATH). `result.metrics`
   # holds only predicted metrics; simulate_metrics gives the measured ones.
   if ngspice_available():
       nominal = tech.spice_lib.corner                       # "typical"
       at_typ = simulate_metrics(netlist_text, result, tech, spec, corner=nominal)
       print("gain (dB), GBW (Hz) @ typical:", at_typ["gain_db"], at_typ["gbw_hz"])

       # Re-measure the sized design across every configured corner (worst-case).
       for c in tech.spice_lib.corners:                      # typical, ss, ff, sf, fs
           m = simulate_metrics(netlist_text, result, tech, spec, corner=c)
           print(c, m["gain_db"], m["gbw_hz"], m["power_w"])

The gm/Id LUT (``models/gf180mcu_gmid.npz``) is characterized at the ``typical``
corner and drives sizing; the corner loop above re-measures the *sized* design.
:func:`~circuitgenome.sizer.opamp.verify.simulate_metrics` measures gain, GBW,
phase margin, slew rate, power, CMRR, PSRR and output swing.  A value is
``None`` when ngspice cannot extract that metric.  A fully-differential
design's CMRR and PSRR are ``None`` on a technology without mismatch models.

See the :doc:`Sizer (SZ) module page <../modules/sizer>` for the sizer's
constraint-derivation order and CP-SAT linearisation details.

Sizing an LDO
~~~~~~~~~~~~~

An LDO from ``synthesize(circuit_type="ldo")`` is sized from the synthesized
circuit itself, not from a netlist: there is no LDO recognizer yet.  Its
error amplifier goes to the op-amp sizer
(:doc:`../theory/ldo_sizing`).

.. code-block:: python

   from circuitgenome.sizer import LdoSpec, load_tech, ngspice_available, simulate_ldo, size_ldo
   from circuitgenome.synthesizer import synthesize, to_flat_spice

   spec = LdoSpec(vdd=3.3, vref=1.2, vout=1.8, iload_min=10e-6, iload_max=5e-3,
                  cl=1e-6, esr=0.1, ibias=20e-6,
                  dropout_max_v=0.3, loop_gain_min_db=40)
   tech = load_tech("gf180mcu")
   for circuit in synthesize(circuit_type="ldo"):
       result = size_ldo(circuit, tech, spec)
       if result.bias_feasible:
           print(circuit.name, result.metrics["loop_gain_db"], result.metrics["dropout_v"])
           if ngspice_available():               # measured, keyed the same way
               measured = simulate_ldo(to_flat_spice(circuit), result, tech, spec)
               print("  measured:", measured["loop_gain_db"], measured["dropout_v"])

``result.metrics`` holds the predicted ``dropout_v``, ``loop_gain_db``,
``phase_margin_deg``, ``line_reg_v_per_v``, ``load_reg_v_per_a``, ``psrr_db``,
``iq_a``, ``droop_v`` and ``vout_error_v``
(:data:`~circuitgenome.sizer.ldo.models.LDO_METRICS`).  A sizing
whose error amplifier cannot swing the pass gate far enough comes back
``bias_feasible = False``, with the reason in ``result.warnings``.  With a
``phase_margin_min_deg``, the sizer raises the error amplifier's bias current
until the margin is met (within ``iq_max_a``); ``result.ibias_a`` is the
current it settled on, which a testbench must bias the circuit at.
:func:`~circuitgenome.sizer.ldo.verify.simulate_ldo` does, and returns the
measured metrics under the same keys (:doc:`../theory/ldo_sizing`, step 7).

Sizing a comparator
~~~~~~~~~~~~~~~~~~~

A StrongARM or a double-tail comparator from
``synthesize(circuit_type="comparator")`` is sized from the
synthesized circuit too, from one tail current
(:doc:`../theory/comparator_sizing`).

.. code-block:: python

   from circuitgenome.sizer import (ComparatorSpec, load_tech, ngspice_available,
                                    simulate_comparator, size_comparator)
   from circuitgenome.synthesizer import synthesize, to_flat_spice

   spec = ComparatorSpec(vdd=3.3, vcm=1.65, overdrive_v=1e-3, f_clk=100e6,
                         t_rise=100e-12, cl=20e-15, delay_max_s=2e-9, reset_max_s=1e-9)
   tech = load_tech("gf180mcu")
   for circuit in synthesize(circuit_type="comparator"):
       result = size_comparator(circuit, tech, spec)
       if result.bias_feasible:
           print(circuit.name, result.metrics["delay_s"], result.metrics["energy_j"])
           if ngspice_available():               # measured, keyed the same way
               measured = simulate_comparator(to_flat_spice(circuit), result, tech, spec)
               print("  measured:", measured["delay_s"], measured["wrong_decisions"])

``result.metrics`` holds the predicted ``delay_s``, ``energy_j``, ``reset_s``,
``offset_sigma_v``, the two ends of the input common-mode range,
``input_cm_min_v`` and ``input_cm_max_v``, the kickback charge
``kickback_c`` and the input-referred noise ``noise_sigma_v``
(:data:`~circuitgenome.sizer.comparator.models.COMPARATOR_METRICS`).  The
offset is one standard deviation over device mismatch; give the spec an
``offset_max_v`` and the sizer widens the input pair and looks for a sizing
whose offset meets it.  The tail switch's ``ids_a`` is the tail current the
devices were sized for; a switch at the technology's minimum width passes
more.  A comparator whose input pair leaves the tail switch no headroom at
``vcm`` comes back ``bias_feasible = False``, with the reason in
``result.warnings``; a delay or an offset no sizing reaches raises
``ValueError``.
:func:`~circuitgenome.sizer.comparator.verify.simulate_comparator` returns the
measured metrics under the same keys, and ``wrong_decisions``: how many of
its four decisions did not follow the input (:doc:`../theory/comparator_sizing`).
It measures the offset only when the spec bounds it, since that takes a Monte
Carlo over the PDK's mismatch draws; otherwise ``offset_sigma_v`` is ``None``.
The same holds for the input common-mode range, which takes a search over
input levels, and for the noise (``noise_max_v``), which takes a Monte Carlo
over noise realisations.

Sizing a VCO
~~~~~~~~~~~~

A current-starved ring from ``synthesize(circuit_type="vco")`` is sized from
the synthesized circuit too, to reach a frequency at ``vctrl_max`` and stay
under one at ``vctrl_min`` (:doc:`../theory/vco_sizing`).

.. code-block:: python

   from circuitgenome.sizer import VcoSpec, load_tech, ngspice_available, simulate_vco, size_vco
   from circuitgenome.synthesizer import synthesize, to_flat_spice

   spec = VcoSpec(vdd=3.3, vctrl_min=1.0, vctrl_max=3.0, cl=10e-15,
                  f_high_min_hz=300e6, f_low_max_hz=50e6, power_max_w=1e-3)
   tech = load_tech("gf180mcu")
   for circuit in synthesize(circuit_type="vco"):
       try:
           result = size_vco(circuit, tech, spec)
       except ValueError as reason:                       # no sizing reaches the spec
           print(circuit.name, "not sized:", reason)
           continue
       print(circuit.name, result.metrics["f_low_hz"], result.metrics["f_high_hz"])
       if result.bias_feasible and ngspice_available():   # measured, keyed the same way
           measured = simulate_vco(to_flat_spice(circuit), result, tech, spec)
           print("  measured:", measured["f_high_hz"], measured["not_oscillating"])

``result.metrics`` holds the predicted ``f_low_hz``, ``f_high_hz``,
``power_w``, the tuning curve's ``kvco_hz_per_v``, ``kvco_linearity`` and
``supply_pushing_hz_per_v``, and the thermal noise's ``period_jitter_s`` and
``phase_noise_dbc_hz``
(:data:`~circuitgenome.sizer.vco.models.VCO_METRICS`).  A ring
whose ``vctrl_min`` does not turn its starving devices on comes back
``bias_feasible = False``.  A spec no starving length reaches raises
``ValueError``: a ``f_low_max_hz`` it cannot get under, or a control range
over which the ring does not swing rail to rail at any length.  That happens
here to the 3-stage ring that is starved on the NMOS side only.  :func:`~circuitgenome.sizer.vco.verify.simulate_vco`
returns the measured metrics under the same keys, and ``not_oscillating``: the
control voltages at which the ring did not oscillate rail to rail
(:doc:`../theory/vco_sizing`).  It measures the tuning gain, the linearity
and the supply sensitivity only when the spec bounds them, since they take
more runs.

Sizing an active filter
~~~~~~~~~~~~~~~~~~~~~~~

A filter from ``synthesize(circuit_type="filter")`` is sized from the
synthesized circuit too: its op-amp by the op-amp sizer, then its network
for the cutoff and the corner (:doc:`../theory/filter_sizing`).

.. code-block:: python

   from circuitgenome.sizer import (
       FilterSpec, load_tech, ngspice_available, simulate_filter, size_filter)
   from circuitgenome.synthesizer import synthesize, to_flat_spice

   spec = FilterSpec(vdd=3.3, f_cutoff_hz=100e3, ibias=20e-6, cl=5e-12,
                     f_cutoff_error_max=0.05, stopband_atten_min_db=35.0)
   tech = load_tech("gf180mcu")
   for circuit in synthesize({"topology": "sallen_key_lowpass_two_stage"},
                             circuit_type="filter"):
       result = size_filter(circuit, tech, spec)
       print(circuit.name, result.metrics["f_cutoff_error"], result.ibias_a)
       if result.bias_feasible and ngspice_available():   # measured, keyed the same way
           measured = simulate_filter(to_flat_spice(circuit), result, tech, spec)
           print("  measured:", measured["f_cutoff_error"], measured["stopband_atten_db"])

``result.metrics`` holds the predicted ``f_cutoff_error``, ``gain_error_db``,
``peaking_db``, ``stopband_atten_db`` and ``power_w``
(:data:`~circuitgenome.sizer.filter.models.FILTER_METRICS`), and
``result.ibias_a`` the bias current the sizer kept, which may be above the
spec's ``ibias``; no raise is kept that takes the predicted power past
``power_max_w``.  A cutoff no network of on-chip resistors and capacitors
makes raises ``ValueError``.

A high-pass template (``sallen_key_highpass_two_stage`` and its like) takes
a spec with ``response="highpass"``; its passband gain is then read at
``passband_freq_hz``, a decade above the cutoff by default, and its stopband
a decade below (:ref:`filter-sizing-highpass`).  A spec for the other
response than the template's raises ``ValueError``.
:func:`~circuitgenome.sizer.filter.verify.simulate_filter` returns the
measured metrics under the same keys, read off the same frequencies by the
same reader as the prediction.

Sizing a bandgap reference
~~~~~~~~~~~~~~~~~~~~~~~~~~

A bandgap from ``synthesize(circuit_type="bandgap")`` is sized from the
synthesized circuit too: its two resistors from the PNP's table, its three
current sources, then its op-amp by the op-amp sizer
(:doc:`../theory/bandgap_sizing`).

.. code-block:: python

   from circuitgenome.sizer import (
       BandgapSpec, load_tech, ngspice_available, simulate_bandgap, size_bandgap)
   from circuitgenome.synthesizer import synthesize, to_flat_spice

   spec = BandgapSpec(vdd=3.3, ibias=10e-6, cl=1e-12,
                      temp_drift_max_ppm_per_c=50.0, line_reg_max_v_per_v=0.005)
   tech = load_tech("gf180mcu")
   for circuit in synthesize(circuit_type="bandgap"):
       result = size_bandgap(circuit, tech, spec)
       print(circuit.name, result.metrics["temp_drift_ppm_per_c"], result.bjt_counts)
       if ngspice_available():                            # measured, keyed the same way
           measured = simulate_bandgap(to_flat_spice(circuit), result, tech, spec)
           print("  measured:", measured["temp_drift_ppm_per_c"], measured["notes"])

``result.metrics`` holds the predicted ``vref_error_v``,
``temp_drift_ppm_per_c``, ``line_reg_v_per_v``, ``psrr_db``,
``supply_current_a`` and ``phase_margin_deg``
(:data:`~circuitgenome.sizer.bandgap.models.BANDGAP_METRICS`), and
``result.bjt_counts`` how many unit PNPs the group has.  The technology must
have a PNP table; of the built-in ones only ``gf180mcu`` does.  A spec that
takes a PNP outside that table, by its current or its temperature range,
raises ``ValueError`` (:ref:`what the table covers <bandgap-sizing-table>`).
:func:`~circuitgenome.sizer.bandgap.verify.simulate_bandgap` returns the
measured metrics under the same keys.  It first switches the bandgap on,
its supply rising from 0 V at the spec's lowest temperature; one whose
output does not arrive has ``started`` false, every metric ``None`` and the
note ``"does not start up"``.  When that run gives no result (ngspice
failed or ran out of time), ``started`` is ``None`` instead and the note
says the start-up was not simulated: nothing is known about the circuit.

Sizing a charge pump
~~~~~~~~~~~~~~~~~~~~

A charge pump from ``synthesize(circuit_type="charge_pump")`` is sized from
the synthesized circuit as well: its current sources from the gm/Id table,
its switches from the I–V table, and a trim on the currents it predicts
(:doc:`../theory/charge_pump_sizing`).

.. code-block:: python

   from circuitgenome.sizer import (
       ChargePumpSpec, load_tech, ngspice_available, simulate_charge_pump, size_charge_pump)
   from circuitgenome.synthesizer import synthesize, to_flat_spice

   spec = ChargePumpSpec(vdd=3.3, ibias=10e-6, icp=50e-6, vout_min=0.5, vout_max=2.8,
                         t_pulse=10e-9, current_mismatch_max=0.05)
   tech = load_tech("gf180mcu")
   for circuit in synthesize(circuit_type="charge_pump"):
       result = size_charge_pump(circuit, tech, spec)
       print(circuit.name, result.metrics["current_mismatch"], result.margins)
       if ngspice_available():                            # measured, all five metrics
           measured = simulate_charge_pump(to_flat_spice(circuit), result, tech, spec)
           print("  measured:", measured["current_mismatch"], measured["pulse_charge_error"])

``result.metrics`` holds the predicted ``current_error``,
``current_mismatch`` and ``power_w``.  The other two of
:data:`~circuitgenome.sizer.charge_pump.models.CHARGE_PUMP_METRICS`,
``pulse_charge_error`` and ``net_charge_c``, are not predicted:
:func:`~circuitgenome.sizer.charge_pump.verify.simulate_charge_pump` measures
all five, under the same keys.  The
technology must have a gm/Id table and an I–V table.  An output range that
leaves a branch too little room gives a result with no sizes and a warning
that names the branch.

Sizing a sample-and-hold
~~~~~~~~~~~~~~~~~~~~~~~~

A sample-and-hold from ``synthesize(circuit_type="sample_hold")`` is sized
from the synthesized circuit too: its follower by the op-amp sizer, then its
switch and its hold capacitor (:doc:`../theory/sample_hold_sizing`).

.. code-block:: python

   from circuitgenome.sizer import (
       SampleHoldSpec, load_tech, ngspice_available, simulate_sample_hold, size_sample_hold)
   from circuitgenome.synthesizer import synthesize, to_flat_spice

   spec = SampleHoldSpec(vdd=3.3, ibias=20e-6, cl=1e-12, vin_min=1.3, vin_max=2.0,
                         t_track=1e-6, t_hold=1e-6, settle_tol=1e-3,
                         acquisition_time_max_s=300e-9, pedestal_max_v=5e-3)
   tech = load_tech("gf180mcu")
   for circuit in synthesize(circuit_type="sample_hold"):
       result = size_sample_hold(circuit, tech, spec)
       print(circuit.name, result.metrics["acquisition_time_s"],
             result.capacitors["c1_hold_capacitor"])
       if ngspice_available():                            # measured, keyed the same way
           measured = simulate_sample_hold(to_flat_spice(circuit), result, tech, spec)
           print("  measured:", measured["acquisition_time_s"], measured["pedestal_v"])

``result.metrics`` holds the predicted ``acquisition_time_s``, ``pedestal_v``,
``tracking_error_v`` and ``power_w``
(:data:`~circuitgenome.sizer.sample_hold.models.SAMPLE_HOLD_METRICS`), and
``result.capacitors`` the hold capacitor the sizer chose, with a two-stage
follower's compensation capacitor beside it.  A follower that is
still moving when the track phase ends has an acquisition time of ``None``.
:func:`~circuitgenome.sizer.sample_hold.verify.simulate_sample_hold` returns
the measured metrics under the same keys, from five track-and-hold cycles.
The technology must have a gm/Id table and an I–V table.

Designer (DES)
--------------

:func:`~circuitgenome.designer.designer.design` runs the whole flow — synthesize
→ size → SPICE-verify → export — against a target spec and returns a
:class:`~circuitgenome.designer.models.DesignReport` of the designs that meet it.
It needs a technology with a gm/Id LUT (default ``gf180mcu``), so ngspice must be
on ``PATH``.

.. code-block:: python

   from circuitgenome.designer import design

   report = design(
       "examples/two_stage_se_specs/spec_gf180.yaml",  # SizingSpec or YAML path
       "designs/",                                     # output directory
       templates=["two_stage_opamp_single_ended"],     # None → every template
       limit=100,                                      # circuits per template
       workers=4,                                      # parallel processes
       progress=print,                                 # optional progress callback
       retarget_rounds=3,                              # re-size a miss up to 3 times (0 = off)
       knob_search_budget=10,                          # then search its knobs (0 = off)
   )

   print(len(report.solutions), "designs meet the spec")
   for name, stats in report.stats.items():
       print(f"  {name}: {stats.accepted}/{stats.enumerated} accepted")

   # LDOs: every LDO template, to an LdoSpec (or its YAML path)
   ldos = design("ldo_spec.yaml", "ldos/", circuit_type="ldo")

Each accepted design's sized netlist is written under ``output_dir`` and
described by a :class:`~circuitgenome.designer.models.DesignSolution` in
``report.solutions``; ``report.best_points`` maps each ranking criterion to its
winning solution.  ``retarget_rounds`` turns on the retarget loop
(:doc:`../theory/retarget_loop`): each solution records the rounds it took
in ``retarget_rounds``, and each template's ``accepted_by_retarget`` counts the
circuits accepted only because of it.  ``knob_search_budget`` turns on the
knob search (:doc:`../theory/knob_search`) for a circuit that still misses the
spec, with that many bench sets, its first sizing's included; 10 is the
recommended budget, and it needs ``pip install 'circuitgenome[optimize]'``.  Each solution records the new
bench sets the search spent on it in ``knob_search_sims``, and each template's
``accepted_by_knob_search`` counts the circuits accepted only because of it.

A run designs one circuit type, read from ``templates`` or named with
``circuit_type`` (``"opamp"`` by default); ``report.circuit_type`` records it.
An LDO run's solutions carry ``ibias_a``, the bias current their sized
netlist must run at.  It takes ``retarget_rounds`` and
``knob_search_budget`` too (:doc:`../modules/designer`, *Designing LDOs*).

Single-circuit mode (OPT)
-------------------------

:func:`~circuitgenome.designer.single_circuit.optimize` searches one circuit's
design knobs with CMA-ES for its best design by one objective, with the spec
as a hard constraint, and writes that design the way ``design`` does
(:doc:`../theory/single_circuit_mode`).  It needs ngspice on ``PATH`` and
``pip install 'circuitgenome[optimize]'``.

.. code-block:: python

   from circuitgenome.designer import optimize

   if __name__ == "__main__":          # needed when workers > 1
       result = optimize(
           "circuits/two_stage_opamp_single_ended/circuit_0026_flat.ckt",  # flat, unsized netlist
           "two_stage_opamp_single_ended",             # its topology template
           "spec.yaml",                                # SizingSpec or YAML path
           "best/",                                    # output directory
           objective="most_robust",                    # a BEST_CRITERIA name
           budget=300,                                 # bench sets, the start's included
           workers=10,                                 # parallel processes (default 1)
           seed=0,                                     # same seed, same run
           progress=print,                             # a line per generation
       )
       best = result.trace[result.best]
       print(result.met, result.stop, result.bench_sets, best.worst_margin)

``result`` is an :class:`~circuitgenome.sizer.opamp.optimize.OptimizeResult`:
the best point's sizing and measurement, whether it meets the spec (``met``),
why the run stopped, and ``trace``, every point the run tried as an
:class:`~circuitgenome.sizer.opamp.optimize.OptimizePoint`.  The files in
``best/`` are ``<name>_sized.ckt`` (with its PDK-native sibling on a foundry
technology) and ``<name>_trace.json``, named after the netlist file:
``circuit_0026_flat`` here.
The best point is written even when nothing meets the spec.  The objectives
are the keys of :data:`~circuitgenome.sizer.opamp.models.BEST_CRITERIA`.
``workers`` only speeds a run up: up to the 8 to 12 points of a generation
help, and the same seed gives the same run at any number of workers.  Worker
processes are started fresh, so a script that passes ``workers`` above 1 must
call ``optimize`` under ``if __name__ == "__main__":``.

To search a circuit you have already parsed and recognised, call
:func:`~circuitgenome.sizer.opamp.optimize.optimize_knobs`; it writes no
files.

Visualizer (VIS)
----------------

The Visualizer is an interactive Streamlit UI, not a library API.  Launch it
with ``circuitgenome visualize`` (see :doc:`cli`); to build circuits
programmatically, use the Topology Synthesizer API above.
