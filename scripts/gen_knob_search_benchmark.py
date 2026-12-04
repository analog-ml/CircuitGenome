#!/usr/bin/env python3
"""Run and analyse the knob-search benchmark of issue #364.

The knob search (#373) would search the gm/Id knobs (block lengths, block
gm/Id values and stage current ratios) of a circuit the retarget loop cannot
fix, with the sizer turning each proposal into geometry.  Issue #364 gates the
choice of optimizer on one question: does a surrogate fitted on a few samples
predict the *prediction error* (SPICE measured minus analytic predicted)
clearly better than a constant offset?  If yes, Bayesian optimisation for the
many-circuit yield loop; if no, CMA-ES only.

The data live in ``examples/knob_search_benchmark/``:

* ``pool.json`` -- the circuits, each with its spec, flat netlist, the metrics
  it missed at the default sizing and why it was picked;
* ``samples/<id>.json`` -- per circuit, its knobs and one row per knob vector:
  sizing status, bias verdict, predicted and measured metrics, and how many
  sized components moved off the default sizing;
* ``run.json`` -- what the samples depend on (commit, ngspice, seed);
* ``results.json`` -- the learning curves and the verdict;
* ``README.md`` -- the pre-registered criterion and, between two markers, the
  tables ``analyse`` writes.

``run`` sizes and simulates (minutes per circuit, one process per circuit; a
circuit whose samples file exists is skipped, so a killed run resumes).
``analyse`` fits the surrogates and rewrites ``results.json`` and the README
tables::

    python scripts/gen_knob_search_benchmark.py run [--circuit ID ...] [--workers N]
    python scripts/gen_knob_search_benchmark.py analyse [--workers N]

``analyse`` needs scikit-learn (``uv sync --group knob-search``).
"""
from __future__ import annotations

import argparse
import json
import math
import random
import statistics
import subprocess
import time
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "examples" / "knob_search_benchmark"
POOL = DATA_DIR / "pool.json"
SAMPLES_DIR = DATA_DIR / "samples"
RUN_INFO = DATA_DIR / "run.json"
RESULTS = DATA_DIR / "results.json"
README = DATA_DIR / "README.md"
BEGIN_MARK = "<!-- BEGIN tables written by scripts/gen_knob_search_benchmark.py analyse -->"
END_MARK = "<!-- END tables written by scripts/gen_knob_search_benchmark.py analyse -->"

TECH = "gf180mcu"
N_SAMPLES = 100
SEED = 0
# Every knob is sampled log-uniformly over [default / 2, default × 2], clipped
# to what the technology allows (L from L_min to the table's longest L, gm/Id
# within the table).
RANGE_FACTOR = 2.0
KNOB_DIGITS = 4     # knob values are rounded before sizing, so a row re-sizes exactly
METRIC_DIGITS = 6

# Stage current ratio → the slots whose presence makes it a knob.
_RATIO_SLOTS = {
    "second_stage_current_ratio": ("second_stage", "second_stage_p", "second_stage_n"),
    "third_stage_current_ratio": ("third_stage", "third_stage_p", "third_stage_n"),
}

# The analysis.  Prediction-error scale per analysed metric: "additive"
# (measured − predicted) for dB, degrees and volts; "log" (ln
# measured/predicted) for the metrics that are ratios at heart.
ERROR_SCALE = {
    "gain_db": "additive",
    "gbw_hz": "log",
    "phase_margin_deg": "additive",
    "slew_rate_vps": "log",
    "power_w": "log",
    "output_swing_max_v": "additive",
    "output_swing_min_v": "additive",
}
# The open-loop bench cannot read these past its gain ceiling
# (``SizingResult.open_loop_gain_measurable``), so such rows are left out.
OPEN_LOOP_METRICS = {"gain_db", "gbw_hz", "phase_margin_deg"}
# A constant offset whose held-out RMSE is at or below this is already exact:
# the cell is "flat" and scores a ratio of 1 (the surrogate cannot do better).
FLAT_RMSE = {"gain_db": 0.01, "gbw_hz": 1e-3, "phase_margin_deg": 0.01,
             "slew_rate_vps": 1e-3, "power_w": 1e-3,
             "output_swing_max_v": 1e-3, "output_swing_min_v": 1e-3}
TRAIN_SIZES = (10, 20, 40, 70)
REPEATS = 20
MIN_TEST = 10
DECISION_N = 20
DECISION_RATIO = 0.7

# Per-sample outcome; only "simulated" rows carry measured metrics.
STATUSES = ("simulated", "sizing_failed", "bias_infeasible_sizer",
            "bias_infeasible_spice", "error")


@dataclass(frozen=True)
class Knob:
    """One knob of the knob search and the range it is sampled over.

    :param name: ``"<block>.l_mult"`` or ``"<block>.gm_id"`` for a block
        intent field, or a :class:`~circuitgenome.sizer.SizingSpec` field name
        for a stage current ratio.
    :param default: the value the sizer uses when nobody overrides it.
    :param low: the smallest sampled value.
    :param high: the largest sampled value.
    """
    name: str
    default: float
    low: float
    high: float

    def value_at(self, u: float) -> float:
        """The knob value at position ``u`` of its log-uniform range.

        :param u: the position, 0 at ``low`` and 1 at ``high``.
        :returns: the value, rounded to :data:`KNOB_DIGITS` significant digits.
        """
        return round_sig(self.low * (self.high / self.low) ** u, KNOB_DIGITS)

    def unit_of(self, value: float) -> float:
        """Where ``value`` sits in the log-uniform range, 0 at ``low``, 1 at ``high``.

        :param value: a knob value.
        :returns: its normalised position (the surrogate's input).
        """
        return math.log(value / self.low) / math.log(self.high / self.low)


