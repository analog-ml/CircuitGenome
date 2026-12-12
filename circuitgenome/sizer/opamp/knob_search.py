"""The knob search: search the sizer's own design knobs for a sizing SPICE accepts.

The retarget loop (:mod:`~circuitgenome.sizer.opamp.retarget`) moves the
targets the sizer is given, so it cannot fix a miss the sizer does not steer
on, such as power.  The knob search turns the sizer's own design choices
instead -- block channel lengths, block gm/Id values and stage current ratios
(:mod:`~circuitgenome.sizer.opamp.knob_space`) -- and lets the sizer work out
the rest.  It is a small Bayesian optimisation over a fixed pool of knob
settings:

1. **The pool.**  :data:`POOL_SIZE` knob settings from a seeded Latin
   hypercube, each sized once.  The ones the sizer itself rejects are dropped
   for free: no sizing, not bias-feasible, or stopped by the analytic gain
   gate (:func:`~circuitgenome.sizer.opamp.models.analytic_gain_gate`).
2. **Prediction picks.**  Until :data:`START_POINTS` points besides the start
   are measured, the next pick is the candidate whose predicted metrics,
   shifted by the mean prediction error measured so far, have the best worst
   margin.
3. **Model picks.**  Then a Gaussian process of each constrained metric's
   prediction error turns every candidate's prediction into a chance of
   meeting that spec, and a Gaussian process classifier gives the chance that
   its ``.op`` check passes.  The next pick is the candidate with the highest
   product of those chances.
4. **Stop** at the first measured pass, when the budget is spent, after
   :data:`OP_FAILURE_CAP` ``.op`` failures, or -- give up -- once
   :data:`GIVE_UP_POINTS` points are measured and no candidate has more than a
   :data:`GIVE_UP_CHANCE` chance.  It gives up before its first pick when the
   pool's best forecast is below :data:`EARLY_GIVE_UP_MARGIN`.

Every point is judged against the original spec by the designer's own rule
(:func:`~circuitgenome.sizer.opamp.models.worst_margin`), and the best is
returned, the start when nothing beats it.  :func:`search_pool` is the search
over any pool; :func:`search_knobs` builds a pool from any circuit type's
knobs, handed how to size a knob setting and how to measure a sizing;
:func:`knob_search` runs it for an op-amp.  Issue #373 decided the method, and
:doc:`/theory/knob_search` explains it.  scikit-learn is imported only when
a search runs (``pip install 'circuitgenome[optimize]'``).
"""
from __future__ import annotations

import math
import warnings
import zlib
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from circuitgenome.recognizer.models import (
    FunctionalBlockRecognitionResult,
    ParsedNetlist,
    SubcircuitRecognitionResult,
)
from circuitgenome.synthesizer.models import TopologyTemplate

from ..models import MetricDef, SizingResult, TechParams, normalized_margins, worst_margin
from .knob_space import Knob, circuit_knobs, decode_knobs, latin_hypercube
from .models import OPAMP_METRICS, SizingSpec, analytic_gain_gate
from .sizer import size_circuit
from .verify import bias_verdict, simulate_metrics

#: Knob settings sized per circuit; every pick comes from them.
POOL_SIZE = 256
#: Points measured after the start by the prediction rule, before the
#: Gaussian processes take over.
START_POINTS = 9
#: The fewest measured points a metric's Gaussian process is fitted on; with
#: fewer, the metric has no say in the chance of passing.
MIN_MODEL_POINTS = 3
#: Measured points, the start included, before the search may give up.
GIVE_UP_POINTS = 20
#: The search gives up when no candidate has a larger chance of passing.
GIVE_UP_CHANCE = 0.01
#: The search gives up before its first pick when the pool's best forecast
#: (the start's ``predicted_margin``) is below this.  In the #373 online A/B
#: no search that passed started below -0.022, and this would have saved 68 %
#: of the search's bench sets without losing a pass.
EARLY_GIVE_UP_MARGIN = -0.25
#: ``.op`` failures after which the search stops; they cost no bench set, so
#: without a cap a search could keep proposing circuits that do not bias.
OP_FAILURE_CAP = 10
#: Metrics the open-loop AC bench reads.  It cannot read them past its gain
#: ceiling (``SizingResult.open_loop_gain_measurable``), so a point whose
#: sizing is past it says nothing about their prediction error.
OPEN_LOOP_METRICS = ("gain_db", "gbw_hz", "phase_margin_deg")


