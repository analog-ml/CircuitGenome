#!/usr/bin/env python3
"""Regenerate the spec-sweep page for the docs.

Runs the designer's acceptance gate (``circuitgenome design``: size, bias
check, SPICE-measure, compare with the spec) on a fixed-seed random sample of
circuits from every topology template, once for each spec in
``docs/spec_sweep/specs.yaml``, and snapshots which topologies meet each spec:

* ``docs/spec_sweep/tables.inc`` -- provenance, the spec table and the
  per-spec / per-template statistics, ``.. include::``-d by the hand-written
  ``docs/spec_sweep.rst`` (which carries the commentary);
* ``docs/spec_sweep/*.svg`` -- the figures.

The sample is the prediction-error page's (same seed, same per-template
draw), so every spec is tried on the same circuits.  Sizing and simulating
takes seconds per circuit, hours for the whole sweep, so the work is split in
two.  ``run`` appends one CSV row per circuit to
``docs/spec_sweep/results/<spec>/<template>.csv`` (checked in); it skips
circuits already present, so a killed run resumes where it stopped, and
spec/template pairs can run as separate processes in parallel.  ``render``
rebuilds the tables and figures from those CSVs in seconds::

    python scripts/gen_spec_sweep.py run [--spec NAME ...] [--template NAME ...]
    python scripts/gen_spec_sweep.py render

``render`` needs matplotlib (``uv sync --group docs-data``); the Sphinx build
itself does not -- it only includes the checked-in outputs.
"""
from __future__ import annotations

import argparse
import csv
import json
import os
import subprocess
import sys
import time
from collections import Counter
from datetime import date
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parent))
from gen_prediction_error import ordered_templates, sample_indices  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DOCS = ROOT / "docs"
DATA_DIR = DOCS / "spec_sweep"
SPECS_FILE = DATA_DIR / "specs.yaml"
RESULTS_DIR = DATA_DIR / "results"
RUN_INFO = DATA_DIR / "run.json"
TABLES = DATA_DIR / "tables.inc"  # not .rst: Sphinx must not build it standalone

TECH = "gf180mcu"
N_PER_TEMPLATE = 100
SEED = 0  # the prediction-error page's seed, so both pages sample the same circuits

# Designer outcome stages, in the order the gate reaches them.
STAGES = ("accepted", "spec_failed", "unverified", "bias_infeasible",
          "sizing_failed", "errors")
STAGE_LABELS = {"accepted": "Accepted", "spec_failed": "Missed a spec",
                "unverified": "Unverified", "bias_infeasible": "Bias-infeasible",
                "sizing_failed": "Sizing failed", "errors": "Error"}

# Measured metric key → (column label, display unit, scale from SI).
METRICS: dict[str, tuple[str, str, float]] = {
    "gain_db": ("Gain", "dB", 1.0),
    "gbw_hz": ("GBW", "MHz", 1e-6),
    "phase_margin_deg": ("PM", "°", 1.0),
    "slew_rate_vps": ("SR", "V/µs", 1e-6),
    "cmrr_db": ("CMRR", "dB", 1.0),
    "psrr_db": ("PSRR", "dB", 1.0),
    "power_w": ("Power", "mW", 1e3),
}

# The designer's spec_failed detail for a candidate its analytic gain gate
# stops before SPICE (issue #125); counted as a gain miss.
ANALYTIC_GAIN_GATE = "analytic gain_db"

COLUMNS = (["template", "index", "variants", "stage", "detail", "seconds"]
           + [f"meas_{k}" for k in METRICS])


def load_specs(path: Path = SPECS_FILE) -> dict:
    """Each spec's :class:`~circuitgenome.sizer.SizingSpec` field values.

    :param path: the specs YAML (shared ``conditions`` plus one entry per spec).
    :returns: ``{spec name: {SizingSpec field: value}}``, in file order, each
        entry merged over the shared conditions.
    """
    data = yaml.safe_load(path.read_text(encoding="utf-8"))
    return {name: {**data["conditions"], **targets}
            for name, targets in data["specs"].items()}


# --------------------------------------------------------------------- run --

