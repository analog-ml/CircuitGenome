"""Orchestrator for the block-based gm/Id sizing pipeline.

``size_gmid`` runs the gm/Id path end-to-end, separate from the square-law CP-SAT
sizer, as five phases with explicit hand-offs:

1. **Analyze** (:mod:`~.gmid.structure`) — structural view: slots, cascodes,
   topology-mismatch warnings → :class:`~.structure.GmIdCircuitView`.
2. **Bias currents** (:mod:`~circuitgenome.sizer.opamp.physics.plan.currents`) —
   per-device IDS from KCL + ``spec.ibias`` and the rail-referenced load
   resistors, biased at the table's turn-on ``Vgs`` (:func:`~.plan._load_seed_v`)
   → :class:`~circuitgenome.sizer.opamp.physics.plan.currents.CurrentPlan`.
3. **Plan** (:mod:`~.gmid.plan`) — per-stage gm requirements and compensation caps
   from the spec, per-device design intent from the functional-block registry
   → :class:`~.plan.SizingPlan`.
4. **Size** — deterministic geometry from the LUT (:mod:`~.size.geometry`), the DC
   operating-point check and tail repair (:mod:`~.size.headroom`), the
   stage-interface window check and repair (:mod:`~.size.stage_interface`),
   the compensation scheme's re-plan on the sized circuit
   (:data:`~.gmid.refine.REFINERS`: an RNMC inner loop, or a two-stage GBW
   and phase margin), the non-load
   resistor network (:mod:`~.size.resistors`), the constructed-bias level
   tuning and its check that the pref mirror keeps room above Vdsat
   (:mod:`~.size.bias_levels`), and the swing checks the sizing cannot fix:
   a follower output stage's level shift
   (:func:`~circuitgenome.sizer.opamp.physics.extract.swing.check_follower_swing`) and
   a DDA CMFB's sense range
   (:func:`~circuitgenome.sizer.opamp.physics.extract.swing.check_cmfb_sense_swing`).
5. **Evaluate** (:mod:`~.gmid.evaluate`) — cascode-aware analytical metrics,
   and the verdict on a loop the open-loop model finds unstable
   (:func:`check_loop_stability`).

A CMRR target on a chain that reports the nodal CMRR re-runs phases 3-5 with
a raised gm1 floor while the evaluated CMRR is short
(:func:`~circuitgenome.sizer.opamp.physics.refine.cmrr.lift_nodal_cmrr`).

The model-independent topology math is reused from the
``circuitgenome.sizer.opamp.physics`` package rather than duplicated.
"""
from __future__ import annotations

import math
from dataclasses import replace

from circuitgenome.recognizer.models import (
    FunctionalBlockRecognitionResult,
    ParsedNetlist,
    SubcircuitRecognitionResult,
)
from circuitgenome.synthesizer.models import TopologyTemplate

from ..physics import (
    CurrentPlan,
    adoption_warnings,
    assign_currents,
    check_cmfb_sense_swing,
    check_follower_swing,
    lift_nodal_cmrr,
    open_loop_gain_measurable,
    reports_nodal_rejection,
    size_compensation_caps,
)
from ...models import SizingResult, TechParams, TransistorSizing
from ..models import SizingSpec
from .structure import GmIdCircuitView, analyze_circuit
from .size.headroom import check_dc_operating_point
from .size.bias_levels import tune_bias_levels
from .evaluate import evaluate_circuit
from .size.geometry import assign_geometry_gmid
from .intent import DEFAULT_INTENT, GmIdIntent
from .plan import _load_seed_v, _model_for, plan_devices
from .size.resistors import size_resistors
from .refine import REFINERS
from .size.stage_interface import check_stage_interface


def check_loop_stability(metrics: dict) -> tuple[list[str], bool]:
    """``(warnings, feasible)`` for a loop the open-loop model finds unstable.

    The open-loop model reports a phase margin of exactly ``0.0`` when one of
    its poles is in the right half plane
    (:attr:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse.phase_margin_deg`):
    the amplifier is predicted to oscillate, whatever its gain and
    bandwidth.  The open-loop AC bench cannot see that.  It linearises the
    circuit at its operating point, and a loop inside the amplifier that
    oscillates leaves the swept gain looking healthy.  So the sizing is
    turned away here (issue #544: a cascode inside a fast Miller loop, behind
    an output follower, is the case that brought it up).

    :param metrics: the predicted metrics.
    :returns: one warning and ``False`` for a predicted oscillation; no
        warning and ``True`` otherwise.
    """
    if metrics.get("phase_margin_deg") != 0.0:
        return [], True
    return ["the open-loop model has a right-half-plane pole: a loop inside "
            "the amplifier is predicted to oscillate at this sizing, which "
            "the open-loop AC bench cannot see."], False


