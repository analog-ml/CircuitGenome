"""Single-circuit mode: the best design of one circuit, by CMA-ES over its knobs.

The knob search (:mod:`~circuitgenome.sizer.opamp.knob_search`) is for many
circuits: it spends a few bench sets on each and stops at the first pass.
Single-circuit mode spends hundreds on one circuit, and goes on after the
first pass to find its best design by one of the designer's best-point
criteria (:data:`~circuitgenome.sizer.opamp.models.BEST_CRITERIA`).  It turns
the same knobs (:mod:`~circuitgenome.sizer.opamp.knob_space`) with CMA-ES, an
evolution strategy (pycma):

1. **The start.**  The default knob setting -- the sizing the sizer makes on
   its own -- is measured first, so the result is never worse than it.
2. **Generations.**  CMA-ES draws a generation of knob settings around its
   mean, in unit coordinates (each knob 0 to 1 over its log range).  Each is
   sized, screened, checked in ``.op`` and measured exactly as the knob search
   does it (:func:`~circuitgenome.sizer.opamp.knob_search.size_knob_setting`,
   :func:`~circuitgenome.sizer.opamp.knob_search.measure_sizing`), in
   parallel worker processes when asked.  CMA-ES then moves its mean towards
   the best of them and adapts its step size and shape.
3. **The objective** (:func:`point_rank`).  The spec is a hard constraint: a
   point that meets it beats every point that misses it, and among misses the
   better worst margin wins.  Below the misses come the points whose bench
   could not read a constrained metric, then the ones stopped before their
   bench, then the ones the sizer could not size.
4. **Stop** when the budget of bench sets is spent, when as many points as
   the budget were stopped before their bench, or when CMA-ES stops by its
   own rules.

Every point is judged against the original spec by the designer's own rules,
and the best is returned.  Issue #373 decided the method, and
:doc:`/theory/single_circuit_mode` explains it.  pycma is imported only when
a run starts (``pip install 'circuitgenome[optimize]'``).
"""
from __future__ import annotations

import math
import multiprocessing
import warnings
from collections.abc import Callable, Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass

from circuitgenome.recognizer.models import (
    FunctionalBlockRecognitionResult,
    ParsedNetlist,
    SubcircuitRecognitionResult,
)
from circuitgenome.synthesizer.models import TopologyTemplate

from ..models import SizingResult, TechParams
from .knob_search import measure_sizing, on_error_scale, size_knob_setting
from .knob_space import Knob, circuit_knobs
from .models import (
    BEST_CRITERIA,
    OPAMP_METRIC,
    OPAMP_METRICS,
    SizingSpec,
    normalized_margins,
    worst_margin,
)
from .verify import bias_verdict, simulate_metrics

#: CMA-ES's first step size, in unit knob coordinates.  The best setting is
#: expected within three steps of the start, and from a default in the middle
#: of its range three steps reach either end.
SIGMA0 = 0.2
#: CMA-ES stops once its steps on every knob are below this, in unit knob
#: coordinates.  A knob value is kept to four significant digits, so a finer
#: step would only measure the same circuit again.
TOLX = 1e-3
#: A point's status when the sizer could not size it at all.
NOT_SIZED = ("sizing raised", "sizing failed")


@dataclass
class OptimizePoint:
    """One knob setting the run tried, and how it went.

    :param index: 0 for the start, then 1, 2, ... in the order they were tried.
    :param generation: 0 for the start, then CMA-ES's generation, from 1.
    :param knobs: knob name -> value.
    :param status: ``"measured"`` when its bench set ran; otherwise why it
        stopped before: ``"sizing raised"``, ``"sizing failed"``, ``"not
        bias-feasible"``, ``"analytic gain gate"`` (the sizer's own screen,
        :func:`~circuitgenome.sizer.opamp.knob_search.size_knob_setting`),
        ``".op failed"`` (the SPICE bias check) or ``"error"`` (measuring
        raised).
    :param problem: the ``.op`` check's or the error's explanation; ``""``
        otherwise.
    :param predicted: the sizer's predicted metrics; empty when it raised.
    :param measured: the SPICE-measured metrics, keyed like
        :data:`~circuitgenome.sizer.opamp.models.OPAMP_METRICS`; empty when
        its bench set did not run.
    :param margins: the normalised margin of each constrained, measured metric.
    :param worst_margin: :func:`~circuitgenome.sizer.opamp.models.worst_margin`
        of the measurement; ``-inf`` when its bench set did not run.
    :param objective: the number CMA-ES was given for it (:func:`objective_value`):
        lower is better.
    """
    index: int
    generation: int
    knobs: dict[str, float]
    status: str
    problem: str
    predicted: dict[str, float | None]
    measured: dict[str, float | None]
    margins: dict[str, float]
    worst_margin: float
    objective: float = 0.0