def round_sig(value: float, digits: int) -> float:
    """``value`` rounded to ``digits`` significant digits.

    :param value: the number.
    :param digits: how many significant digits to keep.
    :returns: the rounded number.
    """
    return float(f"{value:.{digits}g}")


# --------------------------------------------------------------------- knobs --

def knob_space(blocks: set[str], ratio_fields: list[str], spec,
               l_mult_max: float, gm_id_min: float, gm_id_max: float) -> list[Knob]:
    """The knobs of one circuit, with their ranges.

    Every block the circuit uses gets an ``l_mult`` knob; a block whose default
    gm/Id is fixed (current sources, cascodes, the follower) also gets a
    ``gm_id`` knob, while a signal block's gm/Id is solved by the sizer and is
    no knob.  Each stage current ratio the circuit has is a knob too.

    :param blocks: the functional-block names the circuit's devices resolve to.
    :param ratio_fields: the stage current ratio fields the circuit has.
    :param spec: the circuit's spec, whose ratios are the ratio defaults.
    :param l_mult_max: the longest L the technology's table has, in L_min.
    :param gm_id_min: the table's smallest gm/Id in 1/V.
    :param gm_id_max: the table's largest gm/Id in 1/V.
    :returns: the knobs, blocks in the registry's order, then the ratios.
    """
    from circuitgenome.sizer.opamp.gmid import DEFAULT_BLOCK_INTENTS

    def knob(name, default, floor, ceiling):
        """The knob ``name`` spanning ``default`` ÷/× :data:`RANGE_FACTOR`,
        clipped to ``[floor, ceiling]``."""
        return Knob(name, default, max(default / RANGE_FACTOR, floor),
                    min(default * RANGE_FACTOR, ceiling))

    knobs = []
    for block, intent in DEFAULT_BLOCK_INTENTS.items():
        if block not in blocks:
            continue
        knobs.append(knob(f"{block}.l_mult", intent.l_mult, 1.0, l_mult_max))
        if intent.gm_id is not None:
            knobs.append(knob(f"{block}.gm_id", intent.gm_id, gm_id_min, gm_id_max))
    for field in ratio_fields:
        knobs.append(knob(field, getattr(spec, field), 0.0, math.inf))
    return knobs


def circuit_knobs(netlist: str, topology, tech, spec) -> list[Knob]:
    """The knobs of one circuit, read from its recognised structure.

    :param netlist: the flat unsized netlist.
    :param topology: the template it was built from.
    :param tech: the technology, for the length and gm/Id limits.
    :param spec: the circuit's spec.
    :returns: :func:`knob_space` for the blocks and stages it has.
    """
    from circuitgenome.recognizer import assign_slots, parse, recognize
    from circuitgenome.sizer.opamp.gmid import resolve_transistor_intents
    from circuitgenome.sizer.opamp.gmid.structure import analyze_circuit
    from circuitgenome.sizer.devices.gmid_lut import GmIdLut

    sr = recognize(parse(netlist))
    view = analyze_circuit(assign_slots(sr, topology), topology)
    blocks = {ti.block for ti in resolve_transistor_intents(
        view.all_transistors, view.cascode_refs).values()}
    ratio_fields = [field for field, slots in _RATIO_SLOTS.items()
                    if any(view.slot_transistors.get(s) for s in slots)]
    axis = GmIdLut(tech.gmid_lut).gm_id_axis
    return knob_space(blocks, ratio_fields, spec,
                      tech.length.max / tech.length.min,
                      float(axis[0]), float(axis[-1]))


def apply_knobs(knobs: list[Knob], values: list[float], spec):
    """The intent and spec that size a circuit at one knob vector.

    :param knobs: the circuit's knobs.
    :param values: one value per knob.
    :param spec: the circuit's spec.
    :returns: ``(intent, spec)``: a
        :class:`~circuitgenome.sizer.opamp.gmid.GmIdIntent` with the knobbed blocks
        replaced and every other block at its default, and the spec with the
        stage current ratios replaced.
    """
    from circuitgenome.sizer.opamp.gmid import DEFAULT_BLOCK_INTENTS, GmIdIntent

    blocks = dict(DEFAULT_BLOCK_INTENTS)
    ratios = {}
    for knob, value in zip(knobs, values):
        if "." in knob.name:
            block, field = knob.name.split(".")
            blocks[block] = replace(blocks[block], **{field: value})
        else:
            ratios[knob.name] = value
    return GmIdIntent(block_intents=blocks), replace(spec, **ratios)


def latin_hypercube(n: int, dims: int, seed_text: str) -> list[list[float]]:
    """A Latin hypercube in the unit cube: each axis cut into ``n`` equal
    strata, one point in each, the strata paired at random across axes.

    :param n: the number of points.
    :param dims: the number of axes.
    :param seed_text: the seed; the same text gives the same points.
    :returns: ``n`` points, each a list of ``dims`` numbers in ``[0, 1)``.
    """
    rng = random.Random(seed_text)
    columns = []
    for _ in range(dims):
        strata = list(range(n))
        rng.shuffle(strata)
        columns.append([(s + rng.random()) / n for s in strata])
    return [list(point) for point in zip(*columns)]


def knob_vectors(knobs: list[Knob], n: int, seed: int, circuit_id: str) -> list[list[float]]:
    """The knob vectors one circuit is sized at: the defaults, then ``n`` Latin
    hypercube samples.

    :param knobs: the circuit's knobs.
    :param n: the number of samples after the defaults.
    :param seed: the experiment's seed.
    :param circuit_id: the circuit's id, so each circuit gets its own points.
    :returns: ``n + 1`` vectors, one value per knob; row 0 is the defaults.
    """
    points = latin_hypercube(n, len(knobs), f"{seed}:{circuit_id}")
    return ([[k.default for k in knobs]]
            + [[k.value_at(u) for k, u in zip(knobs, point)] for point in points])