def failed_checks_first(checks: list[tuple[list[str], bool]]) -> list[str]:
    """The warnings of several checks, those of the checks that failed first.

    A bias rejection is reported by the sizing's first warning (the designer's
    ``bias_infeasible`` detail), so that warning has to come from a check that
    turned the sizing away.  An advisory, such as the gm-ceiling one, sets no
    verdict and must not stand in front of it.  The order is otherwise kept.

    :param checks: ``(warnings, passed)`` per check, in reporting order;
        advisories go in as a check that passed.
    :returns: every warning: the failed checks', then the others'.
    """
    return ([w for warnings, passed in checks if not passed for w in warnings]
            + [w for warnings, passed in checks if passed for w in warnings])


def size_gmid(
    parsed: ParsedNetlist,
    sr_result: SubcircuitRecognitionResult,
    fbr_result: FunctionalBlockRecognitionResult,
    topology: TopologyTemplate,
    tech: TechParams,
    spec: SizingSpec,
    intent: GmIdIntent = DEFAULT_INTENT,
) -> SizingResult:
    """Size a circuit via the gm/Id pipeline.  Requires ``tech.gmid_lut``.

    A CMRR target on a chain that reports the nodal CMRR is sized against
    that CMRR by re-sizing (:func:`~circuitgenome.sizer.opamp.physics.refine.cmrr.lift_nodal_cmrr`,
    issue #296); any other chain takes it at plan time.

    :param parsed: the parsed netlist.
    :param sr_result: its subcircuit recognition.
    :param fbr_result: its functional-block recognition, with the slots.
    :param topology: the template the circuit was built from.
    :param tech: the technology, with its gm/Id table.
    :param spec: the performance targets and bias.
    :param intent: the gm/Id and length each kind of block is designed at.
    :returns: the sized circuit, with ``solver_status="GMID"``.
    """
    # Phase 1 — Analyze: structural view of the recognised circuit.
    view = analyze_circuit(fbr_result, topology)

    # Phase 2 — Bias currents: IDS from KCL, rail-referenced load resistors
    # biased at the table's turn-on Vgs.
    currents = assign_currents(view, spec, tech, seed_v=_load_seed_v(tech, intent))

    if not (spec.cmrr_min_db and reports_nodal_rejection(view.slot_transistors)):
        return _size_planned(view, currents, spec, tech, intent)
    return lift_nodal_cmrr(
        lambda gm1: _size_planned(view, currents, spec, tech, intent, cmrr_gm1=gm1),
        view.all_transistors, _model_for(tech, intent), spec)