@dataclass(frozen=True)
class Candidate:
    """One knob setting the search may pick, with what the sizer predicts for it.

    :param knobs: knob name -> value.
    :param position: each knob's place in its range, 0 to 1 on the log scale
        (:meth:`~circuitgenome.sizer.opamp.knob_space.Knob.unit_of`): the
        Gaussian processes' input.
    :param predicted: the sizer's predicted metrics, keyed like
        :data:`~circuitgenome.sizer.opamp.models.OPAMP_METRICS`.
    :param open_loop_measurable: whether the open-loop bench can read the
        predicted gain (``SizingResult.open_loop_gain_measurable``).
    """
    knobs: dict[str, float]
    position: tuple[float, ...]
    predicted: dict[str, float | None]
    open_loop_measurable: bool = True


@dataclass
class KnobSearchRound:
    """One point of the search: the knob setting it measured and how that went.

    :param round: 0 for the start, then 1, 2, ... in the order they were picked.
    :param pool_index: the candidate's index in the pool; ``None`` for the start.
    :param knobs: knob name -> value.
    :param chosen_by: ``"start"``, ``"prediction"`` (the prediction rule) or
        ``"model"`` (the Gaussian processes).
    :param chance: for a model pick, the chance of passing the models gave it
        when it was picked; ``None`` otherwise.
    :param predicted_margin: for a prediction pick, the worst margin of its
        predicted metrics shifted by the mean prediction error measured so far,
        when it was picked.  On the start, the best such margin in the whole
        pool when the search began, a forecast of the best it can reach; the
        search gives up at once when it is below :data:`EARLY_GIVE_UP_MARGIN`.
        ``None`` for a model pick.
    :param measured: the SPICE-measured metrics, keyed like the circuit type's
        metric table (:data:`~circuitgenome.sizer.opamp.models.OPAMP_METRICS`
        for an op-amp); empty when the ``.op`` check failed.
    :param margins: the normalised margin of each constrained, measured metric.
    :param worst_margin: :func:`~circuitgenome.sizer.models.worst_margin`
        of the measurement; ``-inf`` when the ``.op`` check failed.
    :param problem: why the ``.op`` check failed; ``""`` when it passed.
    """
    round: int
    pool_index: int | None
    knobs: dict[str, float]
    chosen_by: str
    chance: float | None
    predicted_margin: float | None
    measured: dict[str, float | None]
    margins: dict[str, float]
    worst_margin: float
    problem: str = ""


@dataclass
class KnobSearchResult:
    """What :func:`knob_search` returns.

    :param sizing: the best point's sizing; the start's when none beat it.
    :param measured: that point's measurement, as the simulator returned it
        (its ``notes`` included).
    :param round: the round it came from; 0 means the start came back unchanged.
    :param stop: why the search ended: ``"met"``, ``"budget"``, ``".op cap"``,
        ``"give up"``, ``"forecast"`` (it gave up before its first pick) or
        ``"pool exhausted"``.
    :param trace: every point, the start first.
    :param screened_out: how many pool candidates were dropped before any
        SPICE run, by reason.
    """
    sizing: SizingResult
    measured: dict
    round: int
    stop: str
    trace: list[KnobSearchRound]
    screened_out: dict[str, int]

    @property
    def bench_sets(self) -> int:
        """The bench sets the search ran: its measured points after the start.

        :returns: the count.
        """
        return sum(not r.problem for r in self.trace[1:])

    @property
    def op_failures(self) -> int:
        """The picks whose ``.op`` check failed, so no bench set ran.

        :returns: the count.
        """
        return sum(bool(r.problem) for r in self.trace[1:])