# ----------------------------------------------------------------------- run --

def geometry_changes(result, reference) -> int:
    """How many sized components differ from a reference sizing.

    :param result: a :class:`~circuitgenome.sizer.SizingResult`.
    :param reference: the sizing to compare with (the default knobs').
    :returns: the number of transistors (width, length or fingers),
        resistors and capacitors whose size differs; 0 means the knobs left
        the geometry exactly as the default sizing had it.
    """
    def differs(a, b):
        return not math.isclose(a, b, rel_tol=1e-9)

    changed = 0
    for ref, s in result.transistors.items():
        r = reference.transistors.get(ref)
        changed += (r is None or differs(s.w_um, r.w_um) or differs(s.l_um, r.l_um)
                    or s.fingers != r.fingers)
    for table in ("resistors", "capacitors"):
        a, b = getattr(result, table), getattr(reference, table)
        changed += sum(k not in a or k not in b or differs(a[k], b[k])
                       for k in a.keys() | b.keys())
    return changed


def _metric(value) -> float | None:
    """A metric as the samples file stores it.

    :param value: the metric, a number or ``None``.
    :returns: the value rounded to :data:`METRIC_DIGITS` significant digits,
        or ``None`` when it is missing or not finite.
    """
    if value is None or not math.isfinite(float(value)):
        return None
    return round_sig(float(value), METRIC_DIGITS)


def evaluate(netlist: str, topology, tech, spec, intent) -> tuple[dict, object]:
    """Size one circuit at one intent and, when its bias is sound, measure it.

    The bias gate is the designer's: the sizer's ``bias_feasible``, then the
    SPICE ``.op`` check.  The analytic gain gate is only recorded
    (``gain_gated``); such a circuit is still measured, so its prediction
    error is known.

    :param netlist: the flat unsized netlist.
    :param topology: the template it was built from.
    :param tech: the technology.
    :param spec: the spec, with this sample's stage current ratios.
    :param intent: this sample's gm/Id intent.
    :returns: ``(row, result)``: the row's fields (status, detail, flags,
        ``pred_<metric>``, ``meas_<metric>``, seconds) and the
        :class:`~circuitgenome.sizer.SizingResult`, or ``None`` when sizing
        failed.
    """
    from circuitgenome.designer.designer import _ANALYTIC_GAIN_TOL_DB
    from circuitgenome.recognizer import assign_slots, parse, recognize
    from circuitgenome.sizer import (OPAMP_METRICS, check_bias_soundness,
                                     simulate_metrics, size_circuit)

    row: dict = {"detail": ""}
    result = None
    t0 = time.monotonic()
    try:
        parsed = parse(netlist)
        sr = recognize(parsed)
        result = size_circuit(parsed, sr, assign_slots(sr, topology), topology,
                              tech, spec, intent=intent)
        if not result.transistors or result.solver_status != "GMID":
            row.update(status="sizing_failed", detail=result.solver_status)
            result = None
        else:
            row.update({f"pred_{m.key}": _metric(result.metrics.get(m.key))
                        for m in OPAMP_METRICS})
            row["open_loop_measurable"] = result.open_loop_gain_measurable
            gain = result.metrics.get("gain_db")
            row["gain_gated"] = (spec.gain_min_db is not None and gain is not None
                                 and gain < spec.gain_min_db - _ANALYTIC_GAIN_TOL_DB)
            if not result.bias_feasible:
                row.update(status="bias_infeasible_sizer",
                           detail=next(iter(result.warnings), ""))
            else:
                ok, reason = check_bias_soundness(netlist, result, tech, spec)
                if not ok:
                    row.update(status="bias_infeasible_spice", detail=reason or "")
                else:
                    sim = simulate_metrics(netlist, result, tech, spec)
                    row.update({f"meas_{m.key}": _metric(sim.get(m.key))
                                for m in OPAMP_METRICS})
                    row.update(status="simulated",
                               detail="; ".join(sim.get("notes") or []))
    except Exception as e:  # record it and keep the run going
        row.update(status="error", detail=f"{type(e).__name__}: {e}")
        result = None
    row["detail"] = row["detail"][:160]
    row["seconds"] = round(time.monotonic() - t0, 2)
    return row, result


def sample_columns(knobs: list[Knob]) -> list[str]:
    """The columns of a samples file, in order.

    :param knobs: the circuit's knobs.
    :returns: the bookkeeping columns, one ``knob_<name>`` column per knob,
        then ``pred_<metric>`` and ``meas_<metric>`` for every op-amp metric.
    """
    from circuitgenome.sizer import OPAMP_METRICS

    keys = [m.key for m in OPAMP_METRICS]
    return (["i", "status", "detail", "changed", "gain_gated",
             "open_loop_measurable", "seconds"]
            + [f"knob_{k.name}" for k in knobs]
            + [f"pred_{k}" for k in keys] + [f"meas_{k}" for k in keys])


def write_samples(path: Path, circuit_id: str, knobs: list[Knob],
                  rows: list[dict]) -> None:
    """Write one circuit's samples file, one row per line.

    :param path: where to write it.
    :param circuit_id: the circuit's id.
    :param knobs: the circuit's knobs.
    :param rows: one dict per sample, keyed by :func:`sample_columns`.
    """
    columns = sample_columns(knobs)
    head = json.dumps({"id": circuit_id,
                       "knobs": [vars(k) for k in knobs],
                       "columns": columns}, ensure_ascii=False)
    lines = [json.dumps([row.get(c) for c in columns], ensure_ascii=False)
             for row in rows]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(head[:-1] + ',\n "rows": [\n  ' + ",\n  ".join(lines) + "\n ]}\n")
    tmp.replace(path)


