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

from ..loop.nodal import circuit_poles
from ..structure.circuit_view import CircuitView
from ..structure.conventions import RAILS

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
    Read off a small-signal network of the ``cmfb`` slot's own devices and
    sense resistors (any variant: resistive or difference-difference sensing,
    either mirror), driven at 1 V on ``outp``/``outn`` with the supplies,
    bias rails and ``vcm_ref`` held; its output is the net that gates devices
    outside the slot (the first-stage load), each of which injects
    ``-gm·v`` into its drain.  With mismatched halves this coupling moves the
    differential phase margin ~6° (issue #274).

    :param view: the circuit's structural view; its ``cmfb`` slot is read.
    :param mosfets: every MOSFET of the circuit.
    :param model: the device model, read for ``gm``, ``gds`` and ``cgg``.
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

    def kind(net: str | None) -> str:
        if net in _FD_OUTPUTS:
            return "in"
        if net is None or net in fixed or net.startswith(_CMFB_AC_GROUND_PREFIX):
            return "gnd"
        return "node"
    nets = sorted({n for d in cmfb for n in (d.terminals.get(t) for t in "dgs")
                   if kind(n) == "node"}
                  | {n for r in view.slot_resistors.get("cmfb", [])
                     for n in (r.terminals.get("t1"), r.terminals.get("t2"))
                     if kind(n) == "node"})
    idx = {n: i for i, n in enumerate(nets)}
    n_in = len(nets)                       # one more column: the driven outputs
    G = np.zeros((n_in, n_in + 1))
    C = np.zeros((n_in, n_in))

    def col(net):
        k = kind(net)
        return idx[net] if k == "node" else (n_in if k == "in" else None)

    def add(row_net, col_net, x):
        r, c = (idx.get(row_net) if kind(row_net) == "node" else None), col(col_net)
        if r is not None and c is not None:
            G[r, c] += x

    for d in cmfb:
        sd = sizing[d.ref]
        gm = model.gm(d.type, sd.w_um, sd.l_um, sd.ids_a)
        gds = model.gds(d.type, sd.w_um, sd.l_um, sd.ids_a)
        dn, gn, sn = (d.terminals.get(t) for t in "dgs")
        for row, sign in ((dn, 1.0), (sn, -1.0)):   # i_ds leaves d, enters s
            add(row, gn, sign * gm)
            add(row, sn, -sign * (gm + gds))
            add(row, dn, sign * gds)
        if kind(gn) == "node":
            C[idx[gn], idx[gn]] += model.cgg(d.type, sd.w_um, sd.l_um, sd.ids_a)
    for r in view.slot_resistors.get("cmfb", []):
        ohms = resistor_ohms.get(r.ref, 0.0)
        a, b = r.terminals.get("t1"), r.terminals.get("t2")
        if ohms <= 0:              # unsized: the sense net follows the outputs
            ohms = 1.0
        for x, y in ((a, b), (b, a)):
            add(x, x, 1.0 / ohms)
            add(x, y, -1.0 / ohms)
    # The output: the slot net that gates the first-stage load.
    loads = [d for d in mosfets if d.ref not in own and d.ref in sizing
             and d.terminals.get("g") in idx]
    if not loads:
        return None
    out = loads[0].terminals.get("g")
    for d in loads:
        sd = sizing[d.ref]
        C[idx[out], idx[out]] += model.cgg(d.type, sd.w_um, sd.l_um, sd.ids_a)
    Guu, rhs = G[:, :n_in], -G[:, n_in]
    try:
        v_out = np.linalg.solve(Guu, rhs)[idx[out]]
    except np.linalg.LinAlgError:
        return None
    sl = sizing[loads[0].ref]
    gm_load = model.gm(loads[0].type, sl.w_um, sl.l_um, sl.ids_a)
    poles = [abs(p) for p in circuit_poles(Guu, C) if abs(p) > 0]
    return -gm_load * v_out, (min(poles) / (2.0 * math.pi) if poles else None)