def _size_planned(
    view: GmIdCircuitView,
    currents: CurrentPlan,
    spec: SizingSpec,
    tech: TechParams,
    intent: GmIdIntent,
    cmrr_gm1: float | None = None,
) -> SizingResult:
    """Phases 3-5 on the analysed circuit and its bias currents.

    ``cmrr_gm1`` replaces the CMRR target's tail-only gm1 floor
    (:func:`~.plan.plan_devices`).

    :param view: the circuit, by slot, with its cascode refs.
    :param currents: its bias currents and load resistors.
    :param spec: the performance targets and bias.
    :param tech: the technology, with its gm/Id table.
    :param intent: the gm/Id and length each kind of block is designed at.
    :param cmrr_gm1: the CMRR target's gm1 floor in A/V, or ``None``.
    :returns: the sized circuit, with ``solver_status="GMID"``.
    """
    # Phase 3 — Plan: gm requirements + compensation caps + per-device intent.
    plan = plan_devices(view, currents, spec, tech, intent, cmrr_gm1=cmrr_gm1)

    # Phase 4 — Size: LUT geometry, DC bias check/repair, resistor network.
    def _size(plan):
        """Size the circuit against a plan: the table geometry, then the DC
        operating-point and stage-interface checks with their repairs.

        :param plan: the plan to size against.
        :returns: ``(sizing, warnings, feasible)``: ref -> the device's
            sizing, the checks' warnings with those of a failed check first,
            and whether every check passed.
        """
        sizing, geom_warnings, geom_feasible = assign_geometry_gmid(
            plan.model, view.all_transistors, view.slot_transistors,
            currents.ids_map, plan.tintents, plan.gm_req_map, tech,
            vod_max_map=plan.vod_max_map, wide_refs=plan.wide_refs)
        sizing, dc_warnings, dc_feasible = check_dc_operating_point(
            plan.model, view.slot_transistors, view.slot_resistors,
            view.all_transistors, sizing, spec, tech)
        sizing, si_warnings, si_feasible = check_stage_interface(
            plan.model, view.slot_transistors, view.slot_resistors, sizing,
            plan.gm_req_map, spec, tech)
        checks = [(geom_warnings, geom_feasible), (dc_warnings, dc_feasible),
                  (si_warnings, si_feasible)]
        return (sizing, failed_checks_first(checks),
                all(passed for _warnings, passed in checks))

    sized = _size(plan)
    # The compensation scheme's re-plan on the sized circuit's real gm and
    # parasitics, re-sized against (an RNMC inner loop, a two-stage GBW and
    # phase margin; nested Miller has none).
    refine = REFINERS.get(view.compensation)
    if refine is not None:
        plan, sized = refine(view, currents, plan, sized, spec, _size)
    sizing, size_warnings, size_feasible = sized
    extra_r, modifiers = size_resistors(
        view.slot_transistors, view.slot_resistors, currents.ids_map, sizing,
        plan.model, spec, tech, intent, cc_pf=plan.cc_pf, cc2_pf=plan.cc2_pf,
        compensation=view.compensation)
    sizing, level_r, pref_warnings, pref_feasible = tune_bias_levels(
        view.slot_transistors, view.slot_resistors, currents.ids_map, sizing,
        plan.model, spec, tech)
    extra_r = {**extra_r, **level_r}
    fol_warnings, fol_feasible = check_follower_swing(
        view, sizing, plan.model, spec)
    cm_warnings, cm_feasible = check_cmfb_sense_swing(view, sizing, spec)

    # Phase 5 — Evaluate: analytical (ngspice-free) metrics from the sizing.
    metrics, margins, eval_notes = evaluate_circuit(
        view, currents, plan, sizing, modifiers, spec, tech,
        resistor_ohms=extra_r)
    loop_warnings, loop_feasible = check_loop_stability(metrics)

    # Every check with its verdict; the advisories between them set none.
    checks = [(fol_warnings, fol_feasible), (cm_warnings, cm_feasible),
              (pref_warnings, pref_feasible), (loop_warnings, loop_feasible),
              (view.warnings + plan.all_warnings, True),
              (size_warnings, size_feasible),
              (eval_notes + adoption_warnings(view.adopted), True)]
    return SizingResult(
        transistors=_with_fingers(sizing, tech.width.max),
        resistors={**currents.load_resistors, **extra_r},
        capacitors=size_compensation_caps(
            view.slot_capacitors, plan.cc_pf, plan.cc2_pf),
        metrics=metrics,
        margins=margins,
        solver_status="GMID",
        bias_feasible=all(passed for _warnings, passed in checks),
        open_loop_gain_measurable=open_loop_gain_measurable(
            metrics.get("gain_db"), gbw_hz=metrics.get("gbw_hz")),
        warnings=failed_checks_first(checks),
    )


def _with_fingers(sizing: dict[str, TransistorSizing],
                  w_max: float) -> dict[str, TransistorSizing]:
    """Split every device wider than the PDK's widest single device into the
    fewest parallel fingers that each fit; its total ``w_um`` is unchanged.

    :param sizing: ref -> the device's sizing.
    :param w_max: the PDK's widest single device, in µm.
    :returns: a new map, with ``fingers`` set on every device wider than
        ``w_max``.
    """
    return {ref: (replace(s, fingers=math.ceil(s.w_um / w_max - 1e-9))
                  if s.w_um > w_max else s)
            for ref, s in sizing.items()}
