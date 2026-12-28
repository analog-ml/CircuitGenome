"""The passives a plan fixes before geometry: load resistors and compensation
caps.

:func:`size_load_resistors` chooses each first-stage load resistor so its DC
drop biases the node it drives.  :func:`size_compensation_caps` hands the
planned cap values (:func:`~.requirements.compute_requirements`) to the
netlist's capacitor devices.
"""
from __future__ import annotations

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec
from ....models import TechParams

_RESISTOR_LOAD_OVERDRIVE = 0.15


def size_load_resistors(
    slot_resistors: dict[str, list[Device]], spec: SizingSpec, tech: TechParams,
    seed_v: dict[str, float] | None = None,
    single_stage: bool = False,
) -> dict[str, float]:
    """Size resistor-load devices so the first-stage output biases on.

    Each load resistor carries the input-pair branch current ``ibias/2``.  The
    value is chosen so the DC drop places the first-stage output node at a level
    that turns the driven device on:

    * resistor to **gnd** (PMOS-input loads): ``V_node`` = the NMOS driven
      device's turn-on gate voltage → ``R = V_node / (ibias/2)``.
    * resistor from **vdd** (NMOS-input loads): drop = the PMOS driven device's
      ``|Vgs|`` → ``R = drop / (ibias/2)``.

    ``seed_v`` supplies that turn-on voltage per polarity (``{"nmos": …,
    "pmos": …}``, magnitudes in V). The gm/Id path passes the driven signal
    device's ``Vgs`` read from the LUT (issue #158); when omitted (square-law path),
    it falls back to the analytical ``|vth| + Vov`` estimate.

    ``single_stage`` marks a load that drives no next stage: its node is the
    amplifier's own output, at :attr:`~.SizingSpec.vout_level` (the input
    common mode unless the spec sets it), so the drop is ``Vout − Vss`` (gnd)
    or ``Vdd − Vout`` (vdd) and ``seed_v`` is unused.  Any other drop leaves the output where the pair can only reach
    Vcm by steering most of its tail current to one side (issue #284).

    Only the ``load`` slot is sized; other resistor roles keep their netlist
    value.  Returns ``{ref: ohms}``.

    :param slot_resistors: FBR slot name -> resistors in that slot.
    :param spec: the spec, read for the bias current ``ibias`` in A, the
        supply rails and the output level in V.
    :param tech: the technology, read for ``vth`` when ``seed_v`` is not
        given.
    :param seed_v: the driven device's turn-on ``|Vgs|`` in V per polarity,
        or ``None`` for the ``|vth| + Vov`` estimate.
    :param single_stage: the load drives no next stage, so its node is the
        amplifier's output.
    :returns: ref -> resistance in Ω for every rail-referenced ``load``
        resistor; empty when ``ibias`` is not positive.
    """
    out: dict[str, float] = {}
    branch_i = spec.ibias / 2.0
    if branch_i <= 0:
        return out
    for r in slot_resistors.get("load", []):
        nets = [str(n).lower() for n in r.terminals.values()]
        if any("gnd" in n or n in ("0", "vss!") for n in nets):
            driven, rail_to_out = "nmos", spec.vout_level - spec.vss
        elif any("vdd" in n for n in nets):
            driven, rail_to_out = "pmos", spec.vdd - spec.vout_level
        else:
            continue  # not a rail-referenced load resistor
        if single_stage:
            v = rail_to_out
        elif seed_v:
            v = seed_v[driven]
        else:
            p = tech.nmos if driven == "nmos" else tech.pmos
            v = abs(p.vth) + _RESISTOR_LOAD_OVERDRIVE
        if v > 0:
            out[r.ref] = v / branch_i
    return out


def size_compensation_caps(
    slot_capacitors: dict[str, list[Device]],
    cc_pf: float | None,
    cc2_pf: float | None,
) -> dict[str, float]:
    """Assign the planned compensation caps to the netlist's capacitor devices.

    In a three-stage amplifier, every capacitor in a ``comp2*`` slot (i.e. one
    whose name starts with ``comp2``) gets ``cc2_pf``; when ``cc2_pf`` is not
    provided, ``cc_pf`` is used as a fallback.  Every capacitor in any other
    ``comp*`` slot gets ``cc_pf``.

    Returns ``{ref: farads}`` — empty when ``cc_pf`` is ``None``
    (uncompensated).

    :param slot_capacitors: FBR slot name -> capacitors in that slot.
    :param cc_pf: the outer compensation cap in pF, or ``None`` for an
        uncompensated circuit.
    :param cc2_pf: the inner compensation cap in pF, or ``None``.
    :returns: ref -> capacitance in F for every capacitor in a ``comp*``
        slot.
    """
    if cc_pf is None:
        return {}
    out: dict[str, float] = {}
    for slot, caps in slot_capacitors.items():
        if not slot.startswith("comp"):
            continue
        pf = cc2_pf if slot.startswith("comp2") and cc2_pf is not None else cc_pf
        for c in caps:
            out[c.ref] = pf * 1e-12
    return out
