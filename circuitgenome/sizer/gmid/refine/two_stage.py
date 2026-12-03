"""Post-geometry two-stage GBW / phase-margin refinement for the gm/Id pipeline.

:func:`~circuitgenome.sizer.physics.plan.requirements.compute_requirements` sizes a
two-stage Miller amplifier's gm1 and gm2 from closed forms that leave out the
output pole's pull on the 0 dB crossing, the bare Miller cap's
right-half-plane zero and the first-stage node's capacitance.  The metrics
read the open-loop model instead
(:class:`~circuitgenome.sizer.physics.loop.open_loop_response.OpenLoopResponse`),
where such a design can fall short of the specs it was sized for (issue #274).

:func:`refine_two_stage_plan` finds the gm1 and gm2 the open-loop model needs on the
sized circuit (:func:`~.two_stage.two_stage_replan`) and returns a plan
with them for the caller to re-size against.  :func:`refine_two_stage` runs
those re-plans and re-sizes for the pipeline.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from ...models import SizingSpec, TransistorSizing
from ...physics import build_stage_chain, raise_two_stage_gm, two_stage_replan
from ...physics.devices.device_model import SIGNAL, widest_gm
from ...physics.structure.conventions import SECOND_STAGE_SLOTS, is_signal_device
from ..plan import CurrentPlan, SizingPlan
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
    """
    if not plan.cc_pf:
        return plan, False
    ss = next(((dev, sizing[ref]) for ref, (dev, slot) in view.all_transistors.items()
               if slot in SECOND_STAGE_SLOTS and is_signal_device(dev)
               and ref in sizing), None)
    if ss is None:
        return plan, False
    chain = build_stage_chain(view, sizing, plan.model, spec, cc_pf=plan.cc_pf,
                              gd_load_r=currents.gd_load_r)
    if len(chain.stages) != 2:
        return plan, False

    model, (dev, s) = plan.model, ss
    c_now = model.cgg(dev.type, s.w_um, s.l_um, s.ids_a)

    def c1_at(gm: float) -> float:
        w_um = model.geometry_for(dev.type, s.ids_a, SIGNAL, gm, l_um=s.l_um).w_um
        return (chain.stages[0].node_cap_f - c_now
                + model.cgg(dev.type, max(w_um, model.tech.width.min), s.l_um, s.ids_a))

    ip = next(((d, sizing[ref]) for ref, (d, slot) in view.all_transistors.items()
               if slot == "input_pair" and is_signal_device(d) and ref in sizing), None)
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
