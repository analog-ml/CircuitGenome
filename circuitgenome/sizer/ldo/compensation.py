"""An LDO's compensation network, sized for its loop: across a two-stage
error amplifier's second stage (``ldo_two_stage_ea``, issue #398), or across
the pass device of a capacitor-less LDO (``ldo_one_stage_ea_capless``, issue
#396).

**Across the second stage.**

A second gain stage gives the loop far more gain, and a pole of its own.  The
loop already has a slow pole at the output capacitor, so a plain Miller
capacitor across the second stage, which makes the amplifier an integrator,
leaves two integrations in a row and almost no phase margin.

A resistor ``R`` in series with the capacitor ``C`` fixes that.  Below the
zero ``1/(2π·R·C)`` the amplifier still integrates; above it the capacitor is
a short and the second stage, with ``R`` around it, turns the first stage's
current straight into a gate voltage: the amplifier has a flat gain
``K = gm1·R`` there.  The loop then has one integration left, the output
capacitor's, and crosses 0 dB at

    ``f_c = K · β · gm_pass / (2π·cl)``

which moves with the load, because ``gm_pass`` does.  :func:`size_compensation`
places it from both ends:

- **Heavy load sets K.**  At ``iload_max`` the crossover is highest.  It must
  stay below the output capacitor's ESR zero ``1/(2π·esr·cl)``, above which
  the loop gain stops falling, and well below the second stage's own
  bandwidth with ``R`` around it,
  ``√(gm2 / (R·C_mid·C_gate)) / 2π``.  ``K`` is the largest gain that keeps
  the crossover at :data:`ESR_ZERO_FRACTION` of the first and at
  ``1/``:data:`STAGE_BANDWIDTH_RATIO` of the second.
- **Light load sets the zero.**  At ``iload_min`` the crossover is lowest.
  The zero sits :data:`ZERO_RATIO` times below it, so the amplifier is past
  its integration by the time the loop crosses.

A plain Miller capacitor, with no resistor, keeps the value the op-amp sizer
gave it.

**Across the pass device.**  With only a small on-chip capacitor on the
output, the output pole is fast and moves with the load, so it cannot be the
dominant one.  A capacitor ``C`` from the pass gate to ``vout`` makes the
pass device a Miller integrator: the error amplifier's current
``gm_ea·β·Δvout`` charges ``C``, and the loop crosses 0 dB at
``gm_ea·β / (2π·C)`` whatever the load.  The pole left over is the pass
device driving the output through that capacitor,

    ``f₂ = gm_pass·C / (2π·(C_gate·cl + C·(C_gate + cl)))``,

lowest at ``iload_min``.  :func:`size_pass_compensation` takes the ``C`` that
puts the crossover :data:`PASS_CROSSOVER_RATIO` times below it there.  A
resistor in series, where the network has one, is ``1/gm_pass`` at
``iload_min``: it cancels the zero the capacitor's feed-forward makes.

:doc:`/theory/ldo_sizing` works an example of each.
"""
from __future__ import annotations

import math

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.device_model import clamped_gm
from ..devices.gmid_model import GmIdModel
from ..models import TransistorSizing
from .loop import FIRST_STAGE_OUTPUT, VOUT
from .models import LdoSpec

#: The slot a two-stage error amplifier's compensation network fills.
COMPENSATION_SLOT = "compensation"

#: How far below the light-load crossover the compensation zero sits.  At a
#: ratio of 3 the amplifier's integration still costs ``atan(1/3)``, 18°, of
#: phase at the crossover.
ZERO_RATIO = 3.0

#: The heavy-load crossover as a fraction of the output capacitor's ESR zero.
#: Above that zero the loop gain flattens at ``K·β·gm_pass·esr``; at a
#: quarter it flattens 12 dB below 0 dB.  That leaves room for the second
#: stage's response to peak before it rolls off: at a half, a cascode first
#: stage on the GF180 benchmark crosses 0 dB a second time.
ESR_ZERO_FRACTION = 0.25

#: How far below the second stage's bandwidth the heavy-load crossover stays.
STAGE_BANDWIDTH_RATIO = 5.0

#: How far below a capacitor-less loop's second pole, at ``iload_min``, its
#: crossover sits: at a ratio of 3 that pole costs ``atan(1/3)``, 18°, of
#: phase.
PASS_CROSSOVER_RATIO = 3.0
#: The largest compensation capacitor that counts as integrated, in F.  A
#: loop that needs more across its pass device has too large an output
#: capacitor to be compensated there.
MAX_ON_CHIP_F = 200e-12


def compensation_refs(circuit: SynthesizedCircuit) -> tuple[str | None, str | None]:
    """The resistor and the capacitor of an LDO's compensation network.

    :param circuit: the LDO circuit.
    :returns: ``(resistor ref, capacitor ref)``; ``None`` for one the network
        does not have, both ``None`` for an LDO with a one-stage error
        amplifier.
    """
    found = {d.type: ref for ref, d in circuit.devices
             if ref.endswith(f"_{COMPENSATION_SLOT}")}
    return found.get("resistor"), found.get("capacitor")


