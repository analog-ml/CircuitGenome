"""Phase 5 — Evaluate: analytical performance metrics from the solved sizing.

Builds the shared :class:`~.stage_chain.StageChain` from the solved
sizing, folds in the Phase-4 resistor-network effects (degeneration on gm1,
resistor tail on gd_tail, CMFB averager loading on the output), and withholds
the gain-derived metrics when the inter-stage DC bias makes them meaningless.

Analytical (ngspice-free) estimate: a deterministic sizing-quality signal for
tests/programmatic callers.  The CLI measures PTM performance with ngspice
(``sizer.simulate_metrics``) and displays that instead of these numbers.
"""
from __future__ import annotations

from ..physics import CurrentPlan, build_stage_chain, evaluate_sizing
from ..models import SizingSpec
from ...models import TechParams, TransistorSizing
from ...network.rails import RAILS
from ..physics.structure.conventions import is_fully_differential, next_stage_signal_device
from .structure import GmIdCircuitView
from .plan import SizingPlan
from .size.resistors import MetricModifiers


def _driven_cs_device(view: GmIdCircuitView):
    """The next stage's signal device when it is a common-source stage (source
    on a rail), else ``None`` — the device the first-stage output must bias.

    :param view: the circuit, by slot.
    :returns: that signal device, or ``None`` when there is no next stage or
        its signal device's source is not on a rail.
    """
    sig = next_stage_signal_device(view.slot_transistors)
    return sig if sig is not None and sig.terminals.get("s") in RAILS else None


def _resistor_load_bias(
    view: GmIdCircuitView, currents: CurrentPlan,
    sizing: dict[str, TransistorSizing], spec: SizingSpec,
) -> tuple[bool, list[str]]:
    """DC validity of a single-ended, rail-referenced resistor first-stage load.

    A fixed load resistor holds the first-stage output ``I·R`` from its
    reference rail at the balanced branch current ``I = ibias/2``.  The driven
    common-source stage needs its gate exactly ``|Vgs|`` from that *same* rail.
    ``R`` is seeded from the driven signal device's ``Vgs`` read from the LUT
    at the nominal gm/Id (issue #158), so the two normally agree.  They drift
    apart when the driven device ends up at another gm/Id, e.g. pushed to the
    weak-inversion ceiling.  Under the DC feedback every op-amp (and the SPICE
    bench) runs in, the loop then sets the gate to ``|Vgs|``, and the input
    pair shifts its current split so the load branch carries ``|Vgs|/R``.
    The result is a small systematic offset, not a rail.  The operating point
    exists only while that branch current fits inside the tail current
    ``ibias``, i.e. ``|Vgs| < 2·I·R``.  Beyond it the output rails, but the
    small-signal formula would still report an optimistic ``gm·Rout`` gain
    (issues #148, #286).

    Returns ``(invalid, notes)``: ``invalid`` gates the gain-derived metrics;
    ``notes`` always carries a corner-fragility advisory because a fixed
    resistor cannot track ``Vth`` across PVT the way an active load can.  Only
    single-ended resistor loads feeding a common-source stage are in scope (a
    fully-differential node is held by CMFB, not the driven gate).

    :param view: the circuit, by slot.
    :param currents: its bias currents; ``gd_load_r`` is the load resistors'
        conductance in S, ``0`` without a resistor load.
    :param sizing: ref -> the device's solved sizing.
    :param spec: the spec, read for the bias current ``ibias`` in A.
    :returns: ``(invalid, notes)``: whether the load cannot bias the driven
        stage, and the advisories to report.
    """
    if currents.gd_load_r <= 0 or is_fully_differential(view.slot_transistors):
        return False, []
    drv = _driven_cs_device(view)
    s = sizing.get(drv.ref) if drv is not None else None
    if s is None:
        return False, []
    v_off = (spec.ibias / 2.0) / currents.gd_load_r  # I·R across the load R
    fragility = (
        "first-stage load is a fixed rail-referenced resistor: its DC drop is "
        "sized from the LUT Vgs at the nominal corner and cannot track Vth "
        "across PVT corners, so the inter-stage bias is corner-fragile — verify "
        "gain across corners in SPICE.")
    if abs(s.vgs_v) >= 2.0 * v_off:
        rail = "gnd" if drv.type == "nmos" else "vdd"
        return True, [
            f"resistor-loaded first stage cannot bias the driven "
            f"{drv.type.upper()} second stage: the load holds the first-stage "
            f"output {v_off:.2f} V from {rail} but the stage needs "
            f"{abs(s.vgs_v):.2f} V, so the load branch would need "
            f"{abs(s.vgs_v) * currents.gd_load_r * 1e6:.1f} µA, at least "
            f"the whole {spec.ibias * 1e6:.1f} µA tail — the output rails; "
            f"gain/GBW/PM/CMRR/PSRR reported as unmeasurable (issue #148).",
            fragility,
        ]
    return False, [fragility]


def evaluate_circuit(
    view: GmIdCircuitView,
    currents: CurrentPlan,
    plan: SizingPlan,
    sizing: dict[str, TransistorSizing],
    modifiers: MetricModifiers,
    spec: SizingSpec,
    tech: TechParams,
    resistor_ohms: dict[str, float] | None = None,
) -> tuple[dict[str, float], dict[str, float], list[str]]:
    """Return ``(metrics, margins, notes)`` for the solved sizing.

    ``notes`` surfaces the resistor-load DC-bias advisories (:func:`
    _resistor_load_bias`); when that operating point is invalid the
    gain-derived metrics are dropped rather than reported optimistically.
    ``resistor_ohms`` is the sized resistor network from :func:`size_resistors`;
    the chain walk needs the input-pair degeneration values, which no
    :class:`MetricModifiers` field can carry because the ``ro`` boost lands
    inside ``Rout1``'s parallel combination rather than on top of it, and the
    bias-leg floor resistors the quiescent node levels drop across.  The
    chain is built ``bias_aware``: the first stage's devices are read at
    their own ``Vds``/``Vsb`` (issue #273).  Of the ``modifiers``, the
    degeneration factor and the CMFB loading go into the chain, and the
    resistor tail's conductance into the rejection reading.  The metrics
    themselves come from
    :func:`~circuitgenome.sizer.opamp.physics.evaluate.metrics.evaluate_sizing`,
    which the square-law sizer calls too.

    :param view: the circuit, by slot.
    :param currents: its bias currents and load resistors.
    :param plan: the plan it was sized against, with the device model and caps.
    :param sizing: ref -> the device's solved sizing.
    :param modifiers: the resistor network's effects on the metrics.
    :param spec: the spec the margins are measured against.
    :param tech: the technology.
    :param resistor_ohms: the sized ``{ref: Ω}`` resistor network, or ``None``.
    :returns: ``(metrics, margins, notes)``.
    """
    chain = build_stage_chain(
        view, sizing, plan.model, spec,
        cc_pf=plan.cc_pf, cc2_pf=plan.cc2_pf, gd_load_r=currents.gd_load_r,
        resistor_ohms=resistor_ohms, bias_aware=True,
        gm1_factor=modifiers.gm1_factor, gd_out_extra=modifiers.gd_out_extra,
    )
    invalid, notes = _resistor_load_bias(view, currents, sizing, spec)
    metrics, margins = evaluate_sizing(
        view, sizing, plan.model, spec, chain,
        gd_load_r=currents.gd_load_r, resistor_ohms=resistor_ohms,
        bias_aware=True, gd_tail_override=modifiers.gd_tail_override,
        gain_measurable=not invalid,
    )
    return metrics, margins, notes