def load_samples(path: Path) -> tuple[list[Knob], list[dict]]:
    """Read one circuit's samples file.

    :param path: the file.
    :returns: ``(knobs, rows)``, each row a dict keyed by column, with the knob
        values gathered in ``row["x"]`` in knob order.
    """
    data = json.loads(path.read_text())
    knobs = [Knob(**k) for k in data["knobs"]]
    rows = []
    for values in data["rows"]:
        row = dict(zip(data["columns"], values))
        row["x"] = [row[f"knob_{k.name}"] for k in knobs]
        rows.append(row)
    return knobs, rows


def run_circuit(entry: dict, spec_fields: dict, n: int, seed: int) -> str:
    """Size and simulate one circuit at its default knobs and ``n`` samples,
    then write its samples file.

    :param entry: the circuit's ``pool.json`` entry.
    :param spec_fields: its spec, as ``SizingSpec`` fields.
    :param n: the number of Latin hypercube samples.
    :param seed: the experiment's seed.
    :returns: a one-line summary.
    """
    from circuitgenome.sizer import SizingSpec, load_tech
    from circuitgenome.synthesizer.loader import load_topologies

    topology = next(t for t in load_topologies() if t.name == entry["template"])
    tech = load_tech(TECH)
    spec = SizingSpec(**spec_fields)
    knobs = circuit_knobs(entry["netlist"], topology, tech, spec)
    rows, reference = [], None
    t0 = time.monotonic()
    for i, values in enumerate(knob_vectors(knobs, n, seed, entry["id"])):
        intent, sample_spec = apply_knobs(knobs, values, spec)
        row, result = evaluate(entry["netlist"], topology, tech, sample_spec, intent)
        if i == 0:
            reference = result
        row["i"] = i
        row["changed"] = (geometry_changes(result, reference)
                          if result is not None and reference is not None else None)
        row.update({f"knob_{k.name}": v for k, v in zip(knobs, values)})
        rows.append(row)
        print(f"{entry['id']} #{i:03d} {row['status']:<22} {row['seconds']:>6.1f}s",
              flush=True)
    write_samples(SAMPLES_DIR / f"{entry['id']}.json", entry["id"], knobs, rows)
    return (f"{entry['id']}: {len(knobs)} knobs, {len(rows)} samples in "
            f"{time.monotonic() - t0:.0f}s")


def _provenance(n: int, seed: int) -> dict:
    """What the samples depend on, recorded in ``run.json``.

    :param n: samples per circuit.
    :param seed: the experiment's seed.
    :returns: tech, n, seed, commit, ngspice version and date.
    """
    commit = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT,
                            capture_output=True, text=True).stdout.strip()
    ngspice = subprocess.run(["ngspice", "-v"], capture_output=True, text=True).stdout
    version = next((ln.strip("* ").split(":")[0].strip()
                    for ln in ngspice.splitlines() if "ngspice-" in ln), "ngspice")
    return {"tech": TECH, "n_samples": n, "seed": seed, "commit": commit,
            "ngspice": version, "date": date.today().isoformat()}


def run(circuit_ids: list[str] | None, n: int, seed: int, workers: int) -> None:
    """Sample every pool circuit not sampled yet, one process per circuit.

    :param circuit_ids: only these circuits; ``None`` for the whole pool.
    :param n: Latin hypercube samples per circuit.
    :param seed: the experiment's seed.
    :param workers: circuits sampled in parallel.
    """
    from circuitgenome.sizer import ngspice_available

    if not ngspice_available():
        raise SystemExit("ngspice not found on PATH")
    pool = json.loads(POOL.read_text())
    info = _provenance(n, seed)
    if RUN_INFO.exists():
        old = json.loads(RUN_INFO.read_text())
        if any(old[k] != info[k] for k in ("tech", "n_samples", "seed")):
            raise SystemExit(f"{RUN_INFO} was sampled with other settings; "
                             f"delete {SAMPLES_DIR} and it to start afresh")
    SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    RUN_INFO.write_text(json.dumps(info, indent=1) + "\n")
    todo = [c for c in pool["circuits"]
            if (not circuit_ids or c["id"] in circuit_ids)
            and not (SAMPLES_DIR / f"{c['id']}.json").exists()]
    # Heaviest first: three-stage, then fully differential.
    todo.sort(key=lambda c: ("three" not in c["template"],
                             "fully" not in c["template"]))
    with ProcessPoolExecutor(max_workers=workers) as ex:
        jobs = [ex.submit(run_circuit, c, pool["specs"][c["spec"]], n, seed)
                for c in todo]
        for job in jobs:
            print(job.result(), flush=True)


# ------------------------------------------------------------------ analysis --

def gap(metric: str, predicted: float | None, measured: float | None) -> float | None:
    """The prediction error (measured minus predicted) on the metric's natural
    scale.

    :param metric: a key of :data:`ERROR_SCALE`.
    :param predicted: the sizer's prediction.
    :param measured: the SPICE measurement.
    :returns: ``measured − predicted`` on an additive scale, ``ln(measured /
        predicted)`` on a log scale, or ``None`` when either is missing or a
        log-scale value is not positive.
    """
    if predicted is None or measured is None:
        return None
    if ERROR_SCALE[metric] == "additive":
        return measured - predicted
    if predicted <= 0 or measured <= 0:
        return None
    return math.log(measured / predicted)


