"""Post-geometry RNMC compensation refinement for the gm/Id pipeline.

:func:`~circuitgenome.sizer.physics.plan.requirements.compute_requirements` sizes a
reversed-nested-Miller loop from *estimates*: the input pair's gm is the one
the GBW spec asks for, and the third stage's input gate capacitance is a guess
from its gm.  Geometry then moves both — the DC-bias repair can push the input
pair deep into weak inversion (a ptm45 FD fixture lands at ~27× the requested
gm1, so the loop crosses 0 dB at ~54 MHz instead of 2 MHz), and the gm/Id
table puts a floor under every gm.  The inner pole pair sized on the estimates
can then sit in the right half plane.

:func:`refine_rnmc_plan` re-runs
:func:`~circuitgenome.sizer.physics.loop.rnmc.stabilize_rnmc` on the sized circuit's real
small-signal values and, when it asks for a different gm2/Cc2/gm3, returns a
plan with the new requirements for the caller to re-size against.
:func:`refine_rnmc` runs those re-plans and re-sizes for the pipeline.
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec, TransistorSizing
from ...physics import build_stage_chain, stabilize_rnmc
from ...physics.devices.device_model import SIGNAL
from ...physics.devices.gmid_model import GmIdModel
from ...physics.loop import rnmc
from ...physics.loop.open_loop_response import SmallSignalStage
from ...physics.structure.conventions import (
    SECOND_STAGE_SLOTS,
    THIRD_STAGE_SLOTS,
    is_signal_device,
)
from ..plan import CurrentPlan, SizingPlan
from ..structure import GmIdCircuitView

_ADVISORY_PREFIX = "RNMC compensation:"
_CAP_PREFIX = _ADVISORY_PREFIX + " third-stage gm capped"

#: Re-plan/re-size rounds for an RNMC inner loop: a second round settles what
#: the first moved.  :func:`refine_rnmc` allows one more for a retry with gm2
#: held.
_PASSES = 2


def _node_cap_at(model: GmIdModel, dev: Device, s: TransistorSizing,
                 c_node: float, *, capped: bool = True) -> Callable[[float], float]:
    """Gate capacitance on ``dev``'s node as a function of ``dev``'s gm.

    ``c_node`` is the node's capacitance at the current sizing; re-sizing
    ``dev`` for another gm (same current and length, LUT width) swaps its
    own gate capacitance for the new one.  The width is clamped to the PDK's
    widest single device unless ``capped`` is ``False`` (a device the
    geometry builds from parallel fingers).
    """
    width = model.tech.width
    c_now = model.cgs(dev.type, s.w_um, s.l_um)

    def at(gm: float) -> float:
        w_um = model.geometry_for(dev.type, s.ids_a, SIGNAL, gm, l_um=s.l_um).w_um
        w_um = max(w_um, width.min)
        if capped:
            w_um = min(w_um, width.max)
        return c_node - c_now + model.cgs(dev.type, w_um, s.l_um)
    return at


def refine_rnmc_plan(
    view: GmIdCircuitView,
    currents: CurrentPlan,
    plan: SizingPlan,
    sizing: dict[str, TransistorSizing],
    spec: SizingSpec,
    *,
    hold_gm2: bool = False,
) -> tuple[SizingPlan, bool]:
    """Return ``(plan, changed)`` with RNMC requirements matched to ``sizing``.

    ``changed`` is ``True`` when the second-stage gm requirement rose, Cc2
    grew or the third-stage gm requirement fell — the caller must re-size.
    Behind an output buffer, a raised second-stage signal device joins the
    plan's ``wide_refs``: the geometry then builds it past the widest single
    PDK device, so it delivers the gm2 the design was scored with (issue
    #266).  Without one it stays capped.
    The plan's RNMC advisories are updated for this design.  A plan
    without both caps, or a circuit without three live stages, comes back
    unchanged.
    ``hold_gm2`` caps gm2 at its sized value — for when raising it has broken
    the bias (the second stage's input also sets the first-stage output
    level), leaving Cc2 and gm3 as the knobs.
    """
    if not plan.cc_pf or not plan.cc2_pf:
        return plan, False
    chain = build_stage_chain(view, sizing, plan.model, spec, cc_pf=plan.cc_pf,
                              cc2_pf=plan.cc2_pf, gd_load_r=currents.gd_load_r)
    stages = chain.stages
    if len(stages) < 3 or any(st.gm <= 0 for st in stages[:3]):
        return plan, False

    # The second stage's signal device, and the third stage's *input* device
    # (gate on a second-stage output) — the gates loading the Cc nodes.
    stage2_out = {dev.terminals.get("d") for dev, slot in view.all_transistors.values()
                  if slot in SECOND_STAGE_SLOTS and is_signal_device(dev)}
    ss = next(((dev, sizing[ref]) for ref, (dev, slot) in view.all_transistors.items()
               if slot in SECOND_STAGE_SLOTS and is_signal_device(dev)
               and ref in sizing), None)
    ts = next(((dev, sizing[ref]) for ref, (dev, slot) in view.all_transistors.items()
               if slot in THIRD_STAGE_SLOTS and dev.terminals.get("g") in stage2_out
               and ref in sizing), None)
    if ss is None or ts is None:
        return plan, False
    gm1, gm2, gm3 = chain.k_fs * stages[0].gm, stages[1].gm, stages[2].gm
    gm2_max = (gm2 if hold_gm2 else
               plan.model.gm_ceiling(ss[0].type, ss[1].ids_a, ss[1].l_um))
    # gm3 floor: the table's weakest-inversion gm/Id, unless an earlier pass
    # already asked for less than the device delivers — then geometry has a
    # floor of its own (e.g. the output-swing gm/Id floor) and gm3 is there.
    gm3_min = float(plan.model.lut.gm_id_axis[0]) * ts[1].ids_a
    if plan.gm_req_map.get(ts[0].ref, gm3) < gm3 * (1.0 - 1e-3):
        gm3_min = gm3
    cc1_f, cc2_f = plan.cc_pf * 1e-12, plan.cc2_pf * 1e-12
    # Behind a buffer a raised gm2 is built past one PDK device (and scored
    # with that device's gate).  Without one the third stage drives CL, which
    # leaves the inner pair ~5x of gm3/gm2 room, so the second stage never
    # needs it -- and allowing it there moved designs SPICE then rated worse
    # (#268).
    buffered = chain.output_buffer is not None
    amplifier = rnmc.RnmcAmplifier(
        stages=tuple(
            SmallSignalStage(gm, 1.0 / st.rout if st.rout < float("inf") else 0.0,
                             st.node_cap_f)
            for gm, st in zip((gm1, gm2, gm3), stages)),
        caps_f=(cc1_f, cc2_f), cl_f=spec.cl,
        mirror_pole_hz=chain.mirror_pole_hz,
        buffer=chain.output_buffer, comp_resistors=chain.comp_resistors,
        cmfb=chain.cmfb_coupling,
        c1_of_gm2=_node_cap_at(plan.model, *ss, stages[0].node_cap_f,
                               capped=not buffered),
        c2_of_gm3=_node_cap_at(plan.model, *ts, stages[1].node_cap_f))
    candidate = stabilize_rnmc(
        amplifier, gm2_max=gm2_max, gm3_min=min(gm3_min, gm3),
        phase_margin_min_deg=spec.phase_margin_min_deg)

    raise_gm2 = candidate.gm2 > gm2
    cap_gm3 = candidate.gm3 < gm3
    changed = raise_gm2 or cap_gm3 or candidate.cc2_f > cc2_f
    # The unmet-target advisory always reflects this pass; a gm3-cap advisory
    # from an earlier pass survives until a later pass caps gm3 again.
    new = rnmc.candidate_warnings(candidate, gm3, spec.phase_margin_min_deg)
    caps = ([w for w in new if w.startswith(_CAP_PREFIX)]
            or [w for w in plan.warnings if w.startswith(_CAP_PREFIX)])
    warnings = [w for w in plan.warnings if not w.startswith(_ADVISORY_PREFIX)]
    warnings += caps + [w for w in new if not w.startswith(_CAP_PREFIX)]
    gm_req = dict(plan.gm_req_map)
    wide = set(plan.wide_refs)
    # gm3 is capped on the third stage's input device only: a non-inverting
    # stage's mirror keeps its sizing, and with it the output device's low
    # Vdsat (swing).
    for ref, (dev, slot) in view.all_transistors.items():
        if not gm_req.get(ref):
            continue
        if raise_gm2 and slot in SECOND_STAGE_SLOTS:
            gm_req[ref] = max(gm_req[ref], candidate.gm2)
            if buffered:   # one PDK-width device may not reach the raised gm2
                wide.add(ref)
        elif (cap_gm3 and slot in THIRD_STAGE_SLOTS
              and dev.terminals.get("g") in stage2_out):
            gm_req[ref] = candidate.gm3
    return replace(plan, gm_req_map=gm_req, cc2_pf=candidate.cc2_f * 1e12,
                   warnings=warnings, wide_refs=frozenset(wide)), changed


def refine_rnmc(
    view: GmIdCircuitView,
    currents: CurrentPlan,
    plan: SizingPlan,
    sized: tuple[dict[str, TransistorSizing], list[str], bool],
    spec: SizingSpec,
    size: Callable[[SizingPlan], tuple[dict[str, TransistorSizing], list[str], bool]],
) -> tuple[SizingPlan, tuple[dict[str, TransistorSizing], list[str], bool]]:
    """Re-plan an RNMC inner loop on the sized circuit and re-size against it.

    Each round re-plans with :func:`refine_rnmc_plan` and re-sizes when the
    plan changed, for at most :data:`_PASSES` rounds.  A gm2 raise that
    breaks a sound bias (the stage-interface window) is undone once: the
    round is retried with gm2 held where the bias works, and Cc2 and gm3 do
    the damping.

    :param view: the circuit.
    :param currents: its bias currents.
    :param plan: the plan ``sized`` was sized against.
    :param sized: ``(sizing, warnings, feasible)`` of ``plan``, as ``size``
        returns it.
    :param spec: the performance spec.
    :param size: sizes a plan, returning ``(sizing, warnings, feasible)``.
    :returns: ``(plan, sized)``: the last plan kept, and its sizing.
    """
    hold_gm2 = False
    for _ in range(_PASSES + 1):
        refined, changed = refine_rnmc_plan(view, currents, plan, sized[0], spec,
                                            hold_gm2=hold_gm2)
        if not changed:
            return refined, sized
        resized = size(refined)
        if sized[2] and not resized[2] and not hold_gm2:
            hold_gm2 = True
            continue
        plan, sized = refined, resized
    return plan, sized