@dataclass
class OptimizeResult:
    """What :func:`optimize_knobs` returns.

    :param sizing: the best point's sizing; ``None`` only when no point could
        be sized.
    :param measured: the best point's measurement as the simulator returned
        it (its ``notes`` included); empty when its bench set did not run.
    :param best: the best point's index in ``trace``.
    :param met: whether the best point meets the spec.
    :param stop: why the run ended: ``"budget"``, ``"unmeasured cap"``, or
        ``"cma:<name>"`` for one of CMA-ES's own stops (e.g. ``"cma:tolx"``).
    :param trace: every point, the start first.
    :param knobs: the circuit's knobs.
    :param seed: the seed CMA-ES drew its generations with.
    :param popsize: the points per generation.
    """
    sizing: SizingResult | None
    measured: dict
    best: int
    met: bool
    stop: str
    trace: list[OptimizePoint]
    knobs: list[Knob]
    seed: int
    popsize: int

    @property
    def bench_sets(self) -> int:
        """The bench sets the run spent, the start's included.

        :returns: the count.
        """
        return sum(p.status == "measured" for p in self.trace)

    @property
    def unmeasured(self) -> int:
        """The points stopped before their bench set.

        :returns: the count.
        """
        return len(self.trace) - self.bench_sets


@dataclass(frozen=True)
class _Circuit:
    """Everything one evaluation needs besides its knob values; a run sends it
    once to each worker process.

    :param parsed: the parsed netlist.
    :param sr_result: its subcircuit recognition result.
    :param fbr_result: its functional block recognition result.
    :param topology: its topology template.
    :param tech: the technology.
    :param spec: the spec.
    :param netlist_text: the unsized flat netlist.
    :param knobs: the circuit's knobs.
    :param simulate: measures a sizing.
    :param check_bias: the bias gate.
    """
    parsed: ParsedNetlist
    sr_result: SubcircuitRecognitionResult
    fbr_result: FunctionalBlockRecognitionResult
    topology: TopologyTemplate
    tech: TechParams
    spec: SizingSpec
    netlist_text: str
    knobs: list[Knob]
    simulate: Callable
    check_bias: Callable


def require_pycma():
    """Import pycma, which single-circuit mode runs CMA-ES with.

    pycma warns on import when matplotlib (its plotting) is missing; that
    warning is silenced, since single-circuit mode does not plot.

    :returns: the ``cma`` module.
    :raises RuntimeError: when it is not installed, with how to install it.
    """
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            import cma
    except ImportError as error:
        raise RuntimeError(
            "single-circuit mode needs pycma (`cma`), which is not installed — "
            "install it with `pip install 'circuitgenome[optimize]'`") from error
    return cma


