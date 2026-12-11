"""The LDO's loop, written as nodal equations from its whole transistors.

Every MOSFET of the LDO -- error amplifier, bias generator and pass device --
enters :class:`~circuitgenome.sizer.network.nodal.Network` at its own bias
point, ``(gm, gds, gmb)`` read from the gm/Id table at the ``Vds``/``Vsb``
the quiescent node levels give it, with its capacitances: ``Cgs``, ``Cgd``
and ``Cdb``.  The device model has no ``Cgd``, so it is taken as
``Cgg − Cgs``, the gate capacitance the table measured less the channel's
share.  Every resistor enters at its value, and the output capacitor ``cl``
with its ``esr`` in series.  The load is an ideal current sink, so it adds
nothing to the small-signal network.  :func:`loop_readings` solves it at one
load current:

* **Loop gain and phase margin.**  The loop is opened at the error
  amplifier's ``fb`` input: the device gated by ``fb`` reads a held net
  instead, driven with 1 V, while the divider still loads the output.  The
  loop gain is minus the voltage that comes back on ``fb``: at DC, and swept
  over frequency for its 0 dB crossings
  (:mod:`~circuitgenome.sizer.network.frequency_response`).
* **Line regulation.**  The loop closed, ``vdd!`` driven with 1 V: the volts
  ``vout`` moves at DC.
* **Load regulation.**  The loop closed, 1 A drawn out of ``vout``: the volts
  it drops at DC, the output resistance.
* **The error amplifier's drive of its output node.**  The loop opened: the
  volts the node moves per volt on the opened input and per ampere drawn out
  of it, at DC, and the capacitance on it.  The node is the pass gate, or
  the follower's input behind a pass-gate buffer
  (:mod:`~circuitgenome.sizer.ldo.buffer`).  The load-step model reads them
  (:mod:`~circuitgenome.sizer.ldo.load_step`).

The quiescent levels are pinned at the rails, ``vref`` and ``fb`` (the loop
holds ``fb`` at ``vref``), ``vout``, the pass gate and, behind a buffer, the
follower's input one ``|Vgs|`` below it.
"""
from __future__ import annotations

import math

import numpy as np

from circuitgenome.synthesizer.models import Device, SynthesizedCircuit

from ..devices.device_model import SizedDevice, clamped_gm
from ..devices.gmid_model import GmIdModel
from ..models import TransistorSizing
from ..network.frequency_response import gain_sweep, zero_db_crossings
from ..network.nodal import Network, circuit_poles, has_rhp_pole
from ..network.node_levels import device_bias, estimate_node_levels
from ..network.rails import RAILS, rail_level
from .buffer import EA_OUTPUT, FOLLOWER_REF
from .models import LdoSpec

#: The LDO template's nets: the reference input, the feedback node, the
#: output and the pass gate.
VREF, FB, VOUT, GATE = "vref", "fb", "vout", "net_gate"

#: The held nets the readings drive: the error amplifier's opened input, the
#: test current drawn out of ``vout`` and the one drawn out of the error
#: amplifier's output node.
_OPENED_INPUT, _TEST_CURRENT, _EA_OUTPUT_CURRENT = "ea_in", "i_test", "i_ea_out"

#: The node between the output capacitor and its series resistance.
_CL_NODE = "cl_esr"

#: The value of a resistor the sizer left unsized: the netlist's placeholder.
PLACEHOLDER_OHMS = 1e3


def quiescent_levels(circuit: SynthesizedCircuit, model: GmIdModel,
                     sizing: dict[str, TransistorSizing],
                     resistor_ohms: dict[str, float], spec: LdoSpec,
                     gate_v: float) -> dict[str, float]:
    """The DC level of each net of the regulating LDO.

    :param circuit: the LDO circuit.
    :param model: the gm/Id model.
    :param sizing: every MOSFET's sizing, the pass device's at this load.
    :param resistor_ohms: every sized resistor's value by ref.
    :param spec: the LDO spec.
    :param gate_v: the pass gate's level at this load in V.
    :returns: net -> level in V for every net the estimate reaches
        (:func:`~circuitgenome.sizer.network.node_levels.estimate_node_levels`).
    """
    devices = [d for _, d in circuit.devices]
    pinned = {net: rail_level(net, spec.vdd, spec.vss) for net in RAILS}
    pinned.update({VREF: spec.vref, FB: spec.vref, VOUT: spec.vout, GATE: gate_v})
    if FOLLOWER_REF in sizing:
        pinned[EA_OUTPUT] = gate_v - abs(sizing[FOLLOWER_REF].vgs_v)
    return estimate_node_levels(
        [d for d in devices if d.type in ("nmos", "pmos")],
        [d for d in devices if d.type == "resistor"],
        resistor_ohms, sizing, model, pinned)