def second_stage_gm(circuit: SynthesizedCircuit, model: GmIdModel,
                    sizing: dict[str, TransistorSizing]) -> float:
    """The second stage's transconductance: its device gated by the first
    stage's output.

    :param circuit: the LDO circuit.
    :param model: the gm/Id model.
    :param sizing: every MOSFET's sizing.
    :returns: the transconductance in A/V.
    """
    device = next(d for ref, d in circuit.devices
                  if d.terminals.get("g") == FIRST_STAGE_OUTPUT and ref in sizing)
    return clamped_gm(model, device.type, sizing[device.ref])


def size_compensation(spec: LdoSpec, gm1: float, gm2: float, c_mid: float, c_gate: float,
                      gm_pass_light: float, gm_pass_heavy: float,
                      zero_ratio: float = ZERO_RATIO,
                      esr_zero_fraction: float = ESR_ZERO_FRACTION) -> tuple[float, float]:
    """The series resistor and the capacitor of a two-stage error amplifier's
    compensation.

    :param spec: the LDO spec: ``cl``, ``esr`` and the divider's ratio.
    :param gm1: the first stage's transconductance, from the feedback input
        to the second stage's input, in A/V.
    :param gm2: the second stage's transconductance in A/V.
    :param c_mid: the capacitance on the second stage's input in F.
    :param c_gate: the capacitance on the pass gate in F.
    :param gm_pass_light: the pass device's transconductance at
        ``iload_min`` in A/V.
    :param gm_pass_heavy: its transconductance at ``iload_max`` in A/V.
    :param zero_ratio: how far below the light-load crossover the zero sits.
    :param esr_zero_fraction: the heavy-load crossover as a fraction of the
        ESR zero.
    :returns: ``(R in Ω, C in F)``.
    """
    def crossover_per_gain(gm_pass: float) -> float:
        """The loop's crossover in Hz for each V/V of flat amplifier gain.

        :param gm_pass: the pass device's transconductance in A/V.
        :returns: the crossover per unit of amplifier gain, in Hz.
        """
        return spec.feedback_ratio * gm_pass / (2.0 * math.pi * spec.cl)

    heavy, light = crossover_per_gain(gm_pass_heavy), crossover_per_gain(gm_pass_light)
    # K·heavy = √(gm2·gm1 / (K·C_mid·C_gate)) / (2π·ratio), solved for K.
    gain = (gm1 * gm2 / (c_mid * c_gate)) ** (1.0 / 3.0) / (
        2.0 * math.pi * STAGE_BANDWIDTH_RATIO * heavy) ** (2.0 / 3.0)
    if spec.esr > 0:
        esr_zero = 1.0 / (2.0 * math.pi * spec.esr * spec.cl)
        gain = min(gain, esr_zero_fraction * esr_zero / heavy)
    resistor = gain / gm1
    zero = gain * light / zero_ratio
    return resistor, 1.0 / (2.0 * math.pi * zero * resistor)


def compensates_pass_device(circuit: SynthesizedCircuit) -> bool:
    """Whether the LDO's compensation network sits across its pass device,
    from the pass gate to ``vout``: a capacitor-less LDO.

    :param circuit: the LDO circuit.
    :returns: ``True`` when a compensation device has a terminal on ``vout``.
    """
    return any(VOUT in d.terminals.values() for ref, d in circuit.devices
               if ref.endswith(f"_{COMPENSATION_SLOT}"))


def size_pass_compensation(spec: LdoSpec, gm_ea: float, c_gate: float,
                           gm_pass_light: float,
                           crossover_ratio: float = PASS_CROSSOVER_RATIO) -> tuple[float, float]:
    """The series resistor and the capacitor of the compensation across a
    capacitor-less LDO's pass device.

    The capacitor solves ``gm_ea·β/C = gm_pass·C / (ratio·(C_gate·cl +
    C·(C_gate + cl)))``: the crossover ``ratio`` times below the second pole
    at ``iload_min``.

    :param spec: the LDO spec: ``cl`` and the divider's ratio.
    :param gm_ea: the error amplifier's transconductance, from the feedback
        input to the pass gate, in A/V.
    :param c_gate: the capacitance on the pass gate in F.
    :param gm_pass_light: the pass device's transconductance at
        ``iload_min`` in A/V.
    :param crossover_ratio: how far below the second pole the crossover sits.
    :returns: ``(R in Ω, C in F)``.
    """
    drive = crossover_ratio * gm_ea * spec.feedback_ratio
    linear, constant = drive * (c_gate + spec.cl), drive * c_gate * spec.cl
    capacitor = (linear + math.sqrt(linear ** 2 + 4.0 * gm_pass_light * constant)) \
        / (2.0 * gm_pass_light)
    return 1.0 / gm_pass_light, capacitor