def require_scikit_learn() -> None:
    """Check that scikit-learn, which the knob search fits its models with,
    is installed.

    :raises RuntimeError: when it is not, with how to install it.
    """
    try:
        import sklearn  # noqa: F401
    except ImportError as error:
        raise RuntimeError(
            "the knob search needs scikit-learn, which is not installed — "
            "install it with `pip install 'circuitgenome[optimize]'`") from error


def prediction_error_model(dims: int, seed: int):
    """The Gaussian process one metric's prediction error is modelled with.

    Issue #370 validated it on the knob-search benchmark: a Matérn 5/2 kernel
    with one length scale per knob (ARD), a fitted amplitude and a white-noise
    term, on standardised errors, with two optimiser restarts.

    :param dims: the number of knobs.
    :param seed: the seed of the optimiser restarts.
    :returns: an unfitted
        :class:`sklearn.gaussian_process.GaussianProcessRegressor`.
    """
    import numpy as np
    from sklearn.gaussian_process import GaussianProcessRegressor
    from sklearn.gaussian_process.kernels import ConstantKernel, Matern, WhiteKernel

    kernel = (ConstantKernel(1.0, (1e-3, 1e3))
              * Matern(np.ones(dims), (1e-2, 1e2), nu=2.5)
              + WhiteKernel(1e-2, (1e-6, 1e1)))
    return GaussianProcessRegressor(kernel, normalize_y=True,
                                    n_restarts_optimizer=2, random_state=seed)


def knob_search(
    parsed: ParsedNetlist,
    sr_result: SubcircuitRecognitionResult,
    fbr_result: FunctionalBlockRecognitionResult,
    topology: TopologyTemplate,
    tech: TechParams,
    spec: SizingSpec,
    netlist_text: str,
    start: SizingResult,
    start_measured: dict,
    budget: int,
    *,
    simulate: Callable[[str, SizingResult, TechParams, SizingSpec], dict] = simulate_metrics,
    check_bias: Callable[[str, SizingResult, TechParams, SizingSpec],
                         tuple[bool, str]] = bias_verdict,
) -> KnobSearchResult:
    """Search a circuit's design knobs for a sizing that meets ``spec``.

    It lists the circuit's knobs (:func:`~.knob_space.circuit_knobs`) and runs
    :func:`search_knobs` on them, seeded by the netlist: each knob setting is
    sized by :func:`size_knob_setting`, and each pick has its bias checked and
    is then measured (:func:`measure_sizing`).

    :param parsed: the parsed netlist, as :func:`~.sizer.size_circuit` takes it.
    :param sr_result: its subcircuit recognition result.
    :param fbr_result: its functional block recognition result.
    :param topology: its topology template.
    :param tech: the technology to size and simulate in; it needs a gm/Id table.
    :param spec: the spec; every point is judged against it.
    :param netlist_text: the unsized flat netlist the bias check and the
        simulator read; its text also seeds the search.
    :param start: the sizing at the default knobs and ``spec``, already
        bias-sound.
    :param start_measured: its measurement.
    :param budget: the most measured points, the start included: the search
        runs at most ``budget − 1`` bench sets.
    :param simulate: measures a sizing; ngspice's
        :func:`~.verify.simulate.simulate_metrics` unless a test injects one.
    :param check_bias: the bias gate; :func:`~.verify.op.bias_verdict`
        unless a test injects one.
    :returns: the best point, the start when none beats it, and the trace.
    :raises RuntimeError: when scikit-learn is not installed.
    """
    require_scikit_learn()
    knobs = circuit_knobs(fbr_result, topology, tech, spec)
    return search_knobs(
        knobs, spec, start, start_measured, budget, zlib.crc32(netlist_text.encode()),
        size=lambda values: size_knob_setting(parsed, sr_result, fbr_result, topology,
                                              tech, spec, knobs, values),
        measure=lambda sizing: measure_sizing(netlist_text, sizing, tech, spec,
                                              simulate, check_bias))