def _evaluate(index, netlist_text, variants, topology, tech, spec) -> dict:
    """Run one circuit through the designer's gate and flatten it to a CSV row.

    :param index: the circuit's 1-based enumeration index in its template.
    :param netlist_text: the circuit's flat SPICE netlist.
    :param variants: slot name → variant name.
    :param topology: the circuit's :class:`TopologyTemplate`.
    :param tech: the :class:`TechParams` to size in.
    :param spec: the :class:`SizingSpec` to meet.
    :returns: the CSV row (see :data:`COLUMNS`).
    """
    from circuitgenome.designer.designer import _evaluate_candidate

    t0 = time.monotonic()
    outcome = _evaluate_candidate((index, netlist_text, variants),
                                  topology, tech, spec)
    row = {"template": topology.name, "index": index,
           "variants": ";".join(f"{s}={v}" for s, v in variants.items()),
           "stage": outcome.stage, "detail": outcome.detail,
           "seconds": round(time.monotonic() - t0, 1)}
    row.update({f"meas_{k}": outcome.metrics.get(k) for k in METRICS})
    return row


def _provenance(n: int, seed: int) -> dict:
    """What the sweep depends on, recorded in ``run.json`` for the page header.

    :param n: circuits sampled per template.
    :param seed: sampling seed.
    :returns: tech, sample settings, commit, ngspice version and date.
    """
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                            capture_output=True, text=True).stdout.strip()
    ngspice = subprocess.run(["ngspice", "-v"], capture_output=True,
                             text=True).stdout
    version = next((ln.strip("* ").split(":")[0].strip()
                    for ln in ngspice.splitlines() if "ngspice-" in ln), "ngspice")
    return {"tech": TECH, "n_per_template": n, "seed": seed, "commit": commit,
            "ngspice": version, "date": date.today().isoformat()}


def run(spec_names: list[str] | None, templates: list[str] | None,
        n: int, seed: int) -> None:
    """Evaluate the sample against each spec, appending to the per-spec CSVs.

    :param spec_names: specs to run, or ``None`` for every spec in the file.
    :param templates: templates to run, or ``None`` for all.
    :param n: circuits sampled per template.
    :param seed: sampling seed.
    """
    from circuitgenome.sizer import SizingSpec, load_tech, ngspice_available
    from circuitgenome.synthesizer import enumerate_circuits, to_flat_spice
    from circuitgenome.synthesizer.loader import load_modules, load_topologies

    if not ngspice_available():
        raise SystemExit("ngspice not found on PATH")
    specs = load_specs()
    unknown = set(spec_names or []) - set(specs)
    if unknown:
        raise SystemExit(f"unknown spec(s) {sorted(unknown)}; see {SPECS_FILE}")
    info = _provenance(n, seed)
    if RUN_INFO.exists():
        old = json.loads(RUN_INFO.read_text(encoding="utf-8"))
        keys = ("tech", "n_per_template", "seed")
        if any(old[k] != info[k] for k in keys):
            raise SystemExit(f"{RUN_INFO} was sampled with different settings "
                             f"{ {k: old[k] for k in keys} }; delete "
                             f"{RESULTS_DIR} and {RUN_INFO} to start afresh")
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    # Atomic, so parallel processes never read it half-written.
    tmp = RUN_INFO.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8")
    tmp.replace(RUN_INFO)

    tech, modules = load_tech(TECH), load_modules()
    for spec_name, fields in specs.items():
        if spec_names and spec_name not in spec_names:
            continue
        spec = SizingSpec(**fields)
        for topology in load_topologies():
            if templates and topology.name not in templates:
                continue
            path = RESULTS_DIR / spec_name / f"{topology.name}.csv"
            path.parent.mkdir(exist_ok=True)
            done = {int(r["index"]) for r in _read_csv(path)}
            count = sum(1 for _ in enumerate_circuits(topology, modules))
            todo = set(sample_indices(count, n, seed, topology.name)) - done
            print(f"{spec_name}/{topology.name}: {len(todo)} to evaluate "
                  f"({len(done)} already done)", flush=True)
            if not todo:
                continue
            new_file = not path.exists()
            with path.open("a", newline="", encoding="utf-8") as f:
                writer = csv.DictWriter(f, fieldnames=COLUMNS)
                if new_file:
                    writer.writeheader()
                for i, circuit in enumerate(enumerate_circuits(topology, modules), 1):
                    if i not in todo:
                        continue
                    variants = {s: v.name for s, v in circuit.variant_map.items()
                                if v is not None}
                    row = _evaluate(i, to_flat_spice(circuit, name=f"circuit_{i:05d}"),
                                    variants, topology, tech, spec)
                    writer.writerow(row)
                    f.flush()
                    todo.discard(i)
                    print(f"  {spec_name} #{i:05d} {row['stage']:<16} "
                          f"{row['seconds']:>6.1f}s  ({len(todo)} left)", flush=True)
                    if not todo:
                        break


