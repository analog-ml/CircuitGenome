"""The LDO's loop, written as nodal equations from its whole transistors.

Every MOSFET of the LDO -- error amplifier, bias generator and pass device --
enters :class:`~circuitgenome.sizer.network.nodal.Network` at its own bias
point, ``(gm, gds, gmb)`` read from the gm/Id table at the ``Vds``/``Vsb``
the quiescent node levels give it; every resistor enters at its value.  The
load is an ideal current sink, so it adds nothing to the small-signal
network.  :func:`dc_readings` solves it at DC at one load current:

* **Loop gain.**  The loop is opened at the error amplifier's ``fb`` input:
  the device gated by ``fb`` reads a held net instead, which is driven with
  1 V, while the divider still loads the output.  The loop gain is minus the
  voltage that comes back on ``fb``.
* **Line regulation.**  The loop closed, ``vdd!`` driven with 1 V: the volts
  ``vout`` moves.
* **Load regulation.**  The loop closed, 1 A drawn out of ``vout``: the volts
  it drops, the output resistance.

The quiescent levels are pinned at the rails, ``vref`` and ``fb`` (the loop
holds ``fb`` at ``vref``), ``vout`` and the pass gate.
"""
from __future__ import annotations

import math

import numpy as np

from circuitgenome.synthesizer.models import Device, SynthesizedCircuit

from ..devices.device_model import SizedDevice, clamped_gm
from ..devices.gmid_model import GmIdModel
from ..models import TransistorSizing
from ..network.nodal import Network
from ..network.node_levels import device_bias, estimate_node_levels
from ..network.rails import RAILS, rail_level
from .models import LdoSpec

#: The LDO template's nets: the reference input, the feedback node, the
#: output and the pass gate.
VREF, FB, VOUT, GATE = "vref", "fb", "vout", "net_gate"

#: The held nets the readings drive: the error amplifier's opened input and
#: the test current drawn out of ``vout``.
_OPENED_INPUT, _TEST_CURRENT = "ea_in", "i_test"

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
    return estimate_node_levels(
        [d for d in devices if d.type in ("nmos", "pmos")],
        [d for d in devices if d.type == "resistor"],
        resistor_ohms, sizing, model, pinned)


def _small_signal(devices: list[Device], model: GmIdModel,
                  sizing: dict[str, TransistorSizing],
                  levels: dict[str, float]) -> dict[str, tuple[float, float, float]]:
    """``(gm, gds, gmb)`` in A/V of every sized MOSFET at its own bias.

    :param devices: the LDO's devices.
    :param model: the gm/Id model.
    :param sizing: every MOSFET's sizing.
    :param levels: the quiescent node levels.
    :returns: device ref -> ``(gm, gds, gmb)``.
    """
    params = {}
    for d in devices:
        s = sizing.get(d.ref)
        if d.type not in ("nmos", "pmos") or s is None:
            continue
        vds, vsb = device_bias(d, levels)
        sd = SizedDevice(model, d, s)
        gmb = sd.gmb(vsb or 0.0) if d.terminals.get("b") != d.terminals.get("s") else 0.0
        params[d.ref] = (clamped_gm(model, d.type, s), sd.gds(vds), gmb)
    return params


def _network(devices: list[Device], params: dict, resistor_ohms: dict[str, float],
             opened: bool) -> Network:
    """The LDO's small-signal network at DC.

    :param devices: the LDO's devices.
    :param params: ``(gm, gds, gmb)`` by MOSFET ref.
    :param resistor_ohms: resistor values by ref; one missing is
        :data:`PLACEHOLDER_OHMS`.
    :param opened: open the loop at the error amplifier's ``fb`` input.
    :returns: the network; the rails, ``vref`` and the two test nets are held.
    """
    held = set(RAILS) | {VREF, _OPENED_INPUT, _TEST_CURRENT}
    net = Network()
    for name in sorted({n for d in devices for n in d.terminals.values()} - held):
        net.node(name)
    for d in devices:
        t = d.terminals
        if d.ref in params:
            gm, gds, gmb = params[d.ref]
            gate = _OPENED_INPUT if opened and t.get("g") == FB else t.get("g")
            net.mosfet(t.get("d"), gate, t.get("s"), gm, gds, b=t.get("b"), gmb=gmb)
        elif d.type == "resistor":
            net.conductance(t.get("t1"), t.get("t2"),
                            1.0 / resistor_ohms.get(d.ref, PLACEHOLDER_OHMS))
    net.vccs(VOUT, _TEST_CURRENT, 1.0)
    return net


def dc_readings(circuit: SynthesizedCircuit, model: GmIdModel,
                sizing: dict[str, TransistorSizing], resistor_ohms: dict[str, float],
                spec: LdoSpec, gate_v: float) -> dict[str, float | None]:
    """The loop's DC readings at one load.

    :param circuit: the LDO circuit.
    :param model: the gm/Id model.
    :param sizing: every MOSFET's sizing, the pass device's at this load.
    :param resistor_ohms: every sized resistor's value by ref.
    :param spec: the LDO spec.
    :param gate_v: the pass gate's level at this load in V.
    :returns: ``loop_gain`` (V/V, positive for negative feedback),
        ``line_v_per_v`` (``|Δvout/Δvdd|``) and ``zout_ohm`` (``|Δvout/Δiload|``);
        each ``None`` when its network is singular.
    """
    devices = [d for _, d in circuit.devices]
    levels = quiescent_levels(circuit, model, sizing, resistor_ohms, spec, gate_v)
    params = _small_signal(devices, model, sizing, levels)
    out: dict[str, float | None] = {"loop_gain": None, "line_v_per_v": None,
                                    "zout_ohm": None}
    try:
        opened = _network(devices, params, resistor_ohms, opened=True)
        out["loop_gain"] = -float(opened.solve(({_OPENED_INPUT: 1.0},))[opened.named[FB], 0])
    except np.linalg.LinAlgError:
        pass
    try:
        closed = _network(devices, params, resistor_ohms, opened=False)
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
