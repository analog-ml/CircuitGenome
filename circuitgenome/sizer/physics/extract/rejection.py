"""CMRR and PSRR of a single-ended amplifier, from a DC solve of the whole
sized circuit.

No closed form follows every topology's common-mode and supply paths, so the
rejection is solved instead: every transistor becomes its small-signal
``gm``/``gds``/``gmb`` at its own quiescent bias, the rails and inputs are
driven the way the SPICE benches drive them, and the node equations give the
gain from each (issue #290).  :func:`reports_nodal_rejection` says which
circuits are read this way; the others keep the closed forms
(:func:`~.closed_forms.cmrr_db`, :func:`~.closed_forms.psrr_db_approx`).
"""
from __future__ import annotations

import math

from circuitgenome.synthesizer.models import Device

from ...models import SizingSpec
from ..structure.circuit_view import CircuitView
from ..structure.conventions import RAILS, is_fully_differential
from ..structure.recognition import telescopic_cascode_load
from .node_levels import device_bias, estimate_node_levels

#: A single-ended amplifier's output port.
_SE_OUTPUT = "out"
_SPICE_SCALE = {"t": 1e12, "g": 1e9, "meg": 1e6, "k": 1e3, "m": 1e-3,
                "u": 1e-6, "n": 1e-9, "p": 1e-12, "f": 1e-15}


def _netlist_ohms(r: Device) -> float | None:
    """The value a resistor's netlist line carries (``1k`` -> 1000.0), or
    ``None`` when it has none: what ngspice simulates for a resistor the
    sizer left at its placeholder."""
    text = r.params.get("value", "").lower()
    for suffix in sorted(_SPICE_SCALE, key=len, reverse=True):
        if text.endswith(suffix):
            text, scale = text[:-len(suffix)], _SPICE_SCALE[suffix]
            break
    else:
        scale = 1.0
    try:
        return float(text) * scale
    except ValueError:
        return None


def _se_rejection_db(
    mosfets: list[Device],
    params: dict[str, tuple[float, float, float]],
    resistors: list[tuple[str, str, float]],
    inputs: tuple[str, str],
    output: str,
) -> tuple[float | None, float | None]:
    """Single-ended ``(cmrr_db, psrr_db)`` from a DC nodal solve (issue #290).

    The network is every MOSFET -- ``params[ref] = (gm, gds, gmb)``, drain
    current ``gm·vgs + gds·vds + gmb·vbs`` -- and every ``(net, net, Ω)``
    resistor; capacitors are open at DC, and the bias generator's
    reference-current pin floats on its ideal source.  The rails and both
    ``inputs`` are driven, as the SPICE benches drive them: ``inputs[0]``
    alone (Adm), both together (Acm), and ``vdd!`` (Avdd), each 1 V.  CMRR is
    ``Adm/Acm`` and PSRR+ ``Adm/Avdd`` at ``output``.

    No closed form follows every topology's common-mode and supply paths: a
    mirror load cancels the common-mode current the tail lets through, so
    the pair's two halves' unequal ``gds`` -- their drains sit at the diode
    node and at the output -- set CMRR instead; and supply ripple reaches the
    output through whichever bias nodes do not follow VDD.  Each entry is
    ``None`` when ``output`` is not in the network, the network is singular,
    or its gain is zero.
    """
    import numpy as np

    driven = set(RAILS) | set(inputs)
    nets = sorted({n for d in mosfets if d.ref in params
                   for n in (d.terminals.get(t) for t in "dgsb")}
                  | {n for a, b, _ in resistors for n in (a, b)})
    nodes = [n for n in nets if n not in driven]
    if output not in nodes:
        return None, None
    idx = {n: i for i, n in enumerate(nodes)}
    stimuli = ({inputs[0]: 1.0}, {inputs[0]: 1.0, inputs[1]: 1.0}, {"vdd!": 1.0})
    G = np.zeros((len(nodes), len(nodes)))
    rhs = np.zeros((len(nodes), len(stimuli)))

    def add(row, col, x):
        """Current ``x·v[col]`` leaving ``row``."""
        if row not in idx:
            return
        if col in idx:
            G[idx[row], idx[col]] += x
        else:
            rhs[idx[row]] -= [x * s.get(col, 0.0) for s in stimuli]

    for d in mosfets:
        if d.ref not in params:
            continue
        dn, gn, sn, bn = (d.terminals.get(t) for t in "dgsb")
        for x, ctrl in zip(params[d.ref], (gn, dn, bn)):
            for row, sign in ((dn, 1.0), (sn, -1.0)):   # i_ds leaves d, enters s
                add(row, ctrl, sign * x)
                add(row, sn, -sign * x)
    for a, b, ohms in resistors:
        for x, y in ((a, b), (b, a)):
            add(x, x, 1.0 / ohms)
            add(x, y, -1.0 / ohms)
    try:
        v = np.linalg.solve(G, rhs)[idx[output]]
    except np.linalg.LinAlgError:
        return None, None
    adm, acm, avdd = (abs(x) for x in v)
    if adm == 0.0:
        return None, None
    return tuple(20.0 * math.log10(adm / a) if a > 0.0 else None
                 for a in (acm, avdd))


