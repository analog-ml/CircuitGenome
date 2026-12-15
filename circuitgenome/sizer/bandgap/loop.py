"""The bandgap's loop, written as nodal equations from its whole
transistors.

Every MOSFET of the bandgap (op-amp, bias generator and current sources)
enters :class:`~circuitgenome.sizer.network.nodal.Network` at its own bias
point with its capacitances, and every resistor at its value
(:mod:`~circuitgenome.sizer.network.small_signal`).  A diode-connected PNP
enters as the resistance it shows to a small change of its current
(:func:`pnp_resistance`).  The load capacitor ``cl`` is on the output.
:func:`loop_readings` solves it:

* **Loop gain and phase margin.**  The loop is opened at the current
  sources' gate: the three sources read a held net instead, driven with
  1 V, and their gates' capacitance stays on the op-amp's output as a
  capacitor to ground.  The loop gain is minus the voltage that comes back
  on the gate: at DC, and swept over frequency for its 0 dB crossings
  (:func:`~circuitgenome.sizer.network.frequency_response.worst_phase_margin`).
  It is the one place where the loop is a single path: from the gate it
  splits into the two core branches and returns through both op-amp inputs.
* **Line regulation.**  The loop closed, the supply driven with 1 V: the
  volts the output moves at DC.

The quiescent levels are pinned at the rails, the two core nodes (one PNP's
voltage), the output and the current sources' gate.
"""
from __future__ import annotations

import numpy as np

from circuitgenome.synthesizer.models import Device, SynthesizedCircuit

from ..devices.bjt_table import BjtTable
from ..devices.gmid_model import GmIdModel
from ..models import TransistorSizing
from ..network.frequency_response import worst_phase_margin
from ..network.nodal import Network
from ..network.node_levels import estimate_node_levels
from ..network.rails import RAILS, rail_level
from ..network.small_signal import small_signal_params, stamp_devices
from .models import BandgapSpec

#: The bandgap template's nets: the node on the single PNP, the node on the
#: resistor over the PNP group, the current sources' gate and the output.
UNIT, GROUP, GATE, VREF = "net_unit", "net_group", "net_gate", "vref"
#: The supply's net.
SUPPLY = "vdd!"

#: The held net the opened current sources read.
_OPENED_GATE = "sources_gate"
#: The step, as a fraction of the current, a PNP's resistance is read over.
_CURRENT_STEP = 0.02


def pnp_resistance(table: BjtTable, current_a: float, temp_c: float, count: int = 1) -> float:
    """The resistance diode-connected PNPs show to a small change of current.

    :param table: the unit PNP's table.
    :param current_a: the total emitter current in A.
    :param temp_c: the temperature in °C.
    :param count: how many unit devices share the current.
    :returns: the slope of the voltage over the current, in Ω: close to
        ``kT/q`` over the current, whatever the count.
    """
    low, high = current_a * (1.0 - _CURRENT_STEP), current_a * (1.0 + _CURRENT_STEP)
    return (table.veb(high, temp_c, count) - table.veb(low, temp_c, count)) / (high - low)


def quiescent_levels(circuit: SynthesizedCircuit, model: GmIdModel,
                     sizing: dict[str, TransistorSizing], resistor_ohms: dict[str, float],
                     spec: BandgapSpec, levels: dict[str, float]) -> dict[str, float]:
    """The DC level of each net of the regulating bandgap.

    :param circuit: the bandgap circuit.
    :param model: the gm/Id model.
    :param sizing: every MOSFET's sizing.
    :param resistor_ohms: every sized resistor's value by ref.
    :param spec: the bandgap spec.
    :param levels: the levels of :data:`UNIT`, :data:`GROUP`, :data:`GATE`
        and :data:`VREF` in V.
    :returns: net -> level in V for every net the estimate reaches
        (:func:`~circuitgenome.sizer.network.node_levels.estimate_node_levels`).
    """
    devices = [d for _, d in circuit.devices]
    pinned = {net: rail_level(net, spec.vdd, spec.vss) for net in RAILS}
    pinned.update(levels)
    return estimate_node_levels(
        [d for d in devices if d.type in ("nmos", "pmos")],
        [d for d in devices if d.type == "resistor"],
        resistor_ohms, sizing, model, pinned)