def optimize_knobs(
    parsed: ParsedNetlist,
    sr_result: SubcircuitRecognitionResult,
    fbr_result: FunctionalBlockRecognitionResult,
    topology: TopologyTemplate,
    tech: TechParams,
    spec: SizingSpec,
    netlist_text: str,
    objective: str = "most_robust",
    budget: int = 300,
    *,
    workers: int = 1,
    seed: int = 0,
    progress: Callable[[str], None] | None = None,
    simulate: Callable[[str, SizingResult, TechParams, SizingSpec], dict] = simulate_metrics,
    check_bias: Callable[[str, SizingResult, TechParams, SizingSpec],
                         tuple[bool, str]] = bias_verdict,
) -> OptimizeResult:
    """Search one circuit's design knobs, with CMA-ES, for its best design.

    It measures the default knob setting first, then lets CMA-ES draw
    generations of knob settings, each sized and measured as the knob search
    does, and ranks every point by :func:`point_rank`.  A seed fixes the
    whole run: the same seed gives the same trace at any number of workers.

    :param parsed: the parsed netlist, as
        :func:`~circuitgenome.sizer.opamp.sizer.size_circuit` takes it.
    :param sr_result: its subcircuit recognition result.
    :param fbr_result: its functional block recognition result.
    :param topology: its topology template.
    :param tech: the technology to size and simulate in; it needs a gm/Id table.
    :param spec: the spec; a hard constraint every point is judged against.
    :param netlist_text: the unsized flat netlist the bias check and the
        simulator read.
    :param objective: a name in
        :data:`~circuitgenome.sizer.opamp.models.BEST_CRITERIA`: what the best
        design maximises (or, for ``lowest_power``, minimises) among the
        points that meet the spec.
    :param budget: the most bench sets the run spends, the start's included.
        A point stopped before its bench set costs none, but the run also
        stops once ``budget`` such points were tried, so it tries at most
        ``2 × budget`` points.
    :param workers: processes that measure a generation's points in parallel;
        1 measures them one after another in this process.  More than the
        points per generation (8 to 12) gains nothing.
    :param seed: seeds CMA-ES's random draws.
    :param progress: optional line sink (e.g. ``print``) for a line per
        generation.
    :param simulate: measures a sizing; ngspice's
        :func:`~circuitgenome.sizer.opamp.verify.simulate.simulate_metrics`
        unless a test injects one.  With ``workers`` above 1 it must be a
        module-level function, since it is sent to the workers.
    :param check_bias: the bias gate;
        :func:`~circuitgenome.sizer.opamp.verify.op.bias_verdict` unless a test
        injects one; the same rule about ``workers`` applies.
    :returns: the best point, the trace and why the run stopped.
    :raises RuntimeError: when pycma is not installed.
    :raises ValueError: for an unknown objective, a budget below 1, or
        ``most_robust`` with a spec that constrains no metric.
    """
    cma = require_pycma()
    import numpy as np

    _check_objective(objective, spec)
    if budget < 1:
        raise ValueError(f"the budget must be at least 1 bench set, not {budget}")
    knobs = circuit_knobs(fbr_result, topology, tech, spec)
    start = [k.unit_of(k.default) for k in knobs]
    rng = np.random.default_rng(seed)
    es = cma.CMAEvolutionStrategy(start, SIGMA0, {
        "bounds": [0.0, 1.0], "tolx": TOLX,
        "seed": math.nan, "randn": lambda *shape: rng.standard_normal(shape),
        "verbose": -9, "verb_disp": 0, "verb_log": 0})
    circuit = _Circuit(parsed, sr_result, fbr_result, topology, tech, spec,
                       netlist_text, knobs, simulate, check_bias)
    say = progress or (lambda _line: None)
    say(f"{parsed.name} ({topology.name}, {tech.name}): {len(knobs)} knobs, "
        f"{es.popsize} points per generation, objective {objective}, "
        f"budget {budget} bench sets, seed {seed}")

    trace: list[OptimizePoint] = []
    ranks: list[tuple[int, float]] = []
    best = {"index": 0, "sizing": None, "measured": {}}

    def record(generation: int, position: list[float], outcome: tuple) -> float:
        """Add one evaluated point to the trace, and keep it if it is the best
        so far (the earliest wins a tie, so the start wins one).

        :param generation: its generation; 0 for the start.
        :param position: its unit coordinates.
        :param outcome: what :func:`_evaluate` returned for it.
        :returns: its objective value, for CMA-ES.
        """
        status, problem, sizing, measured = outcome
        point = OptimizePoint(
            len(trace), generation, {k.name: k.value_at(u) for k, u in zip(knobs, position)},
            status, problem, dict(sizing.metrics) if sizing is not None else {},
            {key: measured.get(key) for key in OPAMP_METRIC} if measured else {},
            normalized_margins(measured, spec),
            worst_margin(measured, spec) if measured else -math.inf)
        distance = math.dist(position, start) / math.sqrt(len(knobs))
        rank = point_rank(point, spec, objective, distance)
        point.objective = objective_value(*rank)
        if not ranks or _better(rank, ranks[best["index"]]):
            best.update(index=len(trace), sizing=sizing, measured=measured)
        trace.append(point)
        ranks.append(rank)
        return point.objective

    with _evaluator(circuit, workers, es.popsize) as evaluate_all:
        record(0, start, evaluate_all([start])[0])
        say(f"  start: {describe_point(trace[0], spec, objective)}")
        stop, generation = "", 0
        while not stop:
            bench_sets = sum(p.status == "measured" for p in trace)
            unmeasured = len(trace) - bench_sets
            if bench_sets >= budget:
                stop = "budget"
            elif unmeasured >= budget:
                stop = "unmeasured cap"
            elif es.stop():
                stop = "cma:" + next(iter(es.stop()))
            if stop:
                break
            generation += 1
            asked = es.ask()
            room = min(budget - bench_sets, budget - unmeasured)
            if room < len(asked):
                # The last generation, cut to what the limits leave.  CMA-ES
                # cannot learn from part of a generation, and need not: the
                # run ends here.
                asked = asked[:room]
                stop = "budget" if room == budget - bench_sets else "unmeasured cap"
            positions = [list(x) for x in asked]
            values = [record(generation, position, outcome)
                      for position, outcome in zip(positions, evaluate_all(positions))]
            if not stop:
                es.tell(asked, values)
            say(f"  generation {generation:3d}: "
                f"{sum(p.status == 'measured' for p in trace):4d} bench sets, best so far: "
                f"{describe_point(trace[best['index']], spec, objective)}")

    return OptimizeResult(best["sizing"], best["measured"], best["index"],
                          ranks[best["index"]][0] <= 1, stop, trace, knobs, seed,
                          es.popsize)


