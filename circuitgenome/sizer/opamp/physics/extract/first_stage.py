"""The op-amp's first stage, as the general walks read it.

The output-resistance walk (:mod:`~circuitgenome.sizer.network.rout`) and
the node-level estimate (:mod:`~circuitgenome.sizer.network.node_levels`)
work on any circuit.  What they need from an op-amp is set up here: the
levels fixed from outside (:func:`quiescent_pins`), the input pair's
degeneration (:func:`source_degeneration_r`), and how a walk over the first
stage reads the circuit (:func:`first_stage_walk`).
"""
from __future__ import annotations

from circuitgenome.synthesizer.models import Device

from ....devices.device_model import DeviceModel
from ....models import TransistorSizing
from ....network.node_levels import estimate_node_levels
from ....network.rails import RAILS
from ...models import SizingSpec
from ..structure.circuit_view import CircuitView


def quiescent_pins(view: CircuitView, spec: SizingSpec) -> dict[str, float]:
    """The levels fixed from outside the circuit: every rail net at its
    supply, and the input pair's gates at the input common mode.

    :param view: the circuit, by slot.
    :param spec: the spec, read for the rails and the input common mode.
    :returns: net -> level in V, as a new dict the caller may add to before
        handing it to
        :func:`~circuitgenome.sizer.network.node_levels.estimate_node_levels`
        as ``pinned``.
    """
    pinned = {net: spec.rail_v(net) for net in RAILS}
    pinned.update({d.terminals.get("g"): spec.vcm
                   for d in view.slot_transistors.get("input_pair", [])})
    return pinned


def source_degeneration_r(ip_devs: list[Device], ip_resistors: list[Device],
                           resistor_ohms: dict[str, float]) -> dict[str, float]:
    """``{input-pair source net: series R (Ω) down to the tail}``.

    Only degeneration resistors that were actually *sized* count: the
    synthesizer emits every resistor at a 1 kΩ placeholder, and
    :func:`~circuitgenome.sizer.opamp.gmid.size.resistors.size_resistors` leaves that
    placeholder alone when the intent asks for no degeneration, so an unsized
    r1/r2 must not boost anything.

    :param ip_devs: the input pair's devices.
    :param ip_resistors: the resistors of the ``input_pair`` slot.
    :param resistor_ohms: sized resistor values by ref.
    :returns: source net -> resistance in Ω, for each sized resistor that
        touches one of the pair's source nets.
    """
    sources = {d.terminals.get("s") for d in ip_devs}
    out: dict[str, float] = {}
    for r in ip_resistors:
        ohms = resistor_ohms.get(r.ref, 0.0)
        if ohms <= 0.0:
            continue
        for net in (r.terminals.get("t1"), r.terminals.get("t2")):
            if net and net in sources:
                out[net] = ohms
    return out


def first_stage_walk(
    view: CircuitView, sizing: dict[str, TransistorSizing], model: DeviceModel,
    spec: SizingSpec, resistor_ohms: dict[str, float], bias_aware: bool,
) -> tuple[frozenset[str], dict[str, float], dict[str, float]]:
    """How a walk over the first stage reads the circuit: the ``stop``,
    ``degen`` and ``levels`` of
    :func:`~circuitgenome.sizer.network.rout.node_rout`.

    The input pair's source is treated as an AC ground, so the pair
    contributes ``ro`` rather than a tail-degenerated cascode -- or
    ``ro·(1+gm·R)`` when it reaches that ground through a degeneration
    resistor (:func:`source_degeneration_r`, issue #226).

    ``bias_aware`` adds the quiescent level of each net
    (:func:`~.node_levels.estimate_node_levels`), from the rails and the
    input common mode on the pair's gates, so each device is read at its own
    ``Vds`` and ``Vsb`` (issue #273).  The amplifier output is deliberately
    left unpinned: a device draining onto it reads at the table's own Vdd/2,
    which on a cascode leans to the safe, over-predicting side.

    :param view: the circuit, by slot.
    :param sizing: ref -> the device's solved sizing.
    :param model: the device model.
    :param spec: the spec, read for the rail voltages and the input common
        mode.
    :param resistor_ohms: sized resistor values by ref.
    :param bias_aware: estimate the levels; ``False`` keeps the single-point
        read.
    :returns: ``(stop, degen, levels)``: the nets treated as AC ground, net
        -> series resistance in Ω down to that ground, and net -> level in V
        (empty without ``bias_aware``).
    """
    ip_devs = view.slot_transistors.get("input_pair", [])
    tail_net = ip_devs[0].terminals.get("s") if ip_devs else None
    stop = frozenset({tail_net}) if tail_net else frozenset()
    degen = source_degeneration_r(
        ip_devs, view.slot_resistors.get("input_pair", []), resistor_ohms)
    if not bias_aware:
        return stop, degen, {}
    return stop, degen, estimate_node_levels(
        view.mosfets, view.resistors, resistor_ohms, sizing, model,
        quiescent_pins(view, spec))
