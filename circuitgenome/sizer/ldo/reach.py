"""How high a resistor-loaded error amplifier can lift its output.

A resistor load turns current into voltage: the error amplifier's output can
rise only as far as the current its input pair steers into the load allows.
The rules give that current as the tail's, but the tail delivers it only
with room to spare.  When the pair steers its current to one side, the
pair's ``Vgs`` grows and the tail node moves: a current-source tail is left
with less than its saturation voltage, a resistor tail with less voltage
across it.  On sky130, at a 0.9 V reference and a 1.8 V supply, such an
error amplifier lifts the pass gate to 1.05 V of the 1.52 V that turns the
pass device down at light load, and the output rises out of regulation
(#476).

:func:`resistor_load_reach` finds the highest level the output settles at
from the error amplifier's own devices: it holds the supply, ``vref`` and
the bias pin, sweeps the feedback input from ground to the most the divider
can hand it, ``β·vdd``, and settles the circuit at each step on the I–V
table (:class:`~circuitgenome.sizer.network.transient.Network`).  The pass
device, the divider and any compensation network are left out: at DC the
pass gate draws no current, ``fb`` is held, and a compensation capacitor
passes none.
"""
from __future__ import annotations

from functools import cache

import numpy as np

from circuitgenome.synthesizer.models import SynthesizedCircuit

from ..devices.iv_table import IvTable
from ..models import TechParams, TransistorSizing
from ..network.transient import Network
from .buffer import EA_OUTPUT
from .loop import FB, GATE, VREF
from .models import LdoSpec
from .pass_device import pass_device

#: How many feedback levels the sweep settles the error amplifier at.
FB_POINTS = 25
#: The first time step of a settling, in s, how much each step grows it,
#: the longest step, and the most steps a settling takes.
STEP_S, STEP_GROWTH, STEP_MAX_S, MAX_STEPS = 1e-9, 1.5, 1e-3, 300
#: How far, in V, no node may move in a step for the circuit to have settled.
SETTLED_V = 1e-7


@cache
def _iv_table(path: str) -> IvTable:
    """The technology's I–V table, read once.

    :param path: the table's file.
    :returns: the table.
    """
    return IvTable(path)


def _settle(network: Network, driven: np.ndarray, start: np.ndarray) -> np.ndarray:
    """Step the network until no node moves any more.

    :param network: the circuit.
    :param driven: the driven nets' levels in V, held throughout.
    :param start: the nodes' levels to start from, in V.
    :returns: the nodes' settled levels in V.
    """
    x, step_s = start.copy(), STEP_S
    for _ in range(MAX_STEPS):
        moved = network.step(x, driven, driven, step_s).x
        settled = float(np.max(np.abs(moved - x))) < SETTLED_V
        x, step_s = moved, min(step_s * STEP_GROWTH, STEP_MAX_S)
        if settled:
            break
    return x


def resistor_load_reach(circuit: SynthesizedCircuit,
                        transistors: dict[str, TransistorSizing],
                        resistors: dict[str, float], spec: LdoSpec,
                        tech: TechParams) -> float | None:
    """The highest level a resistor-loaded error amplifier settles its output
    at, in front of a PMOS pass device.

    :param circuit: the LDO circuit.
    :param transistors: every MOSFET's sizing.
    :param resistors: every resistor's value in Ω by ref.
    :param spec: the LDO spec.
    :param tech: the technology; it needs an I–V table.
    :returns: the level in V; ``None`` when the check does not apply: no
        I–V table, an NMOS pass device (its output follows the gate, which
        a held ``fb`` would ignore), or an output with no load resistor on it.
    """
    pass_dev = pass_device(circuit)
    devices = [d for _, d in circuit.devices]
    output = EA_OUTPUT if any(EA_OUTPUT in d.terminals.values() for d in devices) else GATE
    has_load_resistor = any(d.type == "resistor" and d.ref.endswith("_load")
                            and output in d.terminals.values() for d in devices)
    if not getattr(tech, "iv_table", None) or pass_dev.type != "pmos" or not has_load_resistor:
        return None
    kept = [(ref, d) for ref, d in circuit.devices
            if ref != pass_dev.ref and not ref.endswith(("_feedback_network", "_compensation"))
            and d.type in ("nmos", "pmos", "resistor")]
    nets = {net for _, d in kept for net in d.terminals.values()}
    reference = next(s for ref, s in transistors.items() if ref.startswith("mnref"))
    held = {"vdd!": spec.ea_vdd, "gnd!": 0.0, VREF: spec.vref, "ibias": abs(reference.vgs_v)}
    driven = [net for net in ("vdd!", "gnd!", VREF, "ibias", FB)
              if net in nets or net in ("vdd!", "gnd!")]
    network = Network(kept, transistors, resistors, tech, _iv_table(tech.iv_table), driven, {})
    x, highest = np.full(network.n_nodes, spec.ea_vdd / 2), -np.inf
    for fb in np.linspace(0.0, spec.feedback_ratio * spec.vdd, FB_POINTS):
        x = _settle(network, np.array([{**held, FB: fb}[net] for net in driven]), x)
        highest = max(highest, float(x[network.nodes.index(output)]))
    return highest
