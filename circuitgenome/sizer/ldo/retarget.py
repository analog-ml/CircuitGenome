"""Retarget and re-size an LDO: correct its sizing from its SPICE measurement.

:func:`retarget_ldo` runs the retarget loop
(:func:`~circuitgenome.sizer.opamp.retarget.retarget`) for an LDO.  The loop
moves the targets :func:`~.sizer.size_ldo` steers on, the ones with a
``retarget_scale`` in :data:`~.models.LDO_METRICS`:

- ``phase_margin_min_deg``: the sizer raises the error amplifier's bias
  current until the predicted margin reaches it;
- ``loop_gain_min_db``: it sets the gain the error amplifier is sized to;
- ``dropout_max_v``: it sets the pass device's ``Vdsat``, so its width;
- ``iq_max_a``: it caps the bias current the phase margin may take.

:doc:`/theory/retarget_loop` explains the loop.
"""
from __future__ import annotations

from collections.abc import Callable

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..models import SizingResult, TechParams
from ..opamp.retarget import RetargetResult, retarget
from .models import LDO_METRICS, LdoSpec
from .sizer import size_ldo
from .verify import simulate_ldo


def retarget_ldo(
    circuit: SynthesizedCircuit,
    tech: TechParams,
    spec: LdoSpec,
    netlist_text: str,
    start: SizingResult,
    start_measured: dict,
    rounds: int,
    *,
    simulate: Callable[[str, SizingResult, TechParams, LdoSpec], dict] = simulate_ldo,
) -> RetargetResult:
    """Re-size an LDO at corrected targets until it meets ``spec``.

    :param circuit: the LDO circuit, as ``synthesize(circuit_type="ldo")``
        builds it.
    :param tech: the technology to size and simulate in.
    :param spec: the original spec; every round is judged against it.
    :param netlist_text: the unsized flat netlist the benches read.
    :param start: the sizing at ``spec``, already bias-feasible.
    :param start_measured: its measurement.
    :param rounds: the most re-sizings to try.
    :param simulate: measures a sizing; ngspice's
        :func:`~.verify.simulate_ldo` unless a test injects one.
    :returns: the bias-feasible round with the best worst margin, the start
        when none beats it, and the trace of every round.
    """
    return retarget(
        LDO_METRICS, spec, start, start_measured, rounds,
        resize=lambda targeted: size_ldo(circuit, tech, targeted),
        check_bias=_bias_verdict,
        simulate=lambda sizing: simulate(netlist_text, sizing, tech, spec))


def _bias_verdict(sizing: SizingResult) -> tuple[bool, str]:
    """Whether a re-sized LDO can bias, by the sizer's own verdict: an LDO
    has no SPICE bias gate.

    :param sizing: the re-sized LDO.
    :returns: ``(sound, reason)``; the reason is the sizer's first warning.
    """
    if sizing.transistors and sizing.bias_feasible:
        return True, ""
    return False, next(iter(sizing.warnings), "bias infeasible")