def reports_nodal_rejection(slot_transistors: dict[str, list[Device]]) -> bool:
    """Whether the chain reports CMRR/PSRR+ from the DC nodal solve
    (:attr:`StageChain.se_rejection_db <.stage_chain.StageChain.se_rejection_db>`)
    rather than the closed forms.

    That is a single-ended two-device pair whose load is not a telescopic
    cascode (:func:`~.recognition.telescopic_cascode_load`).  A sizer sizes a CMRR target
    against the same model (issue #296).
    """
    ip_devs = slot_transistors.get("input_pair", [])
    return (not is_fully_differential(slot_transistors) and len(ip_devs) == 2
            and not telescopic_cascode_load(ip_devs, slot_transistors.get("load", [])))


def circuit_rejection_db(view: CircuitView, mosfets: list[Device],
                          ip_devs: list[Device], sizing, model, spec: SizingSpec,
                          resistor_ohms: dict[str, float],
                          gd_load_r: float) -> tuple[float | None, float | None]:
    """:func:`_se_rejection_db` of the whole sized circuit.

    Each MOSFET is read at its own quiescent bias (:mod:`~.node_levels`), with
    the output pinned at Vcm as the benches' DC loop holds it -- the level that
    sets how far the pair's output-side drain sits from its diode-side one.
    Resistors take their sized value; the load resistors theirs from
    ``gd_load_r``, and an unsized one the netlist value it is simulated at.

    :param view: the circuit's structural view; its resistors are read.
    :param mosfets: every MOSFET of the circuit.
    :param ip_devs: the input pair's two devices.
    :param sizing: each device's sizing by ref.
    :param model: the device model.
    :param spec: the sizing spec, read for the rail and common-mode levels.
    :param resistor_ohms: sized resistor values by ref.
    :param gd_load_r: the first-stage load resistor's conductance in A/V,
        ``0.0`` without one.
    :returns: ``(CMRR, PSRR+)`` in dB; each is ``None`` when the solve does
        not give it.
    """
    pinned = {net: spec.rail_v(net) for net in RAILS}
    pinned.update({d.terminals.get("g"): spec.vcm for d in ip_devs})
    pinned[_SE_OUTPUT] = spec.vcm
    by_ref = {r.ref: (slot, r) for slot, rs in view.slot_resistors.items() for r in rs}
    levels = estimate_node_levels(mosfets, [r for _, r in by_ref.values()],
                                  resistor_ohms, sizing, model, pinned)
    params = {}
    for d in mosfets:
        s = sizing.get(d.ref)
        if s is None:
            continue
        vds, vsb = device_bias(d, levels)
        gmb = (model.gmb(d.type, s.w_um, s.l_um, s.ids_a, vsb or 0.0)
               if d.terminals.get("b") != d.terminals.get("s") else 0.0)
        params[d.ref] = (min(model.gm(d.type, s.w_um, s.l_um, s.ids_a),
                             model.gm_ceiling(d.type, s.ids_a, s.l_um)),
                         model.gds(d.type, s.w_um, s.l_um, s.ids_a, vds=vds), gmb)
    resistors = []
    for ref, (slot, r) in by_ref.items():
        ohms = (resistor_ohms.get(ref)
                or (1.0 / gd_load_r if slot == "load" and gd_load_r else None)
                or _netlist_ohms(r))
        if ohms:
            resistors.append((r.terminals.get("t1"), r.terminals.get("t2"), ohms))
    inputs = tuple(d.terminals.get("g") for d in ip_devs)
    return _se_rejection_db(mosfets, params, resistors, inputs, _SE_OUTPUT)
