"""A sized circuit as a small-signal network, from its whole transistors.

Every MOSFET enters :class:`~.nodal.Network` at its own bias point:
``(gm, gds, gmb)`` read from the gm/Id table at the ``Vds``/``Vsb`` the
quiescent node levels give it (:func:`small_signal_params`), with its
capacitances ``Cgs``, ``Cgd`` and ``Cdb``.  ``Cgs`` and ``Cgd`` are the
table's AC-measured gate capacitances, overlaps included
(:meth:`~circuitgenome.sizer.devices.gmid_model.GmIdModel.gate_caps`).  Every
resistor and every sized capacitor enters at its value
(:func:`stamp_devices`).

A circuit type's own model names the nodes, adds what is outside the circuit
(a load capacitor, a test current) and reads the network: the LDO's loop
(:mod:`circuitgenome.sizer.ldo.loop`) is one.
"""
from __future__ import annotations

from circuitgenome.synthesizer.models import Device

from ..devices.device_model import SizedDevice, clamped_gm
from ..devices.gmid_model import GmIdModel
from ..models import TransistorSizing
from .nodal import Network
from .node_levels import device_bias

#: The value of a resistor the sizer left unsized: the netlist's placeholder.
PLACEHOLDER_OHMS = 1e3


def small_signal_params(devices: list[Device], model: GmIdModel,
                        sizing: dict[str, TransistorSizing],
                        levels: dict[str, float]) -> dict[str, tuple[float, ...]]:
    """``(gm, gds, gmb, Cgs, Cgd, Cdb)`` of every sized MOSFET at its own bias.

    :param devices: the circuit's devices.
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
        cgs, cgd = model.gate_caps(d.type, s.w_um, s.l_um, s.ids_a)
        params[d.ref] = (clamped_gm(model, d.type, s), sd.gds(vds), gmb, cgs, cgd, sd.cdb)
    return params


def stamp_devices(net: Network, devices: list[Device], params: dict[str, tuple[float, ...]],
                  resistor_ohms: dict[str, float], capacitor_f: dict[str, float],
                  gate_nets: dict[str, str] | None = None) -> None:
    """Add a circuit's devices to a network whose nodes are already named.

    :param net: the network.
    :param devices: the circuit's devices.
    :param params: :func:`small_signal_params` by MOSFET ref; a MOSFET
        without an entry is left out.
    :param resistor_ohms: resistor values by ref; one missing is
        :data:`PLACEHOLDER_OHMS`.
    :param capacitor_f: capacitor values by ref; one missing is left out.
    :param gate_nets: gate net -> the net a gate on it reads instead, to open
        a loop at an input; ``None`` leaves every gate on its own net.
    """
    gate_nets = gate_nets or {}
    for d in devices:
        t = d.terminals
        if d.ref in params:
            gm, gds, gmb, cgs, cgd, cdb = params[d.ref]
            gate = gate_nets.get(t.get("g"), t.get("g"))
            net.mosfet(t.get("d"), gate, t.get("s"), gm, gds, b=t.get("b"), gmb=gmb)
            net.cap(gate, t.get("s"), cgs)
            net.cap(gate, t.get("d"), cgd)
            net.cap(t.get("d"), t.get("b"), cdb)
        elif d.type == "resistor":
            net.conductance(t.get("t1"), t.get("t2"),
                            1.0 / resistor_ohms.get(d.ref, PLACEHOLDER_OHMS))
        elif d.type == "capacitor" and d.ref in capacitor_f:
            net.cap(t.get("p"), t.get("m"), capacitor_f[d.ref])
