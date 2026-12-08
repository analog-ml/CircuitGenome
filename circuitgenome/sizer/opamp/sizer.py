"""
Initial Sizing module — Layer 3 of the CircuitGenome pipeline.

:func:`size_circuit` is the dispatcher: it routes a parsed netlist plus its
Layer-2 :class:`~circuitgenome.recognizer.models.FunctionalBlockRecognitionResult`
and a performance spec to the right sizer and returns a
:class:`~.models.SizingResult`.

* technologies with a gm/Id LUT → the block-based gm/Id pipeline
  (:func:`~circuitgenome.sizer.opamp.gmid.pipeline.size_gmid`);
* the card-less ``generic`` technology → the square-law CP-SAT sizer
  (:func:`~.square_law.pipeline.size_square_law`);
* a PTM/SPICE-model node **without** a LUT → ``UnsupportedTechError`` (the
  square-law numbers are not valid for such nodes).
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from circuitgenome.recognizer.models import (
    FunctionalBlockRecognitionResult,
    ParsedNetlist,
    SubcircuitRecognitionResult,
)
from circuitgenome.synthesizer.models import TopologyTemplate

from ..models import SizingResult, TechParams, UnsupportedTechError
from .models import SizingSpec

if TYPE_CHECKING:
    from .gmid.intent import GmIdIntent


def size_circuit(
    parsed: ParsedNetlist,
    sr_result: SubcircuitRecognitionResult,
    fbr_result: FunctionalBlockRecognitionResult,
    topology: TopologyTemplate,
    tech: TechParams,
    spec: SizingSpec,
    *,
    time_limit_s: float = 30.0,
    intent: GmIdIntent | None = None,
) -> SizingResult:
    """Compute initial transistor W/L values satisfying ``spec``.

    :param parsed: Layer-0 parsed netlist.
    :param sr_result: Layer-1 subcircuit recognition result (unused directly
        but kept for API symmetry with the pipeline).
    :param fbr_result: Layer-2 FBR result from
        :func:`~circuitgenome.recognizer.functional_block_recognizer.assign_slots`.
        Must use **topology mode** (not group-by-category).
    :param topology: Topology template corresponding to ``fbr_result``.
    :param tech: Technology parameters (from :func:`~.loader.load_tech`).
    :param spec: Performance specification.
    :param time_limit_s: CP-SAT solver time limit in seconds (square-law path only).
    :param intent: the gm/Id and channel length each kind of block is designed
        at (gm/Id path only); ``None`` uses the technology's own intent,
        :func:`~.gmid.intent.intent_for_tech`.
    :returns: :class:`~.models.SizingResult` with per-transistor sizing,
        compensation cap, computed metrics, and safety margins.
    :raises ValueError: when ``intent`` is given for a technology without a
        gm/Id LUT; the square-law sizer has no gm/Id knobs to apply it to.
        Also when ``spec.vcm_v`` moves a fully-differential amplifier's input
        common mode off the supply midpoint: its output common mode stays at
        the midpoint, and the sizer and the benches do not model the two
        apart.
    """
    if (topology.config.get("output_type") == "fully_differential"
            and spec.vcm != (spec.vdd + spec.vss) / 2.0):
        raise ValueError(
            f"An input common mode other than mid-supply (vcm_v={spec.vcm_v} V) "
            f"is supported for single-ended amplifiers only; '{topology.name}' "
            f"is fully differential.")

    # gm/Id technologies (LUT present) use the block-based pipeline.
    if getattr(tech, "gmid_lut", None):
        from .gmid import intent_for_tech, size_gmid
        if intent is None:
            intent = intent_for_tech(tech.name)
        return size_gmid(parsed, sr_result, fbr_result, topology, tech, spec,
                         intent=intent)

    # A PTM/SPICE-model node without a gm/Id LUT must not silently fall through
    # to the square-law sizer — those are the inaccurate numbers gm/Id
    # exists to avoid. Only the card-less generic tech uses the analytical path.
    if getattr(tech, "spice_model", None):
        raise UnsupportedTechError(
            f"Technology '{tech.name}' is a PTM/SPICE-model node without a gm/Id "
            f"LUT. The analytical (square-law) sizer is not valid for PTM nodes — "
            f"characterize a gm/Id LUT first (see issue #73). Only the 'generic' "
            f"technology uses the analytical sizer.")

    if intent is not None:
        raise ValueError(
            f"Technology '{tech.name}' has no gm/Id LUT, so it is sized by the "
            f"square-law sizer, which has no gm/Id intent to override. Pass "
            f"intent=None, or use a technology with a gm/Id LUT.")

    from .square_law.pipeline import size_square_law
    return size_square_law(parsed, sr_result, fbr_result, topology, tech, spec,
                       time_limit_s=time_limit_s)