def gap_data(knobs: list[Knob], rows: list[dict], metric: str
             ) -> tuple[list[list[float]], list[float]]:
    """The surrogate's training data for one circuit and metric.

    Only the Latin hypercube rows (``i ≥ 1``) that were simulated and measured
    the metric count; gain, GBW and phase margin also need a design the
    open-loop bench can read.

    :param knobs: the circuit's knobs.
    :param rows: its samples.
    :param metric: a key of :data:`ERROR_SCALE`.
    :returns: ``(X, y)``: normalised knob vectors and their prediction errors.
    """
    xs, ys = [], []
    for row in rows:
        if row["i"] == 0 or row["status"] != "simulated":
            continue
        if metric in OPEN_LOOP_METRICS and not row["open_loop_measurable"]:
            continue
        g = gap(metric, row[f"pred_{metric}"], row[f"meas_{metric}"])
        if g is None:
            continue
        xs.append([k.unit_of(v) for k, v in zip(knobs, row["x"])])
        ys.append(g)
    return xs, ys


def fit_predict(model: str, x_train, y_train, x_test) -> list[float]:
    """Fit a surrogate of the prediction error and predict it at held-out knob
    vectors.

    ``"gp"``: a Gaussian process with a Matérn 5/2 kernel, one length scale
    per knob (ARD), a fitted amplitude and a white-noise term, on standardised
    prediction errors.  ``"ridge"``: a linear model with an L2 penalty chosen by
    leave-one-out cross-validation, the cheap sanity check.

    :param model: ``"gp"`` or ``"ridge"``.
    :param x_train: normalised knob vectors.
    :param y_train: their prediction errors.
    :param x_test: the vectors to predict at.
    :returns: the prediction error it expects at each test vector.
    """
    import warnings

    import numpy as np
    from sklearn.exceptions import ConvergenceWarning
    from sklearn.gaussian_process import GaussianProcessRegressor
    from sklearn.gaussian_process.kernels import ConstantKernel, Matern, WhiteKernel
    from sklearn.linear_model import RidgeCV

    x_train, x_test = np.asarray(x_train), np.asarray(x_test)
    if model == "ridge":
        reg = RidgeCV(alphas=np.logspace(-3, 3, 13))
    else:
        dims = x_train.shape[1]
        kernel = (ConstantKernel(1.0, (1e-3, 1e3))
                  * Matern(np.ones(dims), (1e-2, 1e2), nu=2.5)
                  + WhiteKernel(1e-2, (1e-6, 1e1)))
        reg = GaussianProcessRegressor(kernel, normalize_y=True,
                                       n_restarts_optimizer=2, random_state=0)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        reg.fit(x_train, np.asarray(y_train))
    return [float(v) for v in reg.predict(x_test)]


def score_cell(xs: list[list[float]], ys: list[float], n: int, seed_text: str,
               repeats: int = REPEATS, models: tuple[str, ...] = ("gp", "ridge")
               ) -> dict:
    """Held-out RMSE of the constant offset and the surrogates at ``n`` training
    samples, over repeated random splits.

    Each split trains on ``n`` random samples and tests on all the others.  The
    constant offset predicts the mean prediction error of the same ``n``
    training samples.  The squared errors of every split are pooled before the
    root is taken.

    :param xs: normalised knob vectors.
    :param ys: their prediction errors.
    :param n: the training-set size.
    :param seed_text: the seed of the splits.
    :param repeats: how many random splits.
    :param models: the surrogates to fit (:func:`fit_predict`).
    :returns: ``{"rmse_const": …, "rmse_<model>": …}``.
    """
    rng = random.Random(seed_text)
    squared = {name: 0.0 for name in ("const",) + models}
    count = 0
    for _ in range(repeats):
        order = list(range(len(ys)))
        rng.shuffle(order)
        train, test = order[:n], order[n:]
        x_train, y_train = [xs[i] for i in train], [ys[i] for i in train]
        y_test = [ys[i] for i in test]
        predictions = {"const": [statistics.fmean(y_train)] * len(test)}
        for model in models:
            predictions[model] = fit_predict(model, x_train, y_train,
                                             [xs[i] for i in test])
        for name, pred in predictions.items():
            squared[name] += sum((p - y) ** 2 for p, y in zip(pred, y_test))
        count += len(test)
    return {f"rmse_{name}": math.sqrt(s / count) for name, s in squared.items()}


def ratio(cell: dict, metric: str, model: str = "gp") -> tuple[float, bool]:
    """A surrogate's held-out RMSE as a fraction of the constant offset's.

    :param cell: a :func:`score_cell` result.
    :param metric: its metric.
    :param model: ``"gp"`` or ``"ridge"``.
    :returns: ``(ratio, flat)``; a flat cell (constant-offset RMSE at or below
        :data:`FLAT_RMSE`) has ratio 1, since nothing can beat an exact offset.
    """
    if cell["rmse_const"] <= FLAT_RMSE[metric]:
        return 1.0, True
    return cell[f"rmse_{model}"] / cell["rmse_const"], False


def circuit_score(cells: dict, targets: list[str], n: int,
                  model: str = "gp") -> float | None:
    """One circuit's score at ``n``: the geometric mean of the surrogate's
    ratio over the metrics it missed at the default sizing.

    :param cells: ``(metric, n) → score_cell result`` for the circuit.
    :param targets: the metrics it missed at the default sizing.
    :param n: the training-set size.
    :param model: ``"gp"`` or ``"ridge"``.
    :returns: the score, or ``None`` when no missed metric has a cell at ``n``
        (too few valid samples).
    """
    ratios = [ratio(cells[(m, n)], m, model)[0] for m in targets
              if (m, n) in cells]
    if not ratios:
        return None
    return math.exp(statistics.fmean(math.log(r) for r in ratios))