def search_knobs(
    knobs: list[Knob],
    spec,
    start: SizingResult,
    start_measured: dict,
    budget: int,
    seed: int,
    *,
    size: Callable[[list[float]], tuple[SizingResult | None, str]],
    measure: Callable[[SizingResult], tuple[dict, str]],
    metrics: tuple[MetricDef, ...] = OPAMP_METRICS,
) -> KnobSearchResult:
    """The knob search over any circuit type's knobs.

    It sizes :data:`POOL_SIZE` knob settings from a Latin hypercube, drops the
    ones the sizer rejects, and runs :func:`search_pool` on the rest,
    measuring each pick.  The circuit type hands it how to size a knob setting
    and how to measure a sizing.

    :param knobs: the circuit's knobs.
    :param spec: the spec; every point is judged against it.
    :param start: the sizing at the default knobs and ``spec``.
    :param start_measured: its measurement.
    :param budget: the most measured points, the start included.
    :param seed: seeds the Latin hypercube and the Gaussian processes.
    :param size: sizes the circuit at one value per knob: ``(sizing, "")``,
        or ``(sizing or None, reason)`` when the sizer itself rejects the
        setting.
    :param measure: measures a sizing: ``(measured, "")``, or ``({}, reason)``
        when it cannot bias.
    :param metrics: the circuit type's metric table, which the spec, the
        predictions and the measurements are keyed by.
    :returns: the best point, the start when none beats it, and the trace.
    :raises RuntimeError: when scikit-learn is not installed.
    """
    names = [k.name for k in knobs]
    start_candidate = Candidate(
        {k.name: k.default for k in knobs}, tuple(k.unit_of(k.default) for k in knobs),
        dict(start.metrics), start.open_loop_gain_measurable)

    pool, sizings, screened_out = [], [], Counter()
    for point in latin_hypercube(POOL_SIZE, len(knobs), str(seed)):
        values = [k.value_at(u) for k, u in zip(knobs, point)]
        sizing, reason = size(values)
        if reason:
            screened_out[reason] += 1
            continue
        pool.append(Candidate(dict(zip(names, values)),
                              tuple(k.unit_of(v) for k, v in zip(knobs, values)),
                              dict(sizing.metrics), sizing.open_loop_gain_measurable))
        sizings.append(sizing)

    raw_measured: dict[int, dict] = {}

    def evaluate(index: int) -> tuple[dict, str]:
        """Measure one pool candidate.

        :param index: the candidate's index in the pool.
        :returns: ``(measured, "")``, or ``({}, reason)`` when it cannot bias.
        """
        measured, problem = measure(sizings[index])
        if not problem:
            raw_measured[index] = measured
        return measured, problem

    trace, best, stop = search_pool(start_candidate, start_measured, pool, spec,
                                    evaluate, budget, seed, metrics=metrics)
    index = trace[best].pool_index
    if index is None:
        return KnobSearchResult(start, start_measured, 0, stop, trace, dict(screened_out))
    return KnobSearchResult(sizings[index], raw_measured[index], best, stop, trace,
                            dict(screened_out))


