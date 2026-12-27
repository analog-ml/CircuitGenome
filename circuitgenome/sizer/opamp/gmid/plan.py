"""Phases 2+3 — Bias currents and the per-device sizing plan.

Phase 2 fixes what *cannot* be chosen: every device's quiescent current
follows from ``spec.ibias`` and KCL, and the rail-referenced load resistors
follow from the first-stage branch current.  Both sizers share it
(:func:`~circuitgenome.sizer.opamp.physics.plan.currents.assign_currents`); the gm/Id
sizer adds the load resistors' turn-on voltage from its table
(:func:`_load_seed_v`).

Phase 3 (:func:`plan_devices`) derives what *must* be achieved and what is
*chosen*: the per-stage gm requirements and compensation caps from the
performance spec (through the gm/Id device model), and the per-device design
intent (role, gm/Id region, L) resolved from the functional-block registry.

Both phases are pure derivations — no geometry exists yet.
"""
from __future__ import annotations

from dataclasses import dataclass

from ...devices.gmid_lut import GmIdLut
from ...devices.gmid_model import GmIdModel
from ..models import SizingSpec
from ...models import TechParams
from ..physics import CurrentPlan, Requirements, compute_requirements
from .structure import GmIdCircuitView
from .intent import GmIdIntent, TransistorIntent, resolve_transistor_intents


@dataclass
class SizingPlan(Requirements):
    """Per-device targets and design intent (Phase 3 output).

    The gm targets, Vdsat limits, caps and ``warnings`` (the gm-ceiling
    advisories) are the :class:`~circuitgenome.sizer.opamp.physics.plan.requirements.Requirements`
    fields; the gm/Id sizer adds:

    :param model: the gm/Id device model (LUT + L/region policy from the intent).
    :param tintents: ref → resolved :class:`~.intent.TransistorIntent`.
    :param rnmc_advisories: ``(gm3 capped, targets unmet)`` from the RNMC
        re-plan on the sized circuit
        (:func:`~circuitgenome.sizer.opamp.physics.loop.rnmc.candidate_advisories`),
        each ``None`` when it does not apply.  Kept apart from ``warnings``
        because every refine pass replaces them; :attr:`all_warnings` joins
        the two for the result.
    :param wide_refs: signal devices whose width may exceed the PDK's widest
        single device, built from parallel fingers: a buffered RNMC
        amplifier's second stage once the refinement raises its gm past what
        one capped device delivers (issue #266).
    """
    model: GmIdModel
    tintents: dict[str, TransistorIntent]
    wide_refs: frozenset[str] = frozenset()
    rnmc_advisories: tuple[str | None, str | None] = (None, None)

    @property
    def all_warnings(self) -> list[str]:
        """``warnings`` followed by the RNMC advisories that apply.

        :returns: the warnings, as a new list.
        """
        return self.warnings + [a for a in self.rnmc_advisories if a]


def _load_seed_v(tech: TechParams, intent: GmIdIntent) -> dict[str, float]:
    """Turn-on ``|Vgs|`` per polarity for the driven signal device, from the LUT.

    The load resistor must bias the first-stage output at the gate voltage that
    turns its driven device on. That device is a signal transistor, so its
    ``Vgs`` at the nominal signal gm/Id (and signal length) is the self-consistent
    seed — sourced from the same LUT that drives sizing, so a gm/Id tech needs no
    hand-curated ``vth`` (issue #158).

    :param tech: the technology, with its gm/Id table and minimum length.
    :param intent: the design intent; its signal role gives the length
        multiple and the nominal gm/Id the table is read at.
    :returns: ``{"nmos": |Vgs|, "pmos": |Vgs|}`` in V.
    """
    lut = GmIdLut(tech.gmid_lut)
    policy = intent.role_policy()
    l_um = policy.signal_l_mult * tech.length.min
    return {dt: lut.vgs(dt, policy.signal_nominal_gmid, l_um) for dt in ("nmos", "pmos")}


def _model_for(tech: TechParams, intent: GmIdIntent) -> GmIdModel:
    """Build a :class:`~circuitgenome.sizer.devices.gmid_model.GmIdModel`
    whose L/region policy comes from ``intent``.

    :param tech: the technology, with its gm/Id table.
    :param intent: the design intent; its role blocks give the policy
        (:meth:`~.intent.GmIdIntent.role_policy`).
    :returns: the model.
    """
    return GmIdModel(tech, GmIdLut(tech.gmid_lut), intent.role_policy())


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
    :func:`~circuitgenome.sizer.opamp.physics.plan.requirements.compute_requirements`,
    without its search on estimates: a scheme that searches its inner pole
    pair (RNMC) is re-planned on the sized circuit instead
    (:mod:`~.gmid.refine.rnmc`), because its requirement-time gm1 and
    third-stage gate capacitance are estimates the geometry moves far from.
    ``cmrr_gm1`` is the CMRR target's gm1 floor found on the sized circuit,
    in place of the tail-only closed form (see ``compute_requirements``).

    :param view: the circuit, by slot, with its cascode refs.
    :param currents: its bias currents and load resistors.
    :param spec: the performance targets and bias.
    :param tech: the technology, with its gm/Id table.
    :param intent: the gm/Id and length each kind of block is designed at.
    :param cmrr_gm1: the CMRR target's gm1 floor in A/V, or ``None``.
    :returns: the requirements, the device model and the per-device intent,
        as a :class:`SizingPlan`.
    """
    model = _model_for(tech, intent)
    requirements = compute_requirements(
        view.slot_transistors, view.all_transistors,
        tech, spec, model, currents.gd_load_r, compensation=view.compensation,
        search_on_estimates=False, cmrr_gm1=cmrr_gm1,
    )
    tintents = resolve_transistor_intents(
        view.all_transistors, view.cascode_refs, intent.block_intents)
    return SizingPlan(**vars(requirements), model=model, tintents=tintents)
