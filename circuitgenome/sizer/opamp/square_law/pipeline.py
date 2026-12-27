"""Square-law sizing pipeline: discrete W/L via OR-Tools CP-SAT.

Used for the card-less ``generic`` technology.  Reuses the shared planning
(:mod:`circuitgenome.sizer.opamp.physics.plan`) and metric evaluation
(:mod:`circuitgenome.sizer.opamp.physics.evaluate.metrics`); the discrete geometry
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
    CurrentPlan,
    adoption_warnings,
    analyze_circuit,
    assign_currents,
    build_stage_chain,
    compute_requirements,
    evaluate_sizing,
    lift_nodal_cmrr,
    open_loop_gain_measurable,
    raise_two_stage_gm,
    reports_nodal_rejection,
    size_compensation_caps,
    two_stage_replan,
)
from ...devices.device_model import SizedDevice, sized_transistor, widest_gm
from ...devices.square_law_model import SquareLawModel
from ...models import SizingResult, TechParams
from ..models import SizingSpec
from ..physics.structure.conventions import (
    SECOND_STAGE_SLOTS,
    sized_signal_device,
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
    that CMRR by re-solving (:func:`~circuitgenome.sizer.opamp.physics.refine.cmrr.lift_nodal_cmrr`,
    issue #296); any other chain takes it in the gm requirements.

    :param parsed: the parsed netlist.
    :param sr_result: its subcircuit recognition.
    :param fbr_result: its functional-block recognition, with the slots.
    :param topology: the template the circuit was built from.
    :param tech: the technology.
    :param spec: the performance targets and bias.
    :param time_limit_s: the CP-SAT solver's time limit per solve, in s.
    :returns: the sized circuit, with the solver's status.
    """
    view = analyze_circuit(fbr_result, topology)
    # Currents, and the resistor loads (deterministic) the first-stage Rout sees.
    currents = assign_currents(view, spec, tech)

    # Square-law model; discrete W/L via CP-SAT.
    dev_model = SquareLawModel(tech)
    args = (view, currents, dev_model, tech, spec, time_limit_s)
    if not (spec.cmrr_min_db and reports_nodal_rejection(view.slot_transistors)):
        return _size_planned(*args)
    return lift_nodal_cmrr(lambda gm1: _size_planned(*args, cmrr_gm1=gm1),
                           view.all_transistors, dev_model, spec)


def _size_planned(
    view: CircuitView,
    currents: CurrentPlan,
    dev_model: SquareLawModel,
    tech: TechParams,
    spec: SizingSpec,
    time_limit_s: float,
    cmrr_gm1: float | None = None,
) -> SizingResult:
    """gm requirements, the CP-SAT geometry and its two-stage re-solve, and
    the metrics; ``cmrr_gm1`` replaces the CMRR target's tail-only gm1 floor
    (:func:`~circuitgenome.sizer.opamp.physics.plan.requirements.compute_requirements`).

    :param view: the circuit, by slot.
    :param currents: its bias currents and load resistors.
    :param dev_model: the square-law device model.
    :param tech: the technology, for its geometry grid.
    :param spec: the performance targets and bias.
    :param time_limit_s: the CP-SAT solver's time limit per solve, in s.
    :param cmrr_gm1: the CMRR target's gm1 floor in A/V, or ``None``.
    :returns: the sized circuit; no transistors or metrics when CP-SAT finds
        no assignment.
    """
    slot_transistors = view.slot_transistors
    all_transistors = view.all_transistors
    requirements = compute_requirements(
        slot_transistors, all_transistors, tech, spec, dev_model, currents.gd_load_r,
        compensation=view.compensation, cmrr_gm1=cmrr_gm1,
    )
    all_warnings = (view.warnings + requirements.warnings
                    + adoption_warnings(view.adopted))
    capacitors = size_compensation_caps(view.slot_capacitors, requirements.cc_pf,
                                        requirements.cc2_pf)

    def _solve(gm_req_map):
        """CP-SAT geometry for ``gm_req_map``: ``(status_name, sizing)``, the
        sizing ``None`` when no assignment was found.

        :param gm_req_map: ref -> required gm in A/V, 0 for a device with
            none.
        :returns: ``(status_name, sizing)``: the solver's status, and ref ->
            the device's sizing or ``None``.
        """
        cp_mdl, W_vars, L_vars = build_model(
            all_transistors, slot_transistors, currents.ids_map, gm_req_map,
            requirements.vod_max_map, tech
        )
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = time_limit_s
        status = solver.solve(cp_mdl)
        if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
            return solver.status_name(status), None
        # Extract solution: convert integer step-units back to µm.
        sizing = {}
        for ref, (device, _slot) in all_transistors.items():
            sizing[ref] = sized_transistor(
                dev_model, ref, device.type,
                solver.value(W_vars[ref]) * tech.width.step,
                solver.value(L_vars[ref]) * tech.length.step, currents.ids_map[ref])
        return solver.status_name(status), sizing

    status_name, transistor_sizing = _solve(requirements.gm_req_map)
    if transistor_sizing is None:
        return SizingResult(
            transistors={},
            resistors=currents.load_resistors,
            capacitors=capacitors,
            metrics={},
            margins={},
            solver_status=status_name,
            warnings=all_warnings,
        )

    def _chain(sizing):
        """The stage chain of the circuit at a sizing, with the planned
        compensation caps.

        :param sizing: ref -> the device's sizing.
        :returns: the stage chain.
        """
        return build_stage_chain(view, sizing, dev_model, spec,
                                 cc_pf=requirements.cc_pf, cc2_pf=requirements.cc2_pf,
                                 gd_load_r=currents.gd_load_r)

    # Two-stage: re-solve at the gm1/gm2 the open-loop model's GBW and phase margin
    # need (issue #274).  Square law: W, and with it the second stage's own
    # gate on the first-stage node, grows as gm2².  The integer W grid can
    # overshoot a raised gm1 by ~10 %, so a second pass re-plans gm2 against
    # the gm1 the first one delivered.
    chain = _chain(transistor_sizing)

    req = dict(requirements.gm_req_map)
    for _ in range(_TWO_STAGE_PASSES):
        ss = sized_signal_device(all_transistors, transistor_sizing, SECOND_STAGE_SLOTS)
        ip = sized_signal_device(all_transistors, transistor_sizing, {"input_pair"})
        if ss is None or ip is None or len(chain.stages) != 2:
            break
        gm_now = chain.stages[1].gm
        c_own = SizedDevice(dev_model, *ss).cgs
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

    metrics, margins = evaluate_sizing(view, transistor_sizing, dev_model, spec, chain,
                                       gd_load_r=currents.gd_load_r)
    return SizingResult(
        transistors=transistor_sizing,
        resistors=currents.load_resistors,
        capacitors=capacitors,
        metrics=metrics,
        margins=margins,
        solver_status=status_name,
        open_loop_gain_measurable=open_loop_gain_measurable(
            metrics.get("gain_db"), gbw_hz=metrics.get("gbw_hz")),
        warnings=all_warnings,
    )