def verdict(scores: list[float | None], total: int) -> tuple[str, float | None]:
    """The pre-registered decision at ``n = DECISION_N``.

    :param scores: each circuit's :func:`circuit_score`, ``None`` when it has
        none.
    :param total: the number of circuits in the pool.
    :returns: ``(verdict, median score)``: ``"BO"`` when the median score is at
        most :data:`DECISION_RATIO`, otherwise ``"CMA-ES only"``; also
        ``"CMA-ES only"`` when fewer than half of the circuits have a score,
        since the data then cannot support BO.
    """
    present = [s for s in scores if s is not None]
    if 2 * len(present) < total:
        return "CMA-ES only", None
    median = statistics.median(present)
    return ("BO" if median <= DECISION_RATIO else "CMA-ES only"), median


def analyse_circuit(entry: dict, spec_fields: dict) -> dict:
    """Fit the learning curves of one circuit, on one BLAS/OpenMP thread.

    :param entry: the circuit's ``pool.json`` entry.
    :param spec_fields: its spec, as ``SizingSpec`` fields.
    :returns: ``{"cells": [...], "valid": {...}, "outcomes": {...},
        "knobs": …, "default_missed": [...]}``: one record per (metric, n)
        with enough samples, the number of samples with a prediction error per
        metric, the circuit's sample counts, its number of knobs, and the
        metrics its default-knob row missed on this run.
    """
    # The circuits already run in parallel, one per worker, so each worker
    # gets one thread: left at every core, the workers swamp the machine
    # (load ~200 on 32 cores).  threadpool_limits caps only the libraries
    # loaded when it is entered, so scikit-learn, which brings SciPy's BLAS
    # and OpenMP, is imported first.
    import sklearn.gaussian_process
    import sklearn.linear_model
    from threadpoolctl import threadpool_limits

    from circuitgenome.sizer import OPAMP_METRICS, SizingSpec

    knobs, rows = load_samples(SAMPLES_DIR / f"{entry['id']}.json")
    spec = SizingSpec(**spec_fields)
    default_missed = [m.key for m in OPAMP_METRICS
                      if rows[0][f"meas_{m.key}"] is not None
                      and (m.margin(rows[0][f"meas_{m.key}"], spec) or 0.0) < 0]
    cells, valid = [], {}
    with threadpool_limits(1):
        for metric in ERROR_SCALE:
            xs, ys = gap_data(knobs, rows, metric)
            valid[metric] = len(ys)
            for n in TRAIN_SIZES:
                if len(ys) < n + MIN_TEST:
                    continue
                cell = score_cell(xs, ys, n, f"{SEED}:{entry['id']}:{metric}:{n}")
                cells.append({"metric": metric, "n": n, "valid": len(ys),
                              **{k: round_sig(v, METRIC_DIGITS)
                                 for k, v in cell.items()}})
    return {"cells": cells, "valid": valid, "outcomes": sample_outcomes(rows),
            "knobs": len(knobs), "default_missed": default_missed}


def sample_outcomes(rows: list[dict]) -> dict:
    """How one circuit's Latin hypercube samples ended.

    :param rows: its samples.
    :returns: the count of each status, of simulated samples the designer's
        analytic gain gate would have skipped, and of samples whose geometry
        equals the default sizing's.
    """
    lhs = [r for r in rows if r["i"] > 0]
    out = {s: sum(r["status"] == s for r in lhs) for s in STATUSES}
    out["samples"] = len(lhs)
    out["gain_gated"] = sum(bool(r["gain_gated"]) for r in lhs
                            if r["status"] == "simulated")
    out["geometry_unchanged"] = sum(r["changed"] == 0 for r in lhs)
    return out


def summarise(pool: dict, per_circuit: dict[str, dict]) -> dict:
    """Scores, medians and the verdict from every circuit's cells.

    :param pool: ``pool.json``.
    :param per_circuit: circuit id → :func:`analyse_circuit` result.
    :returns: the ``results.json`` summary: per-circuit scores by model and n
        (``"gp_without_power"`` is the GP score over the missed metrics other
        than power, a check that the many power misses do not decide the
        verdict alone), the median score by model and n, the median ratio per
        metric and n, the median score per template, and the verdict.
    """
    circuits = {}
    for entry in pool["circuits"]:
        cells = {(c["metric"], c["n"]): c for c in per_circuit[entry["id"]]["cells"]}
        without_power = [m for m in entry["missed"] if m != "power_w"]
        circuits[entry["id"]] = {
            model: {str(n): circuit_score(cells, entry["missed"], n, model)
                    for n in TRAIN_SIZES}
            for model in ("gp", "ridge")}
        circuits[entry["id"]]["gp_without_power"] = {
            str(n): circuit_score(cells, without_power, n) for n in TRAIN_SIZES}
    median_score = {
        model: {str(n): _median([c[model][str(n)] for c in circuits.values()])
                for n in TRAIN_SIZES}
        for model in ("gp", "ridge", "gp_without_power")}
    per_metric = {}
    for metric in ERROR_SCALE:
        per_metric[metric] = {}
        for n in TRAIN_SIZES:
            found = [ratio(c, metric) for pc in per_circuit.values()
                     for c in pc["cells"] if c["metric"] == metric and c["n"] == n]
            per_metric[metric][str(n)] = {
                "median_ratio": _median([r for r, _ in found]),
                "circuits": len(found), "flat": sum(f for _, f in found)}
    per_template = {}
    for entry in pool["circuits"]:
        per_template.setdefault(entry["template"], []).append(
            circuits[entry["id"]]["gp"][str(DECISION_N)])
    decision, median = verdict(
        [c["gp"][str(DECISION_N)] for c in circuits.values()], len(circuits))
    return {"circuit_scores": circuits, "median_score": median_score,
            "per_metric": per_metric,
            "per_template": {t: _median(s) for t, s in per_template.items()},
            "verdict": decision, "decision_median": median}