def size_knob_setting(
    parsed: ParsedNetlist,
    sr_result: SubcircuitRecognitionResult,
    fbr_result: FunctionalBlockRecognitionResult,
    topology: TopologyTemplate,
    tech: TechParams,
    spec: SizingSpec,
    knobs: list[Knob],
    values: list[float],
) -> tuple[SizingResult | None, str]:
    """Size a circuit at one knob setting, and say whether the sizer itself
    rejects it.

    The knob search sizes its pool with it and single-circuit mode
    (:mod:`~circuitgenome.sizer.opamp.optimize`) every point it tries, so both
    turn away the same knob settings at no SPICE cost (:func:`_screened_out`).

    :param parsed: the parsed netlist.
    :param sr_result: its subcircuit recognition result.
    :param fbr_result: its functional block recognition result.
    :param topology: its topology template.
    :param tech: the technology; it needs a gm/Id table.
    :param spec: the spec the sizing is judged against; the knobs replace its
        stage current ratios only in the spec the sizer is given.
    :param knobs: the circuit's knobs.
    :param values: one value per knob.
    :returns: ``(sizing, "")``; ``(sizing, reason)`` when the sizer rejects
        it, with :func:`_screened_out`'s reason; ``(None, "sizing raised")``
        when the sizer raised.
    """
    intent, knob_spec = decode_knobs(knobs, values, spec, tech)
    try:
        sizing = size_circuit(parsed, sr_result, fbr_result, topology, tech,
                              knob_spec, intent=intent)
    except Exception:   # a knob setting the sizer cannot handle
        return None, "sizing raised"
    return sizing, _screened_out(sizing, spec)


def measure_sizing(
    netlist_text: str,
    sizing: SizingResult,
    tech: TechParams,
    spec: SizingSpec,
    simulate: Callable[[str, SizingResult, TechParams, SizingSpec], dict],
    check_bias: Callable[[str, SizingResult, TechParams, SizingSpec], tuple[bool, str]],
) -> tuple[dict, str]:
    """Check a sizing's bias in SPICE and, when it is sound, run its bench set.

    The knob search and single-circuit mode measure every point through it,
    so both put the same bias gate before the bench, as the designer does.

    :param netlist_text: the unsized flat netlist.
    :param sizing: the sizing.
    :param tech: the technology.
    :param spec: the spec whose supply, bias current and load the benches use.
    :param simulate: measures a sizing, e.g.
        :func:`~.verify.simulate.simulate_metrics`.
    :param check_bias: the bias gate, e.g. :func:`~.verify.op.bias_verdict`.
    :returns: ``(measured, "")``, or ``({}, reason)`` when the bias check
        failed.
    """
    sound, problem = check_bias(netlist_text, sizing, tech, spec)
    if not sound:
        return {}, problem or "bias not sound"
    return simulate(netlist_text, sizing, tech, spec), ""


def _screened_out(sizing: SizingResult, spec: SizingSpec) -> str:
    """Why the sizer itself rejects a knob setting, at no SPICE cost.

    :param sizing: the knob setting's sizing.
    :param spec: the spec.
    :returns: ``"sizing failed"``, ``"not bias-feasible"`` or ``"analytic gain
        gate"``; ``""`` when the setting may go to SPICE (in the knob search:
        it stays in the pool).
    """
    if not sizing.transistors or sizing.solver_status != "GMID":
        return "sizing failed"
    if not sizing.bias_feasible:
        return "not bias-feasible"
    if analytic_gain_gate(sizing.metrics, spec):
        return "analytic gain gate"
    return ""


