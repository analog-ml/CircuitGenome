from __future__ import annotations
import argparse
import io
import sys
from collections import Counter
from pathlib import Path

from .sizer import BEST_CRITERIA
from .synthesizer import enumerate_circuits, to_flat_spice, to_hierarchical_spice
from .synthesizer.loader import CIRCUIT_TYPE_FILES, load_circuit_type, load_topologies


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    """Read the command line: which command to run, and its options.

    :param argv: the command-line words after the program name; ``None``
        reads them from ``sys.argv``.
    :returns: the parsed options; ``command`` names the chosen command.
    """
    parser = argparse.ArgumentParser(
        prog="circuitgenome",
        description="Analog circuit topology synthesizer",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    synth = sub.add_parser("synthesize", help="Generate circuit variants")
    synth.add_argument("--type", default="opamp", choices=list(CIRCUIT_TYPE_FILES),
                       dest="circuit_type", help="Circuit type (default: opamp)")
    synth.add_argument("--stages", type=int, choices=[1, 2, 3],
                       help="Number of stages (1, 2, or 3)")
    synth.add_argument("--output-type", choices=["single_ended", "fully_differential"],
                       dest="output_type", help="Output topology type")
    synth.add_argument("--topology", help="Exact topology name to use")
    synth.add_argument("--format", choices=["flat", "hierarchical", "both"],
                       default="flat", help="SPICE output format (default: flat)")
    synth.add_argument("--output-dir", type=Path, default=Path("."),
                       dest="output_dir", help="Parent directory for per-topology output folders (default: .)")
    synth.add_argument("--list-topologies", action="store_true", dest="list_topologies",
                       help="Print available topology names and exit")
    synth.add_argument("--list-modules", action="store_true", dest="list_modules",
                       help="Print available module variants and exit")
    synth.add_argument("--dry-run", action="store_true", dest="dry_run",
                       help="Print summary without writing files")
    synth.add_argument("--include-infeasible", action="store_true",
                       dest="include_infeasible",
                       help="Also enumerate bias-infeasible variants "
                            "(functionally-correct wiring the default spec "
                            "class cannot bias, e.g. stacked-diode cascode "
                            "tails or FD circuits without a CMFB). For "
                            "design-space exploration.")

    sub.add_parser("visualize", help="Launch the topology visualizer (Streamlit web UI)")

    recog = sub.add_parser("recognize", help="Identify functional blocks in a SPICE netlist")
    recog.add_argument("netlist_file", type=Path, metavar="NETLIST",
                       help="Path to the flat SPICE netlist file")
    recog.add_argument("--topology", help="Topology name for FBR slot assignment")

    size = sub.add_parser("size", help="Compute initial transistor W/L values from a performance spec")
    size.add_argument("netlist_file", type=Path, metavar="NETLIST",
                      help="Path to the flat SPICE netlist file")
    size.add_argument("--topology", required=True, help="Topology name (required for sizing)")
    size.add_argument("--tech", type=Path, dest="tech_file",
                      help="Technology YAML config (default: built-in generic)")
    size.add_argument("--spec", type=Path, dest="spec_file", required=True,
                      help="Performance specification YAML file")
    size.add_argument("--time-limit", type=float, default=30.0, dest="time_limit",
                      help="CP-SAT solver time limit in seconds (default: 30)")
    size.add_argument("--simulate", action="store_true",
                      help="After sizing, verify metrics with an ngspice simulation "
                           "(same technology) and print analytical vs SPICE")

    design = sub.add_parser(
        "design",
        help="Synthesize + size + SPICE-verify circuits against a spec, and "
             "export the designs that meet it")
    which = design.add_mutually_exclusive_group(required=True)
    which.add_argument("--topology", help="Topology template name to design")
    which.add_argument("--all", action="store_true", dest="all_templates",
                       help="Design every topology template of --type")
    design.add_argument("--type", choices=list(CIRCUIT_TYPE_FILES), dest="circuit_type",
                        help="Circuit type: with --all, which templates to design "
                             "(default: opamp); with --topology, read from the "
                             "template and only checked")
    design.add_argument("--spec", type=Path, dest="spec_file", required=True,
                        help="Performance specification YAML file")
    design.add_argument("--output-dir", "-o", type=Path, dest="output_dir",
                        required=True,
                        help="Directory for the sized netlists and report.json")
    design.add_argument("--tech", default="gf180mcu",
                        help="Technology YAML config or built-in name "
                             "(default: gf180mcu; needs a gm/Id LUT)")
    design.add_argument("--limit", type=int,
                        help="Evaluate at most N circuits per template "
                             "(default: exhaustive)")
    design.add_argument("--workers", type=int, default=1,
                        help="Parallel worker processes (default: 1)")
    design.add_argument("--include-infeasible", action="store_true",
                        dest="include_infeasible",
                        help="Also evaluate bias-infeasible variants "
                             "(functionally-correct wiring the default spec "
                             "class cannot bias, e.g. stacked-diode cascode "
                             "tails or FD circuits without a CMFB). For "
                             "design-space exploration; these are "
                             "expected to be rejected at the DC bias gate.")
    design.add_argument("--retarget-rounds", type=int, default=0,
                        dest="retarget_rounds", metavar="N",
                        help="Re-size a simulated circuit that missed only "
                             "metrics the sizer steers on at corrected "
                             "targets, up to N times; op-amps and LDOs "
                             "(default: 0, off)")
    design.add_argument("--knob-search-budget", type=int, default=0,
                        dest="knob_search_budget", metavar="N",
                        help="Search the sizer's design knobs of a simulated "
                             "circuit that still misses the spec, spending up "
                             "to N bench sets on it, its first sizing's "
                             "included; op-amps and LDOs (default: 0, off; "
                             "10 recommended; needs circuitgenome[optimize])")

    optimize = sub.add_parser(
        "optimize",
        help="Search one circuit's design knobs for its best design that meets "
             "a spec (single-circuit mode)")
    optimize.add_argument("netlist_file", type=Path, metavar="NETLIST",
                          help="Path to the circuit's flat, unsized SPICE netlist")
    optimize.add_argument("--topology", required=True,
                          help="Topology template the circuit was built from")
    optimize.add_argument("--spec", type=Path, dest="spec_file", required=True,
                          help="Performance specification YAML file (a hard "
                               "constraint)")
    optimize.add_argument("--output-dir", "-o", type=Path, dest="output_dir",
                          required=True,
                          help="Directory for the best sized netlist and the "
                               "trace JSON")
    optimize.add_argument("--tech", default="gf180mcu",
                          help="Technology YAML config or built-in name "
                               "(default: gf180mcu; needs a gm/Id LUT)")
    optimize.add_argument("--objective", default="most_robust",
                          choices=list(BEST_CRITERIA),
                          help="What the best design is best at, among those "
                               "that meet the spec (default: most_robust)")
    optimize.add_argument("--budget", type=int, default=300, metavar="N",
                          help="Spend at most N bench sets, the start's "
                               "included (default: 300)")
    optimize.add_argument("--workers", type=int, default=1,
                          help="Parallel worker processes (default: 1; up to "
                               "the 8 to 12 points of a generation speed it up)")
    optimize.add_argument("--seed", type=int, default=0,
                          help="Seed of the search: the same seed gives the same "
                               "run at any --workers (default: 0)")

    return parser.parse_args(argv)


def _cmd_synthesize(args: argparse.Namespace) -> None:
    """Run ``synthesize``: write every circuit of the chosen topologies as
    SPICE netlists, or only list the topologies or the module variants.

    Exits 1 when no topology matches the filters.

    :param args: the parsed ``synthesize`` options.
    """
    modules, topologies = load_circuit_type(args.circuit_type)

    if args.list_topologies:
        for t in topologies:
            info = f"stages={t.config.get('stages')}, output={t.config.get('output_type')}"
            if t.config.get("compensation_scheme"):
                info += f", compensation={t.config['compensation_scheme']}"
            print(f"  {t.name}  ({info})")
        return

    if args.list_modules:
        for category, variants in sorted(modules.items()):
            print(f"\n[{category}]")
            for v in variants:
                print(f"  {v.name} — {v.display_name}")
        return

    # Filter topologies
    filtered = topologies
    if args.topology:
        filtered = [t for t in filtered if t.name == args.topology]
    if args.stages:
        filtered = [t for t in filtered if t.config.get("stages") == args.stages]
    if args.output_type:
        filtered = [t for t in filtered if t.config.get("output_type") == args.output_type]

    if not filtered:
        print("No topologies match the given filters.", file=sys.stderr)
        sys.exit(1)

    enum_config = {"include_infeasible": args.include_infeasible}
    total = 0
    for topology in filtered:
        topology_dir = args.output_dir / topology.name
        if not args.dry_run:
            topology_dir.mkdir(parents=True, exist_ok=True)
        print(f"\nTopology: {topology.name}")
        count = 0
        for circuit in enumerate_circuits(topology, modules, config=enum_config):
            count += 1
            total += 1
            short_name = f"circuit_{count:04d}"

            if args.dry_run:
                continue

            if args.format in ("flat", "both"):
                flat_path = topology_dir / f"{short_name}_flat.ckt"
                flat_path.write_text(to_flat_spice(circuit, name=short_name), encoding="utf-8")

            if args.format in ("hierarchical", "both"):
                hier_path = topology_dir / f"{short_name}_hier.ckt"
                hier_path.write_text(to_hierarchical_spice(circuit, name=short_name), encoding="utf-8")

        print(f"  Generated {count} circuits")

    print(f"\nTotal: {total} circuits", end="")
    if args.dry_run:
        print(" (dry run — no files written)")
    else:
        print(f" written to {args.output_dir}/")


def _read_netlist(path: Path):
    """Read and parse a netlist file, or exit with the parser's reason.

    :param path: The flat SPICE netlist file.
    :returns: ``(netlist text, parsed netlist)``.  A netlist the parser
        refuses is reported as an error, and the command exits 1.
    """
    from .recognizer import parse

    netlist_text = path.read_text(encoding="utf-8")
    try:
        return netlist_text, parse(netlist_text)
    except ValueError as e:
        print(f"Error: {path.name}: {e}", file=sys.stderr)
        sys.exit(1)


def _cmd_recognize(args: argparse.Namespace) -> None:
    """Run ``recognize``: print the building blocks found in a netlist.

    With ``--topology`` it also prints which block fills each slot of that
    template; without it, the blocks grouped by category.  Exits 1 for an
    unknown topology.

    :param args: the parsed ``recognize`` options.
    """
    from .recognizer import recognize, assign_slots, group_by_category

    _netlist_text, parsed = _read_netlist(args.netlist_file)
    sr_result = recognize(parsed)

    print(f"Netlist: {args.netlist_file.name}")
    print(f"\nRecognized structures ({len(sr_result.structures)}):")
    for s in sr_result.structures:
        device_names = ", ".join(d.ref for d in s.devices)
        print(f"  [{s.category}]  {s.name}  (devices: {device_names})")

    if sr_result.unrecognized_devices:
        print(f"\nUnrecognized devices ({len(sr_result.unrecognized_devices)}):")
        for d in sr_result.unrecognized_devices:
            print(f"  {d.ref} ({d.type})")
    else:
        print("\nUnrecognized devices: none")

    if not args.topology:
        fbr_result = group_by_category(sr_result, parsed)
        print("\nFunctional block groups (topology-free):")
        for cb, categories in fbr_result.groups.items():
            print(f"\n  [{cb}]")
            for cat, structs in categories.items():
                devices = ", ".join(d.ref for d in structs[0].devices)
                print(f"    {cat:<32}  {structs[0].name}  (devices: {devices})")
        return

    _require_opamp_template(args.topology)
    topology = next((t for t in load_topologies() if t.name == args.topology), None)
    if topology is None:
        print(f"Unknown topology: {args.topology}", file=sys.stderr)
        sys.exit(1)

    fbr_result = assign_slots(sr_result, topology)

    print(f"\nSlot assignments (topology: {args.topology}):")
    for slot in topology.slots:
        assignment = fbr_result.slot_assignments.get(slot.name)
        if assignment:
            devices = ", ".join(d.ref for d in assignment.structure.devices)
            print(f"  {slot.name:<32}  {assignment.pattern_name}  (devices: {devices})")
        else:
            print(f"  {slot.name:<32}  (unassigned)")

    if fbr_result.unassigned_structures:
        print(f"\nUnassigned structures ({len(fbr_result.unassigned_structures)}):")
        for s in fbr_result.unassigned_structures:
            print(f"  {s.name}  [{s.category}]")


def _cmd_size(args: argparse.Namespace) -> None:
    """Run ``size``: size an op-amp netlist for a spec and print the result.

    Prints each transistor's size and bias, the passive values, a
    feasibility verdict and the performance against the spec.  Exits 1 for
    an unknown topology, a technology the sizer does not support, a spec no
    sizing meets, or a technology measured with ngspice when ngspice is not
    installed.

    :param args: the parsed ``size`` options.
    """
    from .recognizer import recognize, assign_slots
    from .sizer import load_spec, load_tech, size_circuit, UnsupportedTechError

    _require_opamp_template(args.topology)
    netlist_text, parsed = _read_netlist(args.netlist_file)
    sr_result = recognize(parsed)

    topology = next((t for t in load_topologies() if t.name == args.topology), None)
    if topology is None:
        print(f"Unknown topology: {args.topology}", file=sys.stderr)
        sys.exit(1)

    fbr_result = assign_slots(sr_result, topology)

    tech = load_tech(args.tech_file)  # None → built-in generic
    spec = load_spec(args.spec_file)

    try:
        result = size_circuit(parsed, sr_result, fbr_result, topology, tech, spec,
                              time_limit_s=args.time_limit)
    except UnsupportedTechError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    # Ground the feasibility verdict in the SPICE DC operating point: the analytical
    # bias check only validates the input-pair tail, so it false-positives on circuits
    # whose downstream stages don't bias. Automatic when ngspice is available; the
    # analytical verdict stands when it isn't.
    if result.transistors and result.bias_feasible:
        from .sizer import ngspice_available, check_bias_soundness
        if ngspice_available():
            ok, reason = check_bias_soundness(netlist_text, result, tech, spec)
            if not ok:
                result.bias_feasible = False
                result.warnings.append(reason)

    print(f"Netlist: {args.netlist_file.name}  |  Topology: {args.topology}")
    print(f"Tech: {tech.name}")
    print(f"\nSolver: {result.solver_status}")

    for w in result.warnings:
        print(f"⚠ {w}")

    if not result.transistors:
        print("No feasible sizing found — relax the performance spec or widen the W/L grid.")
        sys.exit(1)

    print("\nTransistor sizing:")
    for ref, s in result.transistors.items():
        print(f"  {ref:<30}  W={s.w_um:.3f}µm  L={s.l_um:.3f}µm  "
              f"IDS={s.ids_a*1e6:.2f}µA  VGS={s.vgs_v:.3f}V  VDS_sat={s.vds_sat_v:.3f}V")

    for ref, farads in result.capacitors.items():
        print(f"  {ref:<30}  C={farads*1e12:.2f}pF")
    for ref, ohms in result.resistors.items():
        print(f"  {ref:<30}  R={ohms/1e3:.2f}kΩ")

    # Show the performance section whenever we have a sizing to report. For PTM
    # the numbers come from ngspice (simulate_metrics, below); the generic path
    # reads the analytical result.metrics — so the gate keys off the sizing, not
    # the analytical estimate.
    if result.transistors:
        from .sizer import OPAMP_METRIC, OPAMP_METRICS
        # Feasibility verdict drives how (and whether) metrics are shown:
        #   INFEASIBLE — bias point collapses → metrics are meaningless, suppress them.
        #   MARGINAL   — biases but misses spec → metrics are real, show with ✗.
        #   FEASIBLE   — biases and meets spec → normal ✓ table.
        failing = [k for k, m in (result.margins or {}).items() if m < 0]
        if not result.bias_feasible:
            print("\nFeasibility: INFEASIBLE — bias point cannot be established.")
            for w in result.warnings:
                if any(t in w for t in ("cascode", "headroom", "collapse", "SPICE bias")):
                    print(f"  ↳ {w}")
            print("  Performance not evaluated; run --simulate to measure the "
                  "actual operating point.")
        elif tech.spice_model or tech.spice_lib:
            # The technology has a real device model (BSIM4 card or foundry PDK), so
            # the analytical metrics (square-law / single-pole) would mismatch it.
            # Measure performance directly with ngspice instead — the SPICE numbers
            # are the sole source of truth, with no analytical fallback.
            from .sizer import ngspice_available, simulate_metrics
            if not ngspice_available():
                print(f"\nError: tech {tech.name} measures performance with ngspice, "
                      "which was not found on PATH. Install it (e.g. `brew install "
                      "ngspice`) and rerun.", file=sys.stderr)
                sys.exit(1)
            sim = simulate_metrics(netlist_text, result, tech, spec)
            rows = []
            any_fail = False
            for metric in OPAMP_METRICS:
                label, unit, is_min = metric.label, metric.display_unit, metric.is_min
                scale = metric.display_scale
                raw = sim.get(metric.key)
                spec_val = getattr(spec, metric.spec_field, None)
                if raw is None:
                    rows.append(f"  {label:<22} {'n/a':<16}  "
                                "[ngspice could not extract this metric]")
                    continue
                val_str = f"{raw * scale:.2f} {unit}"
                if spec_val is not None:
                    margin = (raw - spec_val) if is_min else (spec_val - raw)
                    any_fail = any_fail or margin < 0
                    op = "≥" if is_min else "≤"
                    spec_str = f"[spec {op} {spec_val * scale:.2f} {unit}]"
                    sign = "+" if margin >= 0 else ""
                    margin_str = f"margin {sign}{margin * scale:.2f} {unit}"
                    status = "✓" if margin >= 0 else "✗"
                    rows.append(f"  {label:<22} {val_str:<16}  {spec_str:<30}  "
                                f"{margin_str}  {status}")
                else:
                    rows.append(f"  {label:<22} {val_str}")
            verdict = ("MARGINAL — biases, but does not meet spec"
                       if any_fail else "FEASIBLE")
            print(f"\nFeasibility: {verdict}")
            print("\nPerformance metrics (ngspice / BSIM4):")
            for row in rows:
                print(row)
            for note in sim.get("notes", []) or []:
                print(f"  ⓘ {note}")
            # Foundry PDKs (spice_lib): re-measure the sized design across process
            # corners for worst-case visibility (sizing stays at the nominal corner).
            if tech.spice_lib and len(tech.spice_lib.corners) > 1:
                corners = tech.spice_lib.corners
                per = {c: simulate_metrics(netlist_text, result, tech, spec, corner=c)
                       for c in corners}
                print(f"\nCorner verification (re-measured; sized at "
                      f"{tech.spice_lib.corner}):")
                print("  " + f"{'metric':<16}" + "".join(f"{c:>10}" for c in corners))
                _CORNER_ROWS = [
                    ("gain_db", "Gain (dB)"), ("gbw_hz", "GBW (MHz)"),
                    ("phase_margin_deg", "PM (deg)"), ("slew_rate_vps", "Slew (V/µs)"),
                    ("power_w", "Power (mW)"), ("cmrr_db", "CMRR (dB)"),
                    ("psrr_db", "PSRR+ (dB)"), ("output_swing_max_v", "Swing hi (V)"),
                    ("output_swing_min_v", "Swing lo (V)"),
                ]
                for key, lbl in _CORNER_ROWS:
                    scale = OPAMP_METRIC[key].display_scale
                    cells = ""
                    for c in corners:
                        v = per[c].get(key)
                        cells += (f"{v * scale:>10.2f}" if v is not None
                                  else f"{'n/a':>10}")
                    print(f"  {lbl:<16}{cells}")
        else:
            verdict = ("MARGINAL — biases, but does not meet spec (see ⚠ above)"
                       if failing else "FEASIBLE")
            print(f"\nFeasibility: {verdict}")
            print("\nPerformance metrics:")
            for key, raw in result.metrics.items():
                metric = OPAMP_METRIC[key]
                label, unit, _is_min = metric.label, metric.display_unit, metric.is_min
                scale = metric.display_scale
                val_str = f"{raw * scale:.2f} {unit}"
                spec_val = getattr(spec, metric.spec_field, None)
                margin = result.margins.get(key)
                if spec_val is not None and margin is not None:
                    op = "≥" if _is_min else "≤"
                    spec_str = f"[spec {op} {spec_val * scale:.2f} {unit}]"
                    sign = "+" if margin >= 0 else ""
                    margin_str = f"margin {sign}{margin * scale:.2f} {unit}"
                    status = "✓" if margin >= 0 else "✗"
                    print(f"  {label:<22} {val_str:<16}  {spec_str:<30}  {margin_str}  {status}")
                else:
                    print(f"  {label:<22} {val_str}")

    if args.simulate and (tech.spice_model or tech.spice_lib):
        print("\n(--simulate is redundant for this technology: the metrics above are "
              "already measured with ngspice.)")
    elif args.simulate:
        from .sizer import ngspice_available, simulate_metrics
        print("\nSPICE verification (ngspice):")
        if not result.bias_feasible:
            print("  Bias point infeasible — 'analytical' not evaluated; the "
                  "'SPICE' column is the measured operating point.")
        if not ngspice_available():
            print("  ngspice not found on PATH — install it (e.g. `brew install ngspice`).")
        else:
            sim = simulate_metrics(args.netlist_file.read_text(encoding="utf-8"), result, tech, spec)
            from .sizer import OPAMP_METRICS
            # this table's own number format per metric
            formats = {"gain_db": "{:.2f}", "gbw_hz": "{:.3f}", "slew_rate_vps": "{:.3f}",
                       "power_w": "{:.4f}", "output_swing_max_v": "{:.3f}",
                       "output_swing_min_v": "{:.3f}"}
            print(f"  {'metric':<20}{'analytical':>15}{'SPICE':>15}{'Δ':>10}")
            for metric in OPAMP_METRICS:
                key, label, unit = metric.key, metric.label, metric.display_unit
                scl, fmt = metric.display_scale, formats.get(key, "{:.1f}")
                a = result.metrics.get(key) if result.bias_feasible else None
                s = sim.get(key)
                a_str = f"{fmt.format(a*scl)} {unit}" if a is not None else "n/a"
                s_str = f"{fmt.format(s*scl)} {unit}" if s is not None else "n/a"
                if a not in (None, 0) and s is not None:
                    d_str = f"{(s-a)/abs(a)*100:+.0f}%"
                else:
                    d_str = "—"
                print(f"  {label:<20}{a_str:>15}{s_str:>15}{d_str:>10}")
            for note in sim.get("notes", []) or []:
                print(f"  ⓘ {note}")
            print("  (SPICE = best-effort cross-check; FD AC metrics may show n/a)")


def _lower_first(label: str) -> str:
    """A metric label for the middle of a sentence: its first letter in lower
    case, unless it starts an acronym (``"Open-loop gain"`` -> ``"open-loop
    gain"``, ``"GBW"`` stays).

    :param label: the metric's label.
    :returns: the label, maybe with its first letter lowered.
    """
    return label if label[1:2].isupper() else label[:1].lower() + label[1:]


def _require_opamp_template(name: str) -> None:
    """Exit with the reason when a netlist command is given another circuit
    type's template (:func:`~.designer.circuit_types.require_opamp_template`).

    :param name: the template name the command was given.
    """
    from .designer.circuit_types import require_opamp_template

    try:
        require_opamp_template(name)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)


