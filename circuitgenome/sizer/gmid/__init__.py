"""Block-based gm/Id sizing pipeline (separate from the square-law CP-SAT sizer).

:func:`size_gmid` (:mod:`~.gmid.pipeline`) runs the phases with typed hand-offs,
each in the module or folder named after it:

* :mod:`~.gmid.structure` — the circuit's structural view (``GmIdCircuitView``)
* :mod:`~.gmid.plan` — the per-device sizing plan (``SizingPlan``), and the
  load resistors' turn-on voltage the shared bias-current plan takes
* :mod:`~.gmid.size` — every W/L from the table, then the DC checks and repairs
* :mod:`~.gmid.refine` — the plan re-made on the sized circuit
* :mod:`~.gmid.evaluate` — metrics from the sized circuit

All of it is driven by the explicit per-block design intent in :mod:`.intent`.
The device primitives
(:mod:`~circuitgenome.sizer.physics.devices.gmid_lut`,
:mod:`~circuitgenome.sizer.physics.devices.device_model`) and the
model-independent op-amp physics (:mod:`~circuitgenome.sizer.physics.plan`,
:mod:`~circuitgenome.sizer.physics.evaluate.metrics`) are reused from
``sizer.physics``;
the square-law analytical sizer is left untouched.
"""
from __future__ import annotations

from .intent import (
    DEFAULT_BLOCK_INTENTS,
    DEFAULT_INTENT,
    INTENT_BY_TECH,
    BlockIntent,
    GmIdIntent,
    TransistorIntent,
    intent_for_tech,
    make_intent,
    resolve_transistor_intents,
)
from .pipeline import size_gmid

__all__ = [
    "BlockIntent",
    "DEFAULT_BLOCK_INTENTS",
    "DEFAULT_INTENT",
    "GmIdIntent",
    "INTENT_BY_TECH",
    "TransistorIntent",
    "intent_for_tech",
    "make_intent",
    "resolve_transistor_intents",
    "size_gmid",
]