def search_pool(
    start: Candidate,
    start_measured: dict,
    pool: Sequence[Candidate],
    spec,
    evaluate: Callable[[int], tuple[dict, str]],
    budget: int,
    seed: int,
    *,
    metrics: tuple[MetricDef, ...] = OPAMP_METRICS,
) -> tuple[list[KnobSearchRound], int, str]:
    """Pick from ``pool``, one candidate at a time, until one meets ``spec``.

    The picks follow the module's rules: prediction picks first, then model
    picks, stopping at the first pass, the budget, the ``.op`` cap, or when
    giving up, which it does before the first pick when the pool's best
    forecast is below :data:`EARLY_GIVE_UP_MARGIN`.  It never sizes or
    simulates by itself: ``evaluate`` measures a pick, so the live search and
    the replay benchmark run the same code.  Its Gaussian processes are
    fitted on one BLAS thread, so a run gives the same picks on every machine
    and does not crowd out parallel workers.

    :param start: the default knob setting.
    :param start_measured: its measurement.
    :param pool: the candidates.
    :param spec: the spec; every point is judged against it.
    :param evaluate: measures the candidate at a pool index: ``(measured,
        "")``, or ``({}, reason)`` with a non-empty reason when its ``.op``
        check failed.
    :param budget: the most measured points, the start included.
    :param seed: seeds the Gaussian processes' optimiser restarts.
    :param metrics: the circuit type's metric table, which the spec, the
        predictions and the measurements are keyed by.
    :returns: ``(trace, best, stop)``: every point, the start first; the index
        in the trace of the one with the best worst margin (the earliest on a
        tie, so the start wins one); and why the search stopped (see
        :class:`KnobSearchResult`).
    :raises RuntimeError: when scikit-learn is not installed.
    """
    require_scikit_learn()
    # threadpool_limits caps only the libraries already loaded, so SciPy's
    # BLAS and OpenMP are loaded first, with scikit-learn's Gaussian processes.
    import sklearn.gaussian_process  # noqa: F401
    from threadpoolctl import threadpool_limits

    measured_points = [(start, start_measured)]
    op_outcomes = [(start.position, True)]
    offsets = _mean_errors(measured_points, spec, metrics)
    trace = [_round(0, None, start, "start", start_measured, "", spec, metrics,
                    predicted_margin=max(
                        (_shifted_worst_margin(c, offsets, spec, metrics) for c in pool),
                        default=None))]
    left = list(range(len(pool)))
    with threadpool_limits(1):
        while True:
            op_failures = sum(not passed for _, passed in op_outcomes)
            if trace[-1].worst_margin >= 0:
                stop = "met"
            elif len(measured_points) >= budget:
                stop = "budget"
            elif op_failures >= OP_FAILURE_CAP:
                stop = ".op cap"
            elif not left:
                stop = "pool exhausted"
            elif len(trace) == 1 and trace[0].predicted_margin < EARLY_GIVE_UP_MARGIN:
                stop = "forecast"
            else:
                stop = ""
            if stop:
                break
            chance = predicted_margin = None
            if len(measured_points) <= START_POINTS:
                chosen_by = "prediction"
                offsets = _mean_errors(measured_points, spec, metrics)
                scores = [_shifted_worst_margin(pool[i], offsets, spec, metrics)
                          for i in left]
                pick = max(range(len(left)), key=lambda j: (scores[j], -j))
                predicted_margin = scores[pick]
            else:
                chosen_by = "model"
                log_chances = _log_chances([pool[i] for i in left], start,
                                           measured_points, op_outcomes, spec, seed,
                                           metrics)
                pick = max(range(len(left)), key=lambda j: (log_chances[j], -j))
                chance = math.exp(log_chances[pick])
                if len(measured_points) >= GIVE_UP_POINTS and chance < GIVE_UP_CHANCE:
                    stop = "give up"
                    break
            index = left.pop(pick)
            measured, problem = evaluate(index)
            op_outcomes.append((pool[index].position, not problem))
            if not problem:
                measured_points.append((pool[index], measured))
            trace.append(_round(len(trace), index, pool[index], chosen_by, measured,
                                problem, spec, metrics, chance, predicted_margin))
    best = max(range(len(trace)), key=lambda i: (trace[i].worst_margin, -i))
    return trace, best, stop


def _round(number: int, pool_index: int | None, candidate: Candidate, chosen_by: str,
           measured: dict, problem: str, spec, metrics: tuple[MetricDef, ...],
           chance: float | None = None,
           predicted_margin: float | None = None) -> KnobSearchRound:
    """One point of the trace, judged against the spec.

    :param number: its round number.
    :param pool_index: the candidate's pool index; ``None`` for the start.
    :param candidate: the knob setting.
    :param chosen_by: how it was picked.
    :param measured: its measurement; empty when the ``.op`` check failed.
    :param problem: why the ``.op`` check failed, or ``""``.
    :param spec: the spec.
    :param metrics: the circuit type's metric table.
    :param chance: the model's chance of passing, for a model pick.
    :param predicted_margin: the shifted predicted worst margin, for a
        prediction pick or the start.
    :returns: the round.
    """
    if problem:
        return KnobSearchRound(number, pool_index, dict(candidate.knobs), chosen_by,
                               chance, predicted_margin, {}, {}, -math.inf, problem)
    return KnobSearchRound(number, pool_index, dict(candidate.knobs), chosen_by, chance,
                           predicted_margin,
                           {m.key: measured.get(m.key) for m in metrics},
                           normalized_margins(measured, spec, metrics),
                           worst_margin(measured, spec, metrics))


