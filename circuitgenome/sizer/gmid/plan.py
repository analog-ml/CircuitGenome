"""Phases 2+3 — Bias currents and the per-device sizing plan.

Phase 2 (:func:`assign_currents`) fixes what *cannot* be chosen: every device's
quiescent current follows from ``spec.ibias`` and KCL, and the rail-referenced
load resistors follow from the first-stage branch current.

Phase 3 (:func:`plan_devices`) derives what *must* be achieved and what is
*chosen*: the per-stage gm requirements and compensation caps from the
performance spec (through the gm/Id device model), and the per-device design
intent (role, gm/Id region, L) resolved from the functional-block registry.

Both phases are pure derivations — no geometry exists yet.
"""
from __future__ import annotations

from dataclasses import dataclass

from ..physics.devices.gmid_lut import GmIdLut
from ..physics.devices.gmid_model import GmIdModel, GmIdPolicy
from ..models import SizingSpec, TechParams
from ..physics import assign_ids, compute_requirements, size_load_resistors
from ..physics.structure.conventions import gain_stage_count
from .structure import GmIdCircuitView
from .intent import GmIdIntent, TransistorIntent, resolve_transistor_intents


@dataclass
class CurrentPlan:
    """Quiescent currents and passive loads (Phase 2 output).

    :param ids_map: ref → quiescent IDS in A, assigned from KCL + ``spec.ibias``.
    :param load_resistors: ref → Ω for the rail-referenced ``load`` resistors.
    :param gd_load_r: conductance (1/R) the load resistors add at the
        first-stage output node; 0.0 when the load is active.
    """
    ids_map: dict[str, float]
    load_resistors: dict[str, float]
    gd_load_r: float


@dataclass
class SizingPlan:
    """Per-device targets and design intent (Phase 3 output).

    :param model: the gm/Id device model (LUT + L/region policy from the intent).
    :param gm_req_map: ref → required gm in A/V (0 for non-signal devices).
    :param vod_max_map: ref → max VDS_sat in V from the output-swing spec
        (absent = unconstrained).
    :param cc_pf / cc2_pf: compensation cap(s) in pF (``None`` when absent).
    :param tintents: ref → resolved :class:`~.intent.TransistorIntent`.
    :param warnings: gm-ceiling advisories (a spec that needs more gm than the
        device can physically deliver at its bias current).
    :param rnmc_advisories: ``(gm3 capped, targets unmet)`` from the RNMC
        re-plan on the sized circuit
        (:func:`~circuitgenome.sizer.physics.loop.rnmc.candidate_advisories`),
        each ``None`` when it does not apply.  Kept apart from ``warnings``
        because every refine pass replaces them; :attr:`all_warnings` joins
        the two for the result.
    :param wide_refs: signal devices whose width may exceed the PDK's widest
        single device, built from parallel fingers: a buffered RNMC
        amplifier's second stage once the refinement raises its gm past what
        one capped device delivers (issue #266).
    """
    model: GmIdModel
    gm_req_map: dict[str, float]
    vod_max_map: dict[str, float]
    cc_pf: float | None
    cc2_pf: float | None
    tintents: dict[str, TransistorIntent]
    warnings: list[str]
    wide_refs: frozenset[str] = frozenset()
    rnmc_advisories: tuple[str | None, str | None] = (None, None)

    @property
    def all_warnings(self) -> list[str]:
        """``warnings`` followed by the RNMC advisories that apply."""
        return self.warnings + [a for a in self.rnmc_advisories if a]


def _load_seed_v(tech: TechParams, intent: GmIdIntent) -> dict[str, float]:
    """Turn-on ``|Vgs|`` per polarity for the driven signal device, from the LUT.

    The load resistor must bias the first-stage output at the gate voltage that
    turns its driven device on. That device is a signal transistor, so its
    ``Vgs`` at the nominal signal gm/Id (and signal length) is the self-consistent
    seed — sourced from the same LUT that drives sizing, so a gm/Id tech needs no
    hand-curated ``vth`` (issue #158).
    """
    lut = GmIdLut(tech.gmid_lut)
    l_um = intent.signal_l_mult * tech.length.min
    return {dt: lut.vgs(dt, intent.signal_gm_id, l_um) for dt in ("nmos", "pmos")}


def assign_currents(view: GmIdCircuitView, spec: SizingSpec, tech: TechParams,
                    intent: GmIdIntent) -> CurrentPlan:
    """Assign per-device quiescent currents and size the load resistors."""
    ids_map = assign_ids(view.slot_transistors, view.all_transistors, spec)
    single_stage = gain_stage_count(view.slot_transistors) == 1
    load_resistors = size_load_resistors(view.slot_resistors, spec, tech,
                                         _load_seed_v(tech, intent), single_stage)
    gd_load_r = (1.0 / min(load_resistors.values())) if load_resistors else 0.0
    return CurrentPlan(ids_map=ids_map, load_resistors=load_resistors,
                       gd_load_r=gd_load_r)


def _model_for(tech: TechParams, intent: GmIdIntent) -> GmIdModel:
    """Build a :class:`~circuitgenome.sizer.physics.devices.gmid_model.GmIdModel`
    whose L/region policy comes from ``intent``."""
    policy = GmIdPolicy(
        signal_l_mult=intent.signal_l_mult,
        cs_l_mult=intent.current_source_l_mult,
        cs_gmid=intent.current_source_gm_id,
        signal_nominal_gmid=intent.signal_gm_id,
        cascode_l_mult=intent.cascode_l_mult,
        cascode_gmid=intent.cascode_gm_id,
    )
    return GmIdModel(tech, GmIdLut(tech.gmid_lut), policy)


def plan_devices(
    view: GmIdCircuitView,
    currents: CurrentPlan,
    spec: SizingSpec,
    tech: TechParams,
    intent: GmIdIntent,
    cmrr_gm1: float | None = None,
) -> SizingPlan:
    """Derive gm requirements, compensation caps and per-device intent.

    The view's compensation rules (:attr:`~.circuit_view.CircuitView.compensation`)
    select the scheme's rules in
    :func:`~circuitgenome.sizer.physics.plan.requirements.compute_requirements`,
    without its search on estimates: a scheme that searches its inner pole
    pair (RNMC) is re-planned on the sized circuit instead
    (:mod:`~.gmid.refine.rnmc`), because its requirement-time gm1 and
    third-stage gate capacitance are estimates the geometry moves far from.
    ``cmrr_gm1`` is the CMRR target's gm1 floor found on the sized circuit,
    in place of the tail-only closed form (see ``compute_requirements``).
    """
    model = _model_for(tech, intent)
    gm_req_map, vod_max_map, cc_pf, cc2_pf, ceil_warnings = compute_requirements(
        view.slot_transistors, view.all_transistors,
        tech, spec, model, currents.gd_load_r, compensation=view.compensation,
        search_on_estimates=False, cmrr_gm1=cmrr_gm1,
    )
    tintents = resolve_transistor_intents(
        view.all_transistors, view.cascode_refs, intent.block_intents)
    return SizingPlan(model=model, gm_req_map=gm_req_map,
                      vod_max_map=vod_max_map, cc_pf=cc_pf,
                      cc2_pf=cc2_pf, tintents=tintents, warnings=ceil_warnings)
