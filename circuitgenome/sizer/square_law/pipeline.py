"""Square-law sizing pipeline: discrete W/L via OR-Tools CP-SAT.

Used for the card-less ``generic`` technology.  Reuses the shared planning
(:mod:`circuitgenome.sizer.physics.plan`) and metric evaluation
(:mod:`circuitgenome.sizer.physics.evaluate.metrics`); the discrete geometry
search is built in :mod:`.constraints`.
"""
from __future__ import annotations

from ortools.sat.python import cp_model

from circuitgenome.recognizer.models import (
    FunctionalBlockRecognitionResult,
    ParsedNetlist,
    SubcircuitRecognitionResult,
)
from circuitgenome.synthesizer.models import TopologyTemplate

from ..physics import (
    CircuitView,
    adoption_warnings,
    analyze_circuit,
    assign_ids,
    build_stage_chain,
    compute_requirements,
    evaluate_metrics,
    lift_nodal_cmrr,
    open_loop_gain_measurable,
    output_swing_headroom,
    raise_two_stage_gm,
    rejection_db,
    reports_nodal_rejection,
    size_compensation_caps,
    size_load_resistors,
    two_stage_replan,
    vdd_supply_currents,
)
from ..physics.devices.device_model import widest_gm
from ..physics.devices.square_law_model import SquareLawModel
from ..models import SizingResult, SizingSpec, TechParams, TransistorSizing
from ..physics.structure.conventions import (
    SECOND_STAGE_SLOTS,
    gain_stage_count,
    is_signal_device,
)
from .constraints import build_model


#: Re-plan/re-solve rounds for a two-stage amplifier's open-loop-model GBW and PM.
_TWO_STAGE_PASSES = 2


def size_square_law(
    parsed: ParsedNetlist,
    sr_result: SubcircuitRecognitionResult,
    fbr_result: FunctionalBlockRecognitionResult,
    topology: TopologyTemplate,
    tech: TechParams,
    spec: SizingSpec,
    *,
    time_limit_s: float = 30.0,
) -> SizingResult:
    """Size a circuit with the square-law model + CP-SAT geometry search.

    A CMRR target on a chain that reports the nodal CMRR is sized against
    that CMRR by re-solving (:func:`~circuitgenome.sizer.physics.refine.cmrr.lift_nodal_cmrr`,
    issue #296); any other chain takes it in the gm requirements.
    """
    view = analyze_circuit(fbr_result, topology)
    slot_transistors = view.slot_transistors
    all_transistors = view.all_transistors
    ids_map = assign_ids(slot_transistors, all_transistors, spec)
    # Size resistor loads (deterministic) and model them in the first-stage Rout.
    single_stage = gain_stage_count(slot_transistors) == 1
    resistors = size_load_resistors(view.slot_resistors, spec, tech,
                                    single_stage=single_stage)
    gd_load_r = (1.0 / min(resistors.values())) if resistors else 0.0

    # Square-law model; discrete W/L via CP-SAT.
    dev_model = SquareLawModel(tech)
    args = (view, ids_map, resistors, gd_load_r, dev_model, tech, spec, time_limit_s)
    if not (spec.cmrr_min_db and reports_nodal_rejection(slot_transistors)):
        return _size_planned(*args)
    return lift_nodal_cmrr(lambda gm1: _size_planned(*args, cmrr_gm1=gm1),
                           all_transistors, dev_model, spec)