def on_error_scale(metric: MetricDef, value: float) -> float | None:
    """A metric value on the scale its prediction error is taken on.

    Single-circuit mode (:mod:`~circuitgenome.sizer.opamp.optimize`) ranks
    designs by a metric on this scale too.

    :param metric: the metric.
    :param value: its value, in SI units.
    :returns: the value on an ``"additive"`` scale, its logarithm on a
        ``"log"`` one; ``None`` when a log-scale value is not positive.
    """
    if metric.error_scale == "additive":
        return value
    return math.log(value) if value > 0 else None


def _model_data(metric: MetricDef, measured_points: list[tuple[Candidate, dict]],
                direct: bool) -> tuple[list[tuple[float, ...]], list[float]]:
    """What one metric's model is fitted on: every measured point that
    measured it.

    The rule is the knob-search benchmark's (#370): a point counts when the
    metric was measured, it was predicted (unless ``direct``), both are
    positive on a log scale, and, for a metric the open-loop bench reads,
    that bench could read the point's predicted gain.

    :param metric: the metric.
    :param measured_points: ``(candidate, measurement)`` of every measured
        point; ``.op`` failures are never among them.
    :param direct: ``True`` to model the measured value itself, for a metric
        the sizer does not predict; ``False`` to model the prediction error.
    :returns: ``(positions, values)``: each point's knob position and its
        prediction error (or measured value), on the metric's scale.
    """
    positions, values = [], []
    for candidate, measured in measured_points:
        if measured.get(metric.key) is None:
            continue
        if metric.key in OPEN_LOOP_METRICS and not candidate.open_loop_measurable:
            continue
        value = on_error_scale(metric, measured[metric.key])
        if not direct:
            predicted = candidate.predicted.get(metric.key)
            predicted = None if predicted is None else on_error_scale(metric, predicted)
            value = None if value is None or predicted is None else value - predicted
        if value is not None:
            positions.append(candidate.position)
            values.append(value)
    return positions, values


def _constrained(spec, metrics: tuple[MetricDef, ...]) -> list[MetricDef]:
    """The metrics the spec constrains.

    :param spec: the spec.
    :param metrics: the circuit type's metric table.
    :returns: their rows of the metric table, in report order.
    """
    return [m for m in metrics if getattr(spec, m.spec_field) is not None]


def _mean_errors(measured_points: list[tuple[Candidate, dict]], spec,
                 metrics: tuple[MetricDef, ...] = OPAMP_METRICS) -> dict[str, float]:
    """Each constrained metric's mean prediction error over the points measured
    so far, on its own scale.

    :param measured_points: ``(candidate, measurement)`` of every measured point.
    :param spec: the spec.
    :param metrics: the circuit type's metric table.
    :returns: metric key -> mean error; 0 for a metric with no error measured.
    """
    offsets = {}
    for metric in _constrained(spec, metrics):
        _, errors = _model_data(metric, measured_points, direct=False)
        offsets[metric.key] = sum(errors) / len(errors) if errors else 0.0
    return offsets