def _median(values: list[float | None]) -> float | None:
    """The median of the values that are present.

    :param values: numbers, some possibly ``None``.
    :returns: the median of the numbers, or ``None`` when there are none.
    """
    present = [v for v in values if v is not None]
    return statistics.median(present) if present else None


def analyse(workers: int) -> None:
    """Fit every circuit's learning curves, then write ``results.json`` and the
    README tables.

    :param workers: circuits fitted in parallel.
    """
    pool = json.loads(POOL.read_text())
    circuits = pool["circuits"]
    with ProcessPoolExecutor(max_workers=workers) as ex:
        fitted = dict(zip([c["id"] for c in circuits],
                          ex.map(analyse_circuit, circuits,
                                 [pool["specs"][c["spec"]] for c in circuits])))
    results = {
        "settings": {"train_sizes": list(TRAIN_SIZES), "repeats": REPEATS,
                     "min_test": MIN_TEST, "decision_n": DECISION_N,
                     "decision_ratio": DECISION_RATIO, "error_scale": ERROR_SCALE,
                     "flat_rmse": FLAT_RMSE, "seed": SEED},
        "run": json.loads(RUN_INFO.read_text()),
        "circuits": fitted,
        "summary": summarise(pool, fitted),
    }
    RESULTS.write_text(json.dumps(results, indent=1, ensure_ascii=False) + "\n")
    write_readme_tables(render_tables(pool, results))
    s = results["summary"]
    print(f"verdict: {s['verdict']} (median score at n = {DECISION_N}: "
          f"{s['decision_median']})")


# -------------------------------------------------------------------- render --

_LABEL = {"gain_db": "gain", "gbw_hz": "GBW", "phase_margin_deg": "PM",
          "slew_rate_vps": "slew", "power_w": "power",
          "output_swing_max_v": "swing high", "output_swing_min_v": "swing low"}


def _fmt(value: float | None, digits: int = 2) -> str:
    """A number for a table cell.

    :param value: the number, or ``None``.
    :param digits: decimals to show.
    :returns: the formatted number, or ``—`` when it is missing.
    """
    return "—" if value is None else f"{value:.{digits}f}"


def _table(header: list[str], body: list[list[str]]) -> list[str]:
    """A Markdown table.

    :param header: the column titles.
    :param body: the rows, one string per cell.
    :returns: the table's lines.
    """
    lines = ["| " + " | ".join(header) + " |",
             "|" + "|".join("---" for _ in header) + "|"]
    return lines + ["| " + " | ".join(row) + " |" for row in body]


def _short(template: str) -> str:
    """A template name shortened for narrow tables.

    :param template: the template name.
    :returns: the name without ``_opamp``.
    """
    return template.replace("_opamp", "")