def _small_signal(devices: list[Device], model: GmIdModel,
                  sizing: dict[str, TransistorSizing],
                  levels: dict[str, float]) -> dict[str, tuple[float, ...]]:
    """``(gm, gds, gmb, Cgs, Cgd, Cdb)`` of every sized MOSFET at its own bias.

    :param devices: the LDO's devices.
    :param model: the gm/Id model.
    :param sizing: every MOSFET's sizing.
    :param levels: the quiescent node levels.
    :returns: device ref -> its conductances in A/V and capacitances in F.
    """
    params = {}
    for d in devices:
        s = sizing.get(d.ref)
        if d.type not in ("nmos", "pmos") or s is None:
            continue
        vds, vsb = device_bias(d, levels)
        sd = SizedDevice(model, d, s)
        gmb = sd.gmb(vsb or 0.0) if d.terminals.get("b") != d.terminals.get("s") else 0.0
        params[d.ref] = (clamped_gm(model, d.type, s), sd.gds(vds), gmb,
                         sd.cgs, max(sd.cgg - sd.cgs, 0.0), sd.cdb)
    return params


def _ea_output(devices: list[Device]) -> str:
    """The error amplifier's output net: the follower's input behind a
    pass-gate buffer, the pass gate itself without one.

    :param devices: the LDO's devices.
    :returns: the net's name.
    """
    buffered = any(d.ref == FOLLOWER_REF for d in devices)
    return EA_OUTPUT if buffered else GATE


def _network(devices: list[Device], params: dict, resistor_ohms: dict[str, float],
             spec: LdoSpec, opened: bool) -> Network:
    """The LDO's small-signal network.

    :param devices: the LDO's devices.
    :param params: :func:`_small_signal` by MOSFET ref.
    :param resistor_ohms: resistor values by ref; one missing is
        :data:`PLACEHOLDER_OHMS`.
    :param spec: the LDO spec, for ``cl`` and ``esr``.
    :param opened: open the loop at the error amplifier's ``fb`` input.
    :returns: the network; the rails, ``vref`` and the three test nets are
        held.
    """
    held = set(RAILS) | {VREF, _OPENED_INPUT, _TEST_CURRENT, _EA_OUTPUT_CURRENT}
    net = Network()
    for name in sorted({n for d in devices for n in d.terminals.values()} - held):
        net.node(name)
    for d in devices:
        t = d.terminals
        if d.ref in params:
            gm, gds, gmb, cgs, cgd, cdb = params[d.ref]
            gate = _OPENED_INPUT if opened and t.get("g") == FB else t.get("g")
            net.mosfet(t.get("d"), gate, t.get("s"), gm, gds, b=t.get("b"), gmb=gmb)
            net.cap(gate, t.get("s"), cgs)
            net.cap(gate, t.get("d"), cgd)
            net.cap(t.get("d"), t.get("b"), cdb)
        elif d.type == "resistor":
            net.conductance(t.get("t1"), t.get("t2"),
                            1.0 / resistor_ohms.get(d.ref, PLACEHOLDER_OHMS))
    if spec.esr > 0:
        net.node(_CL_NODE)
        net.conductance(VOUT, _CL_NODE, 1.0 / spec.esr)
        net.cap(_CL_NODE, None, spec.cl)
    else:
        net.cap(VOUT, None, spec.cl)
    net.vccs(VOUT, _TEST_CURRENT, 1.0)
    net.vccs(_ea_output(devices), _EA_OUTPUT_CURRENT, 1.0)
    return net


