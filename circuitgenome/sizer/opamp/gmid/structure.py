"""Phase 1 — Analyze: the gm/Id pipeline's structural view.

Extends the shared :class:`~circuitgenome.sizer.opamp.physics.structure.circuit_view.CircuitView`
with the one thing only this pipeline needs: the cascode device refs, which
set each device's design intent (:mod:`.intent`).  Every other structural
question -- which devices form the input pair, whether the load is a
cascode, which device the first stage drives -- is answered from the slot
maps by :mod:`~circuitgenome.sizer.opamp.physics.structure.conventions` and
:mod:`~circuitgenome.sizer.opamp.physics.structure.recognition`.  All of it is
read-only from here on.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from circuitgenome.recognizer.models import FunctionalBlockRecognitionResult
from circuitgenome.synthesizer.models import TopologyTemplate

from ..physics import CircuitView, analyze_circuit as _analyze_structure
from ..physics.structure.recognition import cascode_device_refs


@dataclass
class GmIdCircuitView(CircuitView):
    """A :class:`CircuitView` plus the cascode device refs.

    :param cascode_refs: refs of stacked (cascode) current-source devices.
    """
    cascode_refs: set[str] = field(default_factory=set)


def analyze_circuit(
    fbr_result: FunctionalBlockRecognitionResult, topology: TopologyTemplate
) -> GmIdCircuitView:
    """Build the :class:`GmIdCircuitView` from the FBR assignments.

    :param fbr_result: the functional-block recognition result, in topology
        mode.
    :param topology: the template ``fbr_result`` was assigned against.
    :returns: the circuit's structural view, with its cascode refs.
    :raises ValueError: when the shared
        :func:`~circuitgenome.sizer.opamp.physics.structure.circuit_view.analyze_circuit`
        refuses the circuit's compensation scheme.
    """
    view = _analyze_structure(fbr_result, topology)
    return GmIdCircuitView(**vars(view),
                           cascode_refs=cascode_device_refs(view.slot_transistors))