# ------------------------------------------------------------------ analysis --

def _read_csv(path: Path) -> list[dict]:
    """The rows of one results CSV, or none when it does not exist yet."""
    if not path.exists():
        return []
    with path.open(newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _num(text: str | None) -> float | None:
    """A CSV cell as a float, or ``None`` for an empty / ``None`` cell."""
    return float(text) if text not in (None, "", "None") else None


def load_rows(results_dir: Path = RESULTS_DIR) -> list[dict]:
    """Every CSV row, tagged with its spec, metric columns parsed to floats.

    :param results_dir: the directory holding one sub-directory per spec.
    :returns: one dict per evaluated circuit, with a ``spec`` key added.
    """
    rows = []
    for path in sorted(results_dir.glob("*/*.csv")):
        for r in _read_csv(path):
            r["spec"] = path.parent.name
            r["index"] = int(r["index"])
            for k in METRICS:
                r[f"meas_{k}"] = _num(r[f"meas_{k}"])
            rows.append(r)
    return rows


def missed_metrics(row: dict) -> list[str]:
    """The metric keys a ``spec_failed`` circuit missed.

    :param row: one results row.
    :returns: the missed metric keys; ``["gain_db"]`` for a circuit the
        analytic gain gate stopped before SPICE; empty for any other stage.
    """
    if row["stage"] != "spec_failed":
        return []
    if row["detail"].startswith(ANALYTIC_GAIN_GATE):
        return ["gain_db"]
    _, _, listed = row["detail"].partition("missed spec(s): ")
    return [k.strip() for k in listed.split(",") if k.strip()]


def stage_counts(rows: list[dict]) -> Counter:
    """How many of ``rows`` ended at each designer stage.

    :param rows: results rows.
    :returns: stage → count, with every stage in :data:`STAGES` present.
    """
    counts = Counter({s: 0 for s in STAGES})
    counts.update(r["stage"] for r in rows)
    return counts



def reached_spec_gate(row: dict) -> bool:
    """Whether a circuit sized, biased and was compared against the spec.

    :param row: one results row.
    :returns: ``True`` for the accepted, spec-failed and unverified stages.
    """
    return row["stage"] in ("accepted", "spec_failed", "unverified")


# -------------------------------------------------------------------- render --

def _list_table(header: list[str], body: list[list[str]], widths: str) -> list[str]:
    """A reStructuredText ``list-table`` with one header row."""
    lines = [".. list-table::", "   :header-rows: 1", f"   :widths: {widths}", ""]
    for row in [header] + body:
        lines.append(f"   * - {row[0]}")
        lines.extend(f"     - {cell}" for cell in row[1:])
    return lines + [""]


def _fmt_value(metric: str, value: float | None) -> str:
    """A measured or target value in the metric's display unit, or ``—``."""
    if value is None:
        return "—"
    scaled = value * METRICS[metric][2]
    return f"{scaled:.2f}" if abs(scaled) < 10 else f"{scaled:.1f}"


def _pct(part: int, whole: int) -> str:
    """``part`` as a whole-number percentage of ``whole``, or ``—`` for none."""
    return f"{100 * part / whole:.0f} %" if whole else "—"


# Spec field of each measured metric, for the spec table.
SPEC_FIELDS = {"gain_db": "gain_min_db", "gbw_hz": "gbw_min_hz",
               "phase_margin_deg": "phase_margin_min_deg",
               "slew_rate_vps": "slew_rate_min_vps", "cmrr_db": "cmrr_min_db",
               "psrr_db": "psrr_min_db", "power_w": "power_max_w"}


def _median(values: list[float]) -> float | None:
    """The median of ``values``, or ``None`` for an empty list."""
    s = sorted(values)
    if not s:
        return None
    mid = len(s) // 2
    return s[mid] if len(s) % 2 else (s[mid - 1] + s[mid]) / 2


def render_tables(rows: list[dict], specs: dict, info: dict, fig_rel: str) -> str:
    """The generated reStructuredText: provenance, specs, results, figures.

    :param rows: every results row (see :func:`load_rows`).
    :param specs: the spec definitions (see :func:`load_specs`).
    :param info: the run provenance from ``run.json``.
    :param fig_rel: the figure directory relative to the *including* page.
    :returns: the text of ``tables.inc``.
    """
    names = [s for s in specs if any(r["spec"] == s for r in rows)]
    templates = ordered_templates(rows)
    by_spec = {s: [r for r in rows if r["spec"] == s] for s in names}
    cond = next(iter(specs.values()))
    out = [
        ".. DO NOT EDIT -- generated by scripts/gen_spec_sweep.py.",
        ".. Regenerate with `python scripts/gen_spec_sweep.py render`;",
        ".. re-sample with its `run` command (hours of ngspice).",
        "",
        "Run",
        "---",
        "",
        f"* **Technology:** ``{info['tech']}`` (gm/Id sizer, foundry PDK at its",
        "  nominal corner)",
        f"* **Conditions, every spec:** VDD {cond['vdd']:g} V, VSS {cond['vss']:g} V,",
        f"  load {cond['cl'] * 1e12:g} pF, bias current as in the spec table;",
        "  no output-swing target",
        f"* **Sample:** {info['n_per_template']} circuits per template, drawn at",
        f"  random (seed {info['seed']}) from each template's full enumeration —",
        "  the same circuits for every spec; a smaller template is taken whole",
        f"* **Run:** commit ``{info['commit']}``, {info['ngspice']},",
        f"  {info['date']}",
        "",
        "Specs",
        "-----",
        "",
        "Every target is a minimum except power, a maximum.  *Bias* is the",
        "external bias current the sizer scales every branch current from.",
        "",
    ]
    out += _list_table(
        ["#", "Spec", "Bias (µA)"]
        + [f"{lbl} ({unit})" for lbl, unit, _ in METRICS.values()],
        [[str(i), f"``{s}``", f"{specs[s]['ibias'] * 1e6:g}"]
         + [_fmt_value(k, specs[s].get(SPEC_FIELDS[k])) for k in METRICS]
         for i, s in enumerate(specs, 1)],
        "4 16 8 " + " ".join(["9"] * len(METRICS)))

    out += ["Outcomes per spec", "-----------------", "",
            "Where each sampled circuit stopped in the designer's gate, all",
            "templates pooled.  *Templates* counts the templates with at least",
            "one accepted design.", "",
            f".. image:: {fig_rel}/outcomes.svg",
            "   :alt: Stacked bars of the designer outcome shares per spec",
            "   :width: 100%", ""]
    body = []
    for s in names:
        c = stage_counts(by_spec[s])
        n_templates = len({r["template"] for r in by_spec[s] if r["stage"] == "accepted"})
        body.append([f"``{s}``", str(len(by_spec[s])),
                     f"**{c['accepted']}**", _pct(c["accepted"], len(by_spec[s])),
                     f"{n_templates}/{len(templates)}"]
                    + [str(c[st]) for st in STAGES[1:]])
    out += _list_table(["Spec", "Sampled", "Accepted", "Rate", "Templates"]
                       + [STAGE_LABELS[st] for st in STAGES[1:]],
                       body, "16 9 9 8 10 10 10 10 10 8")

    out += ["Accepted designs per template", "-----------------------------", "",
            "Accepted circuits out of each template's sample.", "",
            f".. image:: {fig_rel}/acceptance.svg",
            "   :alt: Heatmap of the accepted share per template and spec",
            "   :width: 100%", ""]
    body = []
    for t in templates:
        cells = []
        for s in names:
            sampled = [r for r in by_spec[s] if r["template"] == t]
            cells.append(str(sum(r["stage"] == "accepted" for r in sampled)))
        n = sum(r["template"] == t for r in by_spec[names[0]])
        body.append([f"``{t}`` ({n})"] + cells)
    body.append(["**All templates**"]
                + [f"**{stage_counts(by_spec[s])['accepted']}**" for s in names])
    out += _list_table(["Template (sampled)"] + [f"``{s}``" for s in names], body,
                       "30 " + " ".join(["7"] * len(names)))

    out += ["Which targets are missed", "------------------------", "",
            "Of the circuits that sized and biased (so were compared against the",
            "spec), the share missing each target; a circuit can miss several.",
            "A gain miss includes circuits the designer's analytic gain gate",
            "stopped before SPICE.", "",
            f".. image:: {fig_rel}/missed.svg",
            "   :alt: Heatmap of the share of compared circuits missing each target",
            "   :width: 100%", ""]
    body = []
    for s in names:
        gated = [r for r in by_spec[s] if reached_spec_gate(r)]
        missed = Counter(k for r in gated for k in missed_metrics(r))
        body.append([f"``{s}``", str(len(gated))]
                    + [_pct(missed[k], len(gated)) for k in METRICS])
    out += _list_table(["Spec", "Compared"] + [lbl for lbl, _, _ in METRICS.values()],
                       body, "16 10 " + " ".join(["9"] * len(METRICS)))

    out += ["Accepted designs: median measured performance",
            "---------------------------------------------", "",
            "Medians over each spec's accepted designs, in the spec table's",
            "units.", ""]
    body = []
    for s in names:
        acc = [r for r in by_spec[s] if r["stage"] == "accepted"]
        body.append([f"``{s}``", str(len(acc))]
                    + [_fmt_value(k, _median([r[f"meas_{k}"] for r in acc
                                              if r[f"meas_{k}"] is not None]))
                       for k in METRICS])
    out += _list_table(["Spec", "Accepted"] + [f"{lbl} ({unit})"
                                               for lbl, unit, _ in METRICS.values()],
                       body, "16 10 " + " ".join(["9"] * len(METRICS)))
    return "\n".join(out).rstrip() + "\n"


# Chart colours: the dataviz reference palette (light surface).
INK, MUTED, GRID = "#0b0b0b", "#52514e", "#e1e0d9"
STAGE_COLORS = {"accepted": "#2a78d6", "spec_failed": "#eb6834",
                "unverified": "#1baf7a", "bias_infeasible": "#eda100",
                "sizing_failed": "#e87ba4", "errors": "#008300"}
BLUE_RAMP = ["#fcfcfb", "#cde2fb", "#9ec5f4", "#6da7ec", "#3987e5",
             "#256abf", "#184f95", "#0d366b"]


def _style_axes(ax) -> None:
    """Recessive chrome: no top/right spines, muted ticks."""
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    ax.tick_params(colors=MUTED)


def _heatmap(plt, grid: list[list[float]], row_labels: list[str],
             col_labels: list[str], xlabel: str, path: Path) -> None:
    """Save a 0–100 % heatmap with each cell's value written in it.

    :param plt: ``matplotlib.pyplot``.
    :param grid: percentages, one list per row (``nan`` for no data).
    :param row_labels: the y tick labels, top to bottom.
    :param col_labels: the x tick labels.
    :param xlabel: the x axis title.
    :param path: where to write the SVG.
    """
    from matplotlib.colors import LinearSegmentedColormap

    cmap = LinearSegmentedColormap.from_list("blue", BLUE_RAMP)
    fig, ax = plt.subplots(figsize=(0.62 * len(col_labels) + 3.6,
                                    0.36 * len(row_labels) + 1.4))
    fig.patch.set_facecolor("white")
    ax.imshow(grid, cmap=cmap, vmin=0, vmax=100, aspect="auto")
    for y, line in enumerate(grid):
        for x, v in enumerate(line):
            if v == v:  # not nan
                ax.text(x, y, f"{v:.0f}", ha="center", va="center", fontsize=8,
                        color="white" if v >= 55 else INK)
    ax.set_xticks(range(len(col_labels)))
    ax.set_xticklabels(col_labels, rotation=40, ha="right")
    ax.set_yticks(range(len(row_labels)))
    ax.set_yticklabels(row_labels)
    ax.set_xticks([x - 0.5 for x in range(1, len(col_labels))], minor=True)
    ax.set_yticks([y - 0.5 for y in range(1, len(row_labels))], minor=True)
    ax.grid(which="minor", color="white", linewidth=2)
    ax.tick_params(which="minor", length=0)
    ax.tick_params(colors=MUTED, length=0)
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.set_xlabel(xlabel, color=MUTED)
    fig.tight_layout()
    fig.savefig(path, format="svg", metadata={"Date": None})
    plt.close(fig)


def render_figures(rows: list[dict], specs: dict, fig_dir: Path) -> None:
    """The outcome bars and the acceptance / missed-target heatmaps.

    :param rows: every results row.
    :param specs: the spec definitions, for their order.
    :param fig_dir: where the SVGs go.
    """
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update({"svg.hashsalt": "spec-sweep", "font.size": 9})
    names = [s for s in specs if any(r["spec"] == s for r in rows)]
    templates = ordered_templates(rows)
    by_spec = {s: [r for r in rows if r["spec"] == s] for s in names}
    nan = float("nan")

    # Outcome shares: one 100 % stacked bar per spec.
    fig, ax = plt.subplots(figsize=(8, 0.34 * len(names) + 1.6))
    fig.patch.set_facecolor("white")
    ys = list(range(len(names), 0, -1))
    left = [0.0] * len(names)
    for st in STAGES:
        share = [100 * stage_counts(by_spec[s])[st] / len(by_spec[s]) for s in names]
        ax.barh(ys, share, left=left, height=0.62, color=STAGE_COLORS[st],
                edgecolor="white", linewidth=1, label=STAGE_LABELS[st])
        left = [a + b for a, b in zip(left, share)]
    ax.set_yticks(ys)
    ax.set_yticklabels(names)
    ax.set_xlim(0, 100)
    ax.set_xlabel("Share of the sampled circuits (%)", color=MUTED)
    ax.grid(axis="x", color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    _style_axes(ax)
    ax.legend(ncol=len(STAGES), loc="lower center", bbox_to_anchor=(0.5, 1.0),
              frameon=False, fontsize=8, handlelength=1, columnspacing=1.2)
    fig.tight_layout()
    fig.savefig(fig_dir / "outcomes.svg", format="svg", metadata={"Date": None})
    plt.close(fig)

    grid = []
    for t in templates:
        line = []
        for s in names:
            sampled = [r for r in by_spec[s] if r["template"] == t]
            line.append(100 * sum(r["stage"] == "accepted" for r in sampled)
                        / len(sampled) if sampled else nan)
        grid.append(line)
    _heatmap(plt, grid, templates, names,
             "Accepted share of each template's sample (%)",
             fig_dir / "acceptance.svg")

    grid = []
    for s in names:
        gated = [r for r in by_spec[s] if reached_spec_gate(r)]
        missed = Counter(k for r in gated for k in missed_metrics(r))
        grid.append([100 * missed[k] / len(gated) if gated else nan for k in METRICS])
    _heatmap(plt, grid, names, [lbl for lbl, _, _ in METRICS.values()],
             "Share of the compared circuits that miss the target (%)",
             fig_dir / "missed.svg")


def render(results_dir: Path = RESULTS_DIR, tables: Path = TABLES,
           run_info: Path = RUN_INFO, docs: Path = DOCS) -> None:
    """Rebuild the tables and figures from the checked-in CSVs.

    :param results_dir: the per-spec results directory.
    :param tables: where to write the generated ``tables.inc``.
    :param run_info: the run provenance JSON.
    :param docs: the directory of the page that includes ``tables``; figure
        paths are written relative to it.
    """
    rows = load_rows(results_dir)
    specs = load_specs()
    info = json.loads(run_info.read_text(encoding="utf-8"))
    fig_dir = results_dir.parent
    render_figures(rows, specs, fig_dir)
    tables.write_text(render_tables(rows, specs, info,
                                    fig_dir.relative_to(docs).as_posix()), encoding="utf-8")
    print(f"wrote {tables} and 3 figures ({len(rows)} circuits)")


def main(argv: list[str] | None = None) -> None:
    """Command-line entry point: ``run`` or ``render``.

    :param argv: the arguments, or ``None`` for ``sys.argv``.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="size and simulate the sample (hours)")
    run_p.add_argument("--spec", action="append", dest="specs",
                       help="only this spec (repeatable); default all")
    run_p.add_argument("--template", action="append", dest="templates",
                       help="only this template (repeatable); default all")
    run_p.add_argument("--n", type=int, default=N_PER_TEMPLATE,
                       help=f"circuits per template (default {N_PER_TEMPLATE})")
    run_p.add_argument("--seed", type=int, default=SEED,
                       help=f"sampling seed (default {SEED})")
    sub.add_parser("render", help="rebuild the docs tables from the CSVs (seconds)")
    args = parser.parse_args(argv)
    if args.command == "run":
        run(args.specs, args.templates, args.n, args.seed)
    else:
        render()


if __name__ == "__main__":
    main()