def _check_objective(objective: str, spec: SizingSpec) -> None:
    """Refuse an objective the run could not rank designs by.

    :param objective: the objective's name.
    :param spec: the spec.
    :raises ValueError: for a name not in
        :data:`~circuitgenome.sizer.opamp.models.BEST_CRITERIA`, or for
        ``most_robust`` when the spec constrains no metric, so that every
        design meets it with an infinite margin.
    """
    if objective not in BEST_CRITERIA:
        raise ValueError(f"unknown objective '{objective}' — choose one of "
                         f"{', '.join(BEST_CRITERIA)}")
    constrained = any(getattr(spec, m.spec_field) is not None for m in OPAMP_METRICS)
    if BEST_CRITERIA[objective][0] is None and not constrained:
        raise ValueError(f"the objective '{objective}' ranks designs by their worst "
                         "margin, but the spec constrains no metric — add a limit "
                         "or choose another objective")


def point_rank(point: OptimizePoint, spec: SizingSpec, objective: str,
               distance: float) -> tuple[int, float]:
    """Where a point stands: its tier, and its goodness within the tier.

    A lower tier always wins; within a tier, higher goodness wins.  The tiers
    keep the spec a hard constraint:

    0. meets the spec, its objective metric measured: goodness is the
       objective (the worst margin for ``most_robust``, else the metric on
       its error scale, negated when smaller is better);
    1. meets the spec, but its objective metric was not measured: its worst
       margin;
    2. misses, every constrained metric measured: its worst margin;
    3. a constrained metric was not measured: the smallest margin among the
       ones that were;
    4. sized, but stopped before its bench set: the worst margin of the
       sizer's own prediction;
    5. not sized: minus its distance from the start.

    :param point: the point.
    :param spec: the spec.
    :param objective: the objective's name in
        :data:`~circuitgenome.sizer.opamp.models.BEST_CRITERIA`.
    :param distance: its distance from the start in unit knob coordinates,
        divided by the square root of the number of knobs (0 to 1).
    :returns: ``(tier, goodness)``; goodness may be infinite.
    """
    if point.status in NOT_SIZED:
        return 5, -distance
    if point.status != "measured":
        return 4, min(normalized_margins(point.predicted, spec).values(), default=-math.inf)
    if point.worst_margin == -math.inf:
        return 3, min(point.margins.values(), default=-math.inf)
    if point.worst_margin < 0:
        return 2, point.worst_margin
    key, larger_is_better = BEST_CRITERIA[objective]
    if key is None:
        return 0, point.worst_margin
    value = point.measured.get(key)
    scaled = None if value is None else on_error_scale(OPAMP_METRIC[key], value)
    if scaled is None:
        return 1, point.worst_margin
    return 0, scaled if larger_is_better else -scaled


def objective_value(tier: int, goodness: float) -> float:
    """The number CMA-ES minimises for a point of rank ``(tier, goodness)``.

    ``goodness / (1 + |goodness|)`` keeps the order of any goodness, infinite
    ones included, within ``[-1, 1]``, so tier ``k`` fills ``[k, k + 0.5]``:
    no point of a tier can rank with the next one, whatever its goodness.

    :param tier: the point's tier (:func:`point_rank`).
    :param goodness: its goodness within the tier.
    :returns: the value; lower is better.
    """
    squashed = (math.copysign(1.0, goodness) if math.isinf(goodness)
                else goodness / (1.0 + abs(goodness)))
    return tier + (1.0 - squashed) / 4.0


def _better(rank: tuple[int, float], other: tuple[int, float]) -> bool:
    """Whether a point of rank ``rank`` beats one of rank ``other``.

    :param rank: ``(tier, goodness)``.
    :param other: ``(tier, goodness)``.
    :returns: ``True`` for a lower tier, or the same tier and a higher goodness.
    """
    return (rank[0], -rank[1]) < (other[0], -other[1])