def render_tables(pool: dict, results: dict) -> str:
    """The README's generated part: verdict, learning curves, per-metric,
    per-template and per-circuit tables, sample outcomes and knob ranges.

    :param pool: ``pool.json``.
    :param results: ``results.json``.
    :returns: Markdown, without the markers.
    """
    s = results["summary"]
    run_info = results["run"]
    ns = [str(n) for n in TRAIN_SIZES]
    out = [f"Samples from commit `{run_info['commit']}`, {run_info['ngspice']}, "
           f"{run_info['date']}; {run_info['n_samples']} Latin hypercube samples "
           f"per circuit plus the default knobs, seed {run_info['seed']}.", ""]
    out += [f"**Verdict: {s['verdict']}.** At n = {DECISION_N} training samples the "
            f"median circuit's score is **{_fmt(s['decision_median'])}** (BO needs "
            f"≤ {DECISION_RATIO}).", ""]

    out += ["### Pool", "",
            "*Missed* lists the metrics each circuit missed at the default sizing "
            "(`pool.json`), the ones its score is taken over; *re-run* is what its "
            "default-knob row missed in this run.", ""]
    body = []
    for entry in pool["circuits"]:
        rerun = results["circuits"][entry["id"]]["default_missed"]
        body.append([entry["id"], f"`{_short(entry['template'])}`", str(entry["index"]),
                     entry["spec"].split("_", 2)[2],
                     ", ".join(_LABEL[m] for m in entry["missed"]),
                     ", ".join(_LABEL.get(m, m) for m in rerun) or "none",
                     entry["why"]])
    out += _table(["id", "template", "index", "spec", "missed", "re-run", "why"],
                  body) + [""]

    out += ["### Learning curve", "",
            "Median over circuits of the score (geometric mean, over the metrics "
            "the circuit missed, of surrogate RMSE ÷ constant-offset RMSE on "
            "held-out samples). Below 1 the surrogate beats the offset.", ""]
    body = []
    for model, label in (("gp", "Gaussian process (ARD)"),
                         ("ridge", "ridge (sanity check)"),
                         ("gp_without_power", "GP, power misses left out")):
        body.append([label] + [_fmt(s["median_score"][model][n]) for n in ns])
    for model, label in (("gp", "circuits scored"),
                         ("gp_without_power", "circuits scored, power left out")):
        body.append([label] + [
            str(sum(c[model][n] is not None for c in s["circuit_scores"].values()))
            for n in ns])
    out += _table(["n training samples"] + ns, body) + [""]

    out += ["### Per metric", "",
            "Median over circuits of the GP's RMSE ratio for every analysed metric, "
            "missed or not; in brackets, circuits with enough samples / flat cells "
            "(ratio 1).", ""]
    body = []
    for metric, by_n in s["per_metric"].items():
        body.append([_LABEL[metric], ERROR_SCALE[metric]]
                    + [f"{_fmt(by_n[n]['median_ratio'])} ({by_n[n]['circuits']}/"
                       f"{by_n[n]['flat']})" for n in ns])
    out += _table(["metric", "error scale"] + [f"n = {n}" for n in ns], body) + [""]

    out += ["### Per template", "", f"Median GP score at n = {DECISION_N}.", ""]
    body = [[f"`{_short(t)}`", _fmt(v)] for t, v in s["per_template"].items()]
    out += _table(["template", "median score"], body) + [""]

    out += ["### Per circuit", "",
            f"At n = {DECISION_N}: each missed metric's GP ratio and the constant "
            "offset's held-out RMSE (dB, °, V, or ln units), then the circuit's "
            "score.", ""]
    body = []
    for entry in pool["circuits"]:
        cells = {(c["metric"], c["n"]): c
                 for c in results["circuits"][entry["id"]]["cells"]}
        parts = []
        for m in entry["missed"]:
            cell = cells.get((m, DECISION_N))
            if cell is None:
                valid = results["circuits"][entry["id"]]["valid"][m]
                parts.append(f"{_LABEL[m]}: not scored, {valid} samples with a prediction error")
                continue
            r, flat = ratio(cell, m)
            parts.append(f"{_LABEL[m]}: {_fmt(r)}{' (flat)' if flat else ''}, "
                         f"offset RMSE {cell['rmse_const']:.3g}")
        body.append([entry["id"], f"`{_short(entry['template'])}`",
                     entry["spec"].split("_", 2)[2], "; ".join(parts),
                     _fmt(s["circuit_scores"][entry["id"]]["gp"][str(DECISION_N)])])
    out += _table(["id", "template", "spec", "missed metric: ratio, offset RMSE",
                   "score"], body) + [""]

    out += ["### Sample outcomes", "",
            "Latin hypercube samples only (the default-knob row of each circuit is "
            "left out). *Unchanged* counts samples whose sized geometry equals the "
            "default sizing's; *gain-gated* counts simulated samples the designer "
            "would have skipped for a low analytic gain.", ""]
    keys = ("samples", "simulated", "sizing_failed", "bias_infeasible_sizer",
            "bias_infeasible_spice", "error", "geometry_unchanged", "gain_gated")
    totals = dict.fromkeys(keys, 0)
    body = []
    for entry in pool["circuits"]:
        o = results["circuits"][entry["id"]]["outcomes"]
        for k in keys:
            totals[k] += o[k]
        body.append([entry["id"], str(results["circuits"][entry["id"]]["knobs"])]
                    + [str(o[k]) for k in keys])
    body.append(["**all**", ""] + [f"**{totals[k]}**" for k in keys])
    body.append(["share", ""] + [f"{totals[k] / totals['samples']:.0%}" for k in keys])
    out += _table(["id", "knobs", "samples", "simulated", "sizing failed",
                   "bias ✗ sizer", "bias ✗ SPICE", "error", "unchanged",
                   "gain-gated"], body) + [""]

    out += ["### Knob ranges", "",
            "Every knob is sampled log-uniformly over [default ÷ 2, default × 2], "
            "clipped to the technology (L from L_min to the table's longest L; "
            "gm/Id within the table).", ""]
    ranges = {}
    for entry in pool["circuits"]:
        knobs, _ = load_samples(SAMPLES_DIR / f"{entry['id']}.json")
        for k in knobs:
            ranges.setdefault(k.name, (k, set()))[1].add(entry["id"])
    body = [[f"`{name}`", f"{k.default:g}", f"{k.low:.4g} – {k.high:.4g}", str(len(ids))]
            for name, (k, ids) in ranges.items()]
    out += _table(["knob", "default", "range", "circuits"], body)
    return "\n".join(out) + "\n"


def write_readme_tables(tables: str, readme: Path = README) -> None:
    """Replace the README's generated part, between the two markers.

    :param tables: the Markdown :func:`render_tables` made.
    :param readme: the README to rewrite.
    """
    text = readme.read_text()
    head, rest = text.split(BEGIN_MARK, 1)
    _, tail = rest.split(END_MARK, 1)
    readme.write_text(f"{head}{BEGIN_MARK}\n\n{tables}\n{END_MARK}{tail}")


def main(argv: list[str] | None = None) -> None:
    """Parse the command line and run a subcommand.

    :param argv: the arguments; ``None`` reads ``sys.argv``.
    """
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)
    run_p = sub.add_parser("run", help="size and simulate the samples (minutes)")
    run_p.add_argument("--circuit", action="append", dest="circuits",
                       help="only this circuit id (repeatable); default all")
    run_p.add_argument("--n", type=int, default=N_SAMPLES,
                       help=f"samples per circuit (default {N_SAMPLES})")
    run_p.add_argument("--seed", type=int, default=SEED,
                       help=f"sampling seed (default {SEED})")
    run_p.add_argument("--workers", type=int, default=20,
                       help="circuits sampled in parallel (default 20)")
    an_p = sub.add_parser("analyse", help="fit the surrogates, write the results")
    an_p.add_argument("--workers", type=int, default=10,
                      help="circuits fitted in parallel (default 10)")
    args = parser.parse_args(argv)
    if args.command == "run":
        run(args.circuits, args.n, args.seed, args.workers)
    else:
        analyse(args.workers)


if __name__ == "__main__":
    main()