def _cmd_design(args: argparse.Namespace) -> None:
    """Run ``design``: design the chosen templates against a spec and print
    a summary of the run.

    The summary gives the count of circuits at each outcome per template,
    the most common rejection reasons and the best design points.  Exits 1
    when the designer refuses the run.

    :param args: the parsed ``design`` options.
    """
    from .designer import design

    templates = None if args.all_templates else [args.topology]
    try:
        report = design(args.spec_file, args.output_dir, templates=templates,
                        tech=args.tech, limit=args.limit, workers=args.workers,
                        include_infeasible=args.include_infeasible,
                        progress=print, retarget_rounds=args.retarget_rounds,
                        knob_search_budget=args.knob_search_budget,
                        circuit_type=args.circuit_type)
    except (RuntimeError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    total = sum(s.enumerated for s in report.stats.values())
    accepted = len(report.solutions)

    print(f"\nDesign summary (tech: {report.tech}, circuit type: {report.circuit_type}):")
    print(f"  {'template':<44}{'evaluated':>10}{'sizing✗':>9}{'bias✗':>7}"
          f"{'spec✗':>7}{'unverif✗':>10}{'error':>7}{'accepted':>10}")
    for name, st in report.stats.items():
        print(f"  {name:<44}{st.enumerated:>10}{st.sizing_failed:>9}"
              f"{st.bias_infeasible:>7}{st.spec_failed:>7}{st.unverified:>10}"
              f"{st.errors:>7}{st.accepted:>10}")
    rate = (accepted / total * 100) if total else 0.0
    print(f"\n  {accepted}/{total} circuits meet the spec ({rate:.1f}%)  |  "
          f"runtime {report.runtime_s:.1f}s")
    if args.retarget_rounds:
        retargeted = sum(s.accepted_by_retarget for s in report.stats.values())
        print(f"  {retargeted} of them only after retargeting "
              f"(at most {args.retarget_rounds} rounds each)")
    if args.knob_search_budget:
        searched = sum(s.accepted_by_knob_search for s in report.stats.values())
        print(f"  {searched} of them only after the knob search "
              f"(at most {args.knob_search_budget} bench sets each)")
    if report.unverified_specs:
        print(f"  ⚠ rejected candidates had constrained spec(s) ngspice could "
              f"not measure: {', '.join(report.unverified_specs)}")
    for name, st in report.stats.items():
        if st.rejection_reasons:
            print(f"\n  Top rejection reasons — {name}:")
            for reason, n in list(st.rejection_reasons.items())[:5]:
                print(f"    {n:>6}  {reason}")

    if report.best_points:
        from .designer.circuit_types import CIRCUIT_TYPES
        ctype = CIRCUIT_TYPES[report.circuit_type]
        by_key = {m.key: m for m in ctype.metrics}
        print("\nBest design points:")
        for crit, (key, pick_max) in ctype.best_criteria.items():
            sol = report.best_points.get(crit)
            if key is None or sol is None or sol.metrics.get(key) is None:
                continue
            metric = by_key[key]
            label = f"{'Highest' if pick_max else 'Lowest'} {_lower_first(metric.label)}"
            print(f"  {label:<26} {sol.topology}/{sol.name}  "
                  f"({sol.metrics[key] * metric.display_scale:.2f} {metric.display_unit})")
        robust = report.best_points.get("most_robust")
        if robust is not None:
            print(f"  {'Most robust':<26} {robust.topology}/{robust.name}  "
                  f"(worst-case margin +{robust.worst_margin * 100:.0f}%)")

    if accepted:
        print(f"\nSized netlists + report.json written to {args.output_dir}/")
    else:
        print(f"\nNo circuit met the spec — report.json written to "
              f"{args.output_dir}/ (relax the spec or try other templates).")


def _cmd_optimize(args: argparse.Namespace) -> None:
    """Run ``optimize``: search one circuit's design knobs and print the
    best point found.

    Prints why the search stopped, the best point's metrics against the
    spec, and the knobs it moved from their defaults.  Exits 1 when the
    optimizer refuses the run.

    :param args: the parsed ``optimize`` options.
    """
    from .designer import optimize
    from .sizer import OPAMP_METRICS, describe_point, load_spec

    try:
        result = optimize(args.netlist_file, args.topology, args.spec_file,
                          args.output_dir, tech=args.tech, objective=args.objective,
                          budget=args.budget, workers=args.workers, seed=args.seed,
                          progress=print)
    except (RuntimeError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        sys.exit(1)

    spec = load_spec(args.spec_file)
    stopped = Counter(p.status for p in result.trace if p.status != "measured")
    line = (f"\nStopped ({result.stop}): {result.bench_sets} bench sets, "
            f"{len(result.trace)} points")
    if stopped:
        line += "; stopped before their bench: " + ", ".join(
            f"{n} {status}" for status, n in stopped.most_common())
    print(line)
    best = result.trace[result.best]
    print(f"Best point: #{best.index} (generation {best.generation}), "
          f"{describe_point(best, spec, args.objective)}")
    for metric in OPAMP_METRICS:
        value, limit = best.measured.get(metric.key), getattr(spec, metric.spec_field)
        if value is None and limit is None:
            continue
        scale, unit = metric.display_scale, metric.display_unit
        shown = "n/a" if value is None else f"{value * scale:.2f} {unit}"
        row = f"  {metric.label:<22} {shown:<14}"
        if limit is not None:
            bound = f"[spec {'≥' if metric.is_min else '≤'} {limit * scale:.2f} {unit}]"
            row += f"  {bound:<20}"
            margin = best.margins.get(metric.key)
            if margin is not None:
                row += f"  {margin:+.1%} {'✓' if margin >= 0 else '✗'}"
        print(row.rstrip())
    moved = [f"{k.name} {k.default:g} → {best.knobs[k.name]:g}"
             for k in result.knobs if best.knobs[k.name] != k.default]
    print("  knobs moved: " + (", ".join(moved) if moved else "none (the default sizing)"))

    if result.sizing is None:
        print(f"\nNo point could be sized: only the trace is written to "
              f"{args.output_dir}/")
    elif result.met:
        print(f"\nBest sized netlist + trace written to {args.output_dir}/")
    else:
        print(f"\nNo point met the spec: the closest one's sized netlist + trace "
              f"written to {args.output_dir}/")


def _cmd_visualize(args: argparse.Namespace) -> None:
    """Run ``visualize``: start the Streamlit topology visualizer.

    Exits 1 when Streamlit (the ``viz`` extra) is not installed.

    :param args: the parsed ``visualize`` options (it has none; unused).
    """
    try:
        import streamlit.web.cli as stcli
    except ImportError:
        print("The visualizer requires the 'viz' extra: pip install circuitgenome[viz]", file=sys.stderr)
        sys.exit(1)

    app_path = Path(__file__).parent / "visualizer" / "app.py"
    sys.argv = ["streamlit", "run", str(app_path)]
    stcli.main()


def _print_as_utf8() -> None:
    """Switch standard output and standard error to UTF-8.

    The reports print symbols (Ω, ✓, ⚠) that a legacy code page cannot encode,
    and Windows gives a redirected or piped stream such a code page.  A stream
    that is not a text file (a notebook's or a test's stand-in) encodes
    nothing, so it is left alone.

    :returns: nothing.
    """
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")


def main(argv: list[str] | None = None) -> None:
    """The ``circuitgenome`` command: parse the command line and run the
    chosen command.

    :param argv: the command-line words after the program name; ``None``
        reads them from ``sys.argv``.
    """
    _print_as_utf8()
    args = _parse_args(argv)
    if args.command == "synthesize":
        _cmd_synthesize(args)
    elif args.command == "visualize":
        _cmd_visualize(args)
    elif args.command == "recognize":
        _cmd_recognize(args)
    elif args.command == "size":
        _cmd_size(args)
    elif args.command == "design":
        _cmd_design(args)
    elif args.command == "optimize":
        _cmd_optimize(args)


if __name__ == "__main__":
    main()
