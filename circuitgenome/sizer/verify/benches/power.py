"""The quiescent-power bench: the supply current at the DC operating point."""
from __future__ import annotations

from ..ngspice import _run
from ..rig import _POLARITIES, _deck, _fb_netmap, _loop_fb


def _measure_power(name, ports, body_dut, topo, vdd, ibias, cl, vcm):
    """DC operating point → quiescent power.

    Single-ended: in unity feedback (``Lfb``/``Cfb`` loop) at both input
    polarities, keeping the one whose output settles closest to Vcm — the
    point the amplifier runs at, as in :func:`~.op.read_op_operating_point`.
    With the loop open the output rails and drags the internal nodes with it,
    and the power read there can be 40× the quiescent value (issue #271).
    ``None`` when neither polarity settles inside 10–90 % of the supply.
    Fully differential: both inputs and ``vcm_ref`` at Vcm, the CMFB owning
    the output CM.
    """
    if topo.fd:
        netmap = {"ibias": "ibias", "vdd!": "vdd", "gnd!": "0",
                  "in1": "cm", "in2": "cm", "outp": "outp", "outn": "outn"}
        if topo.has_vcm:
            netmap["vcm_ref"] = "cm"
        deck = _deck(name, ports, body_dut, vdd, ibias, cl,
                     f"Vcm cm 0 {vcm}\n", netmap, "op\nwrdata __OUT__ i(Vsup)")
        data = _run(deck, ["i(Vsup)"])
        if data is None:
            return None
        return vdd * abs(float(data.flatten()[-1]))
    fb, _ = _loop_fb(topo, vcm, "Vid inp cm dc 0\n")
    best: tuple[float, float] | None = None   # (|vout − vcm|, power)
    for inp, inn in _POLARITIES:
        deck = _deck(name, ports, body_dut, vdd, ibias, cl, fb,
                     _fb_netmap(topo, inp, inn),
                     "op\nwrdata __OUT__ i(Vsup) v(out)")
        data = _run(deck, ["i(Vsup)", "v(out)"])
        if data is None:
            continue
        row = data.flatten()
        i, vout = float(row[1]), float(row[-1])
        if not (0.1 * vdd < vout < 0.9 * vdd):
            continue  # wrong polarity → output railed
        if best is None or abs(vout - vcm) < best[0]:
            best = (abs(vout - vcm), vdd * abs(i))
    return best[1] if best else None