def _size_planned(
    view: CircuitView,
    ids_map: dict[str, float],
    resistors: dict[str, float],
    gd_load_r: float,
    dev_model: SquareLawModel,
    tech: TechParams,
    spec: SizingSpec,
    time_limit_s: float,
    cmrr_gm1: float | None = None,
) -> SizingResult:
    """gm requirements, the CP-SAT geometry and its two-stage re-solve, and
    the metrics; ``cmrr_gm1`` replaces the CMRR target's tail-only gm1 floor
    (:func:`~circuitgenome.sizer.physics.plan.requirements.compute_requirements`)."""
    slot_transistors = view.slot_transistors
    all_transistors = view.all_transistors
    gm_req_map, vod_max_map, cc_pf, cc2_pf, gm_ceiling_warnings = compute_requirements(
        slot_transistors, all_transistors, tech, spec, dev_model, gd_load_r,
        compensation_scheme=view.compensation_scheme, cmrr_gm1=cmrr_gm1,
    )
    all_warnings = (view.warnings + gm_ceiling_warnings
                    + adoption_warnings(view.adopted))
    capacitors = size_compensation_caps(view.slot_capacitors, cc_pf, cc2_pf)

    def _solve(gm_req_map):
        """CP-SAT geometry for ``gm_req_map``: ``(status_name, sizing)``, the
        sizing ``None`` when no assignment was found."""
        cp_mdl, W_vars, L_vars = build_model(
            all_transistors, slot_transistors, ids_map, gm_req_map, vod_max_map, tech
        )
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = time_limit_s
        status = solver.solve(cp_mdl)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return solver.status_name(status), None
        # Extract solution: convert integer step-units back to µm.
        sizing = {}
        for ref, (device, _slot) in all_transistors.items():
            w_um = solver.value(W_vars[ref]) * tech.width.step
            l_um = solver.value(L_vars[ref]) * tech.length.step
            ids_a = ids_map[ref]
            sizing[ref] = TransistorSizing(
                ref=ref, w_um=w_um, l_um=l_um, ids_a=ids_a,
                vgs_v=dev_model.vgs(device.type, w_um, l_um, ids_a),
                vds_sat_v=dev_model.vds_sat(device.type, w_um, l_um, ids_a),
            )
        return solver.status_name(status), sizing

    status_name, transistor_sizing = _solve(gm_req_map)
    if transistor_sizing is None:
        return SizingResult(
            transistors={},
            resistors=resistors,
            capacitors=capacitors,
            metrics={},
            margins={},
            solver_status=status_name,
            warnings=all_warnings,
        )

    def _chain(sizing):
        return build_stage_chain(view, sizing, dev_model, spec,
                                 cc_pf=cc_pf, cc2_pf=cc2_pf, gd_load_r=gd_load_r)

    # Two-stage: re-solve at the gm1/gm2 the open-loop model's GBW and phase margin
    # need (issue #274).  Square law: W, and with it the second stage's own
    # gate on the first-stage node, grows as gm2².  The integer W grid can
    # overshoot a raised gm1 by ~10 %, so a second pass re-plans gm2 against
    # the gm1 the first one delivered.
    chain = _chain(transistor_sizing)

    def signal(sizing, slot_ok):
        return next(((d, sizing[ref]) for ref, (d, slot) in all_transistors.items()
                     if slot_ok(slot) and is_signal_device(d)), None)

    req = dict(gm_req_map)
    for _ in range(_TWO_STAGE_PASSES):
        ss = signal(transistor_sizing, lambda sl: sl in SECOND_STAGE_SLOTS)
        ip = signal(transistor_sizing, lambda sl: sl == "input_pair")
        if ss is None or ip is None or len(chain.stages) != 2:
            break
        gm_now = chain.stages[1].gm
        c_own = dev_model.cgs(ss[0].type, ss[1].w_um, ss[1].l_um)
        c1_now = chain.stages[0].node_cap_f
        gm1, gm2 = two_stage_replan(
            chain, spec, lambda gm: c1_now + c_own * ((gm / gm_now) ** 2 - 1.0),
            widest_gm(dev_model, ip[0].type, ip[1]),
            widest_gm(dev_model, ss[0].type, ss[1]))
        if gm1 is None and gm2 is None:
            break
        req, _ = raise_two_stage_gm(req, all_transistors, gm1, gm2)
        status2, sizing2 = _solve(req)
        if sizing2 is None:
            break
        status_name, transistor_sizing = status2, sizing2
        chain = _chain(sizing2)

    metrics, margins = evaluate_metrics(
        chain, spec,
        supply_currents=vdd_supply_currents(view, transistor_sizing),
        swing_headroom=output_swing_headroom(view, transistor_sizing,
                                             dev_model, spec),
        rejection=rejection_db(view, transistor_sizing, dev_model, spec, chain,
                               gd_load_r=gd_load_r))
    return SizingResult(
        transistors=transistor_sizing,
        resistors=resistors,
        capacitors=capacitors,
        metrics=metrics,
        margins=margins,
        solver_status=status_name,
        open_loop_gain_measurable=open_loop_gain_measurable(
            metrics.get("gain_db"), gbw_hz=metrics.get("gbw_hz")),
        warnings=all_warnings,
    )
