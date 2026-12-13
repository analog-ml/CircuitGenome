"""How a fully-differential amplifier's common-mode feedback couples its two
halves.

The CMFB senses the output common mode and feeds a correction into both
first-stage nodes.  When the two halves are compensated differently that
correction links them, and it moves the differential phase margin by about 6°
(issue #274).  :func:`cmfb_coupling` reads the strength and the speed of that
path off a small-signal network of the ``cmfb`` slot's own devices, for the
open-loop model (:class:`~.open_loop_response.OpenLoopResponse`) to include.
"""
from __future__ import annotations

import math

from circuitgenome.synthesizer.models import Device

from ....devices.device_model import SizedDevice
from ....network.nodal import Network, circuit_poles
from ..structure.circuit_view import CircuitView
from ....network.rails import RAILS

#: Nets the CMFB coupling treats as fixed: the outputs' common-mode reference
#: and the bias generator's rails, beside the supplies.
_CMFB_AC_GROUND_PREFIX = "net_bias"
_FD_OUTPUTS = ("outp", "outn")


def cmfb_coupling(view: CircuitView, mosfets: list[Device], model, sizing,
                   resistor_ohms: dict[str, float]) -> tuple[float, float | None] | None:
    """``(gm_c, pole_hz)`` of a fully-differential amplifier's CMFB loop, or
    ``None``.

    ``gm_c`` is the current in A/V the CMFB injects into each first-stage
    node per volt of output common mode -- signed, negative feedback when the
    first stage inverts to the output -- and ``pole_hz`` its slowest pole.
    Read off a small-signal network (:class:`~.nodal.Network`) of the ``cmfb``
    slot's own devices and sense resistors (any variant: resistive or
    difference-difference sensing, either mirror), driven at 1 V on
    ``outp``/``outn`` with the supplies, bias rails and ``vcm_ref`` held at
    ground; its output is the net that gates devices
    outside the slot (the first-stage load), each of which injects
    ``-gm·v`` into its drain.  With mismatched halves this coupling moves the
    differential phase margin ~6° (issue #274).

    :param view: the circuit's structural view; its ``cmfb`` slot is read.
    :param mosfets: every MOSFET of the circuit.
    :param model: the device model, read for ``gm``, ``gds`` and each gate's
        capacitance to its source (:attr:`~.device_model.SizedDevice.gate_caps`).
    :param sizing: each device's sizing by ref.
    :param resistor_ohms: sized resistor values by ref.
    :returns: ``(gm_c in A/V, pole in Hz)``, the pole ``None`` when the
        network has none.  ``None`` instead of the pair when the ``cmfb``
        slot has no sized device, gates nothing outside itself, or its
        network cannot be solved.
    """
    import numpy as np

    cmfb = [d for d in view.slot_transistors.get("cmfb", []) if d.ref in sizing]
    if not cmfb:
        return None
    own = {d.ref for d in cmfb}
    fixed = set(RAILS) | {"vcm_ref"}
    resistors = view.slot_resistors.get("cmfb", [])

    def held(name: str | None) -> bool:
        """Whether a net is held rather than solved for.

        :param name: the net's name.
        :returns: ``True`` for a driven output or a fixed net.
        """
        return (name is None or name in _FD_OUTPUTS or name in fixed
                or name.startswith(_CMFB_AC_GROUND_PREFIX))
    net = Network()
    for name in sorted({n for d in cmfb for n in (d.terminals.get(t) for t in "dgs")
                        if not held(n)}
                       | {n for r in resistors
                          for n in (r.terminals.get("t1"), r.terminals.get("t2"))
                          if not held(n)}):
        net.node(name)
    for d in cmfb:
        sd = SizedDevice(model, d, sizing[d.ref])
        dn, gn, sn = (d.terminals.get(t) for t in "dgs")
        net.mosfet(dn, gn, sn, sd.gm, sd.gds())
        net.cap(gn, None, sd.gate_caps[0])
    for r in resistors:
        ohms = resistor_ohms.get(r.ref, 0.0)
        if ohms <= 0:              # unsized: the sense net follows the outputs
            ohms = 1.0
        net.conductance(r.terminals.get("t1"), r.terminals.get("t2"), 1.0 / ohms)
    # The output: the slot net that gates the first-stage load.
    loads = [d for d in mosfets if d.ref not in own and d.ref in sizing
             and d.terminals.get("g") in net.named]
    if not loads:
        return None
    out = loads[0].terminals.get("g")
    for d in loads:
        net.cap(out, None, SizedDevice(model, d, sizing[d.ref]).gate_caps[0])
    try:
        v_out = net.solve(({o: 1.0 for o in _FD_OUTPUTS},))[net.named[out], 0]
    except np.linalg.LinAlgError:
        return None
    gm_load = SizedDevice(model, loads[0], sizing[loads[0].ref]).gm
    G, C, _ = net.matrices()
    poles = [abs(p) for p in circuit_poles(G, C) if abs(p) > 0]
    return -gm_load * v_out, (min(poles) / (2.0 * math.pi) if poles else None)
