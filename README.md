<p align="center">
  <img src="docs/images/logo_transparent.png" alt="CircuitGenome logo" width="300"/>
</p>

<p align="center">
  <em>Modular synthesis, recognition, and sizing of analog circuits.</em>
</p>

<p align="center">
  <strong>100,000+ circuits</strong> across eight circuit types, built from one pool of building blocks.
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-yellow.svg" alt="License: MIT"/></a>
  <a href="https://circuitgenome.readthedocs.io/en/latest/index.html"><img src="https://img.shields.io/readthedocs/circuitgenome" alt="Documentation"/></a>
  <a href="https://pypi.org/project/circuitgenome/"><img src="https://img.shields.io/pypi/v/circuitgenome" alt="PyPI"/></a>
  <a href="https://pypi.org/project/circuitgenome/"><img src="https://img.shields.io/pypi/pyversions/circuitgenome" alt="Python versions"/></a>
</p>

CircuitGenome is a Python toolkit for **analog circuit topology synthesis,
sizing, and recognition**. It takes a modular approach: a complete circuit is
assembled from independent *functional building blocks* — for an op-amp, the
differential pair, load, tail current, bias, compensation, and output stage. By
enumerating every valid combination of block implementations, the tool
generates **more than 100,000 structurally distinct netlists** for dataset
generation, automated design exploration, or topology studies
([count per circuit type](https://circuitgenome.readthedocs.io/en/latest/overview.html#overview-circuit-counts)).

It started with op-amps and now covers **eight circuit types**: op-amps,
low-dropout regulators (LDOs), clocked comparators, ring VCOs, active filters,
bandgap references, charge pumps, and sample-and-holds (see
[Supported Circuit Types](#supported-circuit-types)). The newer types reuse the
op-amp's blocks: an LDO, for example, is an op-amp working as the error
amplifier, plus a pass device and a feedback network.

The toolkit works in both directions of the design problem. Going **forward**, it
constructs and sizes circuits from building blocks and a performance
specification. Going **backward**, it reads a flat op-amp SPICE netlist and
recovers its structure — identifying subcircuits (differential pairs, current
mirrors, cascode loads, bias generators, CMFB, compensation) and assigning each
to its functional role. An end-to-end designer chains these layers together,
keeping only the circuits whose **ngspice-measured** metrics meet the spec.

## Key Features

- **Eight circuit types** — op-amps, LDOs, comparators, ring VCOs, active
  filters, bandgap references, charge pumps, and sample-and-holds
  ([full list](#supported-circuit-types)).
- **Topology synthesis** — enumerate every valid circuit of a type from modular
  building blocks and emit flat or hierarchical SPICE netlists.
- **Subcircuit & functional-block recognition** — recover structure and slot
  assignments from a flat op-amp SPICE netlist.
- **Initial sizing** — compute minimum op-amp transistor W/L values that satisfy
  DC specs (gain, GBW, phase margin, slew rate, CMRR) via an OR-Tools CP-SAT
  solver and a gm/Id flow; every other circuit type has its own sizer.
- **End-to-end designer** — enumerate, size, simulate, and keep only the designs
  that pass **ngspice-measured** metrics, for every circuit type.
- **Simulator-in-the-loop sizing** — re-size an op-amp or LDO that misses its
  spec in ngspice (`--retarget-rounds`, `--knob-search-budget`), or search one
  op-amp's knobs with CMA-ES (`circuitgenome optimize`).
- **Extensible with no code** — add new module variants by editing a YAML file.

> Have a question? [Start a discussion or open an issue on GitHub](https://github.com/analog-ml/CircuitGenome/issues).

## Supported Circuit Types

Each circuit type has its own topology templates, performance spec, sizer, and
ngspice benches. Pick one with `--type`:

| Circuit type | `--type` | Topology templates | Metrics measured in ngspice |
|---|---|---|---|
| Op-amp | `opamp` | One-, two-, and three-stage (NMC / RNMC), single-ended and fully differential, with or without an output buffer | Gain, GBW, phase margin, slew rate, power, CMRR, PSRR, output swing |
| Low-dropout regulator (LDO) | `ldo` | One- or two-stage error amplifier with a PMOS or NMOS pass device; buffered and capacitor-less variants | Dropout, loop gain, phase margin, line and load regulation, quiescent current, PSRR, load-transient droop, output error |
| Clocked comparator | `comparator` | StrongARM and double-tail latches, with or without output buffers | Decision delay, energy per decision, reset time, offset, noise, input common-mode range, kickback charge |
| Ring VCO | `vco` | Current-starved rings of 3 or 5 stages; differential rings of 3 or 4 stages | Frequency range, power, tuning gain and linearity, supply sensitivity, period jitter, phase noise |
| Active filter | `filter` | Second-order Sallen-Key and multiple-feedback, low-pass and high-pass, around a one-stage, two-stage or buffered two-stage op-amp | Cutoff error, passband gain error, peaking, stopband attenuation, power |
| Bandgap reference | `bandgap` | A one-stage op-amp steering PMOS current sources over a PNP core | Output error, temperature drift, line regulation, PSRR, supply current, phase margin |
| Charge pump | `charge_pump` | Up and down current sources, switched at the drain or at the source | Current error, up/down mismatch, pulse charge error, net charge, power |
| Sample-and-hold | `sample_hold` | A sampling switch, a hold capacitor, and a one-stage or two-stage op-amp follower | Acquisition time, pedestal, tracking error, power |

- `circuitgenome synthesize --type <type> --list-topologies` prints a type's
  template names.
- `synthesize` and `design` work for every type. `recognize`, `size`, and
  `optimize` start from a netlist and work for op-amps only; the retarget loop
  and the knob search cover op-amps and LDOs.
- Every type designs on GF180MCU, the default technology; LDOs, comparators,
  and ring VCOs also on SkyWater sky130. Example specs are under `examples/`.

## 📖 Documentation

Full user guide, API reference, and design theory live in the Sphinx docs:

<p>
  <a href="https://circuitgenome.readthedocs.io/en/latest/index.html">
    <img src="https://img.shields.io/badge/%F0%9F%93%96_Read_the_Docs-circuitgenome.readthedocs.io-blue?style=for-the-badge" alt="Read the Docs"/>
  </a>
</p>

## Installation

```bash
pip install circuitgenome
```

Or install from source:

```bash
git clone https://github.com/analog-ml/CircuitGenome.git
cd CircuitGenome
pip install -e .
```

Requires Python 3.9+. PyYAML, NumPy and OR-Tools (for the sizer) are installed
automatically.

Every command that simulates (`design`, `optimize`, and `size` on a PTM node or
a foundry PDK) also needs [ngspice](https://ngspice.sourceforge.io/) on your
`PATH`. It is not a Python package: install it with your system's package
manager, for example `sudo apt-get install ngspice` or `brew install ngspice`.

The knob search (`design --knob-search-budget`) and `circuitgenome optimize`
need the `optimize` extra:

```bash
pip install 'circuitgenome[optimize]'
```

## Getting Started

Synthesize every two-stage single-ended op-amp of one template. This works
straight after `pip install circuitgenome`, with no simulator:

```bash
circuitgenome synthesize --topology two_stage_opamp_single_ended --output-dir circuits/
```

Then run the end-to-end designer: enumerate a topology, size each candidate,
simulate with ngspice, and export the designs that meet your spec. The example
specs are in this repository's `examples/` folder, which the PyPI package does
not include, so clone the repository first (or copy the spec file you need):

```bash
git clone https://github.com/analog-ml/CircuitGenome.git
cd CircuitGenome
circuitgenome design --spec examples/two_stage_se_specs/spec_gf180.yaml \
    --topology two_stage_opamp_single_ended \
    --output-dir designs/ --limit 200 --workers 4
```

The other circuit types run the same way: name a template with `--topology`,
or design every template of a type with `--all --type`:

```bash
circuitgenome design --all --type ldo --spec examples/ldo_specs/spec_gf180.yaml \
    --output-dir ldos/ --limit 20
```

For the full CLI reference, Python API, and worked examples, see the
[documentation](https://circuitgenome.readthedocs.io/en/latest/index.html).

## Contributing

CircuitGenome is an open research project and contributions are very welcome —
new module variants, topology templates, recognizer patterns, sizing
heuristics, bug fixes, and documentation improvements.

- Browse or open issues: <https://github.com/analog-ml/CircuitGenome/issues>
- Fork the repo, create a feature branch, and open a pull request against `main`.
- Run the test suite before submitting: `uv run pytest tests/ -v` (uv installs
  pytest from the `dev` dependency group on first run).
- Adding a new module variant usually needs **no code changes** — just edit
  `opamp_modules.yaml` (see the docs for details).

## References

1. **A Data-Driven Analog Circuit Synthesizer with Automatic Topology Selection
   and Sizing** — S. Poddar, A. F. Budak, L. Zhao, C.-H. Hsu, S. Maji, K. Zhu,
   Y. Jia, D. Z. Pan. *Design, Automation & Test in Europe (DATE)*, 2024.
2. **FUBOCO: Structure Synthesis of Basic Op-Amps by FUnctional BlOck
   COmposition** — I. Abel, H. Graeb. *ACM Transactions on Design Automation of
   Electronic Systems (TODAES)*, 2022.
3. **A Functional Block Decomposition Method for Automatic Op-Amp Design** —
   I. Abel, M. Neuner, H. Graeb. *Integration, the VLSI Journal* (Elsevier), 2022.
4. **Constraint-Programmed Initial Sizing of Analog Operational Amplifiers** —
   I. Abel, M. Neuner, H. Graeb. *IEEE International Conference on Computer
   Design (ICCD)*, 2019.
