"""Orchestrator for the block-based gm/Id sizing pipeline.

``size_gmid`` runs the gm/Id path end-to-end, separate from the square-law CP-SAT
sizer, as five phases with explicit hand-offs:

1. **Analyze** (:mod:`~.gmid.structure`) — structural view: slots, blocks, cascodes,
   topology-mismatch warnings → :class:`~.structure.GmIdCircuitView`.
2. **Bias currents** (:mod:`~.gmid.plan`) — per-device IDS from KCL + ``spec.ibias``
   and the rail-referenced load resistors → :class:`~.plan.CurrentPlan`.
3. **Plan** (:mod:`~.gmid.plan`) — per-stage gm requirements and compensation caps
   from the spec, per-device design intent from the functional-block registry
   → :class:`~.plan.SizingPlan`.
4. **Size** — deterministic geometry from the LUT (:mod:`~.size.geometry`), the DC
   operating-point check and tail repair (:mod:`~.size.headroom`), an RNMC inner-loop
   re-plan on the sized circuit (:mod:`~.gmid.refine.rnmc`), the two-stage
   phase-margin re-plan (:mod:`~.gmid.refine.two_stage`), the stage-interface
   window check and repair (:mod:`~.size.stage_interface`), the non-load
   resistor network (:mod:`~.size.resistors`), the constructed-bias level
   tuning (:mod:`~.size.bias_levels`), and the swing checks the sizing cannot fix:
   a follower output stage's level shift
   (:func:`~circuitgenome.sizer.physics.extract.swing.check_follower_swing`) and
   a DDA CMFB's sense range
   (:func:`~circuitgenome.sizer.physics.extract.swing.check_cmfb_sense_swing`).
5. **Evaluate** (:mod:`~.gmid.evaluate`) — cascode-aware analytical metrics.

A CMRR target on a chain that reports the nodal CMRR re-runs phases 3-5 with
a raised gm1 floor while the evaluated CMRR is short
(:func:`~circuitgenome.sizer.physics.refine.cmrr.lift_nodal_cmrr`).

The model-independent topology math is reused from the
``circuitgenome.sizer.physics`` package rather than duplicated.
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
    adoption_warnings,
    check_cmfb_sense_swing,
    check_follower_swing,
    lift_nodal_cmrr,
    open_loop_gain_measurable,
    reports_nodal_rejection,
    size_compensation_caps,
)
from ..models import SizingResult, SizingSpec, TechParams, TransistorSizing
from .structure import GmIdCircuitView, analyze_circuit
from .size.headroom import check_dc_operating_point
from .size.bias_levels import tune_bias_levels
from .evaluate import evaluate_circuit
from .size.geometry import assign_geometry_gmid
from .intent import DEFAULT_INTENT, GmIdIntent
from .plan import CurrentPlan, _model_for, assign_currents, plan_devices
from .size.resistors import size_resistors
from .refine.rnmc import refine_rnmc_plan
from .size.stage_interface import check_stage_interface
from .refine.two_stage import refine_two_stage_plan

#: Re-plan/re-size rounds for an RNMC inner loop (see :mod:`~.gmid.refine.rnmc`).
_RNMC_PASSES = 2
#: Re-plan/re-size rounds for a two-stage GBW / phase margin (see
#: :mod:`~.gmid.refine.two_stage`).
_TWO_STAGE_PASSES = 2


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
    that CMRR by re-sizing (:func:`~circuitgenome.sizer.physics.refine.cmrr.lift_nodal_cmrr`,
    issue #296); any other chain takes it at plan time.
    """
    # Phase 1 — Analyze: structural view of the recognised circuit.
    view = analyze_circuit(fbr_result, topology)

    # Phase 2 — Bias currents: IDS from KCL, rail-referenced load resistors.
    currents = assign_currents(view, spec, tech, intent)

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
    """
    # Phase 3 — Plan: gm requirements + compensation caps + per-device intent.
    plan = plan_devices(view, currents, spec, tech, intent, cmrr_gm1=cmrr_gm1)

    # Phase 4 — Size: LUT geometry, DC bias check/repair, resistor network.
    def _size(plan):
        sizing, geom_warnings, geom_feasible = assign_geometry_gmid(
            plan.model, view.all_transistors, view.slot_transistors,
            currents.ids_map, plan.tintents, plan.gm_req_map, tech,
            vod_max_map=plan.vod_max_map, wide_refs=plan.wide_refs)
        sizing, dc_warnings, bias_feasible = check_dc_operating_point(
            plan.model, view.blocks, view.slot_transistors, view.all_transistors,
            currents.ids_map, sizing, spec, tech)
        sizing, si_warnings, si_feasible = check_stage_interface(
            plan.model, view.blocks, sizing, plan.gm_req_map, spec, tech)
        return (sizing, geom_warnings + dc_warnings + si_warnings,
                bias_feasible and si_feasible and geom_feasible)

    sizing, size_warnings, bias_feasible = _size(plan)
    # RNMC: re-plan the inner loop on the sized circuit's real gm/parasitics
    # and re-size against it (a second pass settles what the first moved).  A
    # gm2 raise that breaks a sound bias (the stage-interface window) is
    # undone: gm2 is held where the bias works and Cc2/gm3 do the damping.
    hold_gm2 = False
    for _ in range(_RNMC_PASSES + 1):
        refined, changed = refine_rnmc_plan(view, currents, plan, sizing, spec,
                                            hold_gm2=hold_gm2)
        if not changed:
            plan = refined
            break
        resized = _size(refined)
        if bias_feasible and not resized[2] and not hold_gm2:
            hold_gm2 = True
            continue
        plan, (sizing, size_warnings, bias_feasible) = refined, resized
    # Two-stage: raise gm1/gm2 to what the open-loop model's GBW and phase margin need
    # (a second pass settles what the first moved), unless a re-size breaks a
    # sound bias (the second stage's gate sets the first-stage output level).
    for _ in range(_TWO_STAGE_PASSES):
        refined, changed = refine_two_stage_plan(view, currents, plan, sizing, spec)
        if not changed:
            break
        resized = _size(refined)
        if bias_feasible and not resized[2]:
            break
        plan, (sizing, size_warnings, bias_feasible) = refined, resized
    extra_r, modifiers = size_resistors(
        view.blocks, view.slot_resistors, currents.ids_map, sizing,
        plan.model, spec, tech, intent, cc_pf=plan.cc_pf, cc2_pf=plan.cc2_pf,
        compensation=view.compensation)
    sizing, level_r = tune_bias_levels(
        view.blocks, currents.ids_map, sizing, plan.model, spec, tech)
    extra_r = {**extra_r, **level_r}
    fol_warnings, fol_feasible = check_follower_swing(
        view, sizing, plan.model, spec)
    cm_warnings, cm_feasible = check_cmfb_sense_swing(view, sizing, spec)
    bias_feasible = bias_feasible and fol_feasible and cm_feasible

    # Phase 5 — Evaluate: analytical (ngspice-free) metrics from the sizing.
    metrics, margins, eval_notes = evaluate_circuit(
        view, currents, plan, sizing, modifiers, spec, tech,
        resistor_ohms=extra_r)

    return SizingResult(
        transistors=_with_fingers(sizing, tech.width.max),
        resistors={**currents.load_resistors, **extra_r},
        capacitors=size_compensation_caps(
            view.slot_capacitors, plan.cc_pf, plan.cc2_pf),
        metrics=metrics,
        margins=margins,
        solver_status="GMID",
        bias_feasible=bias_feasible,
        open_loop_gain_measurable=open_loop_gain_measurable(
            metrics.get("gain_db"), gbw_hz=metrics.get("gbw_hz")),
        # The swing verdicts lead: each is decisive on its own, and the
        # designer reports a bias rejection by the first warning.
        warnings=(fol_warnings + cm_warnings + view.warnings + plan.warnings
                  + size_warnings + eval_notes
                  + adoption_warnings(view.adopted)),
    )


def _with_fingers(sizing: dict[str, TransistorSizing],
                  w_max: float) -> dict[str, TransistorSizing]:
    """Split every device wider than the PDK's widest single device into the
    fewest parallel fingers that each fit; its total ``w_um`` is unchanged."""
    return {ref: (replace(s, fingers=math.ceil(s.w_um / w_max - 1e-9))
                  if s.w_um > w_max else s)
            for ref, s in sizing.items()}
