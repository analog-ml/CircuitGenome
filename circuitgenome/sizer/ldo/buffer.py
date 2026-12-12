"""The pass-gate buffer: a source follower between the error amplifier and
the pass device's gate (``ldo_one_stage_ea_buffered``, issue #397).

Without a buffer the error amplifier's output drives the pass device's large
gate capacitance directly.  An amplifier with a high output resistance (a
cascode load) then makes a slow pole there, close to the loop's dominant one
at the output capacitor, and the loop has almost no phase margin.  The
follower drives the gate from its own low output resistance, ``1/gm``, so
the amplifier's output sees only the follower's small gate.

The follower is a PMOS, as the pass device is: its input sits one ``|Vgs|``
*below* the pass gate, which an error amplifier's output can reach.  Its
rules:

- **Current.**  The follower runs at :data:`BUFFER_CURRENT_RATIO` times the
  error amplifier's bias current.  More current makes the follower faster
  but also larger, and its own gate then loads the amplifier's output; on
  the GF180 benchmark the phase margin peaks between a half and one times
  the bias current.
- **Follower.**  gm/Id :data:`FOLLOWER_GM_ID` at the minimum length: moderate
  inversion, where its ``|Vgs|`` still leaves the amplifier's output above
  its lower limit when the pass device is fully on.
- **Bias.**  The follower's current source mirrors a leg of the bias
  generator that carries the bias current: the leg's NMOS copies the
  generator's reference device, its PMOS diode is sized as a current source,
  and the follower's current source is that diode scaled by the ratio.

:func:`size_follower` is called before the error amplifier is sized, since
the amplifier's spec depends on the follower's gate capacitance and
``|Vgs|``; :func:`size_buffer_bias` after it, since the leg copies the
amplifier's reference device.
"""
from __future__ import annotations

from dataclasses import replace

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.device_model import CURRENT_SOURCE, sized_transistor
from ..devices.gmid_model import GmIdModel
from ..models import TransistorSizing

#: The follower and its current source, in the ``output_stage`` slot.
FOLLOWER_REF, SOURCE_REF = "mp1_output_stage", "mp2_output_stage"
#: The bias generator's leg for the follower's current source: the NMOS that
#: copies the reference and the PMOS diode it draws through.
LEG_MIRROR_REF, LEG_DIODE_REF = "mn6_bias_gen", "mp6_bias_gen"
#: The bias generator's reference device, which carries the bias current.
REFERENCE_REF = "mnref_bias_gen"
#: The error amplifier's output net behind a buffer: the follower's input.
EA_OUTPUT = "net_ampout"

#: The follower's gm/Id in 1/V.
FOLLOWER_GM_ID = 15.0
#: The follower's current as a multiple of the error amplifier's bias current.
BUFFER_CURRENT_RATIO = 0.5


def has_buffer(circuit: SynthesizedCircuit) -> bool:
    """Whether the LDO has a follower between its error amplifier and its
    pass gate.

    :param circuit: an LDO circuit.
    :returns: ``True`` for a buffered template's circuit.
    """
    return any(ref == FOLLOWER_REF for ref, _ in circuit.devices)


def size_follower(model: GmIdModel, ibias: float, gm_id: float = FOLLOWER_GM_ID,
                  current_ratio: float = BUFFER_CURRENT_RATIO) -> TransistorSizing:
    """Size the follower for an error-amplifier bias current.

    :param model: the gm/Id model.
    :param ibias: the error amplifier's bias current in A.
    :param gm_id: the follower's gm/Id in 1/V.
    :param current_ratio: the follower's current as a multiple of ``ibias``.
    :returns: the follower's sizing, at ``current_ratio`` times ``ibias`` and
        gm/Id ``gm_id``.
    """
    tech = model.tech
    l_um = tech.length.snap(tech.length.min)
    current = current_ratio * ibias
    geom = model.geometry_for("pmos", current, CURRENT_SOURCE, gm_id=gm_id,
                              l_um=l_um)
    return sized_transistor(model, FOLLOWER_REF, "pmos", tech.width.snap_total(geom.w_um),
                            l_um, current)


def size_buffer_bias(model: GmIdModel, reference: TransistorSizing, ibias: float,
                     current_ratio: float = BUFFER_CURRENT_RATIO,
                     ) -> dict[str, TransistorSizing]:
    """Size the follower's current source and the bias leg it mirrors.

    :param model: the gm/Id model.
    :param reference: the bias generator's reference device as the op-amp
        sizer sized it; the leg's NMOS is a copy.
    :param ibias: the error amplifier's bias current in A, which the leg
        carries.
    :param current_ratio: the follower's current as a multiple of ``ibias``.
    :returns: ref -> sizing for the leg's two devices and the current source.
    """
    tech = model.tech
    geom = model.geometry_for("pmos", ibias, CURRENT_SOURCE)
    diode = sized_transistor(model, LEG_DIODE_REF, "pmos",
                             tech.width.snap_total(geom.w_um), geom.l_um, ibias)
    source = sized_transistor(model, SOURCE_REF, "pmos",
                              tech.width.snap_total(current_ratio * diode.w_um),
                              diode.l_um, current_ratio * ibias)
    return {LEG_MIRROR_REF: replace(reference, ref=LEG_MIRROR_REF),
            LEG_DIODE_REF: diode, SOURCE_REF: source}


def buffer_current(ibias: float, current_ratio: float = BUFFER_CURRENT_RATIO) -> float:
    """What the buffer adds to the quiescent current: its bias leg and the
    follower's branch.

    :param ibias: the error amplifier's bias current in A.
    :param current_ratio: the follower's current as a multiple of ``ibias``.
    :returns: the current in A.
    """
    return (1.0 + current_ratio) * ibias
