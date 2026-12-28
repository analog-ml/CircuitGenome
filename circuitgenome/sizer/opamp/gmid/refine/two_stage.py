"""Post-geometry two-stage GBW / phase-margin refinement for the gm/Id pipeline.

:func:`~circuitgenome.sizer.opamp.physics.plan.requirements.compute_requirements` sizes a
two-stage Miller amplifier's gm1 and gm2 from closed forms that leave out the
output pole's pull on the 0 dB crossing, the bare Miller cap's
right-half-plane zero and the first-stage node's capacitance.  The metrics
read the open-loop model instead
(:class:`~circuitgenome.sizer.opamp.physics.loop.open_loop_response.OpenLoopResponse`),
where such a design can fall short of the specs it was sized for (issue #274).

:func:`refine_two_stage_plan` finds the gm1 and gm2 the open-loop model needs on the
sized circuit (:func:`~.two_stage.two_stage_replan`) and returns a plan
with them for the caller to re-size against.  :func:`refine_two_stage` runs
those re-plans and re-sizes for the pipeline.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from ...models import SizingSpec
from ....models import TransistorSizing
from ...physics import (
    CurrentPlan,
    build_stage_chain,
    raise_two_stage_gm,
    two_stage_replan,
)
from ....devices.device_model import node_cap_at, widest_gm
from ...physics.structure.conventions import SECOND_STAGE_SLOTS, sized_signal_device
from ..plan import SizingPlan
from ..structure import GmIdCircuitView

#: Re-plan/re-size rounds for a two-stage GBW and phase margin: a second round
#: settles what the first moved.
_PASSES = 2


def refine_two_stage_plan(
    view: GmIdCircuitView,
    currents: CurrentPlan,
    plan: SizingPlan,
    sizing: dict[str, TransistorSizing],
    spec: SizingSpec,
) -> tuple[SizingPlan, bool]:
    """Return ``(plan, changed)`` with the input-pair and second-stage gm the
    open-loop model's GBW and phase margin need.

    ``changed`` is ``True`` when either requirement rose -- the caller must
    re-size.  gm1 is searched up to the widest single PDK device; gm2 up to
    the table's weak-inversion ceiling, and a raised second stage joins the
    plan's ``wide_refs``, so the geometry builds it past the widest single
    device (a PTM45 second stage sits at 100 µm already).  A chain that is not
    two-stage, or already meets both specs, comes back unchanged.

    :param view: the circuit.
    :param currents: its bias currents; ``gd_load_r`` is read for the stage
        chain.
    :param plan: the plan ``sizing`` was sized against, with the Miller cap
        in pF.
    :param sizing: ref -> the device's sizing.
    :param spec: the performance spec, read for the GBW and phase-margin
        targets and the load capacitance.
    :returns: ``(plan, changed)``: the plan with the raised gm requirements
        in A/V, and whether the caller must re-size.
    """
    if not plan.cc_pf:
        return plan, False
    ss = sized_signal_device(view.all_transistors, sizing, SECOND_STAGE_SLOTS)
    if ss is None:
        return plan, False
    chain = build_stage_chain(view, sizing, plan.model, spec, cc_pf=plan.cc_pf,
                              gd_load_r=currents.gd_load_r)
    if len(chain.stages) != 2:
        return plan, False

    model, (dev, s) = plan.model, ss
    # The first-stage node with the second stage re-sized: its gate read as
    # the chain reads it, and its width not capped (a raised second stage
    # joins wide_refs).
    c1_at = node_cap_at(
        model, dev.type, s, chain.stages[0].node_cap_f,
        lambda w_um: model.gate_caps(dev.type, w_um, s.l_um, s.ids_a)[0], capped=False)

    ip = sized_signal_device(view.all_transistors, sizing, {"input_pair"})
    gm1_max = 0.0 if ip is None else widest_gm(model, ip[0].type, ip[1])
    gm1, gm2 = two_stage_replan(chain, spec, c1_at, gm1_max,
                                model.gm_ceiling(dev.type, s.ids_a, s.l_um))
    if gm1 is None and gm2 is None:
        return plan, False
    gm_req, raised_refs = raise_two_stage_gm(plan.gm_req_map, view.all_transistors,
                                             gm1, gm2)
    return replace(plan, gm_req_map=gm_req,
                   wide_refs=plan.wide_refs | raised_refs), True


def refine_two_stage(
    view: GmIdCircuitView,
    currents: CurrentPlan,
    plan: SizingPlan,
    sized: tuple[dict[str, TransistorSizing], list[str], bool],
    spec: SizingSpec,
    size: Callable[[SizingPlan], tuple[dict[str, TransistorSizing], list[str], bool]],
) -> tuple[SizingPlan, tuple[dict[str, TransistorSizing], list[str], bool]]:
    """Raise a two-stage amplifier's gm1 and gm2 to what the open-loop model's
    GBW and phase margin need, and re-size against them.

    Each round re-plans with :func:`refine_two_stage_plan` and re-sizes, for
    at most :data:`_PASSES` rounds.  It stops when nothing changes, or when a
    re-size breaks a sound bias (the second stage's gate sets the first-stage
    output level); that re-size is dropped.

    :param view: the circuit.
    :param currents: its bias currents.
    :param plan: the plan ``sized`` was sized against.
    :param sized: ``(sizing, warnings, feasible)`` of ``plan``, as ``size``
        returns it.
    :param spec: the performance spec.
    :param size: sizes a plan, returning ``(sizing, warnings, feasible)``.
    :returns: ``(plan, sized)``: the last plan kept, and its sizing.
    """
    for _ in range(_PASSES):
        refined, changed = refine_two_stage_plan(view, currents, plan, sized[0],
                                                 spec)
        if not changed:
            break
        resized = size(refined)
        if sized[2] and not resized[2]:
            break
        plan, sized = refined, resized
    return plan, sized