def _network(devices: list[Device], params: dict, resistor_ohms: dict[str, float],
             capacitor_f: dict[str, float], pnp_ohms: dict[str, float], spec: BandgapSpec,
             opened: bool) -> Network:
    """The bandgap's small-signal network.

    :param devices: the bandgap's devices.
    :param params: :func:`~circuitgenome.sizer.network.small_signal.small_signal_params`
        by MOSFET ref.
    :param resistor_ohms: resistor values by ref.
    :param capacitor_f: capacitor values by ref.
    :param pnp_ohms: each PNP's small-signal resistance by ref.
    :param spec: the bandgap spec, for ``cl``.
    :param opened: open the loop at the current sources' gate.
    :returns: the network; the rails and the opened gate's net are held.
    """
    held = set(RAILS) | {_OPENED_GATE}
    net = Network()
    for name in sorted({n for d in devices for n in d.terminals.values()} - held):
        net.node(name)
    stamp_devices(net, devices, params, resistor_ohms, capacitor_f,
                  gate_nets={GATE: _OPENED_GATE} if opened else None)
    for d in devices:
        if d.type == "pnp":
            net.conductance(d.terminals["e"], d.terminals["b"], 1.0 / pnp_ohms[d.ref])
    net.cap(VREF, None, spec.cl)
    if opened:
        gates = sum(params[d.ref][3] + params[d.ref][4] for d in devices
                    if d.terminals.get("g") == GATE and d.ref in params)
        net.cap(GATE, None, gates)
    return net


def loop_readings(circuit: SynthesizedCircuit, model: GmIdModel,
                  sizing: dict[str, TransistorSizing], resistor_ohms: dict[str, float],
                  capacitor_f: dict[str, float], pnp_ohms: dict[str, float],
                  spec: BandgapSpec, levels: dict[str, float]) -> dict[str, float | None]:
    """The loop's readings at the working point.

    :param circuit: the bandgap circuit.
    :param model: the gm/Id model.
    :param sizing: every MOSFET's sizing.
    :param resistor_ohms: every sized resistor's value by ref.
    :param capacitor_f: every sized capacitor's value by ref.
    :param pnp_ohms: each PNP's small-signal resistance by ref
        (:func:`pnp_resistance`).
    :param spec: the bandgap spec.
    :param levels: the levels of :data:`UNIT`, :data:`GROUP`, :data:`GATE`
        and :data:`VREF` in V.
    :returns: ``loop_gain`` (V/V at DC, positive for negative feedback),
        ``phase_margin_deg`` and ``crossover_hz``
        (:func:`~circuitgenome.sizer.network.frequency_response.worst_phase_margin`),
        and ``line_v_per_v`` (``|Δvref/Δvdd|``); each ``None`` when its
        network is singular or it cannot be read.
    """
    devices = [d for _, d in circuit.devices]
    params = small_signal_params(
        devices, model, sizing,
        quiescent_levels(circuit, model, sizing, resistor_ohms, spec, levels))
    out: dict[str, float | None] = dict.fromkeys(
        ("loop_gain", "phase_margin_deg", "crossover_hz", "line_v_per_v"))
    try:
        opened = _network(devices, params, resistor_ohms, capacitor_f, pnp_ohms, spec,
                          opened=True)
        G, C, b = opened.matrices(({_OPENED_GATE: 1.0},))
        out["loop_gain"] = -float(np.linalg.solve(G, b[:, 0])[opened.named[GATE]])
        if out["loop_gain"] > 0:
            out["phase_margin_deg"], out["crossover_hz"] = worst_phase_margin(
                G, C, b[:, 0], opened.named[GATE], out["loop_gain"])
    except np.linalg.LinAlgError:
        pass
    try:
        closed = _network(devices, params, resistor_ohms, capacitor_f, pnp_ohms, spec,
                          opened=False)
        out["line_v_per_v"] = abs(float(
            closed.solve(({SUPPLY: 1.0},))[closed.named[VREF], 0]))
    except np.linalg.LinAlgError:
        pass
    return out
