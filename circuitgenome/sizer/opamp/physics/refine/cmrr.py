"""A CMRR target, met by re-sizing against the CMRR the sized circuit reports.

A single-ended amplifier's CMRR comes from a DC solve of the whole circuit
(:mod:`~circuitgenome.sizer.opamp.physics.extract.rejection`), which no formula can
invert before geometry exists.  So :func:`lift_nodal_cmrr` sizes first without
a CMRR floor, then raises the input pair's gm by the shortfall and sizes
again, keeping a re-size only when it helps and costs no other spec.
"""
from __future__ import annotations

import math
from collections.abc import Callable

from circuitgenome.synthesizer.models import Device

from ....models import SizingResult
from ...models import SizingSpec
from ....devices.device_model import DeviceModel, clamped_gm, widest_gm
from ..structure.conventions import sized_signal_device

# Re-sizes that lift a nodal CMRR short of its target (see lift_nodal_cmrr).
_CMRR_PASSES = 2


def lift_nodal_cmrr(
    size: Callable[[float], SizingResult],
    all_transistors: dict[str, tuple[Device, str]],
    model: DeviceModel,
    spec: SizingSpec,
) -> SizingResult:
    """Size a chain that reports the nodal CMRR for ``spec.cmrr_min_db``.

    ``size(cmrr_gm1)`` runs the sizer with that gm1 floor in place of the
    tail-only closed form (:func:`~.requirements.compute_requirements`), which follows the
    wrong path on these chains: a mirror load cancels the common-mode current
    the tail lets through, and the pair's drain imbalance sets the CMRR
    instead, ``≈ gm1/|gds1 − gds2|`` (issue #290).  Raising gm1 against
    ``2·gd_tail`` can even lower that CMRR (issue #296).

    So the first sizing takes no CMRR floor.  While the CMRR it reports is
    short, the input pair's gm is raised by the shortfall -- to first order
    the nodal CMRR is proportional to gm1 -- up to the widest single device
    or the weak-inversion ceiling, and the circuit is re-sized, at most
    ``_CMRR_PASSES`` times.  A re-size is kept only when it reports a higher
    CMRR, keeps its bias, and loses or worsens no other spec: a wider pair
    moves the levels that set the drain imbalance, so the CMRR is not
    monotone in gm1, and a larger gm1 at the same Cc lifts GBW and costs
    phase margin.  A target left short shows as a negative ``cmrr_db``
    margin.

    :param size: sizes the circuit with a gm1 floor in A/V (``0.0`` for
        none) and returns its result.
    :param all_transistors: ref -> ``(device, slot)``, each device once.
    :param model: the device model, for the input pair's gm and its ceiling.
    :param spec: the spec; its ``cmrr_min_db`` is the target in dB.
    :returns: the first sizing, or the last re-size that was kept.
    """
    best = size(0.0)
    for _ in range(_CMRR_PASSES):
        cmrr = best.metrics.get("cmrr_db")
        if cmrr is None or cmrr >= spec.cmrr_min_db:
            break
        device, s = sized_signal_device(all_transistors, best.transistors,
                                        {"input_pair"})
        gm1 = clamped_gm(model, device.type, s)
        gm1_max = widest_gm(model, device.type, s)
        if gm1 >= gm1_max:
            break
        trial = size(min(gm1 * 10.0 ** ((spec.cmrr_min_db - cmrr) / 20.0), gm1_max))
        if not _lifts_cmrr(trial, best):
            break
        best = trial
    return best


def _lifts_cmrr(trial: SizingResult, best: SizingResult) -> bool:
    """Whether ``trial`` reports a higher CMRR than ``best`` at no cost to its
    bias or any other spec: none ``best`` met is lost, and none it missed
    falls further short.

    :param trial: the re-sized result.
    :param best: the result to beat; it must report a ``cmrr_db``.
    :returns: ``True`` when ``trial`` should replace ``best``.
    """
    if trial.metrics.get("cmrr_db", -math.inf) <= best.metrics["cmrr_db"]:
        return False
    if best.bias_feasible and not trial.bias_feasible:
        return False
    return all(trial.margins.get(key, -math.inf) >= min(margin, 0.0)
               for key, margin in best.margins.items() if key != "cmrr_db")