def _phase_margin(net: Network, loop_gain: float) -> tuple[float | None, float | None]:
    """The opened loop's phase margin and crossover.

    :param net: the opened network.
    :param loop_gain: its DC loop gain, which places the sweep's nominal
        crossover at ``loop_gain`` times the slowest pole.
    :returns: ``(phase margin in °, crossover in Hz)``: the worst margin over
        every 0 dB crossing and the first crossing; ``0.0`` for the margin
        with a right-half-plane pole; ``None`` for both when the gain never
        reaches 0 dB.
    """
    G, C, b = net.matrices(({_OPENED_INPUT: 1.0},))
    b, out = b[:, 0], net.named[FB]
    poles = circuit_poles(G, C)
    slowest = min((abs(p) for p in poles if abs(p) > 0), default=1.0)
    sweep = gain_sweep(G, C, b, out, poles, loop_gain * slowest)
    crossings = zero_db_crossings(G, C, b, out, sweep)
    if not crossings:
        return (0.0 if has_rhp_pole(poles) else None), None
    margin = 0.0 if has_rhp_pole(poles) else min(pm for _w, pm in crossings)
    return margin, crossings[0][0] / (2.0 * math.pi)


def loop_readings(circuit: SynthesizedCircuit, model: GmIdModel,
                  sizing: dict[str, TransistorSizing], resistor_ohms: dict[str, float],
                  spec: LdoSpec, gate_v: float) -> dict[str, float | None]:
    """The loop's readings at one load.

    :param circuit: the LDO circuit.
    :param model: the gm/Id model.
    :param sizing: every MOSFET's sizing, the pass device's at this load.
    :param resistor_ohms: every sized resistor's value by ref.
    :param spec: the LDO spec.
    :param gate_v: the pass gate's level at this load in V.
    :returns: ``loop_gain`` (V/V at DC, positive for negative feedback),
        ``phase_margin_deg`` and ``crossover_hz`` (:func:`_phase_margin`),
        ``line_v_per_v`` (``|Δvout/Δvdd|``), ``zout_ohm``
        (``|Δvout/Δiload|``), and the error amplifier's drive of its output
        node: ``ea_gm`` (A/V from its opened input to the node),
        ``ea_out_ohm`` (the resistance at the node) and ``ea_out_cap_f`` (the
        capacitance on it); each ``None`` when its network is singular or it
        cannot be read.
    """
    devices = [d for _, d in circuit.devices]
    levels = quiescent_levels(circuit, model, sizing, resistor_ohms, spec, gate_v)
    params = _small_signal(devices, model, sizing, levels)
    out: dict[str, float | None] = dict.fromkeys(
        ("loop_gain", "phase_margin_deg", "crossover_hz", "line_v_per_v", "zout_ohm",
         "ea_gm", "ea_out_ohm", "ea_out_cap_f"))
    try:
        opened = _network(devices, params, resistor_ohms, spec, opened=True)
        solved = opened.solve(({_OPENED_INPUT: 1.0}, {_EA_OUTPUT_CURRENT: 1.0}))
        out["loop_gain"] = -float(solved[opened.named[FB], 0])
        node = opened.named[_ea_output(devices)]
        out["ea_out_ohm"] = abs(float(solved[node, 1]))
        out["ea_gm"] = abs(float(solved[node, 0])) / out["ea_out_ohm"]
        out["ea_out_cap_f"] = float(opened.matrices()[1][node, node])
        if out["loop_gain"] > 0:
            out["phase_margin_deg"], out["crossover_hz"] = _phase_margin(
                opened, out["loop_gain"])
    except np.linalg.LinAlgError:
        pass
    try:
        closed = _network(devices, params, resistor_ohms, spec, opened=False)
        line, zout = closed.solve(({"vdd!": 1.0}, {_TEST_CURRENT: 1.0}))[closed.named[VOUT]]
        out["line_v_per_v"], out["zout_ohm"] = abs(float(line)), abs(float(zout))
    except np.linalg.LinAlgError:
        pass
    return out


def to_db(gain: float | None) -> float | None:
    """A gain in dB, ``None`` for a gain that is missing or not positive.

    :param gain: the gain in V/V.
    :returns: ``20·log10(gain)``.
    """
    return 20.0 * math.log10(gain) if gain is not None and gain > 0 else None
