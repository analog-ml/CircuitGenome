"""Op-amp physics: everything both sizers stand on.

The two sizing pipelines disagree about *how* to choose a geometry — CP-SAT
search over a discrete grid versus a deterministic forward pass off a measured
LUT — but not about the physics. Topology relationships (KCL, the gain product,
the Miller pole, a cascode's ``1 + gm·R`` boost) are properties of the circuit,
not of the transistor model, so they live here once.

The package is laid out in the order a sizer uses it.  One toolbox sits at
the bottom:

* :mod:`.loop` — how the feedback loop responds: the open loop solved
  numerically, and one row of rules per compensation scheme

What one transistor does (:mod:`circuitgenome.sizer.devices`) and how a sized
network of devices is read (:mod:`circuitgenome.sizer.network`) are below
it, in the general toolbox, because they hold for any circuit type.

Five phases build on them, each importing only from what is listed above it:

1. :mod:`.structure` — what the circuit is: its slots and nets, and the
   questions its wiring answers
2. :mod:`.plan` — before any width exists: currents, gm targets and
   compensation caps from the spec
3. :mod:`.extract` — once a sizer has chosen every W/L: the small-signal
   model the sized circuit presents
4. :mod:`.evaluate` — predicted metrics and spec margins, as algebra over
   that model
5. :mod:`.refine` — targets re-planned on the sized circuit and handed back
   to the sizer

The names exported below are the steps of that pipeline, in order; a sizer
imports them from here.  Building blocks -- a device model, a slot-name
constant -- come from their own module.  :doc:`/api/sizer/layout` shows the
whole ``sizer`` package.

Nothing here decides a width.  Nothing here runs a simulator.
"""
from .structure.circuit_view import CircuitView, adoption_warnings, analyze_circuit
from .plan.currents import CurrentPlan, assign_currents
from .plan.passives import size_compensation_caps
from .plan.requirements import Requirements, compute_requirements
from .extract.rejection import reports_nodal_rejection
from .extract.stage_chain import StageChain, build_stage_chain
from .extract.swing import check_cmfb_sense_swing, check_follower_swing
from .evaluate.closed_forms import open_loop_gain_measurable
from .evaluate.metrics import evaluate_sizing
from .loop.rnmc import stabilize_rnmc
from .refine.cmrr import lift_nodal_cmrr
from .refine.two_stage import raise_two_stage_gm, two_stage_replan

__all__ = [
    # 1. structure
    "CircuitView",
    "adoption_warnings",
    "analyze_circuit",
    # 2. plan
    "CurrentPlan",
    "assign_currents",
    "size_compensation_caps",
    "Requirements",
    "compute_requirements",
    # 3. extract
    "StageChain",
    "build_stage_chain",
    "reports_nodal_rejection",
    "check_follower_swing",
    "check_cmfb_sense_swing",
    # 4. evaluate
    "evaluate_sizing",
    "open_loop_gain_measurable",
    # 5. refine
    "two_stage_replan",
    "raise_two_stage_gm",
    "lift_nodal_cmrr",
    "stabilize_rnmc",
]