def describe_point(point: OptimizePoint, spec: SizingSpec, objective: str) -> str:
    """One line on where a point stands against the spec and the objective.

    :param point: the point.
    :param spec: the spec.
    :param objective: the objective's name.
    :returns: e.g. ``"meets the spec, worst margin +3.1%"``,
        ``"misses the spec, worst margin -4.0% (power_w)"`` or
        ``"stopped before its bench: .op failed"``.
    """
    if point.status != "measured":
        return f"stopped before its bench: {point.status}"
    if point.worst_margin == -math.inf:
        missing = [m.key for m in OPAMP_METRICS
                   if getattr(spec, m.spec_field) is not None and m.key not in point.margins]
        return f"not measured: {', '.join(missing)}"
    if point.worst_margin < 0:
        missed = min(point.margins, key=point.margins.get)
        return f"misses the spec, worst margin {point.worst_margin:+.1%} ({missed})"
    line = "meets the spec"
    if point.worst_margin != math.inf:
        line += f", worst margin {point.worst_margin:+.1%}"
    key = BEST_CRITERIA[objective][0]
    if key is not None and point.measured.get(key) is not None:
        metric = OPAMP_METRIC[key]
        line += (f", {metric.label} "
                 f"{point.measured[key] * metric.display_scale:.4g} {metric.display_unit}")
    return line


def _evaluate(circuit: _Circuit, position: list[float]) -> tuple:
    """Size, screen, check and measure one knob setting, on one BLAS thread.

    One thread keeps parallel workers from crowding each other out, and makes
    every evaluation give the same numbers in a worker as in this process.

    :param circuit: the circuit.
    :param position: the knob setting in unit coordinates.
    :returns: ``(status, problem, sizing, measured)``, as
        :class:`OptimizePoint` names them; ``sizing`` is ``None`` when the
        sizer raised, ``measured`` empty when the bench set did not run.
    """
    from threadpoolctl import threadpool_limits

    values = [k.value_at(u) for k, u in zip(circuit.knobs, position)]
    with threadpool_limits(1):
        sizing, reason = size_knob_setting(
            circuit.parsed, circuit.sr_result, circuit.fbr_result, circuit.topology,
            circuit.tech, circuit.spec, circuit.knobs, values)
        if reason:
            return reason, "", sizing, {}
        try:
            measured, problem = measure_sizing(circuit.netlist_text, sizing, circuit.tech,
                                               circuit.spec, circuit.simulate,
                                               circuit.check_bias)
        except Exception as error:   # one odd point must not end a long run
            return "error", f"{type(error).__name__}: {error}", sizing, {}
    if problem:
        return ".op failed", problem, sizing, {}
    return "measured", "", sizing, measured


#: The circuit a worker process evaluates, set once by :func:`_start_worker`.
_worker_circuit: _Circuit | None = None


def _start_worker(circuit: _Circuit) -> None:
    """Pool initializer: keep the run's circuit in the worker.

    :param circuit: the circuit.
    """
    global _worker_circuit
    _worker_circuit = circuit


def _evaluate_in_worker(position: list[float]) -> tuple:
    """:func:`_evaluate` on the worker's circuit.

    :param position: the knob setting in unit coordinates.
    :returns: what :func:`_evaluate` returns.
    """
    return _evaluate(_worker_circuit, position)


@contextmanager
def _evaluator(circuit: _Circuit, workers: int,
               popsize: int) -> Iterator[Callable[[list[list[float]]], list[tuple]]]:
    """A function that evaluates a batch of knob settings, in order.

    With more than one worker it runs a process pool for the whole run.  Its
    processes are started fresh (``spawn``) rather than forked, so they
    inherit no threads or locks from this process.

    :param circuit: the circuit.
    :param workers: the processes; 1 evaluates in this process.
    :param popsize: the points per generation: no more processes are started.
    :returns: a context whose value maps a list of unit-coordinate points to
        their :func:`_evaluate` results, in the same order.
    """
    if workers <= 1:
        yield lambda positions: [_evaluate(circuit, p) for p in positions]
        return
    with ProcessPoolExecutor(max_workers=min(workers, popsize),
                             mp_context=multiprocessing.get_context("spawn"),
                             initializer=_start_worker, initargs=(circuit,)) as pool:
        yield lambda positions: list(pool.map(_evaluate_in_worker, positions))