def _shifted_worst_margin(candidate: Candidate, offsets: dict[str, float], spec,
                          metrics: tuple[MetricDef, ...] = OPAMP_METRICS) -> float:
    """The prediction rule's score: the worst margin of a candidate's predicted
    metrics, each shifted by its mean prediction error measured so far.

    The shift is the retarget loop's idea: a model that read a metric 2 dB
    high on the points measured so far likely reads it 2 dB high here too.  A
    metric the candidate has no prediction for is left out.

    :param candidate: the candidate.
    :param offsets: each constrained metric's mean prediction error
        (:func:`_mean_errors`).
    :param spec: the spec.
    :param metrics: the circuit type's metric table.
    :returns: the smallest normalised margin of the shifted predictions;
        ``inf`` when none could be computed.
    """
    worst = math.inf
    for metric in _constrained(spec, metrics):
        predicted = candidate.predicted.get(metric.key)
        predicted = None if predicted is None else on_error_scale(metric, predicted)
        if predicted is None:
            continue
        shifted = predicted + offsets[metric.key]
        value = shifted if metric.error_scale == "additive" else math.exp(shifted)
        worst = min(worst, metric.normalized_margin(value, spec))
    return worst


def _log_chances(candidates: list[Candidate], start: Candidate,
                 measured_points: list[tuple[Candidate, dict]],
                 op_outcomes: list[tuple[tuple[float, ...], bool]],
                 spec, seed: int,
                 metrics: tuple[MetricDef, ...] = OPAMP_METRICS) -> list[float]:
    """The logarithm of each candidate's chance of passing, by the models.

    Per constrained metric, a Gaussian process (:func:`prediction_error_model`)
    of the prediction error -- or of the measured value, for a metric the
    sizer does not predict at the start -- gives the measurement it expects
    and its spread; the chance of meeting the spec is the normal probability
    of landing on the right side of the limit.  A metric with fewer than
    :data:`MIN_MODEL_POINTS` points, or that a candidate has no prediction
    for, has no say.  Once ``.op`` has both passed and failed, a Gaussian
    process classifier's chance that it passes multiplies in.

    :param candidates: the candidates still in the pool.
    :param start: the start, whose prediction decides which metrics are
        modelled directly.
    :param measured_points: ``(candidate, measurement)`` of every measured point.
    :param op_outcomes: ``(knob position, .op passed)`` of every point that
        went to SPICE.
    :param spec: the spec.
    :param seed: the models' seed.
    :param metrics: the circuit type's metric table.
    :returns: one log chance per candidate; the sum of the per-metric log
        chances and the ``.op`` one, so a tiny chance still ranks.
    """
    import numpy as np
    from scipy.stats import norm
    from sklearn.exceptions import ConvergenceWarning
    from sklearn.gaussian_process import GaussianProcessClassifier
    from sklearn.gaussian_process.kernels import ConstantKernel, Matern

    grid = np.array([c.position for c in candidates])
    dims = grid.shape[1]
    log_chance = np.zeros(len(candidates))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", ConvergenceWarning)
        for metric in _constrained(spec, metrics):
            direct = start.predicted.get(metric.key) is None
            positions, values = _model_data(metric, measured_points, direct)
            if len(values) < MIN_MODEL_POINTS:
                continue
            model = prediction_error_model(dims, seed).fit(np.array(positions),
                                                           np.array(values))
            mean, spread = model.predict(grid, return_std=True)
            limit = on_error_scale(metric, getattr(spec, metric.spec_field))
            side = 1.0 if metric.is_min else -1.0
            for j, candidate in enumerate(candidates):
                if direct:
                    expected = mean[j]
                else:
                    predicted = candidate.predicted.get(metric.key)
                    predicted = None if predicted is None else on_error_scale(metric, predicted)
                    if predicted is None:
                        continue
                    expected = predicted + mean[j]
                log_chance[j] += norm.logcdf(side * (expected - limit) / max(spread[j], 1e-12))
        if len({passed for _, passed in op_outcomes}) == 2:
            classifier = GaussianProcessClassifier(
                ConstantKernel(1.0, (1e-3, 1e3)) * Matern(np.ones(dims), (1e-2, 1e2), nu=2.5),
                random_state=seed)
            classifier.fit(np.array([p for p, _ in op_outcomes]),
                           np.array([passed for _, passed in op_outcomes], dtype=int))
            log_chance += np.log(np.clip(classifier.predict_proba(grid)[:, 1], 1e-300, None))
    return [float(v) for v in log_chance]
