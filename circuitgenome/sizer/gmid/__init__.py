"""Block-based gm/Id sizing pipeline (separate from the square-law CP-SAT sizer).

:func:`size_gmid` runs five phases with typed hand-offs — Analyze
(:mod:`.analyze` → ``GmIdCircuitView``), Bias currents and Plan (:mod:`.plan` →
``CurrentPlan``/``SizingPlan``), Size (:mod:`.geometry`, :mod:`.bias`,
:mod:`.resistors`), and Evaluate (:mod:`.evaluate`) — driven by the explicit
per-block design intent in :mod:`.intent`.  The device primitives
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
from .gmid_sizer import size_gmid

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
